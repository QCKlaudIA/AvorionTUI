"""Install / update / rollback / uninstall (adapted from SatisfactoryTUI/factorioTUI).

The mutating functions are generators yielding progress lines, take the operation lock
and write to the audit log. Secrets are never yielded, logged or audited.

Update model:
    Steam build of the branch (or the pinned build)  !=  settings.installed_build
      -> build localhost/.../avorion:<branch>-<build>   (server keeps running)
      -> back up the active galaxy, announce, save + stop, rewrite the unit, start
      -> if the new build is not ready, switch the unit back to the old image
      -> old images stay for rollback (settings.keep_images)
"""

import dataclasses
import os
import shutil
import tarfile
import time
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

from . import config, galaxy, podman, rcon, server_ini, service, steam, system, users
from .access import InvokingUser
from .config import Settings

_QUADLET_GENERATORS = (
    "/usr/lib/systemd/system-generators/podman-system-generator",
    "/usr/libexec/podman/quadlet",
    "/usr/lib/podman/quadlet",
)
MIN_DISK_GB = podman.MIN_FREE_GB
VERSION_CACHE_SECONDS = 300.0
_version_cache: dict[tuple[str, str], tuple[float, str]] = {}


@dataclass
class PrereqReport:
    ok: bool
    podman_version: str
    quadlet: bool             # podman >= 4.4 with the systemd generator
    systemd: bool
    bridge_ok: bool           # kernel modules for the running kernel present (reboot check)
    disk_free_gb: float
    messages: list[str]


@dataclass
class VersionInfo:
    installed: str            # build id or ""
    branch: str
    target: str               # newest build of the branch, or the pinned one; "" if Steam is unreachable
    update_available: bool
    local_builds: list[str]


def _reload(settings: Settings) -> None:
    """Pick up changes other sessions saved, in place (shared Settings object)."""
    if config.CONFIG_FILE.exists():
        fresh = config.load_settings()
        for f in dataclasses.fields(settings):
            setattr(settings, f.name, getattr(fresh, f.name))


def _kernel_modules_present() -> bool:
    release = os.uname().release
    return any(Path(base, release).is_dir() for base in ("/lib/modules", "/usr/lib/modules"))


def check_prerequisites() -> PrereqReport:
    """podman, quadlet, systemd, kernel modules (uname -r vs /lib/modules), free disk, x86_64."""
    msgs: list[str] = []
    have = system.command_exists("podman")
    podman_ok = have and podman.podman_available()
    version = ""
    if not have:
        msgs.append("podman is not installed (e.g. 'apt install podman' or 'pacman -S podman')")
    elif not podman_ok:
        msgs.append("podman is installed but 'podman info' fails; check storage / permissions")
    else:
        try:
            version = podman.podman_version()
        except system.CommandError:
            pass
    quadlet = bool(version) and podman.version_tuple(version) >= (4, 4) \
        and any(Path(p).exists() for p in _QUADLET_GENERATORS)
    if podman_ok and not quadlet:
        msgs.append(f"podman {version or '?'} has no Quadlet support (need >= 4.4 with the systemd generator)")
    systemd = Path("/run/systemd/system").is_dir()
    if not systemd:
        msgs.append("systemd is not running as init on this host")
    bridge = _kernel_modules_present()
    if not bridge:
        msgs.append(f"no kernel modules for the running kernel {os.uname().release}: the kernel was probably "
                    "upgraded without a reboot, container networking would fail. Reboot first.")
    arch_ok = os.uname().machine in ("x86_64", "amd64")
    if not arch_ok:
        msgs.append(f"{os.uname().machine}: the Avorion Linux server and SteamCMD are x86_64 only")
    disk = podman._free_gb(Path("/var/lib/containers"))
    if disk < MIN_DISK_GB:
        msgs.append(f"only {disk:.1f} GB free under /var/lib/containers; the server image needs about "
                    f"{MIN_DISK_GB:.0f} GB")
    ok = podman_ok and quadlet and systemd and bridge and arch_ok and disk >= MIN_DISK_GB
    return PrereqReport(ok, version, quadlet, systemd, bridge, disk, msgs)


def is_installed(settings: Settings) -> bool:
    return bool(settings.installed_build) and service.quadlet_path(settings).exists()


def prepare_data_dir(settings: Settings, uid: int, gid: int) -> None:
    """galaxies/ owned by the service user (mode 0750); backups/ root only (0700) so the
    game process can't touch them. Re-run safe."""
    data = Path(settings.data_dir)
    data.mkdir(parents=True, exist_ok=True)
    os.chown(data, uid, gid)
    os.chmod(data, 0o750)
    settings.galaxies_dir.mkdir(exist_ok=True)
    os.chown(settings.galaxies_dir, uid, gid)
    os.chmod(settings.galaxies_dir, 0o750)
    settings.backup_dir.mkdir(exist_ok=True)
    os.chmod(settings.backup_dir, 0o700)


def _newer(a: str, b: str) -> bool:
    return bool(a) and (not b or (a.isdigit() and b.isdigit() and int(a) > int(b)))


def _latest_cached(branch: str) -> str:
    """Steam lookups take ~10 s (a container start): cache them for a few minutes."""
    now = time.monotonic()
    hit = _version_cache.get(("latest", branch))
    if hit and now - hit[0] < VERSION_CACHE_SECONDS:
        return hit[1]
    build = steam.latest_build(branch).build_id
    _version_cache[("latest", branch)] = (now, build)
    return build


def version_info(settings: Settings) -> VersionInfo:
    target = settings.pinned_build
    if not target:
        try:
            target = _latest_cached(settings.branch)
        except (steam.SteamError, system.CommandError):
            target = ""
    try:
        local = [i.build_id for i in podman.list_images(settings.image_name) if i.branch == settings.branch]
    except system.CommandError:
        local = []
    return VersionInfo(settings.installed_build, settings.branch, target,
                       _newer(target, settings.installed_build), local)


def _resolve_build(settings: Settings) -> steam.BuildInfo:
    latest = steam.latest_build(settings.branch)
    _version_cache[("latest", settings.branch)] = (time.monotonic(), latest.build_id)
    if settings.pinned_build and settings.pinned_build != latest.build_id:
        # a pinned build is only usable if its image exists locally: Steam downloads give the newest build
        ref = podman.image_ref(settings.image_name, settings.branch, settings.pinned_build)
        if not podman.image_exists(ref):
            raise system.CommandError(
                f"build {settings.pinned_build} is pinned but no local image exists, and Steam only serves the "
                f"newest build ({latest.build_id}). Unpin it or roll back to a build you already have.")
        return steam.BuildInfo(settings.branch, settings.pinned_build, 0)
    return latest


def install(settings: Settings, user: InvokingUser) -> Iterator[str]:
    """Prereqs -> service user -> data dir -> steamcmd image -> resolve build -> server image ->
    active galaxy folder + RCON password -> unit. The server is not started: use Start."""
    with system.operation_lock(user.name, "install"):
        _reload(settings)
        problems = config.validate_settings(settings)
        if problems:
            raise ValueError("invalid settings: " + "; ".join(problems))
        yield "Checking prerequisites"
        report = check_prerequisites()
        yield from report.messages
        if not report.ok:
            raise system.CommandError("prerequisites not met, see messages above")
        yield f"Creating service user '{settings.service_user}'"
        acct = users.create_service_user(settings.service_user, settings.data_dir)
        prepare_data_dir(settings, acct.uid, acct.gid)
        yield from podman.ensure_steamcmd_image()
        yield f"Looking up the current Steam build ({settings.branch})"
        build = _resolve_build(settings)
        yield f"Selected build {build.build_id}"
        yield from podman.build_image(settings.image_name, build)
        settings.installed_build = build.build_id
        config.save_settings(settings)
        if not settings.galaxy_dir.exists():
            yield f"Preparing galaxy '{settings.active_galaxy}' (server.ini pre-seeded with the RCON password)"
            galaxy.create_galaxy(settings, settings.active_galaxy, uid=acct.uid, gid=acct.gid)
        else:
            yield "Galaxy folder exists; making sure server.ini has an RCON password"
            server_ini.ensure_rcon(settings.galaxy_dir / "server.ini", acct.uid, acct.gid)
        yield f"server.ini rconPassword: {server_ini.rcon_state(settings.galaxy_dir / 'server.ini')} " \
              "(check 'avoriontui status' after the first start; see QUESTIONS.md if the server dropped it)"
        yield "Writing systemd unit"
        service.install_unit(settings, acct.uid, acct.gid)
        system.audit(user.name, "install", f"build {build.build_id} branch={settings.branch}")
        yield "Done. Start the server from the dashboard; the first start generates the galaxy."


def _players(settings: Settings) -> list[str]:
    try:
        return rcon.online_players(settings)
    except (rcon.RconError, OSError):
        return []


WARN_MARKS = (30, 10)          # seconds before an update restart when the players get another message


def update(settings: Settings, user: InvokingUser, force_rebuild: bool = False,
           only_if_no_players: bool = False, warn_seconds: int = 60) -> Iterator[str]:
    """New build -> image -> backup active galaxy -> announce -> stop -> unit -> start ->
    wait_ready -> prune old images. Switches back to the old image if the new one is not ready."""
    with system.operation_lock(user.name, "update"):
        _reload(settings)
        if not is_installed(settings):
            raise system.CommandError("server is not installed yet")
        acct = users.get_service_account(settings.service_user)
        yield f"Looking up the current Steam build ({settings.branch})"
        build = _resolve_build(settings)
        old = settings.installed_build
        if build.build_id == old and not force_rebuild:
            yield f"Already up to date (build {old})"
            return
        if old and build.build_id.isdigit() and old.isdigit() and int(build.build_id) < int(old):
            yield f"WARNING: build {build.build_id} is older than {old}; galaxies written by {old} may not load"
        yield from podman.build_image(settings.image_name, build, force=force_rebuild)

        running = service.is_active(settings)
        if running:
            players = _players(settings)
            if players and only_if_no_players:
                yield f"Players online ({', '.join(players)}); image is built, switching at the next run"
                return
            if players:
                # announce at the start, then again at 30 s and 10 s before the restart
                marks = [warn_seconds] + [m for m in WARN_MARKS if m < warn_seconds]
                for i, mark in enumerate(marks):
                    try:
                        rcon.say(settings, f"Server restarts for an update in {mark}s")
                    except (rcon.RconError, OSError):
                        pass
                    yield f"Players online ({', '.join(players)}), restarting in {mark}s"
                    time.sleep(mark - (marks[i + 1] if i + 1 < len(marks) else 0))
        yield f"Backing up galaxy '{settings.active_galaxy}'"
        if settings.galaxy_dir.is_dir():
            yield f"  {galaxy.backup(settings, settings.active_galaxy).name}"
        if running:
            yield "Saving and stopping the server"
            service.stop(settings)
        settings.installed_build = build.build_id
        config.save_settings(settings)
        service.install_unit(settings, acct.uid, acct.gid)
        system.audit(user.name, "update", f"{old} -> {build.build_id}" + (" (rebuild)" if build.build_id == old else ""))
        if not running:
            yield f"Updated to build {build.build_id}; the server was stopped and stays stopped"
            return
        yield "Starting server"
        since = service.now_stamp()
        service.start(settings)
        yield "Waiting for the server to come up"
        if not service.wait_ready(settings, since):
            if old and old != build.build_id and podman.image_exists(podman.image_ref(settings.image_name, settings.branch, old)):
                yield f"Build {build.build_id} did not start; switching back to {old}"
                settings.installed_build = old
                config.save_settings(settings)
                service.stop(settings, save_first=False)
                service.install_unit(settings, acct.uid, acct.gid)
                service.start(settings)
                system.audit(user.name, "update-failed", f"{build.build_id} -> back to {old}")
            raise system.CommandError(
                f"build {build.build_id} did not start cleanly (see the log). "
                f"The galaxy was backed up to {settings.backup_dir} first.")
        for ref in podman.prune_old_images(settings.image_name, settings.keep_images, settings.image_ref):
            yield f"Removed old image {ref}"
        yield f"Server is running build {build.build_id}"


def rollback(settings: Settings, user: InvokingUser, build_id: str) -> Iterator[str]:
    """Switch back to a previously built image (pins it, so updates do not jump forward again)."""
    with system.operation_lock(user.name, "rollback"):
        _reload(settings)
        ref = podman.image_ref(settings.image_name, settings.branch, build_id)
        if not podman.image_exists(ref):
            raise system.CommandError(f"image {ref} does not exist locally")
        acct = users.get_service_account(settings.service_user)
        running = service.is_active(settings)
        old = settings.installed_build
        yield f"Backing up galaxy '{settings.active_galaxy}'"
        if settings.galaxy_dir.is_dir():
            galaxy.backup(settings, settings.active_galaxy)
        if running:
            yield "Saving and stopping the server"
            service.stop(settings)
        settings.installed_build = build_id
        settings.pinned_build = build_id
        config.save_settings(settings)
        service.install_unit(settings, acct.uid, acct.gid)
        system.audit(user.name, "rollback", f"{old} -> {build_id}")
        if running:
            yield "Starting server"
            since = service.now_stamp()
            service.start(settings)
            if not service.wait_ready(settings, since):
                raise system.CommandError(f"build {build_id} did not start cleanly; check the log")
        yield f"Rolled back to build {build_id} (pinned; unpin in the version settings to follow updates)"
        yield f"A newer build may already have converted your galaxy; restore a backup from {settings.backup_dir} if it will not load"


def set_version_policy(settings: Settings, user: InvokingUser, branch: str, pinned_build: str) -> list[str]:
    """Change branch or pin a build; does not update yet. Returns warnings."""
    if branch not in config.BRANCHES:
        raise ValueError(f"branch must be one of {config.BRANCHES}")
    if pinned_build and not pinned_build.isdigit():
        raise ValueError("a pinned build is a Steam build id (digits)")
    warnings: list[str] = []
    if branch != "public":
        warnings.append("Beta builds need players on the matching beta branch of the game.")
    if branch != settings.branch:
        warnings.append("Switching branches can make existing galaxies unloadable on the other branch.")
    with system.operation_lock(user.name, "change version policy"):
        _reload(settings)
        settings.branch, settings.pinned_build = branch, pinned_build
        config.save_settings(settings)
        system.audit(user.name, "version-policy", f"branch={branch} pinned={pinned_build or '-'}")
    return warnings


def uninstall(settings: Settings, user: InvokingUser, delete_data: bool) -> Iterator[str]:
    """Stop, remove unit, images and timer; data is kept unless delete_data (typed confirm in the TUI)."""
    with system.operation_lock(user.name, "uninstall"):
        _reload(settings)
        data = Path(settings.data_dir)
        if delete_data and len(data.parts) < 3:
            raise system.CommandError(f"refusing to delete {data}")
        yield "Stopping and removing the service"
        service.remove_unit(settings)
        if settings.auto_update:
            install_auto_update_timer(settings, False)
        for info in podman.list_images(settings.image_name):
            if system.call(["podman", "rmi", "-f", info.ref], timeout=120) == 0:
                yield f"Removed image {info.ref}"
        settings.installed_build = ""
        config.save_settings(settings)
        if delete_data and data.exists():
            archive = user.home / f"avorion-final-backup-{time.strftime('%Y%m%d-%H%M%S')}.tar.gz"
            yield f"Writing final backup of the galaxies to {archive}"
            with tarfile.open(archive, "w:gz") as tar:
                if settings.galaxies_dir.exists():
                    tar.add(settings.galaxies_dir, arcname="galaxies")
            os.chown(archive, user.uid, user.gid)
            os.chmod(archive, 0o600)
            shutil.rmtree(data)
            yield f"Deleted {data}"
        system.audit(user.name, "uninstall", f"delete_data={delete_data}")
        yield f"Done. The user '{settings.service_user}' was kept."


_TIMER_SERVICE = """[Unit]
Description=Update the Avorion server (avoriontui)

[Service]
Type=oneshot
ExecStart={exe} update --if-no-players
"""

_TIMER = """[Unit]
Description=Daily Avorion update check (avoriontui)

[Timer]
OnCalendar=*-*-* 04:30:00
RandomizedDelaySec=30min
Persistent=true

[Install]
WantedBy=timers.target
"""


def install_auto_update_timer(settings: Settings, enabled: bool) -> None:
    """Optional: daily systemd timer running `avoriontui update --if-no-players`."""
    svc = config.SYSTEMD_DIR / "avoriontui-update.service"
    tmr = config.SYSTEMD_DIR / "avoriontui-update.timer"
    if enabled:
        exe = config.APP_INSTALL_DIR / "bin" / "avoriontui"
        service._atomic_write(svc, _TIMER_SERVICE.format(exe=exe))
        service._atomic_write(tmr, _TIMER)
        service.daemon_reload()
        system.run(["systemctl", "enable", "--now", tmr.name], timeout=60)
    else:
        system.run(["systemctl", "disable", "--now", tmr.name], check=False, timeout=60)
        for p in (svc, tmr):
            p.unlink(missing_ok=True)
        service.daemon_reload()
    settings.auto_update = enabled
    config.save_settings(settings)

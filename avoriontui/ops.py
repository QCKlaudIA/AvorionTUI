"""Locked + audited actions used by the TUI screens and the CLI (pattern from factorioTUI).

Every function: take the operation lock if it changes state, reload settings (another
session may have changed them), do the work, write one audit line. Secrets are never
written to the audit log. Raises system.OperationLocked when another session is busy.
"""

import dataclasses
import logging
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from . import admins as admins_mod
from . import config, galaxy, installer, mods, rcon, server_ini, service, system, users
from .access import InvokingUser
from .config import Settings

TOOL_SETTINGS = ("port", "rcon_port", "keep_backups", "keep_images", "backup_format", "steam_web_api_key")
_UNIT_SETTINGS = {"port", "rcon_port"}
_SECRET = {"steam_web_api_key"}
MAX_MESSAGE = 200
log = logging.getLogger(__name__)


def _fresh(settings: Settings) -> None:
    installer._reload(settings)


def _account(settings: Settings):
    return users.get_service_account(settings.service_user)


def _need_running(settings: Settings, what: str) -> None:
    if not service.is_active(settings):
        raise system.CommandError(f"the server must be running to {what}")


def _need_stopped_galaxy(settings: Settings, name: str, what: str) -> None:
    if name == settings.active_galaxy and service.is_active(settings):
        raise system.CommandError(f"stop the server before you {what} the active galaxy")


# --- server -----------------------------------------------------------------------------
def start_server(settings: Settings, user: InvokingUser) -> None:
    with system.operation_lock(user.name, "start"):
        _fresh(settings)
        ini = settings.galaxy_dir / "server.ini"
        state = server_ini.rcon_state(ini)
        log.info("start: galaxy %s, server.ini rcon state before start: %s", settings.active_galaxy, state)
        if state in ("empty", "missing", "misplaced") or (state == "no-file" and settings.galaxy_dir.is_dir()):
            acct = _account(settings)
            server_ini.ensure_rcon(ini, acct.uid, acct.gid)
            log.info("start: pre-seeded the RCON password (state was %s)", state)
        service.start(settings)
        system.audit(user.name, "start", f"rcon-before={state}")


def stop_server(settings: Settings, user: InvokingUser) -> None:
    with system.operation_lock(user.name, "stop"):
        _fresh(settings)
        service.stop(settings, save_first=True)
        system.audit(user.name, "stop")


def restart_server(settings: Settings, user: InvokingUser) -> None:
    with system.operation_lock(user.name, "restart"):
        _fresh(settings)
        service.restart(settings)
        system.audit(user.name, "restart")


def say(settings: Settings, user: InvokingUser, message: str) -> None:
    message = " ".join(message.split())[:MAX_MESSAGE]
    if not message:
        raise ValueError("empty message")
    _need_running(settings, "broadcast a message")
    rcon.say(settings, f"[{user.name}] {message}")
    system.audit(user.name, "say", message)


def save_now(settings: Settings, user: InvokingUser) -> None:
    with system.operation_lock(user.name, "save"):
        _need_running(settings, "save")
        rcon.save_now(settings)
        system.audit(user.name, "save", settings.active_galaxy)


def _player_action(settings: Settings, user: InvokingUser, action: str, name: str) -> list[str]:
    """kick / ban through RCON; returns the server's reply (VERIFY the wording) for the user."""
    func = {"kick": rcon.kick, "ban": rcon.ban}[action]
    with system.operation_lock(user.name, action):
        _need_running(settings, f"{action} a player")
        reply = " ".join(func(settings, name).split())
        system.audit(user.name, action, " ".join(name.split()))
        if rcon.looks_failed(reply):                      # e.g. "player test is not online" (seen on a real server)
            raise system.CommandError(reply[:200])
        lines = [reply[:200]] if reply else [f"{action}: sent for {name}"]
        if action == "ban":
            lines.append("Kept in memory; blacklist.txt is written when the server stops.")
        return lines


def kick(settings: Settings, user: InvokingUser, name: str) -> list[str]:
    return _player_action(settings, user, "kick", name)


def ban(settings: Settings, user: InvokingUser, name: str) -> list[str]:
    return _player_action(settings, user, "ban", name)


def unban(settings: Settings, user: InvokingUser, name_or_id: str) -> list[str]:
    """Take a player off the blacklist (by name or Steam64 id as listed in blacklist.txt).

    Server stopped: the entry is removed from blacklist.txt directly.
    Server running: RCON, because the game holds the list in memory and writes the file on stop."""
    wanted = " ".join(name_or_id.split())
    if not wanted:
        raise ValueError("empty player name")
    with system.operation_lock(user.name, "unban"):
        _fresh(settings)
        entries = admins_mod.list_entries(settings, "blacklist")
        match = next((e for e in entries if wanted == e.steam_id or wanted.lower() == e.name.lower()), None)
        if not service.is_active(settings):
            if match is None:
                raise system.CommandError(f"{wanted} is not in blacklist.txt")
            admins_mod.set_players(settings, "blacklist", [e.steam_id for e in entries if e is not match])
            system.audit(user.name, "unban", f"{match.label} (file)")
            return [f"Removed {match.label} from blacklist.txt."]
        reply = " ".join(rcon.unban(settings, match.name if match else wanted,
                                    match.steam_id if match else "").split())
        system.audit(user.name, "unban", wanted)
        return [reply[:200] or f"unban sent for {wanted}",
                "Kept in memory; blacklist.txt is written when the server stops."]


# --- galaxies ---------------------------------------------------------------------------
def new_galaxy(settings: Settings, user: InvokingUser, name: str, seed: str, difficulty: int) -> Iterator[str]:
    with system.operation_lock(user.name, "new galaxy"):
        acct = _account(settings)
        yield f"Creating galaxy '{name}'"
        path = galaxy.create_galaxy(settings, name, seed, difficulty, acct.uid, acct.gid)
        used = server_ini.get(server_ini.load(path / "server.ini"), "seed") or seed
        system.audit(user.name, "new-galaxy", f"{name} seed={used} difficulty={difficulty}")
        yield f"Created with seed {used}. Make it the active galaxy and restart the server; the galaxy is generated on that start."


def set_active_galaxy(settings: Settings, user: InvokingUser, name: str) -> list[str]:
    with system.operation_lock(user.name, "set active galaxy"):
        _fresh(settings)
        galaxy.set_active(settings, name)
        if service.quadlet_path(settings).exists():
            acct = _account(settings)
            service.install_unit(settings, acct.uid, acct.gid)
        system.audit(user.name, "active-galaxy", name)
        return ["Restart the server to load the galaxy."]


def backup_galaxy(settings: Settings, user: InvokingUser, name: str | None = None) -> Path:
    with system.operation_lock(user.name, "backup"):
        _fresh(settings)
        path = galaxy.backup(settings, name or settings.active_galaxy)
        system.audit(user.name, "backup", path.name)
        return path


def restore_backup(settings: Settings, user: InvokingUser, archive: Path, name: str) -> Iterator[str]:
    with system.operation_lock(user.name, "restore backup"):
        _fresh(settings)
        running = name == settings.active_galaxy and service.is_active(settings)
        if running:
            yield "Saving and stopping the server"
            service.stop(settings)
        yield f"Restoring {Path(archive).name} into '{name}' (an existing galaxy is backed up first)"
        galaxy.restore(settings, Path(archive), name)
        system.audit(user.name, "restore-backup", f"{Path(archive).name} -> {name}")
        if running:
            yield "Starting the server"
            service.start(settings)
        yield "Done"


def upload_galaxy(settings: Settings, user: InvokingUser, archive: Path, name: str) -> Iterator[str]:
    with system.operation_lock(user.name, "upload galaxy"):
        acct = _account(settings)
        yield f"Uploading {Path(archive).name} as '{name}'"
        galaxy.import_from_home(settings, user, Path(archive), name, acct.uid, acct.gid)
        system.audit(user.name, "upload-galaxy", f"{Path(archive).name} -> {name}")
        yield "Uploaded. Make it the active galaxy and restart to use it."


def download_galaxy(settings: Settings, user: InvokingUser, name: str) -> Path:
    with system.operation_lock(user.name, "download galaxy"):
        path = galaxy.export_to_home(settings, user, name)
        system.audit(user.name, "download-galaxy", f"{name} -> {path}")
        return path


def delete_galaxy(settings: Settings, user: InvokingUser, name: str) -> Path:
    with system.operation_lock(user.name, "delete galaxy"):
        _fresh(settings)
        backup = galaxy.delete(settings, name)
        system.audit(user.name, "delete-galaxy", f"{name} (backup {backup.name})")
        return backup


# --- mods ---------------------------------------------------------------------------------
def add_mod(settings: Settings, user: InvokingUser, id_or_url: str, kind: str = "mods") -> list[str]:
    with system.operation_lock(user.name, "add mod"):
        _fresh(settings)
        _need_stopped_galaxy(settings, settings.active_galaxy, "change the mods of")
        entry = mods.add(settings, id_or_url, kind)
        system.audit(user.name, "add-mod", f"{entry.workshop_id} {kind} {entry.title}")
        return [f"Added {entry.title or entry.workshop_id} ({kind}). The server downloads it at the next start."]


def remove_mod(settings: Settings, user: InvokingUser, workshop_id: str) -> list[str]:
    with system.operation_lock(user.name, "remove mod"):
        _fresh(settings)
        _need_stopped_galaxy(settings, settings.active_galaxy, "change the mods of")
        mods.remove(settings, workshop_id)
        system.audit(user.name, "remove-mod", workshop_id)
        return ["Removed. The change applies at the next start (downloaded files stay on disk)."]


def refresh_mod_titles(settings: Settings, user: InvokingUser) -> list[str]:
    entries = mods.refresh_titles(settings)
    return [f"Updated {len(entries)} title(s) from Steam."]


# --- config -----------------------------------------------------------------------------
def update_tool_settings(settings: Settings, user: InvokingUser, changes: dict[str, Any]) -> list[str]:
    """Change tool settings (ports, name, players ...). Returns notes for the user.
    Secret values are never written to the audit log (only 'changed')."""
    unknown = set(changes) - set(TOOL_SETTINGS)
    if unknown:
        raise ValueError(f"cannot change: {', '.join(sorted(unknown))}")
    with system.operation_lock(user.name, "change settings"):
        _fresh(settings)
        before = dataclasses.replace(settings)
        for key, value in changes.items():
            setattr(settings, key, value)
        try:
            config.save_settings(settings)
        except ValueError:
            for key in changes:
                setattr(settings, key, getattr(before, key))
            raise
        changed = [k for k in changes if getattr(before, k) != getattr(settings, k)]
        notes: list[str] = []
        if _UNIT_SETTINGS & set(changed) and service.quadlet_path(settings).exists():
            acct = _account(settings)
            service.install_unit(settings, acct.uid, acct.gid)
            notes.append("Restart the server to apply this.")
            if {"port", "rcon_port"} & set(changed):
                notes.append("Open the new game port (TCP + UDP) in your firewall and tell players the new address. "
                             "The ports 27003, 27020 and 27021 (UDP) cannot be changed.")
        system.audit(user.name, "settings",
                     ",".join(f"{k}=changed" if k in _SECRET else f"{k}={getattr(settings, k)}" for k in changed)
                     or "no changes")
        return notes


def save_server_ini(settings: Settings, user: InvokingUser, changes: dict[str, str],
                    advanced: bool = False) -> list[str]:
    with system.operation_lock(user.name, "server.ini"):
        _fresh(settings)
        _need_stopped_galaxy(settings, settings.active_galaxy, "edit server.ini of")
        acct = _account(settings)
        path = settings.galaxy_dir / "server.ini"
        server_ini.save(path, server_ini.apply(server_ini.load(path), changes, advanced), acct.uid, acct.gid)
        system.audit(user.name, "server-ini", ",".join(sorted(k if k not in server_ini.SECRET_KEYS else f"{k}(secret)"
                                                              for k in changes)))
        return ["Saved. The changes apply at the next start."]


def regenerate_rcon_password(settings: Settings, user: InvokingUser) -> list[str]:
    with system.operation_lock(user.name, "rcon password"):
        _fresh(settings)
        _need_stopped_galaxy(settings, settings.active_galaxy, "change the RCON password of")
        acct = _account(settings)
        server_ini.ensure_rcon(settings.galaxy_dir / "server.ini", acct.uid, acct.gid, regenerate=True)
        system.audit(user.name, "rcon-password", "regenerated")
        return ["New RCON password written to server.ini (never shown)."]


def set_admins(settings: Settings, user: InvokingUser, admins: list) -> list[str]:
    with system.operation_lock(user.name, "admins"):
        _fresh(settings)
        _need_stopped_galaxy(settings, settings.active_galaxy, "change the admins of")
        parsed = [a if isinstance(a, admins_mod.Admin) else admins_mod.Admin(a.get("name", ""), a["steam_id"])
                  for a in admins]
        notes = admins_mod.set_admins(settings, parsed)
        system.audit(user.name, "admins", ",".join(a.steam_id for a in parsed) or "(none)")
        return notes


def save_player_list(settings: Settings, user: InvokingUser, kind: str, ids: list[str]) -> list[str]:
    with system.operation_lock(user.name, kind):
        _fresh(settings)
        _need_stopped_galaxy(settings, settings.active_galaxy, f"change the {kind} of")
        notes = admins_mod.set_players(settings, kind, ids)
        system.audit(user.name, kind, ",".join(ids))
        return notes


def add_tui_user(settings: Settings, user: InvokingUser, name: str) -> None:
    with system.operation_lock(user.name, "add tui user"):
        users.add_tui_user(name)
        system.audit(user.name, "tui-access-add", name)


def remove_tui_user(settings: Settings, user: InvokingUser, name: str) -> None:
    with system.operation_lock(user.name, "remove tui user"):
        users.remove_tui_user(name, acting_user=user.name)
        system.audit(user.name, "tui-access-remove", name)

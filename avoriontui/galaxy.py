"""Galaxies: Avorion's "saves" are folders, not single files.

    <data_dir>/galaxies/<name>/
        server.ini  admin.xml  modconfig.lua  sectors/  players/  alliances/ ...

Backups and transfers use tar.gz archives (settings.backup_format can switch to tar.zst, which needs
the `zstd` program; a .zip is also accepted on upload). Archives
are checked before extraction: exactly one top-level folder, no absolute paths, no '..',
no links/devices, size limit, and a server.ini inside. Extraction goes through a staging
folder next to the galaxies and is renamed into place, so a failed upload never leaves a
half galaxy behind.
"""

import os
import re
import secrets
import shutil
import string
import subprocess
import tarfile
import tempfile
import threading
import time
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import IO

from . import config, files, rcon, server_ini, service, system, users
from .access import InvokingUser
from .config import Settings

MAX_ARCHIVE_BYTES = 20 * 1024 ** 3        # unpacked size limit for uploads/restores
_MAX_MEMBERS = 2_000_000
_SERVER_INI = "server.ini"


@dataclass
class GalaxyInfo:
    name: str
    path: Path
    size: int                 # bytes on disk
    modified: float           # newest file mtime
    seed: str                 # from server.ini ("" if unknown)
    active: bool


def validate_name(name: str) -> None:
    """[A-Za-z0-9_-]{1,64}\\Z, else ValueError."""
    if not config.is_valid_galaxy_name(name):
        raise ValueError("galaxy name: letters, digits, _ and - only (1-64 characters)")


def _dir(settings: Settings, name: str) -> Path:
    validate_name(name)
    return settings.galaxies_dir / name


def _tree_stats(path: Path) -> tuple[int, float]:
    size, newest = 0, 0.0
    stack = [path]
    while stack:
        try:
            with os.scandir(stack.pop()) as it:
                for e in it:
                    st = e.stat(follow_symlinks=False)
                    newest = max(newest, st.st_mtime)
                    if e.is_dir(follow_symlinks=False):
                        stack.append(Path(e.path))
                    else:
                        size += st.st_size
        except OSError:
            continue
    return size, newest


def list_galaxies(settings: Settings) -> list[GalaxyInfo]:
    found: list[GalaxyInfo] = []
    try:
        entries = sorted(os.scandir(settings.galaxies_dir), key=lambda e: e.name)
    except OSError:
        return []
    for e in entries:
        if not e.is_dir(follow_symlinks=False) or not config.is_valid_galaxy_name(e.name):
            continue
        path = Path(e.path)
        size, newest = _tree_stats(path)
        seed = ""
        try:
            seed = server_ini.get(server_ini.load(path / _SERVER_INI), "seed") or ""
        except OSError:
            pass
        found.append(GalaxyInfo(e.name, path, size, newest or e.stat(follow_symlinks=False).st_mtime,
                                seed, e.name == settings.active_galaxy))
    return found


def _account(uid: int | None, gid: int | None, settings: Settings) -> tuple[int, int]:
    if uid is None or gid is None:
        acct = users.get_service_account(settings.service_user)
        return acct.uid, acct.gid
    return uid, gid


def _random_seed() -> str:
    return "".join(secrets.choice(string.ascii_lowercase + string.digits) for _ in range(10))


def create_galaxy(settings: Settings, name: str, seed: str = "", difficulty: int = 0,
                  uid: int | None = None, gid: int | None = None) -> Path:
    """Make the folder with a server.ini preset (rcon password, seed); the server
    generates the galaxy on its first start with GALAXY=<name>."""
    path = _dir(settings, name)
    if re.search(r"[\x00-\x1f\x7f]", seed) or len(seed) > 64:
        raise ValueError("seed: at most 64 characters, one line")
    if not isinstance(difficulty, int) or isinstance(difficulty, bool) or not -3 <= difficulty <= 3:
        raise ValueError("difficulty must be a whole number from -3 to 3")
    uid, gid = _account(uid, gid, settings)
    if path.exists():
        raise FileExistsError(f"galaxy {name!r} already exists")
    settings.galaxies_dir.mkdir(parents=True, exist_ok=True)
    path.mkdir(mode=0o750)
    try:
        os.chown(path, uid, gid)
        os.chmod(path, 0o750)
        ini = path / _SERVER_INI
        server_ini.ensure_rcon(ini, uid, gid)
        lines = server_ini.load(ini)
        # the game uses seed 0 when the key is missing, so "random" has to be drawn here
        server_ini.put(lines, "Game", "Seed", seed or _random_seed())
        if difficulty:
            server_ini.put(lines, "Game", "Difficulty", str(difficulty))
        server_ini.save(ini, lines, uid, gid)
    except BaseException:
        shutil.rmtree(path, ignore_errors=True)
        raise
    return path


def set_active(settings: Settings, name: str) -> None:
    """Change settings.active_galaxy (the unit is re-rendered by ops; a restart is needed)."""
    path = _dir(settings, name)
    if not path.is_dir():
        raise FileNotFoundError(f"no galaxy named {name!r}")
    previous = settings.active_galaxy
    settings.active_galaxy = name
    try:
        config.save_settings(settings)
    except BaseException:
        settings.active_galaxy = previous
        raise


# --- archives -------------------------------------------------------------------------

def _is_running_galaxy(settings: Settings, name: str) -> bool:
    return name == settings.active_galaxy and service.is_active(settings)


def _tar_add_filter(info: tarfile.TarInfo) -> tarfile.TarInfo | None:
    if not (info.isfile() or info.isdir()):
        return None                       # skip sockets, links, devices
    info.uid = info.gid = 0
    info.uname = info.gname = ""
    return info


def _backup_re(name: str) -> re.Pattern:
    return re.compile(rf"^{re.escape(name)}-\d{{8}}-\d{{6}}(-\d+)?\.tar\.(gz|zst)\Z")


_ZSTD_MAGIC = b"\x28\xb5\x2f\xfd"


def _need_zstd() -> str:
    exe = shutil.which("zstd")
    if not exe:
        raise system.CommandError("tar.zst needs the 'zstd' program on the host (e.g. 'apt install zstd'), "
                                  "or set backup_format to tar.gz")
    return exe


def _write_archive(src: Path, dest: Path, arcname: str) -> None:
    """Write dest as tar.gz or tar.zst, chosen by dest's name."""
    fd, tmp = tempfile.mkstemp(dir=dest.parent, prefix=".archive-", suffix=".part")
    try:
        if dest.name.endswith(".tar.zst"):
            with os.fdopen(fd, "wb") as out:
                proc = subprocess.Popen([_need_zstd(), "-q", "-T0", "-c"], stdin=subprocess.PIPE, stdout=out)
                try:
                    with tarfile.open(fileobj=proc.stdin, mode="w|") as tar:
                        tar.add(src, arcname=arcname, recursive=True, filter=_tar_add_filter)
                finally:
                    proc.stdin.close()
                    code = proc.wait()
                if code != 0:
                    raise system.CommandError(f"zstd failed with exit code {code}")
        else:
            with os.fdopen(fd, "wb") as out, tarfile.open(fileobj=out, mode="w:gz") as tar:
                tar.add(src, arcname=arcname, recursive=True, filter=_tar_add_filter)
        os.chmod(tmp, 0o600)
        os.replace(tmp, dest)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _unique(dest_dir: Path, base: str, ext: str) -> Path:
    dest, n = dest_dir / f"{base}{ext}", 1
    while dest.exists():
        n += 1
        dest = dest_dir / f"{base}-{n}{ext}"
    return dest


def backup(settings: Settings, name: str) -> Path:
    """tar.gz into backup_dir/<name>-<timestamp>.tar.gz. If it is the running galaxy,
    RCON /save first. Old backups of this galaxy are pruned to keep_backups."""
    src = _dir(settings, name)
    if not src.is_dir():
        raise FileNotFoundError(f"no galaxy named {name!r}")
    if _is_running_galaxy(settings, name):
        try:
            rcon.save_now(settings)
            time.sleep(2)
        except (rcon.RconError, OSError):
            pass                          # RCON off: the backup still works, it may just be a little older
    settings.backup_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(settings.backup_dir, 0o700)
    dest = _unique(settings.backup_dir, f"{name}-{time.strftime('%Y%m%d-%H%M%S')}", "." + settings.backup_format)
    _write_archive(src, dest, name)
    for old in list_backups(settings, name)[settings.keep_backups:]:
        try:
            old.unlink()
        except OSError:
            pass
    return dest


def backup_all(settings: Settings) -> list[Path]:
    return [backup(settings, g.name) for g in list_galaxies(settings)]


def list_backups(settings: Settings, name: str | None = None) -> list[Path]:
    """Newest first."""
    pattern = _backup_re(name) if name else re.compile(r"^[A-Za-z0-9_-]{1,64}-\d{8}-\d{6}(-\d+)?\.tar\.(gz|zst)\Z")
    try:
        found = [p for p in settings.backup_dir.iterdir() if p.is_file() and pattern.match(p.name)]
    except OSError:
        return []
    return sorted(found, key=lambda p: (p.stat().st_mtime_ns, p.name), reverse=True)


def _unzstd(fh: IO[bytes], limit: int = MAX_ARCHIVE_BYTES + (1 << 20)) -> IO[bytes]:
    """Decompress a zstd stream into a temp file (size-limited), returned rewound.

    The input is fed through a pipe by a thread (never by sharing the file descriptor with
    the child: that would move the caller's file offset behind its back).
    """
    out = tempfile.TemporaryFile()
    proc = subprocess.Popen([_need_zstd(), "-dc"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL)

    def feed() -> None:
        try:
            while chunk := fh.read(1 << 20):
                proc.stdin.write(chunk)
        except (OSError, ValueError):
            pass
        finally:
            try:
                proc.stdin.close()
            except OSError:
                pass

    thread = threading.Thread(target=feed, daemon=True)
    thread.start()
    try:
        total = 0
        while chunk := proc.stdout.read(1 << 20):
            total += len(chunk)
            if total > limit:
                raise ValueError("archive is too large")
            out.write(chunk)
    except BaseException:
        proc.kill()
        out.close()
        raise
    finally:
        proc.stdout.close()
        proc.wait()
        thread.join(timeout=5)
        fh.seek(0)
    if proc.returncode != 0:
        out.close()
        raise ValueError("cannot read archive: zstd could not decompress it")
    out.seek(0)
    return out


class _Archive:
    """Uniform read access to a tar.gz or zip file object, chosen by magic bytes."""

    def __init__(self, fh: IO[bytes]):
        head = fh.read(4)
        fh.seek(0)
        self._plain = None
        self.kind = ("zip" if head[:4] == b"PK\x03\x04" else "tar" if head[:2] == b"\x1f\x8b"
                     else "zst" if head[:4] == _ZSTD_MAGIC else "")
        if not self.kind:
            raise ValueError("unsupported archive: only .tar.gz, .tar.zst and .zip are accepted")
        if self.kind == "zst":
            self._plain = _unzstd(fh)
            fh, self.kind = self._plain, "plain"
        try:
            self._tar = (tarfile.open(fileobj=fh, mode="r:gz" if self.kind == "tar" else "r:")
                         if self.kind in ("tar", "plain") else None)
            self._zip = zipfile.ZipFile(fh) if self.kind == "zip" else None
        except (tarfile.TarError, zipfile.BadZipFile, OSError, EOFError) as exc:
            raise ValueError(f"cannot read archive: {exc}") from exc

    def entries(self):
        """Yield (name, is_dir, size, key) for every entry; raises ValueError on links/devices."""
        if self._tar is not None:
            try:
                for m in self._tar:
                    if not (m.isfile() or m.isdir()):
                        raise ValueError(f"unsupported entry (link or device): {m.name!r}")
                    yield m.name, m.isdir(), m.size, m
            except (tarfile.TarError, EOFError, OSError) as exc:
                raise ValueError(f"cannot read archive: {exc}") from exc
        else:
            for zi in self._zip.infolist():
                mode = (zi.external_attr >> 16) & 0o170000
                if mode not in (0, 0o100000, 0o040000):
                    raise ValueError(f"unsupported entry (link or device): {zi.filename!r}")
                yield zi.filename, zi.is_dir(), zi.file_size, zi

    def open(self, key):
        return self._tar.extractfile(key) if self._tar is not None else self._zip.open(key)


def _scan(archive: _Archive, max_bytes: int) -> tuple[str, list]:
    top: str | None = None
    total = count = 0
    has_ini = False
    members = []
    for name, is_dir, size, key in archive.entries():
        parts = Path(name.rstrip("/")).parts
        if not parts or name.startswith("/") or ".." in parts or "\0" in name:
            raise ValueError(f"unsafe path in archive: {name!r}")
        if top is None:
            top = parts[0]
        elif parts[0] != top:
            raise ValueError("the archive must contain exactly one top-level folder")
        if len(parts) == 1 and not is_dir:
            raise ValueError("the archive must contain one top-level folder, not loose files")
        count += 1
        total += size
        if count > _MAX_MEMBERS or total > max_bytes:
            raise ValueError("archive is too large")
        if parts[1:] == (_SERVER_INI,) and not is_dir:
            has_ini = True
        members.append((parts, is_dir, key))
    if top is None:
        raise ValueError("the archive is empty")
    if not config.is_valid_galaxy_name(top):
        raise ValueError(f"top-level folder {top!r} is not a valid galaxy name")
    if not has_ini:
        raise ValueError("this does not look like an Avorion galaxy (no server.ini)")
    return top, members


def check_fileobj(fh: IO[bytes], max_bytes: int = MAX_ARCHIVE_BYTES) -> str:
    """Validate an archive; returns its top-level folder name (ValueError if unusable)."""
    return _scan(_Archive(fh), max_bytes)[0]


def check_archive(archive: Path, max_bytes: int = MAX_ARCHIVE_BYTES) -> str:
    with open(archive, "rb") as fh:
        return check_fileobj(fh, max_bytes)


def _extract(archive_path: Path, settings: Settings, uid: int, gid: int, new_name: str,
             max_bytes: int = MAX_ARCHIVE_BYTES) -> Path:
    """Unpack into a staging folder beside the galaxies and return it (caller renames)."""
    settings.galaxies_dir.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(dir=settings.galaxies_dir, prefix=".import-"))
    try:
        with open(archive_path, "rb") as fh:
            arc = _Archive(fh)
            _, members = _scan(arc, max_bytes)
            fh.seek(0)
            arc = _Archive(fh)
            written = 0
            for name, is_dir, size, key in arc.entries():
                parts = Path(name.rstrip("/")).parts[1:]
                target = staging.joinpath(*parts) if parts else staging
                if is_dir or not parts:
                    target.mkdir(parents=True, exist_ok=True)
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                with arc.open(key) as src, open(target, "wb") as out:
                    while chunk := src.read(1 << 20):
                        written += len(chunk)
                        if written > max_bytes:
                            raise ValueError("archive is too large")
                        out.write(chunk)
        for path in [staging, *staging.rglob("*")]:
            os.chown(path, uid, gid, follow_symlinks=False)
            os.chmod(path, 0o750 if path.is_dir() else 0o640)
        return staging
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise


def _install_staging(settings: Settings, staging: Path, name: str, replace: bool) -> Path:
    dest = _dir(settings, name)
    if dest.exists():
        if not replace:
            shutil.rmtree(staging, ignore_errors=True)
            raise FileExistsError(f"galaxy {name!r} already exists")
        old = settings.galaxies_dir / f".old-{name}-{os.getpid()}"
        os.replace(dest, old)
        try:
            os.replace(staging, dest)
        except BaseException:
            os.replace(old, dest)
            raise
        shutil.rmtree(old, ignore_errors=True)
    else:
        os.replace(staging, dest)
    return dest


def restore(settings: Settings, archive: Path, name: str, uid: int | None = None,
            gid: int | None = None) -> Path:
    """Extract one of this tool's backups into a new or (stopped) existing galaxy;
    an existing folder is backed up first."""
    archive = Path(archive)
    validate_name(name)
    if archive.parent != settings.backup_dir or archive not in list_backups(settings):
        raise ValueError("not one of this tool's backups")
    if _is_running_galaxy(settings, name):
        raise system.CommandError("stop the server before restoring the active galaxy")
    uid, gid = _account(uid, gid, settings)
    staging = _extract(archive, settings, uid, gid, name)
    try:
        if _dir(settings, name).exists():
            backup(settings, name)
        return _install_staging(settings, staging, name, replace=True)
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise


def import_from_home(settings: Settings, user: InvokingUser, archive: Path, name: str, uid: int | None = None,
                     gid: int | None = None) -> Path:
    """Upload: copy from the user's home (files.py), check, extract, chown to the service user.
    Never overwrites an existing galaxy."""
    validate_name(name)
    uid, gid = _account(uid, gid, settings)
    if _dir(settings, name).exists():
        raise FileExistsError(f"galaxy {name!r} already exists")
    settings.backup_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(settings.backup_dir, 0o700)
    tmpdir = Path(tempfile.mkdtemp(dir=settings.backup_dir, prefix=".upload-"))
    try:
        staged, _ = files.copy_into_server(user, archive, tmpdir, os.geteuid(), os.getegid(), check_fileobj)
        staging = _extract(staged, settings, uid, gid, name)
        return _install_staging(settings, staging, name, replace=False)
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


def export_to_home(settings: Settings, user: InvokingUser, name: str) -> Path:
    """Download: archive the galaxy into ~/avorion-galaxies/ owned by the user."""
    src = _dir(settings, name)
    if not src.is_dir():
        raise FileNotFoundError(f"no galaxy named {name!r}")
    if _is_running_galaxy(settings, name):
        try:
            rcon.save_now(settings)
            time.sleep(2)
        except (rcon.RconError, OSError):
            pass
    with tempfile.TemporaryDirectory(dir=settings.data_dir, prefix=".export-") as tmp:
        tmp_path = Path(tmp)
        os.chmod(tmp_path, 0o700)
        archive = tmp_path / f"{name}-{time.strftime('%Y%m%d-%H%M%S')}.{settings.backup_format}"
        _write_archive(src, archive, name)
        return files.copy_to_home(user, archive, "avorion-galaxies", archive.name)


def delete(settings: Settings, name: str) -> Path:
    """Refuses the active galaxy; makes a final backup, then removes the folder."""
    path = _dir(settings, name)
    if name == settings.active_galaxy:
        raise ValueError("the active galaxy cannot be deleted; make another one active first")
    if not path.is_dir():
        raise FileNotFoundError(f"no galaxy named {name!r}")
    kept = backup(settings, name)
    shutil.rmtree(path)
    return kept

"""Paths, constants and the persisted tool settings (/etc/avoriontui/config.json).

Other modules must read paths as ``config.LOG_FILE`` (attribute access, not
``from .config import LOG_FILE``) so tests can redirect them.
Load/save/validation copied from factorioTUI and adapted to Avorion.
"""

import dataclasses
import json
import logging
import os
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger(__name__)

# --- fixed locations of the tool itself ------------------------------------
APP_NAME = "avoriontui"
APP_INSTALL_DIR = Path("/opt/avorionTUI")              # where install.sh puts this repo
CONFIG_FILE = Path("/etc/avoriontui/config.json")      # persisted Settings
LOG_FILE = Path("/var/log/avoriontui/audit.log")       # who did what, when
APP_LOG_FILE = Path("/var/log/avoriontui/app.log")     # debug log of the tool itself
LOCK_FILE = Path("/run/avoriontui/operation.lock")     # one mutating op at a time
MOD_CACHE_FILE = Path("/var/cache/avoriontui/workshop.json")   # workshop titles (public data)
ACCESS_GROUP = "avoriontui"                            # group allowed to use the tool
ADMIN_GROUPS = ("sudo", "wheel")                       # also allowed

# --- container / systemd ---------------------------------------------------
DEFAULT_IMAGE_NAME = "localhost/avoriontui/avorion"     # tag = <branch>-<buildid>
STEAMCMD_IMAGE = "localhost/avoriontui/steamcmd"
CONTAINER_BUILD_DIR = APP_INSTALL_DIR / "container"
QUADLET_DIR = Path("/etc/containers/systemd")
SYSTEMD_DIR = Path("/etc/systemd/system")               # for the auto-update timer
CONTAINER_DATA_MOUNT = "/avorion"
CONTAINER_GAME_PORT = 27000                             # tcp + udp, configurable
FIXED_UDP_PORTS = (27003, 27020, 27021)                 # query / steam query / steam: not configurable
CONTAINER_RCON_PORT = 27015

# --- steam -------------------------------------------------------------------
STEAM_APP_ID = 565060                                   # Avorion Dedicated Server
STEAM_GAME_APP_ID = 445220                              # the game (workshop items belong to it)
STEAM_WORKSHOP_DETAILS_URL = "https://api.steampowered.com/ISteamRemoteStorage/GetPublishedFileDetails/v1/"
STEAM_WORKSHOP_QUERY_URL = "https://api.steampowered.com/IPublishedFileService/QueryFiles/v1/"
BRANCHES = ("public", "beta")                           # PLAN: verify branch names via app_info
BACKUP_FORMATS = ("tar.gz", "tar.zst")                  # tar.zst needs the `zstd` program on the host

_NAME_RE = re.compile(r"^[a-z_][a-z0-9_-]{0,31}\Z")
_GALAXY_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}\Z")
_BUILD_RE = re.compile(r"^\d{1,12}\Z")


@dataclass
class Settings:
    service_user: str = "avorion"
    service_name: str = "avorion"
    data_dir: Path = Path("/opt/avorion")
    image_name: str = DEFAULT_IMAGE_NAME
    branch: str = "public"                 # steam branch
    pinned_build: str = ""                 # "" = follow newest build of the branch
    installed_build: str = ""              # build id baked into the image in use
    active_galaxy: str = "avorion_galaxy"
    port: int = CONTAINER_GAME_PORT
    rcon_port: int = CONTAINER_RCON_PORT
    backup_format: str = "tar.gz"          # or "tar.zst"
    keep_backups: int = 10
    keep_images: int = 3
    auto_update: bool = False
    steam_web_api_key: str = ""            # optional, only for workshop search (secret)

    @property
    def galaxies_dir(self) -> Path:
        return self.data_dir / "galaxies"

    @property
    def galaxy_dir(self) -> Path:
        return self.galaxies_dir / self.active_galaxy

    @property
    def home_dir(self) -> Path:
        """HOME of the game process: it wants a writable home (the container user has no passwd entry)."""
        return self.data_dir / "home"

    @property
    def backup_dir(self) -> Path:
        return self.data_dir / "backups"

    @property
    def image_ref(self) -> str:
        return f"{self.image_name}:{self.branch}-{self.installed_build}"

    @property
    def unit_name(self) -> str:
        return f"{self.service_name}.service"


def validate_settings(s: Settings) -> list[str]:
    """Return a list of problems (empty = valid).

    These values end up in unit files, paths and command lines, so they are
    checked strictly instead of being escaped.
    """
    problems: list[str] = []
    if not _NAME_RE.match(s.service_user):
        problems.append(f"service_user {s.service_user!r} is not a valid unix user name")
    if not _NAME_RE.match(s.service_name):
        problems.append(f"service_name {s.service_name!r} must match [a-z0-9_-], max 32 chars")
    if not Path(s.data_dir).is_absolute() or str(s.data_dir) in ("/", "/etc", "/usr", "/var", "/home"):
        problems.append(f"data_dir {str(s.data_dir)!r} must be a dedicated absolute directory")
    if not re.match(r"^[a-z0-9./:_-]+\Z", s.image_name):
        problems.append("image_name contains unsupported characters")
    if s.branch not in BRANCHES:
        problems.append(f"branch must be one of {BRANCHES}")
    for name in ("pinned_build", "installed_build"):
        if getattr(s, name) and not _BUILD_RE.match(getattr(s, name)):
            problems.append(f"{name} must be a Steam build id (digits)")
    if not _GALAXY_RE.match(s.active_galaxy):
        problems.append("active_galaxy may only contain letters, digits, _ and -")
    for name in ("port", "rcon_port"):
        v = getattr(s, name)
        if isinstance(v, bool) or not isinstance(v, int) or not 1024 <= v <= 65535:
            problems.append(f"{name} must be 1024-65535")
        elif v in FIXED_UDP_PORTS:
            problems.append(f"{name} must not be one of the fixed Avorion ports {FIXED_UDP_PORTS}")
    if s.port == s.rcon_port:
        problems.append("port and rcon_port must differ")
    if s.backup_format not in BACKUP_FORMATS:
        problems.append(f"backup_format must be one of {BACKUP_FORMATS}")
    if not re.match(r"^[A-Za-z0-9]{0,64}\Z", s.steam_web_api_key):
        problems.append("steam_web_api_key contains unsupported characters")
    if s.keep_backups < 1 or s.keep_images < 1:
        problems.append("keep_backups and keep_images must be >= 1")
    return problems


def is_valid_galaxy_name(name: str) -> bool:
    return bool(_GALAXY_RE.match(name))


def load_settings(path: Path | None = None) -> Settings:
    """Load settings from JSON, falling back to defaults (unknown/wrong-typed keys are ignored)."""
    path = Path(path) if path else CONFIG_FILE
    defaults = Settings()
    try:
        raw = json.loads(path.read_text())
    except FileNotFoundError:
        return defaults
    except (OSError, ValueError) as exc:
        log.error("cannot read %s (%s); using defaults", path, exc)
        return defaults
    if not isinstance(raw, dict):
        log.error("%s does not contain a JSON object; using defaults", path)
        return defaults

    known = {f.name for f in dataclasses.fields(Settings)}
    values: dict = {}
    for key, value in raw.items():
        if key not in known:
            log.warning("ignoring unknown setting %r in %s", key, path)
            continue
        default = getattr(defaults, key)
        if isinstance(default, Path):
            if isinstance(value, str):
                values[key] = Path(value)
            continue
        # bool is a subclass of int: don't let True pass as a port number
        if isinstance(default, bool) != isinstance(value, bool) or not isinstance(value, type(default)):
            log.warning("ignoring setting %r with wrong type in %s", key, path)
            continue
        values[key] = value
    return Settings(**values)


def save_settings(settings: Settings, path: Path | None = None) -> None:
    """Persist settings atomically, mode 0600 (holds the optional API key)."""
    problems = validate_settings(settings)
    if problems:
        raise ValueError("; ".join(problems))
    path = Path(path) if path else CONFIG_FILE
    data = {k: (str(v) if isinstance(v, Path) else v)
            for k, v in dataclasses.asdict(settings).items()}
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o750)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".config-", suffix=".tmp")
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w") as fh:
            json.dump(data, fh, indent=2, sort_keys=True)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise

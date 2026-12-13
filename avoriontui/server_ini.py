"""Read and write a galaxy's server.ini.

Avorion writes the file itself (on first start) and may rewrite it, so we:
- parse it line based, keep comments, order, case and keys we do not know,
- only change keys that already exist (key names are matched case-insensitively),
- never edit it while the server runs (changes apply on restart anyway).

The names in EDITABLE were checked against the readme of a real server (2.5.13). A key that
is not in the file is reported instead of invented.
"""

import logging
import os
import re
import secrets
import tempfile
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger(__name__)
_SECTION_RE = re.compile(r"^\s*\[([^\]\r\n]*)\]\s*$")
_KEY_RE = re.compile(r"^(\s*)([^\s=;#\[][^=]*?)(\s*=\s*)(.*?)(\s*)$")
_VALUE_BAD = re.compile(r"[\x00-\x1f\x7f]")

# lowercase key -> type, checked against the `server.ini - readme.txt` of a real 2.5.13 server.
# Only keys that already exist in the file are edited (the server writes them all on first start).
EDITABLE: dict[str, type] = {
    # [Administration]
    "name": str,
    "description": str,
    "password": str,
    "maxplayers": int,
    "pausable": bool,
    "accesslistmode": str,                 # Whitelist / Blacklist; the lists are whitelist.txt / blacklist.txt
    # [Game]
    "motd": str,
    "difficulty": float,
    "seed": str,                           # changing it on a running galaxy can break saves
    "collisiondamage": float,
    "playertoplayerdamage": bool,
    "samestartsector": bool,
    # [Networking]
    "islisted": bool,
    # [System]
    "saveinterval": int,
    "backups": bool,                       # the game's own hourly backups (~/.avorion/backups)
}
RANGES: dict[str, tuple[float, float]] = {
    "maxplayers": (1, 128), "difficulty": (-3, 3), "collisiondamage": (0, 1), "saveinterval": (30, 86400),
}
CHOICES: dict[str, tuple[str, ...]] = {"accesslistmode": ("Whitelist", "Blacklist")}
SECRET_KEYS = ("rconPassword", "password")   # never prefilled in the TUI
RCON_KEY = "rconPassword"
RCON_SECTION = "Networking"      # the server only reads rconPassword/rconPort inside [Networking]
_BOOLS = {"true": "true", "false": "false", "1": "true", "0": "false", "yes": "true", "no": "false"}


@dataclass
class IniLine:
    section: str
    key: str | None
    value: str | None
    raw: str                  # original text, written back unchanged if not edited


def parse(text: str) -> list[IniLine]:
    lines: list[IniLine] = []
    section = ""
    for raw in text.splitlines():
        m = _SECTION_RE.match(raw)
        if m:
            section = m.group(1).strip()
            lines.append(IniLine(section, None, None, raw))
            continue
        k = _KEY_RE.match(raw)
        if k:
            lines.append(IniLine(section, k.group(2), k.group(4), raw))
        else:
            lines.append(IniLine(section, None, None, raw))
    return lines


def load(path: Path) -> list[IniLine]:
    return parse(Path(path).read_text(encoding="utf-8", errors="replace"))


def read_values(path: Path) -> dict[str, str]:
    """All key/value pairs, keys lowercased ({} if the file is missing); for display only."""
    try:
        lines = load(path)
    except OSError:
        return {}
    return {line.key.lower(): line.value or "" for line in lines if line.key is not None}


def render(lines: list[IniLine]) -> str:
    return "\n".join(line.raw for line in lines) + "\n"


def get(lines: list[IniLine], key: str, section: str | None = None) -> str | None:
    for line in lines:
        if line.key is not None and line.key.lower() == key.lower() \
                and (section is None or line.section.lower() == section.lower()):
            return line.value
    return None


# Keys the advanced view must not change: the tool owns them (Settings, tab Container) or the
# game overwrites them.
LOCKED: dict[str, str] = {
    "port": "the game port is a tool setting (Settings, tab Container)",
    "rcon" "port": "the RCON port is a tool setting (Settings, tab Container)",
    "version": "the game overwrites it on every start",
}
_NUMBER_RE = re.compile(r"-?\d{1,15}(\.\d{1,15})?")


def _kind_of(key: str, lines: list[IniLine] | None, advanced: bool) -> type | None:
    """The value type for `key`: from EDITABLE, else (advanced view) inferred from the current value."""
    kind = EDITABLE.get(key.lower())
    if kind is not None or not advanced:
        return kind
    current = get(lines, key) if lines is not None else None
    if current is None:
        return str
    current = current.strip()
    if current.lower() in ("true", "false"):
        return bool
    if _NUMBER_RE.fullmatch(current):
        return float if "." in current else int
    return str


def validate(changes: dict[str, str], lines: list[IniLine] | None = None, advanced: bool = False) -> list[str]:
    """Problems with the requested values (empty = fine). `advanced` also allows any other
    key of the file, checked as text / number / true-false by its current value."""
    problems: list[str] = []
    for key, value in changes.items():
        low = key.lower()
        if advanced and low in LOCKED:
            problems.append(f"{key}: {LOCKED[low]}")
            continue
        kind = _kind_of(key, lines, advanced)
        if kind is None and low != RCON_KEY.lower():
            problems.append(f"{key}: not an editable setting")
            continue
        if not isinstance(value, str) or _VALUE_BAD.search(value):
            problems.append(f"{key}: must be one line of text")
            continue
        if kind is int and not re.fullmatch(r"-?\d{1,15}", value):
            problems.append(f"{key}: must be a whole number")
        elif kind is float and not _NUMBER_RE.fullmatch(value):
            problems.append(f"{key}: must be a number")
        elif kind in (int, float) and low in RANGES and not RANGES[low][0] <= float(value) <= RANGES[low][1]:
            lo, hi = RANGES[low]
            problems.append(f"{key}: must be {lo:g} to {hi:g}")
        elif low in CHOICES and value.lower() not in {c.lower() for c in CHOICES[low]}:
            problems.append(f"{key}: must be one of {', '.join(CHOICES[low])}")
        elif kind is bool and value.lower() not in _BOOLS:
            problems.append(f"{key}: must be true or false")
    return problems


def apply(lines: list[IniLine], changes: dict[str, str], advanced: bool = False) -> list[IniLine]:
    """Return new lines with the values changed. Keys missing from the file raise ValueError."""
    problems = validate(changes, lines, advanced)
    if problems:
        raise ValueError("; ".join(problems))
    out = list(lines)
    for key, value in changes.items():
        kind = _kind_of(key, lines, advanced)
        if kind is bool:
            value = _BOOLS[value.lower()]
        elif key.lower() in CHOICES:
            value = next(c for c in CHOICES[key.lower()] if c.lower() == value.lower())
        for i, line in enumerate(out):
            if line.key is not None and line.key.lower() == key.lower():
                m = _KEY_RE.match(line.raw)
                indent, name, eq = (m.group(1), m.group(2), m.group(3)) if m else ("", line.key, "=")
                out[i] = IniLine(line.section, line.key, value, f"{indent}{name}{eq}{value}")
                break
        else:
            raise ValueError(f"{key} is not in server.ini yet (start the server once so it writes the file)")
    return out


def save(path: Path, lines: list[IniLine], uid: int, gid: int) -> None:
    """Atomic write, mode 0640 (holds the rcon password), owned by the service user."""
    _write(Path(path), render(lines), uid, gid)


def _write(path: Path, text: str, uid: int, gid: int) -> None:
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".server.ini.", suffix=".tmp")
    try:
        os.fchmod(fd, 0o640)
        os.fchown(fd, uid, gid)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def new_password() -> str:
    return secrets.token_urlsafe(24).replace("-", "a").replace("_", "b")   # [A-Za-z0-9] only: no quoting issues


def rcon_state(path: Path) -> str:
    """'set', 'empty' (key without value), 'missing' (key not in the file), 'misplaced' (key
    outside [Networking], where the server ignores it) or 'no-file'.
    Logged around starts to see whether the server keeps a pre-seeded RCON password."""
    path = Path(path)
    if not path.exists():
        return "no-file"
    lines = load(path)
    value = get(lines, RCON_KEY)
    if value is None:
        return "missing"
    if not any(l.key and l.key.lower() == RCON_KEY.lower() and l.section.lower() == RCON_SECTION.lower()
               for l in lines):
        return "misplaced"
    return "set" if value else "empty"


def put(lines: list[IniLine], section: str, key: str, value: str) -> None:
    """Set `key` inside `section` (in place): replace it there, else add it at the end of the
    section, else add the section at the end of the file."""
    for i, line in enumerate(lines):
        if line.key and line.key.lower() == key.lower() and line.section.lower() == section.lower():
            lines[i] = IniLine(line.section, line.key, value, f"{line.key}={value}")
            return
    head = next((i for i, l in enumerate(lines)
                 if l.key is None and (m := _SECTION_RE.match(l.raw)) and m.group(1).strip().lower() == section.lower()),
                None)
    if head is None:
        if lines and lines[-1].raw.strip():
            lines.append(IniLine(lines[-1].section, None, None, ""))
        lines.append(IniLine(section, None, None, f"[{section}]"))
        lines.append(IniLine(section, key, value, f"{key}={value}"))
        return
    end = next((i for i in range(head + 1, len(lines)) if _SECTION_RE.match(lines[i].raw)), len(lines))
    while end > head + 1 and not lines[end - 1].raw.strip():
        end -= 1
    lines.insert(end, IniLine(lines[head].section, key, value, f"{key}={value}"))


def ensure_rcon(path: Path, uid: int, gid: int, regenerate: bool = False) -> str:
    """Make sure [Networking] has a random rconPassword (kept if already there, unless
    `regenerate`); a key found elsewhere is moved there, because the server ignores it
    outside that section. Returns the password.

    A missing server.ini is created with just that section: the server fills in the rest
    on its first start (VERIFY that it accepts a pre-seeded file, QUESTIONS.md).
    """
    path = Path(path)
    lines = load(path) if path.exists() else []
    rk, sec = RCON_KEY.lower(), RCON_SECTION.lower()
    current = get(lines, RCON_KEY)
    in_place = any(l.key and l.key.lower() == rk and l.section.lower() == sec for l in lines)
    if current and in_place and not regenerate:
        log.info("server.ini %s: rconPassword already set, kept", path)
        return current
    password = current if (current and not regenerate) else new_password()
    lines = [l for l in lines if not (l.key and l.key.lower() == rk and l.section.lower() != sec)]
    put(lines, RCON_SECTION, RCON_KEY, password)
    path.parent.mkdir(parents=True, exist_ok=True)
    log.info("server.ini %s: writing a %s rconPassword in [%s] (%d lines kept)", path,
             "new" if regenerate else "moved" if current else "pre-seeded", RCON_SECTION, len(lines) - 1)
    save(path, lines, uid, gid)
    return password

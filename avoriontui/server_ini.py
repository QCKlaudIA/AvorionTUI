"""Read and write a galaxy's server.ini.

Avorion writes the file itself (on first start) and may rewrite it, so we:
- parse it line based, keep comments, order, case and keys we do not know,
- only change keys that already exist (key names are matched case-insensitively),
- never edit it while the server runs (changes apply on restart anyway).

The names in EDITABLE are best guesses and still have to be VERIFIED against a file
the server generated (QUESTIONS.md): until then a key that is not in the file is
reported instead of invented.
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

# lowercase key -> type. VERIFY names against a generated server.ini.
EDITABLE: dict[str, type] = {
    "name": str,
    "description": str,
    "password": str,
    "maxplayers": int,
    "difficulty": str,
    "seed": str,
    "pvp": bool,
    "collisiondamage": float,
    "whitelist": str,                      # comma separated names (VERIFY)
    "blacklist": str,
}
SECRET_KEYS = ("rconPassword", "password")   # never prefilled in the TUI
RCON_KEY = "rconPassword"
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


def validate(changes: dict[str, str]) -> list[str]:
    """Problems with the requested values (empty = fine)."""
    problems: list[str] = []
    for key, value in changes.items():
        kind = EDITABLE.get(key.lower())
        if kind is None and key.lower() != RCON_KEY.lower():
            problems.append(f"{key}: not an editable setting")
            continue
        if not isinstance(value, str) or _VALUE_BAD.search(value):
            problems.append(f"{key}: must be one line of text")
            continue
        if kind is int and not re.fullmatch(r"-?\d{1,9}", value):
            problems.append(f"{key}: must be a whole number")
        elif kind is int and key.lower() == "maxplayers" and not 1 <= int(value) <= 128:
            problems.append(f"{key}: must be 1-128")
        elif kind is float:
            try:
                float(value)
            except ValueError:
                problems.append(f"{key}: must be a number")
        elif kind is bool and value.lower() not in _BOOLS:
            problems.append(f"{key}: must be true or false")
    return problems


def apply(lines: list[IniLine], changes: dict[str, str]) -> list[IniLine]:
    """Return new lines with the values changed. Keys missing from the file raise ValueError."""
    problems = validate(changes)
    if problems:
        raise ValueError("; ".join(problems))
    out = list(lines)
    for key, value in changes.items():
        if EDITABLE.get(key.lower()) is bool:
            value = _BOOLS[value.lower()]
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
    """'set', 'empty' (key without value), 'missing' (key not in the file) or 'no-file'.
    Logged around starts to see whether the server keeps a pre-seeded RCON password."""
    path = Path(path)
    if not path.exists():
        return "no-file"
    value = get(load(path), RCON_KEY)
    return "missing" if value is None else "set" if value else "empty"


def ensure_rcon(path: Path, uid: int, gid: int, regenerate: bool = False) -> str:
    """Set a random rconPassword if it is empty (or `regenerate`); returns the password.

    A missing server.ini is created with just that key: the server fills in the rest on
    its first start (VERIFY that it accepts a pre-seeded file, QUESTIONS.md).
    """
    path = Path(path)
    lines = load(path) if path.exists() else []
    current = get(lines, RCON_KEY)
    if current and not regenerate:
        log.info("server.ini %s: rconPassword already set, kept", path)
        return current
    password = new_password()
    for i, line in enumerate(lines):
        if line.key is not None and line.key.lower() == RCON_KEY.lower():
            lines[i] = IniLine(line.section, line.key, password, f"{line.key}={password}")
            break
    else:
        lines.append(IniLine(lines[-1].section if lines else "", RCON_KEY, password, f"{RCON_KEY}={password}"))
    path.parent.mkdir(parents=True, exist_ok=True)
    log.info("server.ini %s: writing a %s rconPassword (%s)", path,
             "new" if regenerate else "pre-seeded", "file did not exist" if not lines else f"{len(lines)} lines kept")
    save(path, lines, uid, gid)
    return password

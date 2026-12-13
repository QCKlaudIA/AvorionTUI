"""Admins and player lists.

admin.xml lives in the galaxy folder:
    <administrators> <admin name="jay" id="7656119..."/> </administrators>
admin.xml is the only store for admins (the server's own format, no copy in the tool's
settings). Whitelist/blacklist are server.ini keys like the other server options (comma
separated names; the key names are a VERIFY item, see QUESTIONS.md).
"""

import os
import re
import tempfile
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path

from . import server_ini, users
from .config import Settings

_STEAM_ID_RE = re.compile(r"^7656\d{13}\Z")
_NAME_BAD = re.compile(r"[\x00-\x1f\x7f]")


@dataclass
class Admin:
    name: str
    steam_id: str             # Steam64, 17 digits


def validate_steam_id(text: str) -> str:
    text = (text or "").strip()
    if not _STEAM_ID_RE.match(text):
        raise ValueError("a Steam64 id has 17 digits and starts with 7656")
    return text


def read_admin_xml(path: Path) -> list[Admin]:
    """Parsed with xml.etree; documents with a DTD/entities are refused (entity expansion)."""
    try:
        data = Path(path).read_bytes()
    except FileNotFoundError:
        return []
    if len(data) > 1 << 20:
        raise ValueError("admin.xml is unreasonably large")
    if b"<!DOCTYPE" in data.upper() or b"<!ENTITY" in data.upper():
        raise ValueError("admin.xml contains a DTD/entity declaration; refusing to parse it")
    try:
        root = ET.fromstring(data)
    except ET.ParseError as exc:
        raise ValueError(f"admin.xml is not valid XML: {exc}") from exc
    admins: list[Admin] = []
    for el in root.iter("admin"):
        sid = (el.get("id") or "").strip()
        if _STEAM_ID_RE.match(sid):
            admins.append(Admin((el.get("name") or "").strip(), sid))
    return admins


def write_admin_xml(path: Path, admins: list[Admin], uid: int, gid: int) -> None:
    root = ET.Element("administrators")
    seen: set[str] = set()
    for a in admins:
        sid = validate_steam_id(a.steam_id)
        if sid in seen:
            continue
        seen.add(sid)
        name = _NAME_BAD.sub("", a.name)[:64]
        ET.SubElement(root, "admin", {"name": name, "id": sid})
    ET.indent(root) if hasattr(ET, "indent") else None          # Python 3.9+
    text = '<?xml version="1.0" encoding="UTF-8"?>\n' + ET.tostring(root, encoding="unicode") + "\n"
    path = Path(path)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".admin.xml.", suffix=".tmp")
    try:
        os.fchmod(fd, 0o640)
        os.fchown(fd, uid, gid)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def list_admins(settings: Settings) -> list[Admin]:
    return read_admin_xml(settings.galaxy_dir / "admin.xml")


def set_admins(settings: Settings, admins: list[Admin]) -> list[str]:
    """Write the active galaxy's admin.xml (duplicates dropped). The server only reads it at
    start, so a restart is needed. Returns notes for the user."""
    unique: dict[str, Admin] = {}
    for a in admins:
        unique.setdefault(validate_steam_id(a.steam_id), a)
    if not settings.galaxy_dir.is_dir():
        raise FileNotFoundError(f"galaxy {settings.active_galaxy!r} does not exist yet")
    acct = users.get_service_account(settings.service_user)
    write_admin_xml(settings.galaxy_dir / "admin.xml", list(unique.values()), acct.uid, acct.gid)
    return ["Restart the server to apply the new admin list."]


_KINDS = ("whitelist", "blacklist")
_PLAYER_BAD = re.compile(r"[\x00-\x1f\x7f,]")


def _check_kind(kind: str) -> None:
    if kind not in _KINDS:
        raise ValueError(f"kind must be one of {_KINDS}")


def list_players(settings: Settings, kind: str) -> list[str]:
    """Names in the galaxy's server.ini (comma separated); [] if the key or file is missing."""
    _check_kind(kind)
    try:
        value = server_ini.get(server_ini.load(settings.galaxy_dir / "server.ini"), kind)
    except OSError:
        return []
    return [n.strip() for n in (value or "").split(",") if n.strip()]


def set_players(settings: Settings, kind: str, names: list[str]) -> list[str]:
    """Write the list into server.ini (server stopped; applies at the next start)."""
    _check_kind(kind)
    clean = list(dict.fromkeys(n.strip() for n in names if n.strip()))
    for n in clean:
        if _PLAYER_BAD.search(n) or len(n) > 64:
            raise ValueError(f"unusable player name {n!r}")
    acct = users.get_service_account(settings.service_user)
    path = settings.galaxy_dir / "server.ini"
    server_ini.save(path, server_ini.apply(server_ini.load(path), {kind: ",".join(clean)}), acct.uid, acct.gid)
    return ["Saved to server.ini. The change applies at the next start."]

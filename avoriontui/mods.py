"""Workshop mods via modconfig.lua in the galaxy folder.

    modLocation = ""
    forceEnabling = false
    mods = {
        {workshopid = "1819452708"},
    }
    allowed = {
        {id = "1751636748"},
    }

The server downloads listed mods from the Workshop at start and clients get them
automatically. We never execute Lua: the file is read by a small tokenizer/parser for exactly
this shape, and anything else is refused with a message ("modconfig.lua has custom code, edit
it by hand"). Comments are dropped when the file is rewritten; the old file is kept as
modconfig.lua.bak. The file shape is a VERIFY item (QUESTIONS.md).
"""

import json
import logging
import os
import re
import shutil
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from . import config, steam
from .config import Settings

log = logging.getLogger(__name__)

KINDS = ("mods", "allowed")
_KEY_OF_KIND = {"mods": "workshopid", "allowed": "id"}
_MAX_BYTES = 1 << 20
_ID_RE = re.compile(r"^\d{5,12}\Z")


@dataclass
class ModEntry:
    workshop_id: str
    kind: str                 # "mods" (server+client) or "allowed" (client-only allowed)
    title: str = ""           # filled from steam.workshop_details, cached
    downloaded: bool = False  # present in <galaxy>/workshop/content/445220/<id>


@dataclass
class ModConfig:
    mod_location: str = ""
    force_enabling: bool = False
    mods: list[ModEntry] = field(default_factory=list)
    allowed: list[ModEntry] = field(default_factory=list)


class ModConfigError(ValueError):
    pass


def _custom(detail: str) -> ModConfigError:
    return ModConfigError(f"modconfig.lua has custom code ({detail}); edit it by hand")


def modconfig_path(settings: Settings) -> Path:
    return settings.galaxy_dir / "modconfig.lua"


# --- tokenizer / parser --------------------------------------------------------------------

_TOKEN_RE = re.compile(r"""
    (?P<ws>\s+)
  | (?P<comment>--[^\n]*)
  | (?P<string>"(?:[^"\\\n]|\\["\\])*")
  | (?P<ident>[A-Za-z_][A-Za-z0-9_]*)
  | (?P<punct>[={},;])
""", re.VERBOSE)


def _tokens(text: str) -> list[tuple[str, str]]:
    if text.startswith("﻿"):
        text = text[1:]
    if "--[[" in text or "--[=" in text:
        raise _custom("block comment")
    out: list[tuple[str, str]] = []
    pos = 0
    while pos < len(text):
        m = _TOKEN_RE.match(text, pos)
        if not m:
            raise _custom(f"unexpected {text[pos:pos + 12]!r}")
        pos = m.end()
        kind = m.lastgroup
        if kind in ("ws", "comment"):
            continue
        out.append((kind, m.group()))
    return out


class _Parser:
    def __init__(self, tokens: list[tuple[str, str]]):
        self.t, self.i = tokens, 0

    def peek(self) -> tuple[str, str] | None:
        return self.t[self.i] if self.i < len(self.t) else None

    def take(self, kind: str | None = None, text: str | None = None) -> str:
        tok = self.peek()
        if tok is None or (kind and tok[0] != kind) or (text and tok[1] != text):
            raise _custom("unexpected end" if tok is None else f"unexpected {tok[1]!r}")
        self.i += 1
        return tok[1]

    def string(self) -> str:
        raw = self.take("string")[1:-1]
        return raw.replace('\\"', '"').replace("\\\\", "\\")

    def value(self):
        tok = self.peek()
        if tok is None:
            raise _custom("unexpected end")
        if tok[0] == "string":
            return self.string()
        if tok == ("ident", "true") or tok == ("ident", "false"):
            self.i += 1
            return tok[1] == "true"
        if tok == ("punct", "{"):
            return self.table()
        raise _custom(f"unexpected {tok[1]!r}")

    def table(self) -> list:
        """A list of entries; each entry is a nested table of key = value fields (dict) or a value."""
        self.take("punct", "{")
        items: list = []
        while True:
            tok = self.peek()
            if tok is None:
                raise _custom("unterminated table")
            if tok == ("punct", "}"):
                self.i += 1
                return items
            if tok[0] == "ident" and self.i + 1 < len(self.t) and self.t[self.i + 1] == ("punct", "="):
                key = self.take("ident")
                self.take("punct", "=")
                items.append((key, self.value()))
            else:
                items.append(self.value())
            nxt = self.peek()
            if nxt and nxt[0] == "punct" and nxt[1] in ",;":
                self.i += 1

    def parse(self) -> dict:
        result: dict = {}
        while self.peek() is not None:
            key = self.take("ident")
            self.take("punct", "=")
            if key in result:
                raise _custom(f"{key} defined twice")
            result[key] = self.value()
            if self.peek() == ("punct", ";"):
                self.i += 1
        return result


def _entries(raw, kind: str) -> list[ModEntry]:
    if not isinstance(raw, list):
        raise _custom(f"{kind} is not a table")
    want = _KEY_OF_KIND[kind]
    out: list[ModEntry] = []
    for item in raw:
        if not isinstance(item, list) or len(item) != 1 or not isinstance(item[0], tuple) or item[0][0] != want:
            raise _custom(f"unsupported entry in {kind}")
        wid = item[0][1]
        if not isinstance(wid, str) or not _ID_RE.match(wid):
            raise ModConfigError(f"{kind}: {wid!r} is not a Workshop id")
        out.append(ModEntry(wid, kind))
    return out


def parse(text: str) -> ModConfig:
    if len(text) > _MAX_BYTES:
        raise ModConfigError("modconfig.lua is unreasonably large")
    data = _Parser(_tokens(text)).parse()
    unknown = set(data) - {"modLocation", "forceEnabling", "mods", "allowed"}
    if unknown:
        raise _custom(f"unknown setting {sorted(unknown)[0]}")
    loc = data.get("modLocation", "")
    force = data.get("forceEnabling", False)
    if not isinstance(loc, str) or not isinstance(force, bool):
        raise _custom("modLocation must be a string and forceEnabling true/false")
    return ModConfig(loc, force, _entries(data.get("mods", []), "mods"), _entries(data.get("allowed", []), "allowed"))


def _lua_string(value: str) -> str:
    if any(ord(c) < 32 for c in value):
        raise ModConfigError("control characters are not allowed in modLocation")
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def render(cfg: ModConfig) -> str:
    lines = [f"modLocation = {_lua_string(cfg.mod_location)}",
             f"forceEnabling = {'true' if cfg.force_enabling else 'false'}", "mods = {"]
    for e in cfg.mods:
        lines.append(f'    {{workshopid = "{e.workshop_id}"}},')
    lines += ["}", "allowed = {"]
    for e in cfg.allowed:
        lines.append(f'    {{id = "{e.workshop_id}"}},')
    lines += ["}", ""]
    return "\n".join(lines)


# --- cache of titles (public data) -----------------------------------------------------------

def _read_cache() -> dict[str, dict]:
    try:
        raw = json.loads(config.MOD_CACHE_FILE.read_text())
    except (OSError, ValueError):
        return {}
    return raw if isinstance(raw, dict) else {}


def _write_cache(cache: dict[str, dict]) -> None:
    path = config.MOD_CACHE_FILE
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".workshop-", suffix=".tmp")
        with os.fdopen(fd, "w") as fh:
            json.dump(cache, fh)
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    except OSError as exc:
        log.warning("cannot write the workshop title cache: %s", exc)


def _remember(items: list[steam.WorkshopItem]) -> None:
    if items:
        cache = _read_cache()
        for i in items:
            cache[i.workshop_id] = {"title": i.title, "time_updated": i.time_updated}
        _write_cache(cache)


# --- file access ---------------------------------------------------------------------------------

def downloaded_ids(settings: Settings) -> set[str]:
    base = settings.galaxy_dir / "workshop" / "content" / str(config.STEAM_GAME_APP_ID)
    try:
        return {p.name for p in base.iterdir() if p.is_dir() and _ID_RE.match(p.name)}
    except OSError:
        return set()


def _decorate(settings: Settings, cfg: ModConfig) -> ModConfig:
    cache, have = _read_cache(), downloaded_ids(settings)
    for e in [*cfg.mods, *cfg.allowed]:
        e.title = str((cache.get(e.workshop_id) or {}).get("title", ""))
        e.downloaded = e.workshop_id in have
    return cfg


def load(settings: Settings) -> ModConfig:
    """Empty default when the file is missing. ModConfigError if it has custom code."""
    try:
        text = modconfig_path(settings).read_text(encoding="utf-8", errors="replace")
    except FileNotFoundError:
        return _decorate(settings, ModConfig())
    return _decorate(settings, parse(text))


def save(settings: Settings, cfg: ModConfig, uid: int, gid: int) -> None:
    path = modconfig_path(settings)
    text = render(cfg)
    parse(text)                                    # never write something we could not read back
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        shutil.copyfile(path, path.with_name(path.name + ".bak"))
        os.chown(path.with_name(path.name + ".bak"), uid, gid)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".modconfig.", suffix=".tmp")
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


def _account(settings: Settings) -> tuple[int, int]:
    from . import users
    acct = users.get_service_account(settings.service_user)
    return acct.uid, acct.gid


def add(settings: Settings, id_or_url: str, kind: str = "mods") -> ModEntry:
    """steam.parse_workshop_id + steam.workshop_details (title, banned check), then write."""
    if kind not in KINDS:
        raise ValueError(f"kind must be one of {KINDS}")
    wid = steam.parse_workshop_id(id_or_url)
    cfg = load(settings)
    if wid in {e.workshop_id for e in [*cfg.mods, *cfg.allowed]}:
        raise ValueError(f"workshop item {wid} is already in modconfig.lua")
    items = steam.workshop_details([wid])
    if not items:
        raise ValueError(f"Steam does not know a workshop item {wid}")
    item = items[0]
    if item.banned:
        raise ValueError(f"workshop item {wid} ({item.title}) is banned on Steam")
    _remember(items)
    entry = ModEntry(wid, kind, item.title)
    (cfg.mods if kind == "mods" else cfg.allowed).append(entry)
    save(settings, cfg, *_account(settings))
    return entry


def remove(settings: Settings, workshop_id: str) -> None:
    wid = steam.parse_workshop_id(workshop_id)
    cfg = load(settings)
    before = len(cfg.mods) + len(cfg.allowed)
    cfg.mods = [e for e in cfg.mods if e.workshop_id != wid]
    cfg.allowed = [e for e in cfg.allowed if e.workshop_id != wid]
    if len(cfg.mods) + len(cfg.allowed) == before:
        raise ValueError(f"workshop item {wid} is not in modconfig.lua")
    save(settings, cfg, *_account(settings))


def refresh_titles(settings: Settings) -> list[ModEntry]:
    """Fill titles from the Steam Web API (cached in config.MOD_CACHE_FILE); the cache is used
    as is when Steam is unreachable."""
    cfg = load(settings)
    ids = [e.workshop_id for e in [*cfg.mods, *cfg.allowed]]
    if ids:
        try:
            _remember(steam.workshop_details(ids))
        except steam.SteamError as exc:
            log.warning("workshop title refresh failed: %s", exc)
            raise
    return [*load(settings).mods, *load(settings).allowed]

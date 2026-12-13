"""Steam side: which build is current, and Workshop item details.

SteamCMD runs inside the steamcmd helper image, never on the host:
    podman run --rm localhost/avoriontui/steamcmd \
        +login anonymous +app_info_update 1 +app_info_print 565060 +quit
and the VDF output gives depots/branches/<branch>/buildid.

Workshop details use the public, key-less Steam Web API
ISteamRemoteStorage/GetPublishedFileDetails (POST). Searching the workshop needs a
Steam Web API key (IPublishedFileService/QueryFiles), so search is optional and only
used when settings.steam_web_api_key is set. The key is never logged.
"""

import json
import re
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field

from . import config
from .system import CommandError, run


class SteamError(RuntimeError):
    pass


@dataclass
class BuildInfo:
    branch: str
    build_id: str
    time_updated: int        # unix time from app_info


@dataclass
class WorkshopItem:
    workshop_id: str
    title: str
    time_updated: int
    file_size: int
    tags: list[str] = field(default_factory=list)
    banned: bool = False

    @property
    def url(self) -> str:
        return f"https://steamcommunity.com/sharedfiles/filedetails/?id={self.workshop_id}"


_TOKEN_RE = re.compile(r'"((?:[^"\\]|\\.)*)"|([{}])')


def _unescape(text: str) -> str:
    return re.sub(r"\\(.)", lambda m: {"n": "\n", "t": "\t"}.get(m.group(1), m.group(1)), text)


def parse_vdf(text: str) -> dict:
    """Minimal Valve KeyValues parser: quoted keys/values, nested braces.

    Text before the first quoted token (SteamCMD banner) is skipped; parsing
    stops after the first complete top-level pair. Raises ValueError on
    malformed input.
    """
    tokens = [(m.group(2) or "", _unescape(m.group(1)) if m.group(2) is None else "") for m in _TOKEN_RE.finditer(text)]
    # token = (brace, string); brace is "{" / "}" or "" for a string
    pos = 0

    def parse_block() -> dict:
        nonlocal pos
        result: dict = {}
        while pos < len(tokens):
            brace, key = tokens[pos]
            if brace == "}":
                pos += 1
                return result
            if brace == "{":
                raise ValueError("unexpected '{'")
            pos += 1
            if pos >= len(tokens):
                raise ValueError(f"missing value for key {key!r}")
            brace, value = tokens[pos]
            if brace == "{":
                pos += 1
                result[key] = parse_block()
            elif brace == "}":
                raise ValueError(f"missing value for key {key!r}")
            else:
                pos += 1
                result[key] = value
        raise ValueError("unbalanced braces: missing '}'")

    if not tokens:
        raise ValueError("no VDF data found")
    brace, key = tokens[0]
    if brace or len(tokens) < 2 or tokens[1][0] != "{":
        raise ValueError("expected a top-level block")
    pos = 2
    return {key: parse_block()}


def _app_info() -> dict:
    cmd = ["podman", "run", "--rm", config.STEAMCMD_IMAGE,
           "+login", "anonymous", "+app_info_update", "1",
           "+app_info_print", str(config.STEAM_APP_ID), "+quit"]
    try:
        out = run(cmd, timeout=180).stdout
    except CommandError as exc:
        raise SteamError(f"SteamCMD lookup failed: {exc}") from exc
    marker = re.search(rf'^\s*"{config.STEAM_APP_ID}"\s*$', out, re.M)
    if not marker:
        raise SteamError("SteamCMD output has no app info (network, or the steamcmd image is missing)")
    try:
        return parse_vdf(out[marker.start():])[str(config.STEAM_APP_ID)]
    except ValueError as exc:
        raise SteamError(f"cannot parse SteamCMD output: {exc}") from exc


def _branches(info: dict) -> list[BuildInfo]:
    branches = info.get("depots", {}).get("branches", {})
    found: list[BuildInfo] = []
    for name, entry in branches.items():
        if not isinstance(entry, dict) or not str(entry.get("buildid", "")).isdigit():
            continue
        # password-protected branches are of no use to an anonymous login
        if str(entry.get("pwdrequired", "0")) == "1":
            continue
        updated = str(entry.get("timeupdated", "0"))
        found.append(BuildInfo(name, str(entry["buildid"]), int(updated) if updated.isdigit() else 0))
    return found


def latest_build(branch: str = "public") -> BuildInfo:
    if branch not in config.BRANCHES:
        raise SteamError(f"unknown branch {branch!r}")
    for info in _branches(_app_info()):
        if info.branch == branch:
            return info
    raise SteamError(f"Steam lists no build for branch {branch!r}")


def list_branches() -> list[BuildInfo]:
    return sorted(_branches(_app_info()), key=lambda b: b.branch)


# --- Workshop -------------------------------------------------------------------------

_WORKSHOP_ID_RE = re.compile(r"^\d{5,12}\Z")
_WORKSHOP_URL_RE = re.compile(r"^https?://steamcommunity\.com/(?:sharedfiles|workshop)/filedetails/?\?(?P<q>[^#\s]*)\Z")
HTTP_TIMEOUT = 20.0


def parse_workshop_id(text: str) -> str:
    """Accept '1819452708' or a steamcommunity filedetails URL; ValueError otherwise."""
    text = (text or "").strip()
    if _WORKSHOP_ID_RE.match(text):
        return text
    m = _WORKSHOP_URL_RE.match(text)
    if m:
        ids = urllib.parse.parse_qs(m.group("q")).get("id", [])
        if len(ids) == 1 and _WORKSHOP_ID_RE.match(ids[0]):
            return ids[0]
    raise ValueError("not a Steam Workshop id or steamcommunity.com filedetails URL")


def _http_json(url: str, data: dict | None = None) -> dict:
    body = urllib.parse.urlencode(data).encode() if data is not None else None
    req = urllib.request.Request(url, data=body, headers={"User-Agent": "avoriontui"})
    try:
        with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as resp:     # noqa: S310 (fixed https URLs)
            return json.loads(resp.read(8 << 20).decode("utf-8", "replace"))
    except urllib.error.HTTPError as exc:
        raise SteamError(f"Steam Web API answered HTTP {exc.code}") from exc
    except (urllib.error.URLError, OSError, ValueError) as exc:
        # URLError text can contain the request URL; the key travels in the query string,
        # so only the reason is reported
        reason = getattr(exc, "reason", exc)
        raise SteamError(f"Steam Web API not reachable: {reason}") from exc


def _int(value) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _item(raw: dict) -> WorkshopItem | None:
    wid = str(raw.get("publishedfileid", ""))
    if not _WORKSHOP_ID_RE.match(wid) or _int(raw.get("result", 1)) != 1:
        return None
    tags = [str(t.get("tag", "")) for t in raw.get("tags", []) if isinstance(t, dict)]
    return WorkshopItem(wid, str(raw.get("title", "")), _int(raw.get("time_updated")),
                        _int(raw.get("file_size")), [t for t in tags if t], bool(_int(raw.get("banned"))))


def workshop_details(ids: list[str]) -> list[WorkshopItem]:
    """Batch GetPublishedFileDetails; items Steam does not know are skipped."""
    ids = [parse_workshop_id(i) for i in ids]
    if not ids:
        return []
    data = {"itemcount": str(len(ids))}
    data.update({f"publishedfileids[{n}]": wid for n, wid in enumerate(ids)})
    reply = _http_json(config.STEAM_WORKSHOP_DETAILS_URL, data)
    raws = reply.get("response", {}).get("publishedfiledetails", [])
    items = [_item(r) for r in raws if isinstance(r, dict)]
    return [i for i in items if i is not None]


def workshop_search(query: str, api_key: str, page: int = 1) -> list[WorkshopItem]:
    """QueryFiles for Avorion (appid 445220). Needs the API key; never logged."""
    if not api_key:
        raise SteamError("searching the Workshop needs a Steam Web API key")
    params = {"key": api_key, "appid": config.STEAM_GAME_APP_ID, "search_text": query,
              "page": max(1, int(page)), "numperpage": 20, "query_type": 9, "return_tags": "true"}
    reply = _http_json(config.STEAM_WORKSHOP_QUERY_URL + "?" + urllib.parse.urlencode(params))
    raws = reply.get("response", {}).get("publishedfiledetails", [])
    items = [_item({**r, "result": 1}) for r in raws if isinstance(r, dict)]
    return [i for i in items if i is not None]

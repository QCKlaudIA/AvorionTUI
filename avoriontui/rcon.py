"""Minimal Source-RCON client to talk to the running Avorion server.

Protocol code copied from factorioTUI. Avorion enables RCON only when the
galaxy's server.ini has an rconPassword; server_ini.ensure_rcon() sets a
random one. RCON is published on 127.0.0.1 only.

VERIFY on a real server: the command names (/save, /stop, /say, /kick, /ban)
and the output of the player list.
"""

import logging
import re
import socket
import struct
from pathlib import Path

from .config import Settings

log = logging.getLogger(__name__)

SERVERDATA_RESPONSE_VALUE = 0
SERVERDATA_EXECCOMMAND = 2
SERVERDATA_AUTH_RESPONSE = 2
SERVERDATA_AUTH = 3
_MAX_PACKET = 1 << 20


class RconError(RuntimeError):
    pass


def read_password(galaxy_dir: Path) -> str:
    """rconPassword from <galaxy>/server.ini; RconError if missing or empty."""
    try:
        text = (Path(galaxy_dir) / "server.ini").read_text(errors="replace")
    except OSError as exc:
        raise RconError(f"cannot read server.ini: {exc}") from exc
    m = re.search(r"^\s*rconPassword\s*=\s*(\S*)\s*$", text, re.MULTILINE | re.IGNORECASE)
    if not m or not m.group(1):
        raise RconError("RCON is disabled (no rconPassword in server.ini)")
    return m.group(1)


def _pack(req_id: int, ptype: int, body: str) -> bytes:
    payload = struct.pack("<ii", req_id, ptype) + body.encode("utf-8") + b"\x00\x00"
    return struct.pack("<i", len(payload)) + payload


def _recv_exact(sock: socket.socket, n: int) -> bytes:
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise RconError("connection closed by server")
        buf += chunk
    return bytes(buf)


def _read_packet(sock: socket.socket) -> tuple[int, int, str]:
    (size,) = struct.unpack("<i", _recv_exact(sock, 4))
    if not 10 <= size <= _MAX_PACKET:
        raise RconError(f"invalid rcon packet size {size}")
    data = _recv_exact(sock, size)
    req_id, ptype = struct.unpack("<ii", data[:8])
    return req_id, ptype, data[8:-2].decode("utf-8", errors="replace")


class RconClient:
    """Context-managed RCON connection."""

    def __init__(self, host: str, port: int, password: str, timeout: float = 5.0):
        self.host, self.port, self.password, self.timeout = host, port, password, timeout
        self._sock: socket.socket | None = None
        self._next_id = 1

    def connect(self) -> None:
        try:
            self._sock = socket.create_connection((self.host, self.port), self.timeout)
            self._sock.settimeout(self.timeout)
            self._sock.sendall(_pack(1, SERVERDATA_AUTH, self.password))
            while True:                                  # skip empty RESPONSE_VALUE some servers send first
                req_id, ptype, _ = _read_packet(self._sock)
                if ptype == SERVERDATA_AUTH_RESPONSE:
                    break
        except (OSError, RconError) as exc:
            self.close()
            raise RconError(f"rcon connect failed: {exc}") from exc
        if req_id == -1:
            self.close()
            raise RconError("rcon authentication failed (wrong password)")

    def command(self, cmd: str) -> str:
        """Send a console command and return the response text."""
        if self._sock is None:
            raise RconError("not connected")
        cmd = " ".join(cmd.splitlines()).strip()        # one command per packet, no injected newlines
        self._next_id += 1
        rid = self._next_id
        try:
            self._sock.sendall(_pack(rid, SERVERDATA_EXECCOMMAND, cmd))
            while True:
                req_id, ptype, body = _read_packet(self._sock)
                if req_id == rid and ptype == SERVERDATA_RESPONSE_VALUE:
                    return body
        except OSError as exc:
            raise RconError(f"rcon command failed: {exc}") from exc

    def close(self) -> None:
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass
            self._sock = None

    def __enter__(self) -> "RconClient":
        self.connect()
        return self

    def __exit__(self, *exc) -> None:
        self.close()


def send(settings: Settings, cmd: str) -> str:
    """Open a connection with the settings, send one command."""
    with RconClient("127.0.0.1", settings.rcon_port, read_password(settings.galaxy_dir)) as c:
        return c.command(cmd)


def _safe_text(message: str) -> str:
    """One line; a leading '/' is neutralised so a message cannot run a command."""
    message = " ".join(message.split())
    if not message:
        raise ValueError("empty message")
    return "> " + message if message.startswith("/") else message


_HEADER_RE = re.compile(r"^players?(\s+(online|connected|list))?\s*(\(\d+\)|\d+)?\s*:?\s*(\d+)?$", re.IGNORECASE)
# "Online players (1): NAME" (seen on a real server): header and names on one line
_INLINE_RE = re.compile(r"^(?:online\s+)?players?(?:\s+online)?\s*(?:\((\d+)\))?\s*:\s*(.*)$", re.IGNORECASE)
_STEAM_ID_RE = re.compile(r"^7656\d{13}\Z")
_SEPARATOR_RE = re.compile(r"^[-=+|_\s]+$")
_INDEX_RE = re.compile(r"^(\d+\s*[.):]|#\s*\d+|[-*\u2022])\s*")
_last_unparsed = ""


def parse_players(text: str) -> list[str]:
    """Player names out of the reply to /players: one per non-empty line, minus header and
    separator lines and a leading list index. VERIFY against a real reply (QUESTIONS.md)."""
    names = []
    for line in text.splitlines():
        line = line.strip()
        if not line or _SEPARATOR_RE.match(line) or _HEADER_RE.match(line):
            continue
        inline = _INLINE_RE.match(line)
        if inline:
            count, rest = inline.group(1), inline.group(2).strip()
            if rest and not rest.isdigit():
                # a single player is taken whole (a name may contain a comma), several are split on commas
                names.extend([rest] if count == "1" else [n.strip() for n in rest.split(",") if n.strip()])
            continue
        line = _INDEX_RE.sub("", line).strip()
        if line:
            names.append(line)
    return names


def online_players(settings: Settings) -> list[str]:
    """Names of players online; [] if the server is not reachable.

    VERIFY: the format of the /players reply. When a reply yields no names it is written to
    app.log (once per distinct text) so the parser can be fixed from a real example.
    """
    global _last_unparsed
    try:
        text = send(settings, "/players")
    except (RconError, OSError):
        return []
    names = parse_players(text)
    if not names and text.strip() and text != _last_unparsed:
        _last_unparsed = text
        log.info("/players reply without player names: %r", text[:500])
    return names


def save_now(settings: Settings) -> None:
    send(settings, "/save")


def stop_server(settings: Settings) -> None:
    """Save and exit cleanly (VERIFY that /stop saves)."""
    send(settings, "/stop")


def say(settings: Settings, message: str) -> None:
    send(settings, f"/say {_safe_text(message)}")


def _player_command(settings: Settings, command: str, name: str) -> str:
    """kick / ban / unban take the player name (not case sensitive) as their only argument (no reason)."""
    name = " ".join(name.split())
    if not name:
        raise ValueError("empty player name")
    return send(settings, f"/{command} {name}")


def kick(settings: Settings, name: str) -> str:
    return _player_command(settings, "kick", name)


def ban(settings: Settings, name: str) -> str:
    return _player_command(settings, "ban", name)


_FAILED_RE = re.compile(r"not online|not found|no such|unknown|could not find|doesn't exist|invalid|usage|error",
                        re.IGNORECASE)


def looks_failed(reply: str) -> bool:
    """True if a kick/ban/unban reply reads like a failure (wording seen so far: 'player X is not online')."""
    return bool(_FAILED_RE.search(reply))


def unban(settings: Settings, name: str = "", steam_id: str = "") -> str:
    """Remove a ban in the running server. An offline player is not found by name, so the Steam64 id
    (from blacklist.txt) goes first, then the name; the first reply that does not read like a failure
    wins. VERIFY which form the game accepts (QUESTIONS.md)."""
    name, steam_id = " ".join(name.split()), steam_id.strip()
    commands = []
    if steam_id:
        commands.append(f"/blacklist -r --id {steam_id}")
    if name:
        commands.append(f"/unban {name}")
    if not commands:
        raise ValueError("empty player name")
    replies = []
    for command in commands:
        reply = send(settings, command)
        if not looks_failed(reply):
            return reply
        replies.append(" ".join(reply.split()))
    raise RconError("; ".join(r for r in replies if r) or "unban failed")

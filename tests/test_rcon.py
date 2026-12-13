import socket
import threading

import pytest

from avoriontui import rcon
from avoriontui.rcon import RconClient, RconError


class FakeServer:
    """Speaks just enough Source-RCON for the client."""

    def __init__(self, password="secret", replies=None):
        self.password, self.replies = password, replies or {}
        self.received: list[str] = []
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(1)
        self.port = self.sock.getsockname()[1]
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    def _serve(self):
        try:
            conn, _ = self.sock.accept()
            with conn:
                rid, ptype, body = rcon._read_packet(conn)
                assert ptype == rcon.SERVERDATA_AUTH
                ok = body == self.password
                conn.sendall(rcon._pack(rid if ok else -1, rcon.SERVERDATA_AUTH_RESPONSE, ""))
                while ok:
                    rid, ptype, body = rcon._read_packet(conn)
                    self.received.append(body)
                    conn.sendall(rcon._pack(rid, rcon.SERVERDATA_RESPONSE_VALUE, self.replies.get(body, "")))
        except (RconError, OSError):
            pass
        finally:
            self.sock.close()


def test_packet_roundtrip():
    packed = rcon._pack(7, 2, "héllo")
    assert int.from_bytes(packed[:4], "little") == len(packed) - 4
    assert packed.endswith(b"\x00\x00")


def test_command_roundtrip():
    srv = FakeServer(replies={"/time": "1 hour"})
    with RconClient("127.0.0.1", srv.port, "secret") as c:
        assert c.command("/time") == "1 hour"
        assert c.command("/x\n/y") == ""                   # newlines can't smuggle a second command
    assert srv.received == ["/time", "/x /y"]


def test_wrong_password():
    srv = FakeServer()
    with pytest.raises(RconError, match="authentication"):
        RconClient("127.0.0.1", srv.port, "nope").connect()


def test_not_connected_and_refused():
    with pytest.raises(RconError, match="not connected"):
        RconClient("127.0.0.1", 1, "x").command("/x")
    with pytest.raises(RconError, match="connect failed"):
        RconClient("127.0.0.1", 1, "x", timeout=0.5).connect()


def test_read_password(tmp_path):
    (tmp_path / "server.ini").write_text("[Administration]\nrconPassword=pw123\nrconPort=27015\n")
    assert rcon.read_password(tmp_path) == "pw123"
    (tmp_path / "server.ini").write_text("rconPassword=\n")
    with pytest.raises(RconError, match="disabled"):
        rcon.read_password(tmp_path)
    with pytest.raises(RconError):
        rcon.read_password(tmp_path / "missing")


def with_password(settings):
    (settings.galaxy_dir / "server.ini").write_text("rconPassword=secret\n")


def test_online_players(settings):
    with_password(settings)
    srv = FakeServer(replies={"/players": "Players online (2):\n  alice\n  bob"})
    settings.rcon_port = srv.port
    assert rcon.online_players(settings) == ["alice", "bob"]


def test_online_players_when_server_down(settings):
    with_password(settings)
    settings.rcon_port = 1
    assert rcon.online_players(settings) == []


def test_say(settings):
    with_password(settings)
    srv = FakeServer()
    settings.rcon_port = srv.port
    rcon.say(settings, "hello  there")
    srv.thread.join(2)
    assert srv.received == ["/say hello there"]


def test_say_never_runs_a_command(settings):
    with_password(settings)
    srv = FakeServer()
    settings.rcon_port = srv.port
    rcon.say(settings, "/stop")
    srv.thread.join(2)
    assert srv.received == ["/say > /stop"]


@pytest.mark.parametrize("text,names", [
    ("", []),
    ("Players online (2):\n  alice\n  bob", ["alice", "bob"]),
    ("Players: 0", []),
    ("Players (1):\n1. alice", ["alice"]),
    ("alice\nbob\n", ["alice", "bob"]),
    ("------\n#1 Player_One\n- Player One", ["Player_One", "Player One"]),
    ("Player", []),
    ("Online players (1): Jay", ["Jay"]),
    ("Online players (1): Smith, John", ["Smith, John"]),
    ("Online players (2): Jay, Bob Two", ["Jay", "Bob Two"]),
    ("Online players (0):", []),
    ("Online players (2):\nJay\nBob", ["Jay", "Bob"]),
    ("online players: Jay", ["Jay"]),
    ("Player: Jay", ["Jay"]),
])
def test_parse_players(text, names):
    assert rcon.parse_players(text) == names


def test_unparsed_reply_is_logged_once(settings, caplog, monkeypatch):
    import logging
    monkeypatch.setattr(rcon, "send", lambda s, cmd: "Something else entirely: 0\n=====")
    monkeypatch.setattr(rcon, "parse_players", lambda text: [])
    rcon._last_unparsed = ""
    with caplog.at_level(logging.INFO, logger="avoriontui.rcon"):
        assert rcon.online_players(settings) == [] and rcon.online_players(settings) == []
    assert caplog.text.count("without player names") == 1 and "Something else" in caplog.text


def test_unban_tries_id_then_name_and_reports_failures(settings, monkeypatch):
    sent, replies = [], iter(["player not found", "Removed Some Pilot from blacklist"])
    monkeypatch.setattr(rcon, "send", lambda s, cmd: sent.append(cmd) or next(replies))
    assert "Removed" in rcon.unban(settings, " Some  Pilot ", "76561198000000001")
    assert sent == ["/blacklist -r --id 76561198000000001", "/unban Some Pilot"]
    monkeypatch.setattr(rcon, "send", lambda s, cmd: "Usage: /blacklist ...")
    with pytest.raises(RconError, match="Usage"):
        rcon.unban(settings, "x", "76561198000000001")
    with pytest.raises(ValueError):
        rcon.unban(settings)


def test_looks_failed():
    for text in ("player test is not online", "Player x not found", "Unknown command", "Usage: /ban name"):
        assert rcon.looks_failed(text)
    for text in ("Added Jay to blacklist", "", "Removed Jay from the blacklist"):
        assert not rcon.looks_failed(text)

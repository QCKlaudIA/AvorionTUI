import os

import pytest

from avoriontui import server_ini, __main__ as cli
from avoriontui import config, ops, rcon, service, system, users


@pytest.fixture(autouse=True)
def _account(monkeypatch):
    monkeypatch.setattr(users, "get_service_account", lambda n: users.ServiceAccount(n, os.getuid(), os.getgid()))


def test_update_tool_settings_audits_without_secrets(settings, user, monkeypatch):
    units = []
    monkeypatch.setattr(service, "install_unit", lambda s, u, g: units.append(1) or True)
    service.quadlet_path(settings).parent.mkdir(parents=True)
    service.quadlet_path(settings).write_text("x")
    notes = ops.update_tool_settings(settings, user, {"steam_web_api_key": "SECRETKEY123", "port": 28000, "backup_format": "tar.zst"})
    assert units and any("firewall" in n for n in notes)
    audit = config.LOG_FILE.read_text()
    assert "SECRETKEY123" not in audit and "steam_web_api_key=changed" in audit and "port=28000" in audit
    assert config.load_settings(config.CONFIG_FILE).steam_web_api_key == "SECRETKEY123"


def test_update_tool_settings_rejects_and_rolls_back(settings, user):
    with pytest.raises(ValueError, match="cannot change"):
        ops.update_tool_settings(settings, user, {"service_user": "root"})
    with pytest.raises(ValueError):
        ops.update_tool_settings(settings, user, {"port": 27003})        # one of the fixed ports
    assert settings.port == 27000


def test_say_cleans_message_and_needs_running(settings, user, monkeypatch):
    sent = []
    monkeypatch.setattr(service, "is_active", lambda s: True)
    monkeypatch.setattr(rcon, "say", lambda s, m: sent.append(m))
    ops.say(settings, user, "  hello \n  there  ")
    assert sent == ["[jay] hello there"]
    with pytest.raises(ValueError):
        ops.say(settings, user, "   ")
    monkeypatch.setattr(service, "is_active", lambda s: False)
    with pytest.raises(system.CommandError):
        ops.say(settings, user, "x")


def test_server_ini_edit_refused_while_running(settings, user, monkeypatch):
    (settings.galaxy_dir / "server.ini").write_text("MaxPlayers=10\nrconPassword=pw\n")
    monkeypatch.setattr(service, "is_active", lambda s: True)
    with pytest.raises(system.CommandError):
        ops.save_server_ini(settings, user, {"maxplayers": "5"})
    monkeypatch.setattr(service, "is_active", lambda s: False)
    ops.save_server_ini(settings, user, {"maxplayers": "5"})
    assert "MaxPlayers=5" in (settings.galaxy_dir / "server.ini").read_text()
    assert ops.regenerate_rcon_password(settings, user)
    assert rcon.read_password(settings.galaxy_dir) != "pw"
    assert "rcon-password" in config.LOG_FILE.read_text()


def test_cli_parser_and_dispatch(monkeypatch):
    p = cli._build_parser()
    assert p.parse_args(["update", "--if-no-players"]).if_no_players
    assert p.parse_args(["say", "hello", "world"]).message == ["hello", "world"]
    assert p.parse_args(["backup"]).galaxy is None
    assert set(cli.COMMANDS) == {"status", "start", "stop", "restart", "install", "update", "backup", "say", "set-api-key",
                               "kick", "ban", "unban"}


def test_cli_main_error_exit_codes(env, monkeypatch, capsys, user):
    monkeypatch.setattr(cli.access, "ensure_privileges", lambda argv: None)
    monkeypatch.setattr(cli.access, "get_invoking_user", lambda: user)

    def locked(*a):
        raise system.OperationLocked("jay is updating")

    def bad(*a):
        raise ValueError("nope")
    monkeypatch.setitem(cli.COMMANDS, "start", locked)
    assert cli.main(["start"]) == cli.EX_TEMPFAIL
    monkeypatch.setitem(cli.COMMANDS, "stop", bad)
    assert cli.main(["stop"]) == 1
    assert "error: nope" in capsys.readouterr().err


def test_start_preseeds_missing_rcon_password_and_logs(settings, user, monkeypatch, caplog):
    import logging
    started = []
    monkeypatch.setattr(service, "start", lambda s: started.append(1))
    (settings.galaxy_dir / "server.ini").write_text("[Networking]\nrconPassword=\n")
    with caplog.at_level(logging.INFO):
        ops.start_server(settings, user)
    assert started and rcon.read_password(settings.galaxy_dir)
    assert "rcon state before start: empty" in caplog.text and "rcon-before=empty" in config.LOG_FILE.read_text()


def test_start_moves_misplaced_rcon_password(settings, user, monkeypatch):
    monkeypatch.setattr(service, "start", lambda s: None)
    ini = settings.galaxy_dir / "server.ini"
    ini.write_text("rconPassword=oldpw\n")
    ops.start_server(settings, user)
    assert ini.read_text() == "[Networking]\nrconPassword=oldpw\n"
    assert server_ini.rcon_state(ini) == "set" and "rcon-before=misplaced" in config.LOG_FILE.read_text()


def test_kick_ban_unban_running(settings, user, monkeypatch, capsys):
    sent = []
    monkeypatch.setattr(service, "is_active", lambda s: True)
    monkeypatch.setattr(rcon, "send", lambda s, cmd: sent.append(cmd) or "Player banned.\n")
    assert ops.kick(settings, user, "  Some  Pilot ")[0] == "Player banned."
    assert "blacklist.txt is written" in ops.ban(settings, user, "Bad")[-1]
    ops.unban(settings, user, "Bad")                                  # not in blacklist.txt: by name only
    assert sent == ["/kick Some Pilot", "/ban Bad", "/unban Bad"]
    log = config.LOG_FILE.read_text()
    assert "kick Some Pilot" in log and "ban Bad" in log and "unban Bad" in log
    monkeypatch.setattr(rcon, "send", lambda s, cmd: "")
    assert ops.kick(settings, user, "x") == ["kick: sent for x"]
    with pytest.raises(ValueError):
        ops.kick(settings, user, "   ")
    with pytest.raises(ValueError):
        ops.unban(settings, user, "  ")
    monkeypatch.setattr(service, "is_active", lambda s: False)
    with pytest.raises(system.CommandError):
        ops.ban(settings, user, "x")


def test_unban_with_stopped_server_edits_the_file(settings, user, monkeypatch):
    monkeypatch.setattr(service, "is_active", lambda s: False)
    monkeypatch.setattr(rcon, "send", lambda s, cmd: pytest.fail("no RCON with a stopped server"))
    path = settings.galaxy_dir / "blacklist.txt"
    path.write_text("76561198000000001 Some Pilot\n76561198000000002 Other\n")
    assert ops.unban(settings, user, "some pilot") == ["Removed Some Pilot from blacklist.txt."]     # by name, any case
    assert path.read_text() == "76561198000000002 Other\n"
    assert ops.unban(settings, user, "76561198000000002")[0].startswith("Removed")                   # by id
    assert path.read_text() == ""
    with pytest.raises(system.CommandError, match="not in blacklist"):
        ops.unban(settings, user, "Nobody")
    assert "unban Some Pilot (file)" in config.LOG_FILE.read_text()


def test_unban_running_uses_the_id_from_the_file(settings, user, monkeypatch):
    monkeypatch.setattr(service, "is_active", lambda s: True)
    sent = []
    monkeypatch.setattr(rcon, "send", lambda s, cmd: sent.append(cmd) or "Removed from blacklist")
    (settings.galaxy_dir / "blacklist.txt").write_text("76561198000000001 Some Pilot\n")
    ops.unban(settings, user, "76561198000000001")
    assert sent == ["/blacklist -r --id 76561198000000001"]


def test_cli_player_commands(settings, user, monkeypatch, capsys):
    monkeypatch.setattr(service, "is_active", lambda s: True)
    sent = []
    monkeypatch.setattr(rcon, "send", lambda s, cmd: sent.append(cmd) or "ok")
    args = cli._build_parser().parse_args(["kick", "Some", "Pilot"])
    cli.COMMANDS["kick"](settings, user, args)
    assert sent == ["/kick Some Pilot"] and "ok" in capsys.readouterr().out


def test_save_server_ini_advanced(settings, user, monkeypatch):
    monkeypatch.setattr(service, "is_active", lambda s: False)
    ini = settings.galaxy_dir / "server.ini"
    ini.write_text("[Game]\nBarrier=true\n")
    with pytest.raises(ValueError):
        ops.save_server_ini(settings, user, {"Barrier": "false"})                 # not a common key
    ops.save_server_ini(settings, user, {"Barrier": "false"}, advanced=True)
    assert "Barrier=false" in ini.read_text() and "server-ini" in config.LOG_FILE.read_text()


def test_player_action_failure_reply_is_an_error(settings, user, monkeypatch):
    monkeypatch.setattr(service, "is_active", lambda s: True)
    monkeypatch.setattr(rcon, "send", lambda s, cmd: "player test is not online")
    with pytest.raises(system.CommandError, match="not online"):
        ops.kick(settings, user, "test")
    assert "kick test" in config.LOG_FILE.read_text()

import pytest

from avoriontui import service
from avoriontui.system import CommandResult


def test_render_quadlet(settings):
    text = service.render_quadlet(settings, 991, 991)
    assert "Image=localhost/avoriontui/avorion:public-17839201" in text
    assert "User=991:991" in text and "Pull=never" in text
    assert f"Volume={settings.galaxies_dir}:/avorion/galaxies:Z" in text
    assert str(settings.backup_dir) not in text                      # backups are not visible to the game
    assert 'Environment="HOME=/avorion/home" "GALAXY=avorion_galaxy" "PORT=27000" "RCON_PORT=27015"' in text
    assert f"Volume={settings.home_dir}:/avorion/home:Z" in text
    assert "SERVER_NAME" not in text and "ADMINS" not in text and "MAX_PLAYERS" not in text   # server.ini is the one source
    for port in ("27000:27000/tcp", "27000:27000/udp", "27003:27003/udp", "27020:27020/udp", "27021:27021/udp"):
        assert f"PublishPort={port}" in text
    assert "PublishPort=127.0.0.1:27015:27015/tcp" in text            # RCON on loopback only
    assert text.count("127.0.0.1") == 1
    assert "StartLimitBurst=5" in text and "Restart=on-failure" in text
    assert "DropCapability=ALL" in text and "NoNewPrivileges=true" in text


def test_render_quadlet_custom_ports_and_escaping(settings):
    settings.port, settings.rcon_port = 28000, 28015
    settings.active_galaxy = "my_100pct"
    text = service.render_quadlet(settings, 991, 991)
    assert "PublishPort=28000:28000/tcp" in text and "PublishPort=127.0.0.1:28015:28015/tcp" in text
    assert "GALAXY=my_100pct" in text
    assert service._env_line(("A", "100% x")) == 'Environment="A=100%% x"'      # systemd specifiers escaped


def test_render_quadlet_refuses(settings):
    with pytest.raises(ValueError):
        service.render_quadlet(settings, 0, 0)
    settings.installed_build = ""
    with pytest.raises(ValueError):
        service.render_quadlet(settings, 991, 991)
    settings.installed_build = "1"
    settings.service_name = "bad name\n[Service]"
    with pytest.raises(ValueError):
        service.render_quadlet(settings, 991, 991)


def test_stop_saves_then_stops_over_rcon(settings, monkeypatch):
    calls = []
    monkeypatch.setattr(service, "is_active", lambda s: not any(c[0] == "stop" for c in calls))
    monkeypatch.setattr(service.rcon, "say", lambda s, m: calls.append(("say", m)))
    monkeypatch.setattr(service.rcon, "save_now", lambda s: calls.append(("save",)))
    monkeypatch.setattr(service.rcon, "stop_server", lambda s: calls.append(("stop",)))
    monkeypatch.setattr(service.time, "sleep", lambda s: None)
    monkeypatch.setattr(service.system, "run", lambda cmd, **kw: calls.append(("systemctl", cmd)) or CommandResult(0, "", ""))
    service.stop(settings)
    assert [c[0] for c in calls] == ["say", "save", "stop", "systemctl"]


def test_stop_falls_back_to_systemctl_when_rcon_fails(settings, monkeypatch):
    ran = []
    monkeypatch.setattr(service, "is_active", lambda s: True)

    def boom(s, *a):
        raise service.rcon.RconError("down")
    monkeypatch.setattr(service.rcon, "say", boom)
    monkeypatch.setattr(service.system, "run", lambda cmd, **kw: ran.append(cmd) or CommandResult(0, "", ""))
    service.stop(settings)
    assert ran == [["systemctl", "stop", settings.unit_name]]


def test_crash_events(settings, monkeypatch):
    lines = [
        "2026-12-01T10:00:00+0100 host avorion[1]: Error: could not load sector",
        "2026-12-01T10:00:01+0100 host systemd[1]: avorion.service: Main process exited, code=exited, status=139/n/a",
        "2026-12-01T10:00:01+0100 host systemd[1]: avorion.service: Failed with result 'exit-code'.",
        "2026-12-01T10:00:16+0100 host systemd[1]: avorion.service: Scheduled restart job, restart counter is at 1.",
    ]
    monkeypatch.setattr(service, "journal", lambda s, n=200, since=None: lines)
    out = service.crash_events(settings)
    assert len(out) == 1
    assert "exit status 139/n/a" in out[0] and "restart #1" in out[0] and "could not load sector" in out[0]


def test_wait_ready_needs_marker_after_start(settings, monkeypatch):
    log = {"lines": ["old run: Server startup complete"]}
    monkeypatch.setattr(service, "status", lambda s: service.ServiceStatus("loaded", "active", "running", "", 1))
    monkeypatch.setattr(service, "journal", lambda s, n=200, since=None: log["lines"] if since is None else [])
    monkeypatch.setattr(service.time, "sleep", lambda s: None)
    monkeypatch.setattr(service.time, "monotonic", iter(range(0, 10_000, 100)).__next__)
    assert not service.wait_ready(settings, "2026-12-01 10:00:00", timeout=300)      # marker only from before `since`
    monkeypatch.setattr(service, "journal", lambda s, n=200, since=None: ["... Server startup complete ..."])
    assert service.wait_ready(settings, "2026-12-01 10:00:00", timeout=300)
    monkeypatch.setattr(service, "status", lambda s: service.ServiceStatus("loaded", "failed", "failed", "", None))
    assert not service.wait_ready(settings, "2026-12-01 10:00:00", timeout=300)

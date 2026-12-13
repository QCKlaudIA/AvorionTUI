import os

import pytest

from avoriontui import config, galaxy, installer, podman, rcon, service, steam, system, users


@pytest.fixture
def fakes(settings, env, monkeypatch):
    """Everything that would touch podman/systemd/the network, recorded in `calls`."""
    calls: list = []
    monkeypatch.setattr(installer, "check_prerequisites",
                        lambda: installer.PrereqReport(True, "5.0", True, True, True, 100, ["note"]))
    acct = lambda n, *a: users.ServiceAccount(n, os.getuid(), os.getgid())  # noqa: E731
    monkeypatch.setattr(users, "create_service_user", acct)
    monkeypatch.setattr(users, "get_service_account", acct)
    monkeypatch.setattr(podman, "ensure_steamcmd_image", lambda: iter(["helper"]))
    monkeypatch.setattr(podman, "image_exists", lambda ref: False)
    monkeypatch.setattr(podman, "build_image", lambda name, b, force=False: iter([f"build {b.build_id}"]))
    monkeypatch.setattr(podman, "prune_old_images", lambda *a: [])
    monkeypatch.setattr(steam, "latest_build", lambda branch="public": steam.BuildInfo(branch, "17900000", 1))
    monkeypatch.setattr(service, "install_unit", lambda s, u, g: calls.append(("unit", s.installed_build)) or True)
    monkeypatch.setattr(service, "start", lambda s: calls.append("start"))
    monkeypatch.setattr(service, "stop", lambda s, save_first=True: calls.append("stop"))
    monkeypatch.setattr(service, "wait_ready", lambda s, since, **kw: True)
    monkeypatch.setattr(service, "is_active", lambda s: False)
    monkeypatch.setattr(installer.time, "sleep", lambda s: None)
    installer._version_cache.clear()
    settings.installed_build = ""
    shutil_rm = settings.galaxy_dir
    shutil_rm.rmdir()                       # the shared fixture pre-creates it; install must do it itself
    return calls


def test_install_flow(settings, user, fakes):
    out = list(installer.install(settings, user))
    assert settings.installed_build == "17900000"
    assert config.load_settings(config.CONFIG_FILE).installed_build == "17900000"
    assert ("unit", "17900000") in fakes and "start" not in fakes
    assert rcon.read_password(settings.galaxy_dir)                      # RCON ready before the first start
    assert any("Done" in line for line in out)
    assert "install" in config.LOG_FILE.read_text()


def test_install_keeps_existing_galaxy_and_password(settings, user, fakes):
    settings.galaxy_dir.mkdir()
    (settings.galaxy_dir / "server.ini").write_text("Name=x\nrconPassword=keepme\n")
    list(installer.install(settings, user))
    assert rcon.read_password(settings.galaxy_dir) == "keepme"


def test_install_stops_when_prerequisites_fail(settings, user, fakes, monkeypatch):
    monkeypatch.setattr(installer, "check_prerequisites",
                        lambda: installer.PrereqReport(False, "", False, True, True, 100, ["no podman"]))
    with pytest.raises(system.CommandError):
        list(installer.install(settings, user))
    assert fakes == []


def test_version_info_and_caching(settings, monkeypatch):
    installer._version_cache.clear()
    n = []
    monkeypatch.setattr(steam, "latest_build", lambda b="public": n.append(1) or steam.BuildInfo(b, "17900000", 1))
    monkeypatch.setattr(podman, "list_images", lambda name: [])
    vi = installer.version_info(settings)
    assert vi.target == "17900000" and vi.update_available and vi.installed == "17839201"
    installer.version_info(settings)
    assert len(n) == 1                                                  # second call came from the cache
    settings.pinned_build = "17839201"
    assert not installer.version_info(settings).update_available
    monkeypatch.setattr(steam, "latest_build", lambda b="public": (_ for _ in ()).throw(steam.SteamError("down")))
    installer._version_cache.clear()
    settings.pinned_build = ""
    assert installer.version_info(settings).target == ""


def prepared(settings, fakes, monkeypatch):
    (settings.galaxy_dir).mkdir(exist_ok=True)
    (settings.galaxy_dir / "server.ini").write_text("rconPassword=pw\n")
    service.quadlet_path(settings).parent.mkdir(parents=True, exist_ok=True)
    service.quadlet_path(settings).write_text("x")
    monkeypatch.setattr(galaxy, "backup", lambda s, n: fakes.append(("backup", n)) or s.backup_dir / "b.tar.gz")


def test_update_up_to_date_and_stopped(settings, user, fakes, monkeypatch):
    settings.installed_build = "17839201"
    prepared(settings, fakes, monkeypatch)
    monkeypatch.setattr(steam, "latest_build", lambda b="public": steam.BuildInfo(b, "17839201", 1))
    assert "Already up to date" in list(installer.update(settings, user))[-1]
    monkeypatch.setattr(steam, "latest_build", lambda b="public": steam.BuildInfo(b, "17900000", 1))
    out = list(installer.update(settings, user))
    assert settings.installed_build == "17900000" and "stays stopped" in out[-1]
    assert ("backup", "avorion_galaxy") in fakes and "start" not in fakes


def test_update_running_with_players(settings, user, fakes, monkeypatch):
    settings.installed_build = "17839201"
    prepared(settings, fakes, monkeypatch)
    monkeypatch.setattr(service, "is_active", lambda s: True)
    monkeypatch.setattr(rcon, "online_players", lambda s: ["jay"])
    monkeypatch.setattr(rcon, "say", lambda s, m: fakes.append(("say", m)))
    out = list(installer.update(settings, user, only_if_no_players=True))
    assert "switching at the next run" in out[-1] and settings.installed_build == "17839201" and "stop" not in fakes
    out = list(installer.update(settings, user, warn_seconds=20))
    assert settings.installed_build == "17900000"
    assert fakes.index("stop") < fakes.index("start")
    assert any(isinstance(c, tuple) and c[0] == "say" for c in fakes)


def test_update_switches_back_when_new_build_is_not_ready(settings, user, fakes, monkeypatch):
    settings.installed_build = "17839201"
    prepared(settings, fakes, monkeypatch)
    monkeypatch.setattr(service, "is_active", lambda s: True)
    monkeypatch.setattr(rcon, "online_players", lambda s: [])
    monkeypatch.setattr(service, "wait_ready", lambda s, since, **kw: False)
    monkeypatch.setattr(podman, "image_exists", lambda ref: ref.endswith("public-17839201"))
    with pytest.raises(system.CommandError, match="did not start"):
        list(installer.update(settings, user))
    assert settings.installed_build == "17839201"
    assert config.load_settings(config.CONFIG_FILE).installed_build == "17839201"
    assert ("unit", "17839201") in fakes and fakes[-1] == "start"


def test_pinned_build_without_local_image_is_refused(settings, user, fakes, monkeypatch):
    settings.installed_build = "17839201"
    settings.pinned_build = "17000000"
    prepared(settings, fakes, monkeypatch)
    with pytest.raises(system.CommandError, match="pinned"):
        list(installer.update(settings, user))


def test_rollback_and_version_policy(settings, user, fakes, monkeypatch):
    prepared(settings, fakes, monkeypatch)
    monkeypatch.setattr(podman, "image_exists", lambda ref: ref.endswith("public-100"))
    with pytest.raises(system.CommandError):
        list(installer.rollback(settings, user, "999"))
    out = list(installer.rollback(settings, user, "100"))
    assert settings.installed_build == "100" and settings.pinned_build == "100" and any("Rolled back" in l for l in out)
    with pytest.raises(ValueError):
        installer.set_version_policy(settings, user, "nope", "")
    with pytest.raises(ValueError):
        installer.set_version_policy(settings, user, "public", "12a")
    warnings = installer.set_version_policy(settings, user, "beta", "")
    assert settings.branch == "beta" and warnings


def test_update_warns_players_at_start_30s_and_10s(settings, user, fakes, monkeypatch):
    settings.installed_build = "17839201"
    prepared(settings, fakes, monkeypatch)
    monkeypatch.setattr(service, "is_active", lambda s: True)
    monkeypatch.setattr(rcon, "online_players", lambda s: ["jay"])
    said, slept = [], []
    monkeypatch.setattr(rcon, "say", lambda s, m: said.append(m))
    monkeypatch.setattr(installer.time, "sleep", lambda s: slept.append(s))
    out = list(installer.update(settings, user))                       # default: 60 s warning
    assert said == [f"Server restarts for an update in {n}s" for n in (60, 30, 10)]
    assert slept == [30, 20, 10] and sum(slept) == 60
    assert [l for l in out if "restarting in" in l] == [f"Players online (jay), restarting in {n}s" for n in (60, 30, 10)]
    said.clear(), slept.clear()
    list(installer.update(settings, user, warn_seconds=20, force_rebuild=True))   # shorter warning: only the marks below it
    assert said == ["Server restarts for an update in 20s", "Server restarts for an update in 10s"] and slept == [10, 10]

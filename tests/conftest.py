"""Shared fixtures: every path the tool touches is redirected into tmp_path."""

import os

import pytest

from avoriontui import config
from avoriontui.access import InvokingUser
from avoriontui.config import Settings


@pytest.fixture
def env(tmp_path, monkeypatch):
    for name, rel in (("CONFIG_FILE", "etc/config.json"), ("LOG_FILE", "log/audit.log"),
                      ("APP_LOG_FILE", "log/app.log"), ("LOCK_FILE", "run/operation.lock")):
        monkeypatch.setattr(config, name, tmp_path / rel)
    monkeypatch.setattr(config, "QUADLET_DIR", tmp_path / "quadlet")
    monkeypatch.setattr(config, "SYSTEMD_DIR", tmp_path / "systemd")
    return tmp_path


@pytest.fixture
def settings(env) -> Settings:
    s = Settings(data_dir=env / "avorion", installed_build="17839201")
    s.galaxy_dir.mkdir(parents=True)
    s.backup_dir.mkdir()
    return s


@pytest.fixture
def user(env) -> InvokingUser:
    home = env / "home" / "jay"
    home.mkdir(parents=True)
    return InvokingUser(name="jay", uid=os.getuid(), gid=os.getgid(), home=home)

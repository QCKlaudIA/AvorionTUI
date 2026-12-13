import json

import pytest

from avoriontui import config, podman, steam, system
from avoriontui.system import CommandResult


def test_image_ref_validates():
    assert podman.image_ref("localhost/avoriontui/avorion", "public", "17839201") == "localhost/avoriontui/avorion:public-17839201"
    for branch, build in (("nope", "1"), ("public", "abc"), ("public", "1; rm")):
        with pytest.raises(ValueError):
            podman.image_ref("x", branch, build)


def test_build_image_skips_existing_and_builds_with_args(monkeypatch):
    build = steam.BuildInfo("public", "17839201", 1)
    monkeypatch.setattr(podman, "image_exists", lambda ref: True)
    assert "already exists" in list(podman.build_image("localhost/x", build))[0]
    seen = []
    monkeypatch.setattr(podman, "image_exists", lambda ref: False)
    monkeypatch.setattr(podman, "_free_gb", lambda p: 50.0)
    monkeypatch.setattr(podman.system, "stream", lambda cmd: seen.append(cmd) or iter(["step 1"]))
    out = list(podman.build_image("localhost/x", build))
    cmd = seen[0]
    assert "--target" in cmd and cmd[cmd.index("--target") + 1] == "server"
    assert "BRANCH=public" in cmd and "BUILD_ID=17839201" in cmd and "localhost/x:public-17839201" in cmd
    assert out[-1].startswith("Built")


def test_build_image_needs_disk_and_explains_failures(monkeypatch):
    build = steam.BuildInfo("public", "1", 1)
    monkeypatch.setattr(podman, "image_exists", lambda ref: False)
    monkeypatch.setattr(podman, "_free_gb", lambda p: 1.0)
    with pytest.raises(system.CommandError, match="free"):
        list(podman.build_image("localhost/x", build))
    monkeypatch.setattr(podman, "_free_gb", lambda p: 50.0)

    def fail(cmd):
        raise system.CommandError("create bridge: Operation not supported")
        yield
    monkeypatch.setattr(podman.system, "stream", fail)
    with pytest.raises(system.CommandError, match="rebooting|reboot"):
        list(podman.build_image("localhost/x", build))


def test_list_and_prune_images(monkeypatch):
    rows = [
        {"Names": ["localhost/x:public-100"], "Created": 100, "Size": 5},
        {"Names": ["localhost/x:public-200", "localhost/x:latest"], "Created": 200, "Size": 5},
        {"Names": ["localhost/x:public-300"], "Created": 300, "Size": 5},
        {"Names": ["localhost/other:public-1"], "Created": 999, "Size": 5},
        {"Names": ["localhost/x:weird"], "Created": 1, "Size": 5},
    ]
    monkeypatch.setattr(podman.system, "run", lambda cmd, **kw: CommandResult(0, json.dumps(rows), ""))
    imgs = podman.list_images("localhost/x")
    assert [i.build_id for i in imgs] == ["300", "200", "100"]
    removed = []
    monkeypatch.setattr(podman.system, "call", lambda cmd, **kw: removed.append(cmd) or 0)
    gone = podman.prune_old_images("localhost/x", keep=2, in_use="localhost/x:public-100")
    assert gone == ["localhost/x:public-200"]                            # keep 2 = the one in use + the newest other
    assert "localhost/x:public-100" not in gone                         # the one in use is never removed
    assert config.STEAMCMD_IMAGE.startswith("localhost/avoriontui/")

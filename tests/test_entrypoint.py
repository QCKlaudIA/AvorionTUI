import os
import subprocess
from pathlib import Path

import pytest

ENTRYPOINT = Path(__file__).resolve().parent.parent / "container" / "entrypoint.sh"


def run_entrypoint(tmp_path, **env):
    """Run the real script with SERVER_CMD replaced by a script that prints its arguments.

    The script cd's to /opt/avorion, which only exists in the image, so it is given a
    sed'ed copy that skips that cd and uses a temp data dir."""
    fake = tmp_path / "server"
    fake.write_text('#!/bin/sh\nprintf "%s\\n" "$@"\n')
    fake.chmod(0o755)
    script = ENTRYPOINT.read_text().replace("cd /opt/avorion\n", "").replace("DATA=/avorion", f"DATA={tmp_path}/data")
    patched = tmp_path / "entrypoint.sh"
    patched.write_text(script)
    base = {"PATH": os.environ["PATH"], "GALAXY": "my_galaxy",
            "PORT": "27000", "RCON_PORT": "27015", "SERVER_CMD": str(fake)}
    base.update(env)
    return subprocess.run(["sh", str(patched)], env=base, capture_output=True, text=True)


def test_builds_arguments(tmp_path):
    res = run_entrypoint(tmp_path)
    assert res.returncode == 0, res.stderr
    args = res.stdout.splitlines()
    assert args[:2] == ["--datapath", f"{tmp_path}/data/galaxies"]
    assert ["--galaxy-name", "my_galaxy"] == args[2:4]
    assert args[args.index("--port") + 1] == "27000" and args[args.index("--rcon-port") + 1] == "27015"
    assert not {"--server-name", "--max-players", "--admin"} & set(args)       # those live in server.ini / admin.xml
    assert (tmp_path / "data" / "galaxies").is_dir()
    assert "rcon-password" not in res.stdout                            # never on the command line


def test_extra_environment_is_not_passed_on(tmp_path):
    res = run_entrypoint(tmp_path, SERVER_NAME="a $(touch pwned) `x` ; b")
    assert res.returncode == 0 and "pwned" not in res.stdout and not (tmp_path / "pwned").exists()


@pytest.mark.parametrize("env", [
    {"GALAXY": "../etc"}, {"GALAXY": ""}, {"GALAXY": "a b"}, {"PORT": "27000;id"}, {"RCON_PORT": ""},
])
def test_rejects_bad_environment(tmp_path, env):
    res = run_entrypoint(tmp_path, **env)
    assert res.returncode != 0 and "entrypoint:" in res.stderr

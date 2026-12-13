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
    assert args[args.index("--port") + 1] == "27000"
    assert "--rcon-port" not in args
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


def _ini(tmp_path, text):
    d = tmp_path / "data" / "galaxies" / "my_galaxy"
    d.mkdir(parents=True)
    (d / "server.ini").write_text(text)
    return d / "server.ini"


def test_rcon_port_added_after_password(tmp_path):
    ini = _ini(tmp_path, "rconPassword=pw\n[Administration]\nname=X\n")
    assert run_entrypoint(tmp_path, RCON_PORT="28015").returncode == 0
    assert ini.read_text() == "rconPassword=pw\nrconPort=28015\n[Administration]\nname=X\n"


def test_rcon_port_replaced_in_place(tmp_path):
    ini = _ini(tmp_path, "# c\nRconPort = 1\nrconPassword=pw\nrconPort=2\n")
    assert run_entrypoint(tmp_path).returncode == 0
    assert ini.read_text() == "# c\nrconPort=27015\nrconPassword=pw\nrconPort=27015\n"


def test_missing_ini_still_starts(tmp_path):
    res = run_entrypoint(tmp_path)
    assert res.returncode == 0 and "no " in res.stderr


def test_ini_without_password_is_left_alone(tmp_path):
    ini = _ini(tmp_path, "name=X\n")
    assert run_entrypoint(tmp_path).returncode == 0 and ini.read_text() == "name=X\n"


def test_passwd_entry_written_for_current_uid(tmp_path):
    passwd = tmp_path / "passwd"
    passwd.write_text(f"root:x:0:0:root:/root:/bin/sh\nold:x:{os.getuid()}:5:stale:/:/bin/false\n")
    res = run_entrypoint(tmp_path, PASSWD_FILE=str(passwd))
    assert res.returncode == 0, res.stderr
    lines = passwd.read_text().splitlines()
    assert lines[0].startswith("root:") and len(lines) == 2                    # stale entry for the uid replaced
    assert lines[1] == f"avorion:x:{os.getuid()}:{os.getgid()}:Avorion server:{tmp_path}/data/home:/bin/sh"
    assert (tmp_path / "data" / "home").is_dir()


def test_home_is_set_and_unwritable_passwd_is_not_fatal(tmp_path):
    fake = tmp_path / "homefake"
    fake.write_text('#!/bin/sh\necho "$HOME"\n')
    fake.chmod(0o755)
    res = run_entrypoint(tmp_path, SERVER_CMD=str(fake), HOME="/", PASSWD_FILE=str(tmp_path / "nope" / "passwd"))
    assert res.returncode == 0 and res.stdout.strip() == f"{tmp_path}/data/home"
    assert "not writable" in res.stderr

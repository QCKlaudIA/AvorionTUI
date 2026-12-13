import os

import pytest

from avoriontui import rcon, server_ini

SAMPLE = """; generated
[Server]
Name = My Galaxy   ; trailing text stays part of the value in this simple format
MaxPlayers=10
Seed=abc
rconPassword=

[Other]
Unknown=1
"""


def write(tmp_path, text=SAMPLE):
    p = tmp_path / "server.ini"
    p.write_text(text)
    return p


def test_roundtrip_keeps_everything(tmp_path):
    p = write(tmp_path)
    lines = server_ini.load(p)
    assert server_ini.render(lines) == SAMPLE
    assert server_ini.get(lines, "maxplayers") == "10"
    assert server_ini.get(lines, "Unknown", "Other") == "1"
    assert server_ini.get(lines, "Unknown", "Server") is None


def test_apply_changes_only_requested_keys_case_insensitive(tmp_path):
    lines = server_ini.load(write(tmp_path))
    new = server_ini.apply(lines, {"maxPlayers": "20"})
    text = server_ini.render(new)
    assert "MaxPlayers=20" in text and "Unknown=1" in text and "; generated" in text
    assert text.count("\n") == SAMPLE.count("\n")


@pytest.mark.parametrize("changes", [
    {"maxplayers": "0"}, {"maxplayers": "999"}, {"maxplayers": "ten"}, {"playertoplayerdamage": "maybe"}, {"pvp": "true"}, {"difficulty": "4"}, {"collisiondamage": "1.5"}, {"accesslistmode": "Everyone"}, {"saveinterval": "5"},
    {"name": "two\nlines"}, {"nonsense": "1"}, {"collisiondamage": "high"},
])
def test_apply_rejects_bad_values(tmp_path, changes):
    with pytest.raises(ValueError):
        server_ini.apply(server_ini.load(write(tmp_path)), changes)


def test_apply_missing_key_is_an_error_not_an_invention(tmp_path):
    with pytest.raises(ValueError, match="not in server.ini"):
        server_ini.apply(server_ini.load(write(tmp_path)), {"description": "hi"})


def test_save_atomic_mode_and_owner(tmp_path):
    p = write(tmp_path)
    server_ini.save(p, server_ini.apply(server_ini.load(p), {"maxplayers": "5"}), os.getuid(), os.getgid())
    assert "MaxPlayers=5" in p.read_text()
    assert oct(p.stat().st_mode & 0o777) == "0o640"
    assert [f.name for f in tmp_path.iterdir()] == ["server.ini"]


def test_ensure_rcon_sets_password_once(tmp_path):
    p = write(tmp_path)
    pw = server_ini.ensure_rcon(p, os.getuid(), os.getgid())
    assert len(pw) >= 24 and pw.isalnum()
    assert rcon.read_password(tmp_path) == pw
    assert server_ini.ensure_rcon(p, os.getuid(), os.getgid()) == pw           # unchanged
    new = server_ini.ensure_rcon(p, os.getuid(), os.getgid(), regenerate=True)
    assert new != pw and rcon.read_password(tmp_path) == new
    assert "Unknown=1" in p.read_text()


def test_ensure_rcon_creates_missing_file(tmp_path):
    p = tmp_path / "sub" / "server.ini"
    pw = server_ini.ensure_rcon(p, os.getuid(), os.getgid())
    assert rcon.read_password(p.parent) == pw


def test_rcon_state(tmp_path):
    p = tmp_path / "server.ini"
    assert server_ini.rcon_state(p) == "no-file"
    p.write_text("Name=x\n")
    assert server_ini.rcon_state(p) == "missing"
    p.write_text("[Networking]\nrconPassword=\n")
    assert server_ini.rcon_state(p) == "empty"
    p.write_text("[Networking]\nrconPassword=abc\n")
    assert server_ini.rcon_state(p) == "set"
    p.write_text("rconPassword=abc\n")                       # outside [Networking] the server ignores it
    assert server_ini.rcon_state(p) == "misplaced"


def test_ensure_rcon_writes_into_networking_section(tmp_path):
    p = tmp_path / "server.ini"
    pw = server_ini.ensure_rcon(p, os.getuid(), os.getgid())
    assert p.read_text() == f"[Networking]\nrconPassword={pw}\n"
    p.write_text("[Game]\nseed=1\n\n[Networking]\nport=27000\n\n[Administration]\nname=x\n")
    pw = server_ini.ensure_rcon(p, os.getuid(), os.getgid())
    assert p.read_text() == f"[Game]\nseed=1\n\n[Networking]\nport=27000\nrconPassword={pw}\n\n[Administration]\nname=x\n"
    p.write_text("[Game]\nseed=1\n")                         # no [Networking] yet: section is added
    pw = server_ini.ensure_rcon(p, os.getuid(), os.getgid())
    assert p.read_text() == f"[Game]\nseed=1\n\n[Networking]\nrconPassword={pw}\n"


def test_ensure_rcon_moves_misplaced_key_keeping_password(tmp_path):
    p = tmp_path / "server.ini"
    p.write_text("rconPassword=keepme\n[Administration]\nname=x\n")
    assert server_ini.ensure_rcon(p, os.getuid(), os.getgid()) == "keepme"
    assert p.read_text() == "[Administration]\nname=x\n\n[Networking]\nrconPassword=keepme\n"
    assert server_ini.rcon_state(p) == "set"


def test_put_replaces_and_inserts(tmp_path):
    lines = server_ini.parse("[Game]\nSeed = 1\n[Networking]\nport=1\n")
    server_ini.put(lines, "game", "seed", "2")
    server_ini.put(lines, "Game", "Difficulty", "3")
    assert server_ini.render(lines) == "[Game]\nSeed=2\nDifficulty=3\n[Networking]\nport=1\n"


def test_ensure_rcon_logs(tmp_path, caplog):
    import logging
    with caplog.at_level(logging.INFO, logger="avoriontui.server_ini"):
        server_ini.ensure_rcon(tmp_path / "server.ini", os.getuid(), os.getgid())
        server_ini.ensure_rcon(tmp_path / "server.ini", os.getuid(), os.getgid())
    text = caplog.text
    assert "pre-seeded" in text and "already set" in text
    assert "rconPassword=" not in text                    # the password itself is never logged


REAL_INI = """[Game]
Seed=0
Difficulty=0
CollisionDamage=1
PlayerToPlayerDamage=true
motd=
[System]
saveInterval=600
backups=true
[Networking]
isListed=false
rconPassword=pw
[Administration]
maxPlayers=10
name=Avorion Server
accessListMode=Blacklist
"""


def test_every_editable_key_exists_in_a_real_server_ini():
    present = {l.key.lower() for l in server_ini.parse(REAL_INI) if l.key}
    for key in ("name", "maxplayers", "accesslistmode", "motd", "difficulty", "seed", "collisiondamage",
                "playertoplayerdamage", "islisted", "saveinterval", "backups"):
        assert key in present and key in server_ini.EDITABLE


def test_apply_real_keys_and_choices():
    lines = server_ini.parse(REAL_INI)
    out = server_ini.render(server_ini.apply(lines, {"accessListMode": "whitelist", "difficulty": "-2.5",
                                                     "playerToPlayerDamage": "no", "backups": "false", "maxPlayers": "20"}))
    assert "accessListMode=Whitelist" in out and "Difficulty=-2.5" in out
    assert "PlayerToPlayerDamage=false" in out and "backups=false" in out and "maxPlayers=20" in out


ADV_INI = """[Game]
Seed=0
Barrier=true
MapFactions=350
DamageMultiplier=0.600000024
startUpScript=data/scripts/server/server.lua
[Networking]
port=27000
rconPort=27015
rconPassword=pw
[Meta]
Version=2.5.13
"""


def test_advanced_edits_any_key_by_its_current_type():
    lines = server_ini.parse(ADV_INI)
    out = server_ini.render(server_ini.apply(lines, {"barrier": "FALSE", "MapFactions": "400", "damagemultiplier": "0.5",
                                                     "startUpScript": "data/x.lua"}, advanced=True))
    assert "Barrier=false" in out and "MapFactions=400" in out and "DamageMultiplier=0.5" in out
    assert "startUpScript=data/x.lua" in out and "Seed=0" in out
    for bad in ({"Barrier": "maybe"}, {"MapFactions": "many"}, {"DamageMultiplier": "x"}, {"Nope": "1"}, {"Seed": "a\nb"}):
        with pytest.raises(ValueError):
            server_ini.apply(lines, bad, advanced=True)
    for locked in ("port", "rconPort", "Version"):
        with pytest.raises(ValueError, match=locked):
            server_ini.apply(lines, {locked: "1"}, advanced=True)


def test_other_keys_still_refused_without_advanced():
    with pytest.raises(ValueError, match="not an editable"):
        server_ini.apply(server_ini.parse(ADV_INI), {"Barrier": "false"})

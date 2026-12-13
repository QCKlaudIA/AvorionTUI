import os

import pytest

from avoriontui import admins, users
from avoriontui.admins import Admin

A, B = "76561198000000001", "76561198000000002"


@pytest.fixture(autouse=True)
def _account(monkeypatch):
    monkeypatch.setattr(users, "get_service_account", lambda n: users.ServiceAccount(n, os.getuid(), os.getgid()))


def test_validate_steam_id():
    assert admins.validate_steam_id(f" {A} ") == A
    for bad in ("", "123", "7656119800000000", "76561198000000001x", "abc"):
        with pytest.raises(ValueError):
            admins.validate_steam_id(bad)


def test_write_read_roundtrip_and_dedupe(tmp_path):
    p = tmp_path / "admin.xml"
    admins.write_admin_xml(p, [Admin('Jay "the" <b>', A), Admin("dup", A), Admin("Bob", B)], os.getuid(), os.getgid())
    got = admins.read_admin_xml(p)
    assert [a.steam_id for a in got] == [A, B] and got[0].name == 'Jay "the" <b>'
    assert oct(p.stat().st_mode & 0o777) == "0o640"
    with pytest.raises(ValueError):
        admins.write_admin_xml(p, [Admin("x", "nope")], os.getuid(), os.getgid())


def test_read_missing_and_hostile(tmp_path):
    assert admins.read_admin_xml(tmp_path / "none.xml") == []
    p = tmp_path / "admin.xml"
    p.write_text('<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "aaaa">]><administrators><admin name="&a;" id="%s"/></administrators>' % A)
    with pytest.raises(ValueError, match="DTD"):
        admins.read_admin_xml(p)
    p.write_text("<administrators><admin")
    with pytest.raises(ValueError, match="valid XML"):
        admins.read_admin_xml(p)
    p.write_text(f'<administrators><admin name="ok" id="{A}"/><admin id="bad"/></administrators>')
    assert [a.steam_id for a in admins.read_admin_xml(p)] == [A]


def test_set_admins_writes_admin_xml_only(settings):
    notes = admins.set_admins(settings, [Admin("Jay", A), Admin("Bob", B), Admin("Again", A)])
    assert "Restart" in notes[0]
    assert [a.steam_id for a in admins.list_admins(settings)] == [A, B]
    assert not hasattr(settings, "admins")
    with pytest.raises(ValueError):
        admins.set_admins(settings, [Admin("x", "bad")])
    assert [a.steam_id for a in admins.list_admins(settings)] == [A, B]       # unchanged on error


def test_player_lists_are_the_txt_files(settings):
    d = settings.galaxy_dir
    (d / "blacklist.txt").write_text(f"{A}\n# kept comment\n{B} some name\n")
    assert admins.list_players(settings, "blacklist") == [A, B] and admins.list_players(settings, "whitelist") == []
    notes = admins.set_players(settings, "whitelist", [A, f" {B} ", A, ""])
    assert "next start" in notes[0] and (d / "whitelist.txt").read_text() == f"{A}\n{B}\n"
    assert oct((d / "whitelist.txt").stat().st_mode & 0o777) == "0o640"
    admins.set_players(settings, "blacklist", [B, "76561198000000009"])        # A dropped, extra text and comment kept
    assert (d / "blacklist.txt").read_text() == f"# kept comment\n{B} some name\n76561198000000009\n"
    admins.set_players(settings, "blacklist", [])
    assert (d / "blacklist.txt").read_text() == "# kept comment\n"
    for bad in (["Jay"], ["a,b"], ["123"], ["7656119800000000x"]):
        with pytest.raises(ValueError):
            admins.set_players(settings, "whitelist", bad)
    assert (d / "whitelist.txt").read_text() == f"{A}\n{B}\n"                   # unchanged on error
    with pytest.raises(ValueError):
        admins.list_players(settings, "friends")


def test_list_entries_read_names_and_fall_back_to_ids(settings):
    d = settings.galaxy_dir
    assert admins.list_entries(settings, "blacklist") == []
    (d / "blacklist.txt").write_text(f"{A} Some Pilot\n# comment\n{B}\nnot an id\n")
    entries = admins.list_entries(settings, "blacklist")
    assert [(e.steam_id, e.name, e.label) for e in entries] == [(A, "Some Pilot", "Some Pilot"), (B, "", B)]
    admins.set_players(settings, "blacklist", [A])                   # editing keeps the game's "<id> <name>" text
    assert (d / "blacklist.txt").read_text() == f"{A} Some Pilot\n# comment\nnot an id\n"

import os

import pytest

from avoriontui import config, mods, ops, service, steam, system, users
from avoriontui.mods import ModConfigError

SAMPLE = '''-- written by hand
modLocation = ""
forceEnabling = false   -- keep false
mods = {
    {workshopid = "1819452708"},
    {workshopid = "1751636748"},
}
allowed = {
    {id = "2000000001"},
}
'''


@pytest.fixture(autouse=True)
def _account(monkeypatch, env):
    monkeypatch.setattr(users, "get_service_account", lambda n: users.ServiceAccount(n, os.getuid(), os.getgid()))
    monkeypatch.setattr(config, "MOD_CACHE_FILE", env / "cache" / "workshop.json")
    monkeypatch.setattr(service, "is_active", lambda s: False)


def item(wid, title="T", banned=False):
    return steam.WorkshopItem(wid, title, 100, 5, [], banned)


def test_parse_and_render_roundtrip():
    cfg = mods.parse(SAMPLE)
    assert [e.workshop_id for e in cfg.mods] == ["1819452708", "1751636748"]
    assert [e.workshop_id for e in cfg.allowed] == ["2000000001"] and not cfg.force_enabling
    again = mods.parse(mods.render(cfg))
    assert [e.workshop_id for e in again.mods] == [e.workshop_id for e in cfg.mods]
    assert mods.render(again) == mods.render(cfg)
    assert mods.parse("").mods == [] and mods.parse("mods = {}\nallowed = {}").allowed == []


def test_parse_accepts_variants():
    cfg = mods.parse('forceEnabling = true;\nmodLocation = "C:\\\\mods"\nmods = { {workshopid = "1819452708"}, }')
    assert cfg.force_enabling and cfg.mod_location == "C:\\mods"
    assert mods.parse("mods = {\n {workshopid = \"1819452708\"}\n}").mods[0].workshop_id == "1819452708"


@pytest.mark.parametrize("text", [
    "os.execute('rm -rf /')",
    'mods = { {workshopid = "1819452708"} }\nprint("hi")',
    'mods = { {workshopid = "1819452708", path = "x"} }',
    'mods = { {workshopid = 1819452708} }',
    'mods = { {workshopid = "abc"} }',
    'mods = { {id = "1819452708"} }',
    'forceEnabling = "yes"',
    'mods = {}\nmods = {}',
    'extra = 1',
    '--[[ block ]] mods = {}',
    'mods = { {workshopid = "1819452708"}',
    'mods = foo()',
    'mods = { {workshopid = "1819452708" .. "1"} }',
    "x" * 2_000_000,
])
def test_parse_refuses_anything_else(text):
    with pytest.raises(ModConfigError):
        mods.parse(text)


def test_custom_code_message_tells_user_what_to_do():
    with pytest.raises(ModConfigError, match="edit it by hand"):
        mods.parse("os.execute('x')")


def test_load_missing_decorates_and_save_keeps_backup(settings):
    assert mods.load(settings).mods == []
    path = mods.modconfig_path(settings)
    path.write_text(SAMPLE)
    (settings.galaxy_dir / "workshop" / "content" / "445220" / "1819452708").mkdir(parents=True)
    (settings.galaxy_dir / "workshop" / "content" / "445220" / "notanid").mkdir()
    mods._write_cache({"1819452708": {"title": "Cool Mod"}})
    cfg = mods.load(settings)
    assert (cfg.mods[0].title, cfg.mods[0].downloaded, cfg.mods[1].downloaded) == ("Cool Mod", True, False)
    cfg.force_enabling = True
    mods.save(settings, cfg, os.getuid(), os.getgid())
    assert path.with_name("modconfig.lua.bak").read_text() == SAMPLE
    assert "forceEnabling = true" in path.read_text()
    assert oct(path.stat().st_mode & 0o777) == "0o640"


def test_save_refuses_to_write_unreadable_output(settings):
    cfg = mods.ModConfig(mod_location="bad\nline")
    with pytest.raises(ModConfigError):
        mods.save(settings, cfg, os.getuid(), os.getgid())
    assert not mods.modconfig_path(settings).exists()


def test_add_remove(settings, monkeypatch):
    monkeypatch.setattr(steam, "workshop_details", lambda ids: [item(ids[0], "Nice Mod")])
    e = mods.add(settings, "https://steamcommunity.com/sharedfiles/filedetails/?id=1819452708")
    assert (e.workshop_id, e.title, e.kind) == ("1819452708", "Nice Mod", "mods")
    mods.add(settings, "2000000001", "allowed")
    cfg = mods.load(settings)
    assert [m.title for m in cfg.mods] == ["Nice Mod"] and [a.workshop_id for a in cfg.allowed] == ["2000000001"]
    with pytest.raises(ValueError, match="already"):
        mods.add(settings, "1819452708", "allowed")                  # one entry per id, in either list
    with pytest.raises(ValueError):
        mods.add(settings, "2000000002", "nonsense")
    mods.remove(settings, "1819452708")
    assert mods.load(settings).mods == []
    with pytest.raises(ValueError, match="not in"):
        mods.remove(settings, "1819452708")


def test_add_checks_steam(settings, monkeypatch):
    monkeypatch.setattr(steam, "workshop_details", lambda ids: [])
    with pytest.raises(ValueError, match="does not know"):
        mods.add(settings, "1819452708")
    monkeypatch.setattr(steam, "workshop_details", lambda ids: [item(ids[0], "Bad", banned=True)])
    with pytest.raises(ValueError, match="banned"):
        mods.add(settings, "1819452708")

    def down(ids):
        raise steam.SteamError("not reachable")
    monkeypatch.setattr(steam, "workshop_details", down)
    with pytest.raises(steam.SteamError):
        mods.add(settings, "1819452708")
    assert not mods.modconfig_path(settings).exists()                # nothing written on failure


def test_refresh_titles_uses_cache_when_offline(settings, monkeypatch):
    mods.modconfig_path(settings).write_text(SAMPLE)
    monkeypatch.setattr(steam, "workshop_details", lambda ids: [item(i, f"Mod {i}") for i in ids])
    assert [e.title for e in mods.refresh_titles(settings)][:1] == ["Mod 1819452708"]

    def down(ids):
        raise steam.SteamError("offline")
    monkeypatch.setattr(steam, "workshop_details", down)
    with pytest.raises(steam.SteamError):
        mods.refresh_titles(settings)
    assert mods.load(settings).mods[0].title == "Mod 1819452708"      # cache still serves the titles


def test_ops_need_stopped_galaxy_and_audit(settings, user, monkeypatch):
    monkeypatch.setattr(steam, "workshop_details", lambda ids: [item(ids[0], "Nice")])
    notes = ops.add_mod(settings, user, "1819452708", "mods")
    assert "next start" in notes[0] and "add-mod" in config.LOG_FILE.read_text()
    monkeypatch.setattr(service, "is_active", lambda s: True)
    with pytest.raises(system.CommandError):
        ops.remove_mod(settings, user, "1819452708")
    monkeypatch.setattr(service, "is_active", lambda s: False)
    assert "Removed" in ops.remove_mod(settings, user, "1819452708")[0]

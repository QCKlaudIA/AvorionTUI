"""Headless smoke tests of the TUI shell and the screens (Textual's test pilot)."""

import asyncio
import os

from avoriontui import installer, ops, podman, rcon, service, users
from avoriontui.tui import app as tui_app
from avoriontui.tui.screens import dashboard
from avoriontui.tui.screens import galaxies as galaxies_screen
from avoriontui.tui.screens import mods as mods_screen
from avoriontui.tui.screens import server as server_screen
from avoriontui.tui.screens import settings as settings_screen


def _patch(monkeypatch, running=True, players=("jay", "bob")):
    monkeypatch.setattr(service, "status", lambda s: service.ServiceStatus(
        "loaded", "active" if running else "inactive", "running" if running else "dead", "today", 1))
    monkeypatch.setattr(installer, "version_info", lambda s: installer.VersionInfo("17839201", "public", "17900000", True, ["17839201"]))
    monkeypatch.setattr(installer, "is_installed", lambda s: True)
    monkeypatch.setattr(service, "crash_events", lambda s: ["2026-12-01T10:00:00 server crashed: exit status 139"])
    monkeypatch.setattr(service, "journal", lambda s, n=200, since=None: ["2026-12-01T10:00:00 host x: started"])
    monkeypatch.setattr(rcon, "online_players", lambda s: list(players))
    monkeypatch.setattr(podman, "list_images", lambda n: [])
    monkeypatch.setattr(users, "list_tui_users", lambda: ["jay"])
    monkeypatch.setattr(users, "get_service_account", lambda n: users.ServiceAccount(n, os.getuid(), os.getgid()))


def _text(widget) -> str:
    return str(widget.render())


def _run(app_factory, body):
    async def go():
        app = app_factory()
        async with app.run_test(size=(140, 45)) as pilot:
            await pilot.pause(0.3)
            await body(app, pilot)
    asyncio.run(go())


def test_dashboard_shows_state(settings, user, env, monkeypatch):
    _patch(monkeypatch)
    (settings.galaxy_dir / "server.ini").write_text("Name=My Galaxy\nMaxPlayers=20\n")

    async def body(app, pilot):
        await pilot.pause(0.5)
        await app.workers.wait_for_complete()
        await pilot.pause()
        screen = app.screen
        assert isinstance(screen, dashboard.DashboardScreen)
        game, status, activity = (_text(screen.query_one(i)) for i in ("#game", "#status", "#activity"))
        assert "avorion_galaxy" in game and "2/20" in game and "jay" in game
        assert "My Galaxy" in status
        assert "update available" in status and "17839201" in status
        assert "exit status 139" in activity
        await pilot.press("m")
        await pilot.pause(0.3)
        assert isinstance(app.screen, mods_screen.ModsScreen)
    _run(lambda: tui_app.AvorionTUI(settings, user), body)


def test_dashboard_stopped_and_rcon_error(settings, user, env, monkeypatch):
    _patch(monkeypatch, running=False)

    async def body(app, pilot):
        await pilot.pause(0.5)
        await app.workers.wait_for_complete()
        assert "server not running" in _text(app.screen.query_one("#game"))
    _run(lambda: tui_app.AvorionTUI(settings, user), body)

    _patch(monkeypatch, running=True)

    def boom(s):
        raise rcon.RconError("RCON is disabled")
    monkeypatch.setattr(rcon, "online_players", boom)

    async def body2(app, pilot):
        await pilot.pause(0.5)
        await app.workers.wait_for_complete()
        assert "RCON is disabled" in _text(app.screen.query_one("#game"))
    _run(lambda: tui_app.AvorionTUI(settings, user), body2)


def test_quiet_operation_toasts_and_failure_opens_dialog(settings, user, env, monkeypatch):
    _patch(monkeypatch)

    async def body(app, pilot):
        app.run_operation("Ok op", lambda: ["note one"], quiet=True)
        await app.workers.wait_for_complete()
        await pilot.pause()
        assert any("note one" in n.message for n in app._notifications)

        def fail():
            raise RuntimeError("kaboom")
        app.run_operation("Bad op", fail, quiet=True)
        await app.workers.wait_for_complete()
        await pilot.pause()
        assert type(app.screen).__name__ == "ProgressLogDialog"
    _run(lambda: tui_app.AvorionTUI(settings, user), body)


def test_navigation_galaxies_server_settings(settings, user, env, monkeypatch):
    _patch(monkeypatch)
    for name in ("avorion_galaxy", "second"):
        d = settings.galaxies_dir / name
        d.mkdir(exist_ok=True)
        (d / "server.ini").write_text("Name=My Galaxy\nMaxPlayers=10\nSeed=abc\nrconPassword=secretpw\nUnknown=1\n")

    async def body(app, pilot):
        await pilot.press("g")
        await pilot.pause(0.3)
        assert isinstance(app.screen, galaxies_screen.GalaxiesScreen)
        table = app.screen.query_one("#table")
        assert table.row_count == 2 and app.screen._selected() in ("avorion_galaxy", "second")
        await pilot.press("s")
        await pilot.pause(0.5)
        await app.workers.wait_for_complete()
        assert isinstance(app.screen, server_screen.ServerScreen)
        assert "17839201" in _text(app.screen.query_one("#info"))
        await pilot.press("c")
        await pilot.pause(0.5)
        assert isinstance(app.screen, settings_screen.SettingsScreen)
        assert app.screen.query_one("#f-port").value == "27000"
        ini = app.screen.query_one("#ini")
        shown = [str(ini.get_row_at(i)[1]) for i in range(ini.row_count)]
        assert "secretpw" not in " ".join(shown) and "(hidden)" in shown and "My Galaxy" in shown
        assert "Unknown" not in [str(ini.get_row_at(i)[0]) for i in range(ini.row_count)]
        app.screen.query_one("#toggle-advanced").press()                 # advanced: every key, still no secrets
        await pilot.pause()
        keys = [str(ini.get_row_at(i)[0]) for i in range(ini.row_count)]
        assert "Unknown" in keys and "secretpw" not in " ".join(str(ini.get_row_at(i)[1]) for i in range(ini.row_count))
        app.screen.query_one("#toggle-advanced").press()
        await pilot.pause()
        assert "Unknown" not in [str(ini.get_row_at(i)[0]) for i in range(ini.row_count)]
    _run(lambda: tui_app.AvorionTUI(settings, user), body)


def test_galaxies_set_active_and_backup_buttons(settings, user, env, monkeypatch):
    _patch(monkeypatch)
    (settings.galaxies_dir / "second").mkdir()
    (settings.galaxies_dir / "second" / "server.ini").write_text("Seed=1\n")
    seen = []
    monkeypatch.setattr(ops, "set_active_galaxy", lambda s, u, n: seen.append(("active", n)) or [])
    monkeypatch.setattr(ops, "backup_galaxy", lambda s, u, n=None: seen.append(("backup", n)))

    async def body(app, pilot):
        await pilot.press("g")
        await pilot.pause(0.3)
        screen = app.screen
        screen.query_one("#table").move_cursor(row=1)
        await pilot.pause()
        selected = screen._selected()
        screen.query_one("#activate").press()
        await pilot.pause()
        await app.workers.wait_for_complete()
        screen.query_one("#backup").press()
        await pilot.pause()
        await app.workers.wait_for_complete()
        assert seen == [("active", selected), ("backup", selected)]
    _run(lambda: tui_app.AvorionTUI(settings, user), body)


def test_settings_container_save_validates(settings, user, env, monkeypatch):
    _patch(monkeypatch)
    seen = {}
    monkeypatch.setattr(ops, "update_tool_settings", lambda s, u, ch: seen.update(ch) or [])

    async def body(app, pilot):
        await pilot.press("c")
        await pilot.pause(0.5)
        screen = app.screen
        screen.query_one("#f-keep_images").value = "5"
        screen.query_one("#f-port").value = "x"
        screen.query_one("#save-container").press()
        await pilot.pause()
        assert "enter a number" in _text(screen.query_one("#container-error")) and not seen
        screen.query_one("#f-port").value = "27000"
        screen.query_one("#f-backup_format").value = "tar.zst"
        screen.query_one("#save-container").press()
        await app.workers.wait_for_complete()
        await pilot.pause()
        assert seen == {"keep_images": 5, "backup_format": "tar.zst"}
    _run(lambda: tui_app.AvorionTUI(settings, user), body)


def test_not_installed_starts_on_server_screen(settings, user, env, monkeypatch):
    _patch(monkeypatch)
    monkeypatch.setattr(installer, "is_installed", lambda s: False)

    async def body(app, pilot):
        await pilot.pause(0.5)
        assert isinstance(app.screen, server_screen.ServerScreen)
    _run(lambda: tui_app.AvorionTUI(settings, user), body)


def test_mods_screen_lists_and_search_needs_key(settings, user, env, monkeypatch):
    from avoriontui import config as cfg
    _patch(monkeypatch)
    monkeypatch.setattr(cfg, "MOD_CACHE_FILE", env / "cache" / "workshop.json")
    (settings.galaxy_dir / "modconfig.lua").write_text(
        'modLocation = ""\nforceEnabling = false\nmods = {\n {workshopid = "1819452708"},\n}\nallowed = {\n {id = "1751636748"},\n}\n')
    (settings.galaxy_dir / "workshop" / "content" / "445220" / "1819452708").mkdir(parents=True)

    async def body(app, pilot):
        await pilot.press("m")
        await pilot.pause(0.3)
        screen = app.screen
        table = screen.query_one("#table")
        assert table.row_count == 2
        rows = [[str(c) for c in table.get_row_at(i)] for i in range(2)]
        assert rows[0][1:] == ["1819452708", "-", "yes"] and rows[1][3] == "no"
        assert "id=1819452708" in _text(screen.query_one("#url"))
        screen.query_one("#search").press()
        await pilot.pause()
        assert isinstance(app.screen, mods_screen.ModsScreen)               # no key: only a notice
        assert any("API key" in n.message for n in app._notifications)
    _run(lambda: tui_app.AvorionTUI(settings, user), body)


def test_mods_screen_shows_custom_code_error(settings, user, env, monkeypatch):
    _patch(monkeypatch)
    (settings.galaxy_dir / "modconfig.lua").write_text("os.execute('x')\n")

    async def body(app, pilot):
        await pilot.press("m")
        await pilot.pause(0.3)
        assert "custom code" in _text(app.screen.query_one("#hint"))
    _run(lambda: tui_app.AvorionTUI(settings, user), body)


def test_ini_table_is_as_tall_as_its_rows_or_the_screen(settings, user, env, monkeypatch):
    _patch(monkeypatch)
    many = "\n".join(f"Key{i}=v{i}" for i in range(120))
    (settings.galaxy_dir / "server.ini").write_text("[Game]\nName=x\nMaxPlayers=10\nSeed=1\n" + many + "\n")

    async def body(app, pilot):
        await pilot.press("c")
        await pilot.pause(0.6)
        screen = app.screen
        table = screen.query_one("#ini")
        assert table.row_count == 3
        assert table.outer_size.height == 3 + 3                      # rows + header + border: no empty space
        screen.query_one("#toggle-advanced").press()
        await pilot.pause(0.6)
        assert table.row_count == 123
        button = screen.query_one("#edit-ini")
        assert table.outer_size.height < 123 + 3                      # capped to what fits ...
        assert table.outer_size.height > 10                           # ... but uses the space
        assert button.region.bottom <= screen.size.height             # buttons stay on screen
        screen.query_one("#toggle-advanced").press()
        await pilot.pause(0.6)
        assert table.outer_size.height == 6
    _run(lambda: tui_app.AvorionTUI(settings, user), body)


def test_quit_waits_for_running_operation_only(settings, user, env, monkeypatch):
    import threading
    _patch(monkeypatch)
    release = threading.Event()
    exits = []

    async def body(app, pilot):
        monkeypatch.setattr(app, "exit", lambda *a, **k: exits.append(1))
        app.run_operation("Slow op", lambda: release.wait(10) and None, quiet=True)
        await pilot.pause(0.2)
        assert app.operations_running() == 1
        await pilot.press("q")
        await pilot.pause(0.2)
        assert not exits and app._quit_pending                    # still running: no exit yet
        release.set()
        for _ in range(50):
            await pilot.pause(0.1)
            if exits:
                break
        assert exits and app.operations_running() == 0            # quits by itself when the operation ended
        exits.clear()
        app._quit_pending = False
        await pilot.press("q")
        await pilot.pause(0.2)
        assert exits                                              # nothing running: immediate
    _run(lambda: tui_app.AvorionTUI(settings, user), body)


def test_kick_and_ban_pick_from_online_players_with_confirm(settings, user, env, monkeypatch):
    from avoriontui.tui.widgets.dialogs import ConfirmDialog, PlayerPickerDialog
    _patch(monkeypatch, players=("jay", "[bold]bob"))
    sent = []
    monkeypatch.setattr(ops, "kick", lambda s, u, name: sent.append(("kick", name)) or ["ok"])
    monkeypatch.setattr(ops, "ban", lambda s, u, name: sent.append(("ban", name)) or ["ok"])

    async def body(app, pilot):
        await pilot.pause(0.5)
        await app.workers.wait_for_complete()
        await pilot.pause(0.3)
        app.screen.query_one("#kick").press()
        await pilot.pause()
        assert isinstance(app.screen, PlayerPickerDialog)
        options = app.screen.query_one("#players")
        assert options.option_count == 2
        await pilot.press("down", "enter")                       # second player (name with brackets)
        await pilot.pause()
        assert isinstance(app.screen, ConfirmDialog)
        app.screen.query_one("#no").press()                      # cancel: nothing sent
        await pilot.pause()
        assert not sent
        app.screen.query_one("#ban").press()
        await pilot.pause()
        await pilot.press("enter")                               # first player
        await pilot.pause()
        app.screen.query_one("#yes").press()
        await pilot.pause()
        await app.workers.wait_for_complete()
        assert sent == [("ban", "jay")]
        app.screen.query_one("#kick").press()
        await pilot.pause()
        await pilot.press("down", "enter")
        await pilot.pause()
        app.screen.query_one("#yes").press()
        await pilot.pause()
        await app.workers.wait_for_complete()
        assert sent[-1] == ("kick", "[bold]bob")
    _run(lambda: tui_app.AvorionTUI(settings, user), body)


def test_kick_without_players_only_notifies(settings, user, env, monkeypatch):
    _patch(monkeypatch, players=())

    async def body(app, pilot):
        await pilot.pause(0.5)
        await app.workers.wait_for_complete()
        app.screen.query_one("#kick").press()
        await pilot.pause()
        assert isinstance(app.screen, dashboard.DashboardScreen)
        assert any("No players" in n.message for n in app._notifications)
    _run(lambda: tui_app.AvorionTUI(settings, user), body)


def test_unban_picks_from_blacklist_names(settings, user, env, monkeypatch):
    from avoriontui.tui.widgets.dialogs import ConfirmDialog, PlayerPickerDialog
    _patch(monkeypatch)
    (settings.galaxy_dir / "blacklist.txt").write_text("76561198000000001 Some Pilot\n76561198000000002\n")
    sent = []
    monkeypatch.setattr(ops, "unban", lambda s, u, name: sent.append(name) or ["ok"])

    async def body(app, pilot):
        await pilot.pause(0.4)
        app.screen.query_one("#unban").press()
        await pilot.pause()
        assert isinstance(app.screen, PlayerPickerDialog) and app.screen.query_one("#players").option_count == 2
        await pilot.press("down", "enter")                       # the entry without a name: the id is used
        await pilot.pause()
        assert isinstance(app.screen, ConfirmDialog)
        app.screen.query_one("#yes").press()
        await pilot.pause()
        await app.workers.wait_for_complete()
        assert sent == ["76561198000000002"]
    _run(lambda: tui_app.AvorionTUI(settings, user), body)


def test_unban_with_empty_blacklist_explains(settings, user, env, monkeypatch):
    _patch(monkeypatch)

    async def body(app, pilot):
        await pilot.pause(0.4)
        app.screen.query_one("#unban").press()
        await pilot.pause()
        assert isinstance(app.screen, dashboard.DashboardScreen)
        assert any("blacklist is empty" in n.message for n in app._notifications)
    _run(lambda: tui_app.AvorionTUI(settings, user), body)


def test_new_galaxy_asks_name_seed_and_difficulty(settings, user, env, monkeypatch):
    from avoriontui.tui.widgets.dialogs import InputDialog
    _patch(monkeypatch)
    seen = []
    monkeypatch.setattr(ops, "new_galaxy", lambda s, u, n, seed, level: seen.append((n, seed, level)) or iter(()))

    async def body(app, pilot):
        await pilot.press("g")
        await pilot.pause(0.3)
        app.screen.query_one("#new").press()
        for answer in ("seedtest", "12345"):
            await pilot.pause()
            assert isinstance(app.screen, InputDialog)
            app.screen.query_one("#value").value = answer
            app.screen.query_one("#ok").press()
        await pilot.pause()
        assert isinstance(app.screen, InputDialog) and "Difficulty" in str(app.screen.query_one("Label").render())
        app.screen.query_one("#value").value = "9"                      # out of range: the dialog stays open
        app.screen.query_one("#ok").press()
        await pilot.pause()
        assert isinstance(app.screen, InputDialog)
        app.screen.query_one("#value").value = "-2"
        app.screen.query_one("#ok").press()
        await pilot.pause()
        await app.workers.wait_for_complete()
        assert seen == [("seedtest", "12345", -2)]
    _run(lambda: tui_app.AvorionTUI(settings, user), body)


def test_settings_reload_after_active_galaxy_changes(settings, user, env, monkeypatch):
    _patch(monkeypatch)
    for name, seed in (("avorion_galaxy", "1"), ("second", "12345")):
        d = settings.galaxies_dir / name
        d.mkdir(exist_ok=True)
        (d / "server.ini").write_text(f"[Game]\nSeed={seed}\n")

    def seed_shown(app):
        ini = app.screen.query_one("#ini")
        return [str(ini.get_row_at(i)[1]) for i in range(ini.row_count) if str(ini.get_row_at(i)[0]) == "Seed"]

    async def body(app, pilot):
        await pilot.press("c")
        await pilot.pause(0.5)
        assert seed_shown(app) == ["1"]
        await pilot.press("d")
        await pilot.pause(0.3)
        settings.active_galaxy = "second"                     # what Galaxies > Set active does
        await pilot.press("c")
        await pilot.pause(0.5)
        assert seed_shown(app) == ["12345"]
    _run(lambda: tui_app.AvorionTUI(settings, user), body)

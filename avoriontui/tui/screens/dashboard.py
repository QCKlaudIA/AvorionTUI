"""Dashboard: service state, build/branch, active galaxy, players, activity + crash log.

Buttons: Start, Stop, Restart, Say, Kick, Ban, Unban, Save now, Backup galaxy (all quiet).
Adapted from SatisfactoryTUI/factorioTUI.
"""

import logging
from collections.abc import Callable
from typing import Any

from textual import on, work
from textual.app import ComposeResult
from textual.containers import Horizontal
from textual.markup import escape
from textual.screen import Screen
from textual.widgets import Button, Footer, Header, Static

from ... import admins, installer, ops, rcon, server_ini, service, system
from ..widgets.dialogs import ConfirmDialog, InputDialog, PlayerPickerDialog

log = logging.getLogger(__name__)


class DashboardScreen(Screen):
    DEFAULT_CSS = """
    DashboardScreen #top { height: auto; }
    DashboardScreen .box { border: round $primary; padding: 0 1; height: auto; min-height: 8; width: 1fr; }
    DashboardScreen #activity { height: 1fr; min-height: 8; }
    DashboardScreen #buttons { height: auto; padding: 1 0; }
    DashboardScreen Button { margin-right: 2; }
    """
    BINDINGS = [("r", "refresh", "Refresh")]

    def __init__(self) -> None:
        super().__init__()
        self._players = 0
        self._names: list[str] = []
        self._running = False

    def compose(self) -> ComposeResult:
        yield Header()
        with Horizontal(id="top"):
            yield Static("loading...", id="status", classes="box")
            yield Static("", id="game", classes="box")
        yield Static("", id="activity", classes="box")
        with Horizontal(id="buttons"):
            yield Button("Start", id="start", variant="success")
            yield Button("Stop", id="stop", variant="error")
            yield Button("Restart", id="restart", variant="warning")
            yield Button("Say", id="say")
            yield Button("Kick", id="kick")
            yield Button("Ban", id="ban", variant="error")
            yield Button("Unban", id="unban")
            yield Button("Save now", id="save")
            yield Button("Backup galaxy", id="backup")
        yield Footer()

    def on_mount(self) -> None:
        self.query_one("#status").border_title = "Server"
        self.query_one("#game").border_title = "Game"
        self.query_one("#activity").border_title = "Recent activity and crashes (all users)"
        self.refresh_data()
        self.set_interval(5, self.refresh_data)

    def action_refresh(self) -> None:
        self.refresh_data()

    def refresh_data(self) -> None:
        if self.is_attached:
            self._load()

    @work(thread=True, exclusive=True, exit_on_error=False)
    def _load(self) -> None:
        settings = self.app.settings
        data: dict[str, Any] = {}
        try:
            data["status"] = service.status(settings)
            data["versions"] = installer.version_info(settings)
        except Exception as exc:                      # keep the dashboard alive on any backend error
            log.exception("dashboard refresh failed")
            data["error"] = f"{type(exc).__name__}: {exc}"
        if data.get("status") is not None and data["status"].running:
            try:
                data["players"] = rcon.online_players(settings)
            except Exception as exc:
                data["rcon_error"] = str(exc)
        data["ini"] = server_ini.read_values(settings.galaxy_dir / "server.ini")
        data["activity"] = system.read_audit_tail(15)
        try:
            data["crashes"] = service.crash_events(settings)
        except Exception:                             # the journal is a bonus, never break the dashboard
            log.exception("reading restarts from the journal failed")
            data["crashes"] = []
        self.app.call_from_thread(self._apply, data)

    def _apply(self, data: dict[str, Any]) -> None:
        if not self.is_attached:
            return
        settings = self.app.settings
        if "error" in data:
            self.query_one("#status", Static).update(f"[red]{escape(data['error'])}[/red]")
        else:
            st, vi = data["status"], data["versions"]
            colour = {"active": "green", "failed": "red", "not-installed": "yellow"}.get(st.active_state, "yellow")
            lines = [f"Service  [{colour}]{st.active_state}/{st.sub_state}[/{colour}]"
                     + (f"  since {escape(st.since)}" if st.running and st.since else "")]
            target = f"{vi.target or '?'} ({'pinned' if settings.pinned_build else vi.branch})"
            lines.append(f"Build    {escape(vi.installed or '-')}   target {escape(target)}"
                         + ("   [b yellow]update available[/b yellow]" if vi.update_available else ""))
            lines.append(f"Ports    {settings.port} tcp+udp (game)   27003, 27020, 27021 udp")
            ini = data.get("ini", {})
            lines.append(f"Name     {escape(ini.get('name') or '-')}   max players {escape(ini.get('maxplayers') or '?')}")
            self.query_one("#status", Static).update("\n".join(lines))
            self._running = st.running
        players = data.get("players") or []
        self._players = len(players)
        self._names = list(players)
        game = [f"Galaxy   {escape(settings.active_galaxy)}"]
        if data.get("rcon_error"):
            game.append(f"[red]RCON: {escape(data['rcon_error'])}[/red]")
        elif self._running:
            game.append(f"Players  {len(players)}/{data.get('ini', {}).get('maxplayers') or '?'}")
            game += [f"  {escape(p)}" for p in players[:8]]
        else:
            game.append("[dim]server not running[/dim]")
        self.query_one("#game", Static).update("\n".join(game))
        entries = [(ln[:19], f"[red]{escape(ln)}[/red]") for ln in data.get("crashes", [])]
        entries += [(ln[:19], escape(ln)) for ln in data["activity"]]
        entries.sort(key=lambda e: e[0])                       # both logs start with an ISO timestamp
        self.query_one("#activity", Static).update(
            "\n".join(text for _, text in entries[-15:]) or "[dim]nothing logged yet[/dim]")

    def _confirm_if_players(self, what: str, action: Callable[[], None]) -> None:
        if not self._players:
            action()
            return
        self.app.push_screen(ConfirmDialog(f"{self._players} player(s) online.\n{what} anyway?"),
                             lambda ok: action() if ok else None)

    @on(Button.Pressed, "#start")
    def _start(self) -> None:
        self.app.run_operation("Start server", ops.start_server, self.app.settings, self.app.user, quiet=True)

    @on(Button.Pressed, "#stop")
    def _stop(self) -> None:
        self._confirm_if_players("Stop", lambda: self.app.run_operation(
            "Stop server", ops.stop_server, self.app.settings, self.app.user, quiet=True))

    @on(Button.Pressed, "#restart")
    def _restart(self) -> None:
        self._confirm_if_players("Restart", lambda: self.app.run_operation(
            "Restart server", ops.restart_server, self.app.settings, self.app.user, quiet=True))

    @on(Button.Pressed, "#say")
    def _say(self) -> None:
        def got(text: str | None) -> None:
            if text:
                self.app.run_operation("Say", ops.say, self.app.settings, self.app.user, text, quiet=True)
        self.app.push_screen(InputDialog("Message to all players:", validator=lambda v: None if v.strip() else "empty"), got)

    def _player_action(self, action: str, verb: str) -> None:
        app = self.app

        def run(name: str) -> None:
            app.run_operation(verb, getattr(ops, action), app.settings, app.user, name, quiet=True)

        if action == "unban":                                  # banned players are offline: pick from the blacklist
            try:
                entries = admins.list_entries(app.settings, "blacklist")
            except (OSError, ValueError):
                entries = []
            if not entries:
                self.notify("The blacklist is empty. The running game writes blacklist.txt when it stops, "
                            "so bans made since the last stop are not listed yet.", severity="warning", timeout=10)
                return

            labels = {e.steam_id: e.label for e in entries}

            def unban_picked(steam_id: str | None) -> None:
                if steam_id:
                    app.push_screen(ConfirmDialog(f"Unban [b]{escape(labels[steam_id])}[/b]?"),
                                    lambda ok: run(steam_id) if ok else None)
            app.push_screen(PlayerPickerDialog(
                f"Blacklist ({len(entries)}): choose who to unban",
                [f"{e.name}  ({e.steam_id})" if e.name else e.steam_id for e in entries],
                [e.steam_id for e in entries]), unban_picked)
            return
        names = list(self._names)
        if not names:
            self.notify("No players online.", severity="warning")
            return

        def picked(name: str | None) -> None:
            if name:
                app.push_screen(ConfirmDialog(f"{action.capitalize()} player [b]{escape(name)}[/b]?"),
                                lambda ok: run(name) if ok else None)
        app.push_screen(PlayerPickerDialog(f"Online players ({len(names)}): choose who to {action}", names), picked)

    @on(Button.Pressed, "#kick")
    def _kick(self) -> None:
        self._player_action("kick", "Kick player")

    @on(Button.Pressed, "#ban")
    def _ban(self) -> None:
        self._player_action("ban", "Ban player")

    @on(Button.Pressed, "#unban")
    def _unban(self) -> None:
        self._player_action("unban", "Unban player")

    @on(Button.Pressed, "#save")
    def _save(self) -> None:
        self.app.run_operation("Save galaxy", ops.save_now, self.app.settings, self.app.user, quiet=True)

    @on(Button.Pressed, "#backup")
    def _backup(self) -> None:
        self.app.run_operation("Backup galaxy", ops.backup_galaxy, self.app.settings, self.app.user, quiet=True)

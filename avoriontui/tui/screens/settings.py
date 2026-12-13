"""Settings tabs:
  Server    - server.ini values of the active galaxy (edited one at a time, secrets never shown,
              empty = keep); only possible while the server is stopped
  Container - ports, keep backups/images, backup format, Steam Web API key
              (never prefilled; also settable with `avoriontui set-api-key`)
  Players   - admins (admin.xml, Steam64 ids), whitelist.txt, blacklist.txt (Steam64 ids)
  Access    - TUI users (group avoriontui), new RCON password
"""

import logging
import re
from typing import Any

from textual import on
from textual.app import ComposeResult
from textual.containers import Horizontal, VerticalScroll
from textual.markup import escape
from textual.screen import Screen
from textual.widgets import Button, DataTable, Footer, Header, Input, Label, Static, TabbedContent, TabPane

from ... import admins, config, ops, server_ini, users
from ..widgets.dialogs import ConfirmDialog, InputDialog

log = logging.getLogger(__name__)

NUMBER_FIELDS = (("port", "Game port (tcp+udp)"), ("rcon_port", "RCON port (loopback only)"),
                 ("keep_backups", "Backups to keep per galaxy"), ("keep_images", "Images to keep"))


class SettingsScreen(Screen):
    DEFAULT_CSS = """
    SettingsScreen VerticalScroll { padding: 1 2; }
    SettingsScreen Button { margin: 1 2 0 0; }
    SettingsScreen DataTable { height: auto; border: round $primary; }
    SettingsScreen .row { height: auto; }
    """
    BINDINGS = [("r", "refresh", "Refresh")]
    _advanced = False

    def compose(self) -> ComposeResult:
        yield Header()
        with TabbedContent():
            with TabPane("Server", id="tab-server"):
                with VerticalScroll():
                    yield Static("", id="ini-hint")
                    yield DataTable(id="ini", cursor_type="row", zebra_stripes=True)
                    with Horizontal(classes="row"):
                        yield Button("Edit value", id="edit-ini", variant="primary")
                        yield Button("Advanced: all keys", id="toggle-advanced")
            with TabPane("Container", id="tab-container"):
                with VerticalScroll():
                    yield Label("Backup format (tar.gz or tar.zst; zst needs the zstd program)")
                    yield Input(id="f-backup_format")
                    for key, label in NUMBER_FIELDS:
                        yield Label(label)
                        yield Input(id=f"f-{key}", type="integer")
                    yield Static("", id="container-error")
                    with Horizontal(classes="row"):
                        yield Button("Save", id="save-container", variant="primary")
                        yield Button("Set Steam API key", id="api-key")
                        yield Button("Clear API key", id="api-key-off")
                    yield Static("[dim]API key from a terminal: sudo avoriontui set-api-key[/dim]")
            with TabPane("Players", id="tab-players"):
                with VerticalScroll():
                    yield Static("", id="admins-info")
                    with Horizontal(classes="row"):
                        yield Button("Add admin", id="add-admin")
                        yield Button("Remove admin", id="remove-admin", variant="error")
                        yield Button("Edit whitelist", id="edit-whitelist")
                        yield Button("Edit blacklist", id="edit-blacklist")
                    yield Static("[dim]All of this needs the server stopped and applies at the next start.[/dim]")
            with TabPane("Access", id="tab-access"):
                with VerticalScroll():
                    yield Static("", id="users-info")
                    with Horizontal(classes="row"):
                        yield Button("Add user", id="add-user")
                        yield Button("Remove user", id="remove-user", variant="error")
                        yield Button("New RCON password", id="rcon-pw", variant="warning")
        yield Footer()

    def on_mount(self) -> None:
        self.query_one("#ini", DataTable).add_columns("Key", "Value", "Section")
        self.refresh_data()

    def action_refresh(self) -> None:
        self.refresh_data()

    # --- data --------------------------------------------------------------------------------
    def refresh_data(self) -> None:
        if not self.is_attached:
            return
        s = self.app.settings
        for key, _ in NUMBER_FIELDS:
            widget = self.query_one(f"#f-{key}", Input)
            if not widget.has_focus:
                widget.value = str(getattr(s, key))
        fmt = self.query_one("#f-backup_format", Input)
        if not fmt.has_focus:
            fmt.value = s.backup_format
        self._load_ini()
        self.query_one("#admins-info", Static).update(
            f"Admins ({escape(str(s.galaxy_dir / 'admin.xml'))}):\n" + self._admin_lines()
            + f"\n\nAccess list mode: {escape(server_ini.read_values(s.galaxy_dir / 'server.ini').get('accesslistmode') or '?')}"
            + " (accessListMode on the Server tab)"
            + "\n\nWhitelist:\n" + self._entry_lines("whitelist")
            + "\n\nBlacklist:\n" + self._entry_lines("blacklist")
            + "\n\n[dim]The running game keeps both lists in memory and writes the files when it stops, so "
              "changes made in its own console show up here after a stop.[/dim]")
        try:
            names = users.list_tui_users()
        except Exception as exc:
            names = []
            log.warning("cannot list tui users: %s", exc)
        self.query_one("#users-info", Static).update(
            f"Members of group '{config.ACCESS_GROUP}' (sudo/wheel members always have access):\n"
            + ("\n".join(f"  {escape(n)}" for n in names) or "  [dim]none[/dim]")
            + f"\n\nSteam Web API key: {'[green]set[/green]' if s.steam_web_api_key else '[dim]not set[/dim]'} (never shown)")

    def _admin_lines(self) -> str:
        try:
            found = admins.list_admins(self.app.settings)
        except (OSError, ValueError) as exc:
            return f"  [red]{escape(str(exc))}[/red]"
        return "\n".join(f"  {escape(a.steam_id)}  {escape(a.name)}" for a in found) or "  [dim]none[/dim]"

    def _entry_lines(self, kind: str) -> str:
        try:
            found = admins.list_entries(self.app.settings, kind)
        except (OSError, ValueError):
            found = []
        return "\n".join(f"  {escape(e.steam_id)}  {escape(e.name)}" for e in found) or "  [dim]none[/dim]"

    def _players(self, kind: str) -> list[str]:
        try:
            return admins.list_players(self.app.settings, kind)
        except (OSError, ValueError):
            return []

    def _load_ini(self) -> None:
        table = self.query_one("#ini", DataTable)
        table.clear()
        path = self.app.settings.galaxy_dir / "server.ini"
        try:
            lines = server_ini.load(path)
        except OSError:
            self.query_one("#ini-hint", Static).update(
                f"[yellow]{escape(str(path))} does not exist yet; start the server once.[/yellow]")
            return
        shown = 0
        for line in lines:
            if line.key is None:
                continue
            low = line.key.lower()
            secret = low in {k.lower() for k in server_ini.SECRET_KEYS}
            if self._advanced:
                editable = low not in server_ini.LOCKED
            else:
                editable = low in server_ini.EDITABLE or secret
            if editable:
                value = "(hidden)" if secret else (line.value or "")
                if len(value) > 70:
                    value = value[:67] + "..."
                table.add_row(line.key, value, line.section, key=line.key)
                shown += 1
        mode = "all keys (advanced)" if self._advanced else "common keys"
        self.query_one("#ini-hint", Static).update(
            f"{escape(str(path))}: {shown} editable value(s), {mode}. Editing needs the server stopped; "
            "changes apply at the next start." + ("" if self._advanced else " Use Advanced for every key."))
        self.query_one("#toggle-advanced", Button).label = "Common keys only" if self._advanced else "Advanced: all keys"
        self.call_after_refresh(self._fit_table)

    def _fit_table(self) -> None:
        """Height of the key table: as many rows as there are keys, or what fits on the screen,
        whichever is smaller (the hint above and the buttons below stay visible)."""
        try:
            table = self.query_one("#ini", DataTable)
            pane = self.query_one("#tab-server VerticalScroll")
            hint = self.query_one("#ini-hint", Static)
            row = self.query_one("#tab-server .row")
        except Exception:
            return
        if pane.size.height <= 0:                      # tab not shown yet: fitted again when it is
            return
        free = pane.size.height - 2 - hint.outer_size.height - row.outer_size.height   # 2 = pane padding
        table.styles.height = max(5, min(table.row_count + 3, free))                   # +3 = header and border

    def on_resize(self, event: Any) -> None:
        self.call_after_refresh(self._fit_table)

    @on(TabbedContent.TabActivated)
    def _tab_changed(self) -> None:
        self.call_after_refresh(self._fit_table)

    # --- server tab ----------------------------------------------------------------------------
    @on(Button.Pressed, "#edit-ini")
    def _edit_ini(self) -> None:
        table = self.query_one("#ini", DataTable)
        if table.row_count == 0:
            self.notify("Nothing to edit.", severity="warning")
            return
        key = str(table.get_row_at(table.cursor_row)[0])
        advanced = self._advanced
        path = self.app.settings.galaxy_dir / "server.ini"
        try:
            lines = server_ini.load(path)
        except OSError:
            self.notify(f"Cannot read {path}", severity="error")
            return
        value = server_ini.get(lines, key) or ""          # the full value (the table shortens long ones)
        secret = key.lower() in {k.lower() for k in server_ini.SECRET_KEYS}
        app = self.app

        def got(new: str | None) -> None:
            if new is None or (secret and new == "") or (not secret and new == value):
                return
            app.run_operation(f"Change {key}", ops.save_server_ini, app.settings, app.user, {key: new}, advanced,
                              quiet=True)
            self.set_timer(2, self._load_ini)

        app.push_screen(InputDialog(f"{key}\nNew value" + (" (empty = keep):" if secret else ":"),
                                    default="" if secret else value, password=secret,
                                    validator=lambda v: (server_ini.validate({key: v}, lines, advanced) or [None])[0] if v or not secret else None),
                        got)

    @on(Button.Pressed, "#toggle-advanced")
    def _toggle_advanced(self) -> None:
        self._advanced = not self._advanced
        self._load_ini()

    # --- container tab -----------------------------------------------------------------------------
    @on(Button.Pressed, "#save-container")
    def _save_container(self) -> None:
        changes: dict[str, Any] = {}
        fmt = self.query_one("#f-backup_format", Input).value.strip()
        if fmt != self.app.settings.backup_format:
            changes["backup_format"] = fmt
        for key, label in NUMBER_FIELDS:
            raw = self.query_one(f"#f-{key}", Input).value.strip()
            if not raw.lstrip("-").isdigit():
                self.query_one("#container-error", Static).update(f"[red]{escape(label)}: enter a number[/red]")
                return
            if int(raw) != getattr(self.app.settings, key):
                changes[key] = int(raw)
        self.query_one("#container-error", Static).update("")
        if not changes:
            self.notify("No changes.")
            return
        self.app.run_operation("Container settings", ops.update_tool_settings, self.app.settings, self.app.user,
                               changes, quiet=True)

    @on(Button.Pressed, "#api-key")
    def _api_key(self) -> None:
        app = self.app

        def got(key: str | None) -> None:
            if key:
                app.run_operation("Steam API key", ops.update_tool_settings, app.settings, app.user,
                                  {"steam_web_api_key": key.strip()}, quiet=True)
        app.push_screen(InputDialog("Steam Web API key (typing only; use the terminal command if pasting fails):",
                                    password=True, validator=lambda v: None if v.strip().isalnum() else "letters and digits only"),
                        got)

    @on(Button.Pressed, "#api-key-off")
    def _api_key_off(self) -> None:
        app = self.app
        app.run_operation("Steam API key", ops.update_tool_settings, app.settings, app.user,
                          {"steam_web_api_key": ""}, quiet=True)

    # --- players tab ---------------------------------------------------------------------------------
    def _admin_ids(self) -> list[str]:
        try:
            return [a.steam_id for a in admins.list_admins(self.app.settings)]
        except (OSError, ValueError):
            return []

    @on(Button.Pressed, "#add-admin")
    def _add_admin(self) -> None:
        app = self.app

        def check(v: str) -> str | None:
            try:
                admins.validate_steam_id(v)
            except ValueError as exc:
                return str(exc)
            return None

        def got(steam_id: str | None) -> None:
            if steam_id:
                current = [{"name": a.name, "steam_id": a.steam_id} for a in admins.list_admins(app.settings)]
                app.run_operation("Add admin", ops.set_admins, app.settings, app.user,
                                  current + [{"name": "", "steam_id": steam_id.strip()}], quiet=True)
                self.set_timer(2, self.refresh_data)
        app.push_screen(InputDialog("Steam64 id of the new admin (17 digits; server must be stopped):",
                                    validator=check), got)

    @on(Button.Pressed, "#remove-admin")
    def _remove_admin(self) -> None:
        app = self.app
        ids = self._admin_ids()
        if not ids:
            self.notify("No admins set.", severity="warning")
            return

        def got(steam_id: str | None) -> None:
            if steam_id:
                rest = [{"name": a.name, "steam_id": a.steam_id} for a in admins.list_admins(app.settings)
                        if a.steam_id != steam_id.strip()]
                app.run_operation("Remove admin", ops.set_admins, app.settings, app.user, rest, quiet=True)
                self.set_timer(2, self.refresh_data)
        app.push_screen(InputDialog("Steam64 id to remove:\n" + "\n".join(ids),
                                    validator=lambda v: None if v.strip() in ids else "not an admin"), got)

    def _edit_list(self, kind: str) -> None:
        app = self.app
        current = self._players(kind)

        def got(text: str | None) -> None:
            if text is None:
                return
            ids = [n for n in re.split(r"[,\s]+", text) if n]
            app.run_operation(f"Save {kind}", ops.save_player_list, app.settings, app.user, kind, ids, quiet=True)
            self.set_timer(2, self.refresh_data)
        app.push_screen(InputDialog(f"{kind.capitalize()} (Steam64 ids, comma separated; server must be stopped):",
                                    default=", ".join(current)), got)

    @on(Button.Pressed, "#edit-whitelist")
    def _edit_whitelist(self) -> None:
        self._edit_list("whitelist")

    @on(Button.Pressed, "#edit-blacklist")
    def _edit_blacklist(self) -> None:
        self._edit_list("blacklist")

    # --- access tab -----------------------------------------------------------------------------------
    @on(Button.Pressed, "#add-user")
    def _add_user(self) -> None:
        def got(name: str | None) -> None:
            if name:
                self.app.run_operation("Add user", ops.add_tui_user, self.app.settings, self.app.user, name,
                                       quiet=True)
        self.app.push_screen(InputDialog("Unix user name to give access:",
                                         validator=lambda v: None if v else "empty"), got)

    @on(Button.Pressed, "#remove-user")
    def _remove_user(self) -> None:
        def got(name: str | None) -> None:
            if name:
                self.app.run_operation("Remove user", ops.remove_tui_user, self.app.settings, self.app.user, name,
                                       quiet=True)
        self.app.push_screen(InputDialog("Unix user name to remove:",
                                         validator=lambda v: None if v else "empty"), got)

    @on(Button.Pressed, "#rcon-pw")
    def _rcon_pw(self) -> None:
        app = self.app
        app.push_screen(ConfirmDialog("Generate a new RCON password?\nIt is written to server.ini and never shown; "
                                      "the server must be stopped and is restarted by you."),
                        lambda yes: app.run_operation("RCON password", ops.regenerate_rcon_password, app.settings,
                                                      app.user, quiet=True) if yes else None)

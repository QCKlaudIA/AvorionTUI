"""Mods: entries of the active galaxy's modconfig.lua with Workshop titles and 'downloaded' state.
Add by id or URL (server+client or client-allowed), remove, refresh titles. A search window is
offered only when a Steam Web API key is set. Changes need the server stopped and apply at the
next start (the toast says so). The Workshop URL of the selected entry is shown for copying."""

import logging

from textual import on, work
from textual.app import ComposeResult
from textual.containers import Horizontal
from textual.coordinate import Coordinate
from textual.markup import escape
from textual.screen import ModalScreen, Screen
from textual.widgets import Button, DataTable, Footer, Header, Input, Static

from ... import mods, ops, steam
from ..widgets.dialogs import ConfirmDialog, InputDialog

log = logging.getLogger(__name__)


class ModsScreen(Screen):
    DEFAULT_CSS = """
    ModsScreen #hint { height: auto; padding: 0 1; }
    ModsScreen DataTable { height: 1fr; border: round $primary; }
    ModsScreen #url { height: auto; padding: 0 1; }
    ModsScreen #buttons { height: auto; padding: 1 0; }
    ModsScreen Button { margin-right: 2; margin-bottom: 1; }
    """
    BINDINGS = [("r", "refresh", "Refresh")]

    def compose(self) -> ComposeResult:
        yield Header()
        yield Static("", id="hint")
        yield DataTable(id="table", cursor_type="row", zebra_stripes=True)
        yield Static("", id="url")
        with Horizontal(id="buttons"):
            yield Button("Add", id="add", variant="success")
            yield Button("Search", id="search")
            yield Button("Remove", id="remove", variant="error")
            yield Button("Refresh titles", id="titles")
        yield Footer()

    def on_mount(self) -> None:
        self.query_one("#table", DataTable).add_columns("Type", "Workshop id", "Title", "Downloaded")
        self.refresh_data()
        self.set_interval(10, self.refresh_data)

    def action_refresh(self) -> None:
        self.refresh_data()

    def refresh_data(self) -> None:
        if not self.is_attached:
            return
        settings = self.app.settings
        table = self.query_one("#table", DataTable)
        keep = self._selected()
        table.clear()
        hint = self.query_one("#hint", Static)
        try:
            cfg = mods.load(settings)
        except mods.ModConfigError as exc:
            hint.update(f"[red]{escape(str(exc))}[/red]")
            return
        for e in [*cfg.mods, *cfg.allowed]:
            table.add_row("server + client" if e.kind == "mods" else "client allowed", e.workshop_id,
                          e.title or "-", "yes" if e.downloaded else "no", key=e.workshop_id)
        if keep:
            for i, row_key in enumerate(table.rows):
                if row_key.value == keep:
                    table.move_cursor(row=i)
        hint.update(f"{table.row_count} mod(s) in {escape(str(mods.modconfig_path(settings)))}. "
                    "Changes need the server stopped and apply at the next start."
                    + ("" if settings.steam_web_api_key else "  [dim](Search needs a Steam Web API key: Settings)[/dim]"))
        self._show_url()

    def _selected(self) -> str | None:
        table = self.query_one("#table", DataTable)
        if table.row_count == 0:
            return None
        try:
            return table.coordinate_to_cell_key(Coordinate(table.cursor_row, 0)).row_key.value
        except Exception:
            return None

    @on(DataTable.RowHighlighted)
    def _show_url(self) -> None:
        wid = self._selected()
        self.query_one("#url", Static).update(
            f"https://steamcommunity.com/sharedfiles/filedetails/?id={wid}" if wid else "")

    def _ask_kind_then_add(self, id_or_url: str) -> None:
        app = self.app

        def kind_chosen(kind: str | None) -> None:
            if kind:
                app.run_operation("Add mod", ops.add_mod, app.settings, app.user, id_or_url, kind, quiet=True)
                self.set_timer(2, self.refresh_data)
        app.push_screen(InputDialog("Type: 'mods' = server and clients load it, 'allowed' = clients may use it:",
                                    default="mods",
                                    validator=lambda v: None if v in mods.KINDS else "mods or allowed"), kind_chosen)

    @on(Button.Pressed, "#add")
    def _add(self) -> None:
        def check(v: str) -> str | None:
            try:
                steam.parse_workshop_id(v)
            except ValueError as exc:
                return str(exc)
            return None

        def got(value: str | None) -> None:
            if value:
                self._ask_kind_then_add(value.strip())
        self.app.push_screen(InputDialog("Workshop id or steamcommunity.com URL:", validator=check), got)

    @on(Button.Pressed, "#search")
    def _search(self) -> None:
        if not self.app.settings.steam_web_api_key:
            self.notify("Searching needs a Steam Web API key (Settings > Container, or 'avoriontui set-api-key').",
                        severity="warning")
            return

        def got(wid: str | None) -> None:
            if wid:
                self._ask_kind_then_add(wid)
        self.app.push_screen(WorkshopSearchScreen(self.app.settings.steam_web_api_key), got)

    @on(Button.Pressed, "#remove")
    def _remove(self) -> None:
        wid = self._selected()
        if not wid:
            self.notify("Select a mod first.", severity="warning")
            return
        app = self.app

        def run(yes: bool | None) -> None:
            if yes:
                app.run_operation("Remove mod", ops.remove_mod, app.settings, app.user, wid, quiet=True)
                self.set_timer(2, self.refresh_data)
        app.push_screen(ConfirmDialog(f"Remove workshop item {wid} from modconfig.lua?"), run)

    @on(Button.Pressed, "#titles")
    def _titles(self) -> None:
        self.app.run_operation("Refresh titles", ops.refresh_mod_titles, self.app.settings, self.app.user, quiet=True)
        self.set_timer(2, self.refresh_data)


class WorkshopSearchScreen(ModalScreen["str | None"]):
    DEFAULT_CSS = """
    WorkshopSearchScreen { align: center middle; }
    WorkshopSearchScreen #box { width: 90%; height: 80%; border: round $primary; background: $surface; padding: 1 2; }
    WorkshopSearchScreen DataTable { height: 1fr; }
    WorkshopSearchScreen #status { height: auto; }
    """
    BINDINGS = [("escape", "cancel", "Cancel")]

    def __init__(self, api_key: str):
        super().__init__()
        self._key = api_key
        self._items: dict[str, steam.WorkshopItem] = {}

    def compose(self) -> ComposeResult:
        from textual.containers import Vertical
        with Vertical(id="box"):
            yield Static("Search the Avorion Workshop (Enter searches, select a row with Enter, Esc cancels)")
            yield Input(placeholder="search text", id="query")
            yield Static("", id="status")
            yield DataTable(id="results", cursor_type="row", zebra_stripes=True)
            yield Button("Cancel", id="cancel")

    def on_mount(self) -> None:
        self.query_one("#results", DataTable).add_columns("Id", "Title", "Updated")
        self.query_one("#query", Input).focus()

    @on(Input.Submitted, "#query")
    def _go(self, event: Input.Submitted) -> None:
        if event.value.strip():
            self.query_one("#status", Static).update("searching...")
            self._run(event.value.strip())

    @work(thread=True, exclusive=True, exit_on_error=False)
    def _run(self, query: str) -> None:
        try:
            result: dict = {"items": steam.workshop_search(query, self._key)}
        except Exception as exc:                      # the message never contains the key (steam.py)
            result = {"error": f"{type(exc).__name__}: {exc}"}
        self.app.call_from_thread(self._show, result)

    def _show(self, result: dict) -> None:
        table = self.query_one("#results", DataTable)
        table.clear()
        self._items = {}
        status = self.query_one("#status", Static)
        if "error" in result:
            status.update(f"[red]{escape(result['error'])}[/red]")
            return
        import time
        for item in result["items"]:
            self._items[item.workshop_id] = item
            table.add_row(item.workshop_id, item.title, time.strftime("%Y-%m-%d", time.localtime(item.time_updated)),
                          key=item.workshop_id)
        status.update(f"{len(self._items)} result(s)")

    @on(DataTable.RowSelected, "#results")
    def _picked(self, event: DataTable.RowSelected) -> None:
        self.dismiss(event.row_key.value)

    @on(Button.Pressed, "#cancel")
    def _cancel(self) -> None:
        self.dismiss(None)

    def action_cancel(self) -> None:
        self.dismiss(None)

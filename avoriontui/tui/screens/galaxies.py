"""Galaxies: table (name, size, modified, seed, active), set active, new galaxy, backup now,
restore backup, upload from / download to your home, delete."""

import logging
import re
from pathlib import Path

from textual import on
from textual.app import ComposeResult
from textual.containers import Horizontal
from textual.coordinate import Coordinate
from textual.screen import Screen
from textual.widgets import Button, DataTable, Footer, Header, Static

from ... import config, galaxy, ops
from ..util import human_size, human_time
from ..widgets.dialogs import ConfirmDialog, InputDialog
from ..widgets.file_picker import FilePickerScreen

log = logging.getLogger(__name__)
_STAMP_RE = re.compile(r"-\d{8}-\d{6}(-\d+)?\.tar\.(gz|zst)\Z")


def _name_check(value: str) -> str | None:
    return None if config.is_valid_galaxy_name(value) else "letters, digits, _ and - only (max 64)"


def _difficulty_check(value: str) -> str | None:
    if not value:
        return None
    try:
        level = int(value)
    except ValueError:
        return "a whole number from -3 to 3"
    return None if -3 <= level <= 3 else "a whole number from -3 to 3"


class GalaxiesScreen(Screen):
    DEFAULT_CSS = """
    GalaxiesScreen #hint { height: auto; padding: 0 1; }
    GalaxiesScreen DataTable { height: 1fr; border: round $primary; }
    GalaxiesScreen #buttons { height: auto; padding: 1 0; }
    GalaxiesScreen Button { margin-right: 2; margin-bottom: 1; }
    """
    BINDINGS = [("r", "refresh", "Refresh")]

    def compose(self) -> ComposeResult:
        yield Header()
        yield Static("", id="hint")
        yield DataTable(id="table", cursor_type="row", zebra_stripes=True)
        with Horizontal(id="buttons"):
            yield Button("Set active", id="activate", variant="primary")
            yield Button("New", id="new", variant="success")
            yield Button("Backup", id="backup")
            yield Button("Restore backup", id="restore", variant="warning")
            yield Button("Upload", id="upload")
            yield Button("Download", id="download")
            yield Button("Delete", id="delete", variant="error")
        yield Footer()

    def on_mount(self) -> None:
        self.query_one("#table", DataTable).add_columns("Galaxy", "Size", "Modified", "Seed", "")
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
        infos = galaxy.list_galaxies(settings)
        for g in infos:
            table.add_row(g.name, human_size(g.size), human_time(g.modified), g.seed or "-",
                          "active" if g.active else "", key=g.name)
        if keep:
            for i, row_key in enumerate(table.rows):
                if row_key.value == keep:
                    table.move_cursor(row=i)
        backups = len(galaxy.list_backups(settings))
        self.query_one("#hint", Static).update(
            f"{len(infos)} galaxy(ies) in {settings.galaxies_dir}, {backups} backup(s) in {settings.backup_dir}")

    def _selected(self) -> str | None:
        table = self.query_one("#table", DataTable)
        if table.row_count == 0:
            return None
        try:
            return table.coordinate_to_cell_key(Coordinate(table.cursor_row, 0)).row_key.value
        except Exception:
            return None

    def _need_selection(self) -> str | None:
        name = self._selected()
        if name is None:
            self.notify("Select a galaxy first.", severity="warning")
        return name

    @on(Button.Pressed, "#activate")
    def _set_active(self) -> None:
        name = self._need_selection()
        if name:
            self.app.run_operation("Set active galaxy", ops.set_active_galaxy, self.app.settings, self.app.user,
                                   name, quiet=True)

    @on(Button.Pressed, "#new")
    def _new(self) -> None:
        app = self.app

        def named(name: str | None) -> None:
            if not name:
                return

            def seeded(seed: str | None) -> None:
                if seed is None:
                    return

                def levelled(level: str | None) -> None:
                    if level is not None:
                        app.run_operation("New galaxy", ops.new_galaxy, app.settings, app.user, name,
                                          seed.strip(), int(level or 0), quiet=True)
                app.push_screen(InputDialog("Difficulty (-3 to 3, empty = 0):", validator=_difficulty_check), levelled)
            app.push_screen(InputDialog("Seed (empty = random):",
                                        validator=lambda v: None if len(v) <= 64 else "at most 64 characters"), seeded)

        app.push_screen(InputDialog("Name of the new galaxy:", validator=_name_check), named)

    @on(Button.Pressed, "#backup")
    def _backup(self) -> None:
        name = self._need_selection()
        if name:
            self.app.run_operation("Backup galaxy", ops.backup_galaxy, self.app.settings, self.app.user, name,
                                   quiet=True)

    @on(Button.Pressed, "#restore")
    def _restore(self) -> None:
        app = self.app
        backups = {p.name: p for p in galaxy.list_backups(app.settings)}
        if not backups:
            self.notify("No backups yet.", severity="warning")
            return
        selected = self._selected()

        def got(backup: str | None) -> None:
            if not backup:
                return
            default = _STAMP_RE.sub("", backup)

            def target(name: str | None) -> None:
                if not name:
                    return
                exists = (app.settings.galaxies_dir / name).exists()
                msg = (f"Restore {backup} into '{name}'?\n" + ("The current galaxy is backed up first"
                       + (" and the server is stopped for this." if name == app.settings.active_galaxy else ".")
                       if exists else "A new galaxy is created."))
                app.push_screen(ConfirmDialog(msg), lambda yes: app.run_operation(
                    "Restore backup", ops.restore_backup, app.settings, app.user, backups[backup], name)
                    if yes else None)

            app.push_screen(InputDialog("Restore into galaxy (name):", default=default, validator=_name_check), target)

        names = list(backups)
        if selected:
            names = [n for n in names if n.startswith(selected + "-")] or names
        shown = names[:8]
        app.push_screen(InputDialog("Backup to restore (newest first):\n" + "\n".join(shown), default=shown[0],
                                    validator=lambda v: None if v in backups else "unknown backup"), got)

    @on(Button.Pressed, "#upload")
    def _upload(self) -> None:
        app = self.app

        def picked(path: Path | None) -> None:
            if path is None:
                return
            app.last_dir = path.parent
            default = re.sub(r"(\.tar\.gz|\.tar\.zst|\.zip)\Z", "", path.name)
            default = _STAMP_RE.sub("", path.name) if _STAMP_RE.search(path.name) else default

            def named(name: str | None) -> None:
                if name:
                    app.run_operation("Upload galaxy", ops.upload_galaxy, app.settings, app.user, path, name)

            app.push_screen(InputDialog("Name for the uploaded galaxy:",
                                        default=default if config.is_valid_galaxy_name(default) else "",
                                        validator=_name_check), named)

        app.push_screen(FilePickerScreen(app.user, app.last_dir, (".tar.gz", ".tar.zst", ".zip"),
                                         title="Select a galaxy archive (.tar.gz, .tar.zst or .zip)"), picked)

    @on(Button.Pressed, "#download")
    def _download(self) -> None:
        name = self._need_selection()
        if name:
            def op():
                yield f"Saved to {ops.download_galaxy(self.app.settings, self.app.user, name)}"
            self.app.run_operation("Download galaxy", op, quiet=True)

    @on(Button.Pressed, "#delete")
    def _delete(self) -> None:
        name = self._need_selection()
        if not name:
            return
        app = self.app

        def op():
            backup = ops.delete_galaxy(app.settings, app.user, name)
            yield f"Deleted {name}; a backup is kept as {backup.name}"

        app.push_screen(ConfirmDialog(f"Delete the galaxy '{name}'?\n(a backup is made first)", require_text=name),
                        lambda yes: app.run_operation("Delete galaxy", op, quiet=True) if yes else None)

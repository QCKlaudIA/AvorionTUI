"""Textual application root (adapted from SatisfactoryTUI/factorioTUI).

Keys: d Dashboard, s Server, g Galaxies, m Mods, c Settings, q Quit; arrows move focus.
run_operation(..., quiet=True) for simple actions (toast, dialog only on failure).

Screens that are not written yet answer with a notice instead of crashing.
"""

import dataclasses
import logging
import os
import sys
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

from textual.app import App
from textual.binding import Binding
from textual.screen import ModalScreen

from .. import config, installer, system
from ..access import InvokingUser
from ..config import Settings
from .screens.dashboard import DashboardScreen
from .screens.galaxies import GalaxiesScreen
from .screens.mods import ModsScreen
from .screens.server import ServerScreen
from .screens.settings import SettingsScreen
from .widgets.dialogs import ProgressLogDialog

log = logging.getLogger(__name__)


class AvorionTUI(App):
    TITLE = "avoriontui"
    SCREENS = {"dashboard": DashboardScreen, "server": ServerScreen, "galaxies": GalaxiesScreen,
               "mods": ModsScreen, "settings": SettingsScreen}
    NOT_READY: dict[str, str] = {}
    BINDINGS = [
        ("d", "show('dashboard')", "Dashboard"),
        ("s", "show('server')", "Server"),
        ("g", "show('galaxies')", "Galaxies"),
        ("m", "show('mods')", "Mods"),
        ("c", "show('settings')", "Settings"),
        ("q", "quit", "Quit"),
        # arrow keys move focus; widgets that use arrows themselves handle them first
        Binding("down", "focus_next", show=False),
        Binding("right", "focus_next", show=False),
        Binding("up", "focus_previous", show=False),
        Binding("left", "focus_previous", show=False),
    ]

    def __init__(self, settings: Settings, user: InvokingUser):
        super().__init__()
        self.settings = settings
        self.user = user
        self.sub_title = user.name
        self._config_mtime = self._mtime()
        self.last_dir: Path | None = None         # remembered by the file picker
        self._ops_lock = threading.Lock()
        self._ops_running = 0                     # operations started with run_operation and not finished
        self._quit_pending = False

    def on_mount(self) -> None:
        installed = installer.is_installed(self.settings)
        self.push_screen("dashboard" if installed else "server")
        if not installed:
            self.notify("Not installed yet. Use Install on the Server screen, or run 'sudo avoriontui install'.",
                        severity="warning", timeout=10)
        self.set_interval(5, self.refresh_shared_state)

    def action_show(self, name: str) -> None:
        if isinstance(self.screen, ModalScreen):         # don't navigate away from a dialog
            return
        if name not in self.SCREENS:
            self.notify(f"The {self.NOT_READY.get(name, name)} screen is not implemented yet.", severity="warning")
            return
        if self.screen.__class__ is self.SCREENS[name]:
            return
        self.switch_screen(name)
        self.call_after_refresh(self._refresh_screen)     # named screens are kept: show current data

    @staticmethod
    def _mtime() -> float:
        try:
            return config.CONFIG_FILE.stat().st_mtime
        except OSError:
            return 0.0

    def refresh_shared_state(self) -> None:
        """Reload settings other sessions changed, show who is busy."""
        mtime = self._mtime()
        if mtime != self._config_mtime:
            self._config_mtime = mtime
            fresh = config.load_settings()
            for f in dataclasses.fields(self.settings):
                setattr(self.settings, f.name, getattr(fresh, f.name))
            self._refresh_screen()
        holder = system.lock_holder()
        self.sub_title = f"{self.user.name}  |  busy: {holder}" if holder else self.user.name

    def _refresh_screen(self) -> None:
        for screen in reversed(self.screen_stack):
            if not isinstance(screen, ModalScreen):
                refresh = getattr(screen, "refresh_data", None)
                if callable(refresh):
                    refresh()
                return

    def run_operation(self, title: str, func: Callable[..., Any], *args: Any, quiet: bool = False) -> None:
        """Run a blocking function or generator in a worker with a live log dialog.

        quiet=True is for simple actions: no dialog while it runs or when it succeeds, only a
        notification with the last messages. If it fails, the dialog opens with the error.
        """
        dialog = None if quiet else ProgressLogDialog(title)
        if dialog is not None:
            self.push_screen(dialog)
        with self._ops_lock:
            self._ops_running += 1

        def work() -> None:
            if dialog is not None:
                dialog.ready.wait(5)
            ok, message = True, ""
            lines: list[str] = []
            try:
                result = func(*args)
                if result is not None and hasattr(result, "__next__"):
                    for line in result:
                        lines.append(str(line))
                        if dialog is not None:
                            self.call_from_thread(dialog.write_line, str(line))
                elif isinstance(result, list):             # notes returned by settings operations
                    lines.extend(str(x) for x in result)
            except system.OperationLocked as exc:
                ok, message = False, f"Busy: {exc}"
            except Exception as exc:                      # shown to the user, details in the app log
                log.exception("operation %r failed", title)
                ok, message = False, f"{type(exc).__name__}: {exc}"
            with self._ops_lock:
                self._ops_running -= 1
            if dialog is not None:
                self.call_from_thread(dialog.finish, ok, message)
                self.call_from_thread(self._operation_done, title, ok)
            else:
                self.call_from_thread(self._quiet_done, title, ok, lines, message)
            self.call_from_thread(self._quit_if_pending)

        self.run_worker(work, thread=True, exit_on_error=False, name=title)

    def action_quit(self) -> None:
        """Quit now, unless an operation (install, update, restore, ...) is still running: that one
        must finish first, so the TUI closes as soon as it is done."""
        if self.operations_running():
            self._quit_pending = True
            self.notify("An operation is still running; the TUI closes when it has finished.",
                        severity="warning", timeout=10)
            return
        self.exit()

    def operations_running(self) -> int:
        with self._ops_lock:
            return self._ops_running

    def _quit_if_pending(self) -> None:
        if self._quit_pending and not self.operations_running():
            self.exit()

    def _quiet_done(self, title: str, ok: bool, lines: list[str], message: str) -> None:
        if not ok:
            self.push_screen(ProgressLogDialog(title, lines, (False, message)))
            self._operation_done(title, False)
            return
        self._config_mtime = self._mtime()
        self._refresh_screen()
        if lines:
            self.notify("\n".join(lines[-4:]), title=title, timeout=10)
        else:
            self.notify(f"{title}: done")

    def _operation_done(self, title: str, ok: bool) -> None:
        self._config_mtime = self._mtime()
        self._refresh_screen()
        self.notify(f"{title}: {'done' if ok else 'failed'}", severity="information" if ok else "error")


def main(settings: Settings, user: InvokingUser) -> None:
    app = AvorionTUI(settings, user)
    app.run()
    if app.operations_running():
        return                                  # interrupted while an operation runs: let it finish normally
    # Only read-only lookups can still be running here (dashboard: Steam build, journal, RCON). Python
    # would wait for those threads, up to minutes for the Steam lookup, so leave right away.
    logging.shutdown()
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(0)

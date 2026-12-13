"""Entry point: `python -m avoriontui` and the /usr/local/bin/avoriontui launcher.

    avoriontui                  start the TUI
    avoriontui status           one-shot status (scripts / cron)
    avoriontui start|stop|restart
    avoriontui install          headless install
    avoriontui update [--if-no-players] [--rebuild]
    avoriontui backup [GALAXY]  back up a galaxy (default: the active one)
    avoriontui say MESSAGE      broadcast to the game chat
    avoriontui kick|ban|unban NAME   player name
    avoriontui set-api-key      save the optional Steam Web API key (hidden prompt, paste works)

Structure copied from SatisfactoryTUI/factorioTUI __main__.py (argparse, access check, logging
to file only, EX_TEMPFAIL when the lock is held).
"""

import argparse
import getpass
import logging
import sys
from collections.abc import Callable, Iterator

from . import __version__, access, config, installer, ops, rcon, server_ini, service, steam, system
from .access import InvokingUser
from .config import Settings

EX_TEMPFAIL = 75


def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="avoriontui", description="Manage a containerised Avorion server.")
    p.add_argument("--version", action="version", version=f"avoriontui {__version__}")
    sub = p.add_subparsers(dest="command", metavar="command")
    sub.add_parser("status", help="show service and version status")
    sub.add_parser("start", help="start the server")
    sub.add_parser("stop", help="save and stop the server")
    sub.add_parser("restart", help="save, stop and start the server")
    sub.add_parser("install", help="install the server (build image, create unit)")
    up = sub.add_parser("update", help="update to the newest build of the configured branch")
    up.add_argument("--if-no-players", action="store_true", help="skip the restart while players are online")
    up.add_argument("--rebuild", action="store_true", help="rebuild the current build")
    bk = sub.add_parser("backup", help="back up a galaxy (default: the active one)")
    bk.add_argument("galaxy", nargs="?", default=None, help="galaxy name")
    for action in ("kick", "ban", "unban"):
        pa = sub.add_parser(action, help=f"{action} a player (player name, not case sensitive)")
        pa.add_argument("name", nargs="+", help="player name")
    sy = sub.add_parser("say", help="broadcast a message to the game chat")
    sy.add_argument("message", nargs="+", help="the message")
    sub.add_parser("set-api-key", help="save the optional Steam Web API key (prompts, input hidden)")
    return p


def _setup_logging() -> None:
    """Log to a file, never to the terminal (it would corrupt the TUI)."""
    handler: logging.Handler
    try:
        config.APP_LOG_FILE.parent.mkdir(parents=True, exist_ok=True, mode=0o750)
        handler = logging.FileHandler(config.APP_LOG_FILE)
    except OSError:
        handler = logging.NullHandler()
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    root = logging.getLogger()
    root.addHandler(handler)
    root.setLevel(logging.INFO)


def _print_lines(lines: Iterator[str]) -> None:
    for line in lines:
        print(line, flush=True)


def _prompt(label: str, hidden: bool = False) -> str:
    """Plain terminal prompt: accepts pasting over SSH, unlike Textual's password fields."""
    if sys.stdin.isatty():
        return (getpass.getpass(label) if hidden else input(label)).strip()
    return sys.stdin.readline().rstrip("\n").strip()


def _cmd_status(settings: Settings, user: InvokingUser, args) -> None:
    st = service.status(settings)
    print(f"service   : {st.active_state}/{st.sub_state}" + (f" since {st.since}" if st.since and st.running else ""))
    vi = installer.version_info(settings)
    print(f"branch    : {vi.branch}" + (f" (pinned {settings.pinned_build})" if settings.pinned_build else ""))
    print(f"installed : {vi.installed or '-'}")
    print(f"target    : {vi.target or 'unknown (Steam unreachable)'}")
    print(f"update    : {'available' if vi.update_available else 'up to date'}")
    print(f"galaxy    : {settings.active_galaxy}")
    print(f"rcon      : server.ini rconPassword {server_ini.rcon_state(settings.galaxy_dir / 'server.ini')}")
    if st.running:
        players = rcon.online_players(settings)
        print(f"players   : {', '.join(players) if players else 'none'}")
    holder = system.lock_holder()
    if holder:
        print(f"busy      : {holder}")


def _cmd_start(settings: Settings, user: InvokingUser, args) -> None:
    ops.start_server(settings, user)


def _cmd_stop(settings: Settings, user: InvokingUser, args) -> None:
    ops.stop_server(settings, user)


def _cmd_restart(settings: Settings, user: InvokingUser, args) -> None:
    ops.restart_server(settings, user)


def _cmd_install(settings: Settings, user: InvokingUser, args) -> None:
    _print_lines(installer.install(settings, user))


def _cmd_update(settings: Settings, user: InvokingUser, args) -> None:
    _print_lines(installer.update(settings, user, force_rebuild=args.rebuild,
                                  only_if_no_players=args.if_no_players))


def _cmd_backup(settings: Settings, user: InvokingUser, args) -> None:
    print(ops.backup_galaxy(settings, user, args.galaxy))


def _cmd_say(settings: Settings, user: InvokingUser, args) -> None:
    ops.say(settings, user, " ".join(args.message))


def _player_cmd(action: str) -> Callable:
    def run(settings: Settings, user: InvokingUser, args) -> None:
        _print_lines(getattr(ops, action)(settings, user, " ".join(args.name)))
    return run


def _cmd_set_api_key(settings: Settings, user: InvokingUser, args) -> None:
    """Key entry outside the TUI: a plain terminal prompt accepts pasting, input is not echoed."""
    key = _prompt("Steam Web API key (hidden, paste it here): ", hidden=True)
    if not key:
        raise ValueError("no key entered")
    ops.update_tool_settings(settings, user, {"steam_web_api_key": key})
    print("Key saved.")


COMMANDS: dict[str, Callable] = {
    "status": _cmd_status, "start": _cmd_start, "stop": _cmd_stop, "restart": _cmd_restart,
    "install": _cmd_install, "update": _cmd_update, "backup": _cmd_backup, "say": _cmd_say,
    "set-api-key": _cmd_set_api_key,
    "kick": _player_cmd("kick"), "ban": _player_cmd("ban"), "unban": _player_cmd("unban"),
}


def main(argv: list[str] | None = None) -> int:
    """Parse args, enforce access, then start TUI or run a CLI subcommand."""
    argv = list(sys.argv[1:] if argv is None else argv)
    args = _build_parser().parse_args(argv)
    access.ensure_privileges(argv)                       # exits or re-execs via sudo unless root
    _setup_logging()
    settings = config.load_settings()
    user = access.get_invoking_user()

    if args.command is None:
        from .tui.app import main as tui_main            # imported late: textual is only needed here
        try:
            tui_main(settings, user)
        except NotImplementedError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
        return 0
    try:
        COMMANDS[args.command](settings, user, args)
    except system.OperationLocked as exc:
        print(f"busy: {exc}", file=sys.stderr)
        return EX_TEMPFAIL
    except (system.CommandError, steam.SteamError, rcon.RconError, ValueError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

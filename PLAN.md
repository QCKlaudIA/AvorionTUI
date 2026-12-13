# AvorionTUI - plan

A TUI to install, update and manage an Avorion dedicated server, built like
factorioTUI: rootful Podman + Quadlet systemd unit, own container image, the
TUI runs as root via sudo and is limited to group `avoriontui` (or sudo/wheel),
several admins can use it over SSH at the same time.

## What is different from Factorio

| Topic | Factorio | Avorion |
|---|---|---|
| Download | factorio.com archive + sha256 | SteamCMD, app 565060, anonymous login |
| Version id | "2.1.25" from latest-releases API | Steam **build id** (e.g. 17839201) + branch (public/beta) from `app_info_print` |
| Base image | Alpine failed (gcompat), Debian works | **Debian only** (glibc; SteamCMD also needs 32-bit libs). No Alpine variant |
| World | one save .zip | a **galaxy folder** (sectors, players, server.ini, admin.xml, modconfig.lua). Backup = tar.zst of the folder |
| Ports | 34197/udp + RCON | 27000 tcp+udp (game), 27003 udp (query), 27020 udp (steam query), 27021 udp (steam). Only 27000 is configurable. RCON 27015 tcp, loopback only |
| Config | server-settings.json | per galaxy `server.ini` (INI) |
| Admins | server-adminlist.json | `admin.xml` (Steam64 ids) + `--admin` flag |
| Mods | mods.factorio.com + token | Steam Workshop ids in `modconfig.lua`; the server downloads them itself at start. No token needed |
| Stop | SIGTERM saves | send `/save` then `/stop` over RCON, SIGTERM only as fallback (VERIFY) |

## Image strategy

The game is baked into the image like before, so rollback = start an older
image. Tag: `localhost/avoriontui/avorion:<branch>-<buildid>`.
`steam.latest_build(branch)` asks SteamCMD (in a throwaway container) for the
current build id; update = build a new image if the id changed.

Build step (Containerfile, Debian stable-slim):
1. install `ca-certificates lib32gcc-s1 tini curl`, download steamcmd tarball
   from Valve's CDN
2. `steamcmd +force_install_dir /opt/avorion +login anonymous +app_update 565060 [-beta X] validate +quit`
3. check the installed build id equals the requested BUILD_ID (else fail)
4. smoke test: `bin/AvorionServer --help` must run (catches missing libs at build time,
   the lesson from the gcompat failure)
5. steamcmd is removed from the final image (multi-stage), the game runs as the
   host `avorion` uid, read-only game files, all state in the /avorion volume.

## Layout on the host

| Path | What |
|---|---|
| /opt/avorionTUI/ | the program (venv, launcher) |
| /opt/avorion/galaxies/<name>/ | galaxies (volume, owned by `avorion`) |
| /opt/avorion/backups/ | galaxy backups |
| /etc/avoriontui/config.json | tool settings, root only |
| /etc/containers/systemd/avorion.container | Quadlet unit |
| /var/log/avoriontui/{audit,app}.log | logs |

## Modules

Marked REUSE = copy from factorioTUI and rename `factoriotui` -> `avoriontui`
(these already have tests and the fixes from tonight: quiet operations, arrow
keys, crash log with restart limit, set-token style CLI prompt).

| Module | Status | Job |
|---|---|---|
| config.py | new (shape reused) | Settings dataclass, paths, validation |
| system.py | REUSE | subprocess wrappers, lock, audit log, atomic writes |
| access.py | REUSE | sudo re-exec, group check, invoking user |
| users.py | REUSE | service user, TUI group management |
| files.py | REUSE | safe copy from/to users' home dirs |
| steam.py | new | SteamCMD build-id lookup, Steam Web API for workshop details |
| podman.py | adapted | build image per build id, list/prune images |
| service.py | adapted | Quadlet render (more ports), start/stop via RCON, crash_events, restart limit |
| rcon.py | REUSE protocol | Source RCON; Avorion commands: /save /stop /say /players /kick /ban (VERIFY names) |
| galaxy.py | new | list/create/select/backup/restore/delete galaxies, upload/download as archive |
| server_ini.py | new | read/validate/write server.ini (keep unknown keys and comments) |
| admins.py | new | admin.xml read/write, whitelist/blacklist (server.ini or RCON) |
| mods.py | new | modconfig.lua parse/write (restricted subset), workshop id add/remove, details |
| installer.py | adapted | prerequisites, install, update (build id), rollback, uninstall, auto-update timer |
| ops.py | adapted | locked + audited wrappers the TUI/CLI call |
| tui/* | adapted | Dashboard, Server, Galaxies, Mods, Settings, dialogs, file picker |

## Open questions to verify on a real server

1. Does AvorionServer save on SIGTERM, or only on `/stop`? (decides service.stop)
2. Exact RCON command names and output of the player list.
3. Exit codes / log lines when a galaxy fails to load, for crash_events.
4. Does `--datapath` + `--galaxy-name` keep workshop downloads inside the
   galaxy folder (needs to be writable by the container user)?
5. Whether ports 27003/27020/27021 can be changed (sources say no), so only
   one server per host.

## Status

Phase 1 (done): copied from factorioTUI and renamed: system.py, access.py, users.py, files.py,
tui/util.py, tui/widgets/dialogs.py + file_picker.py, scripts/install.sh + uninstall.sh; config.py
and rcon.py (protocol) adapted.

Phase 2 + 3 + TUI + mods (implemented, 162 tests, never run against Steam/podman/systemd yet):
- steam.py: build id lookup (copied from SatisfactoryTUI), Workshop details + optional search
- container/Containerfile + entrypoint.sh (tested by running the script with a fake server)
- podman.py (steamcmd helper + server image per build, prune), service.py (Quadlet unit, RCON
  stop, ready check, crash log), installer.py (install/update with automatic switch-back/
  rollback/uninstall/timer), ops.py, `__main__.py` CLI (status, start/stop/restart, install,
  update, backup, say, set-api-key)
- server_ini.py (comment-preserving editor, RCON password), galaxy.py (create, list, backup,
  restore, upload/download with archive checks, delete), admins.py (admin.xml + settings)

- TUI (headless smoke-tested): Dashboard (d), Server (s: install/update/rebuild/branch/rollback/
  auto-update/uninstall/journal), Galaxies (g), Settings (c: server.ini, container, admins, access)

- mods.py (modconfig.lua tokenizer/parser, never executes Lua) + Mods screen with optional
  Workshop search; tar.zst backups; admins in admin.xml, name/max players/lists in server.ini

Open: README install instructions, everything in QUESTIONS.md ("To verify on a real server").

## Phases

1. Copy REUSE modules, rename, keep their tests green. (done)
2. steam.py + Containerfile + podman build; install/update from the CLI. (done, unverified)
3. service.py + galaxy.py + server_ini.py; CLI start/stop/backup. (done, unverified)
4. TUI screens: Dashboard, Server, Galaxies, Settings, Mods (done).
5. README with install/setup instructions, test on the Arch server.

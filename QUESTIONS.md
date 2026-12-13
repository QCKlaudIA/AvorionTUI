# Open questions for AvorionTUI

Round 1 was answered (below) and implemented: install does not start the server; server.ini is the
single source for name/max players/lists (no flags, no copy in the tool's settings); tar.zst as
a setting (`backup_format`); automatic switch-back for failed updates; Python 3.10; lists in
server.ini; mods before the first real-server test; Install button in the TUI; a galaxy that the
running server uses must be stopped before it is changed (edit server.ini, admins, lists, mods,
restore, delete).

# New questions (defaults implemented)

1. **Admins.** Avorion keeps admins in `admin.xml`, not server.ini, so that file is the only place
   (the tool's settings no longer hold a copy and no `--admin` flags are passed). Fine?
2. **Mods need Steam once.** `Add` asks the Steam Web API for the title and refuses banned or
   unknown items, so adding a mod needs internet (the id format is checked first). OK, or should it
   add without a title when Steam is unreachable?
3. **Comments in modconfig.lua** are dropped when the tool rewrites it (the old file is kept as
   `modconfig.lua.bak`); custom Lua is refused with "edit it by hand" instead of being touched.
4. **tar.zst** uses the host's `zstd` program (Python 3.10 has no zstd module) and fails with a clear
   message if it is missing. Is a host dependency OK, or should the image/venv carry it?
5. **Next.** Everything planned is written. Remaining: README install instructions, then the first
   run on the Arch server. Anything you want changed before that?

# answers (round 1)

1. install just installs the start is independent
2. i don't know try the pre-seed, and we see if it fails. add log output for it in advance
3. just use the ini so we have one consistent way
4. that's fine
5. also fine, maybe add setting to use tar.zst
6. auto rollback for failed updates is nice to have
7. 3.10 minimum if possible
8. keep it in the ini like the other stuff for consistency
9. do that before testing on a server
10. yes that's great to have
11. have it stopped when the galaxy is used by it


# To verify on a real server (cannot be done here)

- **AvorionServer flags** used by `container/entrypoint.sh`: `--datapath --galaxy-name --port --rcon-port`
  (run `AvorionServer --help`). Do they exist, and is `--rcon-port` real or is the port a server.ini key?
  Name, max players, password and the lists are no longer passed as flags (server.ini only).
- **server.ini key names**: `server_ini.EDITABLE` (name, description, password, maxplayers, difficulty,
  seed, pvp, collisiondamage) and `rconPassword` are guesses. Please paste a generated `server.ini`.
  `create_galaxy` writes `seed=` and `difficulty=` into it; if those names are wrong the options are
  silently ignored by the server.
- **Server working directory / libs**: entrypoint does `cd /opt/avorion` and sets
  `LD_LIBRARY_PATH=/opt/avorion/linux64:/opt/avorion/bin`. The image smoke test only checks that
  `bin/AvorionServer` exists and `ldd` finds all libraries; does `AvorionServer --help` exit by itself
  (then it can run in the build like for Factorio)?
- **RCON**: command names `/save /stop /say /kick /ban`, output of `/players` (parser takes one name
  per line after a header line), and whether RCON is enabled by `rconPassword` alone.
- **Stop**: does `/stop` save, and does SIGTERM alone save? (`service.stop` does `/save` then `/stop`
  then `systemctl stop` as fallback.)
- **Ready marker**: `service.READY_MARKERS = ("Server startup complete",)` is a placeholder; the real
  log line decides when `wait_ready` / updates succeed.
- **Crash behaviour**: exit codes and log lines when a galaxy fails to load (for `crash_events`).
- **Workshop**: does `--datapath` + `--galaxy-name` keep workshop downloads inside the galaxy folder
  (it must be writable by the container user)? Do `modconfig.lua` mod ids need the exact `workshopid`
  key spelling from PLAN.md?
- **Pre-seeded RCON password** (your answer 2): after the first start run `avoriontui status`; the
  `rcon` line says `set`, `empty` or `missing`. `app.log` has `server.ini ...: pre-seeded` /
  `rcon state before start` lines, the audit log has `start rcon-before=...`. `start` re-seeds an
  empty/missing password automatically (server stopped). If the server drops the line on its first
  start we need the fallback (start, write password, restart once).
- **whitelist / blacklist** are guessed as comma separated `whitelist=` / `blacklist=` keys in
  server.ini (`server_ini.EDITABLE`); check the real names.
- **zstd**: `backup_format = tar.zst` needs the `zstd` program on the host.
- **admin.xml**: root element `administrators` with `<admin name= id=/>`, and whether the server
  rewrites it.
- **Steam branches**: `config.BRANCHES = ("public", "beta")`; check the real branch names with
  `avoriontui` once the steamcmd image exists (`steam.list_branches()`), and whether the app 565060
  `app_info_print` output has `depots/branches/<name>/buildid` like Satisfactory's.

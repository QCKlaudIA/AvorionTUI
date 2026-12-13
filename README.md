# AvorionTUI

A terminal UI to install, update and manage an Avorion dedicated server on Linux.
Several admins can use it over SSH at the same time.

- Builds its own Podman image (Debian) with the server downloaded by SteamCMD
  (app 565060, anonymous). Branches: **public** and **beta**.
- Runs the server as a systemd service (Podman Quadlet) under a dedicated `avorion` user.
- Talks to the server through RCON (loopback only): players, save, say, kick, safe stop.
- Manages **galaxies** (Avorion's saves): create, switch, upload, download, back up, restore.
- Edits `server.ini`, `admin.xml`, the whitelist / blacklist files and the Workshop mods
  (`modconfig.lua`).
- Update with automatic switch-back to the old image if the new build does not come up, and
  manual rollback.
- Uploads and downloads only touch files in **your own home directory**.
- Access is limited to the group `avoriontui` and to `sudo` / `wheel` members.

> **The TUI runs as root.** `avoriontui` starts itself through `sudo`, so everything you do in
> it (install, build the image, start / stop the service, read and write server files, copy
> files to and from home directories) is done with root rights. Treat membership of the group
> `avoriontui` like sudo access to this tool: anyone in it can change the server and read the
> galaxies. Only the game process itself runs as the unprivileged `avorion` user, inside the
> container (all capabilities dropped, no new privileges). Actions are logged to
> `/var/log/avoriontui/audit.log`.

## Status

All screens are written and covered by tests (162), but nothing has been run against a real
Podman host and a real Avorion server yet. See [Not verified yet](#not-verified-yet).

## Requirements

- Linux with systemd, root access (sudo), **x86_64**
- Podman 4.4 or newer (needed for Quadlet)
- Python 3.10 or newer, with `venv`
- About 6 GB free under `/var/lib/containers` (the image) plus space for galaxies and backups
- Internet access to Steam (to download the server)
- Optional: the `zstd` program, only if you set the backup format to `tar.zst`

```sh
# Debian / Ubuntu
sudo apt install python3 python3-venv podman sudo
# Fedora / RHEL
sudo dnf install python3 podman sudo
# Arch
sudo pacman -S python podman sudo
```

If you upgraded the kernel without rebooting, reboot first: container networking needs the
modules of the running kernel. The install checks this and says so.

## Install

```sh
git clone https://github.com/QCKlaudIA/AvorionTUI.git
cd AvorionTUI
sudo ./scripts/install.sh
```

The script is safe to run again; it updates the program and keeps your settings and data.
It installs into `/opt/avorionTUI/`, creates the group `avoriontui`, adds the command
`avoriontui` for all users and adds a sudoers rule so group members can start it without a
password.

## Give people access

```sh
sudo usermod -aG avoriontui alice
```

Alice has to log in again. After that she types `avoriontui`. You can also add and remove
people in the TUI under Settings (`c`), tab **Access**. Members of `sudo` or `wheel` can always
use it.

## First start

1. Open the game ports in your firewall (see [Ports](#ports)).
2. Install, either with the **Install** button on the Server screen (the TUI opens there until
   the server is installed) or in a terminal:

   ```sh
   sudo avoriontui install
   ```

   The install asks nothing. It:

   - checks Podman, Quadlet, systemd, kernel modules, architecture and disk space,
   - creates the `avorion` user and `/opt/avorion`,
   - builds the helper image and the server image for the current build of the branch,
   - creates the first galaxy folder with a `server.ini` that already holds a random RCON
     password,
   - writes the systemd unit.

   **It does not start the server.** Start is a separate step.
3. Run `avoriontui`, open Settings, tab **Server**, and set the name, password, max players and
   so on (stored in `server.ini`). Add mods first if you want them (see [Mods](#mods)).
4. Press **Start** on the Dashboard. The first start generates the galaxy and takes a few
   minutes. Players join with `<server address>:27000`.

## Ports

Open these on the host and in your router. The same numbers are used inside and outside the
container; change the game and RCON port in Settings, tab **Container**, not by remapping.

| Port | Protocol | Use |
|------|----------|-----|
| 27000 | TCP + UDP | game traffic |
| 27003, 27020, 27021 | UDP | query and Steam, fixed by the game, not configurable |
| 27015 | TCP | RCON, bound to `127.0.0.1` only, do not open it |

## Keys

| Key | Screen |
|-----|--------|
| `d` | Dashboard: status, players, recent activity and crashes |
| `s` | Server: install, update, rebuild, branch / pin, rollback, auto-update, uninstall, log |
| `g` | Galaxies: set active, new, backup, restore, upload, download, delete |
| `m` | Mods: list, add, search, remove, refresh titles |
| `c` | Settings |
| `q` | Quit |

Arrow keys move the focus, `r` refreshes a screen. Simple actions (start, save, ...) show a
notification; a dialog only opens if something fails or the job is long. Several admins can work
at once: while one runs an operation the others see who is busy and wait.

## Dashboard

Service state, build, ports, server name and max players (read from `server.ini`), players
online (from RCON), and the recent activity. Buttons: **Start**, **Stop**, **Restart**,
**Say**, **Kick**, **Ban**, **Unban**, **Save now**, **Backup galaxy**. **Kick** and **Ban** open a scrollable list of the players who are online; pick one and confirm.
**Unban** lists the blacklist (name, with the Steam id as fallback); pick one and confirm. With the server
stopped it removes the entry from `blacklist.txt` directly; while it runs it uses RCON (the Steam id
first, then the name). The game keeps
bans in memory and writes `blacklist.txt` (`<id> <name>` per line) when it stops, so a ban made just now
appears in the list after a stop. Names are not case sensitive; the buttons send
`/kick`, `/ban` and `/unban` over RCON. Stop and Restart announce, save through RCON and stop
cleanly; if that takes more than 90 seconds systemd stops the container. The activity box lists
crashes and restarts from the journal with the reason, from all users.

If the server fails five times within five minutes systemd stops restarting it
(`StartLimitBurst=5`, `StartLimitIntervalSec=300`). **Start** clears that state.

## Galaxies

Galaxies live in `/opt/avorion/galaxies/<name>/`. Only this folder is visible to the game.

| Button | What it does |
|--------|--------------|
| Set active | the galaxy the service starts (restarts the server if it runs) |
| New | create a galaxy with name, seed and difficulty |
| Backup | archive of the galaxy in `/opt/avorion/backups` (root only), oldest pruned |
| Restore | restore from one of those archives; stops the server if it uses that galaxy |
| Upload | pick an archive from your home directory; it is checked before it is accepted |
| Download | copies the galaxy to `~/avorion-galaxies/` |
| Delete | backs up first, then removes; type the name to confirm; the active galaxy is refused |

Archives are `.tar.gz` by default; a `.zip` is accepted on upload. An archive must hold exactly
one top-level folder with a `server.ini`, and no absolute paths, `..`, links or devices.
Anything that changes the galaxy the running server uses (restore, delete, `server.ini`,
admins, lists, mods) needs the server stopped first.

## Settings

- **Server**: edit `server.ini` (name, description, password, max players, access list mode, message
  of the day, difficulty, seed, collision damage, player-to-player damage, same start sector, listed,
  save interval, the game's own hourly backups, pausable). `server.ini` is the single source;
  comments and all other keys are kept, and only keys the server has already written are edited.
  **Advanced: all keys** shows and edits every key of the file (Section column included); values are
  checked as text, number or true/false by their current value. The ports and `Version` stay locked.
  Secrets are hidden. The game keeps its own hourly backups in `/opt/avorion/home/.avorion/backups`
  unless you set `backups=false`.
- **Container**: game and RCON port, backups to keep, images to keep, backup format
  (`tar.gz` or `tar.zst`), Steam Web API key (optional, for Workshop search).
- **Players**: admins (`admin.xml`), whitelist and blacklist (`whitelist.txt` / `blacklist.txt`), all by
  Steam64 id. Which list is enforced is `accessListMode` (`Whitelist` or `Blacklist`) on the Server tab.
  Changes need the server stopped and apply at the next start.
- **Access**: add and remove TUI users, new RCON password.

## Mods

Mods are Steam Workshop items listed in the galaxy's `modconfig.lua`. Add one by Workshop id or
URL; the tool asks Steam for the title and refuses banned or unknown items, so it needs
internet. The server downloads the mods itself on the next start. **Search** needs a Steam Web
API key (Settings, tab Container). The file is only rewritten if it has the standard shape;
custom Lua is never touched or run, you get "edit it by hand" instead. The old file is kept as
`modconfig.lua.bak`, comments are lost on rewrite.

## RCON password

The password is `rconPassword` in the `[Networking]` section of the galaxy's `server.ini` (the server ignores it anywhere else). The tool writes it before the
first start and again on Start if it is empty or missing. It is never written to the audit log.
It is random and never typed in by hand; to get a new one use Settings, tab **Access**, **New
RCON password** (server stopped).

`avoriontui status` shows whether the password is `set`, `empty` or `missing`.

## Updating Avorion

Server screen, **Update**. The tool builds a new image for the newest build of your branch
while the server keeps running, backs up the active galaxy, warns the players (60 s, then again at 30 s and 10 s), saves and
stops through RCON, and starts the new image. If the new build is not ready in time, the unit
switches back to the old image on its own. Old images stay for **Rollback** (Settings: images
to keep). **Branch / pin** switches between branches or pins a build.

Optional: **Auto-update** installs a systemd timer that runs
`avoriontui update --if-no-players` every day at 04:30.

## Command line

```
avoriontui                       open the TUI
avoriontui status                service, build, players, RCON password state
avoriontui start|stop|restart
avoriontui install               build the image and write the unit (does not start)
avoriontui update [--if-no-players] [--rebuild]
avoriontui backup [GALAXY]       back up a galaxy (default: the active one)
avoriontui say MESSAGE           broadcast to the game chat
avoriontui kick|ban|unban NAME   player name
avoriontui set-api-key           hidden prompt, optional Steam Web API key
```

`status` and `update --if-no-players` are meant for scripts and cron. If another operation
holds the lock, commands exit with code 75.

## Files and logs

| Path | What |
|------|------|
| `/opt/avorionTUI/` | the program |
| `/opt/avorion/galaxies/` | galaxies (`server.ini`, `admin.xml`, `modconfig.lua`, ...) |
| `/opt/avorion/home/` | HOME of the game process (Steam and runtime files) |
| `/opt/avorion/backups/` | galaxy backups (root only) |
| `/etc/avoriontui/config.json` | tool settings (root only) |
| `/etc/containers/systemd/avorion.container` | the generated Quadlet unit |
| `/var/cache/avoriontui/workshop.json` | cached Workshop titles |
| `/var/log/avoriontui/audit.log` | who did what and when |
| `/var/log/avoriontui/app.log` | errors of the tool itself |

Server logs: `journalctl -u avorion` or the Server screen.

## Uninstall

In the TUI use **Uninstall** on the Server screen first if you also want the server and its
image removed, then:

```sh
sudo ./scripts/uninstall.sh          # keeps settings, logs and the group
sudo ./scripts/uninstall.sh --purge  # removes those too
```

## Not verified yet

Written and tested without a real Podman host or Avorion server. Check these on the first run;
the full list is in `QUESTIONS.md`, the plan in `PLAN.md`:

- the `AvorionServer` flags (`--datapath`, `--galaxy-name`, `--port`),
- the replies of `/kick`, `/ban` and `/unban`,
- whether the pre-seeded RCON password survives the first start,
- the log line that means "server is ready",
- the Steam branch names,
- extra runtime libraries on Debian slim.

## Development

```sh
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt
pytest
```

Sister projects: [factorioTUI](https://github.com/QCKlaudIA/factorioTUI) (the original),
SatisfactoryTUI and MineCraftTUI. The reused modules (`system`, `access`, `users`, `files`, the
dialogs) are the same code in all of them.

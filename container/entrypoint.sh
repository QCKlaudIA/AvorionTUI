#!/bin/sh
# Container start script. Environment from the Quadlet unit:
#   GALAXY        galaxy folder name under /avorion/galaxies
#   PORT          game port (tcp + udp)
#   RCON_PORT     RCON port (published on loopback only)
#   SERVER_CMD    (optional, tests only) replaces the server binary; receives the same arguments
# Name, max players, password, admins live in the galaxy folder (server.ini, admin.xml).
# The server has no --rcon-port flag: rconPort is a server.ini key, set below.
# VERIFY the other flags against `AvorionServer --help` on a real server (QUESTIONS.md).
set -eu

DATA=/avorion
GALAXIES="$DATA/galaxies"

die() { echo "entrypoint: $*" >&2; exit 1; }

is_number() { case "${1:-}" in ''|*[!0-9]*) return 1 ;; *) return 0 ;; esac; }

validate_env() {
    case "${GALAXY:-}" in ''|*[!A-Za-z0-9_-]*) die "GALAXY must match [A-Za-z0-9_-]+ (got '${GALAXY:-}')" ;; esac
    for name in PORT RCON_PORT; do
        eval "value=\${$name:-}"
        is_number "$value" || die "$name must be a number (got '$value')"
    done
}

# The game ignores $HOME: it calls getpwuid(getuid()) and, without a usable home, stops with
# "Could not find a suitable directory for saving files" (tried path "/"). The container runs
# as the host's service user, an arbitrary uid, so write its passwd entry (/etc/passwd is made
# writable in the image). Home is the mounted $DATA/home.
ensure_passwd_entry() {
    uid=$(id -u); gid=$(id -g)
    passwd="${PASSWD_FILE:-/etc/passwd}"
    home="$DATA/home"
    export HOME="$home"
    [ "$uid" != 0 ] || return 0
    [ -w "$passwd" ] || { echo "entrypoint: $passwd is not writable, the server may not find a home directory" >&2; return 0; }
    mkdir -p "$home" 2>/dev/null || echo "entrypoint: cannot create $home" >&2
    tmp="${TMPDIR:-/tmp}/passwd.$$"
    grep -v "^[^:]*:[^:]*:$uid:" "$passwd" > "$tmp" || true
    echo "avorion:x:$uid:$gid:Avorion server:$home:/bin/sh" >> "$tmp"
    cat "$tmp" > "$passwd"
    rm -f "$tmp"
}

# Make server.ini's rconPort match RCON_PORT (the unit publishes that port). Replaces an
# existing key, else adds it right after rconPassword (same section); touches nothing else.
sync_rcon_port() {
    ini="$GALAXIES/$GALAXY/server.ini"
    [ -f "$ini" ] || { echo "entrypoint: no $ini yet, the server will use its default rconPort" >&2; return 0; }
    tmp="$ini.entrypoint.$$"
    awk -v port="$RCON_PORT" '
        tolower($0) ~ /^[ \t]*rconport[ \t]*=/ { print "rconPort=" port; done = 1; next }
        { print }
        tolower($0) ~ /^[ \t]*rconpassword[ \t]*=/ { pw = NR }
    ' "$ini" > "$tmp" || { rm -f "$tmp"; return 0; }
    if ! grep -qi '^[[:space:]]*rconport[[:space:]]*=' "$tmp"; then
        awk -v port="$RCON_PORT" '
            { print }
            tolower($0) ~ /^[ \t]*rconpassword[ \t]*=/ { print "rconPort=" port }
        ' "$ini" > "$tmp" || { rm -f "$tmp"; return 0; }
    fi
    cat "$tmp" > "$ini"            # in place: keeps owner, mode and SELinux label
    rm -f "$tmp"
}

start_server() {
    sync_rcon_port
    cd /opt/avorion
    export LD_LIBRARY_PATH="/opt/avorion/linux64:/opt/avorion/bin${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
    set -- --datapath "$GALAXIES" --galaxy-name "$GALAXY" \
           --port "$PORT"
    # the RCON password is only read from the galaxy's server.ini (never on the command line:
    # `ps` would show it)
    exec "${SERVER_CMD:-/opt/avorion/bin/AvorionServer}" "$@"
}

validate_env
ensure_passwd_entry
mkdir -p "$GALAXIES"
start_server

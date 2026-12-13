#!/bin/sh
# Container start script. Environment from the Quadlet unit:
#   GALAXY        galaxy folder name under /avorion/galaxies
#   PORT          game port (tcp + udp)
#   RCON_PORT     RCON port (published on loopback only)
#   SERVER_CMD    (optional, tests only) replaces the server binary; receives the same arguments
# Name, max players, password, admins live in the galaxy folder (server.ini, admin.xml).
# VERIFY every flag against `AvorionServer --help` on a real server (QUESTIONS.md).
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

start_server() {
    cd /opt/avorion
    export LD_LIBRARY_PATH="/opt/avorion/linux64:/opt/avorion/bin${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
    set -- --datapath "$GALAXIES" --galaxy-name "$GALAXY" \
           --port "$PORT" --rcon-port "$RCON_PORT"
    # the RCON password is only read from the galaxy's server.ini (never on the command line:
    # `ps` would show it)
    exec "${SERVER_CMD:-/opt/avorion/bin/AvorionServer}" "$@"
}

validate_env
mkdir -p "$GALAXIES"
start_server

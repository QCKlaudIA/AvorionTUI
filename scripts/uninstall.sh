#!/usr/bin/env bash
# Remove avoriontui itself. Does NOT touch the avorion server/container or
# its data: use "Uninstall" in the TUI first if you want that gone as well.
# Usage: sudo ./uninstall.sh [--purge]    (--purge also removes settings, logs and the group)
set -euo pipefail

PURGE=0
[[ "${1:-}" == "--purge" ]] && PURGE=1

main() {
    [[ $EUID -eq 0 ]] || { echo "run as root" >&2; exit 1; }
    rm -f /usr/local/bin/avoriontui /etc/sudoers.d/avoriontui /etc/tmpfiles.d/avoriontui.conf
    rm -f /etc/systemd/system/avoriontui-update.service /etc/systemd/system/avoriontui-update.timer
    systemctl disable --now avoriontui-update.timer 2>/dev/null || true
    systemctl daemon-reload 2>/dev/null || true
    rm -rf /opt/avorionTUI
    echo "removed program files"
    if ((PURGE)); then
        # /etc/avoriontui holds the optional Steam Web API key
        rm -rf /etc/avoriontui /var/log/avoriontui
        getent group avoriontui >/dev/null && groupdel avoriontui
        echo "removed settings, logs and group"
    else
        echo "kept /etc/avoriontui, /var/log/avoriontui and group avoriontui (use --purge to remove)"
    fi
    echo "avorion server unit and data were not touched"
}

main "$@"

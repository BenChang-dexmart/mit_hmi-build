#!/bin/sh
# Dexmart CAN control (Linux, SocketCAN). Self-contained: the app is appended below this script.
# Bring the CAN interface up first, e.g.
#   sudo ip link set can0 type can bitrate 1000000 && sudo ip link set can0 up
# Arguments pass through: ./Dexmart_cancontrol_linux.sh --channel can1 --nodes 6   (--help lists them)
set -eu
SHA=@SHA@
self=$(readlink -f -- "$0")
dir="${XDG_CACHE_HOME:-$HOME/.cache}/dexmart_cancontrol/$(printf %.12s "$SHA")"
bin="$dir/DexmartHMI"
if ! { [ -x "$bin" ] && printf '%s  %s\n' "$SHA" "$bin" | sha256sum -c --status - 2>/dev/null; }; then
    mkdir -p -- "$dir"
    tmp=$(mktemp -- "$dir/.DexmartHMI.XXXXXX")
    trap 'rm -f -- "$tmp"' EXIT
    line=$(awk '/^__PAYLOAD__$/ { print NR + 1; exit }' "$self")
    tail -n +"$line" -- "$self" > "$tmp"
    if ! printf '%s  %s\n' "$SHA" "$tmp" | sha256sum -c --status -; then
        rm -f -- "$tmp"
        echo "Dexmart_cancontrol_linux.sh: embedded app is damaged (sha256 mismatch); copy the file again" >&2
        exit 1
    fi
    chmod 755 -- "$tmp"
    mv -f -- "$tmp" "$bin"
fi
[ -x "$bin" ] || { echo "Dexmart_cancontrol_linux.sh: cannot execute $bin (noexec mount?); set XDG_CACHE_HOME to another directory" >&2; exit 126; }
# Tk asks the input method (ibus) on every widget, which made start-up take 20+ s; HMI_IME=1 keeps it.
[ "${HMI_IME:-0}" = 1 ] || export XMODIFIERS=@im=none
exec "$bin" "$@"
__PAYLOAD__

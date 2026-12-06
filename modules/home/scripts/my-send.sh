#!/usr/bin/env bash
# my-send: pick a folder and stream it to a device running my-receive,
# with live progress (GB done / GB total). Works over LAN or a Tailscale IP.
#
# Usage: my-send [folder] [receiver-ip]   (missing args are asked for)
set -euo pipefail

PORT=47474

for tool in nc pv tar du; do
    command -v "$tool" >/dev/null || { echo "Missing tool: $tool"; exit 1; }
done

SRC="${1:-}"
if [ -z "$SRC" ]; then
    if command -v zenity >/dev/null && [ -n "${WAYLAND_DISPLAY:-}${DISPLAY:-}" ]; then
        SRC=$(zenity --file-selection --directory --title="Which folder to send?") || exit 1
    else
        read -r -e -p "Folder to send: " SRC
    fi
fi
SRC="${SRC/#\~/$HOME}"
[ -d "$SRC" ] || { echo "Not a folder: $SRC"; exit 1; }
SRC=$(realpath "$SRC")
NAME=$(basename "$SRC")

IP="${2:-}"
if [ -z "$IP" ]; then
    # Offer online tailscale peers as a hint
    if command -v tailscale >/dev/null; then
        PEERS=$(tailscale status 2>/dev/null | awk '$1 ~ /^100\./ && $0 !~ /offline/ {printf "  %s  %s\n", $1, $2}' || true)
        if [ -n "$PEERS" ]; then
            echo "Tailscale devices online:"
            echo "$PEERS"
            echo
        fi
    fi
    read -r -p "Receiver IP (shown by my-receive): " IP
fi
[ -n "$IP" ] || { echo "No IP given."; exit 1; }

echo "Measuring $NAME..."
TOTAL=$(du -sb "$SRC" | cut -f1)
echo "Sending $NAME ($(numfmt --to=iec --suffix=B "$TOTAL")) to $IP:$PORT"
echo

# Header line first, then the tar stream, piped through pv for progress.
{
    printf '%s %s\n' "$TOTAL" "$NAME"
    tar -c -C "$(dirname "$SRC")" "$NAME" | pv -pterabs "$TOTAL"
} | nc -N "$IP" "$PORT"

echo
echo "Done."
command -v notify-send >/dev/null && notify-send "my-send" "Sent $NAME to $IP" || true

#!/usr/bin/env bash
# my-receive: pick a destination folder, wait for my-send on another device,
# and unpack the incoming folder with live progress (GB done / GB total).
#
# Usage: my-receive [destination-folder]   (no argument = folder picker)
set -euo pipefail

PORT=47474

for tool in nc pv tar; do
    command -v "$tool" >/dev/null || { echo "Missing tool: $tool"; exit 1; }
done

DEST="${1:-}"
if [ -z "$DEST" ]; then
    if command -v zenity >/dev/null && [ -n "${WAYLAND_DISPLAY:-}${DISPLAY:-}" ]; then
        DEST=$(zenity --file-selection --directory --title="Receive into which folder?") || exit 1
    else
        read -r -e -p "Destination folder: " DEST
    fi
fi
DEST="${DEST/#\~/$HOME}"
mkdir -p "$DEST"
DEST=$(realpath "$DEST")

echo "=== my-receive ==="
echo "Saving into: $DEST"
echo
echo "Run on the other device:  my-send   then enter one of:"
ip -4 -o addr show scope global 2>/dev/null | awk '{split($4,a,"/"); printf "  %-16s (%s)\n", a[1], $2}' || true
if command -v tailscale >/dev/null; then
    TS_IP=$(tailscale ip -4 2>/dev/null | head -n1 || true)
    [ -n "$TS_IP" ] && echo "  $TS_IP  (tailscale, use this when remote)"
fi
echo
echo "Waiting on port $PORT (Ctrl+C to cancel)..."

# One connection, then done. Wire format: a header line "<total-bytes> <name>",
# then a tar stream of the folder.
nc -l "$PORT" 2>/dev/null | {
    IFS=' ' read -r TOTAL NAME
    if ! [[ "${TOTAL:-}" =~ ^[0-9]+$ ]]; then
        echo "Bad header from sender, aborting."; exit 1
    fi
    echo
    echo "Incoming: $NAME ($(numfmt --to=iec --suffix=B "$TOTAL"))"
    if [ -e "$DEST/$NAME" ]; then
        echo "Note: $DEST/$NAME already exists, files will be merged/overwritten."
    fi
    pv -pterabs "$TOTAL" | tar -x -C "$DEST"
}

echo
echo "Done. Received into: $DEST"
command -v notify-send >/dev/null && notify-send "my-receive" "Transfer complete: $DEST" || true

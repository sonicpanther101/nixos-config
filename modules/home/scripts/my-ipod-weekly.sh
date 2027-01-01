#!/usr/bin/env bash
# Puts this week's server-built MP3 set (~/driveBig/IPodWeekly, delivered by Syncthing) on the
# iPod and rebuilds its database. Convert/rename/album-picking was already done on the server;
# my-ipod is still the tool for your own FLACs.
set -u
shopt -s nullglob

IPOD="/run/media/$USER/ADAM_S IPOD"
SRC="$HOME/driveBig/IPodWeekly"
MANIFEST="$SRC/MANIFEST.tsv"
DEST="$IPOD/iPod_Control/Music/F00"
RESERVE=$((5 * 1024 * 1024))   # spare room kept free for the DB rebuild

progress() {
    local label=$1 cur=$2 total=$3 width=30
    local pct=100
    (( total > 0 )) && pct=$(( cur * 100 / total ))
    (( pct > 100 )) && pct=100
    local filled=$(( pct * width / 100 ))
    local bar rest
    bar=$(printf '%*s' "$filled" '' | tr ' ' '#')
    rest=$(printf '%*s' "$(( width - filled ))" '' | tr ' ' '-')
    printf '\r\033[K%s [%s%s] %3d%%' "$label" "$bar" "$rest" "$pct"
}
stage() { printf '\n\033[1m[%d/3] %s\033[0m\n' "$1" "$2"; }
human() { numfmt --to=iec --suffix=B "$1" 2>/dev/null || echo "$1 B"; }

# ---------- 1. Is the whole set here? ----------
stage 1 "Checking this week's set"
[[ -f $MANIFEST ]] || {
    echo "  No complete set yet: the server is still building it, or Syncthing hasn't sent it."
    echo "  Open Syncthing and wait for the \"iPod Weekly\" folder to say Up to Date, then run this again."
    exit 1
}
sizes=(); albums=(); names=()
while IFS=$'\t' read -r size album name; do
    [[ -z $size || $size == \#* ]] && continue
    sizes+=("$size"); albums+=("$album"); names+=("$name")
done < "$MANIFEST"
(( ${#names[@]} )) || { echo "  The manifest is empty."; exit 1; }

total=0; missing=0
for i in "${!names[@]}"; do
    f="$SRC/${names[i]}"
    if [[ ! -f $f ]] || (( $(stat -c %s -- "$f") != sizes[i] )); then
        missing=$(( missing + 1 ))
    fi
    total=$(( total + sizes[i] ))
done
if (( missing )); then
    echo "  Syncthing is still delivering: $missing of ${#names[@]} files are missing or incomplete."
    echo "  Wait for \"iPod Weekly\" to say Up to Date, then run this again."
    exit 1
fi
n_albums=$(printf '%s\n' "${albums[@]}" | sort -u | wc -l)
echo "  $(head -n1 "$MANIFEST" | cut -f2): $n_albums albums, ${#names[@]} tracks, $(human "$total")."

# ---------- 2. Copy to the iPod ----------
stage 2 "Copying to the iPod"
mountpoint -q "$IPOD" || { echo "  iPod not mounted ($IPOD)"; exit 1; }
mkdir -p "$DEST"

# room we'll have once last week's music is gone, each file rounded up to a whole cluster
bs=$(stat -f -c %S "$IPOD")
need=0
for s in "${sizes[@]}"; do need=$(( need + (s + bs - 1) / bs * bs )); done
existing=$(du -sb "$DEST" 2>/dev/null | cut -f1)
free=$(df --output=avail -B1 "$IPOD" | tail -n1)
if (( free + ${existing:-0} - RESERVE < need )); then
    echo "  Not enough room: need $(human "$need"), would have $(human $(( free + ${existing:-0} - RESERVE )))."
    echo "  Nothing was changed."
    exit 1
fi

rm -f -- "$DEST"/*          # permanent delete, no trash

copied=0; cur=""; cur_files=(); aborted=0
ok_files=()      # tracks of albums that were copied completely
for i in "${!names[@]}"; do
    if [[ ${albums[i]} != "$cur" ]]; then
        ok_files+=("${cur_files[@]}")
        cur=${albums[i]}; cur_files=()
    fi
    progress "  Copying" "$copied" "$total"
    if cp -- "$SRC/${names[i]}" "$DEST"/; then
        cur_files+=("${names[i]}")
        copied=$(( copied + sizes[i] ))
    else
        printf '\n  Copy failed in "%s", removing that partial album\n' "$cur"
        for t in "${cur_files[@]}"; do rm -f -- "$DEST/$t"; done
        rm -f -- "$DEST/${names[i]}"
        aborted=1
        break
    fi
done
progress "  Copying" "$copied" "$total"
echo
(( aborted )) || ok_files+=("${cur_files[@]}")
(( aborted )) && echo "  Some albums were not copied; the rest are on the iPod."

# ---------- Play-time summary ----------
if (( ${#ok_files[@]} )) && command -v ffprobe >/dev/null 2>&1; then
    total_secs=0
    for t in "${ok_files[@]}"; do
        d=$(ffprobe -v quiet -show_entries format=duration -of csv=p=0 -- "$SRC/$t" 2>/dev/null)
        [[ -n $d ]] && total_secs=$(( total_secs + $(printf '%.0f' "$d") ))
    done
    printf '  Total play time on the iPod: %dh %02dm  (%d tracks)\n' \
        $(( total_secs / 3600 )) $(( (total_secs % 3600) / 60 )) "${#ok_files[@]}"
elif (( ${#ok_files[@]} )); then
    echo "  (install ffmpeg so the total play time can be shown)"
fi

# ---------- 3. Rebuild the iPod database ----------
stage 3 "Rebuilding iPod database"
cd "$IPOD" || exit 1
python3 ./3build_db.py || exit 1
echo "Syncing to disk (this can take a while)..."
sync
echo "Done."

# ---------- Ask the server to build the next set ----------
# Only after every album copied and the database was rebuilt. Syncthing carries this marker
# to the server, whose ipod-weekly.path unit then starts the build, so the next set is
# ready (and delivered here) long before it is needed.
if (( ! aborted )); then
    REQ="$HOME/driveBig/IPodWeeklyRequest"
    if mkdir -p "$REQ" && date +%s > "$REQ/next.tmp" && mv -f -- "$REQ/next.tmp" "$REQ/next"; then
        echo "Asked the server to build the next set."
    else
        echo "  (could not ask the server for the next set)"
    fi
else
    echo "Not asking for the next set: some albums were not copied."
fi

# ---------- Scrobble this week's set ----------
# Queued with times spread over the next week (my-scrobble --help for the details)
if (( ${#ok_files[@]} )); then
    my-scrobble add -- "${ok_files[@]/#/$SRC/}" || echo "  (scrobble queue skipped)"
fi

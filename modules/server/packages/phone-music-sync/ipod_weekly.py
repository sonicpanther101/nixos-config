#!/usr/bin/env python3
"""Build this week's iPod nano folder: a fresh random set of WHOLE albums, as MP3s, that fits
in the size cap.

Runs on the server once a week. Albums used in the last few weeks are on a temporary
blacklist so the folder is different every time (if the library is too small to avoid
repeats, the longest-ago used albums are taken first). Every album is converted to MP3 the
same way my-ipod does it (ffmpeg, libmp3lame -q:a 2, tags + cover copied) and named the same
way (Band - (Year) Album - NN Title.mp3), into one flat folder. Syncthing sends that folder to
the PC, where `my-ipod-weekly` copies it onto the iPod and rebuilds its database.

The folder always holds a complete set: new files are made in a hidden staging folder first
and only moved in when everything converted and the total fits. MANIFEST.tsv is written last
(and deleted first), so the PC can tell whether Syncthing has finished delivering a set.
"""
import argparse
import datetime
import json
import math
import os
import random
import re
import shutil
import subprocess
import sys

from phone_music_sync import AUDIO, ci_key, log, scan_library

MIB = 1024 ** 2
FILTER_BAD = re.compile(r'[/\\?*:|"<>]+')


def clean(name):
    """The same clean-up my-ipod applies to filenames."""
    name = FILTER_BAD.sub("-", name)
    name = re.sub(r"\s+-\s+-", " -", name)
    return name.strip()


def first(audio, tag):
    try:
        vals = audio.get(tag) or []
    except Exception:
        return ""
    return next((str(v).strip() for v in vals if str(v).strip()), "")


def leading_int(text, default=0):
    m = re.match(r"\s*(\d+)", text or "")
    return int(m.group(1)) if m else default


def read_track(path, artist_dir, album_dir):
    import mutagen
    try:
        audio = mutagen.File(path, easy=True)
    except Exception:
        audio = None
    if audio is None:
        return None
    stem = os.path.splitext(os.path.basename(path))[0]
    year = re.search(r"(\d{4})", first(audio, "date") or first(audio, "originaldate"))
    return {
        "path": path,
        "albumartist": first(audio, "albumartist") or first(audio, "artist") or artist_dir,
        "album": first(audio, "album") or re.sub(r"^\d{4}\s*-\s*", "", album_dir),
        "year": year.group(1) if year else (re.match(r"(\d{4})", album_dir) or [None, "0000"])[1],
        "disc": leading_int(first(audio, "discnumber"), 1) or 1,
        "track": leading_int(first(audio, "tracknumber"), leading_int(stem)),
        "title": first(audio, "title") or re.sub(r"^\d+\s*[-.]?\s*", "", stem),
        "length": float(getattr(audio.info, "length", 0) or 0),
        "size": os.path.getsize(path),
        "is_mp3": path.lower().endswith(".mp3"),
    }


def most_common(values):
    counts = {}
    for v in values:
        counts[v] = counts.get(v, 0) + 1
    return max(counts, key=counts.get)


def load_album(music, key, info):
    """All the tracks of one album, with the names they will get. None if unusable."""
    artist_dir, album_dir = key
    tracks = []
    for rel in sorted(info["files"]):
        if os.path.splitext(rel)[1].lower() not in AUDIO:
            continue
        t = read_track(os.path.join(music, rel), artist_dir, album_dir)
        if t is None:
            return None                      # a file we can't read: skip the whole album
        tracks.append(t)
    if not tracks:
        return None
    albumartist = most_common([t["albumartist"] for t in tracks])
    album = most_common([t["album"] for t in tracks])
    year = most_common([t["year"] for t in tracks])
    multi = len({t["disc"] for t in tracks}) > 1
    prefix = clean(f"{albumartist} - ({year}) {album}")
    names = set()
    for t in tracks:
        num = f"{t['disc']}{t['track']:02d}" if multi else f"{t['track']:02d}"
        name = clean(f"{prefix} - {num} {t['title']}") + ".mp3"
        while ci_key(name) in names:          # two tracks with the same number and title
            name = name[:-4] + "_.mp3"
        names.add(ci_key(name))
        t["name"], t["albumartist"], t["album"] = name, albumartist, album
    return {"key": key, "id": f"{artist_dir}/{album_dir}", "label": prefix, "tracks": tracks}


def est_bytes(t, bps):
    return t["size"] if t["is_mp3"] else int(t["length"] * bps)


def on_disk(n, cluster):
    return math.ceil(n / cluster) * cluster if n else 0


def load_history(path):
    try:
        with open(path) as fh:
            return json.load(fh).get("weeks", [])
    except (OSError, ValueError):
        return []


def save_history(path, weeks):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w") as fh:
        json.dump({"weeks": weeks[-60:]}, fh, indent=1)
    os.replace(tmp, path)


def convert(t, dst, album, quality):
    if t["is_mp3"]:
        shutil.copyfile(t["path"], dst)
        return True
    cmd = ["ffmpeg", "-nostdin", "-y", "-loglevel", "error", "-i", t["path"],
           "-map_metadata", "0", "-c:v", "copy",
           "-metadata", f"album_artist={album['tracks'][0]['albumartist']}",
           "-codec:a", "libmp3lame", "-qscale:a", str(quality), dst]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        log(f"    ffmpeg failed on {os.path.basename(t['path'])}: {r.stderr.strip()[:200]}")
        return False
    return True


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--dry-run", action="store_true", help="show the albums that would be picked, convert nothing")
    args = ap.parse_args()

    music = os.environ["IPOD_MUSIC"].rstrip("/")
    out = os.environ["IPOD_OUT"].rstrip("/")
    state = os.environ["IPOD_STATE"].rstrip("/")
    cap = float(os.environ.get("IPOD_CAP_MB", "950")) * MIB
    cooldown = int(os.environ.get("IPOD_COOLDOWN_WEEKS", "8"))
    quality = int(os.environ.get("IPOD_MP3_QUALITY", "2"))
    cluster = int(os.environ.get("IPOD_CLUSTER", str(32 * 1024)))
    bps = float(os.environ.get("IPOD_EST_BYTES_PER_SEC", "24500"))   # ~196 kbit/s, a touch above V2's average
    history_file = os.path.join(state, "history.json")

    if not os.path.isdir(music) or not os.listdir(music):
        log("The library folder is empty or missing (drive not mounted?). Leaving the iPod folder alone.")
        return 1
    albums, _ = scan_library(music)
    if not albums:
        log("No albums found. Leaving the iPod folder alone.")
        return 1

    # ---- temporary blacklist: albums used in the last `cooldown` weeks
    weeks = load_history(history_file)
    last_used = {}
    for i, w in enumerate(weeks):                     # oldest first, so later weeks overwrite
        for a in w["albums"]:
            last_used[a] = i
    recent_from = len(weeks) - cooldown
    fresh = [k for k in albums
             if last_used.get(f"{k[0]}/{k[1]}") is None or last_used[f"{k[0]}/{k[1]}"] < recent_from]
    fresh_set = set(fresh)
    stale = sorted((k for k in albums if k not in fresh_set),
                   key=lambda k: last_used[f"{k[0]}/{k[1]}"])       # longest ago first
    random.shuffle(fresh)
    order = fresh + stale
    log(f"{len(albums)} albums in the library, {len(albums) - len(fresh)} on the {cooldown}-week blacklist.")

    # ---- choose whole albums until the cap is (nearly) full
    budget = cap * 0.97                                # estimates are a little rough; verified after converting
    chosen, used, looked = [], 0, 0
    for key in order:
        if used >= budget - 5 * MIB or looked >= 600:
            break
        looked += 1
        album = load_album(music, key, albums[key])
        if album is None:
            continue
        size = sum(on_disk(est_bytes(t, bps), cluster) for t in album["tracks"])
        if used + size > budget:
            continue                                   # doesn't fit whole: skip it, try a smaller one
        chosen.append(album)
        used += size
    if not chosen:
        log("Nothing fits. Leaving the iPod folder alone.")
        return 1
    n_tracks = sum(len(a["tracks"]) for a in chosen)
    log(f"Picked {len(chosen)} albums, {n_tracks} tracks, about {used / MIB:.0f} MiB of {cap / MIB:.0f} MiB "
        f"(looked at {looked} candidates).")
    for a in chosen:
        log(f"  + {a['id']}")
    if args.dry_run:
        return 0

    # ---- convert into a hidden staging folder (ignored by Syncthing, see below)
    os.makedirs(out, exist_ok=True)
    stignore = os.path.join(out, ".stignore")
    if not os.path.exists(stignore):
        with open(stignore, "w") as fh:
            fh.write("/.staging\n")
    stage = os.path.join(out, ".staging")
    shutil.rmtree(stage, ignore_errors=True)
    os.makedirs(stage)

    done = []
    for n, album in enumerate(chosen, 1):
        log(f"[{n}/{len(chosen)}] {album['label']}")
        ok = True
        for t in album["tracks"]:
            if not convert(t, os.path.join(stage, t["name"]), album, quality):
                ok = False
                break
        if not ok:                                     # never keep half an album
            for t in album["tracks"]:
                try:
                    os.remove(os.path.join(stage, t["name"]))
                except FileNotFoundError:
                    pass
            log("    dropped (could not convert every track)")
            continue
        album["real"] = sum(on_disk(os.path.getsize(os.path.join(stage, t["name"])), cluster)
                            for t in album["tracks"])
        done.append(album)

    # ---- the real sizes decide: drop whole albums from the end until it fits
    total = sum(a["real"] for a in done)
    while done and total > cap:
        gone = done.pop()
        total -= gone["real"]
        for t in gone["tracks"]:
            os.remove(os.path.join(stage, t["name"]))
        log(f"  over the cap, dropped {gone['id']}")
    if not done:
        log("Nothing left after conversion. Leaving the iPod folder alone.")
        shutil.rmtree(stage, ignore_errors=True)
        return 1

    # ---- publish: manifest away first, old files out, new files in, manifest last
    manifest = os.path.join(out, "MANIFEST.tsv")
    if os.path.exists(manifest):
        os.remove(manifest)
    for f in os.listdir(out):
        if f.endswith(".mp3"):
            os.remove(os.path.join(out, f))
    lines = [f"#week\t{datetime.date.today().isoformat()}\t{len(done)} albums\t{total}"]
    for a in done:
        for t in a["tracks"]:
            os.replace(os.path.join(stage, t["name"]), os.path.join(out, t["name"]))
            lines.append(f"{os.path.getsize(os.path.join(out, t['name']))}\t{a['label']}\t{t['name']}")
    shutil.rmtree(stage, ignore_errors=True)
    tmp = manifest + ".tmp"
    with open(tmp, "w") as fh:
        fh.write("\n".join(lines) + "\n")
    os.replace(tmp, manifest)

    weeks.append({"date": datetime.date.today().isoformat(), "albums": [a["id"] for a in done]})
    save_history(history_file, weeks)
    log(f"Done: {len(done)} albums, {sum(len(a['tracks']) for a in done)} tracks, "
        f"{total / MIB:.0f} MiB (cap {cap / MIB:.0f} MiB).")
    return 0


if __name__ == "__main__":
    sys.exit(main())

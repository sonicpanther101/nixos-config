"""my-scrobble: scrobble the music you put on the iPod to Last.fm, with no manual times.

  my-scrobble login                       one-time setup: stores a Last.fm session key
  my-scrobble add [--now] [--days N] FILE...
                                          queue plays for these tracks (my-ipod and
                                          my-ipod-weekly call this after copying)
  my-scrobble flush [--quiet]             submit every queued play whose time has come
                                          (an hourly systemd user timer runs this)
  my-scrobble status                      show what is queued
  my-scrobble clear                       forget the whole queue

How the play times are made up (you never type one):

  default   Each album becomes one listening session, placed at a random free slot in
            the next N days (7 by default), only between 08:00 and 23:00 local time,
            with the tracks back to back using their real lengths. Nothing is sent
            yet: the timer submits each play once its time has passed. Last.fm does not
            accept plays dated in the future, which is why they are held back.
  --now     Submit straight away, as if you had just listened to everything: albums
            back to back, the last track ending now.

Needs: ffprobe (for tags and lengths). Credentials live in ~/.config/my-scrobble/auth.json,
the queue in ~/.local/state/my-scrobble/queue.json.
"""
import argparse
import fcntl
import getpass
import hashlib
import json
import os
import random
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

API = "https://ws.audioscrobbler.com/2.0/"
MIN_SECONDS = 30            # Last.fm ignores tracks shorter than this
MAX_AGE = 14 * 86400        # ...and plays older than this
BATCH = 50                  # most plays per track.scrobble request
WAKING_HOURS = range(8, 23)  # sessions start and end between 08:00 and 22:59

CONFIG_DIR = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "my-scrobble"
STATE_DIR = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state") / "my-scrobble"
AUTH_FILE = CONFIG_DIR / "auth.json"
QUEUE_FILE = STATE_DIR / "queue.json"


def log(msg):
    print(msg, flush=True)


class ApiError(Exception):
    def __init__(self, code, message):
        super().__init__(f"Last.fm error {code}: {message}" if code else message)
        self.code = int(code or 0)


# ---------------------------------------------------------------- Last.fm API

def sign(params, secret):
    text = "".join(k + str(params[k]) for k in sorted(params) if k not in ("format", "callback"))
    return hashlib.md5((text + secret).encode("utf-8")).hexdigest()


def call(params, secret):
    body = {**params, "api_sig": sign(params, secret), "format": "json"}
    req = urllib.request.Request(API, data=urllib.parse.urlencode(body).encode(),
                                 headers={"User-Agent": "my-scrobble/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            raw = resp.read()
    except urllib.error.HTTPError as e:          # Last.fm puts its JSON error in 4xx bodies too
        raw = e.read()
    except (urllib.error.URLError, OSError) as e:
        raise ApiError(0, f"network problem: {getattr(e, 'reason', e)}")
    try:
        out = json.loads(raw)
    except ValueError:
        raise ApiError(0, "Last.fm sent a reply that could not be read")
    if isinstance(out, dict) and "error" in out:
        raise ApiError(out["error"], out.get("message", ""))
    return out


def load_auth():
    try:
        return json.loads(AUTH_FILE.read_text())
    except (OSError, ValueError):
        return None


def cmd_login(_args):
    log("You need a Last.fm API key and its shared secret (both shown on the same page):")
    log("  https://www.last.fm/api/accounts   (the key you made for the server works too)")
    api_key = input("API key: ").strip()
    secret = getpass.getpass("Shared secret: ").strip()
    user = input("Last.fm username: ").strip()
    password = getpass.getpass("Last.fm password (sent once to Last.fm, never saved): ")
    try:
        res = call({"method": "auth.getMobileSession", "api_key": api_key,
                    "username": user, "password": password}, secret)
    except ApiError as e:
        log(f"Login failed: {e}")
        return 1
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    fd = os.open(AUTH_FILE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fh:
        json.dump({"api_key": api_key, "api_secret": secret,
                   "session_key": res["session"]["key"], "user": res["session"]["name"]}, fh)
    log(f"Logged in as {res['session']['name']}. Session key saved to {AUTH_FILE}.")
    return 0


# ---------------------------------------------------------------- queue file

@contextmanager
def locked():
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    with open(STATE_DIR / "lock", "w") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        yield


def load_queue():
    try:
        return json.loads(QUEUE_FILE.read_text())["queue"]
    except (OSError, ValueError, KeyError):
        return []


def save_queue(queue):
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    tmp = QUEUE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps({"queue": sorted(queue, key=lambda e: e["ts"])}, indent=1))
    os.replace(tmp, QUEUE_FILE)


# ---------------------------------------------------------------- reading tracks

def leading_int(text, default=0):
    digits = ""
    for ch in str(text or "").strip():
        if not ch.isdigit():
            break
        digits += ch
    return int(digits) if digits else default


def read_track(path):
    """-> dict for one audio file, or None if it has no artist/title or is too short."""
    try:
        r = subprocess.run(["ffprobe", "-v", "error", "-print_format", "json",
                            "-show_entries", "format=duration:format_tags", "-i", path],
                           capture_output=True, text=True)
    except FileNotFoundError:
        sys.exit("ffprobe not found (it ships with ffmpeg)")
    if r.returncode != 0:
        return None
    fmt = json.loads(r.stdout or "{}").get("format", {})
    tags = {k.lower(): v for k, v in (fmt.get("tags") or {}).items()}
    album_artist = tags.get("album_artist") or tags.get("albumartist") or ""
    artist = tags.get("artist") or album_artist
    title = tags.get("title")
    try:
        duration = int(float(fmt.get("duration", 0)))
    except ValueError:
        duration = 0
    if not artist or not title or duration < MIN_SECONDS:
        return None
    return {"artist": artist, "track": title, "album": tags.get("album", ""),
            "albumArtist": album_artist, "duration": duration,
            "disc": leading_int(tags.get("disc") or tags.get("discnumber"), 1),
            "num": leading_int(tags.get("track") or tags.get("tracknumber")),
            "file": os.path.basename(path)}


def group_albums(tracks):
    albums = {}
    for t in tracks:
        albums.setdefault((t["albumArtist"] or t["artist"], t["album"]), []).append(t)
    return [sorted(v, key=lambda t: (t["disc"], t["num"], t["file"])) for v in albums.values()]


def entry(track, ts):
    return {"artist": track["artist"], "track": track["track"], "album": track["album"],
            "albumArtist": track["albumArtist"], "duration": track["duration"], "ts": int(ts)}


# ---------------------------------------------------------------- inventing play times

def waking(ts):
    return datetime.fromtimestamp(ts).hour in WAKING_HOURS


def same_day(a, b):
    return datetime.fromtimestamp(a).date() == datetime.fromtimestamp(b).date()


def plan_sessions(albums, days, now):
    """One non-overlapping listening session per album, at random times in the next `days`."""
    lo, hi = now + 1800, now + days * 86400
    taken, out = [], []
    albums = list(albums)
    random.shuffle(albums)
    for tracks in albums:
        length = sum(t["duration"] for t in tracks)
        start = None
        for _ in range(500):
            if hi - lo <= length:
                break
            c = random.randint(lo, hi - length)
            e = c + length
            if not (waking(c) and waking(e) and same_day(c, e)):
                continue
            if any(c < te and ts < e for ts, te in taken):
                continue
            start = c
            break
        if start is None:        # a very long album, or a crowded week: put it after the rest
            start = max((te for _, te in taken), default=lo) + 300
        taken.append((start, start + length))
        t = start
        for tr in tracks:
            out.append(entry(tr, t))
            t += tr["duration"]
    return out


def plan_now(albums, now):
    """Everything back to back, the last track ending right now."""
    albums = list(albums)
    random.shuffle(albums)
    total = sum(t["duration"] for a in albums for t in a)
    if total > MAX_AGE - 3600:
        sys.exit("That is more than 13 days of music: Last.fm would reject the oldest plays. "
                 "Use the default spread mode instead.")
    t = now - total
    out = []
    for tracks in albums:
        for tr in tracks:
            out.append(entry(tr, t))
            t += tr["duration"]
    return out


# ---------------------------------------------------------------- commands

def when(ts):
    return datetime.fromtimestamp(ts).strftime("%a %d %b %H:%M")


def cmd_add(args):
    tracks = [t for t in (read_track(os.path.abspath(f)) for f in args.files) if t]
    skipped = len(args.files) - len(tracks)
    if not tracks:
        log("my-scrobble: no scrobblable tracks found (need artist, title and 30 s or more).")
        return 0
    now = int(time.time())
    albums = group_albums(tracks)
    entries = plan_now(albums, now) if args.now else plan_sessions(albums, args.days, now)
    with locked():
        queue = load_queue()
        known = {(e["artist"], e["track"], e["album"]) for e in queue}
        fresh = [e for e in entries if (e["artist"], e["track"], e["album"]) not in known]
        save_queue(queue + fresh)
    dupes = len(entries) - len(fresh)
    log(f"Scrobble queue: {len(fresh)} plays from {len(albums)} albums"
        + (f" ({dupes} already queued)" if dupes else "")
        + (f", {skipped} file(s) skipped (no tags or too short)" if skipped else "") + ".")
    if fresh and not args.now:
        log(f"  Spread over {when(min(e['ts'] for e in fresh))} to {when(max(e['ts'] for e in fresh))}; "
            "an hourly timer sends each play once its time has passed.")
    if load_auth() is None:
        log("  Not logged in to Last.fm yet: run `my-scrobble login` once so they can be sent.")
        return 0
    return cmd_flush(argparse.Namespace(quiet=True)) if args.now else 0


def submit(batch, auth):
    params = {"method": "track.scrobble", "api_key": auth["api_key"], "sk": auth["session_key"]}
    for i, e in enumerate(batch):
        params[f"artist[{i}]"] = e["artist"]
        params[f"track[{i}]"] = e["track"]
        params[f"timestamp[{i}]"] = e["ts"]
        params[f"duration[{i}]"] = e["duration"]
        if e["album"]:
            params[f"album[{i}]"] = e["album"]
        if e["albumArtist"]:
            params[f"albumArtist[{i}]"] = e["albumArtist"]
    items = call(params, auth["api_secret"]).get("scrobbles", {}).get("scrobble", [])
    return [items] if isinstance(items, dict) else items


def cmd_flush(args):
    now = int(time.time())
    sent = dropped = 0
    with locked():
        queue = load_queue()
        due = sorted((e for e in queue if e["ts"] + e["duration"] <= now), key=lambda e: e["ts"])
        if not due:
            if not args.quiet:
                log("Nothing due yet.")
            return 0
        auth = load_auth()
        if auth is None:
            log("my-scrobble: not logged in. Run `my-scrobble login` first.")
            return 1
        due_ids = {id(e) for e in due}
        waiting = [e for e in queue if id(e) not in due_ids]
        stale = [e for e in due if e["ts"] < now - MAX_AGE]     # Last.fm would refuse these
        todo = [e for e in due if e["ts"] >= now - MAX_AGE]
        dropped += len(stale)
        carry = []
        if stale:
            save_queue(waiting + todo)
        try:
            while todo:
                batch, todo = todo[:BATCH], todo[BATCH:]
                items = submit(batch, auth)
                limited = False
                for i, e in enumerate(batch):
                    code = str((items[i] if i < len(items) else {}).get("ignoredMessage", {}).get("code", "0"))
                    if code == "5":                              # daily limit: try again later
                        carry.append(e)
                        limited = True
                    elif code == "0":
                        sent += 1
                    else:
                        dropped += 1                             # Last.fm refuses this one for good
                save_queue(waiting + carry + todo)
                if limited:
                    log("Last.fm daily scrobble limit reached; the rest stays queued.")
                    break
        except ApiError as e:
            save_queue(waiting + carry + batch + todo)       # the failed batch stays queued
            log(f"Stopped: {e}")
            if e.code == 9:
                log("The session key is no longer valid: run `my-scrobble login` again.")
            return 1
    log(f"Scrobbled {sent} plays" + (f", dropped {dropped} (too old or refused)" if dropped else "") + ".")
    return 0


def cmd_status(_args):
    queue = load_queue()
    now = int(time.time())
    due = [e for e in queue if e["ts"] + e["duration"] <= now]
    log(f"Logged in: {(load_auth() or {}).get('user', 'no (run `my-scrobble login`)')}")
    log(f"Queued: {len(queue)} plays, {len(due)} ready to send now.")
    if queue:
        log(f"Schedule: {when(min(e['ts'] for e in queue))} to {when(max(e['ts'] for e in queue))}")
    return 0


def cmd_clear(_args):
    with locked():
        save_queue([])
    log("Queue cleared.")
    return 0


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("login", help="store a Last.fm session key").set_defaults(fn=cmd_login)
    add = sub.add_parser("add", help="queue plays for these audio files")
    add.add_argument("--now", action="store_true", help="submit immediately, ending now")
    add.add_argument("--days", type=int, default=7, help="spread over this many days (default 7)")
    add.add_argument("files", nargs="+")
    add.set_defaults(fn=cmd_add)
    fl = sub.add_parser("flush", help="submit plays whose time has come")
    fl.add_argument("--quiet", action="store_true")
    fl.set_defaults(fn=cmd_flush)
    sub.add_parser("status", help="show the queue").set_defaults(fn=cmd_status)
    sub.add_parser("clear", help="empty the queue").set_defaults(fn=cmd_clear)
    args = ap.parse_args()
    if args.cmd == "add" and not 1 <= args.days <= 13:
        ap.error("--days must be between 1 and 13")
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())

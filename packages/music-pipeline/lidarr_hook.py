#!/usr/bin/env python3
"""
lidarr_hook.py - run the non-interactive half of the music pipeline from
Lidarr, so a finished download comes out the other side with lyrics,
ReplayGain, cover + artist images and sane folder names, with no prompts.

Register it once in Lidarr: Settings > Connect > + > Custom Script
    Path:      the path to this script (on NixOS: /run/current-system/sw/bin/lidarr-hook)
    Triggers:  On Import, On Upgrade, On Artist Add      (nothing else is needed)

What it does per event
----------------------
ArtistAdd      Lidarr has just picked a folder name for the artist from
               MusicBrainz ("twenty one pilots"). If a folder that differs only
               in capitalisation ("Twenty One Pilots") or uses a Unicode dash
               instead of "-" already exists, point the artist at that one instead,
               before Lidarr creates anything. A name with a Unicode dash is
               pointed at the keyboard "-" spelling.
               This is synchronous and takes milliseconds.

AlbumDownload  Queue a job and return straight away, so Lidarr's import queue
               is never held up by network lookups. A detached worker then:
                 0. fake-lossless check (flac_check.py): if the "FLAC"s are clearly
                    transcoded lossy audio, delete them through Lidarr and search again
                    (borderline cases are only logged). Soulseek downloads already
                    went through the same check before import (soularr_gate.py)
                 1. safety net: if a look-alike folder exists after all (artist or
                    album level; same name apart from capitalisation or a Unicode
                    dash instead of "-") merge into the established one, and a lone
                    folder with a Unicode dash is renamed to the keyboard "-". Then
                    tell Lidarr to rescan. This step runs for MP3 imports too; the
                    steps below it are FLAC-only
                 1a. two files for one track number whose names differ only in capitalisation
                    (the same song, imported twice): the older one is moved to the
                    duplicates/ folder in the state directory. A phone can't hold both names,
                    which is what caused sync conflicts. Same track number but a genuinely
                    different name is only reported (needs_attention.tsv, kind dup_track)
                 1c. fix the album's tags from MusicBrainz (mb_autotag.py): a clear match is
                    applied, a close call goes to the local AI to choose between the candidates,
                    anything still unclear goes on the music-fix list. Changes are undoable
                 1b. fill in a missing ALBUMARTIST tag (every format, MP3 included):
                    the artist Lidarr filed the album under, spelled the way the rest of
                    that artist's folder spells it. Soulseek files often come without one
                    and Lidarr's own tagging is switched off (STEP 14b), so players that
                    group by album artist would split or lose the album
                 2. adopt the library's spelling of ARTIST/ALBUMARTIST tags, so
                    Lidarr's "twenty one pilots" tag doesn't split the artist
                 3. lyrics: LRCLIB then NetEase (lyrics_fetcher.py)
                 4. ReplayGain track + album (replaygain.py), whole album at once
                 5. front cover + artist image (lidarr_images.py)
                 6. things only you can decide (extra_fixes.py): censored words in the lyrics,
                    an album that spells its album artist / album / genre / year two ways, FLACs
                    above 16-bit / 44.1 kHz. Nothing is changed here; each one goes on the
                    music-fix list (needs_attention.tsv) as a yes/no question

Run by hand
-----------
    lidarr_hook.py --fix-case ROOT [--apply]   find/merge existing case-split and
                                               dash-split folders, rename Unicode-dash ones
    lidarr_hook.py --sweep ROOT [--dry-run]    fill lyrics/ReplayGain/images gaps in
                                               a library that already exists
    lidarr_hook.py --fix-duplicates ROOT [--apply]
                                               find (and with --apply, quarantine) tracks
                                               whose names differ only in capitalisation
    lidarr_hook.py --fix-albumartist ROOT [--dry-run]
                                               fill every missing album artist tag in the
                                               library (all audio formats), one artist
                                               folder at a time
    lidarr_hook.py --check-fake PATH...        report suspicious FLACs; never deletes
    lidarr_hook.py --flag-review ROOT [--dry-run]
                                               step 6 for a library that already exists:
                                               list what music-fix should ask about

Tracks that still need a human (lyrics only unsynced, or not found) are listed
in  <state dir>/needs_attention.tsv  for lyrics_checker.py to chew through.

Environment (all optional)
    MUSIC_PIPELINE_STATE   state/log/queue dir          (default ~/.music_pipeline/lidarr)
    LIDARR_CONFIG_XML      Lidarr's config.xml          (default: found next to its data dir)
    LIDARR_URL / LIDARR_API_KEY   override what config.xml says
    LIDARR_HOOK_SKIP       comma list of: lyrics,replaygain,images,tags,fakecheck,albumartist,dedupe,mbtag,review
    LIDARR_HOOK_FAKE_ACTION  delete (default) or report: what to do with fake FLACs
"""

import fcntl
import json
import os
import re
import shutil
import subprocess
import sys
import time
import unicodedata
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import requests  # noqa: E402

STATE = Path(os.environ.get("MUSIC_PIPELINE_STATE", Path.home() / ".music_pipeline" / "lidarr"))
QUEUE = STATE / "queue"
FAILED = STATE / "failed"
LOCK = STATE / "worker.lock"
LOGFILE = STATE / "hook.log"
ATTENTION = STATE / "needs_attention.tsv"
QUARANTINE = STATE / "duplicates"   # case-variant duplicate tracks are moved here, never deleted
NOT_FOUND = STATE / "lyrics_not_found.json"
FAKE_COUNT = STATE / "fake_flac_count.json"
FAKE_MAX_DELETES = 2   # after this many deletions of one album, only report (stops endless loops)
NOT_FOUND_RETRY_DAYS = 30

SKIP = {s.strip() for s in os.environ.get("LIDARR_HOOK_SKIP", "").split(",") if s.strip()}
AUDIO_EXT = {".flac", ".mp3", ".m4a", ".ogg", ".opus", ".wav"}
DISC_DIR = re.compile(r"^(disc|disk|cd)\s*\d+", re.I)


def log(msg=""):
    print(f"{time.strftime('%Y-%m-%d %H:%M:%S')}  {msg}", flush=True)


def env(name, default=""):
    return os.environ.get(name) or os.environ.get(name.upper()) or default


# Every dash-like character MusicBrainz and uploaders use in place of the keyboard "-":
# hyphen, non-breaking hyphen, figure/en/em dash, horizontal bar, minus sign and the
# small / fullwidth forms. Written as escapes so this file stays plain ASCII.
ODD_DASHES = re.compile("[\u2010\u2011\u2012\u2013\u2014\u2015\u2212\ufe58\ufe63\uff0d]")


def ascii_dashes(s):
    return ODD_DASHES.sub("-", s)


def fold(s):
    """Key for 'same name': ignores case and which kind of dash is used."""
    return ascii_dashes(unicodedata.normalize("NFC", s)).casefold()


# ==========================================================================
# Lidarr API
# ==========================================================================

class Lidarr:
    def __init__(self, base, key):
        self.base, self.key = base.rstrip("/"), key

    @classmethod
    def load(cls):
        url, key = os.environ.get("LIDARR_URL"), os.environ.get("LIDARR_API_KEY")
        if not (url and key):
            candidates = [os.environ.get("LIDARR_CONFIG_XML", ""),
                          "/var/lib/lidarr/.config/Lidarr/config.xml",
                          str(Path.home() / ".config/Lidarr/config.xml")]
            for c in candidates:
                if c and Path(c).is_file():
                    try:
                        root = ET.parse(c).getroot()
                        key = key or root.findtext("ApiKey")
                        url = url or f"http://127.0.0.1:{root.findtext('Port') or 8686}{root.findtext('UrlBase') or ''}"
                        break
                    except (ET.ParseError, OSError):
                        continue
        return cls(url, key) if url and key else None

    def _req(self, method, path, **kw):
        r = requests.request(method, f"{self.base}/api/v1{path}", headers={"X-Api-Key": self.key}, timeout=30, **kw)
        r.raise_for_status()
        return r.json() if r.content else None

    def get(self, path, **params):
        return self._req("GET", path, params=params)

    def put(self, path, body, **params):
        return self._req("PUT", path, json=body, params=params)

    def delete(self, path, **params):
        return self._req("DELETE", path, params=params)

    def command(self, name, **body):
        return self._req("POST", "/command", json={"name": name, **body})

    def set_artist_path(self, artist, new_path):
        artist = dict(artist)
        artist["path"] = str(new_path)
        self.put(f"/artist/{artist['id']}", artist, moveFiles="false")


def lidarr_or_none():
    try:
        return Lidarr.load()
    except Exception as e:  # never let a missing API stop the file work
        log(f"  (Lidarr API unavailable: {e})")
        return None


# ==========================================================================
# folder-case handling
# ==========================================================================

def music_count(d):
    return sum(1 for f in Path(d).rglob("*") if f.suffix.lower() in AUDIO_EXT)


def variants(path):
    """Directories beside `path` whose name equals it ignoring case (and
    including `path` itself if it exists)."""
    parent = Path(path).parent
    if not parent.is_dir():
        return []
    return [d for d in parent.iterdir() if d.is_dir() and fold(d.name) == fold(Path(path).name)]


def pick_canonical(dirs):
    """A name with only the keyboard "-" wins, then the established folder: most
    music in it, then a name that isn't all-lowercase/all-caps (those are what
    metadata providers hand back), then alphabetical so the choice is stable."""
    def key(d):
        n = d.name
        return (n != ascii_dashes(n), -music_count(d), n == n.lower() or n == n.upper(), n)
    return sorted(dirs, key=key)[0]


def canonical(path):
    """The folder `path` should be: an existing look-alike (other case, other kind
    of dash) if there is one, always spelled with the keyboard "-". The result may
    not exist yet (a lone Unicode-dash folder is renamed by merge_dir)."""
    path = Path(path)
    vs = variants(path)
    best = pick_canonical(vs) if vs else path
    return best.with_name(ascii_dashes(best.name))


def merge_dir(src, dst):
    """Move everything in src into dst, matching sub-folders ignoring case.
    Never overwrites: a name clash leaves the file where it is."""
    src, dst = Path(src), Path(dst)
    dst.mkdir(parents=True, exist_ok=True)
    existing = {fold(e.name): e for e in dst.iterdir()}
    for child in sorted(src.iterdir()):
        target = existing.get(fold(child.name))
        if target is None:
            shutil.move(str(child), str(dst / child.name))
        elif child.is_dir() and target.is_dir():
            merge_dir(child, target)
        else:
            log(f"  clash, left in place: {child}")
    try:
        src.rmdir()
    except OSError:
        pass


def resolve_ci(base, parts):
    """Follow `parts` under `base`, matching each name ignoring case."""
    cur = Path(base)
    for part in parts:
        if not cur.is_dir():
            return None
        hit = next((e for e in cur.iterdir() if fold(e.name) == fold(part)), None)
        if hit is None:
            return None
        cur = hit
    return cur


def album_root(track):
    """The album folder (steps out of a 'Disc 1' folder)."""
    d = Path(track).parent
    return d.parent if DISC_DIR.match(d.name) else d


# ==========================================================================
# ArtistAdd
# ==========================================================================

def on_artist_add():
    api = lidarr_or_none()
    artist_id = env("lidarr_artist_id")
    if not (api and artist_id):
        return
    artist = api.get(f"/artist/{artist_id}")
    path = Path(artist["path"])
    canon = canonical(path)
    if canon != path:
        log(f"ArtistAdd: '{path.name}' -> existing folder '{canon.name}'")
        api.set_artist_path(artist, canon)
    else:
        log(f"ArtistAdd: '{path.name}' - no case-variant folder, nothing to do")


# ==========================================================================
# AlbumDownload -> queue -> worker
# ==========================================================================

def enqueue():
    tracks = [t for t in env("lidarr_addedtrackpaths").split("|") if t]
    if not tracks:
        return
    job = {k: env(f"lidarr_{k}") for k in (
        "artist_id", "artist_name", "artist_path", "artist_mbid",
        "album_id", "album_title", "album_mbid")}
    job["tracks"] = tracks
    QUEUE.mkdir(parents=True, exist_ok=True)
    tmp = QUEUE / f".{time.time_ns()}.tmp"
    tmp.write_text(json.dumps(job))
    tmp.rename(QUEUE / f"{time.time_ns()}.json")
    spawn_worker()
    log(f"queued: {job['artist_name']} - {job['album_title']} ({len(tracks)} track(s))")


def spawn_worker():
    STATE.mkdir(parents=True, exist_ok=True)
    out = open(LOGFILE, "a")
    subprocess.Popen([sys.executable, str(Path(__file__).resolve()), "--worker"],
                     stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT,
                     start_new_session=True, close_fds=True)


def worker():
    STATE.mkdir(parents=True, exist_ok=True)
    if LOGFILE.exists() and LOGFILE.stat().st_size > 5_000_000:
        LOGFILE.write_text("")
    while True:
        fh = open(LOCK, "w")
        try:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return  # another worker is already draining the queue
        try:
            for jf in sorted(QUEUE.glob("*.json")):
                try:
                    job = json.loads(jf.read_text())
                    process_job(job)
                    jf.unlink()
                except Exception as e:
                    log(f"JOB FAILED ({jf.name}): {e}")
                    FAILED.mkdir(parents=True, exist_ok=True)
                    shutil.move(str(jf), str(FAILED / jf.name))
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)
            fh.close()
        if not any(QUEUE.glob("*.json")):
            return  # nothing slipped in while we were letting go of the lock


# ==========================================================================
# the actual work for one album
# ==========================================================================

def adopt_spelling(tracks, artist_root):
    """Make new files spell ARTIST / ALBUMARTIST the way the rest of the
    library already does, when the only difference is capitalisation."""
    from mutagen.flac import FLAC
    new = {str(t) for t in tracks}
    others = [p for p in Path(artist_root).rglob("*.flac") if str(p) not in new][:60]
    if not others:
        return
    changed = 0
    for tag in ("albumartist", "artist"):
        counts = Counter()
        for p in others:
            try:
                counts.update(FLAC(p).get(tag, []))
            except Exception:
                continue
        spelling = {}
        for value, _ in counts.most_common():
            spelling.setdefault(fold(value), value)
        for t in tracks:
            try:
                audio = FLAC(t)
                vals = audio.get(tag)
                if not vals:
                    continue
                fixed = [spelling.get(fold(v), v) for v in vals]
                if fixed != list(vals):
                    audio[tag] = fixed
                    audio.save()
                    changed += 1
            except Exception as e:
                log(f"  tag adopt failed for {Path(t).name}: {e}")
    if changed:
        log(f"  adopted the library's capitalisation of artist tags on {changed} tag(s)")


def _leading_int(text, default=0):
    m = re.match(r"\s*(\d+)", text or "")
    return int(m.group(1)) if m else default


def dedupe_album(album_dir, preferred=(), apply=True):
    """Find tracks that share a disc+track number AND a name that differs only in case.
    Keeps one (a file in `preferred`, i.e. what Lidarr just imported, else the newest) and
    moves the rest to QUARANTINE. Same number but a different name: reported, not touched.
    Returns the list of (kept, moved_or_would_move) pairs."""
    album_dir = Path(album_dir)
    preferred = {str(p) for p in preferred}
    slots = defaultdict(list)
    for p in sorted(album_dir.rglob("*")):
        if p.suffix.lower() not in AUDIO_EXT or not p.is_file():
            continue
        audio = _open_easy(p)
        if audio is None:
            continue
        num = _leading_int(_first(audio, "tracknumber"), _leading_int(p.stem))
        if num:
            slots[(_leading_int(_first(audio, "discnumber"), 1) or 1, num)].append(p)
    pairs = []
    for (disc, num), files in slots.items():
        if len(files) < 2:
            continue
        same_name = defaultdict(list)
        for p in files:
            same_name[(str(p.parent), fold(p.stem), p.suffix.lower())].append(p)
        for group in same_name.values():
            if len(group) < 2:
                continue
            keep = sorted(group, key=lambda p: (str(p) in preferred, p.stat().st_mtime), reverse=True)[0]
            for other in group:
                if other == keep:
                    continue
                pairs.append((keep, other))
                if apply:
                    dest = QUARANTINE / time.strftime("%Y-%m-%d") / str(other).lstrip("/")
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    shutil.move(str(other), str(dest))
                    log(f"  duplicate track: kept '{keep.name}', moved '{other.name}' to {dest.parent}")
        left = [p for p in files if p.exists()]
        if len(left) > 1 and apply:
            names = " | ".join(p.name for p in left)
            log(f"  disc {disc} track {num} has {len(left)} different files: {names}")
            ATTENTION.parent.mkdir(parents=True, exist_ok=True)
            with open(ATTENTION, "a") as f:
                f.write(f"dup_track\t{album_dir}\tdisc {disc} track {num}: {names}\n")
    return pairs


def _open_easy(path):
    """mutagen's dict-like view of a file's tags for any format (ID3 TPE2, MP4 aART and
    Vorbis ALBUMARTIST all appear as "albumartist"). None when it isn't readable."""
    import mutagen
    try:
        return mutagen.File(path, easy=True)
    except Exception:
        return None


def _first(audio, tag):
    try:
        vals = audio.get(tag) or []
    except Exception:
        return ""
    return next((v.strip() for v in vals if v and v.strip()), "")


def library_albumartist_spelling(artist_root, skip=()):
    """fold(name) -> the way the artist's existing files spell it (most common wins)."""
    skip = {str(p) for p in skip}
    counts = Counter()
    seen = 0
    for p in sorted(Path(artist_root).rglob("*")):
        if p.suffix.lower() not in AUDIO_EXT or str(p) in skip:
            continue
        audio = _open_easy(p)
        value = _first(audio, "albumartist") if audio is not None else ""
        if value:
            counts[value] += 1
        seen += 1
        if seen >= 60:
            break
    spelling = {}
    for value, _ in counts.most_common():
        spelling.setdefault(fold(value), value)
    return spelling


def ensure_albumartist(tracks, artist_name, artist_root):
    """Give every track that has no album artist one. Never changes an existing value.
    The name is the artist Lidarr filed the album under (so it matches the folder),
    written the way the artist's other files spell it; when Lidarr gave no name the
    track's own ARTIST tag is used. Saves in place, so hard links to the file (the
    phone copy) stay intact. Returns how many files were changed."""
    spelling = library_albumartist_spelling(artist_root, skip=tracks)
    changed = 0
    for t in tracks:
        audio = _open_easy(t)
        if audio is None:
            continue
        if _first(audio, "albumartist"):
            continue
        name = (artist_name or "").strip() or _first(audio, "artist")
        if not name:
            log(f"  no album artist for {Path(t).name}: no artist name to use either")
            continue
        name = spelling.get(fold(name), name)
        try:
            if audio.tags is None:
                audio.add_tags()
            audio["albumartist"] = [name]
            audio.save()
            changed += 1
        except Exception as e:
            log(f"  album artist: couldn't write {Path(t).name}: {e}")
    if changed:
        log(f"  album artist: set '{name}' on {changed} file(s) that had none")
    return changed


def flag_translations(flacs):
    """Songs whose (time-synced) lyrics have non-English lines get a 'translate' item in
    needs_attention.tsv; music-fix then asks yes/no and runs the translation locally."""
    if os.environ.get("LIDARR_HOOK_TRANSLATE_FLAG", "1") == "0":
        return
    try:
        import translate_lyrics
        from lyrics_align import is_synced
        from mutagen.flac import FLAC
    except Exception:
        return
    for t in flacs:
        try:
            if is_synced(FLAC(t).get("lyrics", [""])[0]) and translate_lyrics.file_needs_translation(str(t)):
                ATTENTION.parent.mkdir(parents=True, exist_ok=True)
                with open(ATTENTION, "a") as f:
                    f.write(f"translate\t{t}\thas non-English lyric lines\n")
        except Exception as e:
            log(f"  translation check failed for {Path(t).name}: {e}")


def flag_review(album_dir, flacs, dry=False):
    """Step 6: ask extra_fixes what a person has to decide about this album and list it in
    needs_attention.tsv. Lines already listed are not added twice. -> the lines found"""
    import extra_fixes
    lines = extra_fixes.review_lines(album_dir, flacs)
    have = set(ATTENTION.read_text(errors="replace").splitlines()) if ATTENTION.exists() else set()
    new = [l for l in lines if l not in have]
    if new and not dry:
        ATTENTION.parent.mkdir(parents=True, exist_ok=True)
        with open(ATTENTION, "a") as f:
            f.write("".join(l + "\n" for l in new))
    if new:
        log(f"  review: {len(new)} thing(s) for music-fix" + (" (dry run)" if dry else ""))
    return lines


def flag_review_library(root, dry):
    """--flag-review ROOT: step 6 for every album that is already in the library."""
    albums = defaultdict(list)
    for p in sorted(Path(root).rglob("*.flac")):
        albums[album_root(p)].append(p)
    total = 0
    for i, (album_dir, files) in enumerate(albums.items(), 1):
        try:
            found = flag_review(album_dir, files, dry)
        except Exception as e:
            log(f"{album_dir}: review check failed: {e}")
            continue
        total += len(found)
        for line in found:
            print(f"[{i}/{len(albums)}] {line.replace(chr(9), '  ')}")
    print(f"{total} thing(s) in {len(albums)} album(s)" + (" (dry run, nothing listed)." if dry else
          f". Listed in {ATTENTION} - run music-fix to go through them."))


def do_lyrics(tracks, state_for_sweep=None):
    from lyrics_fetcher import apply_lyrics_to_file
    counts = Counter()
    for t in tracks:
        try:
            status, msg = apply_lyrics_to_file(t, overwrite=False, sleep=0.3)
        except Exception as e:
            status, msg = "error", str(e)
        counts[status] += 1
        if status in ("unsynced_plain", "not_found", "error"):
            ATTENTION.parent.mkdir(parents=True, exist_ok=True)
            with open(ATTENTION, "a") as f:
                f.write(f"{status}\t{t}\t{msg}\n")
        if status == "not_found" and state_for_sweep is not None:
            state_for_sweep[str(t)] = time.time()
    log("  lyrics: " + ", ".join(f"{k} {v}" for k, v in sorted(counts.items())))


def do_replaygain(album_files):
    import replaygain as rg
    from mutagen.flac import FLAC
    if not rg.ffmpeg_available():
        log("  replaygain: ffmpeg not on PATH, skipped")
        return
    album_gain, album_peak = rg.scan_album(album_files)
    for p in album_files:
        track_gain, track_peak = rg.scan_track(p)
        audio = FLAC(p)
        audio["replaygain_track_gain"] = [f"{track_gain:.2f} dB"]
        audio["replaygain_track_peak"] = [f"{track_peak:.6f}"]
        audio["replaygain_album_gain"] = [f"{album_gain:.2f} dB"]
        audio["replaygain_album_peak"] = [f"{album_peak:.6f}"]
        audio.save()
    log(f"  replaygain: {len(album_files)} track(s), album {album_gain:+.2f} dB")


def reject_fake(job, tracks, api):
    """Step 0. True when the album was judged fake and removed, so nothing else
    should run on those files. Never raises: a broken check must not block imports."""
    import flac_check
    verdict, results = flac_check.check_album(tracks)
    label = f"{job.get('artist_name') or '?'} - {job.get('album_title') or '?'}"
    if verdict != "fake":
        log(f"  fake-lossless check: {verdict}")
        return False
    for path, r in results:
        if r["verdict"] == "fake":
            log(f"  FAKE FLAC: {path.name}: {r['reason']}")
    album_id = str(job.get("album_id") or "")
    counts = {}
    if FAKE_COUNT.exists():
        try:
            counts = json.loads(FAKE_COUNT.read_text())
        except ValueError:
            pass
    action = os.environ.get("LIDARR_HOOK_FAKE_ACTION", "delete").strip().lower()
    reason = None
    if action != "delete":
        reason = "action is 'report'"
    elif not any(r.get("strength") == "strong" for _, r in results if r["verdict"] == "fake"):
        reason = "only a borderline cutoff, which genuinely band-limited masters also have"
    elif not (api and album_id):
        reason = "no Lidarr API/album id, can't delete through Lidarr"
    elif counts.get(album_id, 0) >= FAKE_MAX_DELETES:
        reason = f"already deleted {counts[album_id]}x, giving up so it can't loop"
    if reason:
        log(f"  fake FLACs kept ({reason}); listed in needs_attention.tsv")
        ATTENTION.parent.mkdir(parents=True, exist_ok=True)
        with open(ATTENTION, "a") as f:
            f.write(f"fake_flac\t{label}\t{results[0][1]['reason']}\n")
        return False
    wanted = {str(t) for t in tracks}
    gone = 0
    for tf in api.get("/trackfile", albumId=int(album_id)):
        if tf.get("path") in wanted:
            api.delete(f"/trackfile/{tf['id']}")
            gone += 1
    counts[album_id] = counts.get(album_id, 0) + 1
    STATE.mkdir(parents=True, exist_ok=True)
    FAKE_COUNT.write_text(json.dumps(counts))
    api.command("AlbumSearch", albumIds=[int(album_id)])
    log(f"  deleted {gone} fake file(s) via Lidarr and asked it to search again ({label})")
    return True


def first_tag(path, tag):
    from mutagen.flac import FLAC
    try:
        return (FLAC(path).get(tag) or [""])[0]
    except Exception:
        return ""


def process_job(job, reconcile=True, api=None, not_found_cache=None, steps=None):
    """Everything for one album. `job` is what enqueue() stored (or what
    --sweep builds)."""
    api = api if api is not None else lidarr_or_none()
    # every audio file goes through the folder step (MP3 fallbacks too); lyrics,
    # ReplayGain and images further down are FLAC-only
    tracks = [Path(t) for t in job["tracks"] if Path(t).suffix.lower() in AUDIO_EXT and Path(t).exists()]
    label = f"{job.get('artist_name') or '?'} - {job.get('album_title') or '?'}"
    if not tracks:
        log(f"{label}: no audio files to work on")
        return
    log(f"{label}: {len(tracks)} track(s)")

    first = tracks[0]
    album_dir = album_root(first)
    artist_dir = Path(job.get("artist_path") or album_dir.parent)
    if not artist_dir.is_dir() or artist_dir not in album_dir.parents:
        artist_dir = album_dir.parent

    # ---- 1. folder case safety net
    moved = False
    if reconcile:
        rel = [t.relative_to(artist_dir).parts for t in tracks]
        canon_artist = canonical(artist_dir)
        if canon_artist != artist_dir:
            log(f"  merging '{artist_dir.name}' into existing '{canon_artist.name}'")
            merge_dir(artist_dir, canon_artist)
            moved = True
            artist_dir = canon_artist
        # album level (case-variant album folders inside the artist folder)
        for rel_parts in {parts[:-1] for parts in rel}:
            sub = resolve_ci(artist_dir, rel_parts[:1])
            if sub and canonical(sub) != sub:
                log(f"  merging album folder '{sub.name}' into '{canonical(sub).name}'")
                merge_dir(sub, canonical(sub))
                moved = True
        tracks = [p for p in (resolve_ci(artist_dir, r) for r in rel) if p]
        if not tracks:
            log("  could not re-find the files after merging - stopping here")
            return
        album_dir = album_root(tracks[0])
        if moved and api and job.get("artist_id"):
            try:
                artist = api.get(f"/artist/{job['artist_id']}")
                if Path(artist["path"]) != artist_dir:
                    api.set_artist_path(artist, artist_dir)
                api.command("RefreshArtist", artistId=int(job["artist_id"]))
                log("  told Lidarr the artist's folder and asked it to rescan")
            except Exception as e:
                log(f"  couldn't update Lidarr: {e}")

    # ---- 1a. one track number, two files that only differ in capitalisation
    if "dedupe" not in (SKIP | (steps or set())):
        try:
            if dedupe_album(album_dir, preferred=tracks):
                tracks = [t for t in tracks if t.exists()]
        except Exception as e:
            log(f"  duplicate check failed: {e}")

    # ---- 1b. album artist, for every format (MP3 fallbacks too)
    if "albumartist" not in (SKIP | (steps or set())):
        try:
            ensure_albumartist(tracks, job.get("artist_name"), artist_dir)
        except Exception as e:
            log(f"  album artist step failed: {e}")

    # ---- 1c. tags from MusicBrainz (before lyrics, which search by artist and title)
    if "mbtag" not in (SKIP | (steps or set())) and os.environ.get("LIDARR_HOOK_MBTAG", "1") != "0":
        try:
            import mb_autotag
            result = mb_autotag.process_album(album_dir)
            log(f"  MusicBrainz: {result}")
        except SystemExit as e:                      # MB_CONTACT not set
            log(f"  MusicBrainz step skipped: {e}")
        except Exception as e:
            log(f"  MusicBrainz step failed (the album is left as it was): {e}")

    flacs = [t for t in tracks if t.suffix.lower() == ".flac"]
    if not flacs:
        log("  no FLAC files (MP3 fallback): folders and album artist done, the FLAC-only steps are skipped")
        return
    tracks = flacs
    album_dir = album_root(tracks[0])

    skip = SKIP | (steps or set())

    # ---- 0. fake lossless (real imports only; --sweep passes `steps` and must never delete)
    if steps is None and "fakecheck" not in skip:
        try:
            if reject_fake(job, tracks, api):
                return
        except Exception as e:
            log(f"  fake-lossless check failed: {e}")

    # ---- 2. tags
    if "tags" not in skip:
        try:
            adopt_spelling(tracks, artist_dir)
        except Exception as e:
            log(f"  tag adoption failed: {e}")

    # ---- 3. lyrics
    if "lyrics" not in skip:
        try:
            do_lyrics(tracks, not_found_cache)
        except Exception as e:
            log(f"  lyrics failed: {e}")
        flag_translations(flacs)

    # ---- 4. ReplayGain, for the whole album folder, not just the new files
    if "replaygain" not in skip:
        try:
            album_files = sorted(album_dir.rglob("*.flac"))
            do_replaygain(album_files)
        except Exception as e:
            log(f"  replaygain failed: {e}")

    # ---- 5. images
    if "images" not in skip:
        try:
            import lidarr_images
            album_images = artist_images = None
            if api:
                try:
                    if job.get("album_id"):
                        album_images = api.get(f"/album/{job['album_id']}").get("images")
                    if job.get("artist_id"):
                        artist_images = api.get(f"/artist/{job['artist_id']}").get("images")
                except Exception:
                    pass
            artist_name = job.get("artist_name") or first_tag(tracks[0], "albumartist") or first_tag(tracks[0], "artist")
            album_mbid = job.get("album_mbid") or first_tag(tracks[0], "musicbrainz_releasegroupid")
            n = lidarr_images.ensure_images(
                files=sorted(album_dir.rglob("*.flac")), album_dir=album_dir, artist_dir=artist_dir,
                artist_name=artist_name, album_mbid=album_mbid,
                album_images=album_images, artist_images=artist_images,
                lidarr=(api.base, api.key) if api else None, log=log)
            log(f"  images: {n} file(s) updated")
        except Exception as e:
            log(f"  images failed: {e}")

    # ---- 6. questions for music-fix (nothing is changed here)
    if "review" not in skip:
        try:
            flag_review(album_dir, tracks)
        except Exception as e:
            log(f"  review check failed: {e}")


# ==========================================================================
# --fix-case : tidy folders that were already split
# ==========================================================================

def fix_case(root, apply):
    """Merge folders that differ only in case or kind of dash, and rename folders
    that use a Unicode dash to the keyboard "-". Lidarr is told afterwards."""
    root = Path(root)
    api = lidarr_or_none() if apply else None
    artists = api.get("/artist") if api else []
    merged_artist_paths = {}   # old artist folder -> folder it became
    rescan_dirs = set()        # artist folders whose album folders changed

    def groups_in(parent):
        g = defaultdict(list)
        for d in sorted(parent.iterdir()):
            if d.is_dir():
                g[fold(d.name)].append(d)
        return list(g.values())

    def tidy(group, label, parent_note=""):
        """Returns how many folders of the group move. The target is the one
        pick_canonical() prefers, spelled with the keyboard "-"."""
        keep = pick_canonical(group)
        target = keep.with_name(ascii_dashes(keep.name))
        moved = 0
        for other in group:
            if other == target:
                continue
            moved += 1
            if other == keep and len(group) == 1:
                print(f"{label}{parent_note} rename '{other.name}'  ->  '{target.name}'")
            else:
                print(f"{label}{parent_note} keep '{target.name}' ({music_count(keep)} files)  <-  '{other.name}' ({music_count(other)} files)")
            if apply:
                merge_dir(other, target)
                if label == "ARTIST":
                    merged_artist_paths[str(other)] = target
        return moved

    found = 0
    for group in groups_in(root):
        found += tidy(group, "ARTIST")

    for artist_dir in sorted(d for d in root.iterdir() if d.is_dir()):
        if not artist_dir.exists():   # merged away above (apply mode)
            continue
        for group in groups_in(artist_dir):
            n = tidy(group, "ALBUM ", f"  {artist_dir.name}/")
            if n and apply:
                rescan_dirs.add(artist_dir)
            found += n

    if not found:
        print("No case-split or dash-split folders found.")
        return
    if not apply:
        print(f"\n{found} folder(s) to merge or rename. Nothing changed - re-run with --apply.")
        return
    if api:
        for a in artists:
            new = merged_artist_paths.get(a.get("path"))
            if new:
                try:
                    api.set_artist_path(a, new)
                    api.command("RefreshArtist", artistId=a["id"])
                    print(f"Lidarr: '{a['artistName']}' now points at {new.name}")
                except Exception as e:
                    print(f"Lidarr: couldn't update '{a.get('artistName')}': {e}")
            elif Path(a.get("path", "")) in rescan_dirs:
                try:
                    api.command("RefreshArtist", artistId=a["id"])
                    print(f"Lidarr: asked it to rescan '{a['artistName']}'")
                except Exception as e:
                    print(f"Lidarr: couldn't rescan '{a.get('artistName')}': {e}")
    print(f"\nMerged or renamed {found} folder(s).")


# ==========================================================================
# --sweep : fill the gaps in a library that already exists
# ==========================================================================

def needs_work(path, nf_cache):
    from mutagen.flac import FLAC
    try:
        a = FLAC(path)
    except Exception:
        return set()
    need = set()
    if not a.get("lyrics") and (a.get("instrumental") or [""])[0] != "1":
        seen = nf_cache.get(str(path), 0)
        if time.time() - seen > NOT_FOUND_RETRY_DAYS * 86400:
            need.add("lyrics")
    if any(not a.get(t) for t in ("replaygain_track_gain", "replaygain_album_gain")):
        need.add("replaygain")
    types = [p.type for p in a.pictures]
    if types != [3, 8]:
        need.add("images")
    return need


def sweep(root, dry):
    root = Path(root)
    nf_cache = {}
    if NOT_FOUND.exists():
        try:
            nf_cache = json.loads(NOT_FOUND.read_text())
        except ValueError:
            pass

    albums = defaultdict(list)
    for p in sorted(root.rglob("*.flac")):
        albums[album_root(p)].append(p)

    todo = []
    totals = Counter()
    for album_dir, files in albums.items():
        needs = set()
        lacking = []
        for f in files:
            n = needs_work(f, nf_cache)
            if n:
                needs |= n
                lacking.append(f)
        if needs:
            todo.append((album_dir, files, lacking, needs))
            totals.update(needs)

    print(f"{sum(len(f) for f in albums.values())} FLAC files in {len(albums)} albums; "
          f"{len(todo)} album(s) have gaps  ({', '.join(f'{k}: {v} file-sets' for k, v in sorted(totals.items())) or 'none'})")
    if dry or not todo:
        return

    api = lidarr_or_none()
    by_path = {}
    if api:
        try:
            by_path = {a["path"]: a for a in api.get("/artist")}
        except Exception as e:
            log(f"couldn't list Lidarr artists: {e}")

    STATE.mkdir(parents=True, exist_ok=True)
    with open(LOCK, "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)  # wait for any import worker to finish, then hold off new ones
        for i, (album_dir, files, lacking, needs) in enumerate(todo, 1):
            artist_dir = album_dir.parent
            lid = by_path.get(str(artist_dir), {})
            job = {
                "artist_name": lid.get("artistName") or first_tag(files[0], "albumartist") or first_tag(files[0], "artist"),
                "album_title": first_tag(files[0], "album") or album_dir.name,
                "artist_id": lid.get("id", ""), "artist_path": str(artist_dir),
                "album_id": "", "album_mbid": first_tag(files[0], "musicbrainz_releasegroupid"),
                # lyrics only for files that lack them, but ReplayGain/images look at the whole album
                "tracks": [str(f) for f in (lacking if needs == {"lyrics"} else files)],
            }
            log(f"[{i}/{len(todo)}] {artist_dir.name} / {album_dir.name}  needs: {', '.join(sorted(needs))}")
            skip_steps = ({"lyrics", "replaygain", "images", "tags"} - needs) | {"albumartist", "dedupe", "mbtag", "review"}   # these have their own commands
            try:
                process_job(job, reconcile=False, api=api, not_found_cache=nf_cache, steps=skip_steps)
            except Exception as e:
                log(f"  FAILED: {e}")
            NOT_FOUND.write_text(json.dumps(nf_cache))
    print("Sweep finished. Anything that still needs a person is in", ATTENTION)


# ==========================================================================
# --fix-albumartist : fill missing album artists in a library that already exists
# ==========================================================================

def fix_albumartist(root, dry):
    """One artist folder at a time, so each file gets the spelling its own folder uses."""
    root = Path(root)
    api = lidarr_or_none()
    by_path = {}
    if api:
        try:
            by_path = {a["path"]: a["artistName"] for a in api.get("/artist")}
        except Exception as e:
            log(f"couldn't list Lidarr artists ({e}); using each folder's name instead")
    total = files_seen = 0
    for artist_dir in sorted(d for d in root.iterdir() if d.is_dir() and not d.name.startswith(".")):
        missing = []
        for p in sorted(artist_dir.rglob("*")):
            if p.suffix.lower() not in AUDIO_EXT:
                continue
            files_seen += 1
            audio = _open_easy(p)
            if audio is not None and not _first(audio, "albumartist"):
                missing.append(p)
        if not missing:
            continue
        name = by_path.get(str(artist_dir)) or artist_dir.name
        print(f"{artist_dir.name}: {len(missing)} file(s) without an album artist -> '{name}'")
        if dry:
            total += len(missing)
            continue
        total += ensure_albumartist(missing, name, artist_dir)
    verb = "would be changed" if dry else "changed"
    print(f"{total} of {files_seen} audio file(s) {verb}.")


def fix_duplicates(root, apply):
    root = Path(root)
    total = 0
    for artist_dir in sorted(d for d in root.iterdir() if d.is_dir() and not d.name.startswith(".")):
        for album_dir in sorted(d for d in artist_dir.iterdir() if d.is_dir()):
            for keep, other in dedupe_album(album_dir, apply=apply):
                total += 1
                if not apply:
                    print(f"{artist_dir.name}/{album_dir.name}: '{other.name}' duplicates '{keep.name}'")
    verb = "moved to " + str(QUARANTINE) if apply else "found. Nothing changed - re-run with --apply"
    print(f"{total} duplicate track(s) {verb}.")


# ==========================================================================
# entry point
# ==========================================================================

def main():
    # Lidarr runs this with its own umask (022): folders it made in the state directory (the
    # duplicates folder, say) were then closed to your user, and music-fix got "Permission
    # denied". Everything made here is group-writable, like the folders it lives in.
    os.umask(0o002)
    argv = sys.argv[1:]
    if "--worker" in argv:
        return worker()
    if "--fix-case" in argv:
        return fix_case(argv[argv.index("--fix-case") + 1], "--apply" in argv)
    if "--sweep" in argv:
        return sweep(argv[argv.index("--sweep") + 1], "--dry-run" in argv)
    if "--flag-review" in argv:
        return flag_review_library(argv[argv.index("--flag-review") + 1], "--dry-run" in argv)
    if "--fix-duplicates" in argv:
        return fix_duplicates(argv[argv.index("--fix-duplicates") + 1], "--apply" in argv)
    if "--fix-albumartist" in argv:
        return fix_albumartist(argv[argv.index("--fix-albumartist") + 1], "--dry-run" in argv)
    if "--check-fake" in argv:
        import flac_check
        return flac_check.main(argv[argv.index("--check-fake") + 1:])

    event = env("lidarr_eventtype")
    if event in ("", "Test"):
        print("lidarr_hook: test OK" if event else __doc__)
        return
    try:
        if event == "ArtistAdd":
            on_artist_add()
        elif event == "AlbumDownload":
            enqueue()
    except Exception as e:
        # Never fail the import because a hook step broke.
        log(f"hook error on {event}: {e}")


if __name__ == "__main__":
    sys.exit(main())

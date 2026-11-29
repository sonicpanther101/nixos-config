#!/usr/bin/env python3
"""music-fix: step through the things the Lidarr hook couldn't finish by itself.

Each problem is one screen: what's wrong, a progress bar for the whole list, and a short menu
(arrow keys + Enter) whose first entry runs the automatic fix. Nothing to type.

Where the problems come from: the hook appends them to needs_attention.tsv in its state
directory (lyrics only plain / not found / lookup error, fake FLACs it kept, two files for one
track number) and keeps import jobs that crashed in failed/. Anything that has fixed itself
since (the file is gone, lyrics arrived) is dropped without asking.

    music-fix            interactive
    music-fix --list     just print what is waiting

What can be fixed from here, without typing anything:
  lyrics with no timing      Whisper listens to the song and times every line (line by line)
  no lyrics found            search again; or a rough draft transcribed by Whisper
  non-English lyrics         "Translate?" yes/no: the local AI adds the (English) lines
  album tags unclear         pick the right MusicBrainz release from the best candidates
Whisper and the AI run on this machine; the first Whisper use downloads its model.
"""
import curses
import json
import os
import shutil
import subprocess
import sys
import textwrap
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

STATE = Path(os.environ.get("MUSIC_PIPELINE_STATE", Path.home() / ".music_pipeline" / "lidarr"))
ATTENTION = STATE / "needs_attention.tsv"
DISMISSED = STATE / "dismissed.json"
FAILED = STATE / "failed"
QUARANTINE = STATE / "duplicates"
REVIEW_DIR = STATE / "mb_review"
WHISPER_MODEL = os.environ.get("MUSIC_FIX_WHISPER_MODEL", "medium")   # the nightly run uses a smaller one; here it's worth the wait

TITLES = {
    "unsynced_plain": "Lyrics have no timing",
    "not_found": "No lyrics found",
    "error": "Lyrics lookup failed",
    "dup_track": "Two files for one track",
    "fake_flac": "Possible fake FLAC (kept)",
    "failed_job": "Import step crashed",
    "translate": "Non-English lyrics: translate?",
    "tag_review": "Album tags need a decision",
}


# ==========================================================================
# reading the problem list
# ==========================================================================

def key_of(kind, target):
    return f"{kind}|{target}"


def read_dismissed():
    try:
        return set(json.loads(DISMISSED.read_text()))
    except (OSError, ValueError):
        return set()


def write_private(path, text):
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text)
    os.chmod(tmp, 0o664)
    os.replace(tmp, path)


def load_items():
    """-> list of item dicts, de-duplicated, minus dismissed and self-resolved ones."""
    raw = []
    if ATTENTION.exists():
        for line in ATTENTION.read_text(errors="replace").splitlines():
            parts = line.split("\t")
            if len(parts) >= 2 and parts[0] and parts[1]:
                raw.append({"kind": parts[0], "target": parts[1], "note": parts[2] if len(parts) > 2 else ""})
    if FAILED.is_dir():
        for jf in sorted(FAILED.glob("*.json")):
            try:
                job = json.loads(jf.read_text())
                label = f"{job.get('artist_name') or '?'} - {job.get('album_title') or '?'}"
            except (OSError, ValueError):
                label = jf.name
            raw.append({"kind": "failed_job", "target": str(jf), "note": f"import step crashed: {label}"})

    dismissed = read_dismissed()
    seen, items = set(), []
    for it in raw:
        k = key_of(it["kind"], it["target"])
        if k in seen or k in dismissed:
            continue
        seen.add(k)
        it["key"] = k
        if still_a_problem(it):
            items.append(it)
    items.sort(key=lambda i: (i["kind"], i["target"]))
    return items


def flac_tags(path):
    from mutagen.flac import FLAC
    return FLAC(path)


def has_synced(text):
    try:
        from lyrics_fetcher import is_synced
        return is_synced(text)
    except Exception:
        return bool(text) and "[" in text and "]" in text


def still_a_problem(it):
    kind, target = it["kind"], it["target"]
    try:
        if kind in ("unsynced_plain", "not_found", "error"):
            p = Path(target)
            if not p.exists() or p.suffix.lower() != ".flac":
                return False
            tags = flac_tags(p)
            if tags.get("instrumental", [""])[0] == "1":
                return False
            lyrics = tags.get("lyrics", [""])[0]
            if kind == "unsynced_plain":
                return bool(lyrics) and not has_synced(lyrics)
            return not has_synced(lyrics) and not lyrics
        if kind == "dup_track":
            names = it["note"].split(": ", 1)[-1].split(" | ")
            return sum(1 for n in names if (Path(target) / n).exists() or any(Path(target).rglob(n))) > 1
        if kind == "translate":
            import translate_lyrics
            return Path(target).exists() and translate_lyrics.file_needs_translation(target)
        if kind == "tag_review":
            return Path(target).is_dir() and review_file(target).exists() and not album_has_mbid(target)
        if kind == "failed_job":
            return Path(target).exists()
    except Exception:
        return True       # can't tell: better to ask than to hide it
    return True           # fake_flac: only a person can say it's dealt with


def describe(it):
    """-> (heading, [detail lines]) for the screen."""
    kind, target = it["kind"], it["target"]
    lines = []
    if kind in ("unsynced_plain", "not_found", "error", "translate"):
        p = Path(target)
        parts = p.parts
        lines.append(f"Artist: {parts[-3] if len(parts) >= 3 else '?'}")
        lines.append(f"Album:  {parts[-2] if len(parts) >= 2 else '?'}")
        lines.append(f"Track:  {p.stem}")
    elif kind == "dup_track":
        p = Path(target)
        lines.append(f"Artist: {p.parent.name}")
        lines.append(f"Album:  {p.name}")
        lines.append(it["note"].split(": ", 1)[0].capitalize())
    elif kind == "tag_review":
        p = Path(target)
        lines.append(f"Artist: {p.parent.name}")
        lines.append(f"Album:  {p.name}")
    elif kind == "fake_flac":
        lines.append(target)
    elif kind == "failed_job":
        lines.append(it["note"].replace("import step crashed: ", ""))
    if kind == "unsynced_plain":
        try:
            from lyrics_align import failure_for
            earlier = failure_for(target, flac_tags(target).get("lyrics", [""])[0])
            if earlier:
                lines.append("Last Whisper try: " + earlier)
        except Exception:
            pass
    return TITLES.get(kind, kind), lines


# ==========================================================================
# the fixes. Each returns (ok, message, resolved)
# ==========================================================================

def fix_search_lyrics(it):
    from lyrics_fetcher import apply_lyrics_to_file
    try:
        status, msg = apply_lyrics_to_file(it["target"], overwrite=True, sleep=0.3)
    except Exception as e:
        return False, f"lookup failed: {e}", False
    if status in ("synced", "instrumental", "already_synced"):
        return True, f"{status}: {msg}", True
    return False, f"{status}: {msg}", False


def fix_instrumental(it):
    tags = flac_tags(it["target"])
    tags["instrumental"] = ["1"]
    for k in ("lyrics", "unsyncedlyrics"):
        if k in tags:
            del tags[k]
    tags.save()
    return True, "marked instrumental, lyrics cleared", True


_whisper = None


def whisper():
    global _whisper
    if _whisper is None:
        from lyrics_align import Whisper
        _whisper = Whisper(model=WHISPER_MODEL)
    return _whisper


def fix_whisper(it):
    from lyrics_align import align_file
    status, msg, *_ = align_file(it["target"], whisper())
    return status in ("synced", "already_synced"), msg, status in ("synced", "already_synced")


def fix_whisper_draft(it):
    from lyrics_align import transcribe_draft
    status, msg = transcribe_draft(it["target"], whisper())
    return status == "synced", msg, status == "synced"


def fix_translate(it):
    import translate_lyrics
    translator = translate_lyrics.OllamaTranslator()
    try:
        translator.check()
    except SystemExit as e:
        return False, str(e).splitlines()[0], False
    ok, msg = translate_lyrics.translate_file(it["target"], translator)
    return ok, msg, ok


def fix_no_translate(it):
    import translate_lyrics
    translate_lyrics.decline_translation(it["target"])
    return True, "marked: this song is not translated (asked again only if the lyrics change)", True


def review_file(album_dir):
    import hashlib
    return REVIEW_DIR / (hashlib.sha1(str(album_dir).encode()).hexdigest()[:12] + ".json")


def album_has_mbid(album_dir):
    import mutagen
    for p in sorted(Path(album_dir).rglob("*")):
        if p.suffix.lower() in (".flac", ".mp3", ".m4a", ".ogg", ".opus"):
            a = mutagen.File(p, easy=True)
            return bool(a and a.get("musicbrainz_albumid"))
    return False


def fix_pick_release(it, release_id):
    import mb_autotag
    n = mb_autotag.apply_chosen(it["target"], release_id)
    return True, f"{n} tag value(s) written (undo file in {STATE / 'mb_undo'})", True


def fix_keep_file(it, keep_name):
    album = Path(it["target"])
    names = it["note"].split(": ", 1)[-1].split(" | ")
    moved = 0
    for n in names:
        if n == keep_name:
            continue
        for found in list(album.rglob(n)):
            dest = QUARANTINE / time.strftime("%Y-%m-%d") / str(found).lstrip("/")
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(found), str(dest))
            moved += 1
    return True, f"kept {keep_name}; {moved} file(s) moved to {QUARANTINE}", True


def fix_retry_job(it):
    import lidarr_hook
    job = json.loads(Path(it["target"]).read_text())
    try:
        # steps=set(): like a sweep (no fake-FLAC check, which needs Lidarr's API key); folders
        # are not re-merged because Lidarr can't be told about it from here
        lidarr_hook.process_job(job, reconcile=False, api=False, steps=set())
    except Exception as e:
        return False, f"failed again: {e}", False
    Path(it["target"]).unlink()
    return True, "import step finished", True


def discard_job(it):
    Path(it["target"]).unlink()
    return True, "job discarded", True


def actions_for(it):
    """-> list of (label, function or None). None = skip. The first entry is the 'Yes'."""
    kind = it["kind"]
    out = []
    if kind == "unsynced_plain":
        out += [("Yes - time every line with Whisper (takes a few minutes)", fix_whisper),
                ("Search again for synced lyrics", fix_search_lyrics),
                ("It's instrumental", fix_instrumental)]
    elif kind == "not_found":
        out += [("Search again for lyrics", fix_search_lyrics),
                ("Draft them with Whisper (rough, check them after)", fix_whisper_draft),
                ("It's instrumental", fix_instrumental)]
    elif kind == "error":
        out += [("Yes - try the lyrics lookup again", fix_search_lyrics)]
    elif kind == "translate":
        out += [("Yes - translate it (local AI)", fix_translate),
                ("No - don't translate this song", fix_no_translate)]
    elif kind == "tag_review":
        try:
            cands = json.loads(review_file(it["target"]).read_text())["candidates"]
        except (OSError, ValueError, KeyError):
            cands = []
        for c in cands[:4]:
            label = f"{c['title']} - {c['artist']} ({c.get('date') or '?'}, {c['tracks']} tracks, {c['score']:.0%})"
            out.append(("Use: " + label, lambda i, rid=c["id"]: fix_pick_release(i, rid)))
    elif kind == "dup_track":
        names = it["note"].split(": ", 1)[-1].split(" | ")
        for n in names[:4]:
            out.append((f"Keep only: {n}", lambda i, n=n: fix_keep_file(i, n)))
    elif kind == "failed_job":
        out += [("Yes - retry the import step", fix_retry_job), ("Discard this job", discard_job)]
    out.append(("No - skip for now", None))
    out.append(("Not on MusicBrainz / never ask again" if kind == "tag_review" else "Never ask about this again", "dismiss"))
    return out


# ==========================================================================
# the screen
# ==========================================================================

def bar(done, total, width):
    width = max(10, width)
    filled = width * done // max(total, 1)
    return "\u2588" * filled + "\u2591" * (width - filled)


def draw(stdscr, idx, total, it, actions, sel, status=""):
    stdscr.erase()
    h, w = stdscr.getmaxyx()
    pct = 100 * idx // max(total, 1)
    stdscr.addnstr(0, 1, f"my-music-fix   problem {idx + 1} of {total}", w - 2, curses.A_BOLD)
    stdscr.addnstr(1, 1, f"{bar(idx, total, min(w - 12, 50))} {pct:3d}%", w - 2)
    heading, lines = describe(it)
    row = 3
    stdscr.addnstr(row, 1, heading, w - 2, curses.A_BOLD | curses.A_UNDERLINE)
    row += 2
    for ln in lines:
        for part in textwrap.wrap(ln, max(w - 4, 10)) or [""]:
            stdscr.addnstr(row, 3, part, w - 4)
            row += 1
    note = it.get("note", "")
    if note and it["kind"] not in ("dup_track", "failed_job"):
        row += 1
        for part in textwrap.wrap(note, max(w - 4, 10)):
            if row < h - 3:
                stdscr.addnstr(row, 3, part, w - 4, curses.A_DIM)
                row += 1
    row += 1
    for i, (label, _fn) in enumerate(actions):
        if row >= h - 2:
            break
        attr = curses.A_REVERSE if i == sel else curses.A_NORMAL
        stdscr.addnstr(row, 3, ("> " if i == sel else "  ") + label + " ", w - 4, attr)
        row += 1
    if status:
        stdscr.addnstr(min(row + 1, h - 3), 3, status, w - 4, curses.A_BOLD)
    stdscr.addnstr(h - 1, 1, "up/down choose   Enter select   q quit", w - 2, curses.A_DIM)
    stdscr.refresh()


def pick(stdscr, idx, total, it, actions):
    sel = 0
    while True:
        draw(stdscr, idx, total, it, actions, sel)
        k = stdscr.getch()
        if k in (curses.KEY_UP, curses.KEY_LEFT, ord("k")):
            sel = (sel - 1) % len(actions)
        elif k in (curses.KEY_DOWN, curses.KEY_RIGHT, ord("j"), 9):
            sel = (sel + 1) % len(actions)
        elif k in (10, 13, curses.KEY_ENTER):
            return sel
        elif k == ord("q"):
            return None
        elif k == curses.KEY_RESIZE:
            continue


def run(stdscr, items):
    curses.curs_set(0)
    stdscr.keypad(True)
    stats = {"fixed": 0, "skipped": 0, "dismissed": 0, "failed": 0}
    resolved = []          # keys to remove from the list
    dismissed = read_dismissed()
    total = len(items)
    for idx, it in enumerate(items):
        actions = actions_for(it)
        choice = pick(stdscr, idx, total, it, actions)
        if choice is None:
            break
        label, fn = actions[choice]
        if fn is None:
            stats["skipped"] += 1
        elif fn == "dismiss":
            dismissed.add(it["key"])
            resolved.append(it["key"])
            stats["dismissed"] += 1
        else:
            draw(stdscr, idx, total, it, actions, choice, status="Working...")
            try:
                ok, msg, done = fn(it)
            except Exception as e:
                ok, msg, done = False, f"error: {e}", False
            draw(stdscr, idx, total, it, actions, choice, status=("Done: " if ok else "Not fixed: ") + msg)
            if done:
                resolved.append(it["key"])
                stats["fixed"] += 1
            else:
                stats["failed"] += 1
            if ok:
                curses.napms(1200)
            else:
                stdscr.timeout(-1)
                stdscr.getch()             # a failure waits for a key so the message can be read
    save_state(items, resolved, dismissed)
    return stats


def save_state(items, resolved, dismissed):
    resolved = set(resolved)
    try:
        write_private(DISMISSED, json.dumps(sorted(dismissed)))
    except OSError as e:
        print(f"could not save dismissed list: {e}", file=sys.stderr)
    if not ATTENTION.exists():
        return
    # re-read, so lines the hook added while this was open are kept; also drops repeats
    seen, keep = set(), []
    for line in ATTENTION.read_text(errors="replace").splitlines():
        parts = line.split("\t")
        if len(parts) < 2:
            continue
        k = key_of(parts[0], parts[1])
        if k in resolved or k in seen or k in dismissed:
            continue
        seen.add(k)
        keep.append(line)
    try:
        write_private(ATTENTION, "\n".join(keep) + ("\n" if keep else ""))
    except OSError as e:
        print(f"could not rewrite {ATTENTION}: {e}", file=sys.stderr)


def main(argv):
    items = load_items()
    if "--list" in argv:
        for it in items:
            heading, lines = describe(it)
            print(f"{heading}: " + " / ".join(l.split(": ", 1)[-1] for l in lines))
        print(f"{len(items)} problem(s) waiting.")
        return 0
    if not items:
        print("Nothing to fix - the hook has no open problems.")
        return 0
    stats = curses.wrapper(run, items)
    print(f"{stats['fixed']} fixed, {stats['skipped']} skipped, {stats['dismissed']} dismissed, "
          f"{stats['failed']} could not be fixed.  {len(items) - stats['fixed'] - stats['dismissed']} left in the list.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

#!/usr/bin/env python3
"""mb_autotag: fix an album's tags from MusicBrainz, and only bother a person (or the local
AI) when MusicBrainz can't settle it alone.

For every album folder it:
  1. finds the MusicBrainz release: from MUSICBRAINZ_ALBUMID tags if present, otherwise by
     searching artist + album, then (if that fails) album alone, then (if an AcoustID key is
     set) by audio fingerprint;
  2. scores each candidate against the local files (track count, track titles, lengths, track
     numbers, album title, year) and pairs every local file with a MusicBrainz track;
  3. clear winner -> writes the tags. Close call -> asks the local AI (Ollama) to pick ONE of
     the candidates (it can't invent anything: every tag value is copied from MusicBrainz, and
     a pick below a minimum score is refused). Still unclear -> the album goes on the
     music-fix list with its best candidates, one Enter to choose.

What it writes: title, artist (credited names joined with "; ", the way fix_tags did it),
album, track/disc numbers and totals, and the MusicBrainz IDs. The year and album artist
are only filled in when missing (changing them would move albums around in Lidarr). It never
touches lyrics, ReplayGain, pictures or genres, and never renames files or folders.
Every change is written to an undo file first.

    mb_autotag.py ALBUM_DIR... [--dry-run]       specific albums
    mb_autotag.py --sweep ROOT [--dry-run]       a whole library (remembers what it did,
                                                 so an interrupted run carries on; --again redoes)
    mb_autotag.py --undo FILE                    put the old values back
Environment: MB_CONTACT (required by MusicBrainz: an email or URL), MUSIC_PIPELINE_STATE,
OLLAMA_URL / OLLAMA_MODEL (optional), ACOUSTID_API_KEY (optional), MB_USE_AI=0 to turn the AI off.
"""
import difflib
import hashlib
import json
import os
import re
import subprocess
import sys
import time
import unicodedata
from pathlib import Path

AUDIO_EXT = {".flac", ".mp3", ".m4a", ".ogg", ".opus"}
STATE = Path(os.environ.get("MUSIC_PIPELINE_STATE", Path.home() / ".music_pipeline" / "lidarr"))
UNDO_DIR = STATE / "mb_undo"
REVIEW_DIR = STATE / "mb_review"
DONE_FILE = STATE / "mb_done.json"
ATTENTION = STATE / "needs_attention.tsv"

ACCEPT = 0.88          # score that needs no second opinion ...
MARGIN = 0.06          # ... as long as the runner-up is at least this far behind
AI_MIN = 0.60          # the AI may only pick a candidate scoring at least this
REVIEW_MIN = 0.50      # worth showing to a person
MB_DELAY = 1.1         # MusicBrainz allows one request per second


def log(msg=""):
    print(f"{time.strftime('%Y-%m-%d %H:%M:%S')}  {msg}", flush=True)


# ==========================================================================
# text helpers
# ==========================================================================

def norm(text):
    text = unicodedata.normalize("NFKD", (text or "").replace("&", " and "))
    text = "".join(c for c in text if not unicodedata.combining(c)).casefold()
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s]", " ", text)).strip()


def core(text):
    """The title without (brackets), [brackets] and a trailing 'feat. ...' / '- remaster' part."""
    t = re.sub(r"\s*[(\[][^)\]]*[)\]]", "", text or "")
    t = re.sub(r"\s+(?:feat\.?|ft\.?|featuring)\s.*$", "", t, flags=re.I)
    t = re.sub(r"\s+-\s+(?:\d{4}\s+)?(?:remaster(?:ed)?|live|mono|stereo|single version|album version).*$", "", t, flags=re.I)
    return norm(t)


def sim(a, b):
    """0..1 how alike two titles are (brackets and feat. parts are forgiven)."""
    if not a or not b:
        return 0.0
    full = difflib.SequenceMatcher(None, norm(a), norm(b)).ratio()
    short = difflib.SequenceMatcher(None, core(a), core(b)).ratio()
    return max(full, short)


def credit_names(credit, canonical=False):
    """MusicBrainz artist-credit list -> ['Artist A', 'Artist B'] (the names as credited)."""
    out = []
    for c in credit or []:
        name = (c.get("artist") or {}).get("name") if canonical else c.get("name")
        out.append(name or (c.get("artist") or {}).get("name") or "")
    return [n for n in out if n]


def credit_string(credit):
    return "; ".join(credit_names(credit))


# ==========================================================================
# MusicBrainz client
# ==========================================================================

class MusicBrainz:
    API = "https://musicbrainz.org/ws/2"

    def __init__(self, contact=None, session=None, delay=MB_DELAY):
        import requests
        contact = contact or os.environ.get("MB_CONTACT", "")
        if not contact:
            raise SystemExit("MB_CONTACT is not set. MusicBrainz requires an email address or URL in the "
                             "User-Agent of every client, so they can reach you if something misbehaves.")
        self.session = session or requests.Session()
        self.session.headers["User-Agent"] = f"nixos-music-pipeline/1.0 ( {contact} )"
        self.delay = delay
        self.last = 0.0
        self.cache = {}

    def get(self, path, **params):
        key = (path, tuple(sorted(params.items())))
        if key in self.cache:
            return self.cache[key]
        wait = self.delay - (time.time() - self.last)
        if wait > 0:
            time.sleep(wait)
        params["fmt"] = "json"
        for attempt in range(3):
            r = self.session.get(f"{self.API}/{path}", params=params, timeout=30)
            self.last = time.time()
            if r.status_code in (429, 503):
                time.sleep(5 * (attempt + 1))
                continue
            r.raise_for_status()
            self.cache[key] = r.json()
            return self.cache[key]
        raise RuntimeError("MusicBrainz keeps refusing (rate limit?); try again later")

    def release(self, mbid):
        return self.get(f"release/{mbid}", inc="recordings+artist-credits+release-groups+media")

    def search(self, query, limit=8):
        return self.get("release", query=query, limit=limit).get("releases", [])


def lucene(text):
    return re.sub(r'([+\-&|!(){}\[\]^"~*?:\\/])', r"\\\1", text)


# ==========================================================================
# local album
# ==========================================================================

def read_album(album_dir):
    """-> list of dicts (one per audio file), in file-name order."""
    import mutagen
    tracks = []
    for p in sorted(Path(album_dir).rglob("*")):
        if p.suffix.lower() not in AUDIO_EXT or not p.is_file():
            continue
        try:
            audio = mutagen.File(p, easy=True)
        except Exception:
            audio = None
        if audio is None:
            continue
        def first(tag):
            vals = audio.get(tag) or []
            return str(vals[0]).strip() if vals else ""
        num = re.match(r"\s*(\d+)", first("tracknumber") or p.stem)
        disc = re.match(r"\s*(\d+)", first("discnumber") or "1")
        year = re.search(r"(\d{4})", first("date") or first("originaldate"))
        tracks.append({
            "path": p, "title": first("title") or re.sub(r"^\d+\s*[-.]?\s*", "", p.stem),
            "artist": first("artist"), "albumartist": first("albumartist"),
            "album": first("album") or re.sub(r"^\d{4}\s*-\s*", "", p.parent.name),
            "year": year.group(1) if year else "", "date": first("date"),
            "track": int(num.group(1)) if num else 0, "disc": int(disc.group(1)) if disc else 1,
            "length": float(getattr(audio.info, "length", 0) or 0),
            "mb_album": first("musicbrainz_albumid"),
        })
    return tracks


def flatten(release):
    """MusicBrainz release -> flat list of tracks, with disc/position/length/credit."""
    out = []
    media = release.get("media") or []
    for m in media:
        for t in m.get("tracks") or []:
            rec = t.get("recording") or {}
            length = (t.get("length") or rec.get("length") or 0) / 1000.0
            out.append({"disc": int(m.get("position") or 1), "pos": int(t.get("position") or 0),
                        "title": t.get("title") or rec.get("title") or "", "length": length,
                        "credit": t.get("artist-credit") or rec.get("artist-credit") or release.get("artist-credit") or [],
                        "track_id": t.get("id"), "recording_id": rec.get("id"),
                        "disc_total": len(media), "disc_tracks": int(m.get("track-count") or len(m.get("tracks") or []))})
    return out


def pair_tracks(local, mb_tracks):
    """Greedy best pairing of local files with MusicBrainz tracks. -> {local index: mb index}"""
    scored = []
    for i, lt in enumerate(local):
        for j, mt in enumerate(mb_tracks):
            s = sim(lt["title"], mt["title"])
            if lt["track"] and lt["track"] == mt["pos"] and lt["disc"] == mt["disc"]:
                s += 0.08
            if lt["length"] and mt["length"] and abs(lt["length"] - mt["length"]) <= 4:
                s += 0.04
            scored.append((s, i, j))
    scored.sort(reverse=True)
    pairs, used_i, used_j = {}, set(), set()
    for s, i, j in scored:
        if i in used_i or j in used_j or s < 0.35:
            continue
        pairs[i] = j
        used_i.add(i)
        used_j.add(j)
    return pairs


def score_release(local, release):
    """-> (score 0..1, pairs). Mixes how well the track lists agree with a few album-level hints."""
    mb = flatten(release)
    if not mb or not local:
        return 0.0, {}
    pairs = pair_tracks(local, mb)
    parts = []                                    # (weight, value)
    parts.append((0.25, max(0.0, 1 - abs(len(local) - len(mb)) / max(len(local), len(mb)))))
    title_scores = [sim(local[i]["title"], mb[j]["title"]) for i, j in pairs.items()]
    parts.append((0.45, sum(title_scores) / len(local) if title_scores else 0.0))
    at_pos = [local[i]["track"] == mb[j]["pos"] and local[i]["disc"] == mb[j]["disc"] for i, j in pairs.items()]
    parts.append((0.10, sum(at_pos) / len(local) if at_pos else 0.0))
    both = [(local[i]["length"], mb[j]["length"]) for i, j in pairs.items() if local[i]["length"] and mb[j]["length"]]
    if both:
        parts.append((0.15, sum(abs(a - b) <= 4 for a, b in both) / len(local)))
    album = Counter_most([t["album"] for t in local])
    parts.append((0.05, sim(album, release.get("title", ""))))
    total_w = sum(w for w, _ in parts)
    score = sum(w * v for w, v in parts) / total_w
    if (release.get("status") or "").lower() == "official":
        score += 0.01
    year = Counter_most([t["year"] for t in local if t["year"]])
    if year and (release.get("date") or "").startswith(year):
        score += 0.01
    return min(score, 1.0), pairs


def Counter_most(values):
    values = [v for v in values if v]
    return max(set(values), key=values.count) if values else ""


# ==========================================================================
# finding candidates
# ==========================================================================

def acoustid_releases(files, key, runner=subprocess.run, fetch=None):
    """Fingerprint up to 3 files, ask AcoustID, -> release ids ordered by how many files vote for them."""
    import requests
    fetch = fetch or (lambda params: requests.get("https://api.acoustid.org/v2/lookup", params=params, timeout=30).json())
    votes = {}
    for f in files[:3]:
        try:
            out = runner(["fpcalc", "-json", str(f)], capture_output=True, text=True, timeout=120)
            fp = json.loads(out.stdout)
            data = fetch({"client": key, "meta": "releases", "duration": int(fp["duration"]), "fingerprint": fp["fingerprint"]})
        except Exception as e:
            log(f"  fingerprint failed for {Path(f).name}: {e}")
            continue
        for res in data.get("results", []):
            if res.get("score", 0) < 0.8:
                continue
            for rel in res.get("releases", []):
                votes[rel["id"]] = votes.get(rel["id"], 0) + 1
            for rec in res.get("recordings", []):
                for rel in rec.get("releases", []):
                    votes[rel["id"]] = votes.get(rel["id"], 0) + 1
    return dict(sorted(votes.items(), key=lambda kv: -kv[1]))


def positional_pairs(local, release):
    """Pair local files with a release's tracks purely by order (disc, track number, file name)."""
    mb = flatten(release)
    order = sorted(range(len(local)), key=lambda i: (local[i]["disc"], local[i]["track"] or 999, str(local[i]["path"])))
    mb_order = sorted(range(len(mb)), key=lambda j: (mb[j]["disc"], mb[j]["pos"]))
    return dict(zip(order, mb_order))


def find_candidates(mb, local, album_dir, acoustid_key=None, runner=subprocess.run, fetch=None):
    """-> list of (score, release, pairs) best first (full release data, so tracks are known)."""
    ids, seen = [], set()

    def add(rid):
        if rid not in seen:
            seen.add(rid)
            ids.append(rid)

    ids_in_tags = {t["mb_album"] for t in local if t["mb_album"]}
    if len(ids_in_tags) == 1:
        add(next(iter(ids_in_tags)))

    artist = Counter_most([t["albumartist"] or t["artist"] for t in local]) or Path(album_dir).parent.name
    album = Counter_most([t["album"] for t in local])
    scored = []

    def evaluate(limit):
        for rid in ids[:limit]:
            try:
                rel = mb.release(rid)
            except Exception as e:
                log(f"  couldn't fetch release {rid}: {e}")
                continue
            if not any(rid == r["id"] for _, r, _ in scored):
                s, pairs = score_release(local, rel)
                scored.append((s, rel, pairs))

    evaluate(1)
    if scored and scored[0][0] >= ACCEPT:
        return scored
    if album:
        for query in (f'release:"{lucene(album)}" AND artist:"{lucene(artist)}"' if artist else None,
                      f'release:"{lucene(album)}"'):
            if not query:
                continue
            for stub in mb.search(query):
                add(stub["id"])
            evaluate(6)
            if scored and max(s for s, _, _ in scored) >= ACCEPT:
                break
    if acoustid_key and (not scored or max(s for s, _, _ in scored) < ACCEPT):
        votes = acoustid_releases([t["path"] for t in local], acoustid_key, runner, fetch)
        for rid in list(votes)[:4]:
            add(rid)
        evaluate(10)
        # Two or more files fingerprinted to the same release, and it has as many tracks as we do:
        # the audio says this is the album even if the tags are junk, so pair by track order
        for k, (s, rel, pairs) in enumerate(scored):
            if votes.get(rel["id"], 0) >= 2 and len(flatten(rel)) == len(local) and s < 0.9:
                scored[k] = (0.9, rel, positional_pairs(local, rel))
    scored.sort(key=lambda x: -x[0])
    return scored


# ==========================================================================
# choosing, with the AI as a tiebreaker
# ==========================================================================

AI_SYSTEM = (
    "You match a local music album to MusicBrainz releases. Decide which candidate is the SAME "
    "album as the local one, judging by the track titles and counts. Editions with extra bonus "
    "tracks or different track counts are different candidates: choose the one whose track list "
    "fits the local files best. If none really fits, answer -1. Output JSON only: "
    '{"choice": <candidate number or -1>, "reason": "<one short sentence>"}'
)
AI_SCHEMA = {"type": "object", "properties": {"choice": {"type": "integer"}, "reason": {"type": "string"}},
             "required": ["choice", "reason"]}


def describe_for_ai(local, candidates):
    lines = ["LOCAL ALBUM", f"artist: {Counter_most([t['albumartist'] or t['artist'] for t in local])}",
             f"album: {Counter_most([t['album'] for t in local])}", f"year: {Counter_most([t['year'] for t in local])}",
             f"{len(local)} tracks:"]
    lines += [f"  {t['disc']}-{t['track']}. {t['title']}" for t in sorted(local, key=lambda t: (t["disc"], t["track"]))[:40]]
    for n, (score, rel, _) in enumerate(candidates):
        mb = flatten(rel)
        lines += ["", f"CANDIDATE {n}: {rel.get('title')} by {credit_string(rel.get('artist-credit'))}, "
                      f"{rel.get('date', '?')}, {rel.get('country', '?')}, {rel.get('status', '?')}, {len(mb)} tracks "
                      f"(match score {score:.2f})"]
        lines += [f"  {t['disc']}-{t['pos']}. {t['title']}" for t in mb[:40]]
    return "\n".join(lines)


def choose(local, scored, use_ai=True, ask=None):
    """-> (release, pairs, score, how) or (None, None, 0, why). `how` says what decided it."""
    if not scored or scored[0][0] < REVIEW_MIN:
        return None, None, 0.0, "no MusicBrainz release looks like this album"
    best = scored[0]
    runner_up = scored[1][0] if len(scored) > 1 else 0.0
    if best[0] >= ACCEPT and best[0] - runner_up >= MARGIN:
        return best[1], best[2], best[0], "clear match"
    close = [c for c in scored[:4] if c[0] >= REVIEW_MIN]
    if use_ai and (len(close) > 1 or best[0] < ACCEPT):
        try:
            if ask is None:
                import ai_local
                ask = ai_local.ask_json
            answer = ask(AI_SYSTEM, describe_for_ai(local, close), AI_SCHEMA)
            pick = int(answer.get("choice", -1))
            if 0 <= pick < len(close) and close[pick][0] >= AI_MIN:
                c = close[pick]
                return c[1], c[2], c[0], f"picked by the local AI ({answer.get('reason', '')[:80]})"
            return None, None, 0.0, "the local AI found no candidate that fits"
        except Exception as e:                    # no Ollama, bad reply: a person decides instead
            return None, None, 0.0, f"close call, and the AI could not decide ({str(e)[:60]})"
    if best[0] >= ACCEPT:                         # strong, but a near-identical runner-up and no AI
        return None, None, 0.0, "two editions match equally well"
    return None, None, 0.0, "not sure enough"


# ==========================================================================
# writing tags (with an undo record)
# ==========================================================================

def wanted_tags(local_track, mb_track, release, album_credit):
    rg = release.get("release-group") or {}
    year = (release.get("date") or rg.get("first-release-date") or "")[:4]
    want = {
        "title": mb_track["title"],
        "artist": credit_string(mb_track["credit"]),
        "album": release.get("title", ""),
        "tracknumber": str(mb_track["pos"]),
        "discnumber": str(mb_track["disc"]),
        "musicbrainz_albumid": release.get("id", ""),
        "musicbrainz_releasegroupid": rg.get("id", ""),
        "musicbrainz_trackid": mb_track.get("recording_id") or "",
        "musicbrainz_releasetrackid": mb_track.get("track_id") or "",
        "musicbrainz_artistid": ";".join(c["artist"]["id"] for c in mb_track["credit"] if c.get("artist", {}).get("id")),
        "musicbrainz_albumartistid": ";".join(c["artist"]["id"] for c in album_credit if c.get("artist", {}).get("id")),
    }
    # only filled in when missing or not a plain year: changing them would move albums in Lidarr
    if year and not re.fullmatch(r"\d{4}", local_track["date"] or ""):
        want["date"] = year
    if not local_track["albumartist"]:
        want["albumartist"] = credit_string(album_credit)
    return {k: v for k, v in want.items() if v}


def apply_release(local, release, pairs, dry=False, undo_name=None):
    """Write the release's data into the paired files. -> number of tag values changed."""
    import mutagen
    mb = flatten(release)
    album_credit = release.get("artist-credit") or []
    changes, undo, n_total = [], [], 0
    is_flac_cache = {}
    for i, j in pairs.items():
        lt, mt = local[i], mb[j]
        want = wanted_tags(lt, mt, release, album_credit)
        try:
            audio = mutagen.File(lt["path"], easy=True)
        except Exception:
            continue
        if audio is None:
            continue
        changed = {}
        for tag, value in want.items():
            old = (audio.get(tag) or [""])[0]
            if old == value:
                continue
            changed[tag] = (old, value)
        # totals, only for FLAC/Vorbis where the key is a plain tag
        if lt["path"].suffix.lower() in (".flac", ".ogg", ".opus"):
            for tag, value in (("tracktotal", str(mt["disc_tracks"])), ("disctotal", str(mt["disc_total"]))):
                old = (audio.get(tag) or [""])[0]
                if old != value:
                    changed[tag] = (old, value)
        if not changed:
            continue
        n_total += len(changed)
        for tag, (old, new) in changed.items():
            undo.append({"file": str(lt["path"]), "tag": tag, "old": old, "new": new})
        if dry:
            continue
        for tag, (_old, new) in changed.items():
            try:
                audio[tag] = [new]
            except Exception as e:                 # an easy-ID3 key that doesn't exist: skip it, keep the rest
                log(f"  couldn't set {tag} on {lt['path'].name}: {e}")
        audio.save()
    if undo and not dry:
        UNDO_DIR.mkdir(parents=True, exist_ok=True)
        name = undo_name or time.strftime("%Y%m%d-%H%M%S") + "-" + hashlib.sha1(str(local[0]['path'].parent).encode()).hexdigest()[:6]
        (UNDO_DIR / f"{name}.json").write_text(json.dumps(undo, indent=1))
    return n_total, undo


def undo(file):
    import mutagen
    records = json.loads(Path(file).read_text())
    for r in records:
        audio = mutagen.File(r["file"], easy=True)
        if audio is None:
            continue
        if r["old"]:
            audio[r["tag"]] = [r["old"]]
        elif r["tag"] in audio:
            del audio[r["tag"]]
        audio.save()
    print(f"Restored {len(records)} tag value(s).")


# ==========================================================================
# the safe clean-ups for albums MusicBrainz doesn't know
# ==========================================================================

def tidy_unmatched(local, dry=False):
    """Only changes nobody could argue with: a full date -> the year, '(album version)' and
    ' - Single' dropped (the same rules fix_tags used to ask about one by one)."""
    import mutagen
    n = 0
    for t in local:
        audio = mutagen.File(t["path"], easy=True)
        if audio is None:
            continue
        edits = {}
        date = (audio.get("date") or [""])[0]
        if len(date) > 4 and re.match(r"\d{4}", date):
            edits["date"] = date[:4]
        title = (audio.get("title") or [""])[0]
        new_title = re.sub(r"\s*\(album version\)", "", title, flags=re.I).strip()
        if new_title != title:
            edits["title"] = new_title
        album = (audio.get("album") or [""])[0]
        if album.endswith(" - Single"):
            edits["album"] = album[:-len(" - Single")]
        if edits and not dry:
            for k, v in edits.items():
                audio[k] = [v]
            audio.save()
        n += len(edits)
    return n


# ==========================================================================
# one album, start to finish
# ==========================================================================

def queue_review(album_dir, why, scored, local):
    """Put the album on the music-fix list with its best candidates."""
    REVIEW_DIR.mkdir(parents=True, exist_ok=True)
    key = hashlib.sha1(str(album_dir).encode()).hexdigest()[:12]
    cands = [{"score": round(s, 3), "id": r["id"], "title": r.get("title"), "artist": credit_string(r.get("artist-credit")),
              "date": r.get("date", ""), "tracks": len(flatten(r)), "country": r.get("country", "")} for s, r, _ in scored[:4] if s >= REVIEW_MIN]
    (REVIEW_DIR / f"{key}.json").write_text(json.dumps({"album_dir": str(album_dir), "why": why, "candidates": cands}, indent=1))
    ATTENTION.parent.mkdir(parents=True, exist_ok=True)
    with open(ATTENTION, "a") as f:
        f.write(f"tag_review\t{album_dir}\t{why}\n")


def process_album(album_dir, mb=None, dry=False, use_ai=None, queue=True, acoustid_key=None, ask=None, runner=subprocess.run, fetch=None):
    """-> one of 'applied', 'unchanged', 'review', 'unmatched', 'empty'."""
    album_dir = Path(album_dir)
    local = read_album(album_dir)
    if not local:
        return "empty"
    use_ai = (os.environ.get("MB_USE_AI", "1") != "0") if use_ai is None else use_ai
    mb = mb or MusicBrainz()
    acoustid_key = acoustid_key if acoustid_key is not None else os.environ.get("ACOUSTID_API_KEY", "")
    label = f"{album_dir.parent.name} / {album_dir.name}"
    scored = find_candidates(mb, local, album_dir, acoustid_key, runner, fetch)
    release, pairs, score, how = choose(local, scored, use_ai, ask)
    if release is None:
        n = tidy_unmatched(local, dry)
        log(f"{label}: {how}" + (f"; tidied {n} value(s)" if n else ""))
        if scored and scored[0][0] >= REVIEW_MIN:
            if queue and not dry:
                queue_review(album_dir, how, scored, local)
            return "review"
        return "unmatched"
    n, _ = apply_release(local, release, pairs, dry)
    log(f"{label}: {how}, {score:.0%} '{release.get('title')}' ({release.get('date', '?')}) - "
        + (f"{'would change' if dry else 'changed'} {n} tag value(s)" if n else "tags already right"))
    return "applied" if n else "unchanged"


def apply_chosen(album_dir, release_id, mb=None):
    """A person picked this release in music-fix: apply it. -> number of tag values changed."""
    local = read_album(album_dir)
    mb = mb or MusicBrainz()
    release = mb.release(release_id)
    score, pairs = score_release(local, release)
    if len(pairs) < len(local) and len(flatten(release)) == len(local):
        pairs = positional_pairs(local, release)       # the titles disagree, the order is all we have
    n, _ = apply_release(local, release, pairs)
    return n


def album_dirs(root):
    """Artist/Album folders under the library root."""
    root = Path(root)
    for artist in sorted(d for d in root.iterdir() if d.is_dir() and not d.name.startswith(".")):
        for album in sorted(d for d in artist.iterdir() if d.is_dir() and not d.name.startswith(".")):
            if any(p.suffix.lower() in AUDIO_EXT for p in album.rglob("*")):
                yield album


def sweep(root, dry, again):
    done = {}
    try:
        done = json.loads(DONE_FILE.read_text())
    except (OSError, ValueError):
        pass
    mb = MusicBrainz()
    counts = {}
    for n, album in enumerate(album_dirs(root), 1):
        if str(album) in done and not again:
            continue
        try:
            result = process_album(album, mb, dry)
        except KeyboardInterrupt:
            break
        except Exception as e:
            log(f"{album}: failed: {e}")
            continue
        counts[result] = counts.get(result, 0) + 1
        if not dry:
            done[str(album)] = {"result": result, "ts": int(time.time())}
            if n % 10 == 0:
                DONE_FILE.parent.mkdir(parents=True, exist_ok=True)
                DONE_FILE.write_text(json.dumps(done))
    if not dry:
        DONE_FILE.parent.mkdir(parents=True, exist_ok=True)
        DONE_FILE.write_text(json.dumps(done))
    log("Finished: " + ", ".join(f"{k} {v}" for k, v in sorted(counts.items())))


def main(argv):
    os.umask(0o002)   # what this writes in the shared state folder stays writable for the group
    dry = "--dry-run" in argv
    if "--undo" in argv:
        return undo(argv[argv.index("--undo") + 1])
    if "--sweep" in argv:
        return sweep(argv[argv.index("--sweep") + 1], dry, "--again" in argv)
    dirs = [a for a in argv if not a.startswith("--")]
    if not dirs:
        print(__doc__)
        return 1
    mb = MusicBrainz()
    for d in dirs:
        process_album(d, mb, dry)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

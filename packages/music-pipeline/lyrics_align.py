#!/usr/bin/env python3
"""lyrics_align: give plain (untimed) lyrics a timestamp on EVERY LINE by listening to the song.

Whisper hears the track and gives every word it recognises a time. The lyrics you already have
are then matched against what it heard, word for word in order (so a chorus sung four times is
matched four times, in the right places), and each lyric line gets the time of its first matched
word. The result is ordinary line-level LRC ("[01:23.45]line"), not word-by-word.
Whisper's own wording is never used for the text: it only supplies the clock, so a mis-heard word
cannot end up in your lyrics. Lines Whisper missed get a time interpolated between their
neighbours.

It refuses to write anything when too little matched (instrumental stretches are fine, a song
Whisper could not follow is not): the file is left as it was and the reason is remembered, so
it only shows up in music-fix as "needs timing by hand".

    lyrics_align.py FILE.flac...            align these (writes the tags)
    lyrics_align.py --print FILE.flac       show the result, write nothing
    lyrics_align.py --queue                 every unsynced_plain item in needs_attention.tsv
    lyrics_align.py --sweep ROOT            every FLAC under ROOT that has plain lyrics
    lyrics_align.py --transcribe FILE       rough draft lyrics from the audio alone (no reference text)
Tags written: lyrics (the LRC), unsyncedlyrics (the plain original, kept), lyrics_aligned,
lyrics_align_coverage.
Environment: WHISPER_MODEL (default small; medium is better and about 3x slower on a CPU),
WHISPER_CACHE (where the model is downloaded to), MUSIC_PIPELINE_STATE.
"""
import hashlib
import json
import os
import re
import statistics
import sys
import time
import unicodedata
from pathlib import Path

STATE = Path(os.environ.get("MUSIC_PIPELINE_STATE", Path.home() / ".music_pipeline" / "lidarr"))
ATTENTION = STATE / "needs_attention.tsv"
FAILED = STATE / "align_failed.json"

MIN_COVERAGE = 0.45        # share of lyric words that must be found in what Whisper heard
MIN_ANCHORED = 0.60        # share of lines that must have at least one matched word

CJK = r"\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af\u0e00-\u0e7f"       # scripts written without spaces: one token per character
TOKEN = re.compile(rf"[{CJK}]|(?:(?![{CJK}])[^\W_])+")
TS = re.compile(r"\[(\d+):(\d+(?:\.\d+)?)\]")
SECTION = re.compile(r"^\s*[\[(]\s*(?:chorus|verse|bridge|intro|outro|hook|pre-chorus|interlude|instrumental|refrain)[^\])]*[\])]\s*$", re.I)


def log(msg=""):
    print(f"{time.strftime('%Y-%m-%d %H:%M:%S')}  {msg}", flush=True)


# ==========================================================================
# text -> comparable tokens
# ==========================================================================

def tokens(text):
    out = []
    for ch_run in TOKEN.findall(text.replace("'", "").replace("\u2019", "")):
        if re.match(rf"[{CJK}]", ch_run):
            out.append(ch_run)
        else:
            d = unicodedata.normalize("NFKD", ch_run)
            out.append("".join(c for c in d if not unicodedata.combining(c)).casefold())
    return out


def is_synced(text):
    return len(TS.findall(text or "")) >= 3


def plain_lines(lyrics):
    """The singable lines: timestamps, blank lines and [Chorus]-style headers removed."""
    lines = []
    for raw in (lyrics or "").splitlines():
        text = TS.sub("", raw).strip()
        if not text or SECTION.match(text) or not tokens(text):
            continue
        lines.append(text)
    return lines


# ==========================================================================
# the alignment
# ==========================================================================

def _near(a, b):
    if len(a) < 4 or len(b) < 4 or abs(len(a) - len(b)) > 2 or a[0] != b[0]:
        return False
    import difflib
    return difflib.SequenceMatcher(None, a, b).ratio() >= 0.75


def match_tokens(lyr, heard):
    """Order-preserving best pairing of lyric tokens with heard tokens.
    -> list of (lyric index, heard index). Extra heard words (ad-libs) are cheap to skip,
    lyric words that were not heard cost a little more, so repeats line up in the right places."""
    n, m = len(lyr), len(heard)
    GAP_LYR, GAP_HEARD, EXACT, NEAR, MISS = -1.0, -0.3, 3.0, 1.5, -2.0
    prev = [0.0] * (m + 1)                       # free to skip leading heard words
    back = [bytearray(m + 1) for _ in range(n + 1)]
    for j in range(1, m + 1):
        back[0][j] = 2
    for i in range(1, n + 1):
        cur = [prev[0] + GAP_LYR] + [0.0] * m
        back[i][0] = 1
        li = lyr[i - 1]
        for j in range(1, m + 1):
            hj = heard[j - 1]
            s = EXACT if li == hj else NEAR if _near(li, hj) else MISS
            diag, up, left = prev[j - 1] + s, prev[j] + GAP_LYR, cur[j - 1] + GAP_HEARD
            best = max(diag, up, left)
            cur[j] = best
            back[i][j] = 0 if best == diag else 1 if best == up else 2
        prev = cur
    j = max(range(m + 1), key=lambda k: prev[k])  # free to leave trailing heard words
    i, pairs = n, []
    while i > 0 and j > 0:
        move = back[i][j]
        if move == 0:
            if lyr[i - 1] == heard[j - 1] or _near(lyr[i - 1], heard[j - 1]):
                pairs.append((i - 1, j - 1))
            i, j = i - 1, j - 1
        elif move == 1:
            i -= 1
        else:
            j -= 1
    return pairs[::-1]


def heard_tokens(words):
    """[(word, start, end)] -> parallel lists of tokens, start times, durations
    (a word that holds several tokens, e.g. Japanese, shares its time between them)."""
    toks, starts, durs = [], [], []
    for w, s, e in words:
        parts = tokens(w)
        if not parts:
            continue
        step = max(e - s, 0.05) / len(parts)
        for k, p in enumerate(parts):
            toks.append(p)
            starts.append(s + k * step)
            durs.append(step)
    return toks, starts, durs


def align(lines, words, duration=0.0):
    """-> dict(starts=[seconds per line], coverage, anchored, matched_tokens, total_tokens)."""
    line_tokens = [tokens(t) for t in lines]
    flat = [t for lt in line_tokens for t in lt]
    owner = [i for i, lt in enumerate(line_tokens) for _ in lt]
    offset = [k for lt in line_tokens for k in range(len(lt))]
    heard, h_start, h_dur = heard_tokens(words)
    if not flat or not heard:
        return {"starts": [], "coverage": 0.0, "anchored": 0.0, "matched_tokens": 0, "total_tokens": len(flat)}
    pairs = match_tokens(flat, heard)
    typical = statistics.median(h_dur) if h_dur else 0.35

    first = {}                                   # line -> (start time estimated from its first matched word)
    for li, hj in pairs:
        line = owner[li]
        if line not in first:
            first[line] = max(0.0, h_start[hj] - offset[li] * typical)
    n = len(lines)
    starts = [first.get(i) for i in range(n)]
    anchored = sum(1 for s in starts if s is not None)
    weights = [max(len(lt), 1) for lt in line_tokens]
    end_time = duration or (max(h_start) + typical)

    # fill the gaps between anchored lines in proportion to how many words each line has
    known = [i for i, s in enumerate(starts) if s is not None]
    if known:
        for i in range(0, known[0]):                              # before the first anchor
            span = sum(weights[:known[0]])
            starts[i] = starts[known[0]] * sum(weights[:i]) / span if span else 0.0
        for a, b in zip(known, known[1:]):
            span = sum(weights[a:b])
            for i in range(a + 1, b):
                starts[i] = starts[a] + (starts[b] - starts[a]) * sum(weights[a:i]) / span
        tail = known[-1]
        room = max(end_time - starts[tail], 0.0)
        span = sum(weights[tail:])
        for i in range(tail + 1, n):
            starts[i] = starts[tail] + min(room, span * typical * 1.4) * sum(weights[tail:i]) / span
    # never run backwards
    for i in range(1, n):
        if starts[i] is None or starts[i] < starts[i - 1]:
            starts[i] = (starts[i - 1] if starts[i - 1] is not None else 0.0) + 0.01
    return {"starts": starts, "coverage": len(pairs) / len(flat), "anchored": anchored / n,
            "matched_tokens": len(pairs), "total_tokens": len(flat)}


def accept(result, min_cov=MIN_COVERAGE, min_anchored=MIN_ANCHORED):
    return bool(result["starts"]) and result["coverage"] >= min_cov and result["anchored"] >= min_anchored


def to_lrc(lines, starts):
    out = []
    for text, t in zip(lines, starts):
        cs = int(round(max(t, 0.0) * 100))
        out.append(f"[{cs // 6000:02d}:{(cs % 6000) / 100:05.2f}]{text}")
    return "\n".join(out)


# ==========================================================================
# Whisper
# ==========================================================================

class Whisper:
    """faster-whisper on the CPU, loaded once and reused for every file."""

    def __init__(self, model=None, cache=None):
        self.name = model or os.environ.get("WHISPER_MODEL", "small")
        self.cache = cache or os.environ.get("WHISPER_CACHE")
        self._model = None

    def _load(self):
        if self._model is None:
            from faster_whisper import WhisperModel
            log(f"loading Whisper '{self.name}' (the first time this downloads the model)")
            self._model = WhisperModel(self.name, device="cpu", compute_type="int8", download_root=self.cache)
        return self._model

    def listen(self, path, prompt=None):
        """-> (words [(text, start, end)], segments [(start, text)], duration, language)"""
        segments, info = self._load().transcribe(
            str(path), word_timestamps=True, beam_size=5, temperature=0.0,
            condition_on_previous_text=False, vad_filter=False, initial_prompt=prompt)
        words, segs = [], []
        for seg in segments:
            segs.append((seg.start, seg.text.strip()))
            for w in seg.words or []:
                words.append((w.word, w.start, w.end))
        return words, segs, info.duration, info.language


# ==========================================================================
# files
# ==========================================================================

def _remembered():
    try:
        return json.loads(FAILED.read_text())
    except (OSError, ValueError):
        return {}


def _remember(path, lyrics, why):
    data = _remembered()
    data[str(path)] = {"hash": hashlib.sha1(lyrics.encode()).hexdigest(), "why": why, "ts": int(time.time())}
    FAILED.parent.mkdir(parents=True, exist_ok=True)
    FAILED.write_text(json.dumps(data, indent=1))
    try:
        os.chmod(FAILED, 0o664)
    except OSError:
        pass


def failure_for(path, lyrics):
    """The reason a previous attempt failed on exactly this lyrics text, else None."""
    rec = _remembered().get(str(path))
    if rec and rec["hash"] == hashlib.sha1((lyrics or "").encode()).hexdigest():
        return rec["why"]
    return None


def align_file(path, whisper, write=True):
    """-> (status, message[, lrc]). status: synced | already_synced | no_lyrics | too_short | failed"""
    from mutagen.flac import FLAC
    audio = FLAC(path)
    lyrics = audio.get("lyrics", [""])[0]
    if not lyrics.strip():
        return "no_lyrics", "no lyrics to time"
    if is_synced(lyrics):
        return "already_synced", "already time-synced"
    lines = plain_lines(lyrics)
    if len(lines) < 4:
        return "too_short", f"only {len(lines)} lyric line(s)"
    prompt = " ".join(lines[:4])[:200]
    words, _segs, duration, lang = whisper.listen(path, prompt)
    res = align(lines, words, duration)
    summary = f"{res['coverage']:.0%} of the words matched, {res['anchored']:.0%} of the lines anchored (language {lang})"
    if not accept(res):
        why = f"Whisper could only follow part of it ({summary})"
        if write:
            _remember(path, lyrics, why)
        return "failed", why
    lrc = to_lrc(lines, res["starts"])
    if write:
        audio = FLAC(path)                                       # re-read: the file may have changed meanwhile
        if "unsyncedlyrics" not in audio:
            audio["unsyncedlyrics"] = [lyrics]
        audio["lyrics"] = [lrc]
        audio["lyrics_aligned"] = [f"whisper-{whisper.name}"]
        audio["lyrics_align_coverage"] = [f"{res['coverage']:.2f}"]
        audio.save()
        flag_translation(path)
    return "synced", summary, lrc


def flag_translation(path):
    """Timed lyrics are what translation needs: if this song has non-English lines, put a
    'translate' question on the music-fix list."""
    try:
        import translate_lyrics
        if translate_lyrics.file_needs_translation(str(path)):
            ATTENTION.parent.mkdir(parents=True, exist_ok=True)
            with open(ATTENTION, "a") as f:
                f.write(f"translate\t{path}\thas non-English lyric lines\n")
    except Exception as e:
        log(f"  translation check failed: {e}")


def transcribe_draft(path, whisper):
    """Rough lyrics straight from the audio, one timed line per Whisper segment. A DRAFT: tagged
    as machine-made so it is never mistaken for real lyrics. Returns (status, message)."""
    from mutagen.flac import FLAC
    _words, segs, _dur, lang = whisper.listen(path)
    segs = [(s, t) for s, t in segs if t]
    if len(segs) < 4:
        return "failed", "Whisper heard fewer than 4 lines"
    lrc = to_lrc([t for _, t in segs], [s for s, _ in segs])
    audio = FLAC(path)
    audio["lyrics"] = [lrc]
    audio["lyrics_aligned"] = [f"whisper-{whisper.name}-transcription"]
    audio.save()
    return "synced", f"{len(segs)} lines transcribed (language {lang}); check them, this is a rough draft"


def attention_paths():
    paths = []
    if ATTENTION.exists():
        for line in ATTENTION.read_text(errors="replace").splitlines():
            p = line.split("\t")
            if len(p) >= 2 and p[0] == "unsynced_plain" and p[1] not in paths:
                paths.append(p[1])
    return paths


def run_many(paths, whisper, write=True):
    counts = {}
    for n, p in enumerate(paths, 1):
        try:
            if not os.path.exists(p):
                continue
            from mutagen.flac import FLAC
            lyrics = FLAC(p).get("lyrics", [""])[0]
            earlier = failure_for(p, lyrics)
            if earlier and write:
                counts["skipped (failed before)"] = counts.get("skipped (failed before)", 0) + 1
                continue
            t0 = time.time()
            status, msg, *_ = align_file(p, whisper, write)
            log(f"[{n}/{len(paths)}] {Path(p).name}: {status} - {msg} ({time.time() - t0:.0f}s)")
            counts[status] = counts.get(status, 0) + 1
        except KeyboardInterrupt:
            break
        except Exception as e:
            log(f"[{n}/{len(paths)}] {p}: error - {e}")
            counts["error"] = counts.get("error", 0) + 1
    log("Finished: " + ", ".join(f"{k} {v}" for k, v in sorted(counts.items())))


def sweep_paths(root):
    from mutagen.flac import FLAC
    for p in sorted(Path(root).rglob("*.flac")):
        try:
            lyr = FLAC(p).get("lyrics", [""])[0]
        except Exception:
            continue
        if lyr.strip() and not is_synced(lyr):
            yield str(p)


def main(argv):
    os.umask(0o002)   # what this writes in the shared state folder stays writable for the group
    if not argv:
        print(__doc__)
        return 1
    whisper = Whisper()
    if "--queue" in argv:
        return run_many(attention_paths(), whisper)
    if "--sweep" in argv:
        return run_many(list(sweep_paths(argv[argv.index("--sweep") + 1])), whisper)
    if "--transcribe" in argv:
        print(transcribe_draft(argv[argv.index("--transcribe") + 1], whisper))
        return 0
    files = [a for a in argv if not a.startswith("--")]
    if "--print" in argv:
        status, msg, *lrc = align_file(files[0], whisper, write=False)
        print(status, "-", msg)
        if lrc:
            print(lrc[0])
        return 0
    return run_many(files, whisper)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

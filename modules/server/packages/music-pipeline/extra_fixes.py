#!/usr/bin/env python3
"""extra_fixes: the stages of the standalone music_pipeline that need a person's decision,
without the prompts. Same idea as the prompt-free half of translate_lyrics.py: this module
only knows how to FIND a problem and how to FIX it; the Lidarr hook lists what it finds in
needs_attention.tsv and music-fix asks yes/no.

  censored      remove_asterixs_from_lyrics.py   "f***ing" in the lyrics -> the word it hides
  tag_spelling  tag_normaliser.py                one album with two spellings of its album
                                                 artist / album / genre / year
  hires         downsize_music.py                FLACs above 16-bit / 44.1 kHz

What is deliberately NOT here, because the server pipeline already does it better or it
needs nothing from you: capitalisation_fixer / musicbrainz_id_finder (mb_autotag does both
from MusicBrainz), lossless_checker (flac_check + soularr_gate), image_fixer
(lidarr_images), fix_tags (mb_autotag; files are never renamed behind Lidarr's back),
soulseek_gather_downloads / change_to_flac / final_check (Lidarr imports, and keeps
MP3 fallbacks on purpose).
"""
import hashlib
import os
import re
import shutil
import subprocess
import sys
from collections import Counter
from pathlib import Path

from mutagen.flac import FLAC

CENSOR_DECLINED_TAG = "lyrics_censor_declined_hash"
TAG_SPELLING_TAGS = ("albumartist", "album", "genre", "date")
TARGET_BITS = 16
TARGET_RATE = 44100


def _lyrics_hash(text):
    return hashlib.sha1(text.encode("utf-8", "replace")).hexdigest()[:16]


# ==========================================================================
# censored words in lyrics
# ==========================================================================

# Copied from remove_asterixs_from_lyrics.py, same order (first match wins, longest first).
# Nothing here is applied without you saying yes to the lines shown on the screen.
CENSOR_FIXES = {
    "*************": "motherfuckers", "************": "motherfucker",
    "m********e": "masterbate", "m*******a": "marijuana", "********": "bullshit",
    "b******t": "bullshit", "*******": "fucking", "******'": "fuckin'", "****in'": "fuckin'",
    "****ing": "fucking", "f***ing": "fucking", "coc*ine": "cocaine", "c*****e": "cocaine",
    "a*****e": "asshole", "a**hole": "asshole", "****ed": "fucked", "******": "fucked",
    "*****y": "bitchy", "n***er": "nigger", "h****n": "heroin", "h***n": "heroin",
    "*****": "bitch", "b***h": "bitch", "b**th": "bitch", "b**ch": "bitch", "b*tch": "bitch",
    "B***h": "Bitch", "B**ch": "Bitch", "B*tch": "Bitch", "p***s": "penis", "w***e": "whore",
    "n***a": "nigga", "n**ga": "nigga", "p***y": "pussy", "p**sy": "pussy", "P**sy": "Pussy",
    "P*ssy": "Pussy", "p*ssy": "pussy", "h***a": "hella", "s***t": "shit", "f*ck": "fuck",
    "f***": "fuck", "f**k": "fuck", "F**k": "Fuck", "F**K": "FUCK", "s**t": "shit",
    "sh*t": "shit", "Sh*t": "Shit", "S**t": "Shit", "S**T": "SHIT", "h**l": "hell",
    "d**k": "dick", "D**n": "Damn", "d**n": "damn", "d*mn": "damn", "d*pe": "dope",
    "d**e": "dope", "D**e": "Dope", "D**E": "DOPE", "d**g": "drug", "dr*g": "drug",
    "c**k": "cock", "c*ck": "cock", "p**n": "porn", "p*rn": "porn", "a***": "arse",
    "H*p*": "Hump", "h**s": "hoes", "h*e": "hoe", "s*x": "sex", "a**": "ass", "A**": "Ass",
    "a*s": "ass",
}


def censor_proposals(lyrics):
    """-> [(line number from 1, old line, new line)] for lines the table above can fill in."""
    out = []
    for i, line in enumerate((lyrics or "").replace("\r", "").split("\n")):
        if "*" not in line:
            continue
        new = line
        for pattern, word in CENSOR_FIXES.items():
            new = new.replace(pattern, word)
        if new != line:
            out.append((i + 1, line, new))
    return out


def file_has_censored(path):
    """True if the lyrics have censored words the table knows, and you haven't said no to
    exactly this text before."""
    try:
        audio = FLAC(path)
    except Exception:
        return False
    lyrics = audio.get("lyrics", [""])[0]
    if "*" not in lyrics or audio.get(CENSOR_DECLINED_TAG, [""])[0] == _lyrics_hash(lyrics):
        return False
    return bool(censor_proposals(lyrics))


def censor_preview(path, limit=6):
    """-> list of 'old  ->  new' strings for the screen, and how many more there are."""
    props = censor_proposals(FLAC(path).get("lyrics", [""])[0])
    lines = [f"{old.strip()}   =>   {new.strip()}" for _n, old, new in props[:limit]]
    return lines, max(0, len(props) - limit)


def fix_censored(path):
    """Apply every proposal. -> (ok, message)"""
    audio = FLAC(path)
    lyrics = audio.get("lyrics", [""])[0].replace("\r", "")
    props = censor_proposals(lyrics)
    if not props:
        return False, "nothing the table knows how to fill in"
    lines = lyrics.split("\n")
    for n, _old, new in props:
        lines[n - 1] = new
    audio["lyrics"] = ["\n".join(lines)]
    audio.save()
    left = sum(1 for l in lines if re.search(r"\*{2,}|\w\*\w", l))   # "*laughs*" is not a censored word
    msg = f"{len(props)} line(s) fixed"
    if left:
        msg += f"; {left} line(s) still have a * the table can't guess (edit those by hand)"
    return True, msg


def decline_censored(path):
    """'No': remembered on the file against this exact lyrics text, like translate's 'No'."""
    audio = FLAC(path)
    audio[CENSOR_DECLINED_TAG] = [_lyrics_hash(audio.get("lyrics", [""])[0])]
    audio.save()


# ==========================================================================
# one album, two spellings of the same tag
# ==========================================================================

_DISC_SUFFIX = re.compile(r"\s*[\(\[]?\s*(disc|disk|cd)\s*\d+\s*[\)\]]?\s*$", re.I)


def _same_thing(tag, value):
    """What counts as 'the same value' when deciding if an album is inconsistent."""
    v = value.strip()
    if tag == "date":
        return v[:4]                       # 2019 and 2019-05-03 agree; 2019 and 2020 don't
    if tag == "album":
        return _DISC_SUFFIX.sub("", v)     # "X (Disc 1)" / "X (Disc 2)" is a normal multi-disc album
    return v


def album_flacs(album_dir):
    return sorted(p for p in Path(album_dir).rglob("*.flac") if p.is_file())


def spelling_variants(album_dir, tag):
    """-> [(value, how many files)], most common first; [] when the album is consistent."""
    counts = Counter()
    for p in album_flacs(album_dir):
        try:
            v = (FLAC(p).get(tag, [""])[0] or "").strip()
        except Exception:
            continue
        if v:                              # a missing tag is a different problem (mb-autotag fills it)
            counts[v] += 1
    if len({_same_thing(tag, v) for v in counts}) < 2:
        return []
    return counts.most_common()


def split_spelling_target(target):
    """'/music/A/B::album' -> ('/music/A/B', 'album')"""
    for tag in TAG_SPELLING_TAGS:
        if target.endswith("::" + tag):
            return target[: -(len(tag) + 2)], tag
    return target, ""


def set_spelling(album_dir, tag, value):
    """Write `value` as `tag` on every FLAC of the album that has anything else. -> files changed"""
    changed = 0
    for p in album_flacs(album_dir):
        audio = FLAC(p)
        if (audio.get(tag, [""])[0] or "").strip() == value:
            continue
        audio[tag] = [value]
        audio.save()
        changed += 1
    return changed


# ==========================================================================
# hi-res FLACs
# ==========================================================================

def hires_files(album_dir):
    """-> [(path, bits, sample rate)] for FLACs above 16-bit / 44.1 kHz."""
    out = []
    for p in album_flacs(album_dir):
        try:
            info = FLAC(p).info
        except Exception:
            continue
        if info.bits_per_sample > TARGET_BITS or info.sample_rate > TARGET_RATE:
            out.append((p, info.bits_per_sample, info.sample_rate))
    return out


def _downsize_one(path):
    """ffmpeg to a temp file next to the original, check it, then swap it in. -> (ok, message)"""
    path = Path(path)
    tmp = path.with_name(path.stem + ".downsize-tmp.flac")
    try:
        before = FLAC(path).info
        run = subprocess.run(
            ["ffmpeg", "-nostdin", "-y", "-v", "error", "-i", str(path),
             "-ar", str(TARGET_RATE), "-sample_fmt", "s16",
             "-map_metadata", "0", "-map", "0", "-c:a", "flac", "-c:v", "copy",
             "-compression_level", "8", str(tmp)],
            capture_output=True, text=True)
        if run.returncode != 0:
            return False, (run.stderr.strip().splitlines() or ["ffmpeg failed"])[-1]
        after = FLAC(tmp).info
        if after.bits_per_sample != TARGET_BITS or after.sample_rate > TARGET_RATE:
            return False, "the converted file is not 16-bit / 44.1 kHz"
        if abs(after.length - before.length) > 0.5:
            return False, f"length changed ({before.length:.1f}s -> {after.length:.1f}s), original kept"
        shutil.copymode(path, tmp)
        os.replace(tmp, path)
        return True, ""
    finally:
        if tmp.exists():
            tmp.unlink()


def downsize_album(album_dir):
    """Convert every hi-res FLAC in the album in place (each one checked before it replaces the
    original), then redo the album's ReplayGain. -> (ok, message)"""
    if not shutil.which("ffmpeg"):
        return False, "ffmpeg is not on PATH"
    todo = hires_files(album_dir)
    if not todo:
        return True, "nothing above 16-bit / 44.1 kHz any more"
    done, errors = 0, []
    for p, _bits, _rate in todo:
        ok, msg = _downsize_one(p)
        if ok:
            done += 1
        else:
            errors.append(f"{p.name}: {msg}")
    note = ""
    if done:
        try:
            import lidarr_hook
            lidarr_hook.do_replaygain(album_flacs(album_dir))
        except Exception as e:
            note = f" (ReplayGain not redone: {e})"
    if errors:
        return False, f"{done} of {len(todo)} converted; {errors[0]}" + (f" (+{len(errors) - 1} more)" if len(errors) > 1 else "") + note
    return True, f"{done} file(s) now 16-bit / 44.1 kHz" + note


# ==========================================================================
# for the hook: what should be asked about this album?
# ==========================================================================

def review_lines(album_dir, flacs=None):
    """-> needs_attention.tsv lines ('kind<TAB>target<TAB>note') for one album folder."""
    album_dir = Path(album_dir)
    flacs = list(flacs) if flacs is not None else album_flacs(album_dir)
    out = []
    for f in flacs:
        if file_has_censored(f):
            out.append(f"censored\t{f}\tcensored words in the lyrics")
    for tag in TAG_SPELLING_TAGS:
        variants = spelling_variants(album_dir, tag)
        if variants:
            out.append(f"tag_spelling\t{album_dir}::{tag}\t{tag}: " + " | ".join(f"{v} ({n})" for v, n in variants[:4]))
    hi = hires_files(album_dir)
    if hi:
        out.append(f"hires\t{album_dir}\t{len(hi)} of {len(album_flacs(album_dir))} files are "
                   f"{max(b for _p, b, _r in hi)}-bit / {max(r for _p, _b, r in hi) / 1000:g} kHz")
    return out


if __name__ == "__main__":
    for arg in sys.argv[1:]:
        for line in review_lines(arg):
            print(line)

import mutagen
from mutagen.flac import FLAC
import hashlib
import json
import os
import re
import time
import unicodedata
import urllib.error
import urllib.request
from pathlib import Path


from change_display import auto_applied_note, format_change, is_case_only

OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://localhost:11434")
DEFAULT_MODEL = os.environ.get("OLLAMA_MODEL", "qwen2.5:7b")

# Scripts that must never appear in an English translation (Cyrillic, Hebrew,
# Arabic, Indic, Thai, Hangul jamo, kana, CJK, Hangul syllables).
NON_LATIN_SCRIPT = re.compile(
    r'[\u0400-\u04FF\u0590-\u06FF\u0900-\u0DFF\u0E00-\u0EFF'
    r'\u1100-\u11FF\u3040-\u30FF\u3400-\u9FFF\uAC00-\uD7AF]')

SECTION_MARKERS = {"chorus", "bridge", "verse", "instrumental", "outro",
                   "interlude", "pre-chorus", "intro", "hook"}

# --------------------------------------------------------------------------
# "Don't ask about this song again" tracking
#
# These live as tags ON THE FILE ITSELF rather than in an external cache
# keyed by path, because fix_tags.py routinely renames and moves these
# files - a path-keyed cache would silently stop matching the moment a
# file gets its filename corrected. Tags travel with the file.
#
#   TRANSLATED_TAG   - "1" once a translation pass has actually been
#                       applied. Checked first, before any of the
#                       (fairly expensive, printy) "does this need
#                       translating" analysis runs at all.
#   SKIP_HASH_TAG    - the hash of the lyrics text you said [n]o to
#                       translating. Checked next: if the lyrics haven't
#                       changed since you declined, you're not asked
#                       again about the same text. If the lyrics DO
#                       change later (a better sync gets fetched, you
#                       edit them by hand), the hash changes and you're
#                       asked again about the new version - which is the
#                       right behaviour, not a bug to route around.
# --------------------------------------------------------------------------
TRANSLATED_TAG = "lyrics_translated"
SKIP_HASH_TAG = "lyrics_translate_declined_hash"


def _tag_matches(audio, tag_names, needle: str) -> bool:
    """
    True if any of the given FLAC tag names contains `needle` as a
    case-insensitive substring. tag_names is a list so 'artist' can fall
    back to 'albumartist' for compilations / featured-credit weirdness.
    """
    needle = needle.lower()
    for tag_name in tag_names:
        values = audio.get(tag_name, [])
        if isinstance(values, str):
            values = [values]
        for v in values:
            if needle in str(v).lower():
                return True
    return False


def _lyrics_hash(lyrics: str) -> str:
    return hashlib.sha1(lyrics.encode("utf-8", errors="replace")).hexdigest()


def ask(prompt: str, default: str = "n") -> str:
    """
    input() that fails safe. An unattended run (piped stdin, closed
    terminal) hits EOF the instant it reaches a prompt - Python's input()
    raises EOFError for that, which would otherwise crash the whole
    library partway through instead of just skipping the one question it
    couldn't ask.
    """
    try:
        return input(prompt)
    except EOFError:
        print(f"{default!r} (no input available)")
        return default


def get_unsynced_lyrics(file_path: str) -> str:
    try:
        audio = FLAC(file_path)
        return audio.get("lyrics", [""])[0]
    except mutagen.MutagenError as e:
        print(f"Error retrieving lyrics: {e}")
        return ""


def sort_by_time(lyrics: str) -> str:
    lines = lyrics.split("\n")

    def parse_timestamp(line):
        if not line.strip() or not line.startswith('['):
            return float('inf')
        try:
            timestamp_part = line.split(']')[0][1:]
            minutes, seconds = timestamp_part.split(':')
            total_seconds = int(minutes) * 60 + float(seconds)
            return total_seconds
        except (ValueError, IndexError):
            return float('inf')

    sorted_lines = sorted(lines, key=parse_timestamp)
    return "\n".join(sorted_lines)


def normalize_text(text):
    """Normalize text for matching: lowercase and remove punctuation"""
    text = text.lower()
    text = re.sub(r'[^\w\s]', '', text)  # Remove punctuation
    return text.strip()


def normalize_punctuation(text: str) -> str:
    normalized = text
    normalized = re.sub(r'[\uff01-\uff60]', lambda m: chr(ord(m.group()) - 0xfee0), normalized)  # fullwidth
    normalized = re.sub(r'[\u2018\u2019\u201a\u201b\u2032\u2033\u02bc\u0060\u00b4]', "'", normalized)  # single quotes/primes
    normalized = re.sub(r'[\u201c\u201d\u201e\u201f]', '"', normalized)  # double quotes
    normalized = re.sub(r'[\u2013\u2014]', '-', normalized)              # dashes
    normalized = normalized.replace('\xa0', ' ')                          # non-breaking space
    normalized = normalized.replace('\u0435', 'e')                        # Cyrillic е → Latin e
    normalized = normalized.replace('\u0430', 'a')                        # Cyrillic а → Latin a (preemptive)
    normalized = normalized.replace('\u043e', 'o')                        # Cyrillic о → Latin o (preemptive)
    normalized = normalized.replace('\u0440', 'r')                        # Cyrillic р → Latin r (preemptive)
    normalized = normalized.replace('\x92', "'")                          # Windows-1252 right single quote
    normalized = normalized.replace('\x91', "'")                          # Windows-1252 left single quote (preemptive)
    normalized = normalized.replace('\x93', '"')                          # Windows-1252 left double quote (preemptive)
    normalized = normalized.replace('\x94', '"')                          # Windows-1252 right double quote (preemptive)
    normalized = normalized.replace('\ufeff', '')                          # BOM / zero-width no-break space
    # Unicode whitespace variants → regular space
    normalized = re.sub(r'[\u00a0\u2000-\u200b\u202f\u205f\u3000]', ' ', normalized)
    # Catch-all: replace any remaining non-ASCII punctuation with space
    normalized = ''.join(
        c if ord(c) < 128 else (' ' if unicodedata.category(c) in ('Po', 'Ps', 'Pe', 'Pi', 'Pf') else c)
        for c in normalized
    )
    return normalized


# --------------------------------------------------------------------------
# Translation backends
# --------------------------------------------------------------------------

class OllamaTranslator:
    """Local LLM translator: no rate limits, no accounts, batches whole songs."""

    SYSTEM = (
        "You translate song lyric lines INTO ENGLISH. The target language is "
        "English and nothing else: every item you output must be written in "
        "English using Latin letters. NEVER output Chinese, Japanese, Korean "
        "or any other language or script, even if some input lines are in "
        "those languages. You receive a JSON list of lines and must return "
        "JSON: {\"translations\": [...]} with EXACTLY the same number of "
        "items, in the same order. Rules: if a line is already English, copy "
        "it back UNCHANGED, character for character (most lines will be). "
        "Only translate lines that are in another language. Translate "
        "faithfully and naturally; keep ad-libs and parentheses. For "
        "romanised lyrics (e.g. Japanese in Latin letters), translate the "
        "meaning into English. Never merge, split, skip or add lines. "
        "Output nothing except the JSON."
    )
    FEW_SHOT = [
        {"role": "user", "content": json.dumps(
            ["Hello again", "Hola mi amor", "C'est la vie", "今すぐ"],
            ensure_ascii=False)},
        {"role": "assistant", "content": json.dumps(
            {"translations": ["Hello again", "Hello my love",
                              "That's life", "Right now"]},
            ensure_ascii=False)},
    ]
    SCHEMA = {
        "type": "object",
        "properties": {"translations": {"type": "array", "items": {"type": "string"}}},
        "required": ["translations"],
    }

    def __init__(self, model=DEFAULT_MODEL, url=OLLAMA_URL, chunk_size=40):
        self.model = model
        self.url = url.rstrip("/")
        self.chunk_size = chunk_size

    def check(self):
        """Fail early, with instructions, if Ollama or the model is missing."""
        try:
            with urllib.request.urlopen(f"{self.url}/api/tags", timeout=5) as r:
                names = [m["name"] for m in json.load(r).get("models", [])]
        except (urllib.error.URLError, OSError) as e:
            raise SystemExit(f"Can't reach Ollama at {self.url} ({e}).\n"
                             f"Start it with: ollama serve")
        if not any(n == self.model or n.startswith(self.model + ":") or
                   n.split(":")[0] == self.model for n in names):
            raise SystemExit(f"Model '{self.model}' not installed.\n"
                             f"Run: ollama pull {self.model}")

    def _chat(self, lines):
        body = json.dumps({
            "model": self.model,
            "stream": False,
            "format": self.SCHEMA,
            "options": {"temperature": 0, "num_ctx": 8192},
            "messages": [
                {"role": "system", "content": self.SYSTEM},
                *self.FEW_SHOT,
                {"role": "user", "content": json.dumps(lines, ensure_ascii=False)},
            ],
        }).encode()
        req = urllib.request.Request(f"{self.url}/api/chat", data=body,
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=300) as r:
                content = json.load(r)["message"]["content"]
            out = json.loads(content)["translations"]
            return [str(x) for x in out]
        except (urllib.error.URLError, OSError, KeyError, ValueError) as e:
            print(f"  (ollama error: {e})")
            return None

    def _chunk(self, lines):
        out = self._chat(lines)
        if out is not None and len(out) == len(lines):
            return out
        if len(lines) == 1:
            return lines[:]          # give up on this line -> unchanged -> no translation added
        mid = len(lines) // 2        # line count mismatch: split and retry smaller
        return self._chunk(lines[:mid]) + self._chunk(lines[mid:])

    def _clean(self, src, dst):
        """Return dst if it's acceptable English output, else None."""
        if NON_LATIN_SCRIPT.search(dst) and not NON_LATIN_SCRIPT.search(src):
            # Model answered in Chinese/Japanese/etc. for a line that was
            # not in that script. Retry that one line on its own.
            retry = self._chat([src])
            if retry and len(retry) == 1 and not NON_LATIN_SCRIPT.search(retry[0]):
                return retry[0]
            print(f"  (model answered in a non-English script for '{src}'; "
                  f"leaving it untranslated)")
            return src
        return dst

    def translate_many(self, texts):
        """texts: unique strings -> {text: translation or None (unchanged)}"""
        result = {}
        for i in range(0, len(texts), self.chunk_size):
            chunk = texts[i:i + self.chunk_size]
            for src, dst in zip(chunk, self._chunk(chunk)):
                dst = self._clean(src, dst)
                if normalize_text(dst) != normalize_text(src):
                    print(f"Translated '{src}' to '{dst}'")
                    result[src] = dst
                else:
                    result[src] = None
        return result

    # ---- generic JSON helper -------------------------------------------

    def _ask_json(self, system, payload, schema):
        body = json.dumps({
            "model": self.model,
            "stream": False,
            "format": schema,
            "options": {"temperature": 0, "num_ctx": 8192},
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
            ],
        }).encode()
        req = urllib.request.Request(f"{self.url}/api/chat", data=body,
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=300) as r:
                return json.loads(json.load(r)["message"]["content"])
        except (urllib.error.URLError, OSError, KeyError, ValueError) as e:
            print(f"  (ollama error: {e})")
            return None

    # ---- AI language check (--ai-detect) -------------------------------

    DETECT_SYSTEM = (
        "You are given the lines of a song's lyrics as a JSON list. Decide "
        "whether any lines are in a language other than English, including "
        "romanised non-English lyrics (e.g. Japanese or Spanish written in "
        "Latin letters) and mixed-language lines. Ignore vocables and "
        "ad-libs such as 'la la', 'ooh', 'uh huh', 'na na', 'ah-ah'. Reply "
        "as JSON: {\"non_english\": true or false, \"examples\": [up to 3 "
        "non-English lines copied exactly]}."
    )
    DETECT_SCHEMA = {
        "type": "object",
        "properties": {
            "non_english": {"type": "boolean"},
            "examples": {"type": "array", "items": {"type": "string"}},
        },
        "required": ["non_english", "examples"],
    }

    def is_non_english(self, texts):
        """-> (bool, [example lines]) or None if the model call failed."""
        data = self._ask_json(self.DETECT_SYSTEM, texts[:80], self.DETECT_SCHEMA)
        if not isinstance(data, dict):
            return None
        return bool(data.get("non_english")), [str(x) for x in data.get("examples", [])]

    # ---- bilingual line splitting (--split-bilingual) ------------------

    SPLIT_SYSTEM = (
        "Each item in the JSON list is one lyric line. Some lines are a "
        "foreign-language lyric immediately followed by its English "
        "translation with no separator, e.g. 'Nous sommes en haut we are "
        "high'. For EACH line return an object with 'original' (the foreign "
        "part) and 'english' (the glued-on English translation). Copy both "
        "parts exactly as written, character for character; never "
        "translate, fix or reword anything. If a line has no glued-on "
        "translation, return the whole line as 'original' and '' as "
        "'english'. Same number of items, same order. Output only JSON: "
        "{\"parts\": [{\"original\": ..., \"english\": ...}, ...]}."
    )
    SPLIT_SCHEMA = {
        "type": "object",
        "properties": {
            "parts": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {"original": {"type": "string"},
                                   "english": {"type": "string"}},
                    "required": ["original", "english"],
                },
            }
        },
        "required": ["parts"],
    }

    def _split_chunk(self, lines):
        data = self._ask_json(self.SPLIT_SYSTEM, lines, self.SPLIT_SCHEMA)
        parts = data.get("parts") if isinstance(data, dict) else None
        if isinstance(parts, list) and len(parts) == len(lines):
            return parts
        if len(lines) == 1:
            return [{"original": lines[0], "english": ""}]
        mid = len(lines) // 2
        return self._split_chunk(lines[:mid]) + self._split_chunk(lines[mid:])

    def split_bilingual(self, texts):
        """
        texts -> {text: (original, english)} for lines that already have an
        English translation glued on. A split is only accepted if the two
        halves put back together (ignoring whitespace) equal the source
        line, so the model can't quietly reword real lyrics.
        """
        squash = lambda s: re.sub(r'\s+', '', s)
        result = {}
        for i in range(0, len(texts), self.chunk_size):
            chunk = texts[i:i + self.chunk_size]
            for src, part in zip(chunk, self._split_chunk(chunk)):
                orig = str(part.get("original", "")).strip()
                eng = str(part.get("english", "")).strip()
                if orig and eng and squash(orig + eng) == squash(src):
                    print(f"Split '{src}' -> '{orig}' | '{eng}'")
                    result[src] = (orig, eng)
        return result


class GoogleBackend:
    """Old behaviour, kept as a fallback. Slow and throttle-prone."""

    def __init__(self):
        from deep_translator import GoogleTranslator  # only needed for --backend google
        self.translator = GoogleTranslator(source='auto', target='en')

    def check(self):
        pass

    def translate_many(self, texts):
        result = {}
        for t in texts:
            result[t] = translate_line(t, self.translator)
            time.sleep(1.0)
        return result


def translate_line(text, translator):
    """Translate text using Google Translate with retry on error"""
    if not text.strip():
        return None
    max_retries = 5
    base_delay = 5
    for attempt in range(max_retries):
        try:
            translated = translator.translate(text)
            if normalize_text(translated) != normalize_text(text):
                print(f"Translated '{text}' to '{translated}'")
                return translated
            return None
        except Exception as e:
            if attempt < max_retries - 1:
                wait = base_delay * (2 ** attempt)
                print(f"Translation error for '{text}': {e}. Retrying in {wait}s...")
                time.sleep(wait)
            else:
                print(f"Translation failed for '{text}': {e}. Skipping.")
                return None


def split_lyric_line(line):
    """-> (timestamp_prefix, text), or None if the line shouldn't be translated."""
    if not line:
        return None
    parts = line.split(']')
    text = parts[-1].strip()
    if not text or text.lower() in SECTION_MARKERS:
        return None
    if _is_credit_header(text):
        return None
    prefix = ']'.join(parts[:-1]) + ']' if len(parts) > 1 else ''
    return prefix, text


def _is_credit_header(text):
    """'作词 : X', 'Written by: X', '[ti:...]' - credits, not lyrics."""
    t = re.sub(r'[\uff01-\uff60]', lambda m: chr(ord(m.group()) - 0xfee0), text)
    if re.match(r'^[\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7af]+\s*[：:]\s*\S', text):
        return True
    if re.match(r'^(written|composed|lyrics|music|arranged|performed|produced|vocals?)'
                r'\s*(by\s*)?[：:]', t, re.IGNORECASE):
        return True
    return bool(re.match(r'^\[(ti|ar|al|by|offset|length|re|ve):', text, re.IGNORECASE))


def lyric_texts(lyrics):
    """Unique, translatable lyric texts of a song (no timestamps/markers)."""
    out = []
    for line in lyrics.split("\n"):
        parsed = split_lyric_line(line.strip())
        if parsed and not is_metadata_line(parsed[1]):
            out.append(parsed[1])
    return list(dict.fromkeys(out))


# --------------------------------------------------------------------------
# Detection
# --------------------------------------------------------------------------

def line_needs_translation(text: str) -> bool:
    if not text.strip():
        return False

    if is_metadata_line(text):
        return False

    normalized = normalize_punctuation(text)

    non_ascii = re.findall(r'[^\x00-\x7F]', normalized)
    if non_ascii and os.environ.get("MUSIC_PIPELINE_DEBUG_TRANSLATE"):
        print(f"  [debug] non-ascii after normalize: "
              f"{[(c, hex(ord(c))) for c in non_ascii]}")

    return bool(non_ascii)


def needs_translation(lyrics: str) -> bool:
    """
    Check if any lyric line contains non-English text.
    Strips timestamps before checking each line.
    """
    if not lyrics:
        return False

    for raw_line in lyrics.split("\n"):
        raw_line = raw_line.strip()
        if not raw_line:
            continue

        # Extract first timestamp if present
        ts_match = re.match(r'\[(\d+):(\d+\.\d+)\]', raw_line)
        timestamp_seconds = None
        if ts_match:
            timestamp_seconds = int(ts_match.group(1)) * 60 + float(ts_match.group(2))

        text = re.sub(r'\[\d+:\d+\.\d+\]', '', raw_line).strip()

        if not text or text.lower() in SECTION_MARKERS:
            continue

        if is_metadata_line(text, timestamp_seconds):
            continue

        if line_needs_translation(text):
            if os.environ.get("MUSIC_PIPELINE_DEBUG_TRANSLATE"):
                print(f"  [debug] flagged: '{text}'")
            return True

    return False


_TS_PREFIX = re.compile(r'^((?:\[\d+:\d+\.\d+\])*)\s*(.*)$')
_PAREN_LINE = re.compile(r'^\(.*\)$')


def _split_ts(line: str):
    """'[00:01.00][00:09.00] text' -> ('[00:01.00][00:09.00]', 'text')"""
    m = _TS_PREFIX.match(line.strip())
    return m.group(1), m.group(2).strip()


def _translation_follows(lines, i: int) -> bool:
    """True if lines[i+1] is a '(...)' line carrying the same timestamps as lines[i]."""
    if i + 1 >= len(lines):
        return False
    prefix, text = _split_ts(lines[i])
    next_prefix, next_text = _split_ts(lines[i + 1])
    return (bool(prefix) and prefix == next_prefix
            and bool(_PAREN_LINE.match(next_text))
            and not _PAREN_LINE.match(text))


def already_translated(lyrics: str) -> bool:
    """
    Detect inline translations added by this script (or by hand).

    A translation looks like a '(...)' line directly after a lyric line
    with the same timestamp(s). We don't use a plain "X% of lines are in
    brackets" ratio: a song that is mostly English with a few Japanese
    lines has only a few translation lines, far below any sensible ratio.

    Instead: of the lines that actually NEED translating (non-ASCII), what
    fraction already have a translation line right after them? If that's
    >= 80% the song is done. With no non-ASCII lines (romanised lyrics)
    we fall back to "at least 3 translation pairs exist".
    """
    lines = [l.strip() for l in lyrics.split("\n") if l.strip()]

    foreign = []
    pairs = 0
    for i, line in enumerate(lines):
        _, text = _split_ts(line)
        if not text or _PAREN_LINE.match(text) or text.lower() in SECTION_MARKERS:
            continue
        paired = _translation_follows(lines, i)
        pairs += paired
        if line_needs_translation(text):
            foreign.append(paired)

    if foreign:
        return sum(foreign) / len(foreign) >= 0.8
    return pairs >= 3


CREDIT_LABELS = {
    '作曲',  # composed by
    '作詞',  # lyrics by
    '作词',  # lyrics by
    '編曲',  # arranged by
    '歌',    # vocals by
    '音楽',  # music by
    '演奏',  # performed by
    '制作',  # produced by
}


def is_metadata_line(text: str, timestamp_seconds: float = None) -> bool:
    """Check if a line is a credits/metadata label"""
    # Normalize fullwidth punctuation to ASCII
    normalized = re.sub(r'[\uff01-\uff60]', lambda m: chr(ord(m.group()) - 0xfee0), text)

    # Lines in the first 2 seconds are typically title/artist headers
    if timestamp_seconds is not None and timestamp_seconds <= 2.0:
        return True

    # CJK text followed by colon and name (e.g. 吉他：Nile Rodgers)
    if re.match(r'^[\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7af]+\s*[：:]\s*\S', text):
        return True

    # Known CJK credit keywords
    if any(label in text for label in CREDIT_LABELS):
        return True

    # Common English credit patterns: "Written by:", "Music by:", etc.
    if re.match(r'^(written|composed|lyrics|music|arranged|performed|produced|vocals?)'
                r'\s*(by\s*)?[：:]', normalized, re.IGNORECASE):
        return True

    # LRC tag lines like [ti:...], [ar:...], [al:...], [by:]
    if re.match(r'^\[(ti|ar|al|by|offset|length|re|ve):', text, re.IGNORECASE):
        return True

    return False


# --------------------------------------------------------------------------
# Main interactive pass
# --------------------------------------------------------------------------

def translate_lyrics(directory, translator, album=None, artist=None, title=None,
                     force=False, ai_detect=False, split_bilingual=False):
    """
    Interactively add inline English translations to FLAC lyrics tags.

    translator
        Backend object with .translate_many(list_of_unique_texts) ->
        {text: translation_or_None}. See OllamaTranslator / GoogleBackend.

    album / artist / title
        Case-insensitive substring filters against the corresponding tags.
        When any filter is supplied, the whole library is still scanned,
        but only matching files are numbered and offered for translation.

    force
        Skip the automatic 'needs translation' detector. Needed for songs
        the detector misses (romanised lyrics, mixed-script lines, lines
        the langdetect model scores as English by mistake). Files whose
        ``TRANSLATED_TAG`` is already set, or whose lyrics hash matches
        ``SKIP_HASH_TAG``, are still skipped - you don't get re-asked
        about text you've already dealt with.

    ai_detect
        When the cheap non-ASCII detector says a song is fine, ask the LLM
        to double-check whether it's really English (catches romanised
        lyrics and accent-free French/Spanish/Italian). Ollama only.

    split_bilingual
        Lines that already have an English translation glued onto the end
        ("Nous sommes en haut we are high") are split into the original
        line plus a "(translation)" line. Ollama only.
    """
    file_paths = sorted(str(p) for p in Path(directory).rglob("*.flac"))

    # Narrow to the requested album/artist/title before numbering anything,
    # so the printed list is exactly what you'll be asked about.
    if album or artist or title:
        matched = []
        for fp in file_paths:
            try:
                probe = FLAC(fp)
            except mutagen.MutagenError:
                continue
            if album and not _tag_matches(probe, ["album"], album):
                continue
            if artist and not _tag_matches(probe, ["artist", "albumartist"], artist):
                continue
            if title and not _tag_matches(probe, ["title"], title):
                continue
            matched.append(fp)
        file_paths = matched
        print(f"Filter matched {len(file_paths)} file(s).")
        if not file_paths:
            return

    for i, file_path in enumerate(file_paths, 1):
        print(f"{i}. {os.path.basename(file_path)}")

        try:
            audio = FLAC(file_path)
        except mutagen.MutagenError as e:
            print(f"  Error opening file: {e}")
            continue

        lyrics = audio.get("lyrics", [""])[0]
        lyrics = sort_by_time(lyrics)

        if not lyrics:
            print("  No lyrics tag, nothing to translate.")
            continue

        # Already translated in an earlier run - don't even run the
        # (printy) analysis, just move on.
        if audio.get(TRANSLATED_TAG, [""])[0] == "1":
            print("Already translated, skipping.")
            continue

        current_hash = _lyrics_hash(lyrics)
        if audio.get(SKIP_HASH_TAG, [""])[0] == current_hash:
            print("You said no to translating this exact text before, skipping. "
                  "(It'll ask again if the lyrics themselves change.)")
            continue

        if already_translated(lyrics):
            # The heuristic caught a translation this file's own tag
            # didn't know about yet (e.g. one applied by an older version
            # of this script, before TRANSLATED_TAG existed). Backfill the
            # tag now so every future run is instant instead of repeating
            # this same ratio check.
            print("Already translated, skipping.")
            try:
                audio[TRANSLATED_TAG] = ["1"]
                audio.save()
            except mutagen.MutagenError as e:
                print(f"  (couldn't backfill the translated marker: {e})")
            continue

        if not force and not needs_translation(lyrics):
            if not ai_detect:
                print("No translation needed.")
                continue
            print("  Heuristic says English; asking the AI to double-check...")
            verdict = translator.is_non_english(lyric_texts(lyrics))
            if verdict is None:
                print("  AI check failed, skipping this song.")
                continue
            non_english, examples = verdict
            if not non_english:
                print("No translation needed (AI agrees it's English).")
                continue
            print("  AI flagged non-English lines, e.g.:")
            for ex in examples:
                print(f"    {ex}")

        # Print lyrics with non-English lines highlighted in yellow
        print("Lyrics:")
        for raw_line in lyrics.split("\n"):
            text = re.sub(r'\[\d+:\d+\.\d+\]', '', raw_line).strip()
            if text and text.lower() not in SECTION_MARKERS and line_needs_translation(text):
                print(f"\033[33m{raw_line}\033[0m")  # Yellow highlight
            else:
                print(raw_line)

        if ask("Translate? y/n: ").lower() != "y":
            # Remember the "no" against this exact text, so re-running
            # the pipeline over the same library doesn't ask again every
            # single time - only when the lyrics actually change.
            try:
                audio[SKIP_HASH_TAG] = [current_hash]
                audio.save()
            except mutagen.MutagenError as e:
                print(f"  (couldn't save your answer, will ask again next time: {e})")
            continue

        original_lines = [l.strip() for l in lyrics.split("\n")]

        # Translate each unique text once (choruses repeat), in batches.
        unique = list(dict.fromkeys(
            s[1] for s in map(split_lyric_line, original_lines) if s
        ))
        splits = translator.split_bilingual(unique) if split_bilingual else {}
        translations = translator.translate_many([u for u in unique if u not in splits])

        if not splits and not any(translations.values()):
            print("  Nothing to translate: every line came back unchanged. "
                  "(Lyrics that already have English glued onto each line "
                  "do this - try --split-bilingual.)")
            continue

        fixed = []
        for idx, line in enumerate(original_lines):
            parsed = split_lyric_line(line)
            if not parsed:
                fixed.append(line)  # empty lines, markers, timestamp-only lines
                continue
            prefix, text = parsed
            if text in splits:
                orig, eng = splits[text]
                fixed.append(f"{prefix} {orig}" if prefix else orig)
                fixed.append(f"{prefix} ({eng})" if prefix else f"({eng})")
                continue
            fixed.append(line)
            if _translation_follows(original_lines, idx):
                continue  # this line already has its translation (partial earlier run)
            translated = translations.get(text)
            if translated:
                fixed.append(f"{prefix} ({translated})" if prefix else f"({translated})")

        fixed_lyrics = "\n".join(fixed)
        print("Fixed lyrics:\n", fixed_lyrics)

        if ask("Edit new lyrics? (y/n): ").lower() == "y":
            print("Lines:", len(fixed))
            while True:
                line = ask("Line to be edited or 'q' to quit: ", default="q")

                if line == "q":
                    break

                try:
                    line_index = int(line) - 1
                except ValueError:
                    print("Invalid line number.")
                    continue
                if line_index < 0 or line_index >= len(fixed):
                    print("Invalid line number.")
                    continue

                old_line = fixed[line_index]
                print(f"Current line: {old_line}")

                new_line = ask("New line: ", default=old_line)
                if new_line and new_line != old_line:
                    print(format_change(old_line, new_line,
                                        old_label="Was", new_label="Now", indent="  "))
                    if is_case_only(old_line, new_line):
                        print(auto_applied_note("edit"))
                fixed[line_index] = new_line

            # Keep the saved text in sync with any manual edits.
            fixed_lyrics = "\n".join(fixed)

        # Safety net: a translation pass should only ever ADD lines (the
        # original line is always kept, translations are appended after
        # it), so the result can never legitimately be shorter than what
        # you started with. If it somehow is, refuse to save rather than
        # risk quietly replacing real lyrics with less than you had -
        # this is exactly the kind of silent data loss that's impossible
        # to notice until you go looking for it much later.
        if len(fixed) < len(original_lines) or len(fixed_lyrics.strip()) < len(lyrics.strip()):
            print("  [SAFETY] The translated version has less content than the "
                  "original lyrics - refusing to save so nothing gets lost. "
                  "Please check this file manually.")
            continue

        if ask("Apply new lyrics? (y/n): ").lower() == "y":
            try:
                audio = FLAC(file_path)  # re-read: state above may be stale
                audio["lyrics"] = [fixed_lyrics]
                audio[TRANSLATED_TAG] = ["1"]
                if SKIP_HASH_TAG in audio:
                    del audio[SKIP_HASH_TAG]
                audio.save()
                print("New lyrics applied successfully.")
            except mutagen.MutagenError as e:
                print(f"Error applying lyrics: {e}")


# --------------------------------------------------------------------------
# Prompt-free versions, used by music-fix on the server. They do exactly what the interactive
# loop in translate_lyrics() does (same line format, same safety net, same tags on the file),
# with the y/n questions answered by the caller.
# --------------------------------------------------------------------------

def file_needs_translation(file_path: str) -> bool:
    """True if this song has non-English lines and nobody has dealt with it yet."""
    try:
        audio = FLAC(file_path)
    except mutagen.MutagenError:
        return False
    lyrics = audio.get("lyrics", [""])[0]
    if not lyrics or audio.get(TRANSLATED_TAG, [""])[0] == "1":
        return False
    if audio.get(SKIP_HASH_TAG, [""])[0] == _lyrics_hash(sort_by_time(lyrics)):
        return False
    return not already_translated(lyrics) and needs_translation(lyrics)


def decline_translation(file_path: str):
    """'No, don't translate this song': remembered on the file against this exact lyrics text."""
    audio = FLAC(file_path)
    audio[SKIP_HASH_TAG] = [_lyrics_hash(sort_by_time(audio.get("lyrics", [""])[0]))]
    audio.save()


def translate_file(file_path: str, translator, split_bilingual=False):
    """Add the inline '(translation)' lines to one file. -> (ok, message)"""
    audio = FLAC(file_path)
    lyrics = sort_by_time(audio.get("lyrics", [""])[0])
    if not lyrics:
        return False, "no lyrics"
    original_lines = [l.strip() for l in lyrics.split("\n")]
    unique = list(dict.fromkeys(s[1] for s in map(split_lyric_line, original_lines) if s))
    splits = translator.split_bilingual(unique) if split_bilingual else {}
    translations = translator.translate_many([u for u in unique if u not in splits])
    if not splits and not any(translations.values()):
        return False, "every line came back unchanged (nothing to translate)"
    fixed = []
    for idx, line in enumerate(original_lines):
        parsed = split_lyric_line(line)
        if not parsed:
            fixed.append(line)
            continue
        prefix, text = parsed
        if text in splits:
            orig, eng = splits[text]
            fixed.append(f"{prefix} {orig}" if prefix else orig)
            fixed.append(f"{prefix} ({eng})" if prefix else f"({eng})")
            continue
        fixed.append(line)
        if _translation_follows(original_lines, idx):
            continue
        translated = translations.get(text)
        if translated:
            fixed.append(f"{prefix} ({translated})" if prefix else f"({translated})")
    fixed_lyrics = "\n".join(fixed)
    if len(fixed) < len(original_lines) or len(fixed_lyrics.strip()) < len(lyrics.strip()):
        return False, "the translated version had less content than the original; nothing was saved"
    audio = FLAC(file_path)
    audio["lyrics"] = [fixed_lyrics]
    audio[TRANSLATED_TAG] = ["1"]
    if SKIP_HASH_TAG in audio:
        del audio[SKIP_HASH_TAG]
    audio.save()
    return True, f"{len(fixed) - len(original_lines)} translation line(s) added"


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(
        description="Interactively add inline English translations to FLAC "
                    "lyrics tags.",
    )
    parser.add_argument(
        "directory",
        nargs="?",
        default="/home/adam/driveBig/Music/My Playlist",
        help="Root directory to scan recursively (default: %(default)s)",
    )
    parser.add_argument(
        "--album",
        help="Only process files whose 'album' tag contains this string "
             "(case-insensitive substring).",
    )
    parser.add_argument(
        "--artist",
        help="Only process files whose 'artist' or 'albumartist' tag "
             "contains this string.",
    )
    parser.add_argument(
        "--title",
        help="Only process files whose 'title' tag contains this string.",
    )
    parser.add_argument(
        "--force", "-f",
        action="store_true",
        help="Skip the automatic language detector. Use this for songs "
             "the detector misses (romanised lyrics, mixed-language lines, "
             "etc.).",
    )
    parser.add_argument(
        "--detect",
        action="store_true",
        help="With --album/--artist/--title, still run the language detector "
             "instead of forcing every matched file through the prompt.",
    )
    parser.add_argument(
        "--ai-detect",
        action="store_true",
        help="Where the built-in detector says a song is English, ask the "
             "Ollama model to double-check. Implies --detect (no forcing). "
             "Slower, but catches songs the filter misses.",
    )
    parser.add_argument(
        "--split-bilingual",
        action="store_true",
        help="Split lines that already have an English translation glued on "
             "('Nous sommes en haut we are high') into the original plus a "
             "'(translation)' line. Ollama only.",
    )
    parser.add_argument(
        "--backend",
        choices=["ollama", "google"],
        default="ollama",
        help="Translation backend (default: ollama, local, no limits).",
    )
    parser.add_argument(
        "--model",
        default=DEFAULT_MODEL,
        help="Ollama model name (default: %(default)s).",
    )
    args = parser.parse_args()

    # Naming a specific album/artist/title is an explicit "I want to look
    # at these songs" - the usual reason is that the detector skipped them.
    # So force the manual pass by default, with --detect to opt back in.
    if args.detect or args.ai_detect:
        force = args.force
    else:
        force = args.force or bool(args.album or args.artist or args.title)

    translator = OllamaTranslator(model=args.model) if args.backend == "ollama" else GoogleBackend()
    if args.backend == "google" and (args.ai_detect or args.split_bilingual):
        raise SystemExit("--ai-detect and --split-bilingual need --backend ollama.")
    translator.check()

    translate_lyrics(
        args.directory,
        translator,
        album=args.album,
        artist=args.artist,
        title=args.title,
        force=force,
        ai_detect=args.ai_detect,
        split_bilingual=args.split_bilingual,
    )

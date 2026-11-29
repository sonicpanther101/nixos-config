#!/usr/bin/env python3
"""Keep a ~100 GB, phone-sized copy of the Music library up to date.

Picks whole albums, the most listened-to ones (Last.fm play counts) plus the most
recently added ones, until the size budget is full, then mirrors them into a second
folder with the SAME layout as the library (Artist/Year - Album/NN - Title.flac).
Files are hard links, so the copy costs no extra disk space. Syncthing shares that
folder with the phone, so albums that drop out of the set are removed from the phone too.

Two-way for edits only: when a track is changed on the phone (new tags, lyrics, cover),
Syncthing writes the new version into the phone folder as a separate file; this script
notices, keeps the old library file as a backup, and makes the phone's version the library
file (see pull_phone_edits). Deleting or adding files on the phone changes nothing in the
library; the next run puts the phone folder back to the selection.

Phones usually treat Artist/ and artist/ as the same folder, so a case-only rename in the
library would show up there as a sync conflict. The phone folder therefore keeps whatever
spelling it already has (see CaseMap); a renamed album only changes spelling on the phone
once it has dropped out of the selection and come back.
"""
import argparse
import datetime
import fcntl
import filecmp
import json
import os
import re
import shutil
import subprocess
import sys
import unicodedata
import urllib.parse
import urllib.request

AUDIO = {".flac", ".mp3", ".m4a", ".ogg", ".opus", ".wav", ".wma", ".aac", ".ape", ".wv"}
GIB = 1024 ** 3


def log(msg):
    print(msg, flush=True)


def load_env():
    """Read LASTFM_API_KEY / LASTFM_USER from the systemd credential or a file."""
    candidates = []
    cred = os.environ.get("CREDENTIALS_DIRECTORY")
    if cred:
        candidates.append(os.path.join(cred, "lastfm.env"))
    if os.environ.get("PHONE_SYNC_ENV_FILE"):
        candidates.append(os.environ["PHONE_SYNC_ENV_FILE"])
    for path in candidates:
        try:
            with open(path) as fh:
                for line in fh:
                    line = line.strip()
                    if line and not line.startswith("#") and "=" in line:
                        k, v = line.split("=", 1)
                        os.environ.setdefault(k.strip(), v.strip().strip("'\""))
            return
        except OSError:
            continue


def scan_library(music):
    """-> albums {(artist, album): {...}}, artist_files {artist: [(rel, size)]}"""
    out = subprocess.run(
        ["find", music, "-type", "f", "-printf", "%P\\0%s\\0%B@\\0%T@\\0"],
        check=True, capture_output=True,
    ).stdout.split(b"\0")
    albums, artist_files = {}, {}
    for i in range(0, len(out) - 3, 4):
        rel = os.fsdecode(out[i])
        parts = rel.split(os.sep)
        if any(p.startswith(".") for p in parts) or len(parts) < 2:
            continue
        size = int(out[i + 1])
        try:
            born = float(out[i + 2])
        except ValueError:
            born = 0.0
        mtime = float(out[i + 3])
        if born <= 0:
            born = mtime
        if len(parts) == 2:                       # Artist/artist.jpg and the like
            artist_files.setdefault(parts[0], []).append((rel, size))
            continue
        key = (parts[0], parts[1])
        a = albums.setdefault(key, {"files": [], "size": 0, "tracks": 0, "added": None})
        a["files"].append(rel)
        a["size"] += size
        if os.path.splitext(parts[-1])[1].lower() in AUDIO:
            a["tracks"] += 1
            # earliest file = when the album first arrived (a later Lidarr upgrade
            # replaces a file, which must not make an old album look new)
            a["added"] = born if a["added"] is None else min(a["added"], born)
    return {k: v for k, v in albums.items() if v["tracks"] > 0}, artist_files


def norm(text):
    """Lower-case, no accents, no punctuation or spaces: 'Café Tacvba!' -> 'cafetacvba'."""
    text = unicodedata.normalize("NFKD", text.replace("&", " and "))
    text = "".join(c for c in text if not unicodedata.combining(c)).casefold()
    return "".join(c for c in text if c.isalnum())


def norm_artist(text):
    return norm(re.sub(r"^the\s+", "", text.strip(), flags=re.I))


def strip_paren(text):
    return re.sub(r"\s*[(\[][^)\]]*[)\]]", "", text).strip()


def strip_year(album):
    return re.sub(r"^\d{4}\s*-\s*", "", album)


def lastfm(params):
    q = {"api_key": os.environ["LASTFM_API_KEY"], "format": "json", **params}
    url = "https://ws.audioscrobbler.com/2.0/?" + urllib.parse.urlencode(q)
    req = urllib.request.Request(url, headers={"User-Agent": "phone-music-sync/1.0"})
    with urllib.request.urlopen(req, timeout=60) as r:
        data = json.load(r)
    if "error" in data:
        raise RuntimeError(f"Last.fm error {data['error']}: {data.get('message')}")
    return data


def fetch_plays(albums):
    """-> ({(artist, album): scrobbles}, [(artist, album, scrobbles) with no local match], albums Last.fm sent).

    Last.fm names albums "Artist" / "Album", the library says "Artist" / "2002 - Album",
    so both sides are normalised (case, accents, punctuation, a leading year, "The ").
    Raises on any problem.
    """
    user = os.environ["LASTFM_USER"]
    index = {}
    for k in albums:
        a, b = norm_artist(k[0]), strip_year(k[1])
        for name in (b, strip_paren(b)):           # "(Deluxe Edition)" etc. match either way
            index.setdefault((a, norm(name)), set()).add(k)

    plays, unmatched, fetched = {}, [], 0
    page, pages = 1, 1
    while page <= min(pages, 30):                  # 30 pages x 1000 albums is plenty
        top = lastfm({"method": "user.gettopalbums", "user": user, "period": "overall",
                      "limit": 1000, "page": page})["topalbums"]
        pages = int(top.get("@attr", {}).get("totalPages", 1))
        for al in top.get("album", []):
            fetched += 1
            name, artist = al["name"], al["artist"]["name"]
            n = int(al.get("playcount") or 0)
            a = norm_artist(artist)
            hits = index.get((a, norm(name))) or index.get((a, norm(strip_paren(name))))
            if not hits:
                unmatched.append((artist, name, n))
                continue
            for k in hits:
                plays[k] = plays.get(k, 0) + n
        page += 1
    return plays, unmatched, fetched


def current_set(out_root):
    cur = set()
    try:
        for artist in os.scandir(out_root):
            if artist.name.startswith(".") or not artist.is_dir():
                continue
            for album in os.scandir(artist.path):
                if album.is_dir():
                    cur.add((artist.name, album.name))
    except FileNotFoundError:
        pass
    return cur


def choose(albums, plays, current, budget, top_share, sticky):
    def score(k):
        s = plays.get(k, 0) / max(albums[k]["tracks"], 1)
        return s * sticky if k in current else s

    top = sorted((k for k in albums if plays.get(k, 0) > 0), key=score, reverse=True)
    recent = sorted(albums, key=lambda k: albums[k]["added"], reverse=True)
    chosen, used, why = set(), 0, {}

    def fill(order, limit, label):
        nonlocal used
        for k in order:
            if k in chosen or used + albums[k]["size"] > limit:
                continue
            chosen.add(k)
            used += albums[k]["size"]
            why[k] = label

    fill(top, budget * top_share, "top")
    fill(recent, budget, "new")        # takes the rest, including any unused top share
    return chosen, used, why


def ci_key(text):
    """What a case-insensitive file system (a phone's) would call the same name."""
    return unicodedata.normalize("NFC", text).casefold()


class CaseMap:
    """Spells a path the way `root` already spells it, so a case-only change in the
    library doesn't create 'Artist' next to 'artist' on a phone that can't tell them apart."""

    def __init__(self, root):
        self.root = root
        self.cache = {}

    def _names(self, directory):
        if directory not in self.cache:
            try:
                self.cache[directory] = {ci_key(n): n for n in sorted(os.listdir(directory), reverse=True)}
            except OSError:
                self.cache[directory] = {}
        return self.cache[directory]

    def spell(self, rel):
        cur, out = self.root, []
        for part in rel.split(os.sep):
            name = self._names(cur).get(ci_key(part), part)
            out.append(name)
            cur = os.path.join(cur, name)
        return os.sep.join(out)


def find_ci(root, rel):
    """The real path of `rel` under `root`, ignoring case. None if it isn't there."""
    path = os.path.join(root, rel)
    if os.path.exists(path):
        return path
    cur = root
    for part in rel.split(os.sep):
        try:
            names = {ci_key(n): n for n in os.listdir(cur)}
        except OSError:
            return None
        name = names.get(ci_key(part))
        if name is None:
            return None
        cur = os.path.join(cur, name)
    return cur


def readable_audio(path):
    """True when the file is a real, parseable audio file (guards the library against a
    half-synced or corrupt file coming back from the phone)."""
    try:
        if os.path.getsize(path) == 0:
            return False
        try:
            import mutagen
        except ImportError:
            return True
        return mutagen.File(path) is not None
    except Exception:
        return False


def pull_phone_edits(src_root, out_root, backup_root, dry):
    """Carry edits made on the phone back into the library.

    Files in the phone folder are normally hard links to the library file. When Syncthing
    receives a changed track from the phone it writes it as a NEW file, so the link is gone
    and the two differ. If the phone's copy is the newer one, and is a readable audio file,
    it replaces the library file (the old library file is kept in backup_root for 30 days)
    and the phone path is linked to it again. If the library file is the newer one (Lidarr
    upgraded it, the hook added lyrics, ...) nothing is pulled and the normal run restores
    the link. Never deletes anything from the library.
    """
    pulled = same = failed = 0
    stamp = datetime.date.today().isoformat()
    for dirpath, dirs, files in os.walk(out_root):
        dirs[:] = [d for d in dirs if not d.startswith(".")]
        for f in files:
            ext = os.path.splitext(f)[1].lower()
            if f.startswith(".") or ".sync-conflict-" in f or ext not in AUDIO:
                continue
            dst = os.path.join(dirpath, f)                  # the phone folder's copy
            rel = os.path.relpath(dst, out_root)
            src = find_ci(src_root, rel)                    # the library file
            if src is None:
                continue
            try:
                ps, ss = os.stat(dst), os.stat(src)
            except OSError:
                continue
            if (ps.st_dev, ps.st_ino) == (ss.st_dev, ss.st_ino):
                continue                                    # still the very same file
            if ps.st_size == ss.st_size and int(ps.st_mtime) == int(ss.st_mtime):
                continue                                    # an earlier fallback copy
            if ps.st_mtime <= ss.st_mtime + 1:
                continue                                    # library is newer: library wins
            try:
                if filecmp.cmp(src, dst, shallow=False):    # same bytes, just a newer time
                    same += 1
                    if not dry:
                        relink(src, dst)
                    continue
                if not readable_audio(dst):
                    log(f"  phone copy of {rel} isn't a readable audio file, ignored")
                    continue
                log(f"  phone edit {'would be pulled' if dry else 'pulled'}: {rel}")
                if dry:
                    pulled += 1
                    continue
                keep = os.path.join(backup_root, stamp, os.path.relpath(src, src_root))
                os.makedirs(os.path.dirname(keep), exist_ok=True)
                shutil.copy2(src, keep)                     # the library's old version
                os.chmod(dst, 0o664)
                tmp = os.path.join(os.path.dirname(src), "." + os.path.basename(src) + ".phone-edit")
                if os.path.lexists(tmp):
                    os.remove(tmp)
                os.link(dst, tmp)                           # second name for the phone's file
                os.replace(tmp, src)                        # the library now IS the phone's file
                pulled += 1
            except OSError as e:
                failed += 1
                if failed <= 5:
                    log(f"  could not pull {rel}: {e}")
    if not dry:
        prune_backups(backup_root, 30)
    return pulled, same, failed


def relink(src, dst):
    tmp = dst + ".link-tmp"
    if os.path.lexists(tmp):
        os.remove(tmp)
    os.link(src, tmp)
    os.replace(tmp, dst)


def prune_backups(root, keep_days):
    try:
        days = os.listdir(root)
    except OSError:
        return
    cutoff = datetime.date.today() - datetime.timedelta(days=keep_days)
    for d in days:
        try:
            if datetime.date.fromisoformat(d) < cutoff:
                shutil.rmtree(os.path.join(root, d), ignore_errors=True)
        except ValueError:
            continue


def take_lock(path, wait):
    """One run at a time (the hourly sync and the 10-minute pull share this)."""
    if not path:
        return None
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd = os.open(path, os.O_RDONLY | os.O_CREAT, 0o664)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX if wait else fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(fd)
        return False
    return fd


def mirror(albums, artist_files, chosen, src_root, out_root, dry):
    wanted = set()
    for k in chosen:
        wanted.update(albums[k]["files"])
    for artist in {k[0] for k in chosen}:
        wanted.update(rel for rel, _ in artist_files.get(artist, []))

    # Spell every path the way the phone folder already does, and never put two names that
    # differ only in case into one folder (a phone can't hold both)
    cm = CaseMap(out_root)
    plan, seen = {}, {}
    for rel in sorted(wanted):
        spelled = cm.spell(rel)
        if ci_key(spelled) in seen:
            log(f"  skipped {rel}: only differs in case from {seen[ci_key(spelled)]}")
            continue
        seen[ci_key(spelled)] = rel
        plan[spelled] = rel
    wanted = set(plan)

    linked = copied = removed = failed = 0
    for dst_rel, rel in sorted(plan.items()):
        src, dst = os.path.join(src_root, rel), os.path.join(out_root, dst_rel)
        try:
            ss = os.stat(src)
        except FileNotFoundError:
            continue
        try:
            ds = os.stat(dst)
        except FileNotFoundError:
            ds = None
        if ds and (ds.st_dev, ds.st_ino) == (ss.st_dev, ss.st_ino):
            continue
        if ds and ds.st_size == ss.st_size and int(ds.st_mtime) == int(ss.st_mtime):
            continue                                  # an earlier fallback copy, unchanged
        if dry:
            linked += 1
            continue
        try:
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            if ds:
                os.remove(dst)
            try:
                os.link(src, dst)
                linked += 1
            except OSError:
                shutil.copy2(src, dst)
                copied += 1
        except OSError as e:
            # one bad folder (wrong owner, say) must not stop the rest of the sync
            failed += 1
            if failed <= 5:
                log(f"  could not write {dst_rel}: {e}")
            continue

    if os.path.isdir(out_root):
        for dirpath, _dirs, files in os.walk(out_root, topdown=False):
            reldir = os.path.relpath(dirpath, out_root)
            if reldir != "." and reldir.split(os.sep)[0].startswith("."):
                continue                              # .stfolder, .stversions, .stignore...
            for f in files:
                rel = os.path.normpath(os.path.join(reldir, f))
                if reldir == "." and f.startswith("."):
                    continue
                if rel not in wanted:
                    removed += 1
                    if not dry:
                        os.remove(os.path.join(dirpath, f))
            if reldir != "." and not dry:
                try:
                    os.rmdir(dirpath)                 # only succeeds when empty
                except OSError:
                    pass
    return linked, copied, removed, failed


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--dry-run", action="store_true", help="show what would change, change nothing")
    ap.add_argument("--pull-only", action="store_true",
                    help="only carry edits made on the phone back into the library (no Last.fm, no re-selection)")
    args = ap.parse_args()
    load_env()

    music = os.environ["PHONE_SYNC_MUSIC"].rstrip("/")
    out_root = os.environ["PHONE_SYNC_OUT"].rstrip("/")
    budget = float(os.environ.get("PHONE_SYNC_BUDGET_GB", "100")) * GIB
    top_share = float(os.environ.get("PHONE_SYNC_TOP_SHARE", "0.6"))
    sticky = float(os.environ.get("PHONE_SYNC_STICKY", "1.25"))

    lock_path = os.environ.get("PHONE_SYNC_LOCK") if not args.dry_run else None
    backup_root = os.environ.get("PHONE_SYNC_BACKUPS", "/var/lib/phone-music-sync/replaced")
    lock = take_lock(lock_path, wait=not args.pull_only)
    if lock is False:
        log("Another run is in progress; nothing to do.")
        return 0

    if not os.path.isdir(music) or not os.listdir(music):
        log("The library folder is empty or missing (drive not mounted?). Leaving the phone folder alone.")
        return 1
    # Edits from the phone first, so a re-selection can never overwrite them
    pulled, same, pfailed = pull_phone_edits(music, out_root, backup_root, args.dry_run)
    if pulled or same or pfailed:
        log(f"Phone edits: {pulled} {'would be ' if args.dry_run else ''}pulled into the library"
            f"{f', {same} identical copies re-linked' if same else ''}"
            f"{f', {pfailed} failed' if pfailed else ''}.")
    if args.pull_only:
        return 1 if pfailed else 0

    albums, artist_files = scan_library(music)
    if not albums:
        log("No albums found in the library (drive not mounted?). Leaving the phone folder alone.")
        return 1
    try:
        plays, unmatched, fetched = fetch_plays(albums)
    except Exception as e:                            # never prune on a failed lookup
        log(f"Could not read play counts from Last.fm ({e!r}). Leaving the phone folder alone.")
        return 1
    if not plays:
        if fetched == 0:
            log("Last.fm sent no albums at all: your listening activity is private, or your "
                "scrobbles carry no album name. Leaving the phone folder alone.")
        else:
            log(f"Last.fm sent {fetched} albums but none match a folder in the library. "
                "Most played ones, and some library folders to compare against:")
            for artist, name, n in unmatched[:8]:
                log(f"    last.fm: {n:>5} plays  {artist} / {name}")
            for artist, album in sorted(albums)[:8]:
                log(f"    library: {artist} / {album}")
            log("Leaving the phone folder alone.")
        return 1

    current = current_set(out_root)
    chosen, used, why = choose(albums, plays, current, budget, top_share, sticky)
    if not chosen:
        log("Nothing selected. Leaving the phone folder alone.")
        return 1

    n_top = sum(1 for k in chosen if why[k] == "top")
    log(f"{len(chosen)} albums, {used / GIB:.1f} GiB of {budget / GIB:.0f} GiB "
        f"({n_top} picked for plays, {len(chosen) - n_top} for being new). "
        f"Library: {len(albums)} albums, {sum(a['size'] for a in albums.values()) / GIB:.0f} GiB.")
    if unmatched:
        log(f"  {len(unmatched)} Last.fm albums have no folder in the library; the most played:")
        for artist, name, n in unmatched[:10]:
            log(f"    {n:>5} plays  {artist} / {name}")
    for sign, keys in (("+", sorted(chosen - current)), ("-", sorted(current - chosen))):
        for k in keys[:40]:
            size = albums[k]["size"] / GIB if k in albums else 0
            log(f"  {sign} {k[0]} / {k[1]}  ({size:.2f} GiB{', ' + why[k] if k in why else ''})")
        if len(keys) > 40:
            log(f"  {sign} ... and {len(keys) - 40} more")

    linked, copied, removed, failed = mirror(albums, artist_files, chosen, music, out_root, args.dry_run)
    verb = "would be" if args.dry_run else "were"
    log(f"Files {verb}: {linked} linked, {copied} copied, {removed} removed.")
    if failed:
        log(f"{failed} file(s) could not be written (first ones listed above); "
            f"check the owner of those folders in {out_root}.")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

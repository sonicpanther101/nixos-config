#!/usr/bin/env python3
"""
bulk_shaper.py - keep qBittorrent and slskd from crowding everyone else off the internet.

The server can't see what the phones and laptops in the house are doing, but it can see
the one thing that gives it away: when somebody saturates the fibre link, ping times to
the internet climb (the queue in the router fills up). So:

  * Everything qBittorrent and slskd send or receive over the internet (not the LAN) is
    put in a "bulk" class with its own speed cap. Everything else on the server (Jellyfin,
    Nextcloud, updates, ping ...) is untouched. Both apps share ONE cap, per direction.
  * Every couple of seconds the latency to a few public servers is compared with the
    best latency seen recently. If it is well above that, the bulk cap is cut (x0.8). If
    the link looks healthy and the apps are using their allowance, the cap creeps back up
    towards the maximum. So the apps use up to the maximum while the house is quiet, and
    back off towards the minimum while somebody else is busy.

How it works: nftables marks packets owned by the apps' users, tc (HTB + fq_codel) shapes
the marked class on the network card (upload) and, through an IFB device, on the way in
(download; the mark is carried over on the connection, so replies are recognised).

    bulk_shaper.py run        set everything up, then adjust the caps until stopped
    bulk_shaper.py teardown   remove all of it (also done by systemd when the unit stops)
    bulk_shaper.py status     show the current caps, bulk throughput and latency
    bulk_shaper.py history [hours]   list the "busy periods" (somebody else was using the
                                     internet and the apps were held back), default 24 hours

Logs (BULK_LOG_DIR, /var/log/bulk-shaper on the server, readable by everyone)
    journalctl -u bulk-shaper     every cap change, plus a line when a busy period starts
                                  and another, with a summary, when it ends
    episodes.jsonl                one line per finished busy period (what `history` reads)
    samples.csv                   latency, caps and app speeds every few seconds (and at
                                  every change of link state), for graphing or digging
    Each file is moved to <file>.1 when it gets big, so they never fill the disk.

Environment (set by packages/bulk-shaper.nix)
    BULK_IFACE          network card the internet comes in on
    BULK_USERS          comma separated users whose traffic is "bulk"
    BULK_MAX_DOWN_MBIT / BULK_MAX_UP_MBIT   the most the apps may use (cap while quiet)
    BULK_MIN_DOWN_MBIT / BULK_MIN_UP_MBIT   the least they are squeezed to (while busy)
    BULK_LINE_MBIT      speed of the network card (1000 for gigabit)
    BULK_REFLECTORS     space separated hosts pinged to measure latency
    BULK_BAD_MS         latency this far above normal = somebody is using the link (default 25)
    BULK_GOOD_MS        latency this close to normal = link is idle enough (default 10)
    BULK_INTERVAL       seconds between adjustments (default 2)
    BULK_LOG_DIR        where episodes.jsonl and samples.csv go (empty = don't write them)
    BULK_LOG_INTERVAL   seconds between rows in samples.csv (default 10)
"""
import json
import os
import re
import signal
import statistics
import subprocess
import sys
import threading
import time

IFB = "ifb-bulk"            # virtual card that incoming traffic is redirected through
TABLE = "bulk_shaper"       # our own nftables table (separate from the NixOS firewall)
MARK = 2                    # packet/connection mark meaning "bulk"
BULK_CLASS = "1:20"
STATE_FILE = "/run/bulk-shaper/state.json"

EPISODE_GRACE = 30          # a busy period is over after this many seconds without a "busy" reading
SAMPLES_MAX = 10_000_000    # bytes before samples.csv is moved to samples.csv.1
EPISODES_MAX = 1_000_000    # same for episodes.jsonl
SAMPLES_HEADER = "time,state,rtt_ms,normal_ms,over_ms,down_cap_mbit,up_cap_mbit,down_mbit,up_mbit"

# Addresses that never leave the house: not counted as bulk, so the web UIs stay fast.
LAN4 = "10.0.0.0/8, 172.16.0.0/12, 192.168.0.0/16, 127.0.0.0/8, 169.254.0.0/16"
LAN6 = "fc00::/7, fe80::/10, ::1"


class Config:
    def __init__(self):
        e = os.environ
        self.iface = e["BULK_IFACE"]
        self.users = [u for u in e["BULK_USERS"].split(",") if u]
        self.max_down = int(float(e["BULK_MAX_DOWN_MBIT"]) * 1000)   # all rates in kbit/s
        self.max_up = int(float(e["BULK_MAX_UP_MBIT"]) * 1000)
        self.min_down = int(float(e["BULK_MIN_DOWN_MBIT"]) * 1000)
        self.min_up = int(float(e["BULK_MIN_UP_MBIT"]) * 1000)
        self.line = int(float(e.get("BULK_LINE_MBIT", "1000")) * 1000)
        self.reflectors = e.get("BULK_REFLECTORS", "1.1.1.1 8.8.8.8 9.9.9.9").split()
        self.bad_ms = float(e.get("BULK_BAD_MS", "25"))
        self.good_ms = float(e.get("BULK_GOOD_MS", "10"))
        self.interval = float(e.get("BULK_INTERVAL", "2"))
        self.log_dir = e.get("BULK_LOG_DIR", "")
        self.sample_every = float(e.get("BULK_LOG_INTERVAL", "10"))


def log(msg):
    print(msg, flush=True)


# ─── log files ───────────────────────────────────────────────────────────────
def stamp(t=None):
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(t))


def fmt_dur(seconds):
    s = int(round(seconds))
    h, rest = divmod(s, 3600)
    m, s = divmod(rest, 60)
    if h:
        return f"{h}h {m:02d}m"
    return f"{m}m {s:02d}s" if m else f"{s}s"


_warned = set()


def write_log(path, line, max_bytes, header=None):
    """Append one line to a log file. Past max_bytes the file is moved to <file>.1 (replacing
    the previous .1) and a new one is started. A problem writing never stops the shaping."""
    try:
        try:
            if os.path.getsize(path) >= max_bytes:
                os.replace(path, path + ".1")
        except FileNotFoundError:
            pass
        fresh = not os.path.exists(path)
        with open(path, "a") as f:
            if fresh and header:
                f.write(header + "\n")
            f.write(line + "\n")
    except OSError as e:
        if path not in _warned:
            _warned.add(path)
            log(f"bulk-shaper: can't write {path}: {e}")


def log_sample(cfg, state, rtt, base, delta, caps, load):
    def f(v, nd=1):
        return "" if v is None else f"{v:.{nd}f}"
    row = ",".join([stamp(), state, f(rtt), f(base), f(delta), f(caps["down"] / 1000, 0),
                    f(caps["up"] / 1000, 0), f(load["down"] / 1000), f(load["up"] / 1000)])
    write_log(os.path.join(cfg.log_dir, "samples.csv"), row, SAMPLES_MAX, SAMPLES_HEADER)


def log_episode(cfg, ep):
    write_log(os.path.join(cfg.log_dir, "episodes.jsonl"), json.dumps(ep), EPISODES_MAX)


def read_episodes(log_dir):
    """Every finished busy period on disk, oldest first."""
    found = []
    for name in ("episodes.jsonl.1", "episodes.jsonl"):
        try:
            with open(os.path.join(log_dir, name)) as f:
                for line in f:
                    try:
                        found.append(json.loads(line))
                    except ValueError:
                        pass            # half-written line: skip it
        except OSError:
            pass
    return found


class Episodes:
    """Groups the readings into \"busy periods\": stretches of time in which somebody saturated
    the link. A period starts at the first \"busy\" reading and is over once `grace` seconds
    pass without another one (the shaper's own cuts bring the latency back down, so busy
    readings come in bursts rather than as one unbroken run)."""

    def __init__(self, interval, grace=EPISODE_GRACE):
        self.interval = interval
        self.grace = grace
        self.cur = None

    def update(self, now, state, delta, base, caps, load):
        """caps and load are {"down": kbit/s, "up": kbit/s}. Returns (started, finished):
        the summary of a period that has just begun and of one that has just ended (or None)."""
        started = finished = None
        c = self.cur
        if c and state in ("ok", "quiet") and now - c["last_busy"] >= self.grace:
            finished = self.summary(c)
            self.cur = c = None
        if state == "busy" and c is None:
            c = self.cur = {"start": now, "last_busy": now, "base_ms": base, "committed": None,
                            "agg": {"n": 0, "busy": 0, "peak": 0.0, "low_down": caps["down"],
                                    "low_up": caps["up"], "sum_down": 0.0, "sum_up": 0.0}}
            started = {"start": now, "base_ms": base, "over_ms": delta}
        if c and state != "unknown":
            a = c["agg"]
            a["n"] += 1
            a["peak"] = max(a["peak"], delta)
            a["low_down"] = min(a["low_down"], caps["down"])
            a["low_up"] = min(a["low_up"], caps["up"])
            a["sum_down"] += load["down"]
            a["sum_up"] += load["up"]
            if state == "busy":
                a["busy"] += 1
                c["last_busy"] = now
                c["committed"] = dict(a)    # numbers up to the last busy reading only, so
                                            # the quiet tail of the grace time doesn't dilute them
        return started, finished

    def summary(self, c):
        a = c["committed"]
        return {
            "start": c["start"], "end": c["last_busy"],
            "seconds": c["last_busy"] - c["start"] + self.interval,
            "busy_pct": round(100 * a["busy"] / a["n"]),
            "peak_over_ms": round(a["peak"], 1), "normal_ms": round(c["base_ms"], 1),
            "low_down_mbit": round(a["low_down"] / 1000), "low_up_mbit": round(a["low_up"] / 1000),
            "avg_down_mbit": round(a["sum_down"] / a["n"] / 1000, 1),
            "avg_up_mbit": round(a["sum_up"] / a["n"] / 1000, 1),
        }

    def ongoing(self):
        c = self.cur
        return self.summary(c) if c and c["committed"] else None

    def close(self):
        """The shaper is stopping: end any period in progress."""
        c, self.cur = self.cur, None
        return self.summary(c) if c and c["committed"] else None


def describe_episode(ep):
    return (f"{fmt_dur(ep['seconds'])}, busy {ep['busy_pct']}% of the time, worst +{ep['peak_over_ms']:.0f} ms "
            f"over normal {ep['normal_ms']:.0f} ms; apps held down to {ep['low_down_mbit']}/"
            f"{ep['low_up_mbit']} Mbit (down/up), averaging {ep['avg_down_mbit']:.0f}/{ep['avg_up_mbit']:.0f}")


def sh(*cmd, check=True):
    r = subprocess.run(cmd, capture_output=True, text=True)
    if check and r.returncode != 0:
        raise RuntimeError(f"{' '.join(cmd)} failed: {(r.stderr or r.stdout).strip()}")
    return r


# ─── set up / tear down ──────────────────────────────────────────────────────
def kbit(n):
    return f"{int(n)}kbit"


def build_htb(dev, lo, hi, line):
    """Two classes: 1:10 everything else (first in line), 1:20 bulk (last, capped)."""
    sh("tc", "qdisc", "add", "dev", dev, "root", "handle", "1:", "htb", "default", "10")
    sh("tc", "class", "add", "dev", dev, "parent", "1:", "classid", "1:1",
       "htb", "rate", kbit(line), "ceil", kbit(line))
    sh("tc", "class", "add", "dev", dev, "parent", "1:1", "classid", "1:10",
       "htb", "rate", kbit(line - lo), "ceil", kbit(line), "prio", "0")
    sh("tc", "class", "add", "dev", dev, "parent", "1:1", "classid", BULK_CLASS,
       "htb", "rate", kbit(lo), "ceil", kbit(hi), "prio", "7")
    sh("tc", "qdisc", "add", "dev", dev, "parent", "1:10", "handle", "10:", "fq_codel")
    sh("tc", "qdisc", "add", "dev", dev, "parent", BULK_CLASS, "handle", "20:", "fq_codel")
    sh("tc", "filter", "add", "dev", dev, "parent", "1:", "protocol", "all", "prio", "1",
       "handle", str(MARK), "fw", "classid", BULK_CLASS)


def set_cap(dev, lo, cap):
    sh("tc", "class", "change", "dev", dev, "parent", "1:1", "classid", BULK_CLASS,
       "htb", "rate", kbit(lo), "ceil", kbit(cap), "prio", "7")


def teardown():
    cfg_iface = os.environ.get("BULK_IFACE")
    if cfg_iface:
        sh("tc", "qdisc", "del", "dev", cfg_iface, "root", check=False)
        sh("tc", "qdisc", "del", "dev", cfg_iface, "ingress", check=False)
    sh("ip", "link", "del", IFB, check=False)
    sh("nft", "delete", "table", "inet", TABLE, check=False)
    try:
        os.remove(STATE_FILE)
    except FileNotFoundError:
        pass


def setup(cfg):
    teardown()
    uids = ", ".join(str(int(sh("id", "-u", u).stdout)) for u in cfg.users)

    # Mark the apps' internet traffic, on the packet (for the upload shaper) and on the
    # connection (so the replies coming back in can be recognised on the way in).
    ruleset = f"""
table inet {TABLE} {{
  chain mark_out {{
    type filter hook output priority mangle; policy accept;
    meta nfproto ipv4 ip daddr {{ {LAN4} }} return
    meta nfproto ipv6 ip6 daddr {{ {LAN6} }} return
    meta skuid {{ {uids} }} meta mark set {MARK} ct mark set {MARK}
  }}
}}
"""
    r = subprocess.run(["nft", "-f", "-"], input=ruleset, capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(f"nft failed: {r.stderr.strip()}")

    # Upload: shape on the card itself.
    build_htb(cfg.iface, cfg.min_up, cfg.max_up, cfg.line)

    # Download: redirect everything arriving on the card through the IFB device, restoring
    # the connection mark first, and shape it there.
    sh("ip", "link", "add", IFB, "type", "ifb")
    sh("ip", "link", "set", IFB, "up")
    build_htb(IFB, cfg.min_down, cfg.max_down, cfg.line)
    sh("tc", "qdisc", "add", "dev", cfg.iface, "handle", "ffff:", "ingress")
    sh("tc", "filter", "add", "dev", cfg.iface, "parent", "ffff:", "protocol", "all",
       "prio", "10", "u32", "match", "u32", "0", "0",
       "action", "connmark", "action", "mirred", "egress", "redirect", "dev", IFB)


# ─── measuring ───────────────────────────────────────────────────────────────
def parse_ping(output):
    """Average round trip in ms from iputils' summary line, or None."""
    m = re.search(r"min/avg/max\S* = [\d.]+/([\d.]+)/", output)
    return float(m.group(1)) if m else None


def probe(hosts, count=4, gap=0.25):
    """Median of the average latency to each host, pinged in parallel (about 1 second)."""
    procs = [subprocess.Popen(["ping", "-n", "-q", "-c", str(count), "-i", str(gap), "-W", "1", h],
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
             for h in hosts]
    values = []
    for p in procs:
        try:
            out, _ = p.communicate(timeout=count * gap + 5)
        except subprocess.TimeoutExpired:
            p.kill()
            continue
        v = parse_ping(out)
        if v is not None:
            values.append(v)
    return statistics.median(values) if values else None


def class_bytes(dev):
    """Bytes the bulk class has sent so far on this device."""
    out = sh("tc", "-j", "-s", "class", "show", "dev", dev).stdout
    for c in json.loads(out):
        if c.get("handle") == BULK_CLASS:
            return int(c.get("bytes", c.get("stats", {}).get("bytes", 0)))
    return 0


# ─── deciding ────────────────────────────────────────────────────────────────
def classify(delta_ms, bad_ms, good_ms):
    if delta_ms > bad_ms:
        return "busy"       # somebody is using the link: back off
    if delta_ms < good_ms:
        return "quiet"      # room to spare
    return "ok"


def next_cap(cap, lo, hi, load, state, decrease=0.8, increase=10_000):
    """New cap (kbit/s) for one direction.
    Cut it when the link is busy and the apps are really using a good part of it; raise it
    when the link is quiet and the apps are pressing against it. Otherwise leave it."""
    if state == "busy" and load >= 0.5 * cap:
        return max(lo, int(cap * decrease))
    if state == "quiet" and load >= 0.7 * cap:
        return min(hi, cap + increase)
    return cap


def run(cfg):
    setup(cfg)
    stop = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())

    caps = {"down": cfg.max_down, "up": cfg.max_up}
    bounds = {"down": (cfg.min_down, cfg.max_down), "up": (cfg.min_up, cfg.max_up)}
    dev = {"down": IFB, "up": cfg.iface}
    last = {d: (time.monotonic(), class_bytes(dev[d])) for d in dev}
    base = None
    episodes = Episodes(cfg.interval)
    last_state, last_sample = None, 0.0
    log(f"bulk-shaper: {', '.join(cfg.users)} on {cfg.iface}; down {cfg.min_down // 1000}-"
        f"{cfg.max_down // 1000} Mbit, up {cfg.min_up // 1000}-{cfg.max_up // 1000} Mbit")
    if cfg.log_dir:
        try:
            os.makedirs(cfg.log_dir, exist_ok=True)
        except OSError as e:
            log(f"bulk-shaper: can't create {cfg.log_dir}: {e}")
        log(f"bulk-shaper: history in {cfg.log_dir} (run `bulk-shaper history`)")

    while not stop.is_set():
        started = time.monotonic()
        try:
            rtt = probe(cfg.reflectors)
            load = {}
            for d in dev:
                now, total = time.monotonic(), class_bytes(dev[d])
                t0, b0 = last[d]
                load[d] = (total - b0) * 8 / 1000 / max(now - t0, 0.001)   # kbit/s
                last[d] = (now, total)

            state, delta = "unknown", 0.0
            if rtt is not None:
                if base is None or rtt < base:
                    base = rtt                      # best latency seen: the "empty link" figure
                delta = rtt - base
                state = classify(delta, cfg.bad_ms, cfg.good_ms)
                if state != "busy":
                    base += (rtt - base) * 0.01     # let it drift up slowly if routes change

            for d in dev:
                new = next_cap(caps[d], *bounds[d], load[d], state)
                if new != caps[d]:
                    set_cap(dev[d], bounds[d][0], new)
                    if abs(new - caps[d]) >= 0.05 * bounds[d][1] or new in bounds[d]:
                        log(f"{d} cap {caps[d] // 1000} -> {new // 1000} Mbit "
                            f"(link {state}, +{delta:.0f} ms over {base:.0f} ms)")
                    caps[d] = new

            now = time.time()
            started, finished = episodes.update(now, state, delta, base, caps, load)
            if started:
                log(f"busy period started: +{started['over_ms']:.0f} ms over normal "
                    f"{started['base_ms']:.0f} ms; apps at {load['down'] / 1000:.0f}/"
                    f"{load['up'] / 1000:.0f} Mbit (down/up) under caps {caps['down'] // 1000}/"
                    f"{caps['up'] // 1000}")
            if finished:
                log(f"busy period over: {describe_episode(finished)}")
                if cfg.log_dir:
                    log_episode(cfg, finished)
            if cfg.log_dir and (state != last_state or now - last_sample >= cfg.sample_every):
                log_sample(cfg, state, rtt, base, delta, caps, load)
                last_sample = now
            last_state = state

            os.makedirs(os.path.dirname(STATE_FILE), exist_ok=True)
            with open(STATE_FILE, "w") as f:
                json.dump({
                    "state": state,
                    "rtt_ms": rtt, "baseline_ms": base,
                    "down_cap_mbit": caps["down"] / 1000, "up_cap_mbit": caps["up"] / 1000,
                    "down_now_mbit": load["down"] / 1000, "up_now_mbit": load["up"] / 1000,
                    "updated": time.time(),
                    "busy_period": episodes.ongoing(),
                }, f)
        except Exception as e:      # a hiccup (card down, ping failed): keep the caps, retry
            log(f"bulk-shaper: {e}")
            stop.wait(5)
        stop.wait(max(0.0, cfg.interval - (time.monotonic() - started)))

    final = episodes.close()
    if final:
        log(f"busy period cut short by stopping: {describe_episode(final)}")
        if cfg.log_dir:
            log_episode(cfg, final)
    log("bulk-shaper: stopping")


def status():
    try:
        with open(STATE_FILE) as f:
            s = json.load(f)
    except FileNotFoundError:
        print("bulk-shaper is not running (no state file).")
        return 1
    age = time.time() - s["updated"]
    rtt = "?" if s["rtt_ms"] is None else f"{s['rtt_ms']:.0f} ms"
    base = "?" if s["baseline_ms"] is None else f"{s['baseline_ms']:.0f} ms"
    print(f"link:     {s['state']}   (latency {rtt}, normal {base}; updated {age:.0f}s ago)")
    print(f"download: {s['down_now_mbit']:.1f} Mbit/s of a {s['down_cap_mbit']:.0f} Mbit cap")
    print(f"upload:   {s['up_now_mbit']:.1f} Mbit/s of a {s['up_cap_mbit']:.0f} Mbit cap")
    ep = s.get("busy_period")
    if ep:
        print(f"busy period in progress since {time.strftime('%H:%M:%S', time.localtime(ep['start']))}: "
              f"{describe_episode(ep)}")
    print("(`bulk-shaper history` lists the earlier busy periods)")
    return 0


def history(hours):
    log_dir = os.environ.get("BULK_LOG_DIR", "")
    if not log_dir:
        print("No log folder configured (BULK_LOG_DIR is empty).")
        return 1
    cutoff = time.time() - hours * 3600
    eps = [e for e in read_episodes(log_dir) if e["end"] >= cutoff]
    shown = f"{hours:g} hours" if hours != 1 else "hour"
    if not eps:
        print(f"No busy periods in the last {shown}: nobody else saturated the internet "
              f"while the shaper was running.")
        return 0
    print(f"Busy periods in the last {shown} (somebody else was using the internet):\n")
    print(f"{'started':<21}{'lasted':>8}{'busy':>6}  {'worst latency':<18}{'apps held to':<16}apps averaged")
    print(f"{'':<21}{'':>8}{'':>6}  {'':<18}{'down/up Mbit':<16}down/up Mbit")
    for e in eps:
        when = time.strftime("%a %d %b %H:%M:%S", time.localtime(e["start"]))
        worst = f"+{e['peak_over_ms']:.0f} ms (on {e['normal_ms']:.0f})"
        print(f"{when:<21}{fmt_dur(e['seconds']):>8}{str(e['busy_pct']) + '%':>6}  {worst:<18}"
              f"{str(e['low_down_mbit']) + ' / ' + str(e['low_up_mbit']):<16}"
              f"{e['avg_down_mbit']:.0f} / {e['avg_up_mbit']:.0f}")
    total = sum(e["seconds"] for e in eps)
    print(f"\n{len(eps)} busy period{'s' if len(eps) != 1 else ''}, {fmt_dur(total)} in total.")
    print(f"Raw numbers: {os.path.join(log_dir, 'samples.csv')}   Live: journalctl -u bulk-shaper -f")
    return 0


def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else "status"
    if cmd == "run":
        run(Config())
    elif cmd == "teardown":
        teardown()
    elif cmd == "status":
        sys.exit(status())
    elif cmd == "history":
        try:
            hours = float(sys.argv[2]) if len(sys.argv) > 2 else 24.0
        except ValueError:
            sys.exit("usage: bulk-shaper history [hours]")
        sys.exit(history(hours))
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main()

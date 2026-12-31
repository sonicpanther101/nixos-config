#!/usr/bin/env python3
"""netlog: record this machine's network use, and report it for any period.

  netlog [when] [-b SIZE]        report for this machine (default: today)
  netlog server [when]           the server's report (over SSH)
  netlog both [when]             this machine, then the server

when (combine a day with a time of day):
  days    today, yesterday, mon..sun (the latest one), 28/12, 2026-12-28,
          week (last 7 days), "28/12 to 30/12"
  times   morning (6-12), afternoon (12-18), evening (18-24), night (0-6),
          "last night", 7pm-10pm, 19:00-22:30, 8pm (an hour each side)
  recent  90m, 3h, 2d
  -b      block size, e.g. 15m, 1h, 3h, 1d
"""
import datetime as dt
import json
import os
import re
import shlex
import signal
import socket
import statistics
import subprocess
import sys
import time

LOG_DIR = os.environ.get("NETLOG_DIR", "/var/log/netlog")
KEEP_DAYS = int(os.environ.get("NETLOG_KEEP_DAYS", "180"))
BLOCK_HOURS = float(os.environ.get("NETLOG_BLOCK_HOURS", "3"))
HEAVY_DOWN = float(os.environ.get("NETLOG_HEAVY_DOWN", "50"))
HEAVY_UP = float(os.environ.get("NETLOG_HEAVY_UP", "10"))
SLOW_MS = float(os.environ.get("NETLOG_SLOW_MS", "25"))
INTERVAL = 10
REFLECTORS = ["1.1.1.1", "8.8.8.8", "9.9.9.9"]
COUNTERS = ["net_down", "net_up", "lan_down", "lan_up"]

LAN4 = "10.0.0.0/8, 100.64.0.0/10, 127.0.0.0/8, 169.254.0.0/16, 172.16.0.0/12, 192.168.0.0/16, 224.0.0.0/4, 255.255.255.255"
LAN6 = "::1, fc00::/7, fe80::/10, ff00::/8"
# Only real network cards are counted (not lo, Tailscale or VM bridges, which would count twice)
CARDS = ["en*", "wl*", "eth*"]


def ruleset():
    jumps = lambda key, chain: "\n".join(f'    {key} "{c}" jump {chain}' for c in CARDS)
    counters = "\n".join(f"  counter {c} {{ }}" for c in COUNTERS)
    return f"""
table inet netlog {{
{counters}
  chain rx {{
    ip saddr {{ {LAN4} }} counter name lan_down return
    ip6 saddr {{ {LAN6} }} counter name lan_down return
    counter name net_down
  }}
  chain tx {{
    ip daddr {{ {LAN4} }} counter name lan_up return
    ip6 daddr {{ {LAN6} }} counter name lan_up return
    counter name net_up
  }}
  chain incoming {{
    type filter hook prerouting priority -150; policy accept;
{jumps("iifname", "rx")}
  }}
  chain outgoing {{
    type filter hook postrouting priority 150; policy accept;
{jumps("oifname", "tx")}
  }}
}}
"""


# ─── recording ───────────────────────────────────────────────────────────────
def read_counters():
    r = subprocess.run(["nft", "-j", "list", "counters", "table", "inet", "netlog"],
                       capture_output=True, text=True)
    if r.returncode != 0:            # first start, or something flushed the firewall
        subprocess.run(["nft", "-f", "-"], input=ruleset(), text=True, check=True)
        return None
    found = {x["counter"]["name"]: x["counter"]["bytes"]
             for x in json.loads(r.stdout)["nftables"] if "counter" in x}
    return [found[c] for c in COUNTERS]


def ping():
    procs = [subprocess.Popen(["ping", "-n", "-c", "1", "-W", "1", h], text=True,
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) for h in REFLECTORS]
    times = []
    for p in procs:
        m = re.search(r"time=([\d.]+)", p.communicate()[0])
        if m:
            times.append(float(m.group(1)))
    return f"{statistics.median(times):.1f}" if times else ""


def prune():
    oldest = f"{dt.date.today() - dt.timedelta(days=KEEP_DAYS)}.csv"
    for name in os.listdir(LOG_DIR):
        if re.fullmatch(r"\d{4}-\d\d-\d\d\.csv", name) and name < oldest:
            os.remove(os.path.join(LOG_DIR, name))


def run():
    os.makedirs(LOG_DIR, exist_ok=True)
    last, last_time, day = read_counters(), time.time(), None
    while True:
        time.sleep(INTERVAL)
        now_counts, now = read_counters(), time.time()
        secs = now - last_time
        # skip the gap after suspend, a clock jump or a counter reset
        if last and now_counts and 0 < secs < 3 * INTERVAL:
            used = [b - a for a, b in zip(last, now_counts)]
            if min(used) >= 0:
                today = dt.date.fromtimestamp(now)
                if today != day:
                    day = today
                    prune()
                with open(os.path.join(LOG_DIR, f"{today}.csv"), "a") as f:
                    f.write(",".join([f"{now:.0f}", f"{secs:.2f}", *map(str, used), ping()]) + "\n")
        last, last_time = now_counts, now


# ─── picking the period ──────────────────────────────────────────────────────
DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
PARTS = {"night": (0, 6), "morning": (6, 12), "afternoon": (12, 18), "evening": (18, 24), "tonight": (18, 24)}
TIME = r"(\d{1,2})(?::(\d\d))?(am|pm)?"


def parse_day(word, today):
    if word == "today":
        return today
    if word == "yesterday":
        return today - dt.timedelta(1)
    for i, d in enumerate(DAYS):
        if re.fullmatch(d + r"(s|nes|rs|ur)?(day)?", word):
            return today - dt.timedelta((today.weekday() - i) % 7)
    if re.fullmatch(r"\d{4}-\d\d-\d\d", word):
        return dt.date.fromisoformat(word)
    m = re.fullmatch(r"(\d{1,2})/(\d{1,2})(?:/(\d{4}))?", word)      # day/month
    if m:
        d, mon, year = int(m[1]), int(m[2]), m[3]
        date = dt.date(int(year or today.year), mon, d)
        return date.replace(year=date.year - 1) if not year and date > today else date
    return None


def clock(hour, minute, half):
    h = int(hour)
    if half:
        h = h % 12 + (12 if half == "pm" else 0)
    minutes = h * 60 + int(minute or 0)
    if minutes > 24 * 60:
        raise ValueError(f"no such time: {hour}:{minute or '00'}")
    return minutes


def parse_when(words, now):
    """-> list of (start, end) datetimes"""
    text = " ".join(words).lower()
    today = now.date()
    m = re.fullmatch(r"(?:last )?(\d+) ?([mhd])", text)
    if m:
        unit = {"m": "minutes", "h": "hours", "d": "days"}[m[2]]
        return [(now - dt.timedelta(**{unit: int(m[1])}), now)]
    at = lambda day, mins: dt.datetime.combine(day, dt.time()) + dt.timedelta(minutes=mins)
    if "last night" in text:
        return [(at(today, -6 * 60), at(today, 6 * 60))]

    days, window, is_range = [], None, False
    for word in text.split():
        day = parse_day(word, today)
        span = re.fullmatch(TIME + "-" + TIME, word)
        single = re.fullmatch(TIME, word)
        if day:
            days.append(day)
        elif word in PARTS:
            window = tuple(h * 60 for h in PARTS[word])
        elif word == "week":
            days += [today - dt.timedelta(6), today]
            is_range = True
        elif word == "to":
            is_range = True
        elif span:
            h1, m1, p1, h2, m2, p2 = span.groups()
            a, b = clock(h1, m1, p1 or p2), clock(h2, m2, p2)
            if not p1 and p2 and a > b:          # "11-1pm" starts in the morning
                a = clock(h1, m1, "am")
            window = (a, b if b > a else b + 24 * 60)
        elif single and (single[2] or single[3]):
            t = clock(*single.groups())
            window = (t - 60, t + 60)
        elif word not in ("this", "last", "past", "at", "on", "around", "from"):
            raise ValueError(f"don't understand '{word}' (try: netlog help)")
    if not days:
        days = [today]
    if is_range and len(days) > 1:
        first, last = min(days), max(days)
        days = [first + dt.timedelta(i) for i in range((last - first).days + 1)]
    lo, hi = window or (0, 24 * 60)
    return [(at(d, lo), at(d, hi)) for d in days]


# ─── reporting ───────────────────────────────────────────────────────────────
def read_day(day):
    rows = []
    try:
        with open(os.path.join(LOG_DIR, f"{day}.csv")) as f:
            for line in f:
                p = line.rstrip("\n").split(",")
                try:
                    rows.append((float(p[0]), float(p[1]), *map(int, p[2:6]),
                                 float(p[6]) if p[6] else None))
                except (ValueError, IndexError):
                    pass                        # half-written line
    except FileNotFoundError:
        pass
    return rows


def load(start, end):
    """Rows between start and end, each with slow (True/False/None) added."""
    out = []
    day = start.date()
    while day <= end.date():
        rows = read_day(day)
        # "normal" ping = the 5th percentile of this day and the one before
        pings = sorted(r[6] for r in rows + read_day(day - dt.timedelta(1)) if r[6] is not None)
        normal = pings[len(pings) // 20] if pings else 0
        for r in rows:
            if start.timestamp() < r[0] <= end.timestamp():
                out.append((*r, None if r[6] is None else r[6] - normal > SLOW_MS))
        day += dt.timedelta(1)
    return out


def totals(rows):
    t = dict(secs=0, down=0, up=0, lan=0, peak_down=0, peak_up=0, slow=0, mine=0, heavy=0, noping=0)
    for _, secs, down, up, lan_down, lan_up, _, slow in rows:
        d, u = down * 8 / secs / 1e6, up * 8 / secs / 1e6
        heavy = d >= HEAVY_DOWN or u >= HEAVY_UP
        t["secs"] += secs
        t["down"] += down
        t["up"] += up
        t["lan"] += lan_down + lan_up
        t["peak_down"] = max(t["peak_down"], d)
        t["peak_up"] = max(t["peak_up"], u)
        t["heavy"] += secs if heavy else 0
        t["slow"] += secs if slow else 0
        t["mine"] += secs if slow and heavy else 0
        t["noping"] += secs if slow is None else 0
    return t


def dur(s):
    s = round(s)
    if s < 60:
        return f"{s}s"
    return f"{s // 60}m" if s < 3600 else f"{s // 3600}h{s % 3600 // 60:02d}m"


def report(periods, block, now):
    host = socket.gethostname()
    print(f"Network log of '{host}'   (made {now:%a %d %b %Y %H:%M})\n")
    print(f"{'':<13}{'':>7}{'internet GB':>14}{'peak Mbit':>13}{'LAN':>7}{'line':>8}{'slow while':>12}")
    print(f"{'time':<13}{'logged':>7}{'down':>7}{'up':>7}{'down':>7}{'up':>6}{'GB':>7}{'slow':>8}{'I was heavy':>12}  verdict")
    everything, possible, heading = [], 0, None
    for start, end in periods:
        end = min(end, now)
        if start >= end:
            continue
        rows = load(start, end)
        everything += rows
        possible += (end - start).total_seconds()
        # blocks line up with the clock (00:00, 03:00, ...)
        midnight = dt.datetime.combine(start.date(), dt.time())
        a = midnight + block * ((start - midnight) // block)
        while a < end:
            lo, hi = max(a, start), min(a + block, end)
            a += block
            t = totals([r for r in rows if lo.timestamp() < r[0] <= hi.timestamp()])
            if block >= dt.timedelta(1):
                label = f"{lo:%a %d %b}"
            else:
                if lo.date() != heading:
                    heading = lo.date()
                    print(f"── {lo:%a %d %b}")
                label = f"{lo:%H:%M}-{hi:%H:%M}"
            if not t["secs"]:
                print(f"{label:<13}{'0%':>7}{'':>55}  not logged")
                continue
            share = min(100, round(100 * t["secs"] / (hi - lo).total_seconds()))
            verdict = (f"OVERLAP {dur(t['mine'])}" if t["mine"] else
                       "slow, not me" if t["slow"] else "line fine")
            print(f"{label:<13}{str(share) + '%':>7}{t['down'] / 1e9:>7.2f}{t['up'] / 1e9:>7.2f}"
                  f"{t['peak_down']:>7.0f}{t['peak_up']:>6.0f}{t['lan'] / 1e9:>7.2f}"
                  f"{dur(t['slow']):>8}{dur(t['mine']):>12}  {verdict}")
    t = totals(everything)
    if not t["secs"]:
        print("\nNothing was logged in this period.")
        return
    print(f"\nLogged {dur(t['secs'])} of {dur(possible)}. "
          f"Internet: {t['down'] / 1e9:.2f} GB down, {t['up'] / 1e9:.2f} GB up.")
    print(f"'{host}' was heavy for {dur(t['heavy'])} ({100 * t['heavy'] / t['secs']:.1f}% of logged time).")
    print(f"The line was slow for {dur(t['slow'])}; '{host}' was heavy for {dur(t['mine'])} of that.")
    if t["noping"]:
        print(f"No ping reply for {dur(t['noping'])} (internet down or unreachable).")
    print(f"\nheavy = {HEAVY_DOWN:g}+ Mbit down or {HEAVY_UP:g}+ Mbit up, averaged over {INTERVAL}s. "
          f"slow = ping {SLOW_MS:g}+ ms above normal.\nOVERLAP = both at once, so this machine may "
          f"have contributed. 'not logged' = off, asleep or logger stopped.")


def main(argv):
    signal.signal(signal.SIGPIPE, signal.SIG_DFL)      # so `netlog week | head` is quiet
    if argv[:1] == ["run"]:
        return run()
    if argv and argv[0] in ("help", "-h", "--help"):
        return print(__doc__)
    if argv and argv[0] in ("server", "both"):
        target, argv = argv[0], argv[1:]
        here = socket.gethostname()
        if target == "both" and here != "server":
            main(argv)
            print("\n" + "=" * 80 + "\n", flush=True)
        if here != "server":
            host = os.environ.get("MY_SERVER_HOST", "100.73.104.32")
            sys.exit(subprocess.run(["ssh", host, shlex.join(["netlog", *argv])]).returncode)
    now = dt.datetime.now()
    block = None
    try:
        if "-b" in argv:
            i = argv.index("-b")
            m = re.fullmatch(r"(\d+)([mhd])", "".join(argv[i + 1:i + 2]))
            if not m or int(m[1]) == 0:
                raise ValueError("-b needs a size such as 15m, 1h or 1d")
            block = dt.timedelta(**{{"m": "minutes", "h": "hours", "d": "days"}[m[2]]: int(m[1])})
            argv = argv[:i] + argv[i + 2:]
        periods = parse_when(argv, now)
    except ValueError as e:
        sys.exit(f"netlog: {e}")
    if block is None:                      # short periods get finer blocks
        longest = max(end - start for start, end in periods)
        block = (dt.timedelta(minutes=15) if longest <= dt.timedelta(hours=3) else
                 dt.timedelta(hours=1) if longest <= dt.timedelta(hours=8) else
                 dt.timedelta(hours=BLOCK_HOURS))
    report(periods, block, now)


if __name__ == "__main__":
    main(sys.argv[1:])

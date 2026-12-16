#!/usr/bin/env python3
"""fuelroute: find the fuel station that is cheapest once detour time is priced in.

    fuelroute "Hamilton" "Taupo"                 # best stop on the way
    fuelroute "Hamilton"                         # one location: round trip
    fuelroute -37.78,175.28 Taupo -f diesel --tank 40 --have 10 --vot 45
    fuelroute serve --host 0.0.0.0 --port 8787   # phone-friendly web page

Stdlib only. Geocoding: Nominatim. Routing: OSRM. Prices: Roadtrip fuel API (prices
reported by Roadtrip drivers; needs a free key in ROADTRIP_API_KEY) or your own JSON file
via --stations.
"""
import argparse
import functools
import gzip
import json
import math
import os
import re
import statistics
import struct
from datetime import datetime
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

UA = "fuelroute/0.2 (personal use)"
ROADTRIP = "https://api.roadtripapp.com/v1/fuel/stations"
NOMINATIM = "https://nominatim.openstreetmap.org/search"
OSRM = "https://router.project-osrm.org"
PHOTON = "https://photon.komoot.io/api/"
NZ_BBOX = "166.0,-47.5,178.7,-34.0"  # minLon,minLat,maxLon,maxLat
ROADTRIP_FUEL = {"91": "petrol", "95": "premium", "98": "premium", "diesel": "diesel"}
UPDATED_KEYS = ("updated_at", "updatedAt", "price_updated_at", "last_updated", "last_changed",
                "price_changed_at", "reported_at", "updated")
KM_PER_DEG = 111.195
STEP_KM = 25  # a price lookup is made every STEP_KM along the route
CACHE_TTL = 30 * 60
MAX_POINTS = 40
MAX_DETAIL = 12  # station detail lookups per search, only when the list has no price dates
ICON_BG, ICON_FG = (15, 118, 110), (255, 255, 255)

_points = {}
_detail = {}
_geo = {}
_sug = {}
_state = {"feed_note": "", "remaining": None, "attribution": "", "plain": False}
_lock = threading.Lock()


class FuelError(Exception):
    pass


# ---------- plumbing ----------

def get_json(url, retries=3):
    last = None
    for i in range(retries):
        try:
            req = urllib.request.Request(url, headers={
                "User-Agent": UA, "Accept": "application/json", "Accept-Encoding": "gzip"})
            with urllib.request.urlopen(req, timeout=30) as r:
                raw = r.read()
            if raw[:2] == b"\x1f\x8b":  # some servers gzip even when not asked to
                raw = gzip.decompress(raw)
            return json.loads(raw.decode("utf-8"))
        except Exception as e:  # noqa: BLE001
            last = e
            time.sleep(1 + i)
    raise FuelError(f"request failed: {url.split('?')[0]} ({last})")


def num(v, default=None):
    if v is None or v == "":
        return default
    return float(v)


def geocode(text):
    text = text.strip()
    m = re.fullmatch(r"(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)", text)
    if m:
        return float(m.group(1)), float(m.group(2))
    key = text.lower()
    if key in _geo:
        return _geo[key]
    q = urllib.parse.urlencode({"q": text, "format": "json", "limit": 1, "countrycodes": "nz"})
    res = get_json(f"{NOMINATIM}?{q}")
    if not res:
        raise FuelError(f"could not find place: {text}")
    time.sleep(1)  # Nominatim policy: max 1 req/s
    _geo[key] = (float(res[0]["lat"]), float(res[0]["lon"]))
    return _geo[key]


def suggest(q, lat=None, lon=None):
    """Address autocomplete (Photon, OpenStreetMap data), biased towards the user's position.

    Photon already favours results near lat/lon. On top of that, results are re-ranked by
    rank + km/50, so a hit 50 km away has to beat a nearby one by a whole place in the
    list. The distance from the user is returned so the page can show it.
    """
    q = q.strip()
    if len(q) < 3:
        return []
    near = lat is not None and lon is not None
    key = (q.lower(), round(lat, 2) if near else None, round(lon, 2) if near else None)
    hit = _sug.get(key)
    if hit and time.time() - hit[0] < 600:
        return hit[1]
    params = {"q": q, "limit": 10, "lang": "en", "bbox": NZ_BBOX}
    if near:
        params.update(lat=lat, lon=lon)
    data = get_json(f"{PHOTON}?{urllib.parse.urlencode(params)}")
    scored, seen = [], set()
    for rank, f in enumerate(data.get("features") or []):
        pr = f.get("properties") or {}
        if pr.get("countrycode") not in (None, "NZ"):
            continue
        lng_, lat_ = f["geometry"]["coordinates"][:2]
        street = " ".join(x for x in (pr.get("housenumber"), pr.get("street")) if x)
        head = pr.get("name") or street
        parts = [head, street if pr.get("name") and street != head else None,
                 pr.get("suburb") or pr.get("district"), pr.get("city") or pr.get("county"),
                 pr.get("state")]
        out_parts = []
        for x in parts:
            if x and (not out_parts or out_parts[-1] != x):
                out_parts.append(x)
        label = ", ".join(out_parts[:4])
        if not label or label in seen:
            continue
        seen.add(label)
        km = haversine((lat, lon), (lat_, lng_)) if near else None
        scored.append((rank + (km / 50 if km is not None else 0),
                       {"label": label, "lat": round(lat_, 5), "lng": round(lng_, 5),
                        "km": None if km is None else round(km, 1)}))
    out = [r for _, r in sorted(scored, key=lambda t: t[0])][:6]
    if len(_sug) > 500:
        _sug.clear()
    _sug[key] = (time.time(), out)
    return out


# ---------- geometry ----------

def haversine(a, b):
    la1, lo1, la2, lo2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    h = math.sin((la2 - la1) / 2) ** 2 + math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2
    return 2 * 6371.0088 * math.asin(math.sqrt(h))


def dist_to_polyline(p, poly):
    """Approx km from point p to a polyline (local flat-earth projection)."""
    k = math.cos(math.radians(p[0])) * KM_PER_DEG

    def xy(q):
        return (q[1] - p[1]) * k, (q[0] - p[0]) * KM_PER_DEG

    if len(poly) == 1:
        x, y = xy(poly[0])
        return math.hypot(x, y)
    best = float("inf")
    ax, ay = xy(poly[0])
    for q in poly[1:]:
        bx, by = xy(q)
        dx, dy = bx - ax, by - ay
        seg = dx * dx + dy * dy
        t = 0.0 if seg == 0 else max(0.0, min(1.0, -(ax * dx + ay * dy) / seg))
        best = min(best, math.hypot(ax + t * dx, ay + t * dy))
        ax, ay = bx, by
    return best


def downsample(poly, min_km=0.3):
    out = [poly[0]]
    for q in poly[1:-1]:
        if haversine(out[-1], q) >= min_km:
            out.append(q)
    if len(poly) > 1:
        out.append(poly[-1])
    return out


# ---------- routing ----------

def route_polyline(a, b, osrm):
    d = get_json(f"{osrm}/route/v1/driving/{a[1]},{a[0]};{b[1]},{b[0]}?overview=full&geometries=geojson")
    if d.get("code") != "Ok":
        raise FuelError(f"routing failed: {d.get('code')} {d.get('message', '')}")
    return [(lat, lng) for lng, lat in d["routes"][0]["geometry"]["coordinates"]]


def detours(origin, dest, stations, osrm):
    """Per station: (extra_seconds, extra_km, km_to_station) via one OSRM table call."""
    pts = [origin, dest] + [(s["lat"], s["lng"]) for s in stations]
    coords = ";".join(f"{p[1]},{p[0]}" for p in pts)
    n = len(stations)
    src = ";".join(str(i) for i in [0] + list(range(2, n + 2)))
    dst = ";".join(str(i) for i in [1] + list(range(2, n + 2)))
    d = get_json(f"{osrm}/table/v1/driving/{coords}?sources={src}&destinations={dst}"
                 "&annotations=duration,distance")
    if d.get("code") != "Ok":
        raise FuelError(f"table lookup failed: {d.get('code')} {d.get('message', '')}")
    dur, dis = d["durations"], d["distances"]
    base_t, base_d = dur[0][0] or 0, dis[0][0] or 0
    out = []
    for k in range(n):
        a_t, a_d, b_t, b_d = dur[0][k + 1], dis[0][k + 1], dur[k + 1][0], dis[k + 1][0]
        if None in (a_t, a_d, b_t, b_d):
            out.append(None)
            continue
        out.append((max(0.0, a_t + b_t - base_t), max(0.0, (a_d + b_d - base_d) / 1000), a_d / 1000))
    return out


# ---------- station sources ----------

class ParamError(FuelError):
    pass


def roadtrip_get(url, params=None):
    key = os.environ.get("ROADTRIP_API_KEY", "").strip()
    if not key:
        raise FuelError("No Roadtrip API key. Get a free one at https://www.roadtripapp.com/developers "
                        "and set ROADTRIP_API_KEY (see modules/server/fuelroute.nix).")
    full = url + ("?" + urllib.parse.urlencode(params) if params else "")
    req = urllib.request.Request(full, headers={
        "User-Agent": UA, "Accept": "application/json", "Authorization": f"Bearer {key}"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            raw, headers = r.read(), r.headers
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "replace")
        try:
            msg = json.loads(body)["error"]["message"]
        except (ValueError, KeyError, TypeError):
            msg = body[:200]
        if e.code in (401, 403):
            raise FuelError(f"Roadtrip rejected the API key: {msg}")
        if e.code == 429:
            raise FuelError("Roadtrip monthly request limit reached; it resets on the 1st.")
        if e.code in (400, 422):
            raise ParamError(f"Roadtrip said: {msg}")
        raise FuelError(f"Roadtrip error {e.code}: {msg}")
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise FuelError(f"could not reach Roadtrip ({e})")
    remaining = headers.get("X-Monthly-Remaining")
    if remaining is not None:
        _state["remaining"] = int(remaining) if remaining.isdigit() else remaining
    data = json.loads(raw.decode("utf-8"))
    if isinstance(data, dict) and data.get("attribution"):
        _state["attribution"] = data["attribution"]
    return data


def parse_roadtrip(data, fuel):
    """Roadtrip list reply -> stations. The price is stored under the fuel the user asked for."""
    out = []
    for s in (data.get("data") if isinstance(data, dict) else data) or []:
        lat, lng = s.get("latitude", s.get("lat")), s.get("longitude", s.get("lng"))
        try:
            amt = float(s.get("price_per_litre"))
        except (TypeError, ValueError):
            continue
        if lat is None or lng is None or amt <= 0:
            continue
        name, brand = s.get("name") or "?", s.get("brand") or ""
        upd = next((s[k] for k in UPDATED_KEYS if s.get(k) not in (None, "")), None)
        out.append({"id": str(s.get("id")), "name": name,
                    "brand": "" if name.lower().startswith(brand.lower()) else brand,
                    "lat": float(lat), "lng": float(lng),
                    "prices": {fuel: (amt * 100 if amt < 10 else amt, upd)}})
    return out


def sample_points(poly, step_km):
    pts, since = [poly[0]], 0.0
    for a, b in zip(poly, poly[1:]):
        since += haversine(a, b)
        if since >= step_km:
            pts.append(b)
            since = 0.0
    if len(poly) > 1 and haversine(pts[-1], poly[-1]) > step_km / 3:
        pts.append(poly[-1])
    return pts


def fetch_point(pt, radius, fuel, debug=False):
    key = (round(pt[0], 2), round(pt[1], 2), radius, fuel)
    now = time.time()
    with _lock:
        hit = _points.get(key)
    if hit and now - hit[0] < CACHE_TTL:
        return hit[1]
    params = {"country": "NZ", "lat": f"{pt[0]:.5f}", "lng": f"{pt[1]:.5f}", "fuel": ROADTRIP_FUEL[fuel]}
    extras = {"radius_km": radius, "limit": 50}
    try:
        data = roadtrip_get(ROADTRIP, {**params, **({} if _state["plain"] else extras)})
    except ParamError:  # this API version doesn't take radius/limit: fall back to its defaults
        if _state["plain"]:
            raise
        data = roadtrip_get(ROADTRIP, params)
        _state["plain"] = True
    if debug:
        print(json.dumps(data, indent=1)[:1500], file=sys.stderr)
    stations = parse_roadtrip(data, fuel)
    if not stations:
        _state["feed_note"] = json.dumps(data)[:200]
    with _lock:
        if len(_points) > 2000:
            _points.clear()
        _points[key] = (now, stations)
    return stations


def fetch_roadtrip(poly, corridor_km, fuel, debug=False):
    pts = sample_points(poly, STEP_KM)
    if len(pts) > MAX_POINTS:
        raise FuelError("route too long for one search; split it into legs")
    radius = math.ceil(corridor_km if len(pts) == 1 else math.hypot(STEP_KM / 2, corridor_km))
    found = {}
    for pt in pts:
        for s in fetch_point(pt, radius, fuel, debug and not found):
            found[s["id"]] = s
    return list(found.values())


def find_updated(obj, fuel):
    """First price date in a station detail reply, preferring the entry for this fuel."""
    want, found = ROADTRIP_FUEL[fuel], []

    def walk(o, ok):
        if isinstance(o, dict):
            ok = ok or str(o.get("fuel") or o.get("type") or "").lower() == want
            found.extend((ok, o[k]) for k in UPDATED_KEYS if o.get(k) not in (None, ""))
            for k, v in o.items():
                walk(v, ok or str(k).lower() == want)
        elif isinstance(o, list):
            for v in o:
                walk(v, ok)

    walk(obj, False)
    return next((v for ok, v in found if ok), found[0][1] if found else None)


def station_updated(sid, fuel):
    """When this station's price last changed (detail endpoint, cached 6 h), or None."""
    now = time.time()
    with _lock:
        hit = _detail.get((sid, fuel))
    if hit and now - hit[0] < 6 * 3600:
        return hit[1]
    try:
        upd = find_updated(roadtrip_get(f"{ROADTRIP}/{urllib.parse.quote(sid)}"), fuel)
    except FuelError:
        return None
    with _lock:
        _detail[(sid, fuel)] = (now, upd)
    return upd


def load_file(path):
    """Own data: [{"name","brand","lat","lng","prices":{"91":259.9,"diesel":189.9}}]"""
    with open(path) as f:
        raw = json.load(f)
    return [{"id": f"f{i}", "name": s["name"], "brand": s.get("brand", ""), "lat": s["lat"],
             "lng": s["lng"], "prices": {k.upper(): (float(v), None) for k, v in s["prices"].items()}}
            for i, s in enumerate(raw)]


def fuel_matches(key, fuel):
    """Does a feed key like 'U91', 'DIESEL' or 'E10' mean the fuel the user asked for?"""
    k = re.sub(r"[^A-Z0-9]", "", str(key).upper())
    f = fuel.strip().lower()
    if f in ("91", "95", "98"):
        return f in k and "E10" not in k and "DIESEL" not in k
    if f == "diesel":
        return k in ("DIESEL", "D", "DSL", "ADO")
    if f == "e10":
        return "E10" in k
    if f == "lpg":
        return "LPG" in k
    return k == re.sub(r"[^A-Z0-9]", "", f.upper())


def updated_seconds(upd):
    """Feed timestamps may be ms, seconds or ISO text. Returns epoch seconds, or None if unknown."""
    if upd is None or upd == "":
        return None
    try:
        v = float(upd)
        return v / 1000 if v > 1e11 else v
    except (TypeError, ValueError):
        pass
    try:
        return datetime.fromisoformat(str(upd).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def price_for(station, fuel):
    """(cents per litre, updated-epoch-seconds or None) for this fuel, or None if not sold here."""
    for key, (amt, upd) in station["prices"].items():
        if fuel_matches(key, fuel):
            return amt, updated_seconds(upd)
    return None


# ---------- ranking ----------

def rank(cands, litres, vot, l_per_100km):
    """cands: dicts with price (c/L), extra_s, extra_km. Adds cost fields, sorts by total."""
    ref = statistics.median(c["price"] for c in cands)
    for c in cands:
        c["fuel_cost"] = litres * c["price"] / 100
        c["time_cost"] = c["extra_s"] / 3600 * vot
        c["drive_cost"] = c["extra_km"] * l_per_100km / 100 * c["price"] / 100
        c["total"] = c["fuel_cost"] + c["time_cost"] + c["drive_cost"]
        c["saving"] = litres * (ref - c["price"]) / 100 - c["time_cost"] - c["drive_cost"]
    cands.sort(key=lambda c: c["total"])
    return ref


def search(p):
    """p: dict of strings/numbers (from CLI or web). Returns a JSON-able dict or raises FuelError."""
    osrm = p.get("osrm") or OSRM
    if not p.get("origin"):
        raise FuelError("need a starting point")
    origin = geocode(p["origin"])
    round_trip = not p.get("dest")
    dest = origin if round_trip else geocode(p["dest"])
    corridor = num(p.get("corridor"), 8)
    cons = num(p.get("consumption"), 5.5)
    vot = num(p.get("vot"), 30)
    fuel = p.get("fuel") or "91"
    tank, have = num(p.get("tank")), num(p.get("have"))
    reserve = num(p.get("reserve"), 5)
    litres = max(1.0, tank - have) if tank is not None and have is not None else num(p.get("litres"), 30)
    reach_km = max(0.0, (have - reserve) / cons * 100) if have is not None else None

    poly = [origin] if round_trip else downsample(route_polyline(origin, dest, osrm))
    if not p.get("stations") and fuel not in ROADTRIP_FUEL:
        raise FuelError(f"Roadtrip has no prices for '{fuel}'. Use {', '.join(ROADTRIP_FUEL)}.")
    stations = (load_file(p["stations"]) if p.get("stations")
                else fetch_roadtrip(poly, corridor, fuel, bool(p.get("debug"))))

    cands, with_fuel = [], 0
    for s in stations:
        got = price_for(s, fuel)
        if got is None:
            continue
        with_fuel += 1
        off = dist_to_polyline((s["lat"], s["lng"]), poly)
        if off <= corridor:
            cands.append({**s, "price": got[0], "upd": got[1], "off_km": off})
    if not cands:
        keys = sorted({k for s in stations for k in s["prices"]})
        if not stations:
            raise FuelError("The price feed returned no stations for this area. "
                            f"Feed said: {_state['feed_note'] or 'nothing'}")
        if not with_fuel:
            raise FuelError(f"{len(stations)} stations found, but none list a price for '{fuel}'. "
                            f"Fuel types in the feed: {', '.join(keys[:12]) or 'none'}.")
        raise FuelError(f"{with_fuel} stations sell {fuel}, but none are within {corridor:g} km of "
                        "the route. Try a larger 'Max km off route'.")
    max_age, now, stale_note = num(p.get("max_age"), 7), time.time(), None

    for c in cands:  # crude cost, cheapest first, so only the likely winners need a price date
        c["crude"] = litres * c["price"] / 100 + (2 * c["off_km"] * 1.3) / 50 * vot
    cands.sort(key=lambda c: c["crude"])
    if max_age and not p.get("stations"):  # the list reply may carry no price date: ask per station
        for c in [c for c in cands if c["upd"] is None][:MAX_DETAIL]:
            c["upd"] = updated_seconds(station_updated(c["id"], fuel))
    ages = [None if c["upd"] is None else (now - c["upd"]) / 86400 for c in cands]
    dated = any(a is not None for a in ages)
    fresh = [c for c, a in zip(cands, ages)
             if not max_age or (not dated if a is None else a <= max_age)]
    if not fresh:
        stale_note = (f"No prices newer than {max_age:g} days near this route, so these are older "
                      f"prices (up to {max(a for a in ages if a is not None):.0f} days old).")
        fresh = cands
    cands = fresh[:40]  # keeps the OSRM table request small

    extras = detours(origin, dest, cands, osrm)
    cands = [{**c, "extra_s": e[0], "extra_km": e[1], "to_km": e[2]} for c, e in zip(cands, extras) if e]
    if reach_km is not None:
        ok = [c for c in cands if c["to_km"] <= reach_km]
        if not ok:
            raise FuelError(f"nothing reachable: ~{reach_km:.0f} km of range left after a "
                            f"{reserve:g} L reserve. Stop at the nearest station.")
        cands = ok
    ref = rank(cands, litres, vot, cons)

    results = [{
        "name": c["name"], "brand": c["brand"], "lat": c["lat"], "lng": c["lng"],
        "price": round(c["price"], 1), "extra_min": round(c["extra_s"] / 60, 1),
        "extra_km": round(c["extra_km"], 1), "to_km": round(c["to_km"], 1),
        "total": round(c["total"], 2), "saving": round(c["saving"], 2),
        "age_days": round((now - c["upd"]) / 86400, 1) if c["upd"] else None,
    } for c in cands[:int(num(p.get("top"), 5))]]
    return {"origin": origin, "dest": dest, "round_trip": round_trip, "litres": litres,
            "median_price": round(ref, 1), "considered": len(cands), "results": results,
            "reach_km": None if reach_km is None else round(reach_km), "note": stale_note,
            "attribution": _state["attribution"], "api_remaining": _state["remaining"]}


# ---------- icon ----------

ICON_SVG = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64">'
            '<rect width="64" height="64" rx="14" fill="#0f766e"/><circle cx="32" cy="40" r="15" fill="#fff"/>'
            '<polygon points="32,12 19.33,31.96 44.67,31.96" fill="#fff"/></svg>')


def _in_drop(x, y):  # 64x64 grid: a circle with a point on top
    if math.hypot(x - 32, y - 40) <= 15:
        return True
    return 12 <= y <= 31.96 and abs(x - 32) <= (y - 12) / 19.96 * 12.67


@functools.lru_cache(maxsize=4)
def icon_png(size, square=False):
    """The same icon as ICON_SVG as a PNG, drawn here so no image file has to be shipped."""
    k, rows = 64 / size, []
    for py in range(size):
        row = bytearray([0])
        for px in range(size):
            r = g = b = a = 0
            for sy in (0.25, 0.75):
                for sx in (0.25, 0.75):
                    x, y = (px + sx) * k, (py + sy) * k
                    if not square and math.hypot(max(14 - x, x - 50, 0), max(14 - y, y - 50, 0)) > 14:
                        continue
                    c = ICON_FG if _in_drop(x, y) else ICON_BG
                    r, g, b, a = r + c[0], g + c[1], b + c[2], a + 1
            row += bytes((r // a, g // a, b // a, a * 255 // 4) if a else (0, 0, 0, 0))
        rows.append(bytes(row))

    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(b"".join(rows))) + chunk(b"IEND", b""))


# ---------- web UI ----------

PAGE = r"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="theme-color" content="#0f766e"><title>fuelroute</title>
<link rel="icon" href="/favicon.svg" type="image/svg+xml"><link rel="icon" href="/favicon.ico" sizes="64x64">
<link rel="apple-touch-icon" href="/apple-touch-icon.png">
<style>
:root{--bg:#f6f7f8;--card:#fff;--fg:#14181c;--mute:#5d6872;--acc:#0f766e;--line:#dde2e6}
@media(prefers-color-scheme:dark){:root{--bg:#101315;--card:#1a1f22;--fg:#eceff1;--mute:#98a4ad;--acc:#2dd4bf;--line:#2c343a}}
*{box-sizing:border-box}body{margin:0;font:16px/1.4 system-ui,sans-serif;background:var(--bg);color:var(--fg);padding:12px;max-width:560px;margin:auto}
h1{font-size:20px;margin:4px 0 12px}label{display:block;font-size:13px;color:var(--mute);margin:10px 0 3px}
input,select,button{font:inherit;width:100%;padding:11px;border-radius:10px;border:1px solid var(--line);background:var(--card);color:var(--fg)}
.row{display:flex;gap:8px}.row>*{flex:1}.row .loc{flex:0 0 52px}
.ac{position:relative}.sug{position:absolute;left:0;right:0;top:100%;z-index:5;background:var(--card);border:1px solid var(--line);border-radius:10px;margin-top:2px;max-height:280px;overflow:auto;display:none;box-shadow:0 6px 20px rgba(0,0,0,.18)}
.sug button{display:flex;justify-content:space-between;gap:10px;text-align:left;border:0;border-bottom:1px solid var(--line);border-radius:0;background:none}
.sug button:last-child{border-bottom:0}.sug small{color:var(--mute);white-space:nowrap}
button.go{background:var(--acc);color:#06201d;border:0;font-weight:600;margin-top:14px}
details{margin-top:12px}summary{color:var(--mute);cursor:pointer}
.card{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:12px;margin-top:10px}
.card.best{border-color:var(--acc);border-width:2px}.t{display:flex;justify-content:space-between;gap:8px}
.p{font-size:22px;font-weight:700}.m{color:var(--mute);font-size:14px}.err{color:#d33;margin-top:12px}
a.nav{display:inline-block;margin-top:8px;color:var(--acc);font-weight:600;text-decoration:none}
</style></head><body><h1>⛽ fuelroute</h1>
<label>From</label><div class="row"><div class="ac"><input id="o" placeholder="Address or place" autocomplete="off"><div class="sug" id="so"></div></div><button class="loc" id="me" type="button">📍</button></div>
<label>To (blank = round trip from here)</label><div class="ac"><input id="d" placeholder="Destination" autocomplete="off"><div class="sug" id="sd"></div></div>
<div class="row"><div><label>Fuel</label><select id="fuel"><option>91</option><option>95</option><option>98</option><option>diesel</option></select></div>
<div><label>Litres in tank now</label><input id="have" type="number" inputmode="decimal" placeholder="optional"></div></div>
<details><summary>Car &amp; time settings (saved on this phone)</summary>
<div class="row"><div><label>Tank size (L)</label><input id="tank" type="number" inputmode="decimal" value="40"></div>
<div><label>Litres to buy*</label><input id="litres" type="number" inputmode="decimal" value="30"></div></div>
<div class="row"><div><label>Your time ($/h)</label><input id="vot" type="number" inputmode="decimal" value="30"></div>
<div><label>Car (L/100km)</label><input id="consumption" type="number" inputmode="decimal" value="5.5"></div></div>
<div class="row"><div><label>Max km off route</label><input id="corridor" type="number" inputmode="decimal" value="8"></div>
<div><label>Reserve (L)</label><input id="reserve" type="number" inputmode="decimal" value="5"></div></div>
<div class="row"><div><label>Ignore prices older than (days)</label><input id="maxage" type="number" inputmode="decimal" value="7"></div><div></div></div>
<p class="m">*Ignored when you enter litres in tank: it then fills to full and only suggests stops you can reach.</p></details>
<button class="go" id="go">Find best stop</button><div id="out"></div>
<script>
const $=i=>document.getElementById(i),SET=["fuel","tank","litres","vot","consumption","corridor","reserve","maxage"];
const esc=s=>String(s).replace(/[&<>"']/g,c=>"&#"+c.charCodeAt(0)+";");
try{const s=JSON.parse(localStorage.fr2||"{}");SET.forEach(k=>{if(s[k]!=null)$(k).value=s[k]})}catch(e){}
let here=null;try{here=JSON.parse(localStorage.frpos||"null")}catch(e){}
function pos(hi,ok,bad){navigator.geolocation.getCurrentPosition(p=>{here={lat:p.coords.latitude,lon:p.coords.longitude};
 try{localStorage.frpos=JSON.stringify(here)}catch(e){}ok(p)},bad,{enableHighAccuracy:hi,timeout:10000,maximumAge:hi?0:600000})}
$("me").onclick=()=>{$("me").textContent="…";pos(true,p=>{const f=$("o");f.value="My location";
 f.dataset.ll=p.coords.latitude.toFixed(5)+","+p.coords.longitude.toFixed(5);$("me").textContent="📍"},
 e=>{$("me").textContent="📍";alert("Location needs HTTPS and permission: "+e.message)})};
function ac(id,box){const f=$(id),b=$(box);let t,ctl;
 f.addEventListener("input",()=>{delete f.dataset.ll;clearTimeout(t);const q=f.value.trim();
  if(q.length<3){b.style.display="none";return}
  t=setTimeout(async()=>{ctl&&ctl.abort();ctl=new AbortController();
   const u=new URLSearchParams({q});if(here){u.set("lat",here.lat);u.set("lon",here.lon)}
   try{const j=await(await fetch("/api/suggest?"+u,{signal:ctl.signal})).json();b.innerHTML="";
    (j.results||[]).forEach(r=>{const x=document.createElement("button");x.type="button";
     const a=document.createElement("span");a.textContent=r.label;
     const k=document.createElement("small");k.textContent=r.km==null?"":(r.km<10?r.km.toFixed(1):Math.round(r.km))+" km";
     x.append(a,k);
     x.addEventListener("pointerdown",e=>{e.preventDefault();f.value=r.label;f.dataset.ll=r.lat+","+r.lng;b.style.display="none"});
     b.append(x)});
    b.style.display=b.children.length?"block":"none"}catch(e){}},300)});
 f.addEventListener("focus",()=>{if(!here&&navigator.geolocation)pos(false,()=>{},()=>{})});
 f.addEventListener("blur",()=>setTimeout(()=>{b.style.display="none"},150))}
ac("o","so");ac("d","sd");
$("go").onclick=async()=>{const out=$("out");
 const s={};SET.forEach(k=>s[k]=$(k).value);try{localStorage.fr2=JSON.stringify(s)}catch(e){}
 const o=$("o").dataset.ll||$("o").value.trim(),d=$("d").dataset.ll||$("d").value.trim(),have=$("have").value;
 if(!o){out.innerHTML='<p class="err">Enter a starting point.</p>';return}
 const q=new URLSearchParams({origin:o,dest:d,fuel:s.fuel,vot:s.vot,consumption:s.consumption,corridor:s.corridor,reserve:s.reserve,litres:s.litres,max_age:s.maxage});
 if(have!==""){q.set("have",have);q.set("tank",s.tank)}
 out.innerHTML='<p class="m">Searching… (first search on a new area can take ~20s)</p>';
 try{const r=await fetch("/api/search?"+q);const j=await r.json();
  if(j.error){out.innerHTML=`<p class="err">${esc(j.error)}</p>`;return}
  const dest=j.round_trip?j.origin:j.dest;
  out.innerHTML=(j.note?`<p class="err">${esc(j.note)}</p>`:"")+`<p class="m">${j.litres.toFixed(0)} L · median nearby ${j.median_price} c/L${j.reach_km!=null?` · range ~${j.reach_km} km`:""}</p>`+
  j.results.map((r,i)=>{
   const url=`https://www.google.com/maps/dir/?api=1&origin=${j.origin}&destination=${dest}&waypoints=${r.lat},${r.lng}&travelmode=driving`;
   const old=r.age_days!=null&&r.age_days>2?` · price ${r.age_days} d old`:"";
   return `<div class="card${i?"":" best"}"><div class="t"><div><b>${esc((r.brand+" "+r.name).trim())}</b><div class="m">+${r.extra_min} min · +${r.extra_km} km · ${r.to_km} km away${old}</div></div><div style="text-align:right"><div class="p">${r.price}</div><div class="m">c/L</div></div></div><div class="m">Total $${r.total.toFixed(2)} · saves $${r.saving.toFixed(2)} vs median</div><a class="nav" href="${url}">Navigate →</a></div>`}).join("")+(j.attribution?`<p class="m">${esc(j.attribution)}${j.api_remaining!=null?` · ${esc(j.api_remaining)} price lookups left this month`:""}</p>`:"")
 }catch(e){out.innerHTML='<p class="err">Could not reach the server.</p>'}};
</script></body></html>"""


class Handler(BaseHTTPRequestHandler):
    def _send(self, code, body, ctype, cache=False):
        data = body if isinstance(body, bytes) else body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        if cache:
            self.send_header("Cache-Control", "public, max-age=86400")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):  # noqa: N802
        u = urllib.parse.urlparse(self.path)
        if u.path == "/":
            return self._send(200, PAGE, "text/html; charset=utf-8")
        if u.path == "/favicon.svg":
            return self._send(200, ICON_SVG, "image/svg+xml", True)
        if u.path == "/favicon.ico":
            return self._send(200, icon_png(64), "image/png", True)
        if u.path == "/apple-touch-icon.png":
            return self._send(200, icon_png(180, True), "image/png", True)
        q = {k: v[0] for k, v in urllib.parse.parse_qs(u.query).items()}
        if u.path == "/api/suggest":
            try:
                res = suggest(q.get("q", ""), num(q.get("lat")), num(q.get("lon")))
                return self._send(200, json.dumps({"results": res}), "application/json")
            except (FuelError, ValueError) as e:
                return self._send(200, json.dumps({"results": [], "error": str(e)}), "application/json")
        if u.path != "/api/search":
            return self._send(404, "not found", "text/plain")
        q.pop("osrm", None)
        q.pop("stations", None)  # never let web clients point at server files
        try:
            return self._send(200, json.dumps(search(q)), "application/json")
        except (FuelError, ValueError) as e:
            return self._send(400, json.dumps({"error": str(e)}), "application/json")
        except Exception as e:  # noqa: BLE001
            return self._send(500, json.dumps({"error": f"server error: {e}"}), "application/json")


def serve(host, port):
    print(f"fuelroute listening on http://{host}:{port}", file=sys.stderr)
    ThreadingHTTPServer((host, port), Handler).serve_forever()


# ---------- CLI ----------

def cli(argv):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("origin", help='address or "lat,lng"')
    ap.add_argument("dest", nargs="?", help="omit for a round trip from origin")
    ap.add_argument("-f", "--fuel", default="91", help="91, 95, 98 or diesel")
    ap.add_argument("-l", "--litres", type=float, default=30, help="litres to buy (default 30)")
    ap.add_argument("--tank", type=float, help="tank size, L")
    ap.add_argument("--have", type=float, help="litres in tank now: fills to full, limits to reachable stops")
    ap.add_argument("--reserve", type=float, default=5, help="litres you refuse to dip below (default 5)")
    ap.add_argument("--vot", type=float, default=30, help="value of your time, $/hour (default 30)")
    ap.add_argument("--consumption", type=float, default=5.5, help="car L/100km (default 5.5)")
    ap.add_argument("--corridor", type=float, default=8, help="max km off route (default 8)")
    ap.add_argument("--max-age", dest="max_age", type=float, default=7, help="ignore prices older than N days")
    ap.add_argument("--top", type=int, default=5)
    ap.add_argument("--stations", help="JSON file of stations instead of the Roadtrip feed")
    ap.add_argument("--osrm", default=OSRM)
    ap.add_argument("--debug", action="store_true", help="print a sample of the raw feed to stderr")
    a = ap.parse_args(argv)
    r = search({k: v for k, v in vars(a).items() if v is not None})
    if r.get("note"):
        print(f"\n! {r['note']}")
    print(f"\n{r['litres']:g} L of {a.fuel} | time ${a.vot:g}/h | median nearby {r['median_price']} c/L"
          + (f" | range ~{r['reach_km']} km" if r["reach_km"] is not None else "") + "\n")
    print(f"{'#':<2} {'station':<32} {'c/L':>6} {'+min':>5} {'+km':>5} {'total $':>8} {'saves $':>8}")
    for i, c in enumerate(r["results"], 1):
        label = f"{c['brand']} {c['name']}".strip()[:32]
        print(f"{i:<2} {label:<32} {c['price']:>6.1f} {c['extra_min']:>5.1f} {c['extra_km']:>5.1f} "
              f"{c['total']:>8.2f} {c['saving']:>8.2f}")
    b = r["results"][0]
    print(f"\nbest: {b['brand']} {b['name']}  https://www.google.com/maps/dir/?api=1"
          f"&destination={b['lat']},{b['lng']}")


def main():
    try:
        if len(sys.argv) > 1 and sys.argv[1] == "serve":
            ap = argparse.ArgumentParser(prog="fuelroute serve")
            ap.add_argument("--host", default="127.0.0.1")
            ap.add_argument("--port", type=int, default=8787)
            a = ap.parse_args(sys.argv[2:])
            serve(a.host, a.port)
        else:
            cli(sys.argv[1:])
    except FuelError as e:
        sys.exit(str(e))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()

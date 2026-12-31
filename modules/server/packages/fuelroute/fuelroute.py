#!/usr/bin/env python3
"""fuelroute: find the fuel station that is cheapest once detour time is priced in.

    fuelroute "Hamilton" "Taupo"                 # best stop on the way
    fuelroute "Hamilton"                         # one location: round trip
    fuelroute -37.78,175.28 Taupo -f diesel --tank 40 --have 10 --vot 45
    fuelroute serve --host 0.0.0.0 --port 8787   # phone-friendly web page

Stdlib only. Stations: OpenStreetMap (Overpass). Geocoding: Nominatim. Routing: OSRM.
No prices are downloaded: it lists a handful of stations along the route and you type in
each one's current price (for example from Gaspy), then it ranks them.
"""
import argparse
import functools
import gzip
import json
import math
import re
import statistics
import struct
import sys
import time
import urllib.parse
import urllib.request
import zlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

UA = "fuelroute/0.3 (personal use)"
OVERPASS = ("https://overpass-api.de/api/interpreter", "https://overpass.private.coffee/api/interpreter",
            "https://overpass.kumi.systems/api/interpreter")
NOMINATIM = "https://nominatim.openstreetmap.org/search"
OSRM = "https://router.project-osrm.org"
PHOTON = "https://photon.komoot.io/api/"
NZ_BBOX = "166.0,-47.5,178.7,-34.0"  # minLon,minLat,maxLon,maxLat
KM_PER_DEG = 111.195
OSM_TTL = 6 * 3600
MAX_PRELIM = 40  # stations whose detour is measured before the final pick (keeps the OSRM request small)
ICON_BG, ICON_FG = (15, 118, 110), (255, 255, 255)

_osm = {}
_geo = {}
_sug = {}


class FuelError(Exception):
    pass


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



def route_pos(p, poly):
    """(km from p to the polyline, km along the polyline to its closest point), flat-earth projection."""
    k = math.cos(math.radians(p[0])) * KM_PER_DEG

    def xy(q):
        return (q[1] - p[1]) * k, (q[0] - p[0]) * KM_PER_DEG

    if len(poly) == 1:
        x, y = xy(poly[0])
        return math.hypot(x, y), 0.0
    best, along, run = float("inf"), 0.0, 0.0
    ax, ay = xy(poly[0])
    for q in poly[1:]:
        bx, by = xy(q)
        dx, dy = bx - ax, by - ay
        seg = dx * dx + dy * dy
        t = 0.0 if seg == 0 else max(0.0, min(1.0, -(ax * dx + ay * dy) / seg))
        d = math.hypot(ax + t * dx, ay + t * dy)
        if d < best:
            best, along = d, run + t * math.sqrt(seg)
        run += math.sqrt(seg)
        ax, ay = bx, by
    return best, along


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


# ---------- stations (OpenStreetMap) ----------

def overpass(query):
    hit = _osm.get(query)
    if hit and time.time() - hit[0] < OSM_TTL:
        return hit[1]
    body, errors = urllib.parse.urlencode({"data": query}).encode(), []
    for url in OVERPASS:
        host = urllib.parse.urlparse(url).hostname
        try:
            req = urllib.request.Request(url, data=body, headers={"User-Agent": UA, "Accept": "application/json"})
            with urllib.request.urlopen(req, timeout=60) as r:
                raw = r.read().decode("utf-8", "replace")
            try:
                data = json.loads(raw)
            except ValueError:
                raise FuelError(f"not JSON: {' '.join(raw.split())[:100]!r}")
            if data.get("remark") and not data.get("elements"):
                raise FuelError(data["remark"][:100])
            elements = data.get("elements") or []
            if len(_osm) > 50:
                _osm.clear()
            _osm[query] = (time.time(), elements)
            return elements
        except Exception as e:  # noqa: BLE001
            errors.append(f"{host}: {e}")
            print(f"overpass {host}: {e}", file=sys.stderr)
    raise FuelError("could not load stations from OpenStreetMap (" + "; ".join(errors) + ")")


def osm_stations(poly, corridor_km, fuel):
    """Fuel stations within corridor_km of the route, from OpenStreetMap."""
    if len(poly) == 1:
        area = f"{poly[0][0]:.5f},{poly[0][1]:.5f}"
    else:
        total = sum(haversine(a, b) for a, b in zip(poly, poly[1:]))
        area = ",".join(f"{la:.5f},{lo:.5f}" for la, lo in downsample(poly, max(1.0, total / 300)))
    r = int(corridor_km * 1000)
    elements = overpass(f'[out:json][timeout:40];(nwr["amenity"="fuel"](around:{r},{area});'
                        f'node["place"~"^(city|town|suburb|village|hamlet)$"](around:{r + 5000},{area}););'
                        "out center tags;")
    places = [(float(e["lat"]), float(e["lon"]), e["tags"]["name"]) for e in elements
              if (e.get("tags") or {}).get("place") and (e.get("tags") or {}).get("name") and e.get("lat") is not None]
    out = []
    for e in elements:
        t = e.get("tags") or {}
        if t.get("amenity") != "fuel":
            continue
        if t.get("access") in ("private", "no") or (fuel == "diesel" and t.get("fuel:diesel") == "no"):
            continue
        c = e.get("center") or e
        if c.get("lat") is None or c.get("lon") is None:
            continue
        brand = t.get("brand") or t.get("operator") or ""
        name = t.get("name") or brand or "Fuel station"
        street = " ".join(x for x in (t.get("addr:housenumber"), t.get("addr:street")) if x)
        pt = (float(c["lat"]), float(c["lon"]))
        near = min(((haversine(pt, (la, lo)), n) for la, lo, n in places), default=(None, ""))
        locality = t.get("addr:suburb") or t.get("addr:city") or (near[1] if near[0] < 15 else "")
        s = {"id": f"{e['type'][0]}{e['id']}", "name": name,
             "brand": "" if name.lower().startswith(brand.lower()) else brand,
             "where": ", ".join(x for x in (street, locality) if x),
             "lat": pt[0], "lng": pt[1]}
        if any(o["name"] == name and haversine((o["lat"], o["lng"]), (s["lat"], s["lng"])) < 0.05 for o in out):
            continue  # the same station mapped as both a point and an outline
        out.append(s)
    return out


def pick(cands, n, route_km, score):
    """n stations spread along the route: the best score first within each stretch of about 25 km."""
    if len(cands) <= n:
        return list(cands)
    stretches = max(1, min(n // 2, int(route_km // 25) + 1))
    buckets = [[] for _ in range(stretches)]
    for c in cands:
        i = min(stretches - 1, int(c["along"] / route_km * stretches)) if route_km else 0
        buckets[i].append(c)
    for b in buckets:
        b.sort(key=score)
    out = []
    for r in range(max(len(b) for b in buckets)):
        for b in buckets:
            if r < len(b) and len(out) < n:
                out.append(b[r])
    return out


def parse_price(v):
    """'265.9' (c/L, as Gaspy shows it) -> cents per litre; '2.659' ($/L) also works. None when blank."""
    if v is None or str(v).strip() == "":
        return None
    try:
        x = float(str(v).strip().replace(",", "."))
    except ValueError:
        raise FuelError(f"'{v}' is not a price")
    x = x * 100 if x < 10 else x
    if not 100 <= x <= 1000:
        raise FuelError(f"{x:g} c/L doesn't look like a fuel price")
    return x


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


def find_stations(p):
    """Step 1. p: dict of strings/numbers (from CLI or web). Lists a few stations to price by hand."""
    osrm = p.get("osrm") or OSRM
    if not p.get("origin"):
        raise FuelError("need a starting point")
    origin = geocode(p["origin"])
    round_trip = not p.get("dest")
    dest = origin if round_trip else geocode(p["dest"])
    corridor = num(p.get("corridor"), 8)
    cons = num(p.get("consumption"), 5.5)
    fuel = p.get("fuel") or "91"
    count = max(2, min(20, int(num(p.get("count"), 8))))
    tank, have = num(p.get("tank")), num(p.get("have"))
    reserve = num(p.get("reserve"), 5)
    litres = max(1.0, tank - have) if tank is not None and have is not None else num(p.get("litres"), 30)
    reach_km = max(0.0, (have - reserve) / cons * 100) if have is not None else None

    poly = [origin] if round_trip else downsample(route_polyline(origin, dest, osrm))
    route_km = sum(haversine(a, b) for a, b in zip(poly, poly[1:]))
    cands = []
    for s in osm_stations(poly, corridor, fuel):
        off, along = route_pos((s["lat"], s["lng"]), poly)
        if off <= corridor:
            cands.append({**s, "off_km": off, "along": along})
    if not cands:
        raise FuelError(f"No fuel stations within {corridor:g} km of the route. Try a larger 'Max km off route'.")
    considered = len(cands)

    first = pick(cands, MAX_PRELIM, route_km, lambda c: c["off_km"])
    extras = detours(origin, dest, first, osrm)
    cands = [{**c, "extra_s": e[0], "extra_km": e[1], "to_km": e[2]} for c, e in zip(first, extras) if e]
    if reach_km is not None:
        ok = [c for c in cands if c["to_km"] <= reach_km]
        if not ok:
            raise FuelError(f"nothing reachable: ~{reach_km:.0f} km of range left after a "
                            f"{reserve:g} L reserve. Stop at the nearest station.")
        cands = ok
    chosen = pick(cands, count, route_km, lambda c: c["extra_s"])
    chosen.sort(key=(lambda c: c["extra_s"]) if round_trip else (lambda c: c["along"]))

    stations = [{
        "id": c["id"], "name": c["name"], "brand": c["brand"], "where": c["where"],
        "lat": c["lat"], "lng": c["lng"], "extra_s": round(c["extra_s"]),
        "extra_min": round(c["extra_s"] / 60, 1), "extra_km": round(c["extra_km"], 1),
        "to_km": round(c["to_km"], 1),
    } for c in chosen]
    return {"origin": origin, "dest": dest, "round_trip": round_trip, "litres": litres,
            "considered": considered, "stations": stations,
            "reach_km": None if reach_km is None else round(reach_km)}


def rank_prices(body):
    """Step 2. body: stations from find_stations, each with the typed-in price. Ranks the priced ones."""
    litres = num(body.get("litres"), 30)
    vot = num(body.get("vot"), 30)
    cons = num(body.get("consumption"), 5.5)
    cands = []
    for s in body.get("stations") or []:
        price = parse_price(s.get("price"))
        if price is None:
            continue
        cands.append({"name": str(s["name"]), "brand": str(s.get("brand") or ""), "where": str(s.get("where") or ""),
                      "lat": float(s["lat"]), "lng": float(s["lng"]), "price": price,
                      "extra_s": float(s["extra_s"]), "extra_km": float(s["extra_km"]), "to_km": float(s["to_km"])})
    if len(cands) < 2:
        raise FuelError("Enter prices for at least two stations to compare them.")
    ref = rank(cands, litres, vot, cons)
    results = [{
        "name": c["name"], "brand": c["brand"], "where": c["where"], "lat": c["lat"], "lng": c["lng"],
        "price": round(c["price"], 1), "extra_min": round(c["extra_s"] / 60, 1),
        "extra_km": round(c["extra_km"], 1), "to_km": round(c["to_km"], 1),
        "total": round(c["total"], 2), "saving": round(c["saving"], 2),
    } for c in cands[:int(num(body.get("top"), 5))]]
    return {"median_price": round(ref, 1), "results": results}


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
.pr{width:96px;flex:0 0 96px;text-align:right;font-weight:600}.m a{color:var(--acc)}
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
<div class="row"><div><label>Stations to price</label><input id="count" type="number" inputmode="decimal" value="8"></div><div><label>Forget saved prices after (days)</label><input id="maxage" type="number" inputmode="decimal" value="2"></div></div>
<p class="m">*Ignored when you enter litres in tank: it then fills to full and only suggests stops you can reach.</p></details>
<button class="go" id="go">Find stations</button><div id="out"></div>
<script>
const $=i=>document.getElementById(i),SET=["fuel","tank","litres","vot","consumption","corridor","reserve","maxage","count"];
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
let saved={};try{saved=JSON.parse(localStorage.frprices||"{}")}catch(e){}
for(const k in saved)if(Date.now()-saved[k][1]>30*864e5)delete saved[k];
let cur=null;const keep=()=>{try{localStorage.frprices=JSON.stringify(saved)}catch(e){}};
$("go").onclick=async()=>{const out=$("out");
 const s={};SET.forEach(k=>s[k]=$(k).value);try{localStorage.fr2=JSON.stringify(s)}catch(e){}
 const o=$("o").dataset.ll||$("o").value.trim(),d=$("d").dataset.ll||$("d").value.trim(),have=$("have").value;
 if(!o){out.innerHTML='<p class="err">Enter a starting point.</p>';return}
 const q=new URLSearchParams({origin:o,dest:d,fuel:s.fuel,consumption:s.consumption,corridor:s.corridor,reserve:s.reserve,litres:s.litres,count:s.count});
 if(have!==""){q.set("have",have);q.set("tank",s.tank)}
 out.innerHTML='<p class="m">Finding stations… (first search on a new area can take ~20s)</p>';
 try{const r=await fetch("/api/stations?"+q);const j=await r.json();
  if(j.error){out.innerHTML=`<p class="err">${esc(j.error)}</p>`;return}
  cur={...j,fuel:s.fuel,vot:s.vot,consumption:s.consumption,maxage:parseFloat(s.maxage)||0};list()
 }catch(e){out.innerHTML='<p class="err">Could not reach the server.</p>'}};
function list(){const j=cur,now=Date.now();
 const rows=j.stations.map((r,i)=>{const sv=saved[r.id+"|"+j.fuel],fresh=sv&&(!j.maxage||(now-sv[1])/864e5<=j.maxage);
  const h=fresh?Math.round((now-sv[1])/36e5):0,note=fresh?` · saved ${h<48?h+" h":Math.round(h/24)+" d"} ago`:"";
  return `<div class="card"><div class="t"><div><b>${esc((r.brand+" "+r.name).trim())}</b><div class="m">${esc(r.where||"")}${r.where?" · ":""}+${r.extra_min} min · +${r.extra_km} km · <a href="https://www.google.com/maps/search/?api=1&query=${r.lat},${r.lng}">map</a>${note}</div></div><input class="pr" data-i="${i}" inputmode="decimal" placeholder="c/L" value="${fresh?sv[0].toFixed(1):""}"></div></div>`}).join("");
 $("out").innerHTML=`<p class="m">${j.stations.length} of ${j.considered} stations near the route${j.round_trip?"":", in driving order"}. Type each price from Gaspy in c/L (e.g. 265.9); leave blank to skip.</p>`+rows+'<button class="go" id="rk">Rank by total cost</button><div id="res"></div>';
 $("rk").onclick=rank}
async function rank(){const j=cur,res=$("res"),now=Date.now(),st=[];
 document.querySelectorAll(".pr").forEach(el=>{const v=el.value.trim().replace(",",".");if(!v)return;
  const x=parseFloat(v);if(!(x>0))return;const c=x<10?x*100:x,r=j.stations[+el.dataset.i],k=r.id+"|"+j.fuel,sv=saved[k];
  saved[k]=[c,sv&&Math.abs(sv[0]-c)<0.05?sv[1]:now];st.push({...r,price:c})});
 keep();
 if(st.length<2){res.innerHTML='<p class="err">Enter at least two prices.</p>';return}
 res.innerHTML='<p class="m">Ranking…</p>';
 try{const r=await fetch("/api/rank",{method:"POST",headers:{"Content-Type":"application/json"},
   body:JSON.stringify({stations:st,litres:j.litres,vot:j.vot,consumption:j.consumption,top:5})});
  const k=await r.json();if(k.error){res.innerHTML=`<p class="err">${esc(k.error)}</p>`;return}
  const dest=j.round_trip?j.origin:j.dest;
  res.innerHTML=`<p class="m">${j.litres.toFixed(0)} L · median of your prices ${k.median_price} c/L${j.reach_km!=null?` · range ~${j.reach_km} km`:""}</p>`+
  k.results.map((r,i)=>{
   const url=`https://www.google.com/maps/dir/?api=1&origin=${j.origin}&destination=${dest}&waypoints=${r.lat},${r.lng}&travelmode=driving`;
   return `<div class="card${i?"":" best"}"><div class="t"><div><b>${esc((r.brand+" "+r.name).trim())}</b><div class="m">${esc(r.where||"")}${r.where?" · ":""}+${r.extra_min} min · +${r.extra_km} km · ${r.to_km} km away</div></div><div style="text-align:right"><div class="p">${r.price}</div><div class="m">c/L</div></div></div><div class="m">Total $${r.total.toFixed(2)} · saves $${r.saving.toFixed(2)} vs median</div><a class="nav" href="${url}">Navigate →</a></div>`}).join("")
 }catch(e){res.innerHTML='<p class="err">Could not reach the server.</p>'}}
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

    def _json(self, fn, arg):
        try:
            return self._send(200, json.dumps(fn(arg)), "application/json")
        except (FuelError, ValueError, TypeError, KeyError) as e:
            return self._send(400, json.dumps({"error": str(e)}), "application/json")
        except Exception as e:  # noqa: BLE001
            return self._send(500, json.dumps({"error": f"server error: {e}"}), "application/json")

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
        if u.path != "/api/stations":
            return self._send(404, "not found", "text/plain")
        q.pop("osrm", None)  # web clients can't pick the routing server
        return self._json(find_stations, q)

    def do_POST(self):  # noqa: N802
        if urllib.parse.urlparse(self.path).path != "/api/rank":
            return self._send(404, "not found", "text/plain")
        try:
            n = int(self.headers.get("Content-Length") or 0)
            if n > 100_000:
                raise FuelError("request too large")
            body = json.loads(self.rfile.read(n) or b"{}")
        except (FuelError, ValueError) as e:
            return self._send(400, json.dumps({"error": str(e)}), "application/json")
        return self._json(rank_prices, body)


def serve(host, port):
    print(f"fuelroute listening on http://{host}:{port}", file=sys.stderr)
    ThreadingHTTPServer((host, port), Handler).serve_forever()


# ---------- CLI ----------

def ask_price(label):
    while True:
        try:
            raw = input(f"{label}: ")
        except EOFError:
            return None
        try:
            return parse_price(raw)
        except FuelError as e:
            print(f"  {e}")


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
    ap.add_argument("-n", "--count", type=int, default=8, help="how many stations to ask prices for (default 8)")
    ap.add_argument("--top", type=int, default=5)
    ap.add_argument("--osrm", default=OSRM)
    a = ap.parse_args(argv)
    f = find_stations({k: v for k, v in vars(a).items() if v is not None})
    print(f"\n{len(f['stations'])} of {f['considered']} stations near the route. Enter the {a.fuel} price from "
          "Gaspy in c/L for each (e.g. 265.9), blank to skip.\n")
    stations = []
    for s in f["stations"]:
        label = f"{s['brand']} {s['name']}".strip()
        price = ask_price(f"{label[:30]} {s['where']} (+{s['extra_min']:g} min)".strip())
        if price is not None:
            stations.append({**s, "price": price})
    r = rank_prices({"stations": stations, "litres": f["litres"], "vot": a.vot,
                     "consumption": a.consumption, "top": a.top})
    print(f"\n{f['litres']:g} L of {a.fuel} | time ${a.vot:g}/h | median of your prices {r['median_price']} c/L"
          + (f" | range ~{f['reach_km']} km" if f["reach_km"] is not None else "") + "\n")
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

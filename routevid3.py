#!/usr/bin/env python3
"""routevid v3 - turn an A->B drive into a narrated, offline route-briefing video (MP4).

v3 changes: maps are drawn by native MapLibre (Node, no browser, ~0.2 s a frame) from OpenFreeMap
vector tiles. The camera holds still while a line is spoken and flies (van Wijk smooth zoom, the
flyTo curve) only in the pause between lines. Held views are 3 renders (map, map + full route, and an
"ID image" whose colours encode route miles); Python reveals the red line and places the dot from the
ID image, exactly, even in tilted 3D close-ups. Labels: base map city/state/shield labels plus FROM/TO.

Maps: OpenFreeMap (free, no key, commercial + video use allowed with the attribution
"OpenFreeMap (c) OpenMapTiles Data from OpenStreetMap"). Never uses tile.openstreetmap.org.
Routing: OSRM demo server (light use). Geocoding: Nominatim (1 request/s).
Needs: node + npm, xvfb (xvfb-run), libopengl0; Python numpy, scipy, pillow, geopandas, shapely.

  python3 routevid3.py --from "New York City Hall" --to "Hollywood and Vine, Los Angeles" \
      --from-label "New York City Hall" --to-label "Hollywood & Vine" --contact you@example.com \
      --narrate voices/kokoro-v1 --narrate-py narrate.py --out trip.mp4
  ... --plan-only        route, key turns, borders and the narration script; nothing drawn
  ... --stills 3,20,40   a few frames as JPGs instead of the video
"""
import argparse, hashlib, json, math, os, re, shutil, subprocess, sys, time, urllib.parse, urllib.request
import numpy as np
from PIL import Image, ImageDraw, ImageFont

MI = 1609.344
W, H, FPS = 1920, 1080, 24

ap = argparse.ArgumentParser()
ap.add_argument("--from", dest="src"); ap.add_argument("--to", dest="dst")
ap.add_argument("--from-label"); ap.add_argument("--to-label")
ap.add_argument("--via", action="append", default=None, metavar="PLACE",
                help="route through this place (repeatable, in order); a place name or lat,lon")
ap.add_argument("--contact", help="email for the User-Agent (Nominatim/OSRM etiquette)")
ap.add_argument("--out", default="route_briefing.mp4")
ap.add_argument("--work", default="routevid_work")
ap.add_argument("--cache", default=os.path.expanduser("~/.cache/routevid"))
ap.add_argument("--narrate", metavar="MODEL_DIR", help="Kokoro v1.0 folder for narrate.py; omit for a silent video")
_here = os.path.dirname(os.path.abspath(__file__))
ap.add_argument("--narrate-py", default=next((p for p in (os.path.join(_here, "tools", "narrate.py"), "narrate.py") if os.path.exists(p)), "narrate.py"),
                help="path to narrate.py (default: tools/narrate.py next to this script)")
ap.add_argument("--voice", default="af_heart")
ap.add_argument("--units", choices=["auto", "mi", "km"], default="auto", help="shown and spoken distances (auto: miles in the US and UK, else km)")
ap.add_argument("--max-turns", type=int); ap.add_argument("--turns-json")
ap.add_argument("--style", default="https://tiles.openfreemap.org/styles/liberty")
ap.add_argument("--crf", type=int, default=24); ap.add_argument("--maxrate", default="3M", help="x264 bitrate cap (flights over cities are costly)")
ap.add_argument("--lufs", type=float, default=-14.0, help="narration loudness in LUFS (default -14, what video sites play at); 0 keeps it as recorded")
ap.add_argument("--plan-only", action="store_true"); ap.add_argument("--stills")
ap.add_argument("--contact-sheet", metavar="JPG", help="one image with a thumbnail of every narrated view, then stop")
ap.add_argument("--assets", metavar="PACK", help="route-video-pack-v1 ZIP or folder: render from it with no network (docs/PACK_FORMAT.md)")
ap.add_argument("--on-missing", choices=["fail", "blank"],
                help="with --assets, a map resource the pack lacks: stop (default for the video) or draw it blank (default for --stills)")
ap.add_argument("--asset-plan", metavar="NEEDS_JSON", help="list every map resource each camera needs (route-video-needs-v1), render nothing")
ap.add_argument("--make-pack", metavar="PACK_ZIP", help="online only: fetch everything the video needs and write a pack for offline renders")
A = ap.parse_args()
WORK = os.path.abspath(A.work); os.makedirs(WORK, exist_ok=True)
sys.path.insert(0, _here)
from tools import pack as packlib
# The trip's settings are saved in <work>/args.json by the first run, so later steps (--stills, render)
# need only --work and can't silently render a different route from the one that was reviewed.
SAVED = ["src", "dst", "from_label", "to_label", "contact", "narrate", "voice", "max_turns", "turns_json", "style", "crf", "maxrate",
         "cache", "assets", "via", "units"]
_defaults = {a.dest: a.default for a in ap._actions}
for a in ap._actions: a.default = argparse.SUPPRESS       # parse again with no defaults: what remains was typed
_given = set(vars(ap.parse_args()))
for a in ap._actions: a.default = _defaults[a.dest]
_argf = f"{WORK}/args.json"
_old = json.load(open(_argf)) if os.path.exists(_argf) else None
if _old and any(k in _given and getattr(A, k) != _old.get(k) for k in ("src", "dst", "via")):
    print(f"note: a different trip than the one saved in {_argf}; starting fresh"); _old = None
if _old:
    for k in SAVED:
        if k in _given and k in _old and _old[k] != getattr(A, k): print(f"note: --{k.replace('_', '-')} changed since {_argf} was saved")
        elif k not in _given and k in _old: setattr(A, k, _old[k])
    if not _given & set(SAVED): print(f"using the trip saved in {_argf}")
A.cache = os.path.abspath(os.path.expanduser(A.cache)); os.makedirs(A.cache, exist_ok=True)
PACK = None
if A.assets:                    # offline: everything comes from the pack, nothing from the network
    if A.make_pack: ap.error("--make-pack fetches from the network; it can't be combined with --assets")
    A.assets = os.path.abspath(os.path.expanduser(A.assets))
    try: PACK = packlib.open_pack(A.assets, f"{A.cache}/packs")
    except (packlib.PackError, OSError, ValueError) as e: raise SystemExit(f"pack rejected: {e}")
    _pr = PACK.manifest["route"]
    for k, v in (("src", _pr["from"]), ("dst", _pr["to"])):
        if not getattr(A, k): setattr(A, k, v)
        elif getattr(A, k) != v: ap.error(f"--{'from' if k == 'src' else 'to'} {getattr(A, k)!r} differs from the pack's {v!r}")
    print(f"pack: {A.assets} ({len(PACK.manifest['files'])} files, made by {PACK.manifest.get('created_by', '?')})")
if not (A.src and A.dst and (A.contact or PACK)):
    ap.error("give --from, --to and --contact (or --work of a trip that was already planned, or --assets)")
json.dump({k: getattr(A, k) for k in SAVED}, open(_argf, "w"), indent=1)
UA = f"RouteVideo/3.0 ({A.contact})"
PLANNING = bool(A.asset_plan or A.make_pack)
if PLANNING: A.narrate = None    # camera paths don't depend on the voice; skip it (not saved to args.json)
ON_MISSING = A.on_missing or ("blank" if (A.stills or PLANNING) else "fail")
if PLANNING: ON_MISSING = "blank"

# ====================================================================== web helpers
def http(url, params=None, binary=False, retries=4):
    if params: url += "?" + urllib.parse.urlencode(params)
    if PACK: raise RuntimeError(f"offline (--assets): no network request allowed: {url}")
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    for k in range(retries):
        try:
            data = urllib.request.urlopen(req, timeout=60).read()
            return data if binary else json.loads(data)
        except Exception as e:
            if k == retries - 1: raise RuntimeError(f"request failed: {url} ({e})")
            time.sleep(2 + 3 * k)
def cached_json(name, fn):
    p = f"{A.cache}/{name}.json"
    if os.path.exists(p): return json.load(open(p))
    v = fn(); json.dump(v, open(p, "w")); return v
def slug(s): return re.sub(r"[^a-z0-9]+", "_", s.lower()).strip("_")[:60]
def geocode(q):
    m = re.match(r"^\s*(-?\d+(\.\d+)?)\s*,\s*(-?\d+(\.\d+)?)\s*$", q)
    if m: return float(m.group(3)), float(m.group(1))
    if PACK:
        v = PACK.data("geocode.json", {}).get(q)
        if not v: raise SystemExit(f"the pack has no geocode for {q!r} (data/geocode.json)")
        return float(v[0]), float(v[1])
    def go():
        time.sleep(1.1)
        r = http("https://nominatim.openstreetmap.org/search", {"q": q, "format": "json", "limit": 1})
        if not r: raise SystemExit(f"could not find place: {q}")
        return [float(r[0]["lon"]), float(r[0]["lat"]), r[0]["display_name"], r[0].get("addresstype") or r[0].get("type") or ""]
    p = f"{A.cache}/geo_{slug(q)}.json"
    if os.path.exists(p) and len(json.load(open(p))) < 4: os.remove(p)     # cached before place types were kept: ask once more
    v = cached_json("geo_" + slug(q), go); GEO[q] = v; return v[0], v[1]
GEO = {}
AREA_TYPES = {"city", "town", "village", "hamlet", "municipality", "administrative", "county", "state", "province", "region",
              "district", "borough", "suburb", "city_district", "quarter", "neighbourhood", "census", "country"}
def area_warning(q, role):
    """A whole town/city as an end point: the route then starts at whatever point Nominatim chose for it."""
    v = GEO.get(q)
    if not v or len(v) < 4 or v[3] not in AREA_TYPES: return None
    kind = {"census": "census-designated place", "administrative": "administrative area"}.get(v[3], v[3].replace("_", " "))
    return (f'"{q}" is a whole {kind}, so the {role} is whatever point Nominatim picked for it. '
            f"Give a street address or landmark for a cleaner {role}" + (', or say "downtown is fine".' if role == "destination" else "."))
from tools import speech as sp
from tools import loudness
US_ABBR, ABBR_US = sp.US_ABBR, sp.ABBR_US
MISSING_NAMES = []
def place_name(lon, lat):
    """'Town, ST' near a point, or "" when unknown (offline without it in the pack): never coordinates,
    which would end up spoken."""
    if PACK:
        v = PACK.data("reverse.json", {}).get(packlib.reverse_key(lon, lat), "")
        if not v: MISSING_NAMES.append(packlib.reverse_key(lon, lat))
        return v
    def go():
        time.sleep(1.1)
        r = http("https://nominatim.openstreetmap.org/reverse", {"lat": lat, "lon": lon, "format": "json", "zoom": 12})
        a = r.get("address", {})
        town = a.get("city") or a.get("town") or a.get("village") or a.get("hamlet") or a.get("suburb") or a.get("county") or ""
        st = a.get("state", "")
        return [f"{town}, {US_ABBR.get(st, st)}".strip(", ")]
    return cached_json(f"rev_{lat:.3f}_{lon:.3f}", go)[0]

# ====================================================================== route
slon, slat = geocode(A.src); dlon, dlat = geocode(A.dst)
VIAS = [geocode(q) for q in (A.via or [])]
WARNINGS = [w for w in (area_warning(A.src, "start"), area_warning(A.dst, "destination")) if w]
for w in WARNINGS: print("warning:", w)
json.dump(WARNINGS, open(f"{WORK}/warnings.json", "w"), indent=1)
COUNTRY = (GEO.get(A.src) or [0, 0, ""])[2].split(",")[-1].strip() if GEO.get(A.src) else ""
IN_US = COUNTRY in ("", "United States")
U = sp.Units(A.units if A.units != "auto" else sp.units_for(COUNTRY))
FROM, TO = A.from_label or A.src, A.to_label or A.dst
if PACK:
    route = PACK.data("route.json")
    if not route: raise SystemExit("the pack has no route (data/route.json)")
else:
    def _osrm(wps, tag):
        key = "".join(f"_{tag}{lo:.5f}_{la:.5f}" for lo, la in wps[1:-1])
        return cached_json(f"osrm_{slon:.5f}_{slat:.5f}_{dlon:.5f}_{dlat:.5f}{key}", lambda: http(
            "https://router.project-osrm.org/route/v1/driving/" + ";".join(f"{lo},{la}" for lo, la in wps),
            {"overview": "full", "geometries": "geojson", "steps": "true"}))
    route = _osrm([(slon, slat)] + VIAS + [(dlon, dlat)], "v")
    if VIAS and route.get("code") == "Ok":
        # A town's point usually sits on a side road, and routing *through* it adds a loop around the block
        # (Breezewood: off US-30, four turns, back on). Treat each via as a corridor instead: route through points
        # ~5 mi before and after it on this first route, so between them the router takes its natural road.
        _R = route["routes"][0]; _c = np.array(_R["geometry"]["coordinates"])
        _la1, _la2 = np.radians(_c[:-1, 1]), np.radians(_c[1:, 1])
        _h = np.sin((_la2 - _la1) / 2) ** 2 + np.cos(_la1) * np.cos(_la2) * np.sin(np.radians(_c[1:, 0] - _c[:-1, 0]) / 2) ** 2
        _cm = np.concatenate([[0], np.cumsum(2 * 6371008.8 * np.arcsin(np.sqrt(_h)))]); _cm *= _R["distance"] / max(_cm[-1], 1)
        _legs = np.cumsum([l["distance"] for l in _R["legs"]]); anchors = []
        for k in range(len(VIAS)):
            at = _legs[k]; room = min(_R["legs"][k]["distance"], _R["legs"][k + 1]["distance"])
            off = min(5 * MI, 0.3 * room)
            for m_ in (at - off, at + off):
                anchors.append((float(np.interp(m_, _cm, _c[:, 0])), float(np.interp(m_, _cm, _c[:, 1]))))
        route = _osrm([(slon, slat)] + anchors + [(dlon, dlat)], "a")
        print(f"via: routed through {len(VIAS)} place(s) as a corridor (points 5 mi either side), not through their exact point")
if route.get("code") != "Ok": raise SystemExit(f"router error: {route.get('code')}")
if PACK:                         # the route must start and end where the pack's geocodes say
    _c = route["routes"][0]["geometry"]["coordinates"]
    for (lo_, la_), (glo, gla), nm in ((_c[0], (slon, slat), "start"), (_c[-1], (dlon, dlat), "end")):
        if math.hypot((lo_ - glo) * math.cos(math.radians(gla)), la_ - gla) * 111 > 2:
            raise SystemExit(f"the pack's route {nm} is more than 2 km from its geocode; the pack mixes two trips")
R = route["routes"][0]
coords = np.array(R["geometry"]["coordinates"])
la1, la2 = np.radians(coords[:-1, 1]), np.radians(coords[1:, 1])
hh = np.sin((la2 - la1) / 2) ** 2 + np.cos(la1) * np.cos(la2) * np.sin(np.radians(coords[1:, 0] - coords[:-1, 0]) / 2) ** 2
seg = 2 * 6371008.8 * np.arcsin(np.sqrt(hh))
cum = np.concatenate([[0], np.cumsum(seg)]) * (R["distance"] / max(seg.sum(), 1)) / MI
TOTAL, TOTAL_S = R["distance"] / MI, R["duration"]
from tools import route_loops
for _a, _b in route_loops.find_doublebacks(coords[:, 0], coords[:, 1], cum):   # off and back on at the same spot
    WARNINGS.append(f"the route doubles back between mile {_a:.1f} and {_b:.1f} (off the road and back on near the same "
                    f"spot): often a --via town pulling it off the highway; pin the via on the road with --via 'LAT,LON'")
    print("warning:", WARNINGS[-1])
json.dump(WARNINGS, open(f"{WORK}/warnings.json", "w"), indent=1)
steps = []
for _k, _leg in enumerate(R["legs"]):           # with --via the route has several legs: one step list, no stop at each via
    for _s in _leg["steps"]:
        _t = _s["maneuver"]["type"]
        if _t == "arrive" and _k < len(R["legs"]) - 1: continue           # zero length
        if _t == "depart" and _k > 0: _s = {**_s, "maneuver": {**_s["maneuver"], "type": "continue"}}
        steps.append(_s)
step_mi, step_t, ad, at_ = [], [], 0.0, 0.0
for s in steps: step_mi.append(ad / MI); step_t.append(at_); ad += s["distance"]; at_ += s["duration"]
step_mi, step_t = np.array(step_mi), np.array(step_t)
def lonlat_at(m): return [float(np.interp(m, cum, coords[:, 0])), float(np.interp(m, cum, coords[:, 1]))]
print(f"route: {TOTAL:,.0f} mi, {TOTAL_S/3600:.1f} h, {len(steps)} steps")

# ====================================================================== key turns (same rules as v1, tested on 4 routes)
def pretty_ref(r):
    m = re.match(r"^([A-Z]+)\s+(\d+[A-Z]?)(.*)$", r.strip())
    if not m: return r.strip()
    pre, num, rest = m.groups(); rest = re.sub(r"\bBus(iness)?\b\.?", "Bus.", rest.strip().title())   # "Business" -> "Bus.", not "Bus.iness"
    return f"{pre}-{num}" + (f" {rest}" if rest else "")
def norm_ref(r): return pretty_ref(re.sub(r"\s+", " ", re.sub(r"\b(EXPR|Express(Lanes)?|Metro ExpressLanes|Toll)\b", "", r, flags=re.I)).strip())
def ident(i):
    s = steps[i]; ref = (s.get("ref") or "").split(";")[0].strip()
    return norm_ref(ref) if ref else (s.get("name") or "").strip()
def display(i):
    s = steps[i]; idn = ident(i); nm = (s.get("name") or "").strip()
    if nm and idn != nm and len(nm) <= 24 and not re.search(r"Express|Ramp|\b(Highway|Route|Hwy|Rte)\s*\d|^(US|U\.S\.|State|County)\b", nm):
        return f"{idn} ({nm})"
    return idn
def road_after_idx(i):
    for j in range(i, min(i + 5, len(steps))):
        if ident(j) and steps[j]["distance"] > 400: return j
    return i
def run_miles(i):
    j0 = road_after_idx(i); idn, tot = ident(j0), 0.0
    for j in range(j0, len(steps)):
        if ident(j) and ident(j) != idn: break
        tot += steps[j]["distance"]
    return tot / MI
SIGN_REF = r"\b([A-Z]{1,3})\s?(\d+[A-Z]?)\s(North|South|East|West)\b"
def direction(dest, road=""):
    """The direction printed next to *this* road on the sign: 'US 30 East, I 70 West' -> West for I-70."""
    signs = (dest or "").split(":")[0]; pairs = re.findall(SIGN_REF, signs)
    want = re.match(r"^([A-Z]{1,3})-(\d+[A-Z]?)", road or "")
    for pre, num, d in pairs:
        if want and (pre, num) == want.groups(): return d
    dirs = {d for _, _, d in pairs} or set(re.findall(r"\b(North|South|East|West)\b", signs))
    return dirs.pop() if len(dirs) == 1 else ""
def toward(dest):
    """First control city, only when the sign names one road: with several, the cities can't be matched to roads."""
    if not dest or ":" not in dest: return ""
    refs, cities = dest.split(":", 1)
    if len(re.findall(r"\b[A-Z]{1,4}\s?\d+", refs)) > 1: return ""
    return cities.split(",")[0].strip()
def instruction(i, j_road, stay=False):
    s = steps[i]; m = s["maneuver"]; typ, mod = m["type"], m.get("modifier", "")
    dest = s.get("destinations") or ""; road = display(j_road); d = direction(dest, road)
    if d and re.match(r"^(I|US)-", road) and d not in road: road = re.sub(r"^(\S+)", r"\1 " + d, road, count=1)
    tw = toward(dest); tw = f" toward {tw}" if tw and tw not in road else ""
    side = "left" if "left" in mod else ("right" if "right" in mod else "")
    if stay and typ == "end of road": return f"At the end of the road, turn {side} to stay on {road}"
    if stay and typ == "turn": return f"Turn {mod.replace('slight ', 'slightly ')} to stay on {road}"
    if stay: return f"Keep {side or 'straight'} to stay on {road}{tw}"
    if typ == "turn": return f"Turn {mod.replace('slight ', 'slightly ')} onto {road}"
    if typ == "fork": return f"Keep {side} onto {road}{tw}" if side else f"Continue onto {road}{tw}"
    if typ == "off ramp": return f"Take the exit for {road}{tw}"
    if typ == "on ramp": return f"Take the ramp onto {road}{tw}"
    if typ == "merge": return f"Merge onto {road}{tw}"
    if typ == "end of road": return f"At the end of the road, turn {side} onto {road}"
    if "roundabout" in typ or typ == "rotary": return f"At the roundabout, take {road}"
    return f"Continue onto {road}"
KEY = {"turn", "fork", "off ramp", "on ramp", "merge", "end of road", "roundabout", "rotary", "roundabout turn"}
END_R = max(1.5, min(8.0, TOTAL * 0.02))
MIN_RUN = max(3.0, TOTAL * 0.004)
K = A.max_turns or int(np.clip(round(TOTAL / 35) + 4, 6, 18))    # long routes have more must-do splits; the review lists what the cap drops
def chain_text(idx, lead):
    big = sorted(idx, key=lambda i: -steps[i]["distance"])[:3]; names, seen = [], set()
    for i in sorted(big):
        n = display(i)
        if n and ident(i) not in seen: names.append(n); seen.add(ident(i))
    return f"{lead} via " + (", ".join(names) if names else "local streets")
if A.turns_json:
    turns = [dict(steps=t["steps"], title=t["title"], text=t["text"]) for t in json.load(open(A.turns_json))]
else:
    first = [i for i in range(len(steps)) if step_mi[i] < END_R]
    last = [i for i in range(len(steps)) if step_mi[i] > TOTAL - END_R]
    cands, cur_long, last_long_start = [], None, 0
    for i in range(len(steps)):
        if i in last: break
        j = road_after_idx(i); after = ident(j); r = run_miles(i)
        if r >= MIN_RUN and after and after != cur_long:
            if i not in first and steps[i]["maneuver"]["type"] in KEY | {"new name", "continue"}:
                # the decision point: a maneuver between here and the new road (e.g. a roundabout),
                # else the earliest one shortly before (e.g. the fork before a merge)
                j0 = None if steps[i]["maneuver"]["type"] in KEY else next((q for q in range(i, j + 1) if steps[q]["maneuver"]["type"] in KEY), None)
                if j0 is None:
                    j0 = i
                    for q in range(i - 1, last_long_start, -1):
                        if step_mi[i] - step_mi[q] > 1.5: break
                        if steps[q]["maneuver"]["type"] in KEY: j0 = q
                if steps[j0]["maneuver"]["type"] in KEY: cands.append((r, j0, i, j, False))
            cur_long, last_long_start = after, i
        elif i not in first and after and after == cur_long and steps[i]["maneuver"]["type"] in ("fork", "off ramp", "turn", "end of road"):
            # staying on the same road can still be a decision: a fork where the road splits from another
            # (I-64/I-75, I-57/I-64), or a turn / end of road where a route number jogs through town (Corridor H)
            typ_, mod_ = steps[i]["maneuver"]["type"], steps[i]["maneuver"].get("modifier", "")
            refs = {re.sub(r"\s(North|South|East|West)$", "", norm_ref(x.split(":")[0].strip()))
                    for x in re.findall(r"\b(?:I|US)\s?\d+\w*(?:\s(?:North|South|East|West))?", steps[i].get("destinations") or "")}
            decision = (typ_ == "off ramp" and refs - {after}) or (typ_ == "fork" and ("left" in mod_ or "right" in mod_)) \
                or (typ_ in ("turn", "end of road") and mod_ not in ("straight", ""))
            if decision and r >= MIN_RUN: cands.append((r * 0.5, i, i, j, True))
    MERGE_MI = max(1.5, TOTAL * 0.002); dedup = []
    for c in sorted(cands, key=lambda c: c[1]):
        if dedup and step_mi[c[1]] - step_mi[dedup[-1][1]] < MERGE_MI:
            if c[0] > dedup[-1][0] and not c[4]: dedup[-1] = c
            continue
        dedup.append(c)
    keep = sorted(sorted(dedup, reverse=True)[:K], key=lambda c: c[1])
    st_idx = first or [0]
    hw = next((c for c in cands if c[1] > st_idx[-1]), None)
    tail = f", then onto {display(hw[3])}" if hw and step_mi[hw[1]] < END_R * 3 else ""
    turns = [dict(steps=[st_idx[0], st_idx[-1]], title="START", text=chain_text(st_idx, "Head out") + tail)]
    for r, j0, i, j, stay in keep: turns.append(dict(steps=sorted({j0, i}), title=None, text=instruction(j0, j, stay)))
    en_idx = last or [len(steps) - 1]
    turns.append(dict(steps=[en_idx[0], len(steps) - 1], title="DESTINATION", text=chain_text(en_idx, "Final approach")))
# ---- review: every decision-type step the turn list does not cover, with the reason, for a human to check
REVIEW_TYPES = {"turn", "fork", "off ramp", "end of road", "roundabout", "rotary", "roundabout turn", "merge", "on ramp"}
_covered = set(range(turns[0]["steps"][0], turns[0]["steps"][-1] + 1)) | set(range(turns[-1]["steps"][0], len(steps)))
for t in turns[1:-1]: _covered |= set(range(min(t["steps"]), max(t["steps"]) + 1))
REVIEW = []
for i, st in enumerate(steps):
    if i in _covered or st["maneuver"]["type"] not in REVIEW_TYPES: continue
    if A.turns_json: why = "not in --turns-json"
    else:
        kept_at = [step_mi[c[1]] for c in keep]
        near = min(kept_at, key=lambda m: abs(m - step_mi[i])) if kept_at else None
        if any(c[1] == i for c in dedup): why = f"over the {K}-turn cap"
        elif any(c[1] == i for c in cands): why = f"merged with the turn at mile {near:,.1f}"
        elif near is not None and abs(near - step_mi[i]) < MERGE_MI: why = f"within {MERGE_MI:.1f} mi of the turn at mile {near:,.1f}"
        elif ident(road_after_idx(i)) == ident(max(0, i - 1)) or not ident(road_after_idx(i)): why = "same road, not a split or turn"
        else: why = f"next road runs under {MIN_RUN:.1f} mi"
    m_ = st["maneuver"]
    REVIEW.append(dict(step=i, mile=round(float(step_mi[i]), 1), type=m_["type"], modifier=m_.get("modifier", ""), road=display(i),
                       signs=st.get("destinations") or "", why=why))
json.dump(REVIEW, open(f"{WORK}/turn_review.json", "w"), indent=1)
for t in turns:
    t["mile"] = float(step_mi[t["steps"][-1]]); t["first_mile"] = float(step_mi[t["steps"][0]])
    t["locs"] = [steps[j]["maneuver"]["location"] for j in t["steps"]]
    if not t.get("title"): lo, la = t["locs"][-1]; t["title"] = place_name(lo, la)
    t["text"] = re.sub(r"\s+", " ", t["text"]).strip()
turns[-1]["mile"] = TOTAL

# ====================================================================== borders (Natural Earth admin-1: bundled data/admin1.geojson, else GitHub)
crossings = [dict(mile=0.0, state="")]
ADMIN1 = os.path.join(_here, "data", "admin1.geojson")    # US, Canada, Mexico; bundled so no download is needed
try:
    import geopandas as gpd
    sm_ = np.arange(0, TOTAL, max(0.5, TOTAL / 4000))
    lo, la = np.interp(sm_, cum, coords[:, 0]), np.interp(sm_, cum, coords[:, 1])
    if os.path.exists(ADMIN1):
        adm = gpd.read_file(ADMIN1, bbox=(lo.min() - 1, la.min() - 1, lo.max() + 1, la.max() + 1))[["name", "geometry"]]
        _covered = adm.union_all().buffer(0.05).contains(gpd.points_from_xy(lo, la)).mean() if len(adm) else 0
    else: _covered = 0
    if _covered < 0.98:          # the route leaves North America: the full Natural Earth file (online only)
        if PACK: raise RuntimeError("route is outside the bundled North American border data")
        NE = f"{A.cache}/ne"; os.makedirs(NE, exist_ok=True)
        base = "https://raw.githubusercontent.com/nvkelso/natural-earth-vector/master/10m_cultural/ne_10m_admin_1_states_provinces"
        for ext in ("shp", "shx", "dbf", "prj", "cpg"):
            if not os.path.exists(f"{NE}/admin1.{ext}"): open(f"{NE}/admin1.{ext}", "wb").write(http(f"{base}.{ext}", binary=True))
        adm = gpd.read_file(f"{NE}/admin1.shp", encoding="utf-8", bbox=(lo.min() - 1, la.min() - 1, lo.max() + 1, la.max() + 1))[["name", "geometry"]]
    j = gpd.sjoin(gpd.GeoDataFrame(geometry=gpd.points_from_xy(lo, la), crs=4326), adm.to_crs(4326), how="left", predicate="within")
    names = j.sort_index()["name"].groupby(level=0).first().ffill().bfill().fillna("").tolist()
    raw, cur = [], None
    for m, nm in zip(sm_, names):
        if nm != cur: raw.append(dict(mile=float(m), state=nm)); cur = nm
    clean = []
    for i, c in enumerate(raw):
        nxt = raw[i + 1]["mile"] if i + 1 < len(raw) else TOTAL
        if (nxt - c["mile"] >= min(3, TOTAL * 0.01) or i == 0) and (not clean or clean[-1]["state"] != c["state"]): clean.append(c)
    crossings = clean or crossings
except Exception as e:
    print("borders skipped:", e)
# The border data is simplified enough to put river cities on the wrong bank (downtown St. Louis and Cincinnati
# fall in Illinois and Kentucky). On US trips, check the destination's state with Nominatim and, if it differs,
# find the real crossing near the end by bisection (about 6 cached lookups).
def _state_of(m):
    v = place_name(*lonlat_at(m)); return ABBR_US.get(v.split(",")[-1].strip(), "") if "," in v else ""
if IN_US and not PACK and len(crossings) > 0 and crossings[-1]["state"]:
    try:
        _end = _state_of(TOTAL)
        if _end and _end != crossings[-1]["state"]:
            lo_m, hi_m = max(crossings[-1]["mile"], TOTAL - 15), TOTAL
            if _state_of(lo_m) != _end:
                while hi_m - lo_m > 0.3:
                    mid = (lo_m + hi_m) / 2
                    if _state_of(mid) == _end: hi_m = mid
                    else: lo_m = mid
                crossings.append(dict(mile=float(hi_m), state=_end))
                print(f"borders: the destination is in {_end}; crossing found at mile {hi_m:,.1f} (the border data had it in {crossings[-2]['state']})")
    except Exception as e:
        print("destination state check skipped:", e)
# The same at the start (border cities: downtown El Paso falls in Chihuahua): if Nominatim puts the start in another
# state, relabel the first stretch, and if the route really leaves that state soon, bisect for the crossing.
if IN_US and not PACK and len(crossings) > 0 and crossings[0]["state"]:
    try:
        _st = _state_of(0.0)
        if _st and _st != crossings[0]["state"]:
            _was = crossings[0]["state"]
            hi_m = min(crossings[1]["mile"] if len(crossings) > 1 else TOTAL, 15.0)
            crossings[0] = dict(crossings[0], state=_st)
            if _state_of(hi_m) == _st:                       # the whole first stretch is really _st
                if len(crossings) > 1 and crossings[1]["state"] == _st: del crossings[1]
            else:                                            # it leaves _st inside the first stretch: find where
                lo_m = 0.0
                while hi_m - lo_m > 0.3:
                    mid = (lo_m + hi_m) / 2
                    if _state_of(mid) == _st: lo_m = mid
                    else: hi_m = mid
                crossings.insert(1, dict(mile=float(hi_m), state=_was))
            print(f"borders: the start is in {_st} (the border data had it in {_was})")
    except Exception as e:
        print("start state check skipped:", e)

# ====================================================================== spoken text
words, route_num, hm_words = sp.words, sp.route_num, sp.hm_words
def speak(text, cap=True): return sp.speak(text, us=IN_US, cap=cap)   # US road and state conventions only on US trips; cap=False mid-sentence
def main_road(m0, m1):
    tot = {}
    for i, s in enumerate(steps):
        a, b = step_mi[i], step_mi[i] + s["distance"] / MI
        ov = max(0.0, min(b, m1) - max(a, m0))
        if ov > 0 and ident(i): tot[display(i)] = tot.get(display(i), 0) + ov
    return max(tot, key=tot.get) if tot else ""
def states_in(m0, m1): return [c["state"] for c in crossings[1:] if m0 < c["mile"] <= m1 and c["state"]]
nkey = len(turns) - 2
SEGS = [dict(kind="intro", m0=0, m1=0, text=f"This is your route from {FROM} to {TO}: {words(U(TOTAL))} {U.word}, about {hm_words(TOTAL_S)} of driving, "
             f"with {words(nkey)} key turn{'s' if nkey != 1 else ''}.", title="Overview")]
prev_end = 0.0
for ti, t in enumerate(turns):
    if ti == 0:
        a, b = 0.0, min(TOTAL, t["mile"] + 0.3)
        SEGS.append(dict(kind="close", turn=ti, m0=a, m1=b, title="Start: " + t["text"], text=f"Starting from {FROM}: {speak(t['text'])}."))
        prev_end = b; continue
    a = max(prev_end, (t["first_mile"] - 0.35) if ti < len(turns) - 1 else TOTAL - 0.6)
    if a - prev_end >= 1.5:
        road = main_road(prev_end, a); sts = states_in(prev_end, a); d = a - prev_end
        du = U(d); line = (f"Then follow {speak(road, cap=False)} for about {words(du if du < 20 else round(du / 5) * 5)} {U.word}" if road
                           else f"Continue for about {words(du)} {U.word}")
        if sts: line += ", into " + " and then ".join(sts[:3])
        SEGS.append(dict(kind="travel", m0=prev_end, m1=a, title=f"{road or 'Drive'}, {U(d):,.0f} {U.short}", text=line + "."))
    else:
        a = prev_end
    if ti < len(turns) - 1:
        b = min(TOTAL, t["mile"] + 0.3)
        SEGS.append(dict(kind="close", turn=ti, m0=a, m1=b, title=f"Turn {ti}: {t['text']}",
                         text=f"At {U.one} {words(U(t['mile']))}" + (f", near {speak(t['title'])}" if t["title"] else "") + f": {speak(t['text'])}."))
    else:
        b = TOTAL
        a = max(a, TOTAL - 0.6)          # the arrival close-up shows the last stretch, framed tight
        SEGS.append(dict(kind="close", turn=ti, m0=a, m1=b, title="Arrive: " + t["text"], text=f"{speak(t['text'])}."))
    prev_end = b
SEGS.append(dict(kind="outro", m0=TOTAL, m1=TOTAL, title="Arrived", text=f"You have arrived at {speak(TO)}."))

print(f"key turns ({nkey} + start/arrive):")
for i, t in enumerate(turns): print(f"  {i:2d}  mile {t['mile']:7.1f}  {t['title']:<26} {t['text']}")
print("regions:", [(round(c['mile']), c['state']) for c in crossings])
if REVIEW:
    print(f"review: {len(REVIEW)} decision step(s) not in the turn list (check the ones that matter; full list in {WORK}/turn_review.json):")
    for r_ in REVIEW: print(f"  step {r_['step']:3d}  mile {r_['mile']:7,.1f}  {r_['type']:<11} {r_['modifier']:<12} {r_['road'][:28]:<28} {r_['signs'][:34]:<34}  {r_['why']}")
if MISSING_NAMES: print(f"note: no place name in the pack for {len(MISSING_NAMES)} turn(s) ({', '.join(MISSING_NAMES)}); "
                        "their lines and cards leave the name out (add them to data/reverse.json)")
print("script:"); [print(f"  [{s['kind']:<6}] {s['text']}") for s in SEGS]
# ====================================================================== fonts and turn cards (checked before any drawing)
IF = "/usr/share/fonts/opentype/inter/Inter-{}.otf"
def ui(w, s):
    for p in (IF.format(w), "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"):
        if os.path.exists(p): return ImageFont.truetype(p, s)
    return ImageFont.load_default(s)
def serif(s):
    p = "/usr/share/fonts/truetype/google-fonts/Lora-Variable.ttf"
    if not os.path.exists(p): return ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSerif-Bold.ttf", s)
    f = ImageFont.truetype(p, s); f.set_variation_by_name(b"Bold"); return f
F = dict(num=ui("Bold", 19), head=ui("SemiBold", 24), card=ui("Bold", 46), strip_b=ui("Bold", 26), strip=ui("Medium", 23),
         small=ui("Medium", 15), chip_s=ui("SemiBold", 18), chip=serif(40), title=serif(74), sub=ui("Medium", 28))
def wrap(text, font, width=1250):
    lines, cur = [], ""
    for w_ in text.split():
        trial = (cur + " " + w_).strip()
        if font.getlength(trial) <= width or not cur: cur = trial
        else: lines.append(cur); cur = w_
    return lines + [cur]
CARD_FIT = {}
def card_fit(text):
    """Largest card font (46 down to 34 px) that fits the instruction in 3 lines; never drops words."""
    if text not in CARD_FIT:
        for size in range(46, 33, -2):
            f = F["card"] if size == 46 else ui("Bold", size); lines = wrap(text, f)
            if len(lines) <= 3: break
        CARD_FIT[text] = (f, lines)
    return CARD_FIT[text]
for t_ in turns:
    if len(card_fit(t_["text"])[1]) > 3:
        print(f"warning: the card for '{t_['title']}' needs {len(card_fit(t_['text'])[1])} lines; shorten it with --turns-json")

if A.plan_only: sys.exit(0)


# ====================================================================== v3: cameras, flights, narration timing
VW, VH, RATIO = 1280, 720, 1.5          # MapLibre viewport in CSS px; output is 1920x1080
def merc(lon, lat):
    s = math.sin(math.radians(max(-85, min(85, lat))))
    return (lon + 180) / 360, 0.5 - math.log((1 + s) / (1 - s)) / (4 * math.pi)
def unmerc(x, y): return x * 360 - 180, math.degrees(math.atan(math.sinh((0.5 - y) * 2 * math.pi)))
def mile_range_coords(m0, m1):
    i0 = int(max(0, np.searchsorted(cum, m0) - 1)); i1 = int(min(len(cum), np.searchsorted(cum, m1) + 1))
    return coords[i0:max(i1, i0 + 2)]
def fit_cam(m0, m1, pad=(60, 60, 60, 110), zmax=13.5):
    c = mile_range_coords(m0, m1); xs, ys = zip(*[merc(lo, la) for lo, la in c])
    x0, x1, y0, y1 = min(xs), max(xs), min(ys), max(ys)
    top, right, left, bottom = pad
    aw, ah = VW - left - right, VH - top - bottom
    z = math.log2(max(1e-9, min(aw / max(1e-12, (x1 - x0) * 512), ah / max(1e-12, (y1 - y0) * 512))))
    z = float(np.clip(z, 1.5, zmax)); ws = 512 * 2 ** z
    cx = (x0 + x1) / 2 + ((right - left) / 2) / ws; cy = (y0 + y1) / 2 + ((bottom - top) / 2) / ws
    lon, lat = unmerc(cx, cy)
    return dict(center=[lon, lat], zoom=z, bearing=0.0, pitch=0.0)
def bearing_deg(a, b):
    r = math.pi / 180; y = math.sin((b[0] - a[0]) * r) * math.cos(b[1] * r)
    x = math.cos(a[1] * r) * math.sin(b[1] * r) - math.sin(a[1] * r) * math.cos(b[1] * r) * math.cos((b[0] - a[0]) * r)
    return math.degrees(math.atan2(y, x))
def close_cam(seg):
    t = turns[seg["turn"]]
    if seg["turn"] == 0:    # the start can chain several steps over miles: fit them all, gently tilted
        cam = fit_cam(seg["m0"], seg["m1"], pad=(220, 120, 120, 170), zmax=15.0)
        cam.update(zoom=cam["zoom"] - 0.3, pitch=30.0); return cam
    br = bearing_deg(lonlat_at(max(0, t["mile"] - 0.6)), lonlat_at(t["mile"]))
    return dict(center=lonlat_at(max(0, t["mile"] - 0.12)), zoom=15.4 if seg["turn"] == len(turns) - 1 else 15.0, bearing=br, pitch=40.0)
for s in SEGS:
    if s["kind"] in ("intro", "outro"): s["cam"] = fit_cam(0, TOTAL, pad=(320, 150, 150, 110), zmax=12)
    elif s["kind"] == "travel": s["cam"] = fit_cam(s["m0"], s["m1"])
    else: s["cam"] = close_cam(s)

def van_wijk(a, b, rho=1.42):
    """Smooth zoom-and-pan (van Wijk & Nuij 2003; the curve MapLibre's flyTo uses). Returns (f(k)->cam center/zoom, S)."""
    ws = 512 * 2 ** a["zoom"]
    p0 = np.array(merc(*a["center"])) * ws; p1 = np.array(merc(*b["center"])) * ws
    u1 = float(np.hypot(*(p1 - p0))); w0 = max(VW, VH); w1 = w0 / 2 ** (b["zoom"] - a["zoom"]); r2 = rho * rho
    if u1 < 1e-6:
        S = abs(math.log(w1 / w0)) / rho
        return (lambda k: (a["center"], a["zoom"] + (b["zoom"] - a["zoom"]) * k)), S
    def r(i):
        bb = (w1 * w1 - w0 * w0 + (-1 if i else 1) * r2 * r2 * u1 * u1) / (2 * (w1 if i else w0) * r2 * u1)
        return math.log(math.sqrt(bb * bb + 1) - bb)
    r0 = r(0); S = (r(1) - r0) / rho
    def f(k):
        s = k * S; w = math.cosh(r0) / math.cosh(r0 + rho * s)
        u = w0 * ((math.cosh(r0) * math.tanh(r0 + rho * s) - math.sinh(r0)) / r2) / u1
        p = (p0 + (p1 - p0) * u) / ws
        return list(unmerc(*p)), a["zoom"] + math.log2(1 / w)
    return f, S
def ang_lerp(a, b, u): d = ((b - a + 540) % 360) - 180; return a + d * u
FLIGHTS = []
for i in range(len(SEGS) - 1):
    a, b = SEGS[i]["cam"], SEGS[i + 1]["cam"]
    f, S = van_wijk(a, b)
    d = float(np.clip(S / 1.6, 1.0, 2.8))
    if abs(a["bearing"] - b["bearing"]) > 1 or abs(a["pitch"] - b["pitch"]) > 1: d = max(d, 1.4)
    # each rotation (out of a tilted view, into the next) gets about 45% of the flight (see flight_cam):
    # keep it under about 135 deg/s so a U-turn reads as a turn, not a spin, without long flights
    turn_deg = max(abs(((a["bearing"] + 180) % 360) - 180), abs(((b["bearing"] + 180) % 360) - 180))
    d = max(d, min(3.0, turn_deg / (0.45 * 135.0)))
    FLIGHTS.append(dict(a=a, b=b, f=f, dur=d, mile=SEGS[i]["m1"]))
def flight_cam(fl, k):
    e = k * k * (3 - 2 * k); c, z = fl["f"](e); a, b = fl["a"], fl["b"]
    # tilt/rotate late when flying in to a tilted view, early when leaving one; north-up in between
    if b["pitch"] > 0 or abs(b["bearing"]) > 0.5: u = max(0.0, (e - 0.45) / 0.55)
    else: u = 1.0 - max(0.0, 1.0 - e / 0.45)
    if a["pitch"] > 0 or abs(a["bearing"]) > 0.5:
        ua = min(1.0, e / 0.45); br = ang_lerp(a["bearing"], 0.0, ua); pt = a["pitch"] * (1 - ua)
        if b["pitch"] > 0 or abs(b["bearing"]) > 0.5:
            ub = max(0.0, (e - 0.55) / 0.45); br = ang_lerp(br, b["bearing"], ub); pt = pt + b["pitch"] * ub
        return dict(center=c, zoom=z, bearing=br, pitch=pt)
    u = u * u * (3 - 2 * u)
    return dict(center=c, zoom=z, bearing=ang_lerp(0.0, b["bearing"], u), pitch=b["pitch"] * u)

# ====================================================================== narration timing: hold while speaking, fly in the pause
BUDGET = float(np.clip(25 + TOTAL * 0.035, 30, 110))
for s in SEGS:
    s["want"] = float(np.clip((s["m1"] - s["m0"]) / TOTAL * BUDGET, 2.5, 14)) if s["kind"] == "travel" else (5.5 if s["kind"] != "outro" else 4.0)
need_gap = [fl["dur"] + 0.45 for fl in FLIGHTS] + [0.35]
if A.narrate:
    plan = {"title": f"{FROM} to {TO}", "scenes": [{"title": s["title"], "lines": [{"text": sp.respell(s["text"])}]} for s in SEGS]}
    def run_narrate():
        json.dump(plan, open(f"{WORK}/plan.json", "w"), indent=1)
        r = subprocess.run([sys.executable, A.narrate_py, f"{WORK}/plan.json", "--model-dir", A.narrate, "--voice", A.voice, "--gap", "0.35", "--scene-gap", "0.35"],
                           capture_output=True, text=True)
        if r.returncode: print(r.stdout[-2000:], r.stderr[-2000:]); raise SystemExit("narration failed")
        warn = [l for l in r.stdout.splitlines() if "dropped" in l or "cut off" in l]
        if warn: print("narration warnings:", *warn, sep="\n  ")
        return [tuple(map(float, l.split("\t")[:2])) for l in open(f"{WORK}/labels.txt") if l.strip()]
    lab = run_narrate()
    for i, (s, (a, b), sc) in enumerate(zip(SEGS, lab, plan["scenes"])):
        sc["lines"][0]["pause_after"] = round(max(0.35, s["want"] - (b - a), need_gap[i]), 2)
    lab = run_narrate()
    AUDIO = f"{WORK}/narration.wav"; tail = plan["scenes"][-1]["lines"][0]["pause_after"]
    json.dump({**plan, "audio": "narration.wav", "timestamps": "labels.txt"}, open(f"{WORK}/plan_check.json", "w"), indent=1)   # for tools/check_audio.py
else:
    lab, t = [], 0.4
    for i, s in enumerate(SEGS):
        dur = len(s["text"].split()) / 2.4 + 0.3; lab.append((t, t + dur)); t += dur + max(0.35, s["want"] - dur, need_gap[i])   # not "sp": that is the speech module
    AUDIO = None; tail = 4.0
for s, (a, b) in zip(SEGS, lab): s["say0"], s["say1"] = a, b
# shots: hold i, then flight i in the pause after line i
SHOTS, t = [], 0.0
for i, s_ in enumerate(SEGS):
    if i < len(SEGS) - 1:   # hold until the flight must leave to land 0.3 s before the next line starts
        end = max(s_["say1"] + 0.1, SEGS[i + 1]["say0"] - 0.3 - FLIGHTS[i]["dur"])
    else: end = s_["say1"] + tail
    SHOTS.append(dict(kind="hold", seg=i, t0=t, t1=end)); t = end
    if i < len(SEGS) - 1:
        fl = FLIGHTS[i]; SHOTS.append(dict(kind="fly", fl=i, seg=i, t0=t, t1=t + fl["dur"])); t += fl["dur"]
DUR = t
for s, sh in zip(SEGS, [x for x in SHOTS if x["kind"] == "hold"]): s["t0"], s["t1"] = sh["t0"], sh["t1"]
for sh in SHOTS: print(f"  {sh['kind']:<4} {sh['t0']:6.1f}-{sh['t1']:6.1f}  seg {sh['seg']} {SEGS[sh['seg']]['kind']}")
print(f"timeline: {DUR:.1f} s, {len(FLIGHTS)} flights ({sum(f['dur'] for f in FLIGHTS):.0f} s of camera motion)" + (" (narrated)" if AUDIO else ""))
def ease(u): u = min(max(u, 0.0), 1.0); return u * u * (3 - 2 * u)
def hold_mile(s, t):
    if s["kind"] == "travel":
        u = (t - s["t0"]) / max(1e-6, s["t1"] - s["t0"]); return s["m0"] + (s["m1"] - s["m0"]) * (0.25 * ease(u) + 0.75 * min(max(u, 0), 1))
    if s["kind"] == "close":
        u = (t - s["say0"]) / max(0.6, s["t1"] - 0.3 - s["say0"]); return s["m0"] + (s["m1"] - s["m0"]) * ease(u)
    return s["m0"]
def shot_at(t):
    for sh in SHOTS:
        if t < sh["t1"]: return sh
    return SHOTS[-1]
def mile_at(t):
    sh = shot_at(t)
    return hold_mile(SEGS[sh["seg"]], t) if sh["kind"] == "hold" else FLIGHTS[sh["fl"]]["mile"]

# ====================================================================== the map worker (native MapLibre, Node, virtual display)
NODE = f"{A.cache}/node3"; os.makedirs(NODE, exist_ok=True)
MBGL = "6.4.1"            # the version every number in docs/RESULTS.md was measured with; pinned so installs can't drift
_pkg = f"{NODE}/node_modules/@maplibre/maplibre-gl-native/package.json"
if not os.path.exists(_pkg) or json.load(open(_pkg)).get("version") != MBGL:
    try:
        if PACK: raise RuntimeError("offline")
        subprocess.run(["npm", "install", "--prefix", NODE, f"@maplibre/maplibre-gl-native@{MBGL}", "--silent"], check=True)
    except Exception:
        raise SystemExit(f"native MapLibre {MBGL} is not installed in {NODE}/node_modules and can't be installed here.\n"
                         f"Unpack a portable bundle there (node_modules/ plus lib/ with its shared libraries), e.g. the\n"
                         f"maplibre-native-linux-x64 artifact, or run: npm install --prefix {NODE} @maplibre/maplibre-gl-native@{MBGL}")
# The worker: one long-lived native MapLibre map. Commands arrive as JSON lines on stdin; each render answers with
# exactly W*H*4 raw RGBA bytes on stdout, so NOTHING else may ever be written to stdout. (xvfb-run runs its command
# with 2>&1, so the worker is started through `sh -c 'exec node ... 2>>worker.log'` to keep stderr out of the pipe.)
# Resources: online, a sha1(URL) disk cache in front of HTTPS; with a pack, files from the pack only (packPath, plus
# a version-free tile index), and misses are logged with the camera that asked for them, then answered blank
# (blankAnswer in tools/pack.py: the safe blank differs for tiles, glyphs and sprites).
WORKER = r"""
const mbgl=require('@maplibre/maplibre-gl-native');const fs=require('fs'),path=require('path'),https=require('https'),crypto=require('crypto'),readline=require('readline');
const CFG=JSON.parse(fs.readFileSync(process.argv[2]));const CACHE=CFG.cache;fs.mkdirSync(CACHE,{recursive:true});
%PACK_JS%
const TILES=CFG.tile_index?JSON.parse(fs.readFileSync(CFG.tile_index)):{};
let net=0,ctx='',misses=0;
const note=(file,o)=>{if(file)fs.appendFileSync(file,JSON.stringify(o)+'\n');};
function fromPack(url){const p=packPath(url);let f=path.join(CFG.pack_root,p);if(fs.existsSync(f))return fs.readFileSync(f);
 const k=tileKey(p);if(k&&TILES[k])return fs.readFileSync(path.join(CFG.pack_root,TILES[k]));return null;}
function get(url){note(CFG.record_log,{url,ctx});
 if(CFG.pack_root){const b=fromPack(url);if(b)return Promise.resolve({data:b});misses++;note(CFG.missing_log,{url,ctx});return Promise.resolve(blankAnswer(url));}
 const f=path.join(CACHE,crypto.createHash('sha1').update(url).digest('hex'));
 if(fs.existsSync(f))return Promise.resolve({data:fs.readFileSync(f)});net++;
 return new Promise((res,rej)=>{const go=n=>https.get(url,{headers:{'User-Agent':CFG.ua}},r=>{const b=[];r.on('data',d=>b.push(d));r.on('end',()=>{const data=Buffer.concat(b);
   if(r.statusCode===200){fs.writeFileSync(f,data);res({data});}else if(r.statusCode===204||r.statusCode===404)res(blankAnswer(url));else if(n>0)setTimeout(()=>go(n-1),1500);else rej(new Error('HTTP '+r.statusCode+' '+url));});}).on('error',e=>n>0?setTimeout(()=>go(n-1),1500):rej(e));go(3);});}
const req=(r,cb)=>get(r.url).then(x=>cb(null,x)).catch(e=>{console.error('request failed',r.url,e.message);cb(e);});
const style=JSON.parse(fs.readFileSync(CFG.style));
const map=new mbgl.Map({request:req,ratio:%RATIO%});map.load(style);
const render=(m,cam)=>new Promise((res,rej)=>m.render({...cam,width:%VW%,height:%VH%},(e,b)=>e?rej(e):res(b)));
const out=b=>new Promise(r=>process.stdout.write(b,r));
const rl=readline.createInterface({input:process.stdin});const q=[];let busy=false;
rl.on('line',l=>{q.push(JSON.parse(l));pump();});
async function pump(){if(busy)return;busy=true;while(q.length){const c=q.shift();
 try{
  if(c.cmd==='ctx'){ctx=c.v;}
  else if(c.cmd==='route'){ // which part of the route is drawn: none / all / up to a mile
    const red=c.mode==='none'?['==',['get','m1'],-1]:c.mode==='all'?['>=',['get','m1'],-1]:['<=',['get','m1'],c.mile+1e-9];
    const ahead=c.mode==='upto'?['>=',['get','m0'],c.mile-1e-9]:['>=',['get','m1'],-1];
    for(const id of ['route-casing','route-line'])map.setFilter(id,red);map.setFilter('route-ahead',ahead);
    for(const id of ['dot-ring','dot-core'])map.setFilter(id,['==',['get','f'],c.dot===undefined?-1:c.dot]);
    for(const id of c.hide||[])map.setLayoutProperty(id,'visibility','none');for(const id of c.show||[])map.setLayoutProperty(id,'visibility','visible');
  }else if(c.cmd==='render'){await out(await render(map,c.cam));}
  else if(c.cmd==='id'){const idStyle=JSON.parse(fs.readFileSync(c.style));const m=new mbgl.Map({request:(r,cb)=>cb(null,{data:Buffer.alloc(0)}),ratio:%RATIO%});
    m.load(idStyle);const b=await render(m,c.cam);m.release();await out(b);}
  else if(c.cmd==='stats'){console.error(JSON.stringify({net,misses,rss:Math.round(process.memoryUsage().rss/1e6)}));}
 }catch(e){console.error('worker error ['+ctx+']',e.message);process.exit(2);}}busy=false;}
rl.on('close',()=>{const w=()=>{if(busy||q.length)return setTimeout(w,50);map.release();process.exit(0);};w();});
""".replace("%PACK_JS%", packlib.PACK_JS).replace("%RATIO%", str(RATIO)).replace("%VW%", str(VW)).replace("%VH%", str(VH))
open(f"{NODE}/worker.js", "w").write(WORKER)

# style: OpenFreeMap + route pieces split at every segment boundary + curated labels
if PACK:
    _sb = PACK.get(A.style)
    if _sb is None: raise SystemExit(f"the pack has no style for {A.style} ({packlib.url_to_path(A.style)})")
    style = json.loads(_sb)
else:
    style = cached_json("style_" + slug(A.style), lambda: http(A.style))
STYLE_RAW = json.loads(json.dumps(style))          # unmodified, for --make-pack
for l in style["layers"]:
    if l["type"] == "symbol" and not re.search(r"city|town|state|country|shield|village", l["id"]): l.setdefault("layout", {})["visibility"] = "none"
cuts = sorted({0.0, TOTAL} | {float(s["m0"]) for s in SEGS} | {float(s["m1"]) for s in SEGS})
step_m = max(0.25, TOTAL / 1500)
cuts = sorted(set(cuts) | set(np.arange(0, TOTAL, step_m).tolist()))
feats = []
for a, b in zip(cuts, cuts[1:]):
    if b - a < 1e-6: continue
    i0 = int(np.searchsorted(cum, a)); i1 = int(np.searchsorted(cum, b))
    pts = [lonlat_at(a)] + coords[i0:i1].tolist() + [lonlat_at(b)]
    feats.append({"type": "Feature", "properties": {"m0": a, "m1": b}, "geometry": {"type": "LineString", "coordinates": pts}})
style["sources"]["route"] = {"type": "geojson", "data": {"type": "FeatureCollection", "features": feats}}
style["sources"]["blabels"] = {"type": "geojson", "data": {"type": "FeatureCollection", "features": [
    {"type": "Feature", "properties": {"t": FROM}, "geometry": {"type": "Point", "coordinates": lonlat_at(0)}},
    {"type": "Feature", "properties": {"t": TO}, "geometry": {"type": "Point", "coordinates": lonlat_at(TOTAL)}}]}}
W_CAS = ["interpolate", ["linear"], ["zoom"], 4, 5, 10, 8, 15, 15]
W_RED = ["interpolate", ["linear"], ["zoom"], 4, 2.6, 10, 4.5, 15, 9]
first_sym = next(i for i, l in enumerate(style["layers"]) if l["type"] == "symbol")
style["layers"][first_sym:first_sym] = [
    {"id": "route-ahead", "type": "line", "source": "route", "layout": {"line-cap": "round", "line-join": "round"},
     "paint": {"line-color": "#4a2c1a", "line-width": ["interpolate", ["linear"], ["zoom"], 4, 1.6, 15, 3.5], "line-dasharray": [1, 1.6]}},
    {"id": "route-casing", "type": "line", "source": "route", "layout": {"line-cap": "round", "line-join": "round"}, "paint": {"line-color": "#5a0c0c", "line-width": W_CAS}},
    {"id": "route-line", "type": "line", "source": "route", "layout": {"line-cap": "round", "line-join": "round"}, "paint": {"line-color": "#d62020", "line-width": W_RED}}]
style["layers"].append({"id": "briefing-labels", "type": "symbol", "source": "blabels",
    "layout": {"text-field": ["get", "t"], "text-font": ["Noto Sans Bold"], "text-size": 17, "text-allow-overlap": True, "text-ignore-placement": True,
               "text-anchor": "bottom", "text-offset": [0, -0.9]}, "paint": {"text-color": "#1c140c", "text-halo-color": "#fffaf0", "text-halo-width": 2.5}})
# The you-are-here dot during flights: one point per flight (its mile is fixed while the camera moves),
# drawn by MapLibre itself, so it sits on the road in any camera. Sizes match the dot Python draws in holds
# (Pillow outlines grow inward, MapLibre strokes grow outward; CSS px = output px / RATIO).
style["sources"]["flightdot"] = {"type": "geojson", "data": {"type": "FeatureCollection", "features": [
    {"type": "Feature", "properties": {"f": i, "r": 15 if SEGS[i + 1]["kind"] == "close" else 12},
     "geometry": {"type": "Point", "coordinates": lonlat_at(fl["mile"])}} for i, fl in enumerate(FLIGHTS)]}}
style["layers"] += [
    {"id": "dot-ring", "type": "circle", "source": "flightdot", "filter": ["==", ["get", "f"], -1],
     "paint": {"circle-radius": ["/", ["+", ["get", "r"], 4], RATIO], "circle-opacity": 0, "circle-stroke-color": "rgb(30,110,255)",
               "circle-stroke-width": 5 / RATIO, "circle-pitch-alignment": "viewport", "circle-pitch-scale": "viewport"}},
    {"id": "dot-core", "type": "circle", "source": "flightdot", "filter": ["==", ["get", "f"], -1],
     "paint": {"circle-radius": ["/", ["-", ["get", "r"], 4], RATIO], "circle-color": "rgb(30,110,255)", "circle-stroke-color": "#ffffff",
               "circle-stroke-width": 4 / RATIO, "circle-pitch-alignment": "viewport", "circle-pitch-scale": "viewport"}}]
EXTRUDE = [l["id"] for l in style["layers"] if l["type"] == "fill-extrusion"]
json.dump(style, open(f"{WORK}/style.json", "w"))

class Worker:
    def __init__(self, record=False):
        self.logf = f"{WORK}/worker.log"; open(self.logf, "w").close()
        self.miss_f = f"{WORK}/missing.jsonl"; open(self.miss_f, "w").close()
        self.rec_f = f"{WORK}/requests.jsonl" if record else None
        if self.rec_f: open(self.rec_f, "w").close()
        cfg = dict(style=f"{WORK}/style.json", cache=f"{A.cache}/res", ua=UA, record_log=self.rec_f,
                   pack_root=str(PACK.root) if PACK else None, tile_index=str(PACK.index_file) if PACK else None,
                   missing_log=self.miss_f if PACK else None)
        json.dump(cfg, open(f"{WORK}/worker.json", "w"), indent=1)
        env = {**os.environ, "LIBGL_ALWAYS_SOFTWARE": "1", "RV_LOG": self.logf}
        if os.path.isdir(f"{NODE}/lib"):        # portable bundles ship their shared libraries here
            env["LD_LIBRARY_PATH"] = f"{NODE}/lib" + (":" + env["LD_LIBRARY_PATH"] if env.get("LD_LIBRARY_PATH") else "")
        self.p = subprocess.Popen(["xvfb-run", "-a", "-s", "-screen 0 1920x1080x24", "sh", "-c", 'exec node "$0" "$1" 2>>"$RV_LOG"',
                                   f"{NODE}/worker.js", f"{WORK}/worker.json"],
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=open(self.logf, "a"), cwd=NODE, env=env)
        self.mode = None; self.ctx_v = None; self.seen_miss = 0
    def send(self, obj): self.p.stdin.write((json.dumps(obj) + "\n").encode()); self.p.stdin.flush()
    def ctx(self, v):
        if v != self.ctx_v: self.send({"cmd": "ctx", "v": v}); self.ctx_v = v
    def missing(self):
        """{url: [camera labels]} for every resource the pack lacked so far."""
        out = {}
        for l in open(self.miss_f):
            if l.strip():
                o = json.loads(l); out.setdefault(o["url"], [])
                if o["ctx"] not in out[o["url"]]: out[o["url"]].append(o["ctx"])
        return out
    def fail_report(self, why):
        miss = self.missing()
        if miss:
            json.dump(miss, open(f"{WORK}/missing.json", "w"), indent=1)
            print(f"{why}: the pack lacks {len(miss)} resource(s) (list with the cameras that need them: {WORK}/missing.json):")
            for u, c in list(miss.items())[:8]: print(f"  {u}   <- {c[0]}" + (f" (+{len(c) - 1} more)" if len(c) > 1 else ""))
            print("Make the list for a top-up with --asset-plan, or draw them blank with --on-missing blank.")
        log = open(self.logf).read().strip()
        if log: print("worker.log:\n" + log[-1500:])
        raise SystemExit(why)
    def read(self):
        n = W * H * 4; buf = self.p.stdout.read(n)
        if len(buf) != n: self.fail_report(f"map worker stopped (see {self.logf})")
        if PACK and ON_MISSING == "fail" and os.path.getsize(self.miss_f) > self.seen_miss:
            self.fail_report("missing map data")
        return np.frombuffer(buf, np.uint8).reshape(H, W, 4)[..., :3]
    def route(self, mode, mile=0.0, pitch=0.0, dot=-1):
        key = (mode, round(mile, 6), pitch > 0, dot)
        if key == self.mode: return
        self.send({"cmd": "route", "mode": mode, "mile": mile, "dot": dot, "show" if pitch > 0 else "hide": EXTRUDE}); self.mode = key
    def render(self, cam): self.send({"cmd": "render", "cam": cam}); return self.read()
    def id_render(self, style_path, cam): self.send({"cmd": "id", "style": style_path, "cam": cam}); return self.read()
    def close(self):
        self.send({"cmd": "stats"}); self.p.stdin.close(); self.p.wait()
        miss = self.missing()
        if miss:
            json.dump(miss, open(f"{WORK}/missing.json", "w"), indent=1)
            print(f"note: {len(miss)} map resource(s) were missing from the pack and drawn blank; list: {WORK}/missing.json")
        elif os.path.exists(f"{WORK}/missing.json"): os.remove(f"{WORK}/missing.json")

def hold_label(i):
    s = SEGS[i]
    return f"hold {i} {s['kind']}" + (f" turn {s['turn']}" if s["kind"] == "close" else "")
def flight_label(i): return f"flight {i} ({SEGS[i]['kind']} {i} -> {SEGS[i + 1]['kind']} {i + 1})"

# ====================================================================== held views: plain + full route + ID image
def hold_layers(seg):
    """Render the three images for a held view; return what the compositor needs."""
    cam = seg["cam"]
    mpp = 78271.517 * math.cos(math.radians(cam["center"][1])) / 2 ** cam["zoom"]       # metres per CSS px at the centre
    margin = TOTAL if seg["kind"] in ("intro", "outro") else max(3.0, (seg["m1"] - seg["m0"]) * 0.6)
    a, b = max(0.0, seg["m0"] - margin), min(TOTAL, seg["m1"] + margin)
    seg_mi = max(0.004, 2.5 * mpp / MI)
    if (b - a) / seg_mi > 60000: seg_mi = (b - a) / 60000
    ms = np.arange(a, b + seg_mi, seg_mi); ms[-1] = min(ms[-1], b)
    lo, la = np.interp(ms, cum, coords[:, 0]), np.interp(ms, cum, coords[:, 1])
    idf = [{"type": "Feature", "properties": {"i": int(i)}, "geometry": {"type": "LineString", "coordinates": [[lo[i], la[i]], [lo[i + 1], la[i + 1]]]}}
           for i in range(len(ms) - 1)]
    W_ID = ["interpolate", ["linear"], ["zoom"], 4, 7, 10, 10, 15, 17]
    ids = {"version": 8, "sources": {"r": {"type": "geojson", "data": {"type": "FeatureCollection", "features": idf}}}, "layers": [
        {"id": "bg", "type": "background", "paint": {"background-color": "#000000"}},
        {"id": "id", "type": "line", "source": "r", "layout": {"line-cap": "butt", "line-join": "round"},
         "paint": {"line-width": W_ID, "line-color": ["rgb", ["%", ["get", "i"], 256], ["floor", ["/", ["get", "i"], 256]], 255]}}]}
    path = f"{WORK}/idstyle.json"; json.dump(ids, open(path, "w"))
    WK.route("none", pitch=cam["pitch"]); plain = WK.render(cam)
    WK.route("all", pitch=cam["pitch"]); full = WK.render(cam)
    idimg = WK.id_render(path, cam)
    core = idimg[..., 2] == 255
    idx = idimg[..., 0].astype(np.int32) + 256 * idimg[..., 1].astype(np.int32)
    milegrid = np.where(core, ms[np.clip(idx, 0, len(ms) - 1)], np.inf).astype(np.float32)
    from scipy.ndimage import minimum_filter
    diff = np.any(full != plain, axis=2)
    wide = np.where(diff, minimum_filter(milegrid, size=11), np.inf).astype(np.float32)   # reveal mile per pixel; inf = never
    dy, dx = np.nonzero(diff)
    box = (int(dy.min()), int(dy.max()) + 1, int(dx.min()), int(dx.max()) + 1) if len(dy) else (0, 0, 0, 0)
    yy, xx = np.nonzero(core); mv = milegrid[core]; o = np.argsort(mv)
    return dict(plain=np.ascontiguousarray(plain), full=np.ascontiguousarray(full), wide=wide, box=box,
                ys=yy[o], xs=xx[o], mv=mv[o], step=seg_mi)
def screen_pos(L, m):
    """Exact screen position of route mile m in a held view, from the ID image (works under tilt)."""
    lo_, hi_ = np.searchsorted(L["mv"], m - 2 * L["step"]), np.searchsorted(L["mv"], m + 0.5 * L["step"])
    if hi_ <= lo_: return None
    return float(L["xs"][lo_:hi_].mean()), float(L["ys"][lo_:hi_].mean())

# ====================================================================== drawing (overlays on top of the map)
sm = ease
def fmt_hm(s):
    s = max(0, int(s)); h, m = divmod(s // 60, 60); return f"{h} h {m:02d} min" if h else f"{m} min"
def state_at(m):
    st = crossings[0]["state"]
    for c in crossings:
        if c["mile"] <= m: st = c["state"]
    return st
def seg_at(t): return shot_at(t)["seg"]

def draw_marks(d, L, seg, m, t):
    """Turn markers (flat views) and the you-are-here dot, placed from the ID image."""
    close = seg["kind"] == "close"
    if not close:
        for i, tt in enumerate(turns):
            p = screen_pos(L, tt["mile"])
            if p is None: continue
            x, y = p
            if not (0 < x < W and 0 < y < H - 104): continue
            if i == len(turns) - 1: d.regular_polygon((x, y, 17), 5, fill=(255, 214, 0), outline=(40, 30, 20), width=3); continue
            if i == 0:          # start: green "go" marker, so it can't be read as turn 5
                d.ellipse([x - 16, y - 16, x + 16, y + 16], fill=(34, 160, 70), outline="white", width=3)
                d.polygon([(x - 5, y - 8), (x - 5, y + 8), (x + 9, y)], fill="white"); continue
            done = tt["mile"] <= m
            d.ellipse([x - 15, y - 15, x + 15, y + 15], fill=(40, 30, 20) if done else (255, 214, 0), outline="white" if done else (40, 30, 20), width=3)
            d.text((x, y), str(i), font=F["num"], fill="white" if done else (25, 20, 15), anchor="mm")
    if seg["kind"] in ("intro", "outro"): return
    p = screen_pos(L, m)
    if p is None: return
    hx, hy = p; r_ = 15 if close else 12; pr = r_ + 9 + 7 * math.sin(t * 6)
    d.ellipse([hx - pr, hy - pr, hx + pr, hy + pr], outline=(30, 110, 255), width=5)
    d.ellipse([hx - r_, hy - r_, hx + r_, hy + r_], fill=(30, 110, 255), outline="white", width=4)

def draw_card(d, seg):
    tt = turns[seg["turn"]]
    head = ("START  ·  " + FROM.upper()) if seg["turn"] == 0 else ("DESTINATION  ·  " + TO.upper()) if seg["turn"] == len(turns) - 1 \
        else f"TURN {seg['turn']} OF {nkey}  ·  {U.one.upper()} {U(tt['mile']):,.0f}" + (f"  ·  {tt['title'].upper()}" if tt["title"] else "")
    f, lines = card_fit(tt["text"]); lh = int(f.size * 1.22)
    d.rounded_rectangle([28, 24, 28 + max([f.getlength(l) for l in lines] + [F["head"].getlength(head)]) + 64, 24 + 70 + lh * len(lines)], radius=20, fill=(28, 22, 16))
    d.text((60, 42), head, font=F["head"], fill=(255, 214, 0))
    for i, l in enumerate(lines): d.text((60, 78 + lh * i), l, font=f, fill="white")

def overlays(fr, t, m):
    d = ImageDraw.Draw(fr, "RGBA"); y0 = H - 104
    d.rectangle([0, y0, W, H], fill=(28, 22, 16))
    head = f"{FROM}  →  {TO}"
    while d.textlength(head, font=F["strip_b"]) > 900: head = head[:-2]
    d.text((32, y0 + 14), head, font=F["strip_b"], fill="white")
    st = state_at(m)
    if st: d.text((40 + d.textlength(head, font=F["strip_b"]), y0 + 16), f"  ·  {st}", font=F["strip"], fill=(200, 190, 175))
    left_s = TOTAL_S - float(np.interp(m, step_mi, step_t))
    d.text((W - 32, y0 + 14), f"{U(m):,.0f} {U.short} done   ·   {U(TOTAL - m):,.0f} {U.short} left   ·   ~{fmt_hm(left_s)} to go", font=F["strip"], fill=(225, 218, 205), anchor="ra")
    nxt = next((k for k, tt in enumerate(turns) if tt["mile"] > m + 0.05 and k > 0), None)
    txt = (f"{'Arrive' if nxt == len(turns) - 1 else f'Next turn {nxt}'}: {turns[nxt]['text']}   ·   in {U(turns[nxt]['mile'] - m):,.1f} {U.short}"
           if nxt is not None else f"You have arrived: {TO}.")
    while d.textlength(txt, font=F["strip"]) > W - 64: txt = txt[:-2]
    d.text((32, y0 + 50), txt, font=F["strip"], fill=(255, 214, 0))
    bx0, bx1, by = 32, W - 32, H - 12
    d.rounded_rectangle([bx0, by - 5, bx1, by + 5], radius=5, fill=(85, 72, 58))
    d.rounded_rectangle([bx0, by - 5, bx0 + (bx1 - bx0) * m / TOTAL, by + 5], radius=5, fill=(214, 32, 32))
    for c in crossings[1:]:
        x = bx0 + (bx1 - bx0) * c["mile"] / TOTAL; d.line([x, by - 9, x, by + 9], fill=(230, 220, 200), width=2)
    for tt in turns[1:-1]:
        x = bx0 + (bx1 - bx0) * tt["mile"] / TOTAL; d.ellipse([x - 5, by - 5, x + 5, by + 5], fill=(255, 214, 0))
    d.text((W - 20, y0 - 6), "OpenFreeMap © OpenMapTiles · Data from OpenStreetMap · Route: OSRM · Preview, not for navigation",
           font=F["small"], fill=(25, 25, 25), anchor="rd", stroke_width=3, stroke_fill=(250, 246, 236, 235))
    sh = shot_at(t)
    for c, tc in CHIPS:                         # small "now entering" chip while the dot crosses a border
        if tc <= t < tc + 3.0 and sh["kind"] == "hold":
            a = min(1, (t - tc) / 0.3, (tc + 3.0 - t) / 0.4)
            w_ = max(d.textlength(c["state"].upper(), font=F["chip"]), 200) + 56
            d.rounded_rectangle([W - 28 - w_, 24, W - 28, 124], radius=16, fill=(250, 244, 228, int(235 * a)), outline=(92, 66, 38, int(255 * a)), width=3)
            d.text((W - 28 - w_ / 2, 44), "NOW ENTERING", font=F["chip_s"], fill=(140, 30, 30, int(255 * a)), anchor="mm")
            d.text((W - 28 - w_ / 2, 88), c["state"].upper(), font=F["chip"], fill=(50, 34, 20, int(255 * a)), anchor="mm")
    if sh["kind"] != "hold": return
    s = SEGS[sh["seg"]]
    if s["kind"] in ("intro", "outro"):
        a = min(1.0, (t - s["t0"]) / 0.5) if s["kind"] == "outro" else min(1.0, (s["t1"] - t) / 0.6)
        if a <= 0: return
        tt = f"{FROM} to {TO}" if s["kind"] == "intro" else f"You made it to {TO}"
        ss = (f"{U(TOTAL):,.0f} {U.word}  ·  about {fmt_hm(TOTAL_S)} of driving  ·  {nkey} key turn{'s' if nkey != 1 else ''}" if s["kind"] == "intro"
              else f"{U(TOTAL):,.0f} {U.word} from {FROM}")
        ft = F["title"]
        while d.textlength(tt, font=ft) > 1300 and ft.size > 40: ft = serif(ft.size - 4)
        ov = Image.new("RGBA", (W, H), (0, 0, 0, 0)); od = ImageDraw.Draw(ov)
        od.rounded_rectangle([W / 2 - 700, 150, W / 2 + 700, 370], radius=24, fill=(250, 244, 228, int(240 * a)), outline=(92, 66, 38, int(255 * a)), width=5)
        od.text((W / 2, 238), tt, font=ft, fill=(50, 34, 20, int(255 * a)), anchor="mm")
        od.text((W / 2, 322), ss, font=F["sub"], fill=(140, 30, 30, int(255 * a)), anchor="mm")
        fr.paste(ov, (0, 0), ov)
    elif s["kind"] == "close":
        draw_card(d, s)

# ====================================================================== frames
WK = Worker(record=PLANNING)
CACHE = {}
STATS = dict(hold_prep=0.0, fly=0.0, compose=0.0, overlay=0.0, n_fly=0, n_hold=0)
def hold_L(i):
    if ("L", i) not in CACHE:
        for k in [k for k in CACHE if k[0] == "L"]: del CACHE[k]
        WK.ctx(hold_label(i))
        t0 = time.time(); CACHE[("L", i)] = hold_layers(SEGS[i]); STATS["hold_prep"] += time.time() - t0; STATS["n_hold"] += 1
    return CACHE[("L", i)]
def fly_img(i, k):
    """Map image for flight i at progress k: route drawn up to the boundary mile, no 3D buildings."""
    key = ("F", i, round(k, 5))
    if key in CACHE: return CACHE[key]
    t0 = time.time(); fl = FLIGHTS[i]
    WK.ctx(f"{flight_label(i)} k={k:.3f}")
    WK.route("upto", fl["mile"], pitch=0.0, dot=i); img = WK.render(flight_cam(fl, k))
    STATS["fly"] += time.time() - t0; STATS["n_fly"] += 1
    if k in (0.0, 1.0): CACHE[key] = img
    return img
BLEND = 0.35        # seconds: 3D buildings and the held view fade in/out instead of popping
CHIPS = []          # (crossing, time the dot crosses it), computed once
for c in crossings[1:]:
    s = next((s for s in SEGS if s["kind"] == "travel" and s["m0"] <= c["mile"] <= s["m1"]), None)
    if s is None or not c["state"]: continue
    ts_ = np.linspace(s["t0"], s["t1"], 200); CHIPS.append((c, float(np.interp(c["mile"], [hold_mile(s, x) for x in ts_], ts_))))
def frame(t):
    sh = shot_at(t); m = mile_at(t)
    if sh["kind"] == "fly":
        k = (t - sh["t0"]) / (sh["t1"] - sh["t0"]); img = fly_img(sh["fl"], min(max(k, 0.0), 1.0))
        fr = Image.fromarray(np.ascontiguousarray(img))
    else:
        i = sh["seg"]; L = hold_L(i); t0 = time.time()
        img = L["plain"].copy(); y0, y1, x0, x1 = L["box"]
        np.copyto(img[y0:y1, x0:x1], L["full"][y0:y1, x0:x1], where=(L["wide"][y0:y1, x0:x1] <= m + 1e-6)[..., None])
        if i > 0 and t - sh["t0"] < BLEND:
            u = sm((t - sh["t0"]) / BLEND); img = (fly_img(i - 1, 1.0) * (1 - u) + img * u).astype(np.uint8)
        elif i < len(SEGS) - 1 and sh["t1"] - t < BLEND:
            u = sm((sh["t1"] - t) / BLEND); img = (fly_img(i, 0.0) * (1 - u) + img * u).astype(np.uint8)
        fr = Image.fromarray(img)
        d = ImageDraw.Draw(fr, "RGBA"); draw_marks(d, L, SEGS[i], m, t)
        STATS["compose"] += time.time() - t0
    t0 = time.time(); overlays(fr, t, m); STATS["overlay"] += time.time() - t0
    return fr

# ====================================================================== asset planning and packs
def glyph_urls():
    """Glyph ranges every font stack may need beyond what an empty-tile dry run can reveal: Latin, Latin
    Extended, general punctuation (dashes, quotes). A few KB each."""
    stacks = {",".join(l["layout"]["text-font"]) for l in style["layers"]
              if isinstance(l.get("layout", {}).get("text-font"), list) and l.get("layout", {}).get("visibility") != "none"}
    return sorted(style["glyphs"].replace("{fontstack}", urllib.parse.quote(st, safe=",")).replace("{range}", r)
                  for st in stacks for r in ("0-255", "256-511", "8192-8447"))
def kind_of(url):
    if re.search(r"/\d+/\d+/\d+\.(pbf|mvt)$", url): return "tile"
    if re.search(r"/\d+/\d+/\d+\.(png|jpg|jpeg|webp)$", url): return "raster-tile"
    if "/fonts/" in url: return "glyphs"
    if "/sprites/" in url: return "sprite"
    if url == A.style: return "style"
    return "tilejson" if url.rstrip("/").endswith("/planet") else "other"
def compress_ctx(labels):
    """'flight 3 (...) k=0.000', ... -> 'flight 3 (...) k=0.000-0.400'; holds stay as they are."""
    fl, out = {}, []
    for c in labels:
        m = re.match(r"^(flight .*) k=([\d.]+)$", c)
        if m: fl.setdefault(m.group(1), []).append(float(m.group(2)))
        elif c not in out: out.append(c)
    return out + [f"{f} k={min(v):.3f}-{max(v):.3f}" for f, v in fl.items()]
def flight_samples(fl):
    """Camera positions that cover every tile a flight can request whatever the narration's timing: three
    samples per output frame, plus both sides of every integer-zoom crossing (where the tile pyramid switches
    level and the new level's cover is widest; a regular grid can step over that moment)."""
    n = max(3, int(round(fl["dur"] * FPS * 3)) + 1)
    ks = set(np.linspace(0, 1, n).tolist())
    zf = lambda k: math.floor(flight_cam(fl, k)["zoom"])
    grid = np.linspace(0, 1, 2001); zs = [zf(k) for k in grid]
    for a, b, za, zb in zip(grid, grid[1:], zs, zs[1:]):
        if za == zb: continue
        for _ in range(30):                     # bisect to the crossing
            m = (a + b) / 2
            if zf(m) == za: a = m
            else: b = m
        ks.update((max(0.0, a - 1e-4), a, b, min(1.0, b + 1e-4)))
    return sorted(ks)
def asset_plan():
    """Dry run: every camera the video uses (each hold; each flight densely, see flight_samples), recording
    each resource MapLibre asks for and which camera asked."""
    t0 = time.time()
    for i, s in enumerate(SEGS):
        WK.ctx(hold_label(i)); WK.route("none", pitch=s["cam"]["pitch"]); WK.render(s["cam"])
    for i, fl in enumerate(FLIGHTS):
        for k in flight_samples(fl):
            WK.ctx(f"{flight_label(i)} k={k:.4f}")
            WK.route("upto", fl["mile"], pitch=0.0, dot=i); WK.render(flight_cam(fl, k))
    WK.close()
    used = {}
    for l in open(WK.rec_f):
        if l.strip():
            o = json.loads(l); used.setdefault(o["url"], []).append(o["ctx"])
    for u in glyph_urls(): used.setdefault(u, []).append("standard glyph ranges")
    res = []
    for u, c in sorted(used.items()):
        have = bool(PACK.path_for(u)) if PACK else os.path.exists(f"{A.cache}/res/" + hashlib.sha1(u.encode()).hexdigest())
        res.append(dict(url=u, path=packlib.url_to_path(u), kind=kind_of(u), have=have, used_by=compress_ctx(c)))
    rev = []
    for i, t in enumerate(turns[1:-1], 1):
        lo_, la_ = t["locs"][-1]; key = packlib.reverse_key(lo_, la_)
        rev.append(dict(key=key, lon=lo_, lat=la_, turn=i, have=bool(t["title"])))
    needs = {"schema": packlib.NEEDS_SCHEMA, "route": {"from": A.src, "to": A.dst}, "style": A.style,
             "pack": A.assets, "made_with": TOOL_COMMIT, "seconds": round(time.time() - t0, 1),
             "counts": {k: sum(1 for r in res if r["kind"] == k) for k in sorted({r["kind"] for r in res})},
             "missing": sum(1 for r in res if not r["have"]),
             "data": {"geocode": [A.src, A.dst] + (A.via or []), "route": True, "reverse": rev,
                      "reverse_all_maneuvers": [packlib.reverse_key(*st["maneuver"]["location"]) for st in steps
                                                if st["maneuver"]["type"] in KEY]},
             "resources": res}
    return needs
def git_commit():
    try: return subprocess.run(["git", "-C", _here, "rev-parse", "--short", "HEAD"], capture_output=True, text=True, timeout=5).stdout.strip() or None
    except Exception: return None
TOOL_COMMIT = git_commit()
if PLANNING:
    needs = asset_plan()
    if A.asset_plan:
        json.dump(needs, open(A.asset_plan, "w"), indent=1)
        print(f"asset plan: {len(needs['resources'])} resources {needs['counts']}, {needs['missing']} not available"
              + (" in the pack" if PACK else "") + f"; {needs['seconds']} s -> {A.asset_plan}")
    if A.make_pack:
        resources, failed = {}, []
        for r in needs["resources"]:
            f = f"{A.cache}/res/" + hashlib.sha1(r["url"].encode()).hexdigest()
            if not os.path.exists(f):            # glyph ranges no camera asked for yet
                try: open(f, "wb").write(http(r["url"], binary=True))
                except Exception as e: failed.append(r["url"]); continue
            resources[r["url"]] = open(f, "rb").read()
        resources[A.style] = json.dumps(STYLE_RAW).encode()
        geo = {q: cached_json("geo_" + slug(q), lambda: None) for q in [A.src, A.dst] + (A.via or [])
               if not re.match(r"^\s*-?\d+(\.\d+)?\s*,\s*-?\d+(\.\d+)?\s*$", q)}
        locs = sorted({tuple(st["maneuver"]["location"]) for st in steps if st["maneuver"]["type"] in KEY}
                      | {tuple(t["locs"][-1]) for t in turns[1:-1]})
        print(f"place names for {len(locs)} maneuvers (Nominatim, 1/s, cached)...", flush=True)
        reverse = {packlib.reverse_key(lo_, la_): place_name(lo_, la_) for lo_, la_ in locs}
        man = packlib.write_pack(A.make_pack, {"from": A.src, "to": A.dst}, A.style, resources,
                                 {"geocode.json": geo, "route.json": route, "reverse.json": reverse},
                                 {"created": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "created_by": "routevid3 --make-pack",
                                  "tool_commit": TOOL_COMMIT, "attribution": "OpenFreeMap © OpenMapTiles Data from OpenStreetMap; "
                                  "route OSRM; geocoding Nominatim (OpenStreetMap)"})
        print(f"pack: {A.make_pack} ({len(man['files'])} files, {os.path.getsize(A.make_pack) / 1e6:.1f} MB)"
              + (f"; {len(failed)} glyph range(s) not available: {failed[:3]}" if failed else ""))
    sys.exit()

json.dump({"tool_commit": TOOL_COMMIT, "mbgl": MBGL, "style": A.style, "pack": A.assets,
           "pack_sha256": (PACK.root.name if PACK and len(PACK.root.name) == 64 else None),
           "pack_created_by": PACK.manifest.get("created_by") if PACK else None, "on_missing": ON_MISSING if PACK else None,
           "time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}, open(f"{WORK}/provenance.json", "w"), indent=1)


def contact_sheet(path, frame_fn, segs, label_font, cols=4, tw=480, th=270):
    """One image with a thumbnail of every narrated view (at the middle of its line), to check a video before rendering it."""
    rows = (len(segs) + cols - 1) // cols; cap = 54
    sheet = Image.new("RGB", (cols * tw, rows * (th + cap)), (28, 22, 16)); d = ImageDraw.Draw(sheet)
    for i, s in enumerate(segs):
        t = min(max((s["say0"] + s["say1"]) / 2, s["t0"] + 0.1), s["t1"] - 0.1)
        x, y = (i % cols) * tw, (i // cols) * (th + cap)
        sheet.paste(frame_fn(t).resize((tw, th), Image.LANCZOS), (x, y))
        txt = f"{i + 1}  ·  {int(t // 60)}:{int(t % 60):02d}  ·  {s['text']}"
        while label_font.getlength(txt) > tw - 16 and len(txt) > 10: txt = txt[:-2]
        d.text((x + 8, y + th + 6), txt if txt.endswith(s["text"][-3:]) else txt.rstrip() + "…", font=label_font, fill=(240, 232, 218))
    sheet.save(path, quality=85); return sheet.size
if A.contact_sheet:
    print("contact sheet: rendering", len(SEGS), "views...", flush=True); t0_ = time.time()
    sz = contact_sheet(A.contact_sheet, frame, SEGS, ui("Medium", 15))
    WK.close(); print(f"contact sheet: {A.contact_sheet} ({sz[0]}x{sz[1]}, {len(SEGS)} views, {time.time() - t0_:.0f} s)"); sys.exit()
if A.stills:
    os.makedirs(f"{WORK}/stills", exist_ok=True)
    for tt in sorted(float(x) for x in A.stills.split(",")):
        frame(tt).save(f"{WORK}/stills/still_{tt:06.1f}.jpg", quality=88); print("still", tt, shot_at(tt)["kind"], f"seg {shot_at(tt)['seg']}")
    WK.close(); print("stills in", f"{WORK}/stills"); sys.exit()

# ====================================================================== subtitles, chapters, encode
def ts(x): h, r = divmod(x, 3600); m, s = divmod(r, 60); return f"{int(h):02d}:{int(m):02d}:{s:06.3f}".replace(".", ",")
with open(f"{WORK}/subs.srt", "w") as fh:
    for i, s in enumerate(SEGS): fh.write(f"{i + 1}\n{ts(s['say0'])} --> {ts(s['say1'])}\n{s['text']}\n\n")
with open(f"{WORK}/chapters.txt", "w") as fh:
    fh.write(f";FFMETADATA1\ntitle=Route briefing: {FROM} to {TO}\n")
    for i, s in enumerate(SEGS):
        end = SEGS[i + 1]["t0"] if i < len(SEGS) - 1 else DUR
        fh.write(f"[CHAPTER]\nTIMEBASE=1/1000\nSTART={int(s['t0'] * 1000)}\nEND={int(max(end, s['t0'] + 0.01) * 1000)}\ntitle={s['title'].replace('=', '-')}\n")
cmd = ["ffmpeg", "-y", "-nostdin", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}", "-r", str(FPS), "-i", "-"]
if AUDIO: cmd += ["-i", AUDIO]
cmd += ["-i", f"{WORK}/subs.srt", "-i", f"{WORK}/chapters.txt", "-map", "0:v"]
n_in = 1
if AUDIO: cmd += ["-map", "1:a"]; n_in = 2
cmd += ["-map", f"{n_in}:s", "-map_metadata", str(n_in + 1), "-map_chapters", str(n_in + 1),
        "-c:v", "libx264", "-preset", "veryfast", "-tune", "animation", "-crf", str(A.crf), "-maxrate", A.maxrate, "-bufsize", A.maxrate, "-g", "48",
        "-pix_fmt", "yuv420p", "-c:s", "mov_text"]
if AUDIO: cmd += ["-c:a", "aac", "-b:a", "128k", "-af", loudness.audio_filter(AUDIO, A.lufs)]
cmd += ["-t", f"{DUR:.2f}", "-movflags", "+faststart", A.out]
p = subprocess.Popen(cmd, stdin=subprocess.PIPE)
n, t0 = int(DUR * FPS), time.time()
for f in range(n):
    p.stdin.write(frame(f / FPS).tobytes())
    if f % 240 == 0: print(f"frame {f}/{n}  {time.time() - t0:.0f}s", flush=True)
p.stdin.close(); p.wait(); WK.close()
print(f"done: {A.out} ({DUR:.0f} s, {os.path.getsize(A.out) / 1e6:.1f} MB) in {time.time() - t0:.0f} s; "
      f"holds {STATS['n_hold']} ({STATS['hold_prep']:.0f} s prep, {STATS['compose']:.0f} s compose), flight frames {STATS['n_fly']} ({STATS['fly']:.0f} s), "
      f"overlays {STATS['overlay']:.0f} s")
print(open(f"{WORK}/worker.log").read().strip()[-400:])

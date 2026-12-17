"""Israel's buses for MapAround, from the Ministry of Transport's GTFS feed, every day.

The National Public Transport Authority publishes every planned trip each night at
https://gtfs.mot.gov.il/gtfsfiles/ (israel-public-transportation.zip, about 150 MB; see its
"Developer Information - GTFS"). OpenStreetMap, which MapAround's maps take their lines from
(maps.py, transit_data), has only part of Israel's buses, so in Israel the app prefers this file
for them. Trains and light rail stay from the maps: OpenStreetMap has them all, with their numbers
and colours, and the feed's trains have no numbers.

The Ministry is moving to a new form of the feed (Gtfs_10_days.zip for now; it will take the main
file's name): a service a day (calendar_dates.txt), GTFS's own translations, and no line numbers
of its own in route_desc. Both forms are read.

    python transit_il.py --out DIR [--feed URL_OR_ZIP] [--start 2026-12-17] [--days 14]

writes into DIR:

  israel.transit.json.gz  the buses for the next [days] days (format below), gzipped
  manifest.json           what's in it: the feed's date, the first day, the days, the file's
                          size and sha256, the area its stops cover

The lines run along the streets as the feed's shapes do. Lines on the same street share its
points exactly (the Ministry draws them all on one road network), so the streets are cut into
ways where the routes along them change, as the copies of OpenStreetMap ways in the maps: each
way once, with the routes along it.

Format (version 1), JSON:

  version 1; feed: when the feed was made ("2026-12-16T19:31"); start: the first day
  ("2026-12-17"), days: how many (a route's "days" bit 0 is the first day)
  lines: as the maps' side files (maps.py, write_transit), in order (by number), each with
    id (its place, base 36), mode ("bus"), ref (its number), operator, colour (rarely),
    bbox [south, west, north, east], and routes: its directions and alternatives, each with
    from and to (the stop, and the town when the feed names it: fromTown, toTown), days (a bit a
    day it runs), trips (how many in all those days) and gtfs (its route_id in the feed, for
    the live buses)
  sets: lists of routes, by their place counting all the lines' routes in order (line 0's
    routes first): what runs along a way or stops at a stop
  ways: [set, polyline]: the polyline in Google's encoding (5 decimals, latitude first)
  stops: [set, lat, lon, code, name, English name or ""]

A day's map: the routes whose bit is set that day, the ways and stops with at least one.
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import gzip
import hashlib
import io
import json
import math
import re
import sys
import time
import urllib.error
import urllib.request
import zipfile
from array import array
from pathlib import Path

from maps import b36, pt_colour, ref_key

FEED_URL = "https://gtfs.mot.gov.il/gtfsfiles/israel-public-transportation.zip"
USER_AGENT = "MapAround-transit (github.com/adam2314/my-pipeline)"
OUT_NAME = "israel.transit.json.gz"
FORMAT = 1
DAYS = 14
ISRAEL = dt.timezone(dt.timedelta(hours=2))  # for the date there: the job runs at night, when summer time doesn't change it
# GTFS route types that are buses: bus, demand-responsive bus (715), and the Ministry's share
# taxis ("מוניות שירות", 8 in its feed).
BUS_TYPES = {"3", "700", "701", "702", "704", "715", "8"}
SIMPLIFY_M = 1.5  # metres: a way's points closer than this to the line through their neighbours go
NODE_BITS = 22  # a point's number in an edge's key (4 million points; Israel has under 1)
SAME_LINE_M = 1000  # without the Ministry's line numbers: a route starting this near another's end is its way back
SAME_END_M = 300  # ... and routes starting, or ending, this near each other are one line's
END = re.compile(r"-\s*\d*#?\d*\s*$")  # route_long_name's direction and alternative ("-10", "-2#")
TOWN = re.compile(r"(?:עיר|City):\s*(.*?)\s*(?:רציף|Platform):")  # in stop_desc


def get(url: str, tries: int = 4) -> bytes:
    """The bytes at [url], trying again a few times."""
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(req, timeout=300) as r:
                return r.read()
        except (urllib.error.URLError, TimeoutError) as e:
            if i == tries - 1:
                raise
            print(f"  retry after {e}", file=sys.stderr)
            time.sleep(30 * (i + 1))
    raise AssertionError


class Feed:
    """A GTFS zip's tables, read a row at a time (stop_times is up to 2 GB)."""

    def __init__(self, z: zipfile.ZipFile):
        self.z = z
        self.names = set(z.namelist())

    def rows(self, name: str):
        """Each row of [name] as a dict by column; none if the table is absent."""
        if name not in self.names:
            return
        with self.z.open(name) as f:
            r = csv.reader(io.TextIOWrapper(f, encoding="utf-8-sig", newline=""))
            head = [h.strip() for h in next(r, [])]
            for row in r:
                if row:
                    yield dict(zip(head, row))

    def rows_of(self, name: str, column: str, keys: set[str]):
        """The rows of [name] whose [column] is one of [keys]: when it's the first column, a
        line's start is enough to pass it by (a few thousand trips' stops among millions)."""
        if name not in self.names:
            return
        with self.z.open(name) as f:
            head = [h.strip() for h in next(csv.reader([f.readline().decode("utf-8-sig")]))]
            if not head or head[0] != column:
                yield from (r for r in self.rows(name) if r.get(column) in keys)
                return
            want = {k.encode("utf-8") for k in keys}
            for line in f:
                if line.split(b",", 1)[0].strip(b'"') in want:
                    yield dict(zip(head, next(csv.reader([line.decode("utf-8")]))))

    def made(self) -> str:
        """When the feed was made: its files' time."""
        infos = self.z.infolist()
        t = max((i.date_time for i in infos), default=(1980, 1, 1, 0, 0, 0))
        return dt.datetime(*t).strftime("%Y-%m-%dT%H:%M")


def service_days(feed: Feed, start: dt.date, days: int) -> dict[str, int]:
    """Each service's days among [days] from [start], a bit a day (calendar.txt, calendar_dates.txt)."""
    out: dict[str, int] = {}
    weekdays = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
    for r in feed.rows("calendar.txt"):
        first = dt.datetime.strptime(r["start_date"], "%Y%m%d").date()
        last = dt.datetime.strptime(r["end_date"], "%Y%m%d").date()
        bits = 0
        for i in range(days):
            d = start + dt.timedelta(days=i)
            if first <= d <= last and r.get(weekdays[d.weekday()]) == "1":
                bits |= 1 << i
        out[r["service_id"]] = bits
    for r in feed.rows("calendar_dates.txt"):
        d = dt.datetime.strptime(r["date"], "%Y%m%d").date()
        i = (d - start).days
        if not 0 <= i < days:
            out.setdefault(r["service_id"], 0)
            continue
        bits = out.get(r["service_id"], 0)
        out[r["service_id"]] = bits | (1 << i) if r["exception_type"] == "1" else bits & ~(1 << i)
    return out


def ends(long_name: str) -> tuple[str, str, str, str] | None:
    """From and to, and their towns, in a route_long_name: the Ministry's "stop-town<->stop-town-10",
    or the new feed's "stop - stop" (with towns, "town: stop - town: stop")."""
    if "<->" in long_name:
        a, b = long_name.split("<->", 1)
        b = END.sub("", b)

        def split(s: str) -> tuple[str, str]:
            stop, _, town = s.rpartition("-")
            return (stop.strip(), town.strip()) if stop.strip() else (s.strip(), "")
    elif long_name.count(" - ") == 1:
        a, b = long_name.split(" - ")

        def split(s: str) -> tuple[str, str]:
            town, colon, stop = s.partition(":")
            return (stop.strip(), town.strip()) if colon and stop.strip() else (s.strip(), "")
    else:
        return None
    (fa, ta), (fb, tb) = split(a), split(b)
    return fa, ta, fb, tb


def translations(feed: Feed) -> dict[str, str]:
    """English names by their Hebrew text (the Ministry's trans_id table) or by stop (GTFS's)."""
    en: dict[str, str] = {}
    for r in feed.rows("translations.txt"):
        if "trans_id" in r:  # the Ministry's old table: trans_id is the Hebrew text
            if r.get("lang", "").upper() == "EN" and r.get("translation"):
                en[r["trans_id"]] = r["translation"]
        elif r.get("field_name") == "stop_name" and r.get("language", "").lower().startswith("en"):
            if r.get("translation"):
                if r.get("record_id"):
                    en["stop:" + r["record_id"]] = r["translation"]
                elif r.get("field_value"):
                    en[r["field_value"]] = r["translation"]
    return en


def metres(a: tuple[float, float], b: tuple[float, float]) -> float:
    """About how far apart two points are (degrees, nearby)."""
    return math.hypot((a[0] - b[0]) * 110540, (a[1] - b[1]) * 111320 * math.cos(math.radians(a[0])))


def line_groups(running: dict[str, dict], where: dict[str, tuple[float, float]]) -> list[list[str]]:
    """The routes of each line (a number on the bus): by the Ministry's line number when the feed
    has it (which takes in its lettered alternatives, 2א with 2: those stay lines of their own);
    else an operator's routes with the same number where one starts near another's end (its way
    back), or two start or end at the same place (alternatives, a school's lines). A number is
    often a line in more than one town (Dan's 5 in Tel Aviv and in Bnei Brak)."""
    by_key: dict[tuple, list[str]] = {}
    for rid, rt in running.items():
        key = ("office", rt["office"], rt["ref"]) if rt["office"] else ("ref", rt["agency"], rt["ref"])
        by_key.setdefault(key, []).append(rid)
    groups: list[list[str]] = []
    for key, rids in by_key.items():
        if key[0] == "office" or len(rids) == 1:
            groups.append(rids)
            continue
        parent = {r: r for r in rids}

        def find(x: str) -> str:
            while parent[x] != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x

        def end(rid: str, i: int):
            s = running[rid]["stops"]
            return where.get(s[i]) if s else None

        def near(a, b) -> bool:
            return metres(a, b) < SAME_LINE_M

        for i, a in enumerate(rids):
            for b in rids[i + 1:]:
                fa, la, fb, lb = end(a, 0), end(a, -1), end(b, 0), end(b, -1)
                if None in (fa, la, fb, lb):
                    continue
                if near(fa, lb) or near(la, fb) or metres(fa, fb) < SAME_END_M or metres(la, lb) < SAME_END_M:
                    parent[find(a)] = find(b)
        parts: dict[str, list[str]] = {}
        for r in rids:
            parts.setdefault(find(r), []).append(r)
        groups.extend(parts.values())
    return groups


def simplify(xy: list[tuple[float, float]], tolerance: float) -> list[int]:
    """The points of a line kept by Douglas and Peucker's simplification (indices, ends always)."""
    n = len(xy)
    if n <= 2:
        return list(range(n))
    keep = bytearray(n)
    keep[0] = keep[-1] = 1
    stack = [(0, n - 1)]
    t2 = tolerance * tolerance
    while stack:
        a, b = stack.pop()
        ax, ay = xy[a]
        bx, by = xy[b]
        dx, dy = bx - ax, by - ay
        ll = dx * dx + dy * dy
        far, far_d = -1, t2
        for i in range(a + 1, b):
            px, py = xy[i]
            if ll == 0:
                d = (px - ax) ** 2 + (py - ay) ** 2
            else:
                u = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / ll))
                d = (px - ax - u * dx) ** 2 + (py - ay - u * dy) ** 2
            if d > far_d:
                far, far_d = i, d
        if far >= 0:
            keep[far] = 1
            stack.append((a, far))
            stack.append((far, b))
    return [i for i in range(n) if keep[i]]


def polyline(points: list[tuple[int, int]]) -> str:
    """Google's encoded polyline of points in 1e-5 degrees (latitude, longitude)."""
    out = []
    plat = plon = 0
    for lat, lon in points:
        for v in (lat - plat, lon - plon):
            v = ~(v << 1) if v < 0 else v << 1
            while v >= 0x20:
                out.append(chr((0x20 | (v & 0x1F)) + 63))
                v >>= 5
            out.append(chr(v + 63))
        plat, plon = lat, lon
    return "".join(out)


def build(feed: Feed, start: dt.date, days: int = DAYS, log=print) -> dict:
    """The buses running in [days] days from [start]: lines, ways and stops (the format above)."""
    t0 = time.time()
    service = service_days(feed, start, days)
    operators = {r["agency_id"]: r.get("agency_name", "") for r in feed.rows("agency.txt")}

    # The bus routes: a direction or alternative of a line, with the Ministry's line number
    # ("office line id", route_desc's first part) when the feed has it.
    routes: dict[str, dict] = {}
    for r in feed.rows("routes.txt"):
        if r.get("route_type", "") not in BUS_TYPES:
            continue
        desc = r.get("route_desc", "")
        routes[r["route_id"]] = {
            "office": desc.split("-")[0] if re.match(r"^\d+-", desc) else "",
            "agency": r.get("agency_id", ""),
            "ref": r.get("route_short_name", "").strip(),
            "operator": operators.get(r.get("agency_id", ""), ""),
            "colour": pt_colour(r.get("route_color")),
            "ends": ends(r.get("route_long_name", "")),
            "days": 0, "trips": 0, "shapes": {}, "stops": [],
        }

    # Their trips in those days: when each runs, its usual shape, and one trip for its stops.
    trip_of: dict[str, str] = {}  # a trip -> its route, for the trips whose stops are read
    for r in feed.rows("trips.txt"):
        route = routes.get(r["route_id"])
        if route is None:
            continue
        bits = service.get(r["service_id"], 0)
        if not bits:
            continue
        if not route["days"]:
            trip_of[r["trip_id"]] = r["route_id"]
        route["days"] |= bits
        n = bin(bits).count("1")
        route["trips"] += n
        shape = r.get("shape_id", "")
        if shape:
            route["shapes"][shape] = route["shapes"].get(shape, 0) + n
    running = {rid: rt for rid, rt in routes.items() if rt["days"]}
    log(f"  {len(running)} bus routes run in {days} days from {start} (of {len(routes)}), {time.time() - t0:.0f}s")

    # Their stops (one trip of each), and the stops' places, codes and names.
    for r in feed.rows_of("stop_times.txt", "trip_id", set(trip_of)):
        running[trip_of[r["trip_id"]]]["stops"].append((int(r["stop_sequence"]), r["stop_id"]))
    for rt in running.values():
        rt["stops"] = [s for _, s in sorted(rt["stops"])]
    used = {s for rt in running.values() for s in rt["stops"]}
    info: dict[str, tuple] = {}  # stop -> lat, lon, code, name, town
    for r in feed.rows("stops.txt"):
        if r["stop_id"] in used:
            town = TOWN.search(r.get("stop_desc", ""))
            info[r["stop_id"]] = (float(r["stop_lat"]), float(r["stop_lon"]), r.get("stop_code", "").strip(),
                                  r.get("stop_name", "").strip(), town.group(1).strip() if town else "")
    for rt in running.values():  # no long name to name the ends: the first and last stops
        if rt["ends"] is None and rt["stops"] and rt["stops"][0] in info and rt["stops"][-1] in info:
            a, b = info[rt["stops"][0]], info[rt["stops"][-1]]
            rt["ends"] = (a[3], a[4], b[3], b[4])
    log(f"  {len(info)} stops, {time.time() - t0:.0f}s")

    # The lines, in order (by number), each with its routes (the busiest first); a route's place
    # counts them all.
    groups = line_groups(running, {s: v[:2] for s, v in info.items()})
    groups = [sorted(g, key=lambda rid: (-running[rid]["trips"], rid)) for g in groups]
    groups.sort(key=lambda g: (ref_key(running[g[0]]["ref"]), running[g[0]]["operator"], running[g[0]]["office"], g[0]))
    place: dict[str, int] = {}  # route -> its place
    lines = []
    for p, rids in enumerate(groups):
        first = running[rids[0]]
        line = {"id": b36(p), "mode": "bus", "ref": first["ref"], "operator": first["operator"]}
        if first["colour"]:
            line["colour"] = first["colour"]
        line["routes"] = []
        for rid in rids:
            place[rid] = len(place)
            rt = running[rid]
            entry: dict = {}
            if rt["ends"]:
                fa, ta, fb, tb = rt["ends"]
                entry = {"from": fa, "to": fb}
                if ta:
                    entry["fromTown"] = ta
                if tb:
                    entry["toTown"] = tb
            entry["days"] = rt["days"]
            entry["trips"] = rt["trips"]
            entry["gtfs"] = rid
            line["routes"].append(entry)
        lines.append(line)
    route_line = [p for p, line in enumerate(lines) for _ in line["routes"]]  # a route's line

    # The shapes the routes run along (each route its usual one), as numbered points.
    usual: dict[str, list[int]] = {}  # shape -> the routes (places) along it
    for rid, rt in running.items():
        if rt["shapes"]:
            shape = max(rt["shapes"], key=lambda s: (rt["shapes"][s], s))
            usual.setdefault(shape, []).append(place[rid])
    point_no: dict[int, int] = {}
    points: list[tuple[int, int]] = []  # 1e-6 degrees
    seqs: dict[str, tuple[array, array]] = {}
    for r in feed.rows("shapes.txt"):
        sid = r["shape_id"]
        if sid not in usual:
            continue
        lat = round(float(r["shape_pt_lat"]) * 1e6)
        lon = round(float(r["shape_pt_lon"]) * 1e6)
        key = lat * 1_000_000_000 + lon
        n = point_no.get(key)
        if n is None:
            n = point_no[key] = len(points)
            points.append((lat, lon))
        s = seqs.get(sid)
        if s is None:
            s = seqs[sid] = (array("i"), array("i"))
        s[0].append(int(r["shape_pt_sequence"]))
        s[1].append(n)
    del point_no
    log(f"  {len(seqs)} shapes, {len(points)} points, {time.time() - t0:.0f}s")

    # Each stretch between two points, with the routes along it (both directions as one).
    edge_routes: dict[int, list[int]] = {}
    bbox: dict[int, list[int]] = {}  # a line's extent
    for sid, (seq, nodes) in seqs.items():
        if any(seq[i] > seq[i + 1] for i in range(len(seq) - 1)):
            nodes = array("i", (n for _, n in sorted(zip(seq, nodes))))
        on = usual[sid]
        for p in {route_line[r] for r in on}:
            b = bbox.setdefault(p, [10**9, 10**9, -(10**9), -(10**9)])
            for n in nodes:
                lat, lon = points[n]
                if lat < b[0]: b[0] = lat
                if lon < b[1]: b[1] = lon
                if lat > b[2]: b[2] = lat
                if lon > b[3]: b[3] = lon
        prev = -1
        for n in nodes:
            if prev >= 0 and n != prev:
                key = (min(prev, n) << NODE_BITS) | max(prev, n)
                lst = edge_routes.get(key)
                if lst is None:
                    edge_routes[key] = list(on)
                else:
                    lst.extend(on)
            prev = n
    del seqs
    sets: list[tuple[int, ...]] = []
    set_no: dict[tuple[int, ...], int] = {}

    def intern(routes_on) -> int:
        k = tuple(sorted(set(routes_on)))
        i = set_no.get(k)
        if i is None:
            i = set_no[k] = len(sets)
            sets.append(k)
        return i

    mask = (1 << NODE_BITS) - 1
    adj: dict[int, list[tuple[int, int]]] = {}  # point -> (neighbour, set)
    for key, lst in edge_routes.items():
        a, b = key >> NODE_BITS, key & mask
        s = intern(lst)
        adj.setdefault(a, []).append((b, s))
        adj.setdefault(b, []).append((a, s))
    del edge_routes
    log(f"  {sum(len(v) for v in adj.values()) // 2} stretches, {len(sets)} sets of routes, {time.time() - t0:.0f}s")

    # The ways: runs of stretches with the same routes, broken where streets meet or routes change.
    def through(n: int) -> bool:
        e = adj[n]
        return len(e) == 2 and e[0][1] == e[1][1]

    seen: set[int] = set()

    def walk(a: int, b: int) -> list[int]:
        way = [a, b]
        seen.add((min(a, b) << NODE_BITS) | max(a, b))
        prev, cur = a, b
        while through(cur) and cur != a:
            nxt = adj[cur][0][0] if adj[cur][0][0] != prev else adj[cur][1][0]
            k = (min(cur, nxt) << NODE_BITS) | max(cur, nxt)
            if k in seen:
                break
            seen.add(k)
            way.append(nxt)
            prev, cur = cur, nxt
        return way

    raw_ways: list[tuple[int, list[int]]] = []
    for n, e in adj.items():
        if through(n):
            continue
        for m, s in e:
            if ((min(n, m) << NODE_BITS) | max(n, m)) not in seen:
                raw_ways.append((s, walk(n, m)))
    for n, e in adj.items():  # loops with no end
        for m, s in e:
            if ((min(n, m) << NODE_BITS) | max(n, m)) not in seen:
                raw_ways.append((s, walk(n, m)))

    cos = math.cos(math.radians(31.5))
    ways = []
    kept = 0
    for s, way in raw_ways:
        xy = [(points[n][1] * 0.11132 * cos, points[n][0] * 0.11054) for n in way]  # metres
        pts: list[tuple[int, int]] = []
        for i in simplify(xy, SIMPLIFY_M):
            lat, lon = points[way[i]]
            p = (round(lat / 10), round(lon / 10))
            if not pts or pts[-1] != p:
                pts.append(p)
        if len(pts) < 2:
            continue
        kept += len(pts)
        ways.append([s, polyline(pts)])
    log(f"  {len(ways)} ways, {kept} points kept, {time.time() - t0:.0f}s")

    # The stops, with the routes stopping there.
    at: dict[str, list[int]] = {}
    for rid, rt in running.items():
        for sid in rt["stops"]:
            at.setdefault(sid, []).append(place[rid])
    en = translations(feed)
    stops = []
    for sid, (lat, lon, code, name, _) in info.items():
        english = en.get("stop:" + sid) or en.get(name) or ""
        stops.append([intern(at[sid]), round(lat, 5), round(lon, 5), code, name, english if english != name else ""])
    log(f"  {len(stops)} stops named, {time.time() - t0:.0f}s")

    for p, line in enumerate(lines):
        b = bbox.get(p)
        if b:
            line["bbox"] = [round(v / 1e6, 5) for v in b]
    return {
        "version": FORMAT, "feed": feed.made(), "start": start.isoformat(), "days": days,
        "lines": lines, "sets": [list(s) for s in sets], "ways": ways, "stops": stops,
    }


def write(data: dict, out: Path) -> dict:
    """The file and its manifest in [out]; the manifest."""
    out.mkdir(parents=True, exist_ok=True)
    raw = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    packed = gzip.compress(raw, compresslevel=9, mtime=0)
    (out / OUT_NAME).write_bytes(packed)
    lats = [s[1] for s in data["stops"]] or [0.0]
    lons = [s[2] for s in data["stops"]] or [0.0]
    manifest = {
        "version": data["version"], "feed": data["feed"], "start": data["start"], "days": data["days"],
        "file": OUT_NAME, "size": len(packed), "sha256": hashlib.sha256(packed).hexdigest(),
        "bbox": [min(lats), min(lons), max(lats), max(lons)],
        "lines": len(data["lines"]), "stops": len(data["stops"]),
        "source": "Israel's National Public Transport Authority (Ministry of Transport), GTFS: " + FEED_URL,
    }
    (out / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return manifest


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--feed", default=FEED_URL, help="the feed's address, or a zip on disk")
    ap.add_argument("--start", help="the first day (default: today in Israel)")
    ap.add_argument("--days", type=int, default=DAYS)
    a = ap.parse_args()
    start = dt.date.fromisoformat(a.start) if a.start else dt.datetime.now(ISRAEL).date()
    if Path(a.feed).is_file():
        z = zipfile.ZipFile(a.feed)
    else:
        print(f"Downloading {a.feed}")
        z = zipfile.ZipFile(io.BytesIO(get(a.feed)))
    data = build(Feed(z), start, a.days)
    m = write(data, a.out)
    print(f"{m['lines']} lines, {m['stops']} stops, {len(data['ways'])} ways: {m['size'] / 1e6:.1f} MB")


if __name__ == "__main__":
    main()

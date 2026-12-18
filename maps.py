#!/usr/bin/env python3
"""
MapAround's offline maps (github.com/adam2314/my-pipeline): OpenStreetMap extracts from
Geofabrik, written as mapsforge .map files with the data the MapAround app's styles draw that the
mapsforge.org maps leave out: marked hiking trails and public transport lines and stops (from the
route relations, the lines' details in a .transit.json next to the map), roads' lanes and
signposts, cliffs, aretes and ridges, path and track grades, surfaces, 4x4-only tracks, fords,
huts and more (see tag-mapping.xml); and next to each map, a search index of its places, streets
and house numbers (a .search file, search_index.py). Run monthly on GitHub Actions
(.github/workflows/maps.yml); the maps go to GitHub releases, listed in catalog.json for the
app. See README.md.

  maps.py setup   --tools DIR                    Osmosis and the mapsforge map writer
  maps.py land    --land DIR                     the coastline (land polygons) from osmdata.openstreetmap.de
  maps.py plan    --out plan.json [--only "europe/malta ..."] [--max-mb 1500]
  maps.py build   --plan plan.json --batch N --tools DIR --land DIR --work DIR --out DIR [--release TAG]
  maps.py region  europe/malta --tools DIR --land DIR --work DIR --out DIR     (one region, locally)
  maps.py catalog --plan plan.json --results DIR [--previous old.json] --out catalog.json

Needs Python 3.10+ with `pip install osmium shapely pyshp`, Java 17+, osmium-tool for the regions
cut out of a bigger extract (polys/, see cuts.py), and for uploads the GitHub CLI (gh).
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

import search_index

HERE = Path(__file__).resolve().parent
POLYS = HERE / "polys"  # the outlines of the regions cut out of a bigger extract (cuts.py)
GEOFABRIK = "https://download.geofabrik.de/"
LAND_URL = "https://osmdata.openstreetmap.de/download/land-polygons-split-4326.zip"
OSMOSIS_URL = "https://github.com/openstreetmap/osmosis/releases/download/0.49.2/osmosis-0.49.2.zip"
WRITER_URL = (
    "https://repo1.maven.org/maven2/org/mapsforge/mapsforge-map-writer/0.25.0/"
    "mapsforge-map-writer-0.25.0-jar-with-dependencies.jar"
)
USER_AGENT = "MapAround-maps/1 (OpenStreetMap map builder)"

# The app recognises these maps by this in the map file's comment (MapAroundMaps.MARKER in
# github.com/adam2314/maparound, shared/.../data/OfflineData.kt): keep the two the same.
MARKER = "MapAround maps"
# The number after the marker: what a map has (the app reads it). 2: the public transport lines and stops.
# 3: the roads' lanes and signposts (turn:lanes, destination, destination:ref, junction:ref).
COMMENT = (f"Map data (c) OpenStreetMap contributors, ODbL. {MARKER} 3: marked trails, public transport, lanes and "
           "signposts, cliffs, path and track grades.")
LANGUAGES = "en,nl,fr,de,it,es"  # as the mapsforge.org maps

# Objects MapAround adds (land and sea, trail lines) get ids far above OpenStreetMap's.
NEW_ID = 9_000_000_000_000

MB = 1 << 20


# ---- small helpers -------------------------------------------------------------------------------


def log(*a):
    print(*a, flush=True)


# When the job's time is up (time.time()): the map writer and osmium are stopped then, so the job
# ends in time and says what it built and what not (`build` sets it; None: no limit).
DEADLINE: float | None = None


def run_tool(cmd: list[str]):
    """[cmd], to its end or until [DEADLINE]: stopped then, as a RuntimeError the region's record keeps."""
    timeout = None if DEADLINE is None else max(1.0, DEADLINE - time.time())
    try:
        subprocess.run(cmd, check=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise RuntimeError(f"stopped at the job's time limit ({Path(cmd[0]).name} still running)") from None


def retry_wait(attempt: int, e: Exception) -> float:
    """
    Seconds to wait before trying a download again: what the server asks for (Retry-After), else
    30 s, 1, 2, 4 min, then 5: a server that's busy or limiting us gets the time to recover.
    """
    after = getattr(e, "headers", None) and e.headers.get("Retry-After")
    if after and after.strip().isdigit():
        return min(600.0, float(after))
    return float(min(300, 30 * 2 ** attempt))


def fetch(url: str, dest: Path, tries: int = 6) -> Path:
    """
    Downloads [url] to [dest] (via a .part file), retrying network and server errors; a file that
    isn't there (404, 410) fails at once. The error says the address and what the server answered.
    """
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    for attempt in range(tries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(req, timeout=120) as r, open(part, "wb") as f:
                shutil.copyfileobj(r, f, 1 << 20)
            part.replace(dest)
            return dest
        except Exception as e:  # noqa: BLE001 - any network error: try again
            gone = isinstance(e, urllib.error.HTTPError) and e.code in (404, 410)
            if gone or attempt == tries - 1:
                raise RuntimeError(f"download of {url} failed: {e}") from e
            wait = retry_wait(attempt, e)
            log(f"  retry in {wait:.0f} s: {url}: {e}")
            time.sleep(wait)
    return dest


def geofabrik(path: str, suffix: str) -> str:
    """
    The address of [path]'s file ending in [suffix] on Geofabrik's download server, in the
    region's own folder: asia/israel-and-palestine/israel-and-palestine-latest.osm.pbf (their
    layout since 19 Nov 2026; the old addresses redirect there).
    """
    return f"{GEOFABRIK}{path}/{path.rsplit('/', 1)[-1]}{suffix}"


def resolve(url: str, tries: int = 4) -> str:
    """
    Where [url] leads after its redirects. Geofabrik's "-latest" file leads to the dated file it
    is today (alsace-261217.osm.pbf), which doesn't change: that file and its own checksum match,
    also when the latest one is replaced between the two downloads.
    """
    for attempt in range(tries):
        try:
            req = urllib.request.Request(url, method="HEAD", headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(req, timeout=60) as r:
                return r.geturl()
        except Exception as e:  # noqa: BLE001
            if attempt == tries - 1 or (isinstance(e, urllib.error.HTTPError) and e.code in (404, 410)):
                raise RuntimeError(f"no file at {url}: {e}") from e
            time.sleep(retry_wait(attempt, e))
    return url


def head_size(url: str, tries: int = 4) -> int | None:
    """Content-Length of [url], or None if it doesn't exist."""
    for attempt in range(tries):
        try:
            req = urllib.request.Request(url, method="HEAD", headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(req, timeout=60) as r:
                return int(r.headers["Content-Length"])
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            if attempt == tries - 1:
                raise
        except Exception:  # noqa: BLE001
            if attempt == tries - 1:
                raise
        time.sleep(5 * (attempt + 1))
    return None


def md5_of(path: Path) -> str:
    h = hashlib.md5()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def read_regions(path: Path) -> list[str]:
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            out.append(line)
    return out


def cut_from(path: str) -> str | None:
    """
    The Geofabrik extract a region is cut out of, when it has an outline of its own in polys/
    (places Geofabrik has no extract of, such as the Caribbean islands, which are only in
    central-america; see cuts.py): the path one level up. None for Geofabrik's own extracts.
    """
    if (POLYS / f"{path}.poly").is_file():
        return path.rsplit("/", 1)[0]
    return None


def fits(path: str, size: int, max_bytes: int) -> bool:
    """
    Whether the free build machines take [path], [size] bytes of OSM data: up to [max_bytes]. A
    region cut out of a bigger extract is a small place whatever the extract's size ([size] is the
    extract's): only the cut is built, the extract is just downloaded and cut (South America's
    4 GB, for South Georgia and the South Sandwich Islands).
    """
    return cut_from(path) is not None or size <= max_bytes


def file_name(area_path: str) -> str:
    """The app's flat file name (its MapNames.localFileName): europe/germany/bayern -> europe__germany__bayern.map"""
    return "__".join(p for p in area_path.split("/") if p) + ".map"


# ---- the region's area -----------------------------------------------------------------------------


def poly_boxes(text: str) -> list[tuple[float, float, float, float]]:
    """
    The bounding boxes (south, west, north, east) of a Geofabrik .poly file, 0.1 deg larger, as
    mapsforge's poly2bb.pl: one box, or one per part when the region crosses the antimeridian
    (parts both entirely east and entirely west of it).
    """
    parts: list[list[float]] = []
    lines = [s.strip() for s in text.splitlines() if s.strip()]
    for s in lines[1:]:  # the first line is the file's name
        if s == "END":
            continue
        fields = s.split()
        if len(fields) >= 2:
            try:
                x, y = float(fields[0]), float(fields[1])
            except ValueError:
                continue
            if not parts:
                parts.append([360.0, 360.0, -360.0, -360.0])
            b = parts[-1]
            b[0] = min(b[0], y); b[1] = min(b[1], x); b[2] = max(b[2], y); b[3] = max(b[3], x)
        elif not s.startswith("!"):
            # A section header starts a part; a hole ("!n") belongs to the part before it, as in
            # poly2bb.pl.
            parts.append([360.0, 360.0, -360.0, -360.0])
    parts = [p for p in parts if p[0] <= p[2]]
    if not parts:
        raise ValueError("empty .poly file")
    west = any(p[1] > 0 and p[3] > 0 for p in parts)
    east = any(p[1] < 0 and p[3] < 0 for p in parts)
    if len(parts) > 1 and west and east:
        boxes = parts
    else:
        boxes = [[min(p[0] for p in parts), min(p[1] for p in parts), max(p[2] for p in parts), max(p[3] for p in parts)]]
    buf = 0.1
    return [
        (max(-90.0, s - buf), max(-180.0, w - buf), min(90.0, n + buf), min(180.0, e + buf))
        for s, w, n, e in boxes
    ]


def data_date(pbf: Path) -> str:
    """When the extract's data is from (its replication timestamp), ISO 8601 UTC."""
    import osmium

    r = osmium.io.Reader(str(pbf), osmium.osm.osm_entity_bits.NOTHING)
    try:
        stamp = r.header().get("osmosis_replication_timestamp", "")
    finally:
        r.close()
    if stamp:
        return stamp
    return dt.datetime.fromtimestamp(pbf.stat().st_mtime, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# ---- marked trails --------------------------------------------------------------------------------
# As the app makes them from its own trail download (github.com/adam2314/maparound: TrailCellIO in
# shared/.../trails/Trails.kt, TrailTags in app/.../trails/TrailIndex.kt), so its styles draw both
# the same way: keep them in step.

PALETTE = {
    "red": 0xD32F2F, "blue": 0x1E63D6, "green": 0x2E9E3E, "yellow": 0xF2C200, "black": 0x222222,
    "white": 0xFFFFFF, "orange": 0xF57C00, "purple": 0x8E24AA, "brown": 0x8D5524,
}
NAMED = {
    "red": "red", "darkred": "red",
    "blue": "blue", "darkblue": "blue", "lightblue": "blue", "aqua": "blue", "cyan": "blue",
    "green": "green", "darkgreen": "green", "lightgreen": "green", "lime": "green",
    "yellow": "yellow", "gold": "yellow",
    "black": "black", "white": "white", "orange": "orange",
    "purple": "purple", "violet": "purple", "magenta": "purple", "pink": "purple",
    "brown": "brown",
}
NETWORK = {"iwn": 0, "nwn": 1, "rwn": 2, "lwn": 3}
OFFSETS = [["0"], ["l05", "r05"], ["l1", "0", "r1"], ["l15", "l05", "r05", "r15"]]


def trail_colour(osmc: str | None, colour: str | None) -> str:
    """The waymark colour: `osmc:symbol`'s first field, else `colour` (a name or the nearest to a hex)."""
    if osmc:
        c = NAMED.get(osmc.split(":", 1)[0].strip().lower())
        if c:
            return c
    if colour:
        c = NAMED.get(colour.strip().lower())
        if c:
            return c
        h = colour.strip().removeprefix("#")
        if len(h) == 6:
            try:
                v = int(h, 16)
            except ValueError:
                v = None
            if v is not None:
                def dist(rgb: int) -> int:
                    return sum(abs((rgb >> s & 255) - (v >> s & 255)) for s in (16, 8, 0))
                return min(PALETTE, key=lambda k: dist(PALETTE[k]))
    return "other"


def trail_track(tags) -> str | None:
    """The dirt road a trail way is, as the Topo style draws it (TrailTrack.of): a double line whose
    edges then take the trail's colours. any|high|4x4|minor, or None (a path, a road, a broken track)."""
    if tags.get("highway") != "track":
        return None
    if tags.get("tunnel") not in (None, "no", "false") or tags.get("area") not in (None, "no", "false"):
        return None
    four = tags.get("4wd_only")
    if four == "yes":
        return "4x4"
    if four not in (None, "no"):
        return None
    smoothness = tags.get("smoothness")
    if smoothness is not None:
        return {"excellent": "any", "good": "any", "intermediate": "any", "bad": "high",
                "very_bad": "4x4", "horrible": "4x4"}.get(smoothness)
    tracktype = tags.get("tracktype")
    if tracktype is None:
        return "minor"
    return {"grade1": "any", "grade2": "any", "grade3": "high", "grade4": "4x4", "grade5": "4x4"}.get(tracktype)


def trail_lines(routes: list[tuple[str, str, int, str]], track: str | None = None) -> list[dict[str, str]]:
    """Tag sets for a way on [routes] (name, ref, network, colour), a dirt road when [track]: one per
    waymark colour (TrailTags.lines)."""
    ordered = sorted(routes, key=lambda r: r[2])
    colours: list[str] = []
    for r in ordered:
        if r[3] not in colours:
            colours.append(r[3])
    colours = colours[:4]
    if not colours:
        return []
    offsets = OFFSETS[len(colours) - 1]
    out = []
    for k, colour in enumerate(colours):
        tags = {"trail": "hiking", "trail_colour": colour, "trail_offset": offsets[k]}
        if track:
            tags["trail_track"] = track
        if k == 0:
            tags["trail_n"] = str(len(colours))
            name, ref = ordered[0][0], ordered[0][1]
            if name:
                tags["name"] = name
            if ref:
                tags["ref"] = ref
        out.append(tags)
    return out


def trail_ways(pbf: Path) -> list[tuple[list[int], dict[str, str]]]:
    """The marked trail lines of an extract: ways of hiking and foot route relations, one copy per colour."""
    import osmium

    routes: list[tuple[str, str, int, str]] = []
    way_routes: dict[int, list[int]] = {}
    rels = osmium.FileProcessor(str(pbf), osmium.osm.RELATION).with_filter(
        osmium.filter.TagFilter(("route", "hiking"), ("route", "foot")))
    for rel in rels:
        t = rel.tags
        index = len(routes)
        routes.append((
            t.get("name") or t.get("ref") or "",
            t.get("ref") or "",
            NETWORK.get(t.get("network", ""), 4),
            trail_colour(t.get("osmc:symbol"), t.get("colour")),
        ))
        for m in rel.members:
            if m.type == "w":
                lst = way_routes.setdefault(m.ref, [])
                if index not in lst:
                    lst.append(index)
    out: list[tuple[list[int], dict[str, str]]] = []
    if not way_routes:
        return out
    ways = osmium.FileProcessor(str(pbf), osmium.osm.WAY).with_filter(osmium.filter.IdFilter(way_routes.keys()))
    for w in ways:
        r = way_routes.get(w.id)
        if r is None or len(w.nodes) < 2:
            continue
        nodes = [n.ref for n in w.nodes]
        track = trail_track({t.k: t.v for t in w.tags})
        for tags in trail_lines([routes[i] for i in r], track):
            out.append((nodes, tags))
    return out


# ---- country borders -----------------------------------------------------------------------------
# OpenStreetMap puts a border's level on its relation (boundary=administrative + admin_level=2), and
# more and more lines carry only boundary=administrative (all of Israel's and Palestine's do now);
# the map writer reads the lines' own tags. The app's styles draw country borders from admin_level=2
# lines (and show the world's coarse ones where a map has none: WorldTile.kt in
# github.com/adam2314/maparound), so each line of a country's border that doesn't say so gets a copy
# that does. Lines only in disputed ones (boundary=disputed, admin_level=2: lines of control, the
# extent of a claim) are disputed borders, which the styles dash.


def border_lines(way_tags: dict[str, str], disputed_only: bool) -> dict[str, str] | None:
    """
    The tags for a copy of a country border's line, or None when it needs none (it says so itself)
    or isn't drawn (at sea, the coast). [disputed_only]: it's in disputed borders only, no country's.
    """
    if way_tags.get("admin_level") == "2":
        return None
    if way_tags.get("maritime") == "yes" or way_tags.get("boundary") == "maritime" or way_tags.get("natural") == "coastline":
        return None
    tags = {"boundary": "administrative", "admin_level": "2"}
    if disputed_only or way_tags.get("disputed") == "yes" or way_tags.get("boundary") == "disputed":
        tags["disputed"] = "yes"
    return tags


def border_ways(pbf: Path) -> list[tuple[list[int], dict[str, str]]]:
    """Copies of the extract's country border lines (and disputed ones) that don't carry admin_level=2 themselves."""
    import osmium

    countries: set[int] = set()
    disputed: set[int] = set()
    rels = osmium.FileProcessor(str(pbf), osmium.osm.RELATION).with_filter(
        osmium.filter.TagFilter(("boundary", "administrative"), ("boundary", "disputed")))
    for rel in rels:
        t = rel.tags
        if t.get("admin_level") != "2":
            continue
        into = disputed if t.get("boundary") == "disputed" else countries
        for m in rel.members:
            if m.type == "w" and m.role in ("outer", "inner", ""):
                into.add(m.ref)
    out: list[tuple[list[int], dict[str, str]]] = []
    lines = countries | disputed
    if not lines:
        return out
    ways = osmium.FileProcessor(str(pbf), osmium.osm.WAY).with_filter(osmium.filter.IdFilter(lines))
    for w in ways:
        if len(w.nodes) < 2:
            continue
        tags = border_lines(dict(w.tags), w.id not in countries)
        if tags:
            out.append(([n.ref for n in w.nodes], tags))
    return out


# ---- public transport ----------------------------------------------------------------------------
# The lines of OpenStreetMap's route relations (trains, metros, light rail, trams, ferries, buses)
# for the app's Public transport data layer (github.com/adam2314/maparound,
# docs/PUBLIC_TRANSPORT_PLAN.md). As with the marked trails, the ways the lines run along get
# copies tagged with them: one per colour of the rail-like lines (at most 4, drawn side by side by
# pt_offset), one with all the buses' numbers (a main street has dozens). Stops become points
# with the lines that stop there. The lines' details (name, from and to, operator) go in a side
# file next to the map (<map name>.transit.json); copies and stops give their lines' places in it
# (pt_ids, base 36). The copies and stops have only pt* keys, which no style draws: an app without
# the layer shows nothing new.

PT_MODES = {
    "train": "train", "subway": "subway", "light_rail": "light_rail", "monorail": "light_rail",
    "tram": "tram", "ferry": "ferry", "bus": "bus", "trolleybus": "bus", "share_taxi": "bus",
}
PT_ORDER = ["train", "subway", "light_rail", "tram", "ferry", "bus"]  # the most important first
PT_COPIES = 4  # copies of a way for rail-like lines: the colours past the 4th share the 4th
PT_BUS_REFS = 12  # numbers on a bus copy; the rest are "+n"
CSS_COLOURS = {
    "black": "#000000", "white": "#ffffff", "red": "#ff0000", "green": "#008000", "blue": "#0000ff",
    "yellow": "#ffff00", "orange": "#ffa500", "purple": "#800080", "brown": "#a52a2a", "grey": "#808080",
    "gray": "#808080", "pink": "#ffc0cb", "cyan": "#00ffff", "aqua": "#00ffff", "magenta": "#ff00ff",
    "fuchsia": "#ff00ff", "lime": "#00ff00", "navy": "#000080", "maroon": "#800000", "olive": "#808000",
    "teal": "#008080", "silver": "#c0c0c0", "gold": "#ffd700", "violet": "#ee82ee", "indigo": "#4b0082",
    "darkblue": "#00008b", "darkgreen": "#006400", "darkred": "#8b0000", "darkorange": "#ff8c00",
    "lightblue": "#add8e6", "lightgreen": "#90ee90", "skyblue": "#87ceeb", "turquoise": "#40e0d0",
    "crimson": "#dc143c",
}


def pt_colour(colour: str | None) -> str | None:
    """A line's colour as #rrggbb (from a hex colour or a CSS name), or None."""
    if not colour:
        return None
    c = colour.strip().lower()
    if c in CSS_COLOURS:
        return CSS_COLOURS[c]
    h = c.removeprefix("#")
    if len(h) == 3:
        h = "".join(ch * 2 for ch in h)
    if len(h) == 6 and all(ch in "0123456789abcdef" for ch in h):
        return "#" + h
    return None


def ref_key(ref: str):
    """Line numbers in their order: 1, 2, 10, 10a, then lettered ones (S1, S2, S10), then the unnumbered."""
    if not ref:
        return (3, "", 0, "")
    i = 0
    while i < len(ref) and not ref[i].isdigit():
        i += 1
    j = i
    while j < len(ref) and ref[j].isdigit():
        j += 1
    if i == j:
        return (2, ref, 0, "")
    return (0 if i == 0 else 1, ref[:i], int(ref[i:j]), ref[j:])


# The map writer (mapsforge 0.25) reads a value as a number when, its "m"s left out and "," read as
# ".", it is one (OSMUtils.parseDoubleUnit: -?\d+(\.\d+)?, Java's ASCII \d), and then drops it from a
# key that tag-mapping.xml lists as %s: a stop's code "21512", a lone line number "174", a line id
# "3" or "1m". Such a value gets a ";" after it, which the app leaves out.
WRITER_NUMBER = re.compile(r"-?[0-9]+(\.[0-9]+)?")


def as_text(value: str) -> str:
    """[value] as the map writer keeps it as text (%s): with a ";" after it when it would be a number."""
    return value + ";" if WRITER_NUMBER.fullmatch(value.replace("m", "").replace(",", ".")) else value


def b36(i: int) -> str:
    """A line's place in the side file, as copies and stops name it."""
    s = ""
    while True:
        i, r = divmod(i, 36)
        s = "0123456789abcdefghijklmnopqrstuvwxyz"[r] + s
        if i == 0:
            return s


def pt_refs(refs, limit: int | None = None) -> str:
    """Line numbers, each once, in order, joined by ";"; past [limit] the rest as "+n"."""
    out = sorted({r for r in refs if r}, key=ref_key)
    if limit is not None and len(out) > limit:
        out = out[:limit] + [f"+{len(out) - limit}"]
    return ";".join(out)


def transit_lines(on_way: list[tuple[str, str, str, str | None]]) -> list[dict[str, str]]:
    """
    Tag sets for a way that the lines [on_way] run along (each: its id, mode, number and colour):
    one per colour of the rail-like ones, side by side, and one for all the buses.
    """
    out: list[dict[str, str]] = []
    rail = sorted((x for x in on_way if x[1] != "bus"), key=lambda x: (PT_ORDER.index(x[1]), ref_key(x[2])))
    groups: list[list[tuple[str, str, str, str | None]]] = []
    by_colour: dict[str, int] = {}
    for x in rail:
        key = x[3] or "default:" + x[1]
        k = by_colour.get(key)
        if k is None:
            k = by_colour[key] = min(len(groups), PT_COPIES - 1)
            if k == len(groups):
                groups.append([])
        groups[k].append(x)
    offsets = OFFSETS[len(groups) - 1] if groups else []
    for k, g in enumerate(groups):
        tags = {"pt": g[0][1], "pt_offset": offsets[k]}
        if g[0][3]:
            tags["pt_colour"] = g[0][3]
        refs = pt_refs(x[2] for x in g)
        if refs:
            tags["pt_ref"] = as_text(refs)
        tags["pt_ids"] = as_text(";".join(dict.fromkeys(x[0] for x in g)))
        out.append(tags)
    buses = [x for x in on_way if x[1] == "bus"]
    if buses:
        tags = {"pt": "bus"}
        colours = {x[3] for x in buses}
        if len(colours) == 1 and None not in colours:
            tags["pt_colour"] = colours.pop()
        refs = pt_refs((x[2] for x in buses), PT_BUS_REFS)
        if refs:
            tags["pt_ref"] = as_text(refs)
        tags["pt_ids"] = as_text(";".join(dict.fromkeys(x[0] for x in sorted(buses, key=lambda x: ref_key(x[2])))))
        out.append(tags)
    return out


class Transit:
    """An extract's public transport: the copies of the lines' ways, the stops and the lines' details."""

    def __init__(self):
        self.ways: list[tuple[list[int], dict[str, str]]] = []
        self.stops: list[tuple[float, float, dict[str, str]]] = []  # lat, lon, tags
        self.lines: list[dict] = []  # the side file's, in order: a line's place is its id

    def side_file(self) -> dict:
        return {"version": 1, "lines": self.lines}


def transit_data(pbf: Path) -> Transit:
    """The public transport of an extract, from its route relations (grouped into lines by their route_master, else by number and network)."""
    import osmium

    masters: dict[int, tuple[int, dict[str, str]]] = {}  # route relation -> its route_master and tags
    routes: list[tuple[int, dict[str, str], list[int], list[int]]] = []  # id, tags, ways, stops
    rels = osmium.FileProcessor(str(pbf), osmium.osm.RELATION).with_filter(osmium.filter.KeyFilter("route", "route_master"))
    for rel in rels:
        t = {tag.k: tag.v for tag in rel.tags}
        if t.get("type") == "route_master" and t.get("route_master") in PT_MODES:
            for m in rel.members:
                if m.type == "r":
                    masters[m.ref] = (rel.id, t)
        elif t.get("type") == "route" and t.get("route") in PT_MODES:
            ways: list[int] = []
            stops: list[int] = []
            platforms: list[int] = []
            for m in rel.members:
                if m.type == "w" and not m.role.startswith("platform"):
                    ways.append(m.ref)
                elif m.type == "n" and m.role.startswith("platform"):
                    platforms.append(m.ref)
                elif m.type == "n" and m.role.startswith("stop"):
                    stops.append(m.ref)
            # A stop's pole beside the road and its place on it are two points: the poles when
            # the route has them (people wait there), else the places.
            if ways or stops or platforms:
                routes.append((rel.id, t, ways, platforms or stops))
    x = Transit()
    if not routes:
        return x

    # The lines: a route_master's routes, else the routes with the same mode, number and network.
    lines: list[dict] = []
    index: dict[tuple, int] = {}
    route_line: list[int] = []
    for rid, t, _, _ in routes:
        master = masters.get(rid)
        mt = master[1] if master else {}
        mode = PT_MODES[t["route"]]
        ref = mt.get("ref") or t.get("ref") or ""
        if master:
            key: tuple = ("master", master[0])
        elif ref or t.get("name"):
            key = (mode, ref or t["name"], t.get("network") or t.get("operator") or "")
        else:
            key = ("route", rid)
        i = index.get(key)
        if i is None:
            i = index[key] = len(lines)
            lines.append({"mode": mode, "ref": ref, "name": mt.get("name") or t.get("name") or "",
                          "colour": pt_colour(mt.get("colour")) or pt_colour(t.get("colour")),
                          "operator": mt.get("operator") or t.get("operator") or "",
                          "network": mt.get("network") or t.get("network") or "", "routes": []})
        line = lines[i]
        if line["colour"] is None:
            line["colour"] = pt_colour(t.get("colour"))
        route = {"osm": rid, "name": t.get("name", ""), "from": t.get("from", ""), "to": t.get("to", "")}
        line["routes"].append({k: v for k, v in route.items() if v})
        route_line.append(i)
    # In order (trains first, then by number): a line's place in that order is its id.
    order = sorted(range(len(lines)), key=lambda i: (PT_ORDER.index(lines[i]["mode"]), ref_key(lines[i]["ref"]), lines[i]["name"]))
    place = {old: new for new, old in enumerate(order)}

    way_lines: dict[int, list[int]] = {}
    stop_lines: dict[int, list[int]] = {}
    for (_, _, ways, stops), i in zip(routes, route_line):
        p = place[i]
        for w in ways:
            lst = way_lines.setdefault(w, [])
            if p not in lst:
                lst.append(p)
        for n in stops:
            lst = stop_lines.setdefault(n, [])
            if p not in lst:
                lst.append(p)
    ordered = [lines[i] for i in order]

    def line_key(p: int) -> tuple[str, str, str, str | None]:
        ln = ordered[p]
        return (b36(p), ln["mode"], ln["ref"], ln["colour"])

    ends: dict[int, tuple[int, int]] = {}  # a line way's first and last points, for the lines' extent
    if way_lines:
        ways = osmium.FileProcessor(str(pbf), osmium.osm.WAY).with_filter(osmium.filter.IdFilter(way_lines.keys()))
        for w in ways:
            if len(w.nodes) < 2:
                continue
            nodes = [n.ref for n in w.nodes]
            ends[w.id] = (nodes[0], nodes[-1])
            for tags in transit_lines([line_key(p) for p in way_lines[w.id]]):
                x.ways.append((nodes, tags))

    boxes: dict[int, list[float]] = {}  # a line's extent (its ways' ends and its stops): south, west, north, east

    def extend(p: int, lat: float, lon: float):
        b = boxes.get(p)
        if b is None:
            boxes[p] = [lat, lon, lat, lon]
        else:
            b[0], b[1], b[2], b[3] = min(b[0], lat), min(b[1], lon), max(b[2], lat), max(b[3], lon)

    end_nodes = {n for pair in ends.values() for n in pair}
    located: dict[int, tuple[float, float]] = {}
    if stop_lines or end_nodes:
        nodes = osmium.FileProcessor(str(pbf), osmium.osm.NODE).with_filter(osmium.filter.IdFilter(set(stop_lines) | end_nodes))
        for n in nodes:
            if not n.location.valid():
                continue
            lat, lon = n.location.lat, n.location.lon
            if n.id in end_nodes:
                located[n.id] = (lat, lon)
            if n.id not in stop_lines:
                continue
            on = sorted(stop_lines[n.id], key=lambda p: (PT_ORDER.index(ordered[p]["mode"]), ref_key(ordered[p]["ref"])))
            tags = {"pt_stop": ordered[on[0]]["mode"]}
            name = n.tags.get("name")
            if name:
                tags["pt_name"] = as_text(name)
            code = n.tags.get("ref")
            if code:
                tags["pt_code"] = as_text(code)
            refs = pt_refs(ordered[p]["ref"] for p in on)
            if refs:
                tags["pt_ref"] = as_text(refs)
            tags["pt_ids"] = as_text(";".join(b36(p) for p in on))
            x.stops.append((lat, lon, tags))
            for p in on:
                extend(p, lat, lon)
    for way, pair in ends.items():
        for n in pair:
            loc = located.get(n)
            if loc:
                for p in way_lines[way]:
                    extend(p, *loc)

    for p, ln in enumerate(ordered):
        entry = {"id": b36(p), **{k: v for k, v in ln.items() if v and k != "routes"}, "routes": ln["routes"]}
        if p in boxes:
            entry["bbox"] = [round(v, 5) for v in boxes[p]]
        x.lines.append(entry)
    return x


def write_transit(transit: Transit, map_file: Path) -> Path:
    """The lines' details next to [map_file] (europe__malta.map -> europe__malta.transit.json)."""
    path = map_file.with_name(map_file.name.removesuffix(".map") + ".transit.json")
    path.write_text(json.dumps(transit.side_file(), ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    return path


# ---- land and sea (as mapsforge-creator) ---------------------------------------------------------


def land_polygons(land_dir: Path, box: tuple[float, float, float, float]):
    """The land in [box] (south, west, north, east): shapely polygons, clipped to it."""
    import shapefile
    import shapely
    from shapely.geometry import shape

    s, w, n, e = box
    shp = land_dir / "land-polygons-split-4326" / "land_polygons.shp"
    with shapefile.Reader(str(shp)) as sf:
        for item in sf.iterShapes(bbox=[w, s, e, n]):
            g = shape(item.__geo_interface__)
            if not g.is_valid:
                g = shapely.make_valid(g)
            c = shapely.clip_by_rect(g, w, s, e, n)
            for p in shapely.get_parts(c):
                if p.geom_type == "Polygon" and not p.is_empty and p.area > 0:
                    yield p
                elif p.geom_type in ("MultiPolygon", "GeometryCollection"):
                    for q in shapely.get_parts(p):
                        if q.geom_type == "Polygon" and not q.is_empty and q.area > 0:
                            yield q


class Extra:
    """The objects MapAround adds to an extract, written sorted (nodes, ways, relations) to a .pbf."""

    def __init__(self):
        self.nodes: list[tuple[int, float, float]] = []
        self.node_tags: dict[int, dict[str, str]] = {}  # the points that are more than a ring's corner
        self.ways: list[tuple[int, list[int], dict[str, str]]] = []
        self.relations: list[tuple[int, list[tuple[str, int, str]], dict[str, str]]] = []
        self._next = {"n": NEW_ID, "w": NEW_ID, "r": NEW_ID}

    def _id(self, kind: str) -> int:
        i = self._next[kind]
        self._next[kind] = i + 1
        return i

    def ring(self, coords) -> list[int]:
        pts = [(round(x, 7), round(y, 7)) for x, y in coords]
        if len(pts) > 1 and pts[0] == pts[-1]:
            pts.pop()
        ids: list[int] = []
        last = None
        for x, y in pts:
            if (x, y) == last:
                continue
            last = (x, y)
            i = self._id("n")
            self.nodes.append((i, x, y))
            ids.append(i)
        if len(ids) < 3:
            return []
        return ids + [ids[0]]

    def way(self, nodes: list[int], tags: dict[str, str]) -> int:
        i = self._id("w")
        self.ways.append((i, nodes, tags))
        return i

    def point(self, lat: float, lon: float, tags: dict[str, str]) -> int:
        i = self._id("n")
        self.nodes.append((i, round(lon, 7), round(lat, 7)))
        self.node_tags[i] = tags
        return i

    def area(self, polygon, tags: dict[str, str]):
        outer = self.ring(polygon.exterior.coords)
        if not outer:
            return
        holes = [r for r in (self.ring(h.coords) for h in polygon.interiors) if r]
        if not holes:
            self.way(outer, tags)
            return
        members = [("w", self.way(outer, {}), "outer")] + [("w", self.way(h, {}), "inner") for h in holes]
        self.relations.append((self._id("r"), members, {"type": "multipolygon", **tags}))

    def write(self, path: Path):
        import osmium
        from osmium.osm import Location
        from osmium.osm.mutable import Node, Relation, Way

        if path.exists():
            path.unlink()
        w = osmium.SimpleWriter(str(path))
        try:
            for i, x, y in self.nodes:
                w.add_node(Node(id=i, location=Location(x, y), tags=self.node_tags.get(i, {}), version=1))
            for i, nodes, tags in self.ways:
                w.add_way(Way(id=i, nodes=nodes, tags=tags, version=1))
            for i, members, tags in self.relations:
                w.add_relation(Relation(id=i, members=members, tags=tags, version=1))
        finally:
            w.close()


def extra_for(box, land_dir: Path | None, trails, borders=(), transit: Transit | None = None) -> Extra:
    """
    The sea over the whole box, the land on it (natural=sea / nosea, as mapsforge's maps; none
    without [land_dir]), the trail lines, the country border lines, and the public transport's
    lines and the stops in the box.
    """
    s, w, n, e = box
    x = Extra()
    sea = x.ring([(w, s), (w, n), (e, n), (e, s)])
    x.way(sea, {"area": "yes", "layer": "-5", "natural": "sea"})
    count = 0
    for p in land_polygons(land_dir, box) if land_dir else ():
        x.area(p, {"natural": "nosea", "layer": "-5"})
        count += 1
    for nodes, tags in trails:
        x.way(nodes, tags)
    for nodes, tags in borders:
        x.way(nodes, tags)
    stops = 0
    if transit:
        for nodes, tags in transit.ways:
            x.way(nodes, tags)
        for lat, lon, tags in transit.stops:
            if s <= lat <= n and w <= lon <= e:
                x.point(lat, lon, tags)
                stops += 1
    log(f"  land: {count} polygons; trail lines: {len(trails)}; country border lines: {len(borders)}"
        + (f"; public transport: {len(transit.lines)} lines, {len(transit.ways)} line copies, {stops} stops" if transit else ""))
    return x


# ---- the map writer ------------------------------------------------------------------------------


def java_heap() -> str:
    """Most of the machine's memory for Java, leaving some for the system."""
    try:
        with open("/proc/meminfo") as f:
            for line in f:
                if line.startswith("MemTotal:"):
                    total_mb = int(line.split()[1]) // 1024
                    return f"{max(1024, total_mb - 3072)}m"
    except OSError:
        pass
    return "8g"


def search_indexes(pbf: Path, parts: list[tuple[Path, tuple]], date: str) -> list[Path]:
    """
    The map parts' search indexes (search_index.py), made in a process of their own: the memory
    they take (2 GB for Israel's extract, more for bigger ones) is the system's again before the
    map writer's Java needs it.
    """
    import concurrent.futures
    import multiprocessing

    with concurrent.futures.ProcessPoolExecutor(1, mp_context=multiprocessing.get_context("spawn")) as ex:
        return ex.submit(search_index.build_parts, pbf, parts, date).result()


def write_map(tools: Path, pbf: Path, extra: Path, out: Path, box, kind: str, heap: str, threads: int):
    """Osmosis with the mapsforge writer on the classpath (it registers itself as a plugin)."""
    s, w, n, e = box
    sep = ";" if os.name == "nt" else ":"
    osmosis_lib = next((tools / "osmosis").glob("osmosis-*")) / "lib"
    classpath = sep.join([str(osmosis_lib / "*"), str(tools / "mapsforge-map-writer.jar")])
    java = os.path.join(os.environ["JAVA_HOME"], "bin", "java") if os.environ.get("JAVA_HOME") else "java"
    tmpdir = out.parent / "tmp"
    tmpdir.mkdir(parents=True, exist_ok=True)
    cmd = [
        java, f"-Xmx{heap}", f"-Djava.io.tmpdir={tmpdir}", "-cp", classpath, "org.openstreetmap.osmosis.core.Osmosis", "-q",
        "--rb", f"file={pbf}", "--rb", f"file={extra}", "--s", "--merge",
        "--tt", f"file={HERE / 'tag-transform.xml'}",
        "--mw", f"file={out}",
        f"bbox={s:.6f},{w:.6f},{n:.6f},{e:.6f}",
        f"map-start-position={(s + n) / 2:.6f},{(w + e) / 2:.6f}", "map-start-zoom=8",
        "tag-values=true", f"tag-conf-file={HERE / 'tag-mapping.xml'}",
        f"preferred-languages={LANGUAGES}", f"type={kind}", f"threads={threads}",
        f"comment={COMMENT}", "progress-logs=false",
    ]
    log("  " + " ".join(cmd[:2] + ["…"] + cmd[cmd.index("--mw"):]))
    run_tool(cmd)


# ---- one region ----------------------------------------------------------------------------------


def extract(path: str, folder: Path) -> Path:
    """
    Geofabrik's extract of [path], downloaded into [folder], its checksum checked: today's dated
    file with its own checksum ([resolve]), downloaded again once if they don't match.
    """
    name = path.rsplit("/", 1)[-1]
    pbf = folder / f"{name}-latest.osm.pbf"
    for attempt in range(2):
        url = resolve(geofabrik(path, "-latest.osm.pbf"))
        fetch(url, pbf)
        md5 = fetch(url + ".md5", folder / f"{name}.md5").read_text().split()[0]
        if md5_of(pbf) == md5:
            return pbf
        log(f"  checksum mismatch: {url}" + (", again" if attempt == 0 else ""))
    raise RuntimeError(f"checksum mismatch: {url}")


def cut_extracts(parent: str, a) -> tuple[dict[str, Path], str]:
    """
    The regions of this job cut out of Geofabrik's [parent] extract (a.job: the job's regions):
    each one's .osm.pbf, cut by osmium in one go for all of them, and the date of their data (the
    parent's). The parent is downloaded once a job; the cut files stay until the job ends.
    """
    cache = a.__dict__.setdefault("cuts", {})
    if parent in cache and isinstance(cache[parent], Exception):
        raise RuntimeError(f"cutting {parent} failed: {cache[parent]}")  # once, not again for each region
    if parent not in cache:
        try:
            cache[parent] = cut_all(parent, a)
        except Exception as e:  # noqa: BLE001
            cache[parent] = e
            raise
    return cache[parent]


def cuts_at_once() -> int:
    """
    How many regions osmium cuts out in one pass. Its memory grows with the extracts times the
    highest node id (a bit per id per set, several sets each with the smart strategy; OSM's node ids
    are past 13 billion): about 5 GB each, as many as fit in the machine's memory less 3 GB.
    """
    try:
        kb = next(int(l.split()[1]) for l in open("/proc/meminfo") if l.startswith("MemTotal:"))
    except (OSError, StopIteration, ValueError):
        return 1
    return max(1, int((kb / (1 << 20) - 3) // 5))


def cut_all(parent: str, a) -> tuple[dict[str, Path], str]:
    """[cut_extracts]' work: download [parent], cut this job's regions out of it, a few a pass."""
    folder = Path(a.work) / "cuts" / parent.replace("/", "__")
    shutil.rmtree(folder, ignore_errors=True)
    folder.mkdir(parents=True)
    src = extract(parent, folder)
    date = data_date(src)
    wanted = [r for r in getattr(a, "job", []) if cut_from(r) == parent]
    files = {r: folder / f"{r.replace('/', '__')}.osm.pbf" for r in wanted}
    n = cuts_at_once()
    log(f"  cutting {len(wanted)} region(s) out of {parent} ({src.stat().st_size / MB:.0f} MB), {n} a pass")
    for i in range(0, len(wanted), n):
        group = wanted[i:i + n]
        t0 = time.time()
        config = {"directory": str(folder), "extracts": [
            {"output": files[r].name, "polygon": {"file_name": str(POLYS / f"{r}.poly"), "file_type": "poly"}}
            for r in group
        ]}
        cfg = folder / f"cuts-{i}.json"
        cfg.write_text(json.dumps(config, indent=1))
        # --verbose: osmium says its peak memory at the end.
        run_tool(["osmium", "extract", "--config", str(cfg), "--strategy", "smart", "--overwrite",
                  "--no-progress", "--verbose", str(src)])
        log(f"  cut {' '.join(r.rsplit('/', 1)[-1] for r in group)} in {time.time() - t0:.0f} s")
    src.unlink()
    return files, date


def build_region(path: str, a, size: int | None = None) -> list[dict]:
    """Downloads and builds one region; returns its maps (one, or one per part across the antimeridian)."""
    t0 = time.time()
    name = path.rsplit("/", 1)[-1]
    work = Path(a.work) / path.replace("/", "__")
    out_dir = Path(a.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True)
    try:
        parent = cut_from(path)
        if parent:
            files, date = cut_extracts(parent, a)
            if path not in files:
                raise RuntimeError(f"not cut out of {parent}: not one of this job's regions")
            pbf = files[path].replace(work / files[path].name)  # deleted with the work folder
            poly = POLYS / f"{path}.poly"
        else:
            pbf = extract(path, work)
            poly = fetch(geofabrik(path, ".poly"), work / f"{name}.poly")
            date = data_date(pbf)
        size = pbf.stat().st_size
        # How long each step took, minutes (in the record: what makes a slow region slow).
        stages: dict[str, float] = {}
        lap = [t0]

        def stage(name: str):
            now = time.time()
            stages[name] = round(stages.get(name, 0) + (now - lap[0]) / 60, 1)
            lap[0] = now

        stage("data")
        boxes = poly_boxes(poly.read_text(encoding="utf-8", errors="replace"))
        log(f"  {size / MB:.0f} MB of OSM data from {date}, {len(boxes)} area(s)")
        trails = trail_ways(pbf)
        borders = border_ways(pbf)
        transit = transit_data(pbf)
        stage("osm")
        parts = [(out_dir / (file_name(path if len(boxes) == 1 else f"{path}-{i + 1}").removesuffix(".map") + ".search"), box)
                 for i, box in enumerate(boxes)]
        try:
            indexes: list[Path | None] = search_indexes(pbf, parts, date)
            log(f"  search index: {', '.join(f'{p.stat().st_size / MB:.1f} MB' for p in indexes)}")
        except Exception as e:  # noqa: BLE001 - the maps without one: the app searches the map itself
            log(f"  no search index: {e!r}")
            indexes = [None] * len(boxes)
        stage("search")
        kind = "ram" if size <= a.ram_mb * MB else "hd"
        results = []
        for i, box in enumerate(boxes):
            area = path if len(boxes) == 1 else f"{path}-{i + 1}"
            extra = work / f"extra-{i}.osm.pbf"
            extra_for(box, Path(a.land), trails, borders, transit).write(extra)
            stage("extra")
            out = out_dir / file_name(area)
            tmp = out.with_name(out.name + ".tmp")
            try:
                write_map(Path(a.tools), pbf, extra, tmp, box, kind, a.heap or java_heap(), a.threads)
            except subprocess.CalledProcessError:
                if kind != "ram":
                    raise
                # Out of memory (dense regions: the Alps' trails): the same again, via disk.
                log("  in memory failed: again via disk")
                tmp.unlink(missing_ok=True)
                write_map(Path(a.tools), pbf, extra, tmp, box, "hd", a.heap or java_heap(), a.threads)
            tmp.replace(out)
            stage("write")
            record = {
                "region": path,
                "path": area,
                "file": out.name,
                "size": out.stat().st_size,
                "sha256": sha256_of(out),
                "date": date,
                "bbox": [round(v, 6) for v in box],
                "osmBytes": size,
                "minutes": round((time.time() - t0) / 60, 1),
                "stages": dict(stages),
            }
            if transit.lines:
                side = write_transit(transit, out)
                record["transit"] = {"file": side.name, "size": side.stat().st_size, "sha256": sha256_of(side)}
            index = indexes[i]
            if index:
                record["search"] = {"file": index.name, "size": index.stat().st_size, "sha256": sha256_of(index),
                                    "format": search_index.FORMAT}
            results.append(record)
            log(f"  wrote {out.name}: {out.stat().st_size / MB:.1f} MB")
        return results
    finally:
        shutil.rmtree(work, ignore_errors=True)


def upload(tag: str, files: list[Path]):
    """Adds the maps to the GitHub release [tag] (gh CLI, GH_TOKEN), replacing files of the same name."""
    for f in files:
        for attempt in range(4):
            r = subprocess.run(["gh", "release", "upload", tag, str(f), "--clobber"])
            if r.returncode == 0:
                break
            if attempt == 3:
                raise RuntimeError(f"upload of {f.name} failed")
            time.sleep(30 * (attempt + 1))


def time_needed(size: int, spent: float, built: int) -> float:
    """
    Seconds a region of [size] bytes of OSM data should take, from this job's pace so far ([spent]
    seconds on [built] bytes), with room to spare. Until 200 MB are built, none: small regions take
    mostly their fixed minutes, which says nothing of a big one's pace (a job's regions come biggest
    first anyway, its cuts last).
    """
    if built < 200 * MB:
        return 0.0
    return 1.5 * spent * size / built + 300


def report(level: str, region: str, message: str):
    """
    [message] about [region] where anyone can read it on GitHub without the job's log (which needs
    the repository's admin): an annotation of the job (error or warning; GitHub shows 10 of each a
    step) and a line of the job's summary. Only on GitHub Actions.
    """
    if not os.environ.get("GITHUB_ACTIONS"):
        return
    def esc(s: str, prop: bool = False) -> str:
        s = s.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
        return s.replace(":", "%3A").replace(",", "%2C") if prop else s
    print(f"::{level} title={esc(region, True)}::{esc(message)}", flush=True)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as f:
            f.write(f"- {'❌' if level == 'error' else '⚠️'} `{region}`: {message.replace(chr(10), ' ')}\n")


def cmd_build(a):
    """
    Builds a batch of the plan: each region's maps go to the release with a record of them
    (<region>.json, which the catalog reads even when the job dies later), and to [a.results]. A
    region that fails or isn't built gets <region>.error.json in the release instead, and says why
    in the job's annotations and summary.
    The job's time (a.minutes from its start: JOB_START, set by its first step, else now) is kept:
    a region that wouldn't finish in what's left isn't started (from this job's pace, or how long it
    took last time: the plan's "minutes"), but the first one always is; a region still being built
    when the time is up is stopped. So the job ends in time and says what it built (a job the runner
    stops at its own limit reports nothing).
    """
    global DEADLINE
    t0 = float(os.environ.get("JOB_START") or time.time())
    DEADLINE = t0 + a.minutes * 60
    plan = json.loads(Path(a.plan).read_text())
    regions = plan["batches"][a.batch]
    sizes = plan.get("sizes", {})
    expected = plan.get("minutes", {})
    a.job = regions
    results_dir = Path(a.results)
    results_dir.mkdir(parents=True, exist_ok=True)
    spent, built = 0.0, 0
    for n, path in enumerate(regions):
        log(f"== {path}")
        record: dict = {"region": path}
        name = path.replace("/", "__") + ".json"
        left = DEADLINE - time.time()
        parent = cut_from(path)
        cut = a.__dict__.get("cuts", {}).get(parent) if parent else None
        size = cut[0][path].stat().st_size if isinstance(cut, tuple) and cut[0].get(path, Path()).is_file() else sizes.get(path) or 0
        need = max(time_needed(size, spent, built), 60 * expected.get(path, 0))
        t = time.time()
        if n > 0 and need > left:
            log(f"  not started: {left / 60:.0f} min left of the job, about {need / 60:.0f} needed")
            record["error"] = f"not started: no time left in its job ({left / 60:.0f} min, about {need / 60:.0f} needed)"
        else:
            try:
                maps = build_region(path, a)
                files = [Path(a.out) / f for m in maps for f in (m["file"], *(m[k]["file"] for k in ("transit", "search") if k in m))]
                if a.release:
                    upload(a.release, files)
                    for m in maps:
                        m["tag"] = a.release
                    for f in files:
                        f.unlink()
                record["maps"] = maps
                spent += time.time() - t
                built += sum(m["osmBytes"] for m in maps[:1])
            except Exception as e:  # noqa: BLE001 - one region failing doesn't stop the others
                log(f"  FAILED: {e}")
                record["error"] = str(e)[:500]
        (results_dir / name).write_text(json.dumps(record, indent=1))
        if "maps" in record:
            # Next to its maps in the release: the catalog finds them there if this job dies.
            if a.release:
                try:
                    upload(a.release, [results_dir / name])
                except Exception as e:  # noqa: BLE001
                    log(f"  record not uploaded: {e}")
        else:
            minutes = round((time.time() - t) / 60, 1)
            report("warning" if record["error"].startswith("not started") else "error", path,
                   record["error"] + (f" (after {minutes} min)" if minutes >= 1 else ""))
            if a.release:
                # Why, for anyone to read (the job's log needs the repository's admin). The
                # catalog doesn't read these; a later build of the region doesn't remove it.
                error = Path(a.out) / (path.replace("/", "__") + ".error.json")
                error.parent.mkdir(parents=True, exist_ok=True)
                error.write_text(json.dumps({
                    **record, "minutes": minutes, "batch": a.batch, "run": os.environ.get("GITHUB_RUN_ID"),
                    "at": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                }, indent=1))
                try:
                    upload(a.release, [error])
                except Exception as e:  # noqa: BLE001
                    log(f"  error record not uploaded: {e}")
                error.unlink(missing_ok=True)
        shutil.rmtree(Path(a.out) / "tmp", ignore_errors=True)
    shutil.rmtree(Path(a.work) / "cuts", ignore_errors=True)


def cmd_region(a):
    a.job = [a.path]
    try:
        for m in build_region(a.path, a):
            log(json.dumps(m))
    finally:
        shutil.rmtree(Path(a.work) / "cuts", ignore_errors=True)


# ---- tools and data ----------------------------------------------------------------------------


def cmd_setup(a):
    tools = Path(a.tools)
    tools.mkdir(parents=True, exist_ok=True)
    if not any((tools / "osmosis").glob("osmosis-*/lib")):
        z = fetch(OSMOSIS_URL, tools / "osmosis.zip")
        with zipfile.ZipFile(z) as f:
            f.extractall(tools / "osmosis")
        z.unlink()
    jar = tools / "mapsforge-map-writer.jar"
    if not jar.exists():
        fetch(WRITER_URL, jar)
    log(f"tools in {tools}")


def cmd_land(a):
    land = Path(a.land)
    if (land / "land-polygons-split-4326" / "land_polygons.shp").exists():
        log("land polygons already there")
        return
    z = Path(a.zip) if a.zip else fetch(LAND_URL, land / "land-polygons-split-4326.zip")
    with zipfile.ZipFile(z) as f:
        f.extractall(land)
    if not a.zip:
        z.unlink()
    log(f"land polygons in {land}")


# ---- planning: what to build, in which job ----------------------------------------------------


def pack(sizes: dict[str, int], job_bytes: int, minutes: dict[str, float] | None = None,
         job_minutes: float | None = None) -> list[list[str]]:
    """
    Regions shared out over jobs: first fit, longest first (by [minutes], else biggest), up to
    [job_bytes] of OSM data and [job_minutes] of building a job (a bigger or longer region alone).
    """
    minutes = minutes or {}
    batches: list[list[str]] = []
    loads: list[int] = []
    times: list[float] = []
    for r in sorted(sizes, key=lambda r: (-minutes.get(r, 0), -sizes[r], r)):
        s, m = sizes[r], minutes.get(r, 0)
        for i in range(len(batches)):
            if loads[i] + s <= job_bytes and (job_minutes is None or times[i] + m <= job_minutes):
                batches[i].append(r)
                loads[i] += s
                times[i] += m
                break
        else:
            batches.append([r])
            loads.append(s)
            times.append(m)
    return batches


def jobs(sizes: dict[str, int], job_bytes: int, minutes: dict[str, float] | None = None,
         job_minutes: float | None = None) -> list[list[str]]:
    """
    The regions shared out over jobs ([pack]), those cut out of one extract together in one job, so
    it's downloaded and cut once ([sizes] gives each of them the whole extract's size; their
    [minutes] add up).
    """
    units: dict[str, int] = {}
    unit_minutes: dict[str, float] = {}
    members: dict[str, list[str]] = {}
    for r in sorted(sizes):
        parent = cut_from(r)
        u = f"cut:{parent}" if parent else r
        units[u] = sizes[r]
        unit_minutes[u] = unit_minutes.get(u, 0) + (minutes or {}).get(r, 0)
        members.setdefault(u, []).append(r)
    # A job's own extracts first, longest first as packed: a cut that goes wrong doesn't take them
    # with it.
    return [sorted((r for u in b for r in members[u]), key=lambda r: cut_from(r) is not None)
            for b in pack(units, job_bytes, unit_minutes if minutes else None, job_minutes)]


def last_minutes(dirs: list[Path]) -> dict[str, float]:
    """
    How long each region took when last built, minutes: from the records next to the maps in the
    releases ([dirs], older first: a later record wins).
    """
    out: dict[str, float] = {}
    for d in dirs:
        for f in sorted(Path(d).glob("*.json")):
            if f.name.endswith((".transit.json", ".error.json")):
                continue
            try:
                rec = json.loads(f.read_text())
                out[rec["region"]] = max(float(m["minutes"]) for m in rec["maps"])
            except (ValueError, KeyError, TypeError):
                continue
    return out


def expected_minutes(region: str, size: int, last: float | None) -> float:
    """
    How long [region] should take to build: as long as last time, else from its [size] (about 6.5
    min a 100 MB in Dec 2026, a few minutes for a small one; a region cut out of a bigger extract,
    whose size is the extract's, about 15).
    """
    if last is not None:
        return last
    if cut_from(region):
        return 15.0
    return round(3 + 8 * size / (100 * MB), 1)


def cmd_plan(a):
    regions = read_regions(Path(a.regions))
    only = set(a.only.split()) if a.only else None
    if only:
        unknown = only - set(regions)
        if unknown:
            raise SystemExit(f"not in {a.regions}: {' '.join(sorted(unknown))}")
        regions = [r for r in regions if r in only]
    sizes: dict[str, int | None] = {}
    heads: dict[str, int | None] = {}
    for r in regions:
        src = cut_from(r) or r  # a region cut out of a bigger extract needs all of it
        if src not in heads:
            heads[src] = head_size(geofabrik(src, "-latest.osm.pbf"))
            time.sleep(0.2)
        sizes[r] = heads[src]
    build = [r for r in regions if sizes[r] is not None and fits(r, sizes[r], a.max_mb * MB)]
    too_big = [r for r in regions if sizes[r] is not None and not fits(r, sizes[r], a.max_mb * MB)]
    missing = [r for r in regions if sizes[r] is None]
    last = last_minutes([Path(d) for d in a.records or []])
    minutes = {r: expected_minutes(r, sizes[r], last.get(r)) for r in build}
    batches = jobs({r: sizes[r] for r in build}, a.job_mb * MB, minutes, a.job_minutes)
    loads = [sum({cut_from(r) or r: sizes[r] for r in b}.values()) for b in batches]  # an extract once a job
    if len(batches) > 250:
        raise SystemExit(f"{len(batches)} jobs: more than a workflow can run, raise --job-mb")
    month = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m")
    plan = {
        "created": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "tag": f"maps-{month}",
        "maxBytes": a.max_mb * MB,
        "regions": regions,
        "sizes": sizes,
        "batches": batches,
        # What each region should take, minutes (as long as last time, or from its size): the
        # jobs are filled with them, and `build` doesn't start one there's no time left for.
        "minutes": minutes,
        "tooBig": too_big,
        "missing": missing,
    }
    Path(a.out).write_text(json.dumps(plan, indent=1))
    log(f"{len(build)} regions to build in {len(batches)} jobs ({sum(loads) / (1 << 30):.1f} GB of OSM data, "
        f"about {sum(minutes.values()) / 60:.0f} h, {len(last)} regions' times from their last build); "
        f"{len(too_big)} too big: {' '.join(too_big)}; {len(missing)} missing: {' '.join(missing)}")
    gh_out = os.environ.get("GITHUB_OUTPUT")
    if gh_out:
        with open(gh_out, "a") as f:
            f.write(f"batches={json.dumps(list(range(len(batches))))}\n")
            f.write(f"tag={plan['tag']}\n")


# ---- the catalog the app reads ---------------------------------------------------------------


def cmd_catalog(a):
    """
    catalog.json: every region of the plan as built now, or as before if it failed this time;
    regions too big for the free build machines as needing funding. Regions not in this plan (a
    partial run) stay as they were; regions of regions.txt never built are listed as unavailable,
    and regions no longer in it are dropped.
    """
    plan = json.loads(Path(a.plan).read_text())
    repo = a.repo or os.environ.get("GITHUB_REPOSITORY", "")
    prev = json.loads(Path(a.previous).read_text()) if a.previous and Path(a.previous).exists() else {"maps": []}
    by_region: dict[str, list[dict]] = {}
    order: list[str] = []
    for m in prev.get("maps", []):
        r = m.get("region", m["path"])
        if r not in by_region:
            by_region[r] = []
            order.append(r)
        by_region[r].append(m)
    results: dict[str, dict] = {}
    for f in Path(a.results).rglob("*.json"):
        rec = json.loads(f.read_text())
        results[rec["region"]] = rec
    # The records in the month's release, next to the maps (a job that died reported nothing):
    # for the regions without a map from this run, when their files are in the release as built.
    if getattr(a, "release_results", None) and Path(a.release_results).is_dir():
        assets = None
        if getattr(a, "assets", None) and Path(a.assets).exists():
            assets = {x["name"]: x["size"] for x in json.loads(Path(a.assets).read_text()).get("assets", [])}
        for f in sorted(Path(a.release_results).glob("*.json")):
            if f.name.endswith((".transit.json", ".error.json")):  # a map's public transport side file, a failure
                continue
            try:
                rec = json.loads(f.read_text())
            except ValueError:
                continue
            r = rec.get("region") if isinstance(rec, dict) else None
            if not r or "maps" not in rec or "maps" in results.get(r, {}):
                continue
            if assets is not None and any(assets.get(m.get("file")) != m.get("size") for m in rec["maps"]):
                continue
            results[r] = rec
    failed = []
    for r in plan["regions"]:
        if r not in by_region:
            order.append(r)
        rec = results.get(r)
        if rec and "maps" in rec:
            def url(m: dict, file: str) -> str:
                return f"https://github.com/{repo}/releases/download/{m['tag']}/{file}" if m.get("tag") else file

            by_region[r] = [{
                "region": r,
                "path": m["path"],
                "url": url(m, m["file"]),
                "size": m["size"],
                "sha256": m["sha256"],
                "date": m["date"],
                "bbox": m["bbox"],
                # The public transport lines' details (the app's Public transport layer).
                **({"transit": {"url": url(m, m["transit"]["file"]), "size": m["transit"]["size"],
                                "sha256": m["transit"]["sha256"]}} if "transit" in m else {}),
                # The search index of the map's places, streets and house numbers (search_index.py).
                **({"search": {"url": url(m, m["search"]["file"]), "size": m["search"]["size"],
                               "sha256": m["search"]["sha256"], "format": m["search"].get("format", 1)}}
                   if "search" in m else {}),
            } for m in rec["maps"]]
        elif r in plan["tooBig"]:
            by_region[r] = [{"region": r, "path": r, "status": "needs-funding", "osmBytes": plan["sizes"][r]}]
        else:
            failed.append(r)
            old = [m for m in by_region.get(r, []) if "url" in m]
            by_region[r] = old or [{"region": r, "path": r, "status": "unavailable"}]
    listed = read_regions(Path(a.regions))
    for r in listed:
        if r not in by_region:
            by_region[r] = [{"region": r, "path": r, "status": "unavailable"}]
            order.append(r)
    keep = set(listed)
    maps = [m for r in sorted(order) if r in keep for m in by_region[r]]
    catalog = {
        "version": 1,
        "generated": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "attribution": "Map data (c) OpenStreetMap contributors, ODbL (openstreetmap.org/copyright)",
        "maps": maps,
    }
    Path(a.out).write_text(json.dumps(catalog, indent=1, ensure_ascii=False))
    ok = sum(1 for m in maps if "url" in m)
    log(f"catalog: {ok} maps, {sum(1 for m in maps if m.get('status') == 'needs-funding')} need funding, "
        f"{len(failed)} failed this time" + (f": {' '.join(failed[:30])}{' …' if len(failed) > 30 else ''}" if failed else ""))
    if a.prune:
        prune(prev, catalog)


def prune(prev: dict, catalog: dict):
    """Deletes map releases neither this catalog nor the previous one points to (downloads in progress finish)."""
    used = set()
    for c in (prev, catalog):
        for m in c.get("maps", []):
            url = m.get("url", "")
            if "/releases/download/" in url:
                used.add(url.split("/releases/download/")[1].split("/")[0])
    out = subprocess.run(["gh", "release", "list", "--limit", "200", "--json", "tagName"], capture_output=True, text=True, check=True)
    for rel in json.loads(out.stdout):
        tag = rel["tagName"]
        if tag.startswith("maps-20") and tag not in used:
            log(f"deleting release {tag}")
            subprocess.run(["gh", "release", "delete", tag, "--cleanup-tag", "--yes"], check=True)


# ---- command line --------------------------------------------------------------------------------


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("setup")
    s.add_argument("--tools", required=True)
    s.set_defaults(func=cmd_setup)

    s = sub.add_parser("land")
    s.add_argument("--land", required=True)
    s.add_argument("--zip", help="an already downloaded land-polygons-split-4326.zip")
    s.set_defaults(func=cmd_land)

    s = sub.add_parser("plan")
    s.add_argument("--regions", default=str(HERE / "regions.txt"))
    s.add_argument("--only", help="space-separated region paths (default: all)")
    s.add_argument("--max-mb", type=int, default=1500, help="biggest OSM extract the free build machines take")
    s.add_argument("--job-mb", type=int, default=800, help="OSM data per job")
    s.add_argument("--job-minutes", type=float, default=200,
                   help="building per job, as long as the regions took last time (or would from their size)")
    s.add_argument("--records", nargs="*", help="folders of the records of earlier builds, older first (the releases' <region>.json)")
    s.add_argument("--out", required=True)
    s.set_defaults(func=cmd_plan)

    def build_args(s):
        s.add_argument("--tools", required=True)
        s.add_argument("--land", required=True)
        s.add_argument("--work", required=True)
        s.add_argument("--out", required=True)
        s.add_argument("--ram-mb", type=int, default=600, help="extracts up to this size are written in memory, bigger ones via disk")
        s.add_argument("--heap", help="Java heap, e.g. 12g (default: the machine's memory minus 3 GB)")
        s.add_argument("--threads", type=int, default=2)

    s = sub.add_parser("build")
    build_args(s)
    s.add_argument("--plan", required=True)
    s.add_argument("--batch", type=int, required=True)
    s.add_argument("--results", required=True)
    s.add_argument("--release", help="GitHub release tag to upload to (then the local files are deleted)")
    s.add_argument("--minutes", type=float, default=352,
                   help="the job's time from its start (JOB_START): regions that wouldn't finish within it aren't started, "
                        "a region still being built then is stopped (GitHub stops jobs at 360)")
    s.set_defaults(func=cmd_build)

    s = sub.add_parser("region")
    build_args(s)
    s.add_argument("path")
    s.set_defaults(func=cmd_region)

    s = sub.add_parser("catalog")
    s.add_argument("--regions", default=str(HERE / "regions.txt"))
    s.add_argument("--plan", required=True)
    s.add_argument("--results", required=True)
    s.add_argument("--previous")
    s.add_argument("--repo", help="owner/name (default: $GITHUB_REPOSITORY)")
    s.add_argument("--release-results", help="the build records from the month's release (<region>.json next to its maps)")
    s.add_argument("--assets", help="the release's files (gh release view --json assets): a record counts only if its maps are there as built")
    s.add_argument("--prune", action="store_true", help="delete map releases no catalog points to")
    s.add_argument("--out", required=True)
    s.set_defaults(func=cmd_catalog)

    a = p.parse_args()
    a.func(a)


if __name__ == "__main__":
    main()

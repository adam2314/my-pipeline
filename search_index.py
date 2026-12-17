"""
A region's search index for MapAround's offline search (SEARCH_INDEX.md): its named places, POIs,
streets, areas and trails, and its streets' house numbers, from the region's OpenStreetMap extract
(pyosmium), in a compact file next to the map (<map name>.search).

    python search_index.py <extract.osm.pbf> <out.search> [--box s,w,n,e]
"""

from __future__ import annotations

import argparse
import json
import math
import re
import struct
import time
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path

FORMAT = 1
MAGIC = b"MASEARCH"
LANGUAGES = ("en", "nl", "fr", "de", "it", "es")  # the map's (maps.py: LANGUAGES), always kept
COMMON_LANGUAGE = 0.05  # and the languages this share of the region's named things has
ALT_KEYS = ("alt_name", "short_name", "old_name", "official_name")
ALT = "~"  # "language" of the other names in an entry's names: found, not shown
TOKENS_PER_BLOCK = 32

# ---- words ---------------------------------------------------------------------------------------

_FINALS = str.maketrans("ךםןףץς", "כמנפצσ")
_DROPPED = set("'\"`´’‘ʼ׳״ـ")  # apostrophes, gershayim ("צה״ל" is "צהל"), Arabic tatweel


def normalize(s: str) -> str:
    """
    A name or a query as the index's words: lower case, no accents, Hebrew points or Arabic
    vowels, final letters as the others (ם as מ, ς as σ), apostrophes and gershayim left out, and
    anything but letters and digits between words ("Tel-Aviv" is "tel aviv"). The app does the same.
    """
    s = unicodedata.normalize("NFD", s.lower())
    out = []
    for c in s:
        cat = unicodedata.category(c)
        if cat[0] == "M" or c in _DROPPED:
            continue
        out.append(c if cat[0] == "L" or cat == "Nd" else " ")
    return " ".join("".join(out).translate(_FINALS).split())


def words(s: str) -> list[str]:
    return normalize(s).split()


# ---- what a named thing is -----------------------------------------------------------------------

# The most telling key first (as the app's SearchEngine.KIND_KEYS, with more).
KIND_KEYS = ("place", "natural", "tourism", "historic", "aeroway", "railway", "amenity", "shop", "leisure", "waterway",
             "healthcare", "office", "craft", "man_made", "mountain_pass", "highway", "route", "boundary", "landuse",
             "building")
SKIP = {
    "highway": {"traffic_signals", "crossing", "street_lamp", "speed_camera", "give_way", "stop", "turning_circle",
                "turning_loop", "mini_roundabout", "construction", "proposed", "planned", "abandoned", "razed",
                "platform", "elevator", "milestone", "passing_place", "corridor", "ladder", "noexit"},
    "railway": {"platform", "crossing", "level_crossing", "switch", "signal", "buffer_stop", "railway_crossing",
                "milestone", "construction", "proposed", "razed", "platform_edge", "stop", "subway_entrance",
                "train_station_entrance"},
    "public_transport": set(),
}
KEEP = {
    "boundary": {"administrative", "national_park", "protected_area"},
    "route": {"hiking", "foot", "walking", "bicycle", "mtb", "horse", "piste", "ski", "canoe", "running", "inline_skates"},
}


def kind_of(tags) -> tuple[str, str] | None:
    """The key and value saying what a named thing is ("place", "city"); None when not one worth finding."""
    for k in KIND_KEYS:
        v = tags.get(k)
        if v is None or v == "no":
            continue
        if v in SKIP.get(k, ()) or (k in KEEP and v not in KEEP[k]):
            return None
        return k, v
    return None


PLACES = {"country": 250, "state": 220, "region": 200, "province": 200, "county": 180, "city": 180, "town": 150,
          "island": 120, "municipality": 140, "district": 140, "village": 110, "suburb": 100, "borough": 100,
          "quarter": 90, "hamlet": 80, "neighbourhood": 80, "archipelago": 120, "islet": 70, "square": 60,
          "locality": 50, "isolated_dwelling": 40, "farm": 40, "plot": 20, "city_block": 20}
ROADS = {"motorway": 95, "trunk": 90, "primary": 85, "secondary": 75, "tertiary": 65, "unclassified": 55,
         "residential": 55, "living_street": 55, "pedestrian": 55, "road": 50, "busway": 40, "service": 35,
         "track": 45, "path": 45, "footway": 40, "bridleway": 45, "cycleway": 40, "steps": 30,
         "motorway_junction": 70, "rest_area": 50, "services": 55, "trailhead": 60, "emergency_access_point": 45,
         "bus_stop": 25}
NATURE = {"peak": 80, "volcano": 90, "spring": 70, "water": 70, "bay": 80, "beach": 70, "cave_entrance": 70,
          "ridge": 70, "valley": 70, "saddle": 60, "cliff": 60, "glacier": 90, "wood": 55, "hill": 65, "cape": 75,
          "strait": 90, "wetland": 55, "waterfall": 80, "arete": 60, "crater": 75, "plateau": 75}


def importance(key: str, value: str, tags) -> int:
    """0 to 255: how much a thing is what's usually looked for (places, then sights and roads, then shops and stops)."""
    if key == "place":
        n = PLACES.get(value, 50)
        pop = tags.get("population", "")
        digits = re.sub(r"[ ,.']", "", pop)
        if digits.isdigit() and int(digits) > 0:
            n += min(30, int(math.log10(int(digits)) * 5))
    elif key == "highway":
        n = ROADS.get(value, 40)
    elif key == "natural":
        n = NATURE.get(value, 50)
    elif key == "waterway":
        n = {"river": 85, "canal": 65, "stream": 55, "waterfall": 80, "wadi": 60}.get(value, 40)
    elif key == "railway":
        n = {"station": 95, "halt": 75, "tram_stop": 55}.get(value, 45)
    elif key == "aeroway":
        n = 130 if value == "aerodrome" and tags.get("iata") else {"aerodrome": 90, "terminal": 60}.get(value, 40)
    elif key == "tourism":
        n = 75 if value in ("attraction", "viewpoint", "museum", "zoo", "theme_park") else 55
    elif key == "historic":
        n = 65
    elif key == "amenity":
        n = {"hospital": 90, "university": 90, "college": 75, "school": 55, "place_of_worship": 50,
             "townhall": 70, "marketplace": 60}.get(value, 40)
    elif key == "leisure":
        n = {"nature_reserve": 90, "park": 65, "stadium": 75, "beach_resort": 60}.get(value, 40)
    elif key == "boundary":
        n = {"2": 250, "3": 220, "4": 200, "5": 170, "6": 160}.get(tags.get("admin_level", ""), 120) \
            if value == "administrative" else 110
    elif key == "route":
        n = {"iwn": 140, "nwn": 130, "rwn": 100, "lwn": 75}.get(tags.get("network", ""), 70)
    elif key in ("shop", "office", "craft"):
        n = 35
    else:
        n = 45
    if tags.get("wikidata") or tags.get("wikipedia"):
        n += 10
    return max(0, min(255, n))


# ---- reading the extract -------------------------------------------------------------------------


@dataclass(slots=True)
class Thing:
    """A named thing: what it is, its names, its importance, and where (resolved after the nodes are read)."""
    key: str
    value: str
    name: str
    names: dict[str, str]  # language (or ALT) -> name
    rank: int
    ele: int | None = None
    city: str | None = None  # addr:city
    point: tuple[float, float] | None = None
    nodes: list[int] = field(default_factory=list)  # to average for its point, once located
    ends: tuple[int, int] | None = None  # a line piece's first and last nodes, to join pieces
    is_settlement: bool = False


@dataclass(slots=True)
class Address:
    street: str
    number: str
    city: str | None
    point: tuple[float, float] | None = None
    nodes: list[int] = field(default_factory=list)


def _names(tags) -> dict[str, str]:
    out: dict[str, str] = {}
    for t in tags:
        k = t.k
        if k.startswith("name:") and 2 <= len(k) - 5 <= 7 and t.v:
            lang = k[5:]
            if re.fullmatch(r"[a-z]{2,3}(-[A-Za-z]{2,4})?", lang):
                out[lang] = t.v
    alt = [tags.get(k) for k in ALT_KEYS if tags.get(k)]
    if alt:
        out[ALT] = ";".join(alt)
    return out


def _ele(tags) -> int | None:
    m = re.match(r"\s*(-?\d+(\.\d+)?)\s*(m)?\s*$", tags.get("ele", ""))
    return round(float(m[1])) if m and abs(float(m[1])) < 9000 else None


def _sample(nodes, most: int) -> list[int]:
    """Up to [most] of a way's nodes, evenly (a closed way's last, its first again, left out)."""
    n = len(nodes) - (1 if len(nodes) > 1 and nodes[0].ref == nodes[len(nodes) - 1].ref else 0)
    if n <= 0:
        return []
    step = max(1, n / most)
    return [nodes[min(n - 1, int(i * step))].ref for i in range(min(n, most))]


def _thing(tags) -> Thing | None:
    name = tags.get("name")
    if not name:
        return None
    kind = kind_of(tags)
    if not kind:
        return None
    key, value = kind
    return Thing(key, value, name, _names(tags), importance(key, value, tags), ele=_ele(tags) if key == "natural" else None,
                 city=tags.get("addr:city"),
                 is_settlement=key == "place" and value in ("city", "town", "village", "hamlet", "isolated_dwelling"))


def _address(tags) -> Address | None:
    number = tags.get("addr:housenumber")
    street = tags.get("addr:street") or tags.get("addr:place")
    if not number or not street:
        return None
    return Address(street, number, tags.get("addr:city"))


@dataclass
class Extract:
    things: list[Thing]
    addresses: list[Address]
    languages: list[str]


def read(pbf: Path) -> Extract:
    """The named things and addresses of an extract, with their points."""
    import osmium

    things: list[Thing] = []
    addresses: list[Address] = []
    lang_count: dict[str, int] = {}

    def counted(t: Thing) -> Thing:
        for lang in t.names:
            lang_count[lang] = lang_count.get(lang, 0) + 1
        return t

    # Relations: areas, boundaries and trails, located by their label node or their ways.
    rel_ways: dict[int, list[int]] = {}  # a relation member way -> its nodes sampled (filled from the ways)
    rel_things: list[tuple[Thing, list[int], int | None]] = []
    for r in osmium.FileProcessor(str(pbf), osmium.osm.RELATION).with_filter(osmium.filter.KeyFilter("name")):
        rtype = r.tags.get("type")
        if rtype not in ("multipolygon", "boundary", "route", "waterway"):
            continue
        t = _thing(r.tags)
        if not t:
            continue
        label = None
        ways = []
        for m in r.members:
            if m.type == "n" and m.role in ("label", "admin_centre") and label is None:
                label = m.ref
            elif m.type == "w" and (rtype in ("route", "waterway") or m.role in ("outer", "")):
                ways.append(m.ref)
        if rtype in ("route", "waterway") and ways:
            ways = [ways[len(ways) // 2]]  # a point on the trail, half way along its list
        elif len(ways) > 16:
            ways = [ways[int(i * len(ways) / 16)] for i in range(16)]
        for w in ways:
            rel_ways[w] = []
        rel_things.append((counted(t), ways, label))

    # Ways: line pieces (joined below), areas, addresses.
    seen_ways: set[int] = set()
    for w in osmium.FileProcessor(str(pbf), osmium.osm.WAY).with_filter(osmium.filter.KeyFilter("name", "addr:housenumber")):
        nodes = w.nodes
        if len(nodes) < 2:
            continue
        closed = nodes[0].ref == nodes[len(nodes) - 1].ref
        t = _thing(w.tags)
        if t:
            if closed:
                t.nodes = _sample(nodes, 8)
            else:
                t.nodes = [nodes[len(nodes) // 2].ref]
                t.ends = (nodes[0].ref, nodes[len(nodes) - 1].ref)
            things.append(counted(t))
        a = _address(w.tags)
        if a:
            a.nodes = _sample(nodes, 4)
            addresses.append(a)
        if w.id in rel_ways:
            rel_ways[w.id] = _sample(nodes, 8)
            seen_ways.add(w.id)
    rest = set(rel_ways) - seen_ways
    if rest:
        for w in osmium.FileProcessor(str(pbf), osmium.osm.WAY).with_filter(osmium.filter.IdFilter(rest)):
            if len(w.nodes) >= 2:
                rel_ways[w.id] = _sample(w.nodes, 8)
    for t, ways, label in rel_things:
        t.nodes = [label] if label else [n for w in ways for n in rel_ways.get(w, [])]
        if t.nodes:
            things.append(t)

    # Nodes: named things and addresses, then the ways' and relations' points.
    for n in osmium.FileProcessor(str(pbf), osmium.osm.NODE).with_filter(osmium.filter.KeyFilter("name", "addr:housenumber")):
        if not n.location.valid():
            continue
        p = (n.location.lat, n.location.lon)
        t = _thing(n.tags)
        if t:
            t.point = p
            things.append(counted(t))
        a = _address(n.tags)
        if a:
            a.point = p
            addresses.append(a)
    needed = {i for t in things for i in t.nodes} | {i for t in things if t.ends for i in t.ends} | \
             {i for a in addresses for i in a.nodes}
    located: dict[int, tuple[float, float]] = {}
    if needed:
        for n in osmium.FileProcessor(str(pbf), osmium.osm.NODE).with_filter(osmium.filter.IdFilter(needed)):
            if n.location.valid():
                located[n.id] = (n.location.lat, n.location.lon)
    for x in (*things, *addresses):
        if x.point is None:
            pts = [located[i] for i in x.nodes if i in located]
            if pts:
                x.point = (sum(p[0] for p in pts) / len(pts), sum(p[1] for p in pts) / len(pts))
    named = len(things)
    langs = [lang for lang, c in sorted(lang_count.items(), key=lambda kv: -kv[1])
             if lang != ALT and (lang in LANGUAGES or c >= COMMON_LANGUAGE * max(1, named))]
    joined = _join_lines([t for t in things if t.point is not None], located)
    return Extract(joined, [a for a in addresses if a.point is not None], langs)


# ---- joining and placing -------------------------------------------------------------------------


M_PER_DEGREE = 111_195


def distance(a: tuple[float, float], b: tuple[float, float]) -> float:
    """Metres, near enough for short distances."""
    dlat = (a[0] - b[0]) * M_PER_DEGREE
    dlon = (a[1] - b[1]) * M_PER_DEGREE * math.cos(math.radians((a[0] + b[0]) / 2))
    return math.hypot(dlat, dlon)


class _Near:
    """Points by a key and a cell, to find those with a key within [metres] of a point."""

    def __init__(self, metres: float):
        self.metres = metres
        self.cell = metres / M_PER_DEGREE
        self.cells: dict[tuple, list] = {}

    def add(self, key, p: tuple[float, float], item):
        self.cells.setdefault((key, math.floor(p[0] / self.cell), math.floor(p[1] / self.cell)), []).append((p, item))

    def near(self, key, p: tuple[float, float]):
        cx, cy = math.floor(p[0] / self.cell), math.floor(p[1] / self.cell)
        k = math.ceil(1 / max(math.cos(math.radians(p[0])), 0.05))  # a cell's width shrinks towards the poles
        for dx in (-1, 0, 1):
            for dy in range(-k, k + 1):
                for q, item in self.cells.get((key, cx + dx, cy + dy), ()):
                    if distance(p, q) <= self.metres:
                        yield item


class _Union:
    def __init__(self, n: int):
        self.p = list(range(n))

    def find(self, i: int) -> int:
        while self.p[i] != i:
            self.p[i] = self.p[self.p[i]]
            i = self.p[i]
        return i

    def join(self, a: int, b: int):
        a, b = self.find(a), self.find(b)
        if a != b:
            self.p[max(a, b)] = min(a, b)


JOIN_GAP_M = 150  # pieces of a street or a river this close end to end are one


def _join_lines(things: list[Thing], located: dict[int, tuple[float, float]]) -> list[Thing]:
    """The pieces of a street, river or trail (same name and key, end to end) as one thing, at its longest piece's middle."""
    pieces = [i for i, t in enumerate(things) if t.ends]
    u = _Union(len(things))
    by_end: dict[tuple[str, str, int], int] = {}
    near = _Near(JOIN_GAP_M)
    for i in pieces:
        t = things[i]
        for e in t.ends:
            k = (t.name, t.key, e)
            if k in by_end:
                u.join(by_end[k], i)
            else:
                by_end[k] = i
            p = located.get(e)
            if p:
                for j in near.near((t.name, t.key), p):
                    u.join(i, j)
                near.add((t.name, t.key), p, i)
    groups: dict[int, list[int]] = {}
    for i in pieces:
        groups.setdefault(u.find(i), []).append(i)
    out = [t for t in things if not t.ends]
    for members in groups.values():
        ts = [things[i] for i in members]
        best = max(ts, key=lambda t: (t.rank, len(t.names)))
        names = dict(best.names)
        for t in ts:
            for k, v in t.names.items():
                names.setdefault(k, v)
        middle = max(ts, key=lambda t: distance(located.get(t.ends[0], t.point), located.get(t.ends[1], t.point)))
        out.append(Thing(best.key, best.value, best.name, names, best.rank, city=best.city, point=middle.point))
    return out


SETTLEMENT_REACH_M = {"city": 8000, "town": 4000, "village": 1500, "hamlet": 800, "isolated_dwelling": 300}


class Places:
    """
    The settlements, to say which one a thing is in: the one it's nearest by their reach (a city
    reaches further than a village), up to [REACH] times it.
    """

    REACH = 1.5

    def __init__(self, settlements: list[tuple[int, Thing]]):
        # A grid for each size of settlement, its cells as big as their reach.
        self.grids: list[tuple[float, float, dict[tuple[int, int], list[tuple[int, float, float]]]]] = []
        for value, reach in SETTLEMENT_REACH_M.items():
            cell = reach * self.REACH / M_PER_DEGREE
            grid: dict[tuple[int, int], list[tuple[int, float, float]]] = {}
            for i, t in settlements:
                if t.value == value:
                    grid.setdefault((math.floor(t.point[0] / cell), math.floor(t.point[1] / cell)), []).append(
                        (i, t.point[0], t.point[1]))
            if grid:
                self.grids.append((cell, float(reach), grid))
        self.by_name: dict[str, list[tuple[int, Thing]]] = {}
        for i, t in settlements:
            for n in {t.name, *t.names.values()}:
                self.by_name.setdefault(normalize(n), []).append((i, t))

    def nearest(self, p: tuple[float, float]) -> int | None:
        lat, lon = p
        c = max(math.cos(math.radians(lat)), 0.05)
        lon_cells = math.ceil(1 / c)
        best, best_score = None, self.REACH * self.REACH
        for cell, reach, grid in self.grids:
            cx, cy = math.floor(lat / cell), math.floor(lon / cell)
            k = (M_PER_DEGREE / reach) ** 2
            for dx in (-1, 0, 1):
                for dy in range(-lon_cells, lon_cells + 1):
                    for i, la, lo in grid.get((cx + dx, cy + dy), ()):
                        s = ((la - lat) ** 2 + ((lo - lon) * c) ** 2) * k
                        if s < best_score:
                            best, best_score = i, s
        return best

    def named(self, name: str, p: tuple[float, float]) -> int | None:
        """The settlement called [name] (addr:city) nearest [p], within 30 km."""
        near = [(distance(p, t.point), i) for i, t in self.by_name.get(normalize(name), ())]
        near = [x for x in near if x[0] < 30_000]
        return min(near)[1] if near else None


# ---- the index -----------------------------------------------------------------------------------


@dataclass(slots=True)
class Entry:
    key: str
    value: str
    raw: str  # its names as a mapsforge map stores them: "local\ren\bEnglish\r…"
    rank: int
    point: tuple[float, float]
    ele: int | None
    where: int | None = None  # the settlement it's in (an entry's place in the list)
    numbers: list[tuple[str, tuple[float, float]]] = field(default_factory=list)


def _clean(s: str) -> str:
    return s.replace("\r", " ").replace("\b", " ").strip()


def raw_name(t: Thing, languages: list[str]) -> str:
    """Its names as a mapsforge map stores them ("local\ren\bEnglish\r…"), its other names last ("~\bTLV;Tel Aviv")."""
    parts = [_clean(t.name)]
    for lang in languages:
        v = _clean(t.names.get(lang, ""))
        if v and v != parts[0]:
            parts.append(f"{lang}\b{v}")
    alt = t.names.get(ALT)
    if alt:
        seen = {normalize(p.split("\b")[-1]) for p in parts}
        extra = [_clean(a) for a in alt.split(";") if _clean(a) and normalize(a) not in seen]
        if extra:
            parts.append(f"{ALT}\b" + ";".join(dict.fromkeys(extra)))
    return "\r".join(parts)


SAME_THING_M = 150  # the same name and kind this close: one thing (a shop's node and its building, a stop's two sides)
SAME_EXIT_M = 2000  # an interchange's exits
SAME_PLACE_M = 10_000  # a settlement's node and its area, a city and its boundary


def _same_within(t: Thing) -> int:
    if t.is_settlement or (t.key == "boundary" and t.value == "administrative"):
        return SAME_PLACE_M
    return SAME_EXIT_M if t.key == "highway" and t.value == "motorway_junction" else SAME_THING_M


def _alike(t: Thing) -> str:
    """What counts as the same kind of thing: a settlement and its boundary are."""
    return "place" if t.key == "place" or (t.key == "boundary" and t.value == "administrative") else t.key


def entries(x: Extract, box=None) -> list[Entry]:
    """The index's entries, the most important first, each with its settlement and its house numbers."""
    things = [t for t in x.things if box is None or _inside(t.point, box)]
    things.sort(key=lambda t: (-t.rank, t.name, t.point))
    # One of each: the same name ("Tel-Aviv" as "Tel Aviv") and kind close together.
    kept: list[Thing] = []
    grids = {m: _Near(m) for m in (SAME_THING_M, SAME_EXIT_M, SAME_PLACE_M)}
    for t in things:
        key = (normalize(t.name), _alike(t))
        within = _same_within(t)
        if any(True for m, g in grids.items() if m <= within for _ in g.near(key, t.point)):
            continue
        grids[within].add(key, t.point, t)
        kept.append(t)
    out = [Entry(t.key, t.value, raw_name(t, x.languages), t.rank, t.point, t.ele) for t in kept]
    places = Places([(i, t) for i, t in enumerate(kept) if t.is_settlement])
    for i, t in enumerate(kept):
        if not t.is_settlement:
            w = places.named(t.city, t.point) if t.city else None
            out[i].where = w if w is not None else places.nearest(t.point)
    # House numbers, on their streets.
    streets: dict[str, list[int]] = {}
    for i, e in enumerate(out):
        if e.key in ("highway", "place"):
            streets.setdefault(normalize(kept[i].name), []).append(i)
    groups: dict[tuple[str, int | None], list[Address]] = {}
    for a in x.addresses:
        if box is not None and not _inside(a.point, box):
            continue
        w = places.named(a.city, a.point) if a.city else None
        if w is None:
            w = places.nearest(a.point)
        groups.setdefault((normalize(a.street), w), []).append(a)
    for (name, w), adds in groups.items():
        if not name:
            continue
        mid = (sorted(a.point[0] for a in adds)[len(adds) // 2], sorted(a.point[1] for a in adds)[len(adds) // 2])
        # The street of that name in that settlement, else the nearest of that name close by; a
        # settlement's own numbers (addr:place) on it; else a street of its own.
        named = streets.get(name, [])
        cands = [i for i in named if out[i].where == w and distance(out[i].point, mid) < 5000] or \
                [i for i in named if distance(out[i].point, mid) < 1500]
        if cands:
            i = min(cands, key=lambda i: distance(out[i].point, mid))
        elif w is not None and normalize(kept[w].name) == name:
            i = w
        else:
            out.append(Entry("highway", "residential", _clean(adds[0].street), 50, mid, None, where=w))
            i = len(out) - 1
        have = {n for n, _ in out[i].numbers}
        for a in adds:
            for n in (s.strip() for s in a.number.split(";")):
                if n and n not in have:
                    have.add(n)
                    out[i].numbers.append((n, a.point))
    for e in out:
        e.numbers.sort(key=lambda np: _number_key(np[0]))
    # The most important first (entries made for addresses had their place at the end).
    order = sorted(range(len(out)), key=lambda i: (-out[i].rank, i))
    place = {old: new for new, old in enumerate(order)}
    result = [out[i] for i in order]
    for e in result:
        if e.where is not None:
            e.where = place[e.where]
    return result


def _number_key(n: str):
    m = re.match(r"(\d+)(.*)", n)
    return (int(m[1]), m[2]) if m else (1 << 30, n)


def _inside(p, box) -> bool:
    s, w, n, e = box
    return s <= p[0] <= n and w <= p[1] <= e


# ---- the file ------------------------------------------------------------------------------------


def _varint(n: int, out: bytearray):
    while n >= 0x80:
        out.append((n & 0x7F) | 0x80)
        n >>= 7
    out.append(n)


def _zigzag(n: int) -> int:
    return (n << 1) ^ (n >> 63)


def _e6(v: float) -> int:
    return round(v * 1_000_000)


def write(es: list[Entry], path: Path, meta: dict) -> dict:
    """Writes the index file (SEARCH_INDEX.md); returns its sections' sizes."""
    kinds: dict[str, int] = {}
    names = bytearray()
    name_at: dict[str, int] = {}
    entr = bytearray()
    elev = bytearray()
    strt = bytearray()
    nums = bytearray()
    postings: dict[bytes, list[int]] = {}
    for i, e in enumerate(es):
        k = kinds.setdefault(f"{e.key}={e.value}", len(kinds))
        at = name_at.get(e.raw)
        if at is None:
            at = name_at[e.raw] = len(names)
            b = e.raw.encode("utf-8")
            _varint(len(b), names)
            names += b
        flags = (1 if e.numbers else 0) | (2 if e.ele is not None else 0)
        entr += struct.pack(">IHBBiiI", at, k, e.rank, flags, _e6(e.point[0]), _e6(e.point[1]),
                            0 if e.where is None else e.where + 1)
        if e.ele is not None:
            elev += struct.pack(">Ih", i, max(-32768, min(32767, e.ele)))
        if e.numbers:
            strt += struct.pack(">II", i, len(nums))
            _varint(len(e.numbers), nums)
            lat, lon = _e6(e.point[0]), _e6(e.point[1])
            for n, p in e.numbers:
                b = n.encode("utf-8")
                _varint(len(b), nums)
                nums += b
                la, lo = _e6(p[0]), _e6(p[1])
                _varint(_zigzag(la - lat), nums)
                _varint(_zigzag(lo - lon), nums)
                lat, lon = la, lo
        toks = set()
        for part in e.raw.split("\r"):
            toks.update(words(part.split("\b")[-1]))
        for tok in toks:
            postings.setdefault(tok.encode("utf-8"), []).append(i)
    kind = bytearray()
    _varint(len(kinds), kind)
    for s in kinds:
        b = s.encode("utf-8")
        _varint(len(b), kind)
        kind += b
    # Tokens in blocks, each word after the first as the bytes it shares with the one before and the rest.
    tokens = sorted(postings)
    post = bytearray()
    blocks: list[bytes] = []
    for b0 in range(0, len(tokens), TOKENS_PER_BLOCK):
        blk = bytearray()
        prev = b""
        for tok in tokens[b0:b0 + TOKENS_PER_BLOCK]:
            shared = 0
            while shared < min(len(prev), len(tok)) and prev[shared] == tok[shared]:
                shared += 1
            _varint(shared, blk)
            _varint(len(tok) - shared, blk)
            blk += tok[shared:]
            _varint(len(post), blk)
            ids = postings[tok]
            _varint(len(ids), post)
            last = -1
            for i in ids:
                _varint(i - last - 1, post)
                last = i
            prev = tok
        blocks.append(bytes(blk))
    tokn = bytearray(struct.pack(">II", len(tokens), len(blocks)))
    at = 0
    for b in blocks:
        tokn += struct.pack(">I", at)
        at += len(b)
    for b in blocks:
        tokn += b
    meta = {**meta, "entries": len(es), "tokens": len(tokens), "streets": len(strt) // 8,
            "numbers": sum(len(e.numbers) for e in es)}
    sections = [(b"META", json.dumps(meta, ensure_ascii=False, separators=(",", ":")).encode("utf-8")),
                (b"KIND", bytes(kind)), (b"NAME", bytes(names)), (b"ENTR", bytes(entr)), (b"TOKN", bytes(tokn)),
                (b"POST", bytes(post)), (b"ELEV", bytes(elev)), (b"STRT", bytes(strt)), (b"NUMS", bytes(nums))]
    head = 8 + 2 + 2 + 12 * len(sections)
    out = bytearray(MAGIC + struct.pack(">HH", FORMAT, len(sections)))
    at = head
    for tag, data in sections:
        out += tag + struct.pack(">II", at, len(data))
        at += len(data)
    for _, data in sections:
        out += data
    path.write_bytes(bytes(out))
    return {tag.decode(): len(data) for tag, data in sections}


class Reader:
    """Reads an index file as the app does (SEARCH_INDEX.md): for the tests, and to try one."""

    def __init__(self, data: bytes):
        if data[:8] != MAGIC:
            raise ValueError("not a search index")
        version, count = struct.unpack_from(">HH", data, 8)
        if version != FORMAT:
            raise ValueError(f"format {version}")
        self.d = data
        self.s: dict[str, tuple[int, int]] = {}
        for i in range(count):
            tag = data[12 + 12 * i:16 + 12 * i].decode()
            self.s[tag] = struct.unpack_from(">II", data, 16 + 12 * i)
        self.meta = json.loads(self.section("META"))
        kind = self.section("KIND")
        n, at = _read_varint(kind, 0)
        self.kinds = []
        for _ in range(n):
            ln, at = _read_varint(kind, at)
            self.kinds.append(kind[at:at + ln].decode())
            at += ln
        self.entries = self.s["ENTR"][1] // 20
        t0 = self.s["TOKN"][0]
        self.tokens, self.blocks = struct.unpack_from(">II", data, t0)
        self.block_at = [t0 + 8 + 4 * self.blocks + struct.unpack_from(">I", data, t0 + 8 + 4 * i)[0] for i in range(self.blocks)]

    def section(self, tag: str) -> bytes:
        at, ln = self.s[tag]
        return self.d[at:at + ln]

    def entry(self, i: int) -> dict:
        name_at, kind, rank, flags, lat, lon, where = struct.unpack_from(">IHBBiiI", self.d, self.s["ENTR"][0] + 20 * i)
        names = self.s["NAME"][0] + name_at
        ln, at = _read_varint(self.d, names)
        return {"id": i, "raw": self.d[at:at + ln].decode(), "kind": self.kinds[kind], "rank": rank,
                "lat": lat / 1e6, "lon": lon / 1e6, "where": where - 1 if where else None,
                "ele": self._ele(i) if flags & 2 else None, "numbers": flags & 1 == 1}

    def _find(self, tag: str, size: int, i: int) -> int | None:
        """The place of entry [i]'s record in a section of records starting with the entry's number."""
        at, ln = self.s[tag]
        lo, hi = 0, ln // size
        while lo < hi:
            mid = (lo + hi) // 2
            if struct.unpack_from(">I", self.d, at + size * mid)[0] < i:
                lo = mid + 1
            else:
                hi = mid
        if lo < ln // size and struct.unpack_from(">I", self.d, at + size * lo)[0] == i:
            return at + size * lo
        return None

    def _ele(self, i: int) -> int | None:
        at = self._find("ELEV", 6, i)
        return struct.unpack_from(">h", self.d, at + 4)[0] if at is not None else None

    def numbers(self, i: int) -> list[tuple[str, float, float]]:
        at = self._find("STRT", 8, i)
        if at is None:
            return []
        e = self.entry(i)
        lat, lon = round(e["lat"] * 1e6), round(e["lon"] * 1e6)
        pos = self.s["NUMS"][0] + struct.unpack_from(">I", self.d, at + 4)[0]
        n, pos = _read_varint(self.d, pos)
        out = []
        for _ in range(n):
            ln, pos = _read_varint(self.d, pos)
            text = self.d[pos:pos + ln].decode()
            pos += ln
            dlat, pos = _read_varint(self.d, pos)
            dlon, pos = _read_varint(self.d, pos)
            lat += (dlat >> 1) ^ -(dlat & 1)
            lon += (dlon >> 1) ^ -(dlon & 1)
            out.append((text, lat / 1e6, lon / 1e6))
        return out

    def _block(self, b: int):
        """A block's words with where their entries are."""
        at = self.block_at[b]
        end = self.block_at[b + 1] if b + 1 < self.blocks else self.s["TOKN"][0] + self.s["TOKN"][1]
        prev = b""
        while at < end:
            shared, at = _read_varint(self.d, at)
            ln, at = _read_varint(self.d, at)
            tok = prev[:shared] + self.d[at:at + ln]
            at += ln
            post, at = _read_varint(self.d, at)
            yield tok, post
            prev = tok

    def _postings(self, post: int) -> list[int]:
        at = self.s["POST"][0] + post
        n, at = _read_varint(self.d, at)
        ids, last = [], -1
        for _ in range(n):
            d, at = _read_varint(self.d, at)
            last += d + 1
            ids.append(last)
        return ids

    def starting(self, prefix: str) -> set[int]:
        """The entries with a word starting with [prefix] (one normalized word)."""
        p = prefix.encode()
        lo, hi = 0, self.blocks  # the last block whose first word is before [p]
        while lo < hi:
            mid = (lo + hi) // 2
            first = next(self._block(mid))[0]
            if first < p:
                lo = mid + 1
            else:
                hi = mid
        out: set[int] = set()
        for b in range(max(0, lo - 1), self.blocks):
            for tok, post in self._block(b):
                if tok.startswith(p):
                    out.update(self._postings(post))
                elif tok > p:
                    return out
        return out

    def search(self, query: str, limit: int = 10) -> list[dict]:
        """Entries whose names or settlement have every word of [query]; numbers may be house numbers."""
        ws = words(query)
        if not ws:
            return []
        sets = [self.starting(w) for w in ws]
        cands = set().union(*sets)
        out = []
        for i in cands:
            e = None
            ok, house = True, None
            for w, ids in zip(ws, sets):
                if i in ids:
                    continue
                e = e or self.entry(i)
                if e["where"] is not None and e["where"] in ids:
                    continue
                if w.isdigit() and e["numbers"]:
                    house = next((n for n in self.numbers(i) if normalize(n[0]) == w), None)
                    if house:
                        continue
                ok = False
                break
            if ok:
                out.append((i, house))
        out.sort(key=lambda x: (x[1] is None, x[0]))
        res = []
        for i, house in out[:limit]:
            e = self.entry(i)
            e["where_name"] = self.entry(e["where"])["raw"].split("\r")[0] if e["where"] is not None else None
            e["house"] = house
            res.append(e)
        return res


def _read_varint(b: bytes, at: int) -> tuple[int, int]:
    n = shift = 0
    while True:
        c = b[at]
        at += 1
        n |= (c & 0x7F) << shift
        if c < 0x80:
            return n, at
        shift += 7


def build(x: Extract, out: Path, box, date: str) -> Path:
    """The index of the part of [x] in [box] (all of it when None) at [out]."""
    es = entries(x, box)
    write(es, out, {"date": date, "languages": x.languages,
                    **({"bbox": [round(v, 6) for v in box]} if box else {})})
    return out


def build_parts(pbf: Path, parts: list[tuple[Path, tuple[float, float, float, float]]], date: str) -> list[Path]:
    """The indexes of an extract's map parts ([parts]: each file and its box), the extract read once."""
    x = read(pbf)
    return [build(x, out, box, date) for out, box in parts]


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("pbf")
    p.add_argument("out")
    p.add_argument("--box", help="s,w,n,e")
    a = p.parse_args()
    t = time.time()
    x = read(Path(a.pbf))
    t1 = time.time()
    box = tuple(float(v) for v in a.box.split(",")) if a.box else None
    es = entries(x, box)
    t2 = time.time()
    sizes = write(es, Path(a.out), {"languages": x.languages})
    total = Path(a.out).stat().st_size
    print(f"{len(x.things)} things, {len(x.addresses)} addresses, languages {x.languages}; read in {t1 - t:.0f} s, "
          f"entries in {t2 - t1:.0f} s")
    print(f"{len(es)} entries, {sum(len(e.numbers) for e in es)} house numbers; {total} bytes:",
          ", ".join(f"{k} {v}" for k, v in sizes.items()))


if __name__ == "__main__":
    main()

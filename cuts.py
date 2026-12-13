#!/usr/bin/env python3
"""
The outlines of the regions MapAround cuts out of a bigger Geofabrik extract, for places Geofabrik
has no extract of their own: polys/<path>.poly. maps.py builds a region that has an outline here
from the extract one level up (central-america/cayman-islands from central-america), cut with
osmium. Today: the Caribbean islands that are only in Geofabrik's whole Central America (the
Cayman Islands, Turks and Caicos, the Lesser Antilles but Guadeloupe and Martinique, Aruba,
Curacao and Bonaire, Trinidad and Tobago, the British Virgin Islands), South Georgia and the
South Sandwich Islands, only in its whole South America, and the Kerguelen Islands and the
Amsterdam and Saint Paul Islands, only in its whole Australia and Oceania.

    python cuts.py ne_10m_admin_0_countries.shp index-v1.json

Inputs: Natural Earth's countries at 1:10m (public domain, naturalearthdata.com:
ne_10m_admin_0_countries.zip, unzipped) for where each place's land is, and Geofabrik's index of
extracts with their outlines (https://download.geofabrik.de/index-v1.json), so that an outline
stays inside its parent's and off the regions of regions.txt that already have the place's
neighbours. Each outline is the land and about 20 km of sea around it, split halfway where two
places are closer than that, simplified to about 500 m. Run it again only to change CUTS; the
outlines are kept in git. Needs shapely and pyshp.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
POLYS = HERE / "polys"

# Region path -> its land (new ones last: each outline is kept off those before it, so the order
# makes them): Natural Earth countries (ADM0_A3), (country, (west, south, east, north))
# for the parts of one in that box (the Netherlands' islands), or a box (west, south, east, north)
# for rocks Natural Earth hasn't got.
CUTS: dict[str, list] = {
    "central-america/anguilla": ["AIA"],
    "central-america/antigua-and-barbuda": ["ATG"],
    "central-america/aruba": ["ABW"],
    "central-america/barbados": ["BRB"],
    "central-america/bonaire": [("NLD", (-68.6, 11.8, -68.0, 12.5))],
    "central-america/british-virgin-islands": ["VGB"],
    "central-america/cayman-islands": ["CYM"],
    "central-america/curacao": ["CUW"],
    "central-america/dominica": ["DMA"],
    "central-america/grenada": ["GRD"],
    "central-america/montserrat": ["MSR"],
    "central-america/saba-and-sint-eustatius": [("NLD", (-63.4, 17.3, -62.8, 17.8))],
    "central-america/saint-barthelemy": ["BLM"],
    "central-america/saint-kitts-and-nevis": ["KNA"],
    "central-america/saint-lucia": ["LCA"],
    "central-america/saint-martin": ["MAF", "SXM"],  # one island, the French and the Dutch side
    "central-america/saint-vincent-and-the-grenadines": ["VCT"],
    "central-america/trinidad-and-tobago": ["TTO"],
    "central-america/turks-and-caicos-islands": ["TCA"],
    "south-america/south-georgia-and-the-south-sandwich-islands": [
        "SGS",
        (-42.1, -53.7, -41.75, -53.5),  # Shag Rocks and Black Rock, 250 km west of South Georgia
        (-34.75, -55.05, -34.6, -54.98),  # Clerke Rocks, off its east end
    ],
    "australia-oceania/kerguelen-islands": [
        ("ATF", (68.0, -50.3, 71.0, -48.3)),  # the French Southern Lands' part round Kerguelen
        (68.8, -50.1, 68.95, -49.95),  # the Boynes Islands, off its south end
    ],
    "australia-oceania/amsterdam-and-saint-paul-islands": [("ATF", (77.0, -39.2, 78.0, -37.4))],
}

SEA = 0.2  # degrees of sea around the land, about 20 km
SIMPLIFY = 0.005  # degrees, about 500 m


def read_poly(text: str) -> list[tuple[list[tuple[float, float]], list[list[tuple[float, float]]]]]:
    """A .poly file's polygons: (outer ring, holes), points as (lon, lat); a hole ("!n") belongs to the part before it."""
    out: list = []
    ring: list | None = None
    hole = False
    for s in [s.strip() for s in text.splitlines()][1:]:
        if not s:
            continue
        if s == "END":
            if ring is not None:
                if hole and out:
                    out[-1][1].append(ring)
                elif not hole:
                    out.append((ring, []))
            ring = None
            continue
        f = s.split()
        if ring is not None and len(f) >= 2:
            ring.append((float(f[0]), float(f[1])))
        else:
            ring, hole = [], s.startswith("!")
    return out


def write_poly(name: str, geometry) -> str:
    """[geometry] (a shapely Polygon or MultiPolygon) as a .poly file, as Geofabrik's."""
    polys = [geometry] if geometry.geom_type == "Polygon" else list(geometry.geoms)
    lines = [name]
    n = 0
    for p in polys:
        n += 1
        lines.append(str(n))
        lines += [f"   {x:.6f}   {y:.6f}" for x, y in p.exterior.coords]
        lines.append("END")
        for h in p.interiors:
            n += 1
            lines.append(f"!{n}")
            lines += [f"   {x:.6f}   {y:.6f}" for x, y in h.coords]
            lines.append("END")
    lines.append("END")
    return "\n".join(lines) + "\n"


def main(countries: str, index: str):
    import shapefile
    import shapely
    from shapely.geometry import MultiPoint, Polygon, box, shape
    from shapely.ops import unary_union

    import maps

    ne: dict[str, object] = {}
    for rec in shapefile.Reader(countries).iterShapeRecords():
        ne[rec.record.as_dict()["ADM0_A3"]] = shape(rec.shape.__geo_interface__).buffer(0)

    def land_of(spec) -> object:
        parts = []
        for s in spec:
            if isinstance(s, tuple) and len(s) == 4:
                parts.append(box(*s))
                continue
            code, within = (s, None) if isinstance(s, str) else s
            g = ne[code]
            parts.append(g if within is None else g.intersection(box(*within)))
        return unary_union(parts)

    # Geofabrik's outlines by their path (the folder of the .poly: africa/algeria/algeria.poly).
    outlines = {}
    for f in json.load(open(index, encoding="utf-8"))["features"]:
        poly = f["properties"].get("urls", {}).get("poly", "")
        if poly and f.get("geometry"):
            outlines[poly.replace(maps.GEOFABRIK, "").rsplit("/", 1)[0]] = shape(f["geometry"]).buffer(0)
    listed = [r for r in maps.read_regions(HERE / "regions.txt") if r not in CUTS]
    others = unary_union([outlines[r] for r in listed if r in outlines])

    lands = {path: land_of(spec) for path, spec in CUTS.items()}
    # Halfway between places: the Voronoi cells of points along each one's coast, joined per place.
    seen: dict[tuple[float, float], str] = {}  # each point once (rings end where they start)
    for path, g in lands.items():
        for c in shapely.get_coordinates(shapely.segmentize(g.boundary, 0.01)):
            seen.setdefault((round(float(c[0]), 7), round(float(c[1]), 7)), path)
    points = list(seen)
    owners = [seen[p] for p in points]
    every = box(*unary_union(list(lands.values())).buffer(SEA + 1).bounds)  # past every place's sea
    cells = shapely.voronoi_polygons(MultiPoint(points), extend_to=every, ordered=True)
    by_owner: dict[str, list] = {}
    for owner, cell in zip(owners, cells.geoms):
        by_owner.setdefault(owner, []).append(cell)

    POLYS.mkdir(exist_ok=True)
    done = []  # the outlines written so far: simplifying can make the next one reach into them
    for path, g in lands.items():
        parent = outlines[path.rsplit("/", 1)[0]]
        cell = unary_union(by_owner[path])
        area = g.buffer(SEA).intersection(cell).intersection(parent).difference(others)
        # The land itself always, even where a neighbour's outline reaches it.
        area = unary_union([area, g.buffer(0.01).intersection(cell).intersection(parent)])
        area = area.simplify(SIMPLIFY, preserve_topology=True).buffer(0)
        area = area.difference(unary_union(done).difference(g.buffer(0.005))) if done else area
        area = unary_union([p for p in getattr(area, "geoms", [area]) if isinstance(p, Polygon) and p.area > 1e-5])
        done.append(area)
        lost = g.difference(area).area / max(g.area, 1e-12)
        out = POLYS / f"{path}.poly"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(write_poly(path.rsplit("/", 1)[-1], area), encoding="utf-8", newline="\n")
        b = area.bounds
        print(f"{path}: {len(getattr(area, 'geoms', [area]))} part(s), lat {b[1]:.2f}..{b[3]:.2f} lon {b[0]:.2f}..{b[2]:.2f}, "
              f"land {g.area * 111 * 111:.0f} km², outside {lost:.2%}")


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    main(sys.argv[1], sys.argv[2])

# MapAround maps

Offline maps for [MapAround](https://github.com/adam2314/maparound), the offline map app for
hiking and off-road trips. OpenStreetMap data written as mapsforge `.map` files, rebuilt every
month on GitHub Actions and published as GitHub releases. The app's **Download maps** list reads
them from here.

They're like the maps from download.mapsforge.org (same regions, same file names), plus the
data MapAround's Topo style draws for the outdoors that those maps leave out:

- **Marked hiking trails**, from the `route=hiking|foot` relations: each path once per waymark
  colour (`trail=hiking`, `trail_colour`, `trail_offset`, `trail_n`, the route's `name` and `ref`,
  and on a dirt road `trail_track=any|high|4x4|minor`, so the style colours the road's edges),
  the way the app makes them from its own "Marked trails" download, so the app doesn't need that
  download for these maps.
- **Public transport**, from the `route=train|subway|light_rail|monorail|tram|ferry|bus|trolleybus|share_taxi`
  relations, for the app's Public transport layer:
  - **Lines:** copies of the ways a line runs along, tagged `pt` (train, subway, light_rail,
    tram, ferry, bus), `pt_colour` (`#rrggbb`), `pt_ref` (the line numbers, `;`-separated) and
    `pt_ids`. The rail-like lines get one copy per colour, side by side (`pt_offset`, at most 4).
    The buses share one copy, since a main street has dozens.
  - **Stops:** points tagged `pt_stop` (the most important mode that stops there), `pt_name`,
    `pt_code` (the stop's number), `pt_ref` and `pt_ids`.
  - **Line details:** `pt_ids` are the lines' places, in base 36, in a side file next to the map
    (`<map name>.transit.json`). It holds each line's number, name, colour, operator, network,
    its routes (OpenStreetMap relation, from, to) and its extent (its stops and its ways'
    ends). A route_master's routes are one line; without one, the routes with the same mode,
    number and network are.
  - **Old apps:** the copies and stops have only `pt*` keys, so a style that doesn't know them
    draws nothing new.
- **Lanes and signposts**, for the app's navigation: `turn:lanes` (and `:forward`,
  `:backward`), `destination` (and `:forward`, `:backward`), `destination:ref` and `junction:ref`
  on the roads, and a motorway exit's number (its junction node's `ref`) as `junction:ref`. All as
  text: the map writer would drop a value it reads as a number, so such a value has a `;` after it
  (`destination:ref=1;`), which the app leaves out.
- **A search index** next to each map (`<map name>.search`): its named places, POIs, streets,
  areas and trails in the region's languages, and its streets' house numbers, for offline search
  of the whole region, with addresses ("Herzl 12 Haifa"). The format: [SEARCH_INDEX.md](SEARCH_INDEX.md).
- **Cliffs, arêtes, ridges, earth banks**, bare rock, sand, shingle, glaciers, saddles, rocks,
  waterfalls.
- **Paths and tracks**: `sac_scale` (hiking … difficult_alpine_hiking), `trail_visibility`,
  `mtb:scale` and `mtb:scale:uphill`, `surface`, `smoothness`, `4wd_only`, `ford`, and more `access`,
  `motor_vehicle`, `foot` and `bicycle` values; via ferratas.
- **Outdoor places**: wilderness huts, water points, wells and taps, cairns, guideposts, isolated
  dwellings and farms, archaeological sites, wayside crosses and shrines, gates, stiles and
  cattle grids. Springs from zoom 14 (mapsforge: 17).
- **Wikipedia links**: `wikipedia` and `wikidata` on the places and areas the map keeps anyway
  (peaks, castles, lakes, villages…), as text, so the app can open a tapped place's article.
- **Country borders.** OpenStreetMap keeps a border's `admin_level=2` on its
  relation, and more and more of its lines carry only `boundary=administrative` (all of Israel's
  and Palestine's now); the map writer reads the lines' own tags. Each line of a country's border
  that doesn't say so gets a copy that does, and the lines of disputed borders only (lines of
  control, the extent of a claim) get `disputed=yes`, which the app's styles dash.

The full list is [tag-mapping.xml](tag-mapping.xml) (mapsforge's, with the additions at the end).
Tags pass through mapsforge-creator's tag transform first ([tag-transform.xml](tag-transform.xml)),
as for the mapsforge.org maps, except that `smoothness`, `wikipedia` and `wikidata` are kept. Any app that reads mapsforge
maps can use them; the extra data shows with a style that draws it.

## How they're built

[maps.py](maps.py), for each region in [regions.txt](regions.txt):

1. Downloads the region's OpenStreetMap extract (`.osm.pbf`) and outline (`.poly`) from
   [Geofabrik](https://download.geofabrik.de), from the region's folder there
   (`asia/israel-and-palestine/israel-and-palestine-latest.osm.pbf`, their layout since November
   2026). The "latest" extract leads to the dated file it is today
   (`israel-and-palestine-261217.osm.pbf`): that one is downloaded, with its own checksum, so the
   two match also when Geofabrik replaces the latest one meanwhile. A busy server is given time
   (what it asks for, else 30 s doubling to 5 min, six tries); a missing file fails at once. A region with an outline of its own
   in [polys/](polys) is cut out of the extract one level up instead, with
   [osmium](https://osmcode.org/osmium-tool/): the Caribbean islands out of Central America, South
   Georgia and the South Sandwich Islands out of South America, the Kerguelen Islands and the
   Amsterdam and Saint Paul Islands out of Australia and Oceania (below).
2. Makes the trail lines and the public transport lines and stops from the route relations, and
   the country border lines from the border relations (pyosmium). The lines' details go in the
   side file. Then it makes the land and sea for the map's
   area from the [land polygons](https://osmdata.openstreetmap.de/data/land-polygons.html)
   (`natural=nosea` / `natural=sea`, as mapsforge-creator does), into a small extra `.pbf`.
3. Runs [Osmosis](https://github.com/openstreetmap/osmosis) with the
   [mapsforge map writer](https://github.com/mapsforge/mapsforge/blob/master/docs/Getting-Started-Map-Writer.md):
   both files merged, the tag transform and the tag mapping, names in en, nl, fr, de, it, es (as the
   mapsforge.org maps), `tag-values=true` (map format v5). Extracts up to 600 MB are written in
   memory, bigger ones via disk.

Regions that cross the antimeridian become two maps (`…-1`, `…-2`), as on mapsforge.org.

The regions are mapsforge's list (from
[mapsforge-creator](https://github.com/mapsforge/mapsforge-creator/tree/master/regions)), plus
Poland's provinces and England's counties, which mapsforge offers only whole, Bermuda and the
Falklands, and the Caribbean islands that Geofabrik has no extract of: they're only in its whole
Central America (800 MB), so neither mapsforge.org nor Geofabrik's countries had a map of them.
They're cut out of it, all in one job that downloads it once: the Cayman Islands, Turks and
Caicos, the British Virgin Islands, Anguilla, Saint Martin, Saint Barthélemy, Saba and Sint
Eustatius, Saint Kitts and Nevis, Antigua and Barbuda, Montserrat, Dominica, Saint Lucia, Saint
Vincent and the Grenadines, Grenada, Barbados, Trinidad and Tobago, Aruba, Curaçao and Bonaire.
South Georgia and the South Sandwich Islands are cut out of the whole of South America the same
way; that extract is 4 GB, over the limit for a map, but only the islands' few MB are built, so a
cut isn't held to it (the job downloads and cuts the extract, alone). So are the Kerguelen
Islands and the Amsterdam and Saint Paul Islands, out of the whole of Australia and Oceania
(1.6 GB), in one job.
Their outlines ([polys/](polys)) are each place's land, from
[Natural Earth](https://www.naturalearthdata.com)'s countries, with about 20 km of sea round it,
split halfway between close neighbours and kept off the regions next to them; [cuts.py](cuts.py)
makes them (run it again only to change the list).

## Releases

[.github/workflows/maps.yml](.github/workflows/maps.yml) runs on the 16th of each month on
GitHub's free machines (4 CPUs, 16 GB of memory, up to 6 hours a job, 20 jobs at a time):

- **plan**: the size of each region's extract (Geofabrik), how long each took when last built
  (the records in last month's release and this month's), and the regions shared out over jobs of
  up to 800 MB of OpenStreetMap data and 200 minutes of building each, longest first: a region
  that took long (Ireland: almost 6 hours for 400 MB, with its coast) gets a job of its own, and
  doesn't take others down with it. A region not built before goes by its size (about 6.5 minutes
  a 100 MB).
- **build** (one job per batch): builds its regions and uploads each map to that month's release,
  **`maps-YYYY-MM`** (GitHub allows files up to 2 GiB each), with a record of it
  (`<region>.json`: file, size, checksum, date, area, and the minutes it took, each step's too:
  `data`, `osm`, `search`, `extra`, `write`). A region that fails doesn't stop the others. The
  job keeps to 352 minutes from its start (GitHub stops it at 360): a region that wouldn't finish
  in what's left (by the job's pace, or how long it took last time) isn't started, though a job's
  first region always is, and a region still being built then is stopped, so the job ends in time
  and reports what it built.
  A region that fails or isn't built gets **`<region>.error.json`** in the release instead (the
  error, the minutes, the job, the run), and the job says why in its annotations and summary:
  anyone can read those, unlike the job's log, which needs the repository's admin. (A later build
  of the region doesn't remove its error file; the catalog doesn't read them.)
- **catalog**: writes **`catalog.json`** to the **`maps-latest`** release
  (`https://github.com/adam2314/my-pipeline/releases/download/maps-latest/catalog.json`) and to the
  **`catalog`** branch (`https://raw.githubusercontent.com/adam2314/my-pipeline/catalog/catalog.json`,
  which browsers may read from other sites, unlike release downloads: the web app). A map whose
  job died after uploading it is still listed, from its record in the release (when its file
  there is the size the record says). A region whose build failed keeps last month's map. Then it deletes map releases that neither this catalog
  nor the previous one points to, so downloads in progress can finish.

Run it by hand from the Actions tab (**Maps → Run workflow**): **Regions to build** takes paths
from regions.txt (e.g. `europe/malta asia/israel-and-palestine`), **Biggest extract** the size
limit. A partial run changes only those regions in the catalog; regions never built are listed as
unavailable.

### Too big for the free machines: needs funding

Extracts over 1,500 MB aren't built; the catalog lists them as `needs-funding`, and the app shows
"Not available: too big for the free build machines, needs funding". In November 2026 these were
the whole-country files of France, Germany, Italy, Great Britain, England, Poland, the Alps, Japan,
India, China, Indonesia, Brazil and the four US groupings. All of them can be downloaded as smaller
regions (states, provinces, counties), and meanwhile the app offers mapsforge.org's whole-country
file instead (see below).

Building them needs a machine with more memory and disk than GitHub's free ones (a self-hosted
runner, or a rented server, with `--max-mb` raised). The first full run will also show how long
the biggest regions take and whether they fit; if some fail, lower `--max-mb` (they're then listed
as needing funding) or `--ram-mb` (written via disk instead).

### catalog.json

```json
{
 "version": 1,
 "generated": "2026-11-16T09:12:00Z",
 "attribution": "Map data (c) OpenStreetMap contributors, ODbL (openstreetmap.org/copyright)",
 "maps": [
  {"region": "europe/austria", "path": "europe/austria",
   "url": "https://github.com/adam2314/my-pipeline/releases/download/maps-2026-11/europe__austria.map",
   "size": 754974720, "sha256": "…", "date": "2026-11-12T21:23:05Z", "bbox": [46.27, 9.43, 49.12, 17.26]},
  {"region": "europe/germany", "path": "europe/germany", "status": "needs-funding", "osmBytes": 4881422107},
  {"region": "europe/malta", "path": "europe/malta", "status": "unavailable"}
 ]
}
```

- `path`: where the map sits in the list (folders by `/`); the file name is the path with `__`
  for `/` (`europe__austria.map`), as the app stores downloaded maps.
- `date`: when its OpenStreetMap data is from. The app offers **Update** when it's newer than the
  downloaded file; maps from mapsforge.org have the same file names, so they're offered an update to
  these.
- `bbox`: south, west, north, east.
- `transit`: the map's public transport side file (`url`, `size`, `sha256`), when it has lines.
- `search`: the map's search index (`url`, `size`, `sha256`, `format`; [SEARCH_INDEX.md](SEARCH_INDEX.md)).
- No `url`: not available, with `status` `needs-funding` or `unavailable` (not built yet, or its
  build failed and there's no earlier one).

## What the app relies on

These are shared with [MapAround](https://github.com/adam2314/maparound); change them together:

- The catalog's address and format (the app's `MapAroundCatalog`).
- `MapAround maps` in each map file's comment (the app's `MapAroundMaps.MARKER`): with it, the
  app's ⋮ menu says "Marked trails: in this map", and the online trail overlay isn't drawn over it.
- The trail lines' tags, made like the app's `TrailTags` (colour from `osmc:symbol` or `colour`, up
  to 4 colours side by side, the most important route's name and ref, the dirt road from
  `TrailTrack.of`).
- **Paths and file names as on mapsforge.org.** In the transition the app merges mapsforge.org's
  list into this one (`MapAroundCatalog.merge`): a region without a `url` here (`needs-funding` or
  `unavailable`) is offered with mapsforge.org's file of the same path, labelled as a basic map
  without marked trails, and regions only mapsforge.org has are listed the same way. A switch in
  the app shows the whole mapsforge.org list instead. An installed mapsforge.org map (no `MapAround
  maps` comment) is offered this one as an update.
- The number after `MapAround maps` (2: public transport lines and stops; 3: lanes and
  signposts), the `pt*` tags and the `.transit.json` side file's format, for the app's Public
  transport layer.
- The lane and signpost keys, and the `;` after a number-like value, for the app's navigation.
- The `.search` index's format ([SEARCH_INDEX.md](SEARCH_INDEX.md)) and its words (the app
  normalizes a query the same way), for the app's offline search.

## Building a region on your computer

Python 3.10+ with `pip install osmium shapely pyshp`, and Java 17+:

```bash
python maps.py setup --tools build/tools     # Osmosis and the map writer
python maps.py land --land build/land        # the land polygons (~1 GB)
python maps.py region europe/malta --tools build/tools --land build/land --work build/work --out build/maps
```

Then copy `build/maps/europe__malta.map` to the phone and import it in MapAround (Offline →
folder button).

Tests: `python -m unittest` (the parts that don't need Osmosis).

A region's search index alone, from an extract: `python search_index.py extract.osm.pbf out.search [--box s,w,n,e]`.

## Weather

[weather.py](weather.py) makes the weather layers of MapAround's web map from **NOAA's GFS**
forecast model (public domain): every 6 hours ([weather.yml](.github/workflows/weather.yml), about
4 h 40 after each model run), the next 48 hours, every 3, as small pictures of the whole world at
0.5° (720 × 361, from 180°W and 90°N), each colour channel one field scaled to 0-255:

| File | Red | Green | Blue |
|---|---|---|---|
| `wt_fNNN.png` | wind east, −40…40 m/s | wind north, −40…40 m/s | temperature at 2 m, −50…50 °C |
| `cp_fNNN.png` | cloud cover, 0…100 % | rain and snow, √(0…20 mm/h) | pressure at sea level, 950…1050 hPa |

`manifest.json` says which model run, each step's time and files, the grid and the ranges. They're
on the `weather` branch (one commit, replaced each time), which browsers can read from
`https://raw.githubusercontent.com/adam2314/my-pipeline/weather/` (release downloads don't let
other sites read them). About 10 MB a run. The fields come from NOMADS's "grib filter" (only those
fields, on the 0.5° grid) and are read with ecCodes.

    pip install "eccodes>=2.38" numpy pillow
    python weather.py --out weather --hours 6

## Israel's buses

OpenStreetMap, which the maps take their lines from, has only part of Israel's buses (about 570
lines in December 2026, of about 3,100). [transit_il.py](transit_il.py) takes them all from the
**Ministry of Transport's GTFS feed** (the National Public Transport Authority, made each night at
`https://gtfs.mot.gov.il/gtfsfiles/`) every night ([transit.yml](.github/workflows/transit.yml)):
the buses and share taxis running in the next 14 days, as `israel.transit.json.gz` (about 3.5 MB)
with a `manifest.json`, on the `transit` branch (one commit, replaced each time), which the app
and browsers read from `https://raw.githubusercontent.com/adam2314/my-pipeline/transit/`. In
Israel the app prefers it to the maps' buses; trains and light rail stay from the maps.

The lines run along the streets as the feed's shapes do. Lines on the same street share its points
exactly (the Ministry draws them all on one road network), so the streets are cut into ways where
the routes along them change, each way once with the routes along it, as the maps' copies of
OpenStreetMap ways. Each route (a line's direction or alternative) says on which of the 14 days it
runs, for a day's map. The format is at the top of transit_il.py. It reads the Ministry's new form of
the feed too (Gtfs_10_days.zip for now, which will take the main file's name): without the
Ministry's line numbers, a line's routes are those of an operator's number whose ends meet. About
a minute, the standard library only:

    python transit_il.py --out transit [--feed israel-public-transportation.zip]

## Licences

- The maps: data © OpenStreetMap contributors, [ODbL](https://www.openstreetmap.org/copyright); the
  maps are a derived database under the same licence, so credit OpenStreetMap wherever they're
  shown. The land polygons are from OpenStreetMap too (osmdata.openstreetmap.de, ODbL).
- [tag-mapping.xml](tag-mapping.xml) and [tag-transform.xml](tag-transform.xml) are based on
  mapsforge's and mapsforge-creator's (LGPL-3.0).
- The build runs Osmosis (public domain; its libraries have their own licences) and the mapsforge
  map writer (LGPL-3.0); they aren't part of this repository.
- The weather: NOAA's GFS, public domain (a work of the US government); credit NOAA where shown.
- Israel's buses: the Ministry of Transport's GTFS feed (National Public Transport Authority),
  free to use and pass on (data.gov.il: open for free use, no permission needed; Israel's
  Copyright Act, section 5, gives no copyright in facts or data); credit the Ministry where shown.
- The rest of this repository: GPL-3.0 ([LICENSE](LICENSE)), like MapAround.

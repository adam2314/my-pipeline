# The search index (`.search`), format 1

Next to each map, `<map name>.search` (`asia__israel-and-palestine.search`) lists the map's named
places, POIs, streets, areas and trails, and its streets' house numbers, for MapAround's offline
search. [search_index.py](search_index.py) writes it from the region's OpenStreetMap extract,
and its `Reader` class reads it as the app does. The catalog gives its address next to the map's
(`search`: `url`, `size`, `sha256`, `format`). An app that doesn't know a `format` leaves the
file alone.

Israel and Palestine (December 2026): 148,840 entries, 88,498 words, 13,530 streets with 164,767
house numbers. The file is 12.2 MB (6.1 MB gzipped), next to a 101 MB map. Building it takes
about 25 s.

## What's in it

- **Entries:** every named thing (`name`) with a key from this list. Its kind is the first key
  it has from the list:

  `place`, `natural`, `tourism`, `historic`, `aeroway`, `railway`, `amenity`, `shop`, `leisure`,
  `waterway`, `healthcare`, `office`, `craft`, `man_made`, `mountain_pass`, `highway`, `route`,
  `boundary`, `landuse`, `building`

  Some things are left out:
  - street furniture: traffic signals, crossings, platforms and the like;
  - routes other than hiking, foot, bicycle, horse, ski and canoe routes;
  - boundaries other than administrative ones, national parks and protected areas.

- **Joined and deduplicated:**
  - A street's, river's or trail's pieces are one entry: same name and key, end to end or within
    150 m. Its point is the middle of its longest piece.
  - The same name (as words, so "Tel-Aviv" is "Tel Aviv") and the same kind close together are
    one entry:
    - a settlement and its boundary, within 10 km;
    - an interchange's exits, within 2 km;
    - anything else within 150 m: a shop's node and its building, a bus stop's two sides.
- **Point:**
  - a node: where it is;
  - an area: the middle of up to 8 of its points;
  - a relation: its label or admin_centre node, else the middle of its outer ways' points (a
    route: one of its ways).
- **Settlement** (`where`): the city, town, village, hamlet or isolated dwelling a thing is in.
  - If it has `addr:city`, the settlement of that name nearest it (within 30 km).
  - Otherwise the nearest one by its reach: distance divided by 8 km for a city, 4 km for a town,
    1.5 km for a village, 800 m for a hamlet, 300 m for a dwelling. It must come under 1.5.
  - Settlements themselves have none.
- **Names:** the names are stored as a mapsforge map stores them, `local\ren\bEnglish\rar\b…`, so
  the app's `display(raw, lang)` and `variants(raw)` read them as they are. The parts:
  - the local name (`name`);
  - `name:xx` for the map's languages (en, nl, fr, de, it, es) and for any language that 5% of the
    region's named things have (Israel: he, en, ar, ru). A name the same as the local one is left
    out.
  - last, other names (`alt_name`, `short_name`, `old_name`, `official_name`), `;`-separated,
    under the "language" `~`. They are found, but not shown.
- **House numbers:** the nodes and buildings with `addr:housenumber` and `addr:street` (or
  `addr:place`), under their street:
  - The street has the same name in the same settlement (`addr:city`, else the nearest), within
    5 km. Failing that, it is the nearest street of that name within 1.5 km.
  - An `addr:place` goes under the settlement of that name.
  - Otherwise the numbers get a street entry of their own (`highway=residential`, at their median
    point).
  - `12;14` is two numbers. The numbers are in order, with the same number kept once.
- **Importance** (0–255):
  - settlements by size and population; then roads by class, sights, nature;
  - shops, offices and stops last;
  - +10 with `wikidata` or `wikipedia`.
  
  Entries are in order of importance, most important first, so lower entry numbers matter more
  and a word's entry list comes best first.

## Words

The words of a name, and of a query, are made by these steps:

1. lower case;
2. Unicode NFD;
3. combining marks (category M*) left out: accents, Hebrew points, Arabic vowels and hamza;
4. apostrophes, quotes, geresh and gershayim (`' " ` ´ ’ ‘ ʼ ׳ ״`) and the Arabic tatweel (ـ)
   left out: `צה"ל` is `צהל`;
5. final letters as the others: `ך ם ן ף ץ ς` as `כ מ נ פ צ σ`;
6. anything but a letter (L*) or a decimal digit (Nd) separates words.

An entry's words are those of all its names (each part after its `\b`).

## The file

Big-endian. Varints are unsigned LEB128: 7 bits a byte, low bits first, high bit set on all but
the last byte. Zigzag: `(n << 1) ^ (n >> 63)`.

```
magic        8 bytes  "MASEARCH"
format       u16      1
sections     u16      count
per section: tag 4 ASCII bytes, offset u32 (from the file's start), length u32
```

Sections, in this order (a reader finds them by tag and skips tags it doesn't know):

| Tag    | What                                                                                               |
|--------|----------------------------------------------------------------------------------------------------|
| `META` | UTF-8 JSON: `date` (the OSM data's), `languages`, `bbox` (s, w, n, e), `entries`, `tokens`, `streets`, `numbers` |
| `KIND` | varint count, then each kind: varint length, UTF-8 `key=value` (`place=city`)                      |
| `NAME` | the names: each a varint length and its UTF-8 bytes; entries point at them (the same names once)   |
| `ENTR` | entries, 20 bytes each (below); an entry's number is its place here                                |
| `TOKN` | the words, sorted, in blocks (below)                                                               |
| `POST` | each word's entries (below)                                                                        |
| `ELEV` | heights: (entry u32, metres i16), 6 bytes each, by entry                                           |
| `STRT` | streets with house numbers: (entry u32, offset in `NUMS` u32), 8 bytes each, by entry              |
| `NUMS` | house numbers (below)                                                                              |

**Entry** (20 bytes):

| Bytes | What                                                                                                  |
|-------|-------------------------------------------------------------------------------------------------------|
| u32   | its names' offset in `NAME`                                                                           |
| u16   | its kind (in `KIND`)                                                                                  |
| u8    | importance                                                                                            |
| u8    | flags: 1 has house numbers (in `STRT`), 2 has a height (in `ELEV`)                                     |
| i32   | latitude × 1,000,000                                                                                  |
| i32   | longitude × 1,000,000                                                                                 |
| u32   | its settlement's entry + 1; 0: none                                                                   |

**Words** (`TOKN`): `u32` word count, `u32` block count, then a `u32` per block: where it starts,
counted from the end of this table. Then the blocks, each of 32 words (the last may have fewer).
Each word in a block is:

- varint: how many bytes it shares with the word before it (0 for a block's first);
- varint: the length of the rest;
- the rest's bytes;
- varint: its entry list's offset in `POST`.

Words are sorted by their UTF-8 bytes. To find the words starting with a prefix:

1. Binary-search the blocks by their first word for the last block whose first word is before the
   prefix.
2. Read on from there while words start with the prefix (it may run over several blocks).

**Entry lists** (`POST`): varint count, then the entries in rising order, each as varint (entry −
the one before − 1), the first counted from −1.

**House numbers** (`NUMS`, at the offset `STRT` gives): varint count, then each number:

- varint length;
- UTF-8 text (`12`, `12א`, `3-5`);
- zigzag varint latitude and longitude (× 1,000,000), each from the one before. The first is
  counted from the street's own point.

## Searching it (what the app's step 6 does)

1. Each query word gives the entries with a word starting with it.
2. An entry matches when every query word is one of these:
   - in its own words;
   - in its settlement's words ("Herzl Haifa");
   - a house number of its street ("Herzl 12 Haifa": the result is that house's point).
3. Lower entry numbers are more important. The app ranks by its own text score, then that
   importance, then distance.

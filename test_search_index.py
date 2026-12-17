"""Tests for search_index.py: python -m unittest"""

import importlib.util
import tempfile
import unittest
from pathlib import Path

import search_index as si

HAS_OSMIUM = importlib.util.find_spec("osmium") is not None


class Words(unittest.TestCase):
    def test_normalized_as_the_app_does(self):
        for raw, want in [
            ("Tel-Aviv", "tel aviv"),
            ("תל־אביב–יפו", "תל אביב יפו"),  # maqaf and dash between words
            ('צה"ל', "צהל"), ("צה״ל", "צהל"), ("ג'בל", "גבל"),  # quotes and gershayim left out
            ("בְּרֵאשִׁית", "בראשית"),  # points
            ("ירושלים", "ירושלימ"), ("ציון", "ציונ"), ("ארץ", "ארצ"), ("סוף", "סופ"), ("מלך", "מלכ"),  # final letters
            ("القُدس", "القدس"), ("أريحا", "اريحا"), ("نـابلس", "نابلس"),  # vowels, hamza, tatweel
            ("São Paulo", "sao paulo"), ("Ḥaifa", "haifa"), ("Ελλάς", "ελλασ"), ("ΟΔΟΣ", "οδοσ"),
            ("St. John's  Wood", "st johns wood"), ("12א", "12א"), ("Karl-Marx-Straße", "karl marx straße"),
            ("  ", ""), ("İstanbul", "istanbul"),
        ]:
            self.assertEqual(want, si.normalize(raw), raw)

    def test_kinds_worth_finding(self):
        self.assertEqual(("place", "city"), si.kind_of({"place": "city", "boundary": "administrative"}))
        self.assertEqual(("highway", "bus_stop"), si.kind_of({"highway": "bus_stop", "public_transport": "platform"}))
        self.assertIsNone(si.kind_of({"highway": "traffic_signals"}))
        self.assertIsNone(si.kind_of({"route": "bus"}))
        self.assertIsNone(si.kind_of({"boundary": "postal_code"}))
        self.assertIsNone(si.kind_of({"name": "Something"}))
        self.assertEqual(("route", "hiking"), si.kind_of({"route": "hiking"}))

    def test_more_people_more_important(self):
        city = si.importance("place", "city", {"population": "900,000"})
        self.assertGreater(city, si.importance("place", "city", {}))
        self.assertGreater(si.importance("place", "town", {}), si.importance("place", "village", {}))
        self.assertGreater(si.importance("highway", "primary", {}), si.importance("highway", "bus_stop", {}))
        self.assertLessEqual(si.importance("place", "country", {"population": "1000000000", "wikidata": "Q1"}), 255)

    def test_names_as_a_map_stores_them(self):
        t = si.Thing("place", "city", "חיפה", {"en": "Haifa", "he": "חיפה", "ar": "حيفا", si.ALT: "Hefa;HAIFA;Haifa City"}, 180)
        self.assertEqual("חיפה\ren\bHaifa\rar\bحيفا\r~\bHefa;Haifa City", si.raw_name(t, ["he", "en", "ar"]))


def entry(name, key="place", value="village", rank=100, at=(32.0, 35.0), **kw):
    return si.Entry(key, value, name, rank, at, kw.pop("ele", None), **kw)


class File(unittest.TestCase):
    def written(self, es):
        path = Path(tempfile.mkdtemp()) / "x.search"
        si.write(es, path, {"date": "2026-12-01", "languages": ["en"]})
        return si.Reader(path.read_bytes())

    def test_read_back(self):
        es = [
            entry("Haifa", "place", "city", 200, (32.8191, 34.9984)),
            entry("Herzl\ren\bHerzl Street", "highway", "tertiary", 65, (32.8098, 34.9987), where=0,
                  numbers=[("2", (32.8101, 34.9990)), ("12", (32.8123, 34.9965)), ("12א", (32.8124, 34.9966))]),
            entry("Carmel", "natural", "peak", 80, (32.7, 35.0), ele=546),
            entry("Deep", "natural", "valley", 70, (31.0, 35.4), ele=-400),
        ]
        r = self.written(es)
        self.assertEqual(4, r.meta["entries"])
        self.assertEqual("2026-12-01", r.meta["date"])
        e = r.entry(1)
        self.assertEqual(("Herzl\ren\bHerzl Street", "highway=tertiary", 65, 32.8098, 34.9987, 0, None, True),
                         (e["raw"], e["kind"], e["rank"], e["lat"], e["lon"], e["where"], e["ele"], e["numbers"]))
        self.assertEqual([("2", 32.8101, 34.999), ("12", 32.8123, 34.9965), ("12א", 32.8124, 34.9966)], r.numbers(1))
        self.assertEqual([], r.numbers(0))
        self.assertEqual((546, -400, None), (r.entry(2)["ele"], r.entry(3)["ele"], r.entry(0)["ele"]))
        self.assertIsNone(r.entry(0)["where"])

    def test_words_found_by_their_start_across_blocks(self):
        # More words than a block holds, and words that share their start.
        names = [f"word{i:03d}" for i in range(100)] + ["alpha beta", "alphabet", "בית הכרם", "Bet"]
        r = self.written([entry(n, rank=255 - i % 200) for i, n in enumerate(names)])
        self.assertEqual(104, r.meta["entries"])
        self.assertGreater(r.blocks, 3)
        self.assertEqual({100, 101}, r.starting("alpha"))
        self.assertEqual({101}, r.starting("alphab"))
        self.assertEqual({100}, r.starting("beta"))
        self.assertEqual({100, 103}, r.starting("bet"))
        self.assertEqual({102}, r.starting("בית"))
        self.assertEqual({57}, r.starting("word057"))
        self.assertEqual(set(range(100)), r.starting("word"))
        self.assertEqual(set(range(10)), r.starting("word00"))
        self.assertEqual(set(), r.starting("zzz"))
        self.assertEqual(set(), r.starting("a1"))
        self.assertEqual(set(range(104)), r.starting(""))

    def test_an_address_by_street_number_and_town(self):
        es = [
            entry("Haifa", "place", "city", 200, (32.8191, 34.9984)),
            entry("Tira", "place", "town", 150, (32.2342, 34.9502)),
            entry("Herzl", "highway", "tertiary", 65, (32.8098, 34.9987), where=0, numbers=[("12", (32.8123, 34.9965))]),
            entry("Herzl", "highway", "residential", 55, (32.2300, 34.9500), where=1, numbers=[("3", (32.2301, 34.9501))]),
        ]
        r = self.written(es)
        found = r.search("herzl 12 haifa")
        self.assertEqual([2], [e["id"] for e in found])
        self.assertEqual(("12", 32.8123, 34.9965), found[0]["house"])
        self.assertEqual([2, 3], [e["id"] for e in r.search("herzl")])
        self.assertEqual([3], [e["id"] for e in r.search("herzl tira")])
        self.assertEqual([], r.search("herzl 99 haifa"))

    def test_not_an_index(self):
        with self.assertRaises(ValueError):
            si.Reader(b"mapsforge binary OSM" + bytes(20))


@unittest.skipUnless(HAS_OSMIUM, "needs pip install osmium")
class FromAnExtract(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import osmium
        from osmium.osm import Location
        from osmium.osm.mutable import Node, Relation, Way

        cls.dir = Path(tempfile.mkdtemp())
        path = cls.dir / "x.osm.pbf"
        w = osmium.SimpleWriter(str(path))
        nodes, ways, rels = [], [], []

        def node(i, lat, lon, **tags):
            nodes.append(Node(id=i, location=Location(lon, lat), tags=tags, version=1))

        try:
            # Haifa (a city) and, 20 km east, a village; their streets called Herzl.
            node(1, 32.8191, 34.9984, place="city", name="חיפה", **{"name:en": "Haifa", "name:ar": "حيفا"}, population="285000")
            node(2, 32.8000, 35.2100, place="village", name="כפר", **{"name:en": "Kfar"})
            for i, (lat, lon) in enumerate([(32.8090, 34.9980), (32.8100, 34.9990), (32.8110, 35.0000), (32.8120, 35.0010),
                                            (32.8121, 35.0012), (32.8130, 35.0020)]):
                node(10 + i, lat, lon)
            # Herzl in three pieces: two end to end, one a few metres on.
            ways.append(Way(id=100, nodes=[10, 11, 12], tags={"highway": "tertiary", "name": "הרצל", "name:en": "Herzl"}, version=1))
            ways.append(Way(id=101, nodes=[12, 13], tags={"highway": "residential", "name": "הרצל"}, version=1))
            ways.append(Way(id=102, nodes=[14, 15], tags={"highway": "residential", "name": "הרצל"}, version=1))
            node(20, 32.8000, 35.2090)
            node(21, 32.8005, 35.2095)
            ways.append(Way(id=103, nodes=[20, 21], tags={"highway": "residential", "name": "הרצל"}, version=1))
            # Its house numbers: a node, a building, and one in the village with its town given.
            node(30, 32.8101, 34.9991, **{"addr:street": "הרצל", "addr:housenumber": "12"})
            for i, (lat, lon) in enumerate([(32.8105, 34.9993), (32.8105, 34.9995), (32.8107, 34.9995), (32.8107, 34.9993)]):
                node(31 + i, lat, lon)
            ways.append(Way(id=110, nodes=[31, 32, 33, 34, 31],
                            tags={"building": "yes", "addr:street": "הרצל", "addr:housenumber": "14;16"}, version=1))
            node(35, 32.8002, 35.2092, **{"addr:street": "הרצל", "addr:housenumber": "3", "addr:city": "כפר"})
            # A street with house numbers and no way of its own.
            node(36, 32.8150, 34.9900, **{"addr:street": "הגפן", "addr:housenumber": "1"})
            node(37, 32.8151, 34.9901, **{"addr:street": "הגפן", "addr:housenumber": "1"})
            # A stop on both sides of the road, an interchange's two exits, traffic lights, a peak.
            node(40, 32.8200, 34.9950, highway="bus_stop", name="הרצל/ויצמן")
            node(41, 32.8202, 34.9951, highway="bus_stop", name="הרצל/ויצמן")
            node(42, 32.7000, 34.9500, highway="motorway_junction", name="מחלף חוף", ref="21")
            node(43, 32.7080, 34.9510, highway="motorway_junction", name="מחלף חוף", ref="21")
            node(44, 32.8000, 35.0000, highway="traffic_signals", name="רמזור")
            node(45, 32.7300, 35.0450, natural="peak", name="כרמל", ele="546")
            # A park (a multipolygon) and a hiking trail (a route).
            for i, (lat, lon) in enumerate([(32.80, 35.10), (32.80, 35.12), (32.82, 35.12), (32.82, 35.10)]):
                node(50 + i, lat, lon)
            ways.append(Way(id=120, nodes=[50, 51, 52, 53, 50], tags={}, version=1))
            rels.append(Relation(id=200, members=[("w", 120, "outer")],
                                 tags={"type": "multipolygon", "leisure": "park", "name": "פארק"}, version=1))
            node(60, 32.75, 35.15)
            node(61, 32.76, 35.16)
            ways.append(Way(id=130, nodes=[60, 61], tags={"highway": "path"}, version=1))
            rels.append(Relation(id=210, members=[("w", 130, "")],
                                 tags={"type": "route", "route": "hiking", "name": "שביל ישראל", "network": "nwn"}, version=1))
            for n in sorted(nodes, key=lambda n: n.id):
                w.add_node(n)
            for x in ways:
                w.add_way(x)
            for x in rels:
                w.add_relation(x)
        finally:
            w.close()
        cls.x = si.read(path)
        cls.es = si.entries(cls.x)
        cls.path = cls.dir / "x.search"
        si.write(cls.es, cls.path, {"languages": cls.x.languages})
        cls.r = si.Reader(cls.path.read_bytes())

    def named(self, local):
        return [e for e in self.es if e.raw.split("\r")[0] == local]

    def test_most_important_first(self):
        self.assertEqual("חיפה\ren\bHaifa\rar\bحيفا", self.es[0].raw)
        self.assertEqual(sorted(self.es, key=lambda e: -e.rank), self.es)

    def test_languages_the_region_has(self):
        self.assertIn("en", self.x.languages)
        self.assertIn("ar", self.x.languages)

    def test_a_streets_pieces_one_street_in_each_town(self):
        herzl = self.named("הרצל")
        self.assertEqual(2, len(herzl))
        haifa, kfar = min(herzl, key=lambda e: e.point[1]), max(herzl, key=lambda e: e.point[1])
        self.assertEqual(("highway", "tertiary", "הרצל\ren\bHerzl"), (haifa.key, haifa.value, haifa.raw))
        self.assertEqual("חיפה", self.es[haifa.where].raw.split("\r")[0])
        self.assertEqual("כפר", self.es[kfar.where].raw.split("\r")[0])

    def test_house_numbers_on_their_street(self):
        herzl = max(self.named("הרצל"), key=lambda e: e.rank)
        self.assertEqual(["12", "14", "16"], [n for n, _ in herzl.numbers])
        self.assertAlmostEqual(32.8106, herzl.numbers[1][1][0], places=4)  # the building's middle
        kfar = min(self.named("הרצל"), key=lambda e: e.rank)
        self.assertEqual(["3"], [n for n, _ in kfar.numbers])
        gefen = self.named("הגפן")
        self.assertEqual(1, len(gefen))
        self.assertEqual(["1"], [n for n, _ in gefen[0].numbers])
        found = self.r.search("herzl 12 haifa")
        self.assertEqual("הרצל\ren\bHerzl", found[0]["raw"])
        self.assertEqual("12", found[0]["house"][0])
        self.assertEqual("כפר", self.r.search("הרצל 3 כפר")[0]["where_name"])

    def test_one_of_each(self):
        self.assertEqual(1, len(self.named("הרצל/ויצמן")))
        self.assertEqual(1, len(self.named("מחלף חוף")))
        self.assertEqual([], self.named("רמזור"))

    def test_points_and_heights(self):
        peak = self.named("כרמל")[0]
        self.assertEqual(546, peak.ele)
        park = self.named("פארק")[0]
        self.assertAlmostEqual(32.81, park.point[0], places=4)
        self.assertAlmostEqual(35.11, park.point[1], places=4)
        trail = self.named("שביל ישראל")[0]
        self.assertEqual(("route", "hiking"), (trail.key, trail.value))
        self.assertTrue(32.75 <= trail.point[0] <= 32.76)
        self.assertEqual(546, self.r.entry(self.es.index(peak))["ele"])

    def test_a_box_keeps_what_is_in_it(self):
        west = si.entries(self.x, (32.0, 34.0, 33.0, 35.05))
        names = {e.raw.split("\r")[0] for e in west}
        self.assertIn("חיפה", names)
        self.assertNotIn("כפר", names)
        self.assertNotIn("פארק", names)
        self.assertEqual(1, len([e for e in west if e.raw.startswith("הרצל\r")]))


if __name__ == "__main__":
    unittest.main()

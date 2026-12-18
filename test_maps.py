"""Tests for maps.py's parts that don't need Osmosis or the network: python -m unittest"""

import argparse
import importlib.util
import json
import tempfile
import unittest
from pathlib import Path

import maps

HAS_OSMIUM = all(importlib.util.find_spec(m) for m in ("osmium", "shapely", "shapefile"))


class Area(unittest.TestCase):
    def test_one_box_a_little_bigger(self):
        poly = "liechtenstein\n1\n   9.47  47.05\n   9.63  47.27\n   9.52  47.20\nEND\nEND\n"
        (s, w, n, e), = maps.poly_boxes(poly)
        self.assertAlmostEqual(s, 46.95)
        self.assertAlmostEqual(w, 9.37)
        self.assertAlmostEqual(n, 47.37)
        self.assertAlmostEqual(e, 9.73)

    def test_holes_belong_to_their_part(self):
        poly = "x\npolygon_a\n   9.4  47.0\n   9.7  47.3\nEND\n!2\n   9.5  47.1\n   9.6  47.2\nEND\nEND\n"
        self.assertEqual(1, len(maps.poly_boxes(poly)))

    def test_across_the_antimeridian_two_boxes(self):
        poly = "fiji\n1\n   179.0  -17.0\n   179.9  -16.0\nEND\n2\n   -179.9  -17.0\n   -178.5  -16.0\nEND\nEND\n"
        boxes = maps.poly_boxes(poly)
        self.assertEqual(2, len(boxes))
        self.assertEqual(180.0, boxes[0][3])
        self.assertEqual(-180.0, boxes[1][1])

    def test_parts_on_one_side_one_box(self):
        poly = "x\n1\n   10  50\n   11  51\nEND\n2\n   12  52\n   13  53\nEND\nEND\n"
        (s, w, n, e), = maps.poly_boxes(poly)
        self.assertAlmostEqual(w, 9.9)
        self.assertAlmostEqual(n, 53.1)

    def test_file_names_as_the_app_stores_them(self):
        self.assertEqual("europe__germany__bayern.map", maps.file_name("europe/germany/bayern"))
        self.assertEqual("russia__far-eastern-fed-district-1.map", maps.file_name("russia/far-eastern-fed-district-1"))


class Trails(unittest.TestCase):
    def test_colours(self):
        self.assertEqual("red", maps.trail_colour("red:white:red_bar", None))
        self.assertEqual("blue", maps.trail_colour("darkblue:white:blue_stripe", "red"))
        self.assertEqual("red", maps.trail_colour(None, "Red"))
        self.assertEqual("blue", maps.trail_colour(None, "#1133cc"))
        self.assertEqual("other", maps.trail_colour("teal:white", "teal"))
        self.assertEqual("other", maps.trail_colour(None, None))

    def test_lines_one_per_colour_side_by_side(self):
        lines = maps.trail_lines([
            ("Local loop", "", 3, "blue"),
            ("Via Alpina", "R", 0, "red"),
            ("Regional", "02", 2, "red"),
        ])
        self.assertEqual(["red", "blue"], [t["trail_colour"] for t in lines])
        self.assertEqual(["l05", "r05"], [t["trail_offset"] for t in lines])
        # The most important route's name and ref, on the first line only.
        self.assertEqual({"trail": "hiking", "trail_colour": "red", "trail_offset": "l05", "trail_n": "2", "name": "Via Alpina", "ref": "R"}, lines[0])
        self.assertNotIn("name", lines[1])

    def test_dirt_roads_as_the_style_draws_them(self):
        def track(**t):
            return maps.trail_track({"highway": "track", **t})
        self.assertEqual("minor", track())
        self.assertEqual("any", track(tracktype="grade2"))
        self.assertEqual("high", track(smoothness="bad", tracktype="grade1"))  # smoothness first
        self.assertEqual("4x4", track(**{"4wd_only": "yes", "smoothness": "good"}))  # 4wd_only before both
        self.assertEqual("4x4", track(tracktype="grade5"))
        self.assertIsNone(track(smoothness="impassable"))  # a dotted line, no edges
        self.assertIsNone(track(tunnel="yes"))
        self.assertIsNone(maps.trail_track({"highway": "path"}))

    def test_lines_on_a_dirt_road_know_it(self):
        lines = maps.trail_lines([("A", "", 3, "red"), ("B", "", 3, "blue")], "4x4")
        self.assertEqual(["4x4", "4x4"], [t["trail_track"] for t in lines])
        self.assertNotIn("trail_track", maps.trail_lines([("A", "", 3, "red")])[0])

    def test_at_most_four_colours(self):
        colours = ["red", "blue", "green", "yellow", "black"]
        lines = maps.trail_lines([("", "", 4, c) for c in colours])
        self.assertEqual(4, len(lines))
        self.assertEqual(["l15", "l05", "r05", "r15"], [t["trail_offset"] for t in lines])
        self.assertEqual("4", lines[0]["trail_n"])
        self.assertEqual([], maps.trail_lines([]))


class Borders(unittest.TestCase):
    def test_lines_of_a_country_border_say_so(self):
        self.assertEqual({"boundary": "administrative", "admin_level": "2"},
                         maps.border_lines({"boundary": "administrative", "name": "Lebanon - Israel"}, False))
        # Disputed: by the line's own tags, or in disputed borders only.
        for tags, only in [({"boundary": "administrative", "disputed": "yes"}, False),
                           ({"boundary": "disputed"}, False), ({"boundary": "administrative", "admin_level": "4"}, True)]:
            self.assertEqual("yes", maps.border_lines(tags, only)["disputed"])
        # Already saying so, at sea, the coast: no copy.
        self.assertIsNone(maps.border_lines({"boundary": "administrative", "admin_level": "2"}, False))
        self.assertIsNone(maps.border_lines({"boundary": "administrative", "maritime": "yes"}, False))
        self.assertIsNone(maps.border_lines({"natural": "coastline"}, False))

    def test_the_map_keeps_disputed(self):
        mapping = (maps.HERE / "tag-mapping.xml").read_text(encoding="utf-8")
        self.assertRegex(mapping, 'key="disputed"[^>]*value="yes"')

    @unittest.skipUnless(HAS_OSMIUM, "needs pip install osmium shapely pyshp")
    def test_from_the_countries_relations(self):
        import osmium
        from osmium.osm import Location
        from osmium.osm.mutable import Node, Relation, Way

        path = Path(tempfile.mkdtemp()) / "borders.osm.pbf"
        w = osmium.SimpleWriter(str(path))
        adm = {"boundary": "administrative"}
        try:
            for i in range(1, 9):
                w.add_node(Node(id=i, location=Location(35.0 + i / 10, 32.0), version=1))
            w.add_way(Way(id=10, nodes=[1, 2], tags={**adm, "name": "Lebanon - Israel"}, version=1))
            w.add_way(Way(id=11, nodes=[2, 3], tags={**adm, "admin_level": "2"}, version=1))  # says so
            w.add_way(Way(id=12, nodes=[3, 4], tags={**adm, "maritime": "yes"}, version=1))  # at sea
            w.add_way(Way(id=13, nodes=[4, 5], tags=adm, version=1))  # a country's, and a disputed territory's
            w.add_way(Way(id=14, nodes=[5, 6], tags={**adm, "admin_level": "4"}, version=1))  # a line of control only
            w.add_way(Way(id=15, nodes=[6, 7], tags=adm, version=1))  # a district's
            w.add_way(Way(id=16, nodes=[7, 8], tags={**adm, "disputed": "yes"}, version=1))  # a country's, disputed
            country = {"type": "boundary", **adm, "admin_level": "2"}
            w.add_relation(Relation(id=20, members=[("w", i, "outer") for i in (10, 11, 12, 13, 16)], tags=country, version=1))
            w.add_relation(Relation(id=21, members=[("w", 15, "outer")], tags={**country, "admin_level": "6"}, version=1))
            w.add_relation(Relation(id=22, members=[("w", 13, "outer"), ("w", 14, "")],
                                    tags={"type": "boundary", "boundary": "disputed", "admin_level": "2"}, version=1))
        finally:
            w.close()
        line = {**adm, "admin_level": "2"}
        dashed = {**line, "disputed": "yes"}
        self.assertEqual([([1, 2], line), ([4, 5], line), ([5, 6], dashed), ([7, 8], dashed)], maps.border_ways(path))


class PublicTransport(unittest.TestCase):
    def test_colours(self):
        self.assertEqual("#e2001a", maps.pt_colour("#E2001A"))
        self.assertEqual("#e2001a", maps.pt_colour("e2001a"))
        self.assertEqual("#ff0000", maps.pt_colour("#f00"))
        self.assertEqual("#ff0000", maps.pt_colour(" Red "))
        for bad in (None, "", "#12345", "#gg0000", "red;blue", "#ff0000;#00ff00"):
            self.assertIsNone(maps.pt_colour(bad))

    def test_line_numbers_in_order(self):
        refs = ["S10", "10", "", "2", "S2", "10א", "Night", "1"]
        self.assertEqual(["1", "2", "10", "10א", "S2", "S10", "Night", ""], sorted(refs, key=maps.ref_key))
        self.assertEqual("1;2;10", maps.pt_refs(["10", "2", "1", "2", ""]))
        self.assertEqual("1;2;+2", maps.pt_refs(["4", "3", "2", "1"], 2))
        self.assertEqual(["0", "9", "a", "z", "10", "2s"], [maps.b36(i) for i in (0, 9, 10, 35, 36, 100)])

    def test_what_the_writer_would_take_for_a_number_stays_text(self):
        # Its "m"s left out and "," read as ".", a number: with a ";" after it (the app leaves it out).
        for v in ("21512", "174", "3", "0", "-2", "1.5", "1,5", "1m", "m1m"):
            self.assertEqual(v + ";", maps.as_text(v))
        for v in ("5;18", "S1", "1g", "2s", "m", "Central", "10א", "\u0663", "1e5", "0x1", ""):
            self.assertEqual(v, maps.as_text(v))

    def test_rail_lines_side_by_side_by_colour(self):
        red, blue = "#ff0000", "#0000ff"
        lines = maps.transit_lines([("2", "tram", "3", blue), ("0", "train", "S1", red), ("1", "train", "S2", red)])
        self.assertEqual([
            {"pt": "train", "pt_offset": "l05", "pt_colour": red, "pt_ref": "S1;S2", "pt_ids": "0;1"},
            {"pt": "tram", "pt_offset": "r05", "pt_colour": blue, "pt_ref": "3;", "pt_ids": "2;"},
        ], lines)
        # Without a colour: one copy per mode. Past 4 colours, the rest share the 4th.
        many = [(str(i), "train", f"S{i}", f"#00000{i}") for i in range(1, 7)]
        lines = maps.transit_lines(many + [("9", "tram", "9", None)])
        self.assertEqual(4, len(lines))
        self.assertEqual(["l15", "l05", "r05", "r15"], [t["pt_offset"] for t in lines])
        self.assertEqual("9;S4;S5;S6", lines[3]["pt_ref"])
        self.assertEqual("4;5;6;9", lines[3]["pt_ids"])

    def test_buses_on_one_copy(self):
        buses = [(str(i), "bus", str(n), None) for i, n in enumerate([18, 5, 61, 5])]
        self.assertEqual([{"pt": "bus", "pt_ref": "5;18;61", "pt_ids": "1;3;0;2"}], maps.transit_lines(buses))
        # One colour for all: kept. A tram on the same street: a copy of its own.
        green = "#00a000"
        lines = maps.transit_lines([("0", "bus", "1", green), ("1", "bus", "2", green), ("2", "tram", "T", None)])
        self.assertEqual([{"pt": "tram", "pt_offset": "0", "pt_ref": "T", "pt_ids": "2;"},
                          {"pt": "bus", "pt_colour": green, "pt_ref": "1;2", "pt_ids": "0;1"}], lines)
        many = [(str(i), "bus", str(i), None) for i in range(20)]
        self.assertTrue(maps.transit_lines(many)[0]["pt_ref"].endswith(";11;+8"))

    def test_the_map_keeps_them(self):
        mapping = (maps.HERE / "tag-mapping.xml").read_text(encoding="utf-8")
        for key in ("pt", "pt_stop"):
            self.assertRegex(mapping, f'key="{key}" value="bus" zoom-appear="\\d+"')
        for key in ("pt_ref", "pt_ids", "pt_name", "pt_code"):
            self.assertRegex(mapping, f'key="{key}" renderable="false" value="%s"')
        # The writer stores a "colour" key's #rrggbb as a number: a %s one would be dropped.
        self.assertRegex(mapping, 'key="pt_colour" renderable="false" value="%f"')
        self.assertNotRegex(mapping, 'key="pt_colour" renderable="false" value="%s"')
        self.assertRegex(maps.COMMENT, f"{maps.MARKER} [2-9]:")

    @unittest.skipUnless(HAS_OSMIUM, "needs pip install osmium shapely pyshp")
    def test_from_route_relations(self):
        import osmium
        from osmium.osm import Location
        from osmium.osm.mutable import Node, Relation, Way

        path = Path(tempfile.mkdtemp()) / "transit.osm.pbf"
        w = osmium.SimpleWriter(str(path))
        try:
            for i in range(1, 6):
                w.add_node(Node(id=i, location=Location(35.0 + i / 100, 32.0), version=1))
            w.add_node(Node(id=10, location=Location(35.05, 32.001), tags={"name": "Central", "ref": "123"}, version=1))
            w.add_node(Node(id=11, location=Location(35.03, 32.0), tags={"name": "Central Station"}, version=1))
            w.add_way(Way(id=20, nodes=[1, 2, 3], tags={"railway": "rail"}, version=1))
            w.add_way(Way(id=21, nodes=[3, 4, 5], tags={"highway": "primary"}, version=1))
            w.add_relation(Relation(id=30, members=[("w", 20, ""), ("n", 11, "stop")],
                                    tags={"type": "route", "route": "train", "ref": "S1", "colour": "red"}, version=1))
            # Line 18 both ways: the stop's pole (platform) rather than its place on the road (stop).
            w.add_relation(Relation(id=31, members=[("n", 11, "stop"), ("n", 10, "platform"), ("w", 21, "")],
                                    tags={"type": "route", "route": "bus", "ref": "18", "from": "A", "to": "B"}, version=1))
            w.add_relation(Relation(id=32, members=[("w", 21, ""), ("n", 10, "platform")],
                                    tags={"type": "route", "route": "bus", "ref": "18", "from": "B", "to": "A"}, version=1))
            w.add_relation(Relation(id=33, members=[("r", 31, ""), ("r", 32, "")],
                                    tags={"type": "route_master", "route_master": "bus", "ref": "18", "name": "Line 18",
                                          "colour": "#00f"}, version=1))
            w.add_relation(Relation(id=34, members=[("w", 21, "")],
                                    tags={"type": "route", "route": "bus", "ref": "5", "network": "X"}, version=1))
            w.add_relation(Relation(id=35, members=[("w", 21, "")], tags={"type": "route", "route": "hiking"}, version=1))
        finally:
            w.close()
        t = maps.transit_data(path)
        # A line's extent: its stops and its ways' ends (bus 5 has no stops in OSM, still one).
        self.assertEqual([
            {"id": "0", "mode": "train", "ref": "S1", "colour": "#ff0000", "routes": [{"osm": 30}], "bbox": [32.0, 35.01, 32.0, 35.03]},
            {"id": "1", "mode": "bus", "ref": "5", "network": "X", "routes": [{"osm": 34}], "bbox": [32.0, 35.03, 32.0, 35.05]},
            {"id": "2", "mode": "bus", "ref": "18", "name": "Line 18", "colour": "#0000ff",
             "routes": [{"osm": 31, "from": "A", "to": "B"}, {"osm": 32, "from": "B", "to": "A"}],
             "bbox": [32.0, 35.03, 32.001, 35.05]},
        ], t.lines)
        self.assertEqual([
            ([1, 2, 3], {"pt": "train", "pt_offset": "0", "pt_colour": "#ff0000", "pt_ref": "S1", "pt_ids": "0;"}),
            ([3, 4, 5], {"pt": "bus", "pt_ref": "5;18", "pt_ids": "1;2"}),
        ], t.ways)
        stops = sorted(t.stops, key=lambda s: s[1])
        self.assertEqual([
            (32.0, 35.03, {"pt_stop": "train", "pt_name": "Central Station", "pt_ref": "S1", "pt_ids": "0;"}),
            (32.001, 35.05, {"pt_stop": "bus", "pt_name": "Central", "pt_code": "123;", "pt_ref": "18;", "pt_ids": "2;"}),
        ], [(round(a, 6), round(b, 6), c) for a, b, c in stops])
        # The side file, next to the map.
        side = maps.write_transit(t, path.with_name("asia__israel.map"))
        self.assertEqual("asia__israel.transit.json", side.name)
        self.assertEqual(t.lines, json.loads(side.read_text(encoding="utf-8"))["lines"])


class LanesAndSignposts(unittest.TestCase):
    KEYS = ("turn:lanes", "turn:lanes:forward", "turn:lanes:backward", "destination", "destination:forward",
            "destination:backward", "destination:ref", "junction:ref")
    VALUES = ("21512", "174", "3", "0", "-2", "1.5", "1,5", "1m", "m1m", "m-1", "1.m5", "5;18", "S1", "1g", "2s", "m",
              "Central", "10א", "1e5", "0x1", "12A", "1,5,3", ".5", "5.", "1-", "Haifa;Netanya", "תל אביב")

    def translations(self):
        import xml.etree.ElementTree as ET
        root = ET.parse(maps.HERE / "tag-transform.xml").getroot()
        return {t.findtext("name"): t for t in root.iter("translation")}

    def test_the_map_keeps_them(self):
        mapping = (maps.HERE / "tag-mapping.xml").read_text(encoding="utf-8")
        ways = mapping[mapping.index("<ways>"):]
        for key in self.KEYS:
            self.assertIn(f'<osm-tag key="{key}" renderable="false" value="%s" />', ways)
        import re
        pois = "".join(re.findall("<pois>(.*?)</pois>", mapping, re.S))
        self.assertIn('<osm-tag key="junction:ref" renderable="false" value="%s" />', pois)
        self.assertIn(f"{maps.MARKER} 3:", maps.COMMENT)

    def test_what_the_writer_would_take_for_a_number_gets_a_semicolon(self):
        import re
        tr = self.translations()
        for name, key in (("number-like destination:ref as text", "destination:ref"),
                          ("number-like junction:ref as text", "junction:ref"),
                          ("number-like destination as text", "destination"),
                          ("motorway exit number, number-like", "ref")):
            match = next(t for t in tr[name].find("match") if t.get("k") == key)
            out = next(t for t in tr[name].find("output") if t.get("from_match") == match.get("match_id"))
            self.assertEqual("{1};", out.get("v"))
            for v in self.VALUES:
                m = re.fullmatch(match.get("v"), v)
                self.assertEqual(maps.as_text(v), m.expand(r"\1;") if m else v, f"{name}: {v}")

    def test_an_exit_number_that_is_text_kept_as_it_is(self):
        import re
        tr = self.translations()["motorway exit number"]
        match = next(t for t in tr.find("match") if t.get("k") == "ref")
        self.assertEqual("{2}", next(t for t in tr.find("output") if t.get("from_match") == "v").get("v"))
        for v in self.VALUES:
            m = re.fullmatch(match.get("v"), v)
            self.assertEqual(maps.as_text(v) == v, m is not None, v)
            if m:
                self.assertEqual(v, m.group(2))


class Plan(unittest.TestCase):
    def test_jobs_filled_biggest_first(self):
        mb = maps.MB
        sizes = {"a": 900 * mb, "b": 500 * mb, "c": 300 * mb, "d": 200 * mb, "e": 100 * mb}
        batches = maps.pack(sizes, 800 * mb)
        self.assertEqual([["a"], ["b", "c"], ["d", "e"]], batches)
        self.assertEqual(sorted(sizes), sorted(r for b in batches for r in b))

    def test_outdoor_tags_with_their_osm_values(self):
        # mapsforge-creator's transform doesn't rename these (its rules are off): OSM's own values.
        mapping = (maps.HERE / "tag-mapping.xml").read_text(encoding="utf-8")
        for k, v in [("sac_scale", "mountain_hiking"), ("mtb:scale", "3"), ("trail_visibility", "bad"),
                     ("smoothness", "very_bad"), ("4wd_only", "yes"), ("natural", "cliff"), ("trail", "hiking")]:
            self.assertIn(f'key="{k}"', mapping)
            self.assertRegex(mapping, f'key="{k}"[^>]*value="{v}"')

    def test_regions_file(self):
        regions = maps.read_regions(maps.HERE / "regions.txt")
        self.assertEqual(len(regions), len(set(regions)))
        self.assertIn("asia/israel-and-palestine", regions)
        self.assertIn("europe/poland/malopolskie", regions)
        self.assertTrue(all(r == r.strip() and not r.endswith("/") for r in regions))

    def test_regions_cut_out_of_their_parent(self):
        self.assertEqual("central-america", maps.cut_from("central-america/cayman-islands"))
        self.assertEqual("south-america", maps.cut_from("south-america/south-georgia-and-the-south-sandwich-islands"))
        self.assertIsNone(maps.cut_from("central-america/jamaica"))
        self.assertIsNone(maps.cut_from("europe/united-kingdom/bermuda"))

    def test_a_cut_is_built_whatever_its_extracts_size(self):
        mb = maps.MB
        self.assertTrue(maps.fits("south-america/south-georgia-and-the-south-sandwich-islands", 4200 * mb, 1500 * mb))
        self.assertTrue(maps.fits("south-america/chile", 1500 * mb, 1500 * mb))
        self.assertFalse(maps.fits("south-america/argentina", 1600 * mb, 1500 * mb))
        # Its extract bigger than a job: a job of its own.
        sizes = {"south-america/south-georgia-and-the-south-sandwich-islands": 4200 * mb, "europe/malta": 10 * mb}
        self.assertIn(["south-america/south-georgia-and-the-south-sandwich-islands"], maps.jobs(sizes, 800 * mb))

    def test_cut_out_of_one_extract_in_one_job(self):
        mb = maps.MB
        sizes = {"central-america/cayman-islands": 797 * mb, "central-america/aruba": 797 * mb,
                 "central-america/jamaica": 40 * mb, "europe/malta": 10 * mb}
        batches = maps.jobs(sizes, 800 * mb)
        self.assertIn(["central-america/aruba", "central-america/cayman-islands"], batches)
        self.assertEqual(sorted(sizes), sorted(r for b in batches for r in b))
        self.assertEqual(2, len(batches))
        # With room for others in the job: its own extracts first, the cuts after.
        sizes = {"central-america/cayman-islands": 760 * mb, "central-america/aruba": 760 * mb,
                 "europe/united-kingdom/bermuda": 2 * mb, "europe/united-kingdom/falklands": 5 * mb}
        self.assertEqual([["europe/united-kingdom/falklands", "europe/united-kingdom/bermuda",
                           "central-america/aruba", "central-america/cayman-islands"]], maps.jobs(sizes, 800 * mb))

    def test_regions_that_wouldnt_finish_arent_started(self):
        mb = maps.MB
        self.assertEqual(0, maps.time_needed(800 * mb, 600, 7 * mb))  # small ones done: no pace to go by
        # 2 hours on 400 MB: 300 MB more needs 1.5 h, with room to spare more.
        need = maps.time_needed(300 * mb, 7200, 400 * mb)
        self.assertGreater(need, 5400)
        self.assertLess(need, 3 * 3600)

    def test_a_few_cuts_a_pass(self):
        self.assertGreaterEqual(maps.cuts_at_once(), 1)

    def test_jobs_filled_by_time_too(self):
        mb = maps.MB
        # Ireland took 348 min for 400 MB, Malta and Gozo minutes: a slow region alone, longest first.
        sizes = {"ie": 400 * mb, "a": 300 * mb, "b": 50 * mb, "c": 40 * mb}
        minutes = {"ie": 348, "a": 30, "b": 150, "c": 30}  # c: 210 min with b and a
        self.assertEqual([["ie"], ["b", "a"], ["c"]], maps.pack(sizes, 800 * mb, minutes, 200))
        # Cut out of one extract: their minutes add up, and they stay together.
        sizes = {"central-america/aruba": 700 * mb, "central-america/cayman-islands": 700 * mb, "europe/malta": 10 * mb}
        minutes = {"central-america/aruba": 120, "central-america/cayman-islands": 70, "europe/malta": 20}
        self.assertEqual([["central-america/aruba", "central-america/cayman-islands"], ["europe/malta"]],
                         maps.jobs(sizes, 800 * mb, minutes, 200))

    def test_minutes_from_the_last_build(self):
        with tempfile.TemporaryDirectory() as d:
            old, new = Path(d) / "previous", Path(d) / "current"
            old.mkdir()
            new.mkdir()
            rec = lambda r, *m: json.dumps({"region": r, "maps": [{"minutes": x} for x in m]})
            (old / "europe__ireland.json").write_text(rec("europe/ireland", 348.0))
            (old / "north-america__us__alaska.json").write_text(rec("north-america/us/alaska", 120.5, 283.3))
            (new / "europe__ireland.json").write_text(rec("europe/ireland", 300.0))  # a run by hand since
            (new / "asia__israel.error.json").write_text(json.dumps({"region": "asia/israel", "error": "x"}))
            (new / "europe__malta-latest.transit.json").write_text("{}")
            (new / "broken.json").write_text("{")
            last = maps.last_minutes([old, new])
        self.assertEqual({"europe/ireland": 300.0, "north-america/us/alaska": 283.3}, last)
        mb = maps.MB
        self.assertEqual(300.0, maps.expected_minutes("europe/ireland", 400 * mb, 300.0))
        self.assertEqual(15.0, maps.expected_minutes("central-america/aruba", 800 * mb, None))
        self.assertAlmostEqual(35.0, maps.expected_minutes("europe/x", 400 * mb, None))


class Downloads(unittest.TestCase):
    def test_geofabriks_folders(self):
        self.assertEqual("https://download.geofabrik.de/asia/israel-and-palestine/israel-and-palestine-latest.osm.pbf",
                         maps.geofabrik("asia/israel-and-palestine", "-latest.osm.pbf"))
        self.assertEqual("https://download.geofabrik.de/south-america/south-america.poly",
                         maps.geofabrik("south-america", ".poly"))

    def test_the_dated_file_with_its_own_checksum(self):
        import hashlib
        data = b"pbf"
        calls = []

        def fake_fetch(url, dest, tries=6):
            calls.append(url)
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(data if url.endswith(".pbf") else
                             f"{hashlib.md5(data).hexdigest()}  x-261217.osm.pbf\n".encode())
            return dest

        saved = maps.resolve, maps.fetch
        maps.resolve = lambda url: url.replace("-latest", "-261217")
        maps.fetch = fake_fetch
        try:
            with tempfile.TemporaryDirectory() as d:
                maps.extract("asia/x", Path(d))
                self.assertEqual(["https://download.geofabrik.de/asia/x/x-261217.osm.pbf",
                                  "https://download.geofabrik.de/asia/x/x-261217.osm.pbf.md5"], calls)
                # A checksum that doesn't match: downloaded once more, then the region fails.
                calls.clear()
                data = b"pbf"
                maps.fetch = lambda url, dest, tries=6: (calls.append(url), dest.write_bytes(
                    b"pbf" if url.endswith(".pbf") else b"0" * 32))[1] and dest
                with self.assertRaisesRegex(RuntimeError, "checksum mismatch"):
                    maps.extract("asia/x", Path(d))
                self.assertEqual(4, len(calls))
        finally:
            maps.resolve, maps.fetch = saved

    def test_missing_file_fails_at_once_busy_server_waits(self):
        import io
        import urllib.error
        waits = []
        saved = maps.urllib.request.urlopen, maps.time.sleep

        def gone(req, timeout=None):
            raise urllib.error.HTTPError(req.full_url, 404, "Not Found", {}, io.BytesIO())

        maps.time.sleep = waits.append
        maps.urllib.request.urlopen = gone
        try:
            with tempfile.TemporaryDirectory() as d:
                with self.assertRaisesRegex(RuntimeError, "download of https://x/y failed: HTTP Error 404"):
                    maps.fetch("https://x/y", Path(d) / "y")
                self.assertEqual([], waits)

                def busy(req, timeout=None):
                    raise urllib.error.HTTPError(req.full_url, 429, "Too Many Requests", {"Retry-After": "90"}, io.BytesIO())

                maps.urllib.request.urlopen = busy
                with self.assertRaisesRegex(RuntimeError, "429"):
                    maps.fetch("https://x/y", Path(d) / "y", tries=3)
                self.assertEqual([90.0, 90.0], waits)
        finally:
            maps.urllib.request.urlopen, maps.time.sleep = saved
        self.assertEqual([30.0, 60.0, 120.0, 240.0, 300.0, 300.0], [maps.retry_wait(i, OSError()) for i in range(6)])


class Build(unittest.TestCase):
    def test_a_tool_is_stopped_when_the_jobs_time_is_up(self):
        import sys
        import time
        maps.DEADLINE = time.time() + 1
        try:
            t = time.time()
            with self.assertRaisesRegex(RuntimeError, "stopped at the job's time limit"):
                maps.run_tool([sys.executable, "-c", "import time; time.sleep(30)"])
            self.assertLess(time.time() - t, 15)
        finally:
            maps.DEADLINE = None

    def test_the_first_region_always_started_the_others_if_theres_time(self):
        built = []

        def fake_build(path, a):
            built.append(path)
            if path == "europe/b":
                raise RuntimeError("download of https://x failed: HTTP Error 429: Too Many Requests")
            return [{"file": "a.map", "osmBytes": 1, "minutes": 1}]

        saved = maps.build_region
        maps.build_region = fake_build
        try:
            with tempfile.TemporaryDirectory() as d:
                plan = Path(d) / "plan.json"
                plan.write_text(json.dumps({"batches": [["europe/a", "europe/b", "europe/c"]],
                                            "sizes": {}, "minutes": {"europe/a": 500, "europe/b": 1, "europe/c": 400}}))
                a = argparse.Namespace(plan=str(plan), batch=0, results=str(Path(d) / "results"), release=None,
                                       minutes=60, out=str(Path(d) / "out"), work=str(Path(d) / "work"))
                maps.cmd_build(a)
                records = {p.name: json.loads(p.read_text()) for p in (Path(d) / "results").glob("*.json")}
        finally:
            maps.build_region = saved
            maps.DEADLINE = None
        # a: longer than the job's time, but the first: started. b: failed, says why. c: no time for it.
        self.assertEqual(["europe/a", "europe/b"], built)
        self.assertIn("maps", records["europe__a.json"])
        self.assertIn("429", records["europe__b.json"]["error"])
        self.assertTrue(records["europe__c.json"]["error"].startswith("not started"))


class Cuts(unittest.TestCase):
    """The outlines in polys/ (cuts.py) and the regions of regions.txt they make."""

    def outlines(self):
        import cuts
        return {p.relative_to(maps.POLYS).as_posix()[:-5]: cuts.read_poly(p.read_text(encoding="utf-8"))
                for p in sorted(maps.POLYS.rglob("*.poly"))}

    def test_every_outline_is_a_listed_region_cut_out_of_a_listed_one(self):
        regions = set(maps.read_regions(maps.HERE / "regions.txt"))
        outlines = self.outlines()
        self.assertIn("central-america/cayman-islands", outlines)
        import cuts
        self.assertEqual(set(cuts.CUTS), set(outlines))
        for path in outlines:
            self.assertIn(path, regions)
            self.assertNotIn(maps.cut_from(path), regions)  # the whole extract isn't built itself

    def test_outlines_one_box_each_round_their_islands(self):
        for path, polys in self.outlines().items():
            self.assertTrue(polys, path)
            text = (maps.POLYS / f"{path}.poly").read_text(encoding="utf-8")
            (s, w, n, e), = maps.poly_boxes(text)
            if path.startswith("central-america/"):
                self.assertLess(n - s, 3, path)
                self.assertLess(e - w, 3, path)
                self.assertTrue(-90 < w < e < -55 and 5 < s < n < 25, path)  # the Caribbean
            elif path.startswith("south-america/"):  # the South Atlantic, Shag Rocks to Southern Thule
                self.assertTrue(-43 < w < e < -25 and -61 < s < n < -53, path)
            else:  # the southern Indian Ocean, Kerguelen to Amsterdam
                self.assertTrue(67 < w < e < 79 and -51 < s < n < -37, path)
        polys = self.outlines()["central-america/cayman-islands"]
        self.assertEqual(2, len(polys))  # Grand Cayman, and Little Cayman with Cayman Brac

    @unittest.skipUnless(HAS_OSMIUM, "needs shapely")
    def test_outlines_hold_their_places_and_not_each_other(self):
        from shapely.geometry import Point, Polygon
        from shapely.ops import unary_union
        areas = {path: unary_union([Polygon(o, h) for o, h in polys]).buffer(0)
                 for path, polys in self.outlines().items()}
        places = {"cayman-islands": [(-81.24, 19.32), (-79.80, 19.72)], "turks-and-caicos-islands": [(-72.27, 21.77)],
                  "saint-martin": [(-63.05, 18.07), (-63.07, 18.03)], "grenada": [(-61.45, 12.48)],
                  "saint-vincent-and-the-grenadines": [(-61.43, 12.60)], "trinidad-and-tobago": [(-60.70, 11.23)],
                  "bonaire": [(-68.26, 12.20)], "saba-and-sint-eustatius": [(-63.24, 17.63), (-62.98, 17.49)]}
        places = {f"central-america/{k}": v for k, v in places.items()}
        # Grytviken, Shag Rocks, Clerke Rocks, Zavodovski, Saunders, Southern Thule
        places["south-america/south-georgia-and-the-south-sandwich-islands"] = [
            (-36.51, -54.28), (-42.03, -53.55), (-34.68, -55.02), (-27.57, -56.30), (-26.47, -57.80), (-27.30, -59.45)]
        # Port-aux-Français, the Nuageuses Islands, the Boynes Islands
        places["australia-oceania/kerguelen-islands"] = [(70.22, -49.35), (68.65, -48.64), (68.87, -50.02)]
        places["australia-oceania/amsterdam-and-saint-paul-islands"] = [(77.55, -37.83), (77.52, -38.72)]
        for path, points in places.items():
            for p in points:
                self.assertEqual([path], [k for k, g in areas.items() if g.contains(Point(p))], p)
        for not_here in [(-61.53, 16.24), (-61.02, 14.64), (-64.93, 18.34), (-63.9, 11.0)]:  # Guadeloupe, Martinique, USVI, Margarita
            self.assertEqual([], [k for k, g in areas.items() if g.contains(Point(not_here))])
        keys = list(areas)
        for i, a in enumerate(keys):
            for b in keys[i + 1:]:
                self.assertLess(areas[a].intersection(areas[b]).area, 1e-6, (a, b))  # slivers where islands are 2 km apart

    def test_poly_files_read_back(self):
        import cuts
        text = "x\n1\n   1 2\n   3 4\n   5 6\nEND\n!2\n   1.5 2.5\n   2 3\n   2.5 2.5\nEND\n3\n   7 8\n   9 9\n   8 7\nEND\nEND\n"
        polys = cuts.read_poly(text)
        self.assertEqual(2, len(polys))
        self.assertEqual([(1.0, 2.0), (3.0, 4.0), (5.0, 6.0)], polys[0][0])
        self.assertEqual(1, len(polys[0][1]))
        self.assertEqual([], polys[1][1])


class Catalog(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.regions = self.dir / "regions.txt"
        self.regions.write_text("# test\neurope/liechtenstein\neurope/malta\neurope/germany\neurope/andorra\n")
        self.plan = self.dir / "plan.json"
        self.plan.write_text(json.dumps({
            "regions": ["europe/liechtenstein", "europe/malta", "europe/germany"],
            "sizes": {"europe/liechtenstein": 3_000_000, "europe/malta": 9_000_000, "europe/germany": 4_900_000_000},
            "tooBig": ["europe/germany"],
        }))

    def built(self, run: str, region: str, tag: str | None = None, error: str | None = None):
        d = self.dir / run
        d.mkdir(exist_ok=True)
        rec = {"region": region}
        if error:
            rec["error"] = error
        else:
            rec["maps"] = [{"region": region, "path": region, "file": maps.file_name(region), "size": 123, "sha256": "aa",
                            "date": "2026-11-12T21:23:05Z", "bbox": [1, 2, 3, 4], "tag": tag}]
        (d / (region.replace("/", "__") + ".json")).write_text(json.dumps(rec))
        return d

    def catalog(self, results: Path, previous: Path | None, out: str) -> dict:
        a = argparse.Namespace(plan=str(self.plan), results=str(results), previous=str(previous) if previous else None,
                               repo="o/r", prune=False, out=str(self.dir / out), regions=str(self.regions))
        maps.cmd_catalog(a)
        return json.loads((self.dir / out).read_text(encoding="utf-8"))

    def test_a_month_then_the_next(self):
        self.built("r1", "europe/liechtenstein", tag="maps-2026-11")
        r1 = self.built("r1", "europe/malta", error="out of memory")
        c1 = self.catalog(r1, None, "c1.json")
        by = {m["path"]: m for m in c1["maps"]}
        self.assertEqual("https://github.com/o/r/releases/download/maps-2026-11/europe__liechtenstein.map", by["europe/liechtenstein"]["url"])
        self.assertEqual("unavailable", by["europe/malta"]["status"])
        self.assertEqual("needs-funding", by["europe/germany"]["status"])
        # In regions.txt but not in this run's plan: listed, not built yet.
        self.assertEqual("unavailable", by["europe/andorra"]["status"])

        # Next month Liechtenstein fails (it keeps its map), Malta is built.
        self.built("r2", "europe/liechtenstein", error="disk full")
        r2 = self.built("r2", "europe/malta", tag="maps-2026-12")
        c2 = self.catalog(r2, self.dir / "c1.json", "c2.json")
        by = {m["path"]: m for m in c2["maps"]}
        self.assertIn("maps-2026-11/", by["europe/liechtenstein"]["url"])
        self.assertIn("maps-2026-12/", by["europe/malta"]["url"])

    def test_public_transport_next_to_its_map(self):
        r = self.built("r1", "europe/liechtenstein", tag="maps-2026-12")
        rec = r / "europe__liechtenstein.json"
        data = json.loads(rec.read_text())
        data["maps"][0]["transit"] = {"file": "europe__liechtenstein.transit.json", "size": 45, "sha256": "bb"}
        rec.write_text(json.dumps(data))
        self.built("r1", "europe/malta", tag="maps-2026-12")  # no lines
        by = {m["path"]: m for m in self.catalog(r, None, "c.json")["maps"]}
        self.assertEqual({"url": "https://github.com/o/r/releases/download/maps-2026-12/europe__liechtenstein.transit.json",
                          "size": 45, "sha256": "bb"}, by["europe/liechtenstein"]["transit"])
        self.assertNotIn("transit", by["europe/malta"])

    def test_search_index_next_to_its_map(self):
        r = self.built("r1", "europe/liechtenstein", tag="maps-2026-12")
        rec = r / "europe__liechtenstein.json"
        data = json.loads(rec.read_text())
        data["maps"][0]["search"] = {"file": "europe__liechtenstein.search", "size": 4000, "sha256": "cc", "format": 1}
        rec.write_text(json.dumps(data))
        self.built("r1", "europe/malta", tag="maps-2026-12")  # built before there were indexes
        by = {m["path"]: m for m in self.catalog(r, None, "c.json")["maps"]}
        self.assertEqual({"url": "https://github.com/o/r/releases/download/maps-2026-12/europe__liechtenstein.search",
                          "size": 4000, "sha256": "cc", "format": 1}, by["europe/liechtenstein"]["search"])
        self.assertNotIn("search", by["europe/malta"])

    def test_maps_of_a_job_that_died_from_their_records_in_the_release(self):
        # The job built Liechtenstein and Malta, uploaded them with their records, and was
        # stopped: no results. Malta's file was being replaced when it stopped.
        rel = self.built("release", "europe/liechtenstein", tag="maps-2026-12")
        self.built("release", "europe/malta", tag="maps-2026-12")
        # A map's public transport side file isn't a record.
        (rel / "europe__malta.transit.json").write_text('{"version":1,"lines":[{"id":"0","name":"קו 1"}]}', encoding="utf-8")
        assets = self.dir / "assets.json"
        assets.write_text(json.dumps({"assets": [{"name": "europe__liechtenstein.map", "size": 123},
                                                 {"name": "europe__malta.map", "size": 99}]}))
        a = argparse.Namespace(plan=str(self.plan), results=str(self.dir / "none"), previous=None, repo="o/r",
                               prune=False, out=str(self.dir / "c.json"), regions=str(self.regions),
                               release_results=str(rel), assets=str(assets))
        maps.cmd_catalog(a)
        by = {m["path"]: m for m in json.loads((self.dir / "c.json").read_text())["maps"]}
        self.assertIn("maps-2026-12/europe__liechtenstein.map", by["europe/liechtenstein"]["url"])
        self.assertEqual("unavailable", by["europe/malta"]["status"])
        # This run's own result wins over the release's record.
        r = self.built("r", "europe/malta", error="disk full")
        self.built("r", "europe/liechtenstein", tag="maps-2026-12b")
        a.results = str(r)
        maps.cmd_catalog(a)
        by = {m["path"]: m for m in json.loads((self.dir / "c.json").read_text())["maps"]}
        self.assertIn("maps-2026-12b/", by["europe/liechtenstein"]["url"])

    def test_regions_dropped_from_the_list_leave_the_catalog(self):
        r1 = self.built("r1", "europe/liechtenstein", tag="maps-2026-11")
        self.catalog(r1, None, "c1.json")
        self.regions.write_text("europe/malta\n")
        c2 = self.catalog(self.dir / "empty", self.dir / "c1.json", "c2.json")
        self.assertEqual(["europe/malta"], [m["path"] for m in c2["maps"]])


@unittest.skipUnless(HAS_OSMIUM, "needs pip install osmium shapely pyshp")
class ExtraFile(unittest.TestCase):
    def test_written_sorted_and_read_back(self):
        import osmium
        from shapely.geometry import Polygon

        x = maps.Extra()
        x.way(x.ring([(0, 0), (0, 1), (1, 1), (1, 0)]), {"natural": "sea", "area": "yes", "layer": "-5"})
        x.area(Polygon([(0.1, 0.1), (0.1, 0.9), (0.9, 0.9), (0.9, 0.1)], [[(0.4, 0.4), (0.4, 0.6), (0.6, 0.6), (0.6, 0.4)]]),
               {"natural": "nosea", "layer": "-5"})
        x.way([1, 2, 3], {"trail": "hiking", "trail_colour": "red"})
        x.point(0.5, 0.25, {"pt_stop": "bus", "pt_ids": "0"})
        path = Path(tempfile.mkdtemp()) / "extra.osm.pbf"
        x.write(path)
        seen = []
        for o in osmium.FileProcessor(str(path)):
            seen.append((o.type_str(), o.id, dict(o.tags)))
        kinds = [k for k, _, _ in seen]
        self.assertEqual(kinds, sorted(kinds, key="nwr".index))
        ids = {k: [i for kk, i, _ in seen if kk == k] for k in "nwr"}
        for k in "nwr":
            self.assertEqual(ids[k], sorted(ids[k]))
            self.assertTrue(all(i >= maps.NEW_ID for i in ids[k]))
        self.assertEqual(13, len(ids["n"]))
        # A stop: a point with its tags.
        self.assertEqual([{"pt_stop": "bus", "pt_ids": "0"}], [t for k, _, t in seen if k == "n" and t])
        # The land with a hole is a multipolygon relation.
        rel = [t for k, _, t in seen if k == "r"]
        self.assertEqual([{"type": "multipolygon", "natural": "nosea", "layer": "-5"}], rel)


if __name__ == "__main__":
    unittest.main()

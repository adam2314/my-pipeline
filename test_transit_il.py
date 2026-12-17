"""Israel's buses from a GTFS feed (transit_il.py), on a tiny feed made here."""

import datetime as dt
import gzip
import io
import json
import tempfile
import unittest
import zipfile
from pathlib import Path

import transit_il as t

SUNDAY = dt.date(2026, 12, 20)

# A street in Tel Aviv from P0 to P4 (west to east, about 100 m a step), a branch north from P2,
# and a street in Bnei Brak, 6 km away (P7 to P8).
P = {
    "P0": (32.08000, 34.78000), "P1": (32.08000, 34.78100), "P2": (32.08000, 34.78200),
    "P3": (32.08000, 34.78300), "P4": (32.08000, 34.78400),
    "P5": (32.08100, 34.78200), "P6": (32.08200, 34.78200),
    "P7": (32.13000, 34.83000), "P8": (32.13000, 34.83500),
}


def csv_text(head, rows):
    return "\n".join([",".join(head)] + [",".join(str(v) for v in r) for r in rows]) + "\n"


def shape(sid, names):
    return [(sid, P[n][0], P[n][1], i + 1) for i, n in enumerate(names)]


def feed(new_format=False) -> t.Feed:
    """Dan's 5 both ways along the Tel Aviv street, its 5 in Bnei Brak both ways, 18 along half
    the street and up the branch, a train, and a line that doesn't run in the week; in the
    Ministry's form, or (new_format) its new one: no line numbers of its own, other long names,
    calendar_dates only and GTFS's own translations."""
    if new_format:
        names = ["ת. רכבת - מסוף הלוחמים", "חולון: מסוף הלוחמים - תל אביב יפו: ת. רכבת",
                 "שוק - אוניברסיטה - מסוף", "נחלה - קבורה", "קבורה - נחלה"]
        descs = ["", "", "", "", ""]
    else:
        names = ["ת. רכבת-תל אביב יפו<->מסוף הלוחמים-חולון-10", "מסוף הלוחמים-חולון<->ת. רכבת - סבידור-תל אביב יפו-20",
                 "שוק-תל אביב יפו<->אוניברסיטה-תל אביב יפו-1#", "נחלה-בני ברק<->קבורה-בני ברק-10",
                 "קבורה-בני ברק<->נחלה-בני ברק-20"]
        descs = ["25005-1-0", "25005-2-0", "25018-1-#", "26005-1-0", "26005-2-0"]
    town = "City: {} Platform:  Floor:" if new_format else "רחוב: הרצל עיר: {} רציף:  קומה: "
    files = {
        "agency.txt": csv_text(["agency_id", "agency_name"], [(5, "דן"), (2, "רכבת ישראל")]),
        "routes.txt": csv_text(
            ["route_id", "agency_id", "route_short_name", "route_long_name", "route_desc", "route_type", "route_color"],
            [
                ("r1", 5, 5, names[0], descs[0], 3, ""),
                ("r2", 5, 5, names[1], descs[1], 3, ""),
                ("r3", 5, 18, names[2], descs[2], 3, "FF9933"),
                ("r4", 2, "", "נהריה-נהריה<->באר שבע-באר שבע", "100", 2, ""),
                ("r5", 5, 7, "א-ב<->ג-ד-10", "25007-1-0", 3, ""),
                ("r6", 5, 5, names[3], descs[3], 3, ""),
                ("r7", 5, 5, names[4], descs[4], 3, ""),
            ],
        ),
        "trips.txt": csv_text(
            ["route_id", "service_id", "trip_id", "shape_id"],
            [("r1", "s1", "t1", "A"), ("r1", "s1", "t1b", "A"), ("r2", "s1", "t2", "B"), ("r3", "s2", "t3", "C"),
             ("r4", "s1", "t4", "A"), ("r5", "s3", "t5", "A"), ("r6", "s1", "t6", "D"), ("r7", "s1", "t7", "E")],
        ),
        "shapes.txt": csv_text(
            ["shape_id", "shape_pt_lat", "shape_pt_lon", "shape_pt_sequence"],
            shape("A", ["P0", "P1", "P2", "P3", "P4"]) + shape("B", ["P4", "P3", "P2", "P1", "P0"])
            + shape("C", ["P0", "P1", "P2", "P5", "P6"]) + shape("D", ["P7", "P8"]) + shape("E", ["P8", "P7"]),
        ),
        "stop_times.txt": csv_text(
            ["trip_id", "arrival_time", "departure_time", "stop_id", "stop_sequence"],
            # Not in order, as a feed may have them.
            [("t1", "05:05:00", "05:05:00", "S2", 2), ("t1", "05:00:00", "05:00:00", "S1", 1),
             ("t1b", "06:00:00", "06:00:00", "S1", 1), ("t1b", "06:05:00", "06:05:00", "S2", 2),
             ("t2", "05:00:00", "05:00:00", "S2", 1), ("t2", "05:05:00", "05:05:00", "S1", 2),
             ("t3", "05:00:00", "05:00:00", "S1", 1), ("t3", "05:05:00", "05:05:00", "S3", 2),
             ("t4", "05:00:00", "05:00:00", "S9", 1),
             ("t6", "05:00:00", "05:00:00", "S4", 1), ("t6", "05:05:00", "05:05:00", "S5", 2),
             ("t7", "05:00:00", "05:00:00", "S5", 1), ("t7", "05:05:00", "05:05:00", "S4", 2)],
        ),
        "stops.txt": csv_text(
            ["stop_id", "stop_code", "stop_name", "stop_desc", "stop_lat", "stop_lon"],
            [("S1", 21512, "שד' רוקח/דרך נמיר", town.format("תל אביב יפו"), *P["P0"]),
             ("S2", 174, "פנקס", town.format("תל אביב יפו"), *P["P4"]),
             ("S3", 30001, "אוניברסיטה", town.format("תל אביב יפו"), *P["P6"]),
             ("S4", 40001, "נחלה", town.format("בני ברק"), *P["P7"]),
             ("S5", 40002, "קבורה", town.format("בני ברק"), *P["P8"]),
             ("S9", 17000, "תחנת רכבת", town.format("נהריה"), 32.0, 34.0)],
        ),
    }
    if new_format:
        # Sunday to Thursday, less Tuesday; Saturday, and Friday too.
        dates = [("s1", (SUNDAY + dt.timedelta(days=i)).strftime("%Y%m%d"), 1) for i in (0, 1, 3, 4)]
        dates += [("s2", (SUNDAY + dt.timedelta(days=i)).strftime("%Y%m%d"), 1) for i in (5, 6)]
        files["calendar_dates.txt"] = csv_text(["service_id", "date", "exception_type"], dates)
        files["translations.txt"] = csv_text(
            ["table_name", "field_name", "language", "translation", "record_id"],
            [("stops", "stop_name", "EN", "Rokach Blvd/Namir Road", "S1"), ("trips", "trip_headsign", "EN", "x", "t1")],
        )
    else:
        files["calendar.txt"] = csv_text(
            ["service_id", "sunday", "monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "start_date", "end_date"],
            [("s1", 1, 1, 1, 1, 1, 0, 0, "20261201", "20270131"), ("s2", 0, 0, 0, 0, 0, 0, 1, "20261201", "20270131"),
             ("s3", 1, 1, 1, 1, 1, 1, 1, "20270201", "20270228")],
        )
        files["calendar_dates.txt"] = csv_text(
            ["service_id", "date", "exception_type"],
            [("s1", "20261222", 2), ("s2", "20261225", 1)],  # no 5 on Tuesday; 18 on Friday too
        )
        files["translations.txt"] = csv_text(
            ["trans_id", "lang", "translation"],
            [("שד' רוקח/דרך נמיר", "EN", "Rokach Blvd/Namir Road"), ("שד' רוקח/דרך נמיר", "AR", "شارع")],
        )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, text in files.items():
            z.writestr(name, text.encode("utf-8"))
    return t.Feed(zipfile.ZipFile(io.BytesIO(buf.getvalue())))


def decode(s):
    """Google's polyline, as (lat, lon) in degrees."""
    i = lat = lon = 0
    out = []
    while i < len(s):
        vals = []
        for _ in range(2):
            shift = res = 0
            while True:
                b = ord(s[i]) - 63
                i += 1
                res |= (b & 0x1F) << shift
                shift += 5
                if b < 0x20:
                    break
            vals.append(~(res >> 1) if res & 1 else res >> 1)
        lat += vals[0]
        lon += vals[1]
        out.append((lat / 1e5, lon / 1e5))
    return out


BOTH = (False, True)


class TransitIsraelTest(unittest.TestCase):
    def build(self, new_format=False):
        return t.build(feed(new_format), SUNDAY, 7, log=lambda *_: None)

    def test_the_buses_by_number_each_5_its_own_line(self):
        for new_format in BOTH:
            d = self.build(new_format)
            self.assertEqual([(l["id"], l["ref"], l["operator"]) for l in d["lines"]],
                             [("0", "5", "דן"), ("1", "5", "דן"), ("2", "18", "דן")], new_format)
            tel_aviv, bnei_brak, eighteen = d["lines"]
            self.assertEqual(tel_aviv["mode"], "bus")
            self.assertEqual(len(tel_aviv["routes"]), 2)
            self.assertEqual(len(bnei_brak["routes"]), 2)
            self.assertEqual(eighteen["colour"], "#ff9933")
            self.assertEqual(tel_aviv["bbox"], [32.08, 34.78, 32.08, 34.784])
            self.assertEqual(bnei_brak["bbox"], [32.13, 34.83, 32.13, 34.835])

    def test_the_ends_of_each_route(self):
        five = self.build()["lines"][0]["routes"]  # the Ministry's long names, the busier way first
        self.assertEqual((five[0]["from"], five[0]["to"], five[0]["toTown"]), ("ת. רכבת", "מסוף הלוחמים", "חולון"))
        self.assertEqual((five[1]["to"], five[1]["toTown"]), ("ת. רכבת - סבידור", "תל אביב יפו"))
        d = self.build(True)  # the new ones, and without them the first and last stops
        five = d["lines"][0]["routes"]
        self.assertEqual((five[0]["from"], five[0]["to"]), ("ת. רכבת", "מסוף הלוחמים"))
        self.assertNotIn("toTown", five[0])
        self.assertEqual((five[1]["from"], five[1]["fromTown"], five[1]["to"], five[1]["toTown"]),
                         ("מסוף הלוחמים", "חולון", "ת. רכבת", "תל אביב יפו"))
        eighteen = d["lines"][2]["routes"][0]
        self.assertEqual((eighteen["from"], eighteen["fromTown"], eighteen["to"]), ("שד' רוקח/דרך נמיר", "תל אביב יפו", "אוניברסיטה"))

    def test_the_days_each_route_runs(self):
        for new_format in BOTH:
            d = self.build(new_format)
            five, eighteen = d["lines"][0], d["lines"][2]
            # Sunday to Thursday but Tuesday (bits 0, 1, 3, 4); Friday and Saturday (5, 6).
            self.assertEqual(five["routes"][0]["days"], 0b0011011, new_format)
            self.assertEqual(five["routes"][0]["trips"], 8)  # two trips, four days
            self.assertEqual([r["gtfs"] for r in five["routes"]], ["r1", "r2"])
            self.assertEqual(eighteen["routes"][0]["days"], 0b1100000, new_format)
            self.assertEqual(d["start"], "2026-12-20")

    def test_the_streets_cut_where_the_routes_change(self):
        for new_format in BOTH:
            d = self.build(new_format)
            ways = {tuple(d["sets"][s]): decode(line) for s, line in d["ways"]}
            # Both ways of 5 (routes 0, 1) and 18 (route 4) from P0 to P2; 5 alone on to P4; 18
            # alone up the branch; Bnei Brak's 5 (2, 3) on its own street.
            self.assertEqual(set(ways), {(0, 1, 4), (0, 1), (4,), (2, 3)}, new_format)
            ends = {k: {v[0], v[-1]} for k, v in ways.items()}
            self.assertEqual(ends[(0, 1, 4)], {P["P0"], P["P2"]})
            self.assertEqual(ends[(0, 1)], {P["P2"], P["P4"]})
            self.assertEqual(ends[(4,)], {P["P2"], P["P6"]})
            self.assertEqual(ends[(2, 3)], {P["P7"], P["P8"]})
            self.assertEqual(len(ways[(0, 1)]), 2)  # a straight street keeps only its ends

    def test_the_stops_with_their_routes_codes_and_names(self):
        for new_format in BOTH:
            d = self.build(new_format)
            stops = {s[3]: s for s in d["stops"]}
            self.assertEqual(set(stops), {"21512", "174", "30001", "40001", "40002"})  # not the train's
            self.assertEqual(d["sets"][stops["21512"][0]], [0, 1, 4])
            self.assertEqual(d["sets"][stops["174"][0]], [0, 1])
            self.assertEqual(d["sets"][stops["40001"][0]], [2, 3])
            self.assertEqual(stops["21512"][4:], ["שד' רוקח/דרך נמיר", "Rokach Blvd/Namir Road"], new_format)
            self.assertEqual(stops["174"][5], "")
            self.assertEqual(stops["30001"][1:3], [32.082, 34.782])

    def test_the_file_and_its_manifest(self):
        d = self.build()
        with tempfile.TemporaryDirectory() as tmp:
            m = t.write(d, Path(tmp))
            packed = (Path(tmp) / t.OUT_NAME).read_bytes()
            self.assertEqual(json.loads(gzip.decompress(packed)), d)
            self.assertEqual(m["size"], len(packed))
            self.assertEqual(m["bbox"], [32.08, 34.78, 32.13, 34.835])
            self.assertEqual(json.loads((Path(tmp) / "manifest.json").read_text(encoding="utf-8")), m)

    def test_long_names(self):
        self.assertEqual(t.ends("ת. רכבת תל אביב - סבידור/הורדה-תל אביב יפו<->מסוף הלוחמים-חולון-20"),
                         ("ת. רכבת תל אביב - סבידור/הורדה", "תל אביב יפו", "מסוף הלוחמים", "חולון"))
        self.assertEqual(t.ends("א-ב<->ג-ד-1#"), ("א", "ב", "ג", "ד"))
        self.assertEqual(t.ends("חולון: מסוף הלוחמים - תל אביב יפו: רכבת מרכז"),
                         ("מסוף הלוחמים", "חולון", "רכבת מרכז", "תל אביב יפו"))
        self.assertEqual(t.ends('א""ת עד הלום - איזור תעשיה כבדה'), ('א""ת עד הלום', "", "איזור תעשיה כבדה", ""))
        self.assertIsNone(t.ends("קו 5"))
        self.assertIsNone(t.ends("א - ב - ג"))

    def test_polyline_and_simplify(self):
        # Google's own example.
        self.assertEqual(t.polyline([(3850000, -12020000), (4070000, -12095000), (4325200, -12645300)]),
                         "_p~iF~ps|U_ulLnnqC_mqNvxq`@")
        self.assertEqual(t.simplify([(0, 0), (5, 0.5), (10, 0), (10, 10)], 1.0), [0, 2, 3])
        self.assertEqual(t.simplify([(0, 0), (5, 2), (10, 0)], 1.0), [0, 1, 2])


if __name__ == "__main__":
    unittest.main()

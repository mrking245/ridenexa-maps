"""Builds Ride Nexa's offline Sri Lanka map from OpenStreetMap.

Input: an OpenStreetMap extract (.osm.pbf), for example Geofabrik's sri-lanka-latest.osm.pbf.
Output: one binary file (format "RNXM" version 1, little-endian) with
  - the drivable road network as a graph (for road distances on the phone),
  - places to search and to read addresses with: towns, roads, postcodes and landmarks.

Map data (c) OpenStreetMap contributors, available under the Open Database License (ODbL).

The name key below must stay the same as MapKeys.key() in android/core (MapFile.kt);
`python build_map.py --selftest` checks the shared examples.

Usage: python build_map.py sri-lanka-latest.osm.pbf sri-lanka.rnxm
"""

import math
import struct
import sys
import unicodedata
from array import array

# Car, motorbike and tuk roads. Service roads and paths are left out to keep the file small.
DRIVABLE = {
    "motorway", "trunk", "primary", "secondary", "tertiary", "unclassified", "residential",
    "motorway_link", "trunk_link", "primary_link", "secondary_link", "tertiary_link", "living_street", "road",
}
TOWNS = {"city", "town", "suburb", "village", "hamlet", "neighbourhood", "quarter", "locality"}
LANDMARK_TAGS = {
    "amenity": {"hospital", "school", "college", "university", "place_of_worship", "bus_station", "fuel", "bank",
                "marketplace", "police", "townhall", "clinic", "cinema"},
    "shop": {"mall", "supermarket", "department_store"},
    "tourism": {"hotel", "attraction", "museum", "guest_house"},
    "railway": {"station", "halt"},
    "aeroway": {"aerodrome", "terminal"},
    "leisure": {"park", "stadium"},
}

KIND_TOWN, KIND_ROAD, KIND_POSTCODE, KIND_LANDMARK = 1, 2, 3, 4
ROAD_POINT_EVERY_M = 150

# Sri Lanka, with a margin. The node grid uses 0.01 degree cells (about 1.1 km).
LAT0, LAT1, LON0, LON1 = 5.7, 10.0, 79.3, 82.1
CELL = 0.01
ROWS = int(round((LAT1 - LAT0) / CELL))
COLS = int(round((LON1 - LON0) / CELL))

ABBREVIATIONS = {
    "rd": "road", "mw": "mawatha", "mwt": "mawatha", "mawt": "mawatha", "mawatte": "mawatha",
    "ave": "avenue", "av": "avenue", "st": "street", "ln": "lane", "pl": "place", "gdns": "gardens",
    "cres": "crescent", "dr": "drive", "hwy": "highway", "jn": "junction", "jct": "junction",
}


def key(name):
    """Lower case; letters, digits and vowel signs of any script; common road words written in full."""
    out = []
    word = []
    for ch in name.lower():
        if unicodedata.category(ch)[0] in "LNM":
            word.append(ch)
        else:
            if word:
                out.append("".join(word))
                word = []
    if word:
        out.append("".join(word))
    return " ".join(ABBREVIATIONS.get(w, w) for w in out)


TITLES = {"drive", "sir", "rev", "mr", "mrs", "dr"}


def loose(k):
    """The key without initials and a leading title: "w a silva mawatha" -> "silva mawatha"."""
    words = [w for w in k.split(" ") if len(w) > 1]
    while words and words[0] in TITLES:
        words = words[1:]
    return " ".join(words) if len(words) >= 2 else ""


def variants(name):
    """A name, and the parts before and inside brackets: "A Road (B Place)" -> A Road, B Place."""
    out = [name]
    if "(" in name:
        before, _, rest = name.partition("(")
        inside = rest.split(")")[0]
        out += [before.strip(), inside.strip()]
    return [v for v in out if v]


SELFTEST = [
    ("Kawdana Rd", "kawdana road"),
    ("Dr. E.A. Cooray Mawatha", "drive e a cooray mawatha"),
    ("Galle Road", "galle road"),
    ("Sir Marcus Fernando Mw.", "sir marcus fernando mawatha"),
    ("ගාලු පාර", "ගාලු පාර"),
    ("காலி வீதி", "காலி வீதி"),
]
LOOSE_SELFTEST = [
    ("drive colvin r de silva mawatha", "colvin de silva mawatha"),
    ("w a silva mawatha", "silva mawatha"),
    ("galle road", "galle road"),
]


def haversine(lat1, lon1, lat2, lon2):
    r = 6371000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def cell_of(lat, lon):
    row = min(ROWS - 1, max(0, int((lat - LAT0) / CELL)))
    col = min(COLS - 1, max(0, int((lon - LON0) / CELL)))
    return row * COLS + col


def build(source, target):
    import osmium

    ways = []          # (node refs, oneway, names)
    node_uses = {}     # node id -> how many way ends or shared points
    places = []        # (kind, lat, lon, name)
    postcodes = {}     # code -> [lat sum, lon sum, count]

    class Reader(osmium.SimpleHandler):
        def node(self, n):
            tags = n.tags
            if not n.location.valid():
                return
            lat, lon = n.location.lat, n.location.lon
            name = tags.get("name")
            if name and tags.get("place") in TOWNS:
                for variant in names_of(tags):
                    places.append((KIND_TOWN, lat, lon, variant))
            elif name and is_landmark(tags):
                for variant in names_of(tags):
                    places.append((KIND_LANDMARK, lat, lon, variant))
            code = tags.get("addr:postcode")
            if code:
                add_postcode(code, lat, lon)

        def way(self, w):
            tags = w.tags
            try:
                points = [(nd.ref, nd.lat, nd.lon) for nd in w.nodes]
            except osmium.InvalidLocationError:
                return
            if len(points) < 2:
                return
            code = tags.get("addr:postcode")
            if code:
                add_postcode(code, points[0][1], points[0][2])
            highway = tags.get("highway")
            if highway in DRIVABLE:
                oneway = tags.get("oneway")
                direction = 1 if oneway in ("yes", "true", "1") or tags.get("junction") == "roundabout" or highway == "motorway" else 0
                if oneway == "-1":
                    direction = -1
                if oneway == "no":
                    direction = 0
                ways.append((points, direction, names_of(tags) if tags.get("name") else []))
                for i, (ref, _, _) in enumerate(points):
                    end = i == 0 or i == len(points) - 1
                    node_uses[ref] = node_uses.get(ref, 0) + (2 if end else 1)
            elif tags.get("name") and is_landmark(tags):
                lat = sum(p[1] for p in points) / len(points)
                lon = sum(p[2] for p in points) / len(points)
                for variant in names_of(tags):
                    places.append((KIND_LANDMARK, lat, lon, variant))

    def names_of(tags):
        out = []
        for k in ("name", "name:en", "name:si", "name:ta", "alt_name", "old_name"):
            value = tags.get(k)
            if value and value not in out:
                out.append(value)
        return out

    def is_landmark(tags):
        return any(tags.get(k) in values for k, values in LANDMARK_TAGS.items())

    def add_postcode(code, lat, lon):
        code = code.strip()
        if not code.isdigit() or len(code) != 5:
            return
        entry = postcodes.setdefault(code, [0.0, 0.0, 0])
        entry[0] += lat
        entry[1] += lon
        entry[2] += 1

    Reader().apply_file(source, locations=True, idx="flex_mem")

    # Graph: a node wherever roads meet or end; the points between become edge lengths.
    index = {}
    lat_list, lon_list = array("d"), array("d")
    edges = []  # (from, to, metres)

    def node_index(ref, lat, lon):
        found = index.get(ref)
        if found is None:
            found = len(lat_list)
            index[ref] = found
            lat_list.append(lat)
            lon_list.append(lon)
        return found

    for points, direction, way_names in ways:
        start = node_index(points[0][0], points[0][1], points[0][2])
        metres = 0.0
        since_point = 0.0
        for i in range(1, len(points)):
            step = haversine(points[i - 1][1], points[i - 1][2], points[i][1], points[i][2])
            metres += step
            since_point += step
            if way_names and since_point >= ROAD_POINT_EVERY_M:
                since_point = 0.0
                for variant in way_names:
                    places.append((KIND_ROAD, points[i][1], points[i][2], variant))
            ref = points[i][0]
            if node_uses.get(ref, 0) >= 2 or i == len(points) - 1:
                end = node_index(ref, points[i][1], points[i][2])
                length = max(1, int(round(metres)))
                if direction >= 0:
                    edges.append((start, end, length))
                if direction <= 0:
                    edges.append((end, start, length))
                start = end
                metres = 0.0
        if way_names:
            mid = points[len(points) // 2]
            for variant in way_names:
                places.append((KIND_ROAD, mid[1], mid[2], variant))

    for code, (lat_sum, lon_sum, count) in postcodes.items():
        places.append((KIND_POSTCODE, lat_sum / count, lon_sum / count, code))

    # Nodes ordered by grid cell, so the phone finds the nearest road node by looking at a few cells.
    n = len(lat_list)
    order = sorted(range(n), key=lambda i: cell_of(lat_list[i], lon_list[i]))
    new_id = array("i", [0]) * n
    for new, old in enumerate(order):
        new_id[old] = new
    cell_start = array("i", [0]) * (ROWS * COLS + 1)
    for old in order:
        cell_start[cell_of(lat_list[old], lon_list[old]) + 1] += 1
    for c in range(ROWS * COLS):
        cell_start[c + 1] += cell_start[c]

    edges = sorted(((new_id[a], new_id[b], m) for a, b, m in edges), key=lambda e: e[0])
    first_edge = array("i", [0]) * (n + 1)
    for a, _, _ in edges:
        first_edge[a + 1] += 1
    for i in range(n):
        first_edge[i + 1] += first_edge[i]

    # Area names: the nearest town for each road, postcode and landmark, for the search list.
    towns = [(lat, lon, name) for kind, lat, lon, name in places if kind == KIND_TOWN]
    town_grid = {}
    for lat, lon, name in towns:
        town_grid.setdefault((int(lat * 20), int(lon * 20)), []).append((lat, lon, name))

    def area_of(lat, lon):
        best, best_d = "", 1e18
        r, c = int(lat * 20), int(lon * 20)
        for dr in (-1, 0, 1):
            for dc in (-1, 0, 1):
                for tlat, tlon, tname in town_grid.get((r + dr, c + dc), ()):
                    d = (tlat - lat) ** 2 + (tlon - lon) ** 2
                    if d < best_d:
                        best, best_d = tname, d
        return best

    strings = bytearray()
    string_at = {}

    def string(text):
        found = string_at.get(text)
        if found is None:
            data = text.encode("utf-8")[:32000]
            found = (len(strings), len(data))
            string_at[text] = found
            strings.extend(data)
        return found

    rows = []
    for kind, lat, lon, name in places:
        area = "" if kind == KIND_TOWN else area_of(lat, lon)
        seen = set()
        for variant in variants(name):
            for k in (key(variant), loose(key(variant))):
                if k and k not in seen:
                    seen.add(k)
                    rows.append((k, kind, lat, lon, name, area))
    rows.sort(key=lambda r: (r[0], r[1]))

    out = bytearray()
    out += b"RNXM"
    out += struct.pack("<iiiiiii", 1, int(sys.argv[3]) if len(sys.argv) > 3 else 0, n, len(edges), len(rows), ROWS, COLS)
    out += struct.pack("<dddd", LAT0, LON0, CELL, 0.0)
    out += array("i", (int(round(lat_list[old] * 1e6)) for old in order)).tobytes()
    out += array("i", (int(round(lon_list[old] * 1e6)) for old in order)).tobytes()
    out += cell_start.tobytes()
    out += first_edge.tobytes()
    out += array("i", (b for _, b, _ in edges)).tobytes()
    out += array("i", (m for _, _, m in edges)).tobytes()
    place_bytes = bytearray()
    for k, kind, lat, lon, name, area in rows:
        ko, kl = string(k)
        no, nl = string(name)
        ao, al = string(area)
        place_bytes += struct.pack("<biiiHiHiH", kind, int(round(lat * 1e6)), int(round(lon * 1e6)), ko, kl, no, nl, ao, al)
    out += place_bytes
    out += struct.pack("<i", len(strings))
    out += strings
    with open(target, "wb") as f:
        f.write(out)
    print(f"nodes {n}, edges {len(edges)}, places {len(rows)}, strings {len(strings)} bytes, file {len(out)} bytes")


if __name__ == "__main__":
    if sys.argv[1:2] == ["--selftest"]:
        for name, expected in SELFTEST:
            assert key(name) == expected, (name, key(name), expected)
        for k, expected in LOOSE_SELFTEST:
            assert loose(k) == expected, (k, loose(k), expected)
        print("keys ok")
    else:
        build(sys.argv[1], sys.argv[2])

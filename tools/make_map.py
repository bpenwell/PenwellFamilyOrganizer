"""Makes the map the app carries (familyphotos/web/map), so that showing photos on a map never asks the internet for anything.

    pip install shapely && python tools/make_map.py <folder for the downloads>

Run by hand, only to change what is on the map; the result is committed. Two files come out:

  world.bin   land, lakes, towns, roads and borders, drawn by web/photomap.js. From Natural Earth (public domain).
  names.bin   where 240,000 countries, states, towns, parks, lakes and mountains are, read by familyphotos/atlas.py.
              From GeoNames (CC BY 4.0, through the geonamescache package) and Natural Earth.

Everything is in the map's own units: the whole world is a square of 2^20 by 2^20 in the Web Mercator projection (atlas.WORLD).
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import struct
import sys
import urllib.request
import zipfile
import zlib
from array import array

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from familyphotos import atlas  # noqa: E402

OUT = os.path.join(ROOT, "familyphotos", "web", "map")
EARTH = "https://raw.githubusercontent.com/nvkelso/natural-earth-vector/v5.1.2/geojson/"
TOWNS = ("https://files.pythonhosted.org/packages/py3/g/geonamescache/geonamescache-3.0.2-py3-none-any.whl",
         "geonamescache/data/")
W = atlas.WORLD

# world.bin: the layers, in the order they are drawn
LAND, LAKE, TOWN, ROAD, STATE, BORDER, DISPUTED = range(7)
FAR, NEAR = 0, 1  # two drawings of the same coast: a light one for the whole world, and an exact one from atlas-zoom 4.5 on


def earth(folder: str, name: str) -> list[dict]:
    path = os.path.join(folder, name + ".geojson")
    if not os.path.exists(path):
        print("getting", name)
        urllib.request.urlretrieve(EARTH + name + ".geojson", path)
    with open(path, encoding="utf-8") as f:
        return json.load(f)["features"]


def geonames(folder: str, name: str) -> dict:
    path = os.path.join(folder, os.path.basename(TOWNS[0]))
    if not os.path.exists(path):
        print("getting the towns")
        urllib.request.urlretrieve(TOWNS[0], path)
    with zipfile.ZipFile(path) as z:
        return json.loads(z.read(TOWNS[1] + name + ".json"))


# ---------------------------------------------------------------- world.bin

def shapes(folder: str) -> bytes:
    import shapely
    from shapely.geometry import shape

    out = []  # (level, layer, first zoom * 10, points)

    def flat(features):
        """Their shapes in the map's units."""
        geoms = [shape(f["geometry"]) for f in features if f["geometry"]]
        return shapely.transform(geoms, lambda a: [atlas.to_world(lat, lon) for lon, lat in a])

    def areas(level, layer, zoom, features, tolerance, smallest):
        # cut into squares, so only what is on the screen has to be drawn.
        got = shapely.make_valid(shapely.simplify(flat(features), tolerance))
        smallest_square = W if level == FAR else W // 64  # the light one is drawn whole
        over = 1 if level == FAR else 250  # the squares lie over each other by more than a pixel: no thin line between them

        def cut(pieces, x, y, size):  # in four, and each of those again: cutting all of Asia 4,096 times takes an hour
            box = (x - over, y - over, x + size + over, y + size + over)
            pieces = pieces[shapely.intersects(pieces, shapely.box(*box))]
            if not len(pieces):
                return
            pieces = shapely.make_valid(shapely.clip_by_rect(pieces, *box))
            if size > smallest_square:
                half = size // 2
                for dx in (0, half):
                    for dy in (0, half):
                        cut(pieces, x + dx, y + dy, half)
                return
            for part in shapely.get_parts(shapely.union_all(pieces)):
                if part.geom_type != "Polygon" or part.area < smallest:
                    continue
                rings = [part.exterior, *(r for r in part.interiors if shapely.Polygon(r).area >= smallest)]
                out.append((level, layer, zoom, [list(r.coords) for r in rings]))

        cut(got, 0, 0, W)

    def lines(level, layer, zoom, features, tolerance):
        got = flat(features)
        if not len(got):
            return
        merged = shapely.line_merge(shapely.union_all(got)) if len(got) < 3000 else shapely.line_merge(
            shapely.multilinestrings([p for g in got for p in shapely.get_parts(g)]))
        for part in shapely.get_parts(shapely.simplify(merged, tolerance)):
            pts = list(part.coords)
            if part.length < tolerance:
                continue
            for i in range(0, max(1, len(pts) - 1), 100):  # short pieces: only the ones on the screen are drawn
                out.append((level, layer, zoom, [pts[i:i + 101]]))

    def border(level, features, tolerance):
        kind = lambda f: f["properties"].get("FEATURECLA") or f["properties"].get("featurecla") or ""  # noqa: E731
        lines(level, BORDER, 0, [f for f in features if kind(f).startswith("International")], tolerance)
        lines(level, DISPUTED, 0, [f for f in features if re.match("Disputed|Line of control|Indef|Indeter|Unrecog", kind(f))], tolerance)

    def say(what):
        print("  drawn:", what, flush=True)

    rank = lambda f: f["properties"].get("scalerank") or 0  # noqa: E731
    areas(FAR, LAND, 0, earth(folder, "ne_50m_land"), 90, 4000)
    areas(FAR, LAKE, 0, earth(folder, "ne_50m_lakes"), 90, 60000)
    border(FAR, earth(folder, "ne_50m_admin_0_boundary_lines_land"), 90)
    lines(FAR, STATE, 25, earth(folder, "ne_50m_admin_1_states_provinces_lines"), 90)

    say("far")
    areas(NEAR, LAND, 0, earth(folder, "ne_10m_land") + earth(folder, "ne_10m_minor_islands"), 6, 60)
    areas(NEAR, LAKE, 0, earth(folder, "ne_10m_lakes"), 6, 400)
    say("land and lakes")
    border(NEAR, earth(folder, "ne_10m_admin_0_boundary_lines_land"), 6)
    inner = [f for f in earth(folder, "ne_10m_admin_1_states_provinces_lines") if f["properties"]["FEATURECLA"] == "Admin-1 boundary"]
    big = {"USA", "CAN", "MEX", "AUS", "BRA", "IND", "CHN", "RUS", "ZAF", "ARG", "DEU", "IDN"}
    lines(NEAR, STATE, 0, [f for f in inner if f["properties"]["ADM0_A3"] in big], 8)
    lines(NEAR, STATE, 65, [f for f in inner if f["properties"]["ADM0_A3"] not in big], 14)
    say("borders")
    areas(NEAR, TOWN, 60, [f for f in earth(folder, "ne_10m_urban_areas") if f["properties"]["area_sqkm"] > 6], 12, 2500)
    say("towns")
    roads = [f for f in earth(folder, "ne_10m_roads") if f["properties"]["featurecla"] == "Road" and "Ferry" not in (f["properties"]["type"] or "")]
    for zoom, low, high in ((60, 0, 4), (72, 5, 6), (82, 7, 8)):
        lines(NEAR, ROAD, zoom, [f for f in roads if low <= rank(f) <= high and (high < 7 or f["properties"]["continent"] == "North America")], 14)

    body, points = bytearray(), 0
    for level, layer, zoom, rings in out:
        body += struct.pack("<BBBB", level, layer, zoom, 0) + struct.pack("<H", len(rings))
        for ring in rings:
            pts = [(round(x), round(y)) for x, y in ring]
            pts = [p for i, p in enumerate(pts) if not i or p != pts[i - 1]]
            steps = array("h")
            for (ax, ay), (bx, by) in zip(pts, pts[1:]):
                n = max(1, math.ceil(max(abs(bx - ax), abs(by - ay)) / 32000))  # a step too long for two bytes goes in several
                last = (ax, ay)
                for k in range(1, n + 1):
                    at = (ax + (bx - ax) * k // n, ay + (by - ay) * k // n)
                    steps.extend((at[0] - last[0], at[1] - last[1]))
                    last = at
            points += len(steps) // 2 + 1
            body += struct.pack("<iiI", pts[0][0], pts[0][1], len(steps) // 2)
            if sys.byteorder == "big":
                steps.byteswap()
            body += steps.tobytes()
    print(f"world: {len(out)} pieces, {points} points, {len(body) / 1e6:.1f} MB")
    for lv in (FAR, NEAR):
        for la in range(7):
            print("  ", lv, la, sum(len(r) for a, b, _, rs in out if (a, b) == (lv, la) for r in rs))
    return b"HDDMAP1\n" + struct.pack("<I", len(out)) + bytes(body)


# ---------------------------------------------------------------- names.bin

COUNTRY_ALSO = {
    "US": ["USA", "U.S.A.", "US", "United States", "United States of America", "America"],
    "GB": ["UK", "U.K.", "United Kingdom", "Great Britain", "Britain"], "AE": ["UAE", "United Arab Emirates"],
    "CZ": ["Czech Republic", "Czechia"], "NL": ["Netherlands", "The Netherlands", "Holland"], "KR": ["South Korea", "Korea"],
    "TR": ["Turkey", "Türkiye"], "MM": ["Burma", "Myanmar"], "VA": ["Vatican", "Vatican City"], "CI": ["Ivory Coast"],
    "BS": ["Bahamas", "The Bahamas"], "RU": ["Russia"], "CD": ["Democratic Republic of the Congo"], "MK": ["Macedonia"], "SZ": ["Swaziland"],
}
# parts of the United Kingdom are used like countries: (name, latitude, longitude)
HOME_NATIONS = [("England", 52.6, -1.5), ("Scotland", 56.8, -4.2), ("Wales", 52.3, -3.7), ("Northern Ireland", 54.6, -6.7)]
PARK = {"NP": "National Park", "NM": "National Monument", "NHP": "National Historical Park", "NHS": "National Historic Site", "N MEM": "National Memorial",
        "NB": "National Battlefield", "NMP": "National Military Park", "NRA": "National Recreation Area", "N PRES": "National Preserve",
        "NS": "National Seashore", "NL": "National Lakeshore", "MEM": "Memorial", "PARK": "Park"}
# places many families have been to that neither source has: well-known parks and sights (name, country, state, latitude, longitude)
SIGHTS = """
Yosemite National Park|US|CA|37.865|-119.538
Yellowstone National Park|US|WY|44.6|-110.5
Grand Canyon National Park|US|AZ|36.107|-112.113
Grand Canyon|US|AZ|36.107|-112.113
Zion National Park|US|UT|37.298|-113.026
Bryce Canyon National Park|US|UT|37.593|-112.187
Arches National Park|US|UT|38.733|-109.593
Canyonlands National Park|US|UT|38.2|-109.93
Capitol Reef National Park|US|UT|38.291|-111.262
Glacier National Park|US|MT|48.76|-113.787
Grand Teton National Park|US|WY|43.79|-110.682
Rocky Mountain National Park|US|CO|40.343|-105.684
Crater Lake National Park|US|OR|42.941|-122.133
Crater Lake|US|OR|42.941|-122.109
Mount Rainier National Park|US|WA|46.88|-121.727
Olympic National Park|US|WA|47.802|-123.604
North Cascades National Park|US|WA|48.772|-121.299
Redwood National Park|US|CA|41.213|-124.005
Sequoia National Park|US|CA|36.486|-118.566
Kings Canyon National Park|US|CA|36.888|-118.555
Death Valley National Park|US|CA|36.505|-117.079
Joshua Tree National Park|US|CA|33.873|-115.901
Lassen Volcanic National Park|US|CA|40.498|-121.421
Pinnacles National Park|US|CA|36.491|-121.182
Channel Islands National Park|US|CA|34.007|-119.778
Great Basin National Park|US|NV|38.983|-114.3
Saguaro National Park|US|AZ|32.297|-111.167
Petrified Forest National Park|US|AZ|35.066|-109.781
Mesa Verde National Park|US|CO|37.231|-108.462
Great Sand Dunes National Park|US|CO|37.791|-105.594
Black Canyon of the Gunnison National Park|US|CO|38.575|-107.742
Carlsbad Caverns National Park|US|NM|32.148|-104.557
White Sands National Park|US|NM|32.787|-106.326
Big Bend National Park|US|TX|29.25|-103.25
Guadalupe Mountains National Park|US|TX|31.923|-104.871
Hot Springs National Park|US|AR|34.521|-93.042
Badlands National Park|US|SD|43.855|-102.34
Wind Cave National Park|US|SD|43.57|-103.483
Mount Rushmore|US|SD|43.879|-103.459
Theodore Roosevelt National Park|US|ND|46.979|-103.539
Voyageurs National Park|US|MN|48.484|-92.827
Isle Royale National Park|US|MI|48.0|-88.91
Mammoth Cave National Park|US|KY|37.187|-86.1
Great Smoky Mountains National Park|US|TN|35.612|-83.49
Shenandoah National Park|US|VA|38.293|-78.68
Cuyahoga Valley National Park|US|OH|41.281|-81.568
Acadia National Park|US|ME|44.339|-68.273
Everglades National Park|US|FL|25.287|-80.898
Biscayne National Park|US|FL|25.483|-80.208
Dry Tortugas National Park|US|FL|24.628|-82.873
Denali National Park|US|AK|63.115|-151.193
Kenai Fjords National Park|US|AK|59.918|-149.65
Glacier Bay National Park|US|AK|58.666|-136.9
Haleakala National Park|US|HI|20.72|-156.156
Hawaii Volcanoes National Park|US|HI|19.419|-155.289
Niagara Falls|US|NY|43.083|-79.074
Hoover Dam|US|NV|36.016|-114.738
Monument Valley|US|UT|36.998|-110.098
Lake Powell|US|UT|37.068|-111.243
Lake Mead|US|NV|36.144|-114.414
Death Valley|US|CA|36.505|-117.079
Big Sur|US|CA|36.27|-121.807
Lake Tahoe|US|CA|39.096|-120.032
Lake Tahoe|US|NV|39.096|-120.032
Mount Hood|US|OR|45.374|-121.696
Mount St. Helens|US|WA|46.191|-122.194
Devils Tower|US|WY|44.59|-104.715
Outer Banks|US|NC|35.56|-75.47
Cape Cod|US|MA|41.68|-70.2
Martha's Vineyard|US|MA|41.389|-70.614
Nantucket|US|MA|41.283|-70.099
Long Island|US|NY|40.79|-73.13
Walt Disney World|US|FL|28.385|-81.564
Disney World|US|FL|28.385|-81.564
Disneyland|US|CA|33.812|-117.919
Kennedy Space Center|US|FL|28.573|-80.649
Florida Keys|US|FL|24.75|-81.0
Oahu|US|HI|21.45|-158.0
Maui|US|HI|20.8|-156.33
Kauai|US|HI|22.05|-159.53
Big Island|US|HI|19.6|-155.5
Banff National Park|CA||51.497|-115.928
Jasper National Park|CA||52.873|-117.954
Yoho National Park|CA||51.466|-116.585
Vancouver Island|CA||49.65|-125.45
Stonehenge|GB||51.179|-1.826
Loch Ness|GB||57.323|-4.424
Lake District|GB||54.46|-3.09
Isle of Skye|GB||57.27|-6.215
Mont Saint-Michel|FR||48.636|-1.511
Lake Como|IT||46.016|9.257
Lake Garda|IT||45.605|10.635
Cinque Terre|IT||44.127|9.709
Amalfi Coast|IT||40.633|14.603
Santorini|GR||36.393|25.461
Mykonos|GR||37.446|25.329
Crete|GR||35.24|24.81
Bali|ID||-8.41|115.19
Machu Picchu|PE||-13.163|-72.545
Great Barrier Reef|AU||-18.286|147.7
Uluru|AU||-25.345|131.037
Mount Fuji|JP||35.361|138.727
Great Wall of China|CN||40.432|116.57
Taj Mahal|IN||27.175|78.042
"""


def town_zoom(people: int) -> int:
    for least, zoom in ((5_000_000, 32), (2_000_000, 42), (700_000, 50), (250_000, 58), (100_000, 66), (30_000, 76), (10_000, 86), (3_000, 96), (1_000, 105)):
        if people >= least:
            return zoom
    return 112


def names(folder: str) -> bytes:
    from shapely.geometry import shape

    countries = geonames(folder, "countries")
    codes = sorted(countries)
    at = {c: i + 1 for i, c in enumerate(codes)}  # 0: no country
    states: list[tuple[int, str]] = [(0, "")]     # (country, GeoNames' code of the state); 0: not known
    state_at: dict = {}
    rows = {}

    def state(country: str, code: str) -> int:
        k = (at.get(country, 0), code)
        if not code or not k[0]:
            return 0
        if k not in state_at:
            state_at[k] = len(states)
            states.append(k)
        return state_at[k]

    def row(name, kind, lat, lon, country="", st=0, people=0, zoom=255):
        name = " ".join((name or "").split())
        if not atlas.fold(name) or len(name) > 90:
            return
        x, y = atlas.to_world(lat, lon)
        k = (atlas.fold(name), kind, at.get(country, 0), st, round(x) // 400, round(y) // 400)
        if k not in rows or rows[k][5] < people:
            rows[k] = (name, kind, at.get(country, 0), st, zoom, people, round(x), round(y))

    a3 = {}
    for f in sorted(earth(folder, "ne_10m_admin_0_countries"), key=lambda f: f["properties"]["LABELRANK"]):
        p = f["properties"]
        code = next((c for c in (p["ISO_A2_EH"], p["ISO_A2"]) if c in at), None)
        if not code or code in a3.values():
            continue
        a3[p["ADM0_A3"]] = code
        shown = {"US": "United States"}.get(code, p["NAME_LONG"] if "." in p["NAME"] else p["NAME"])
        row(shown, atlas.COUNTRY, p["LABEL_Y"], p["LABEL_X"], code, people=int(p["POP_EST"] or 0), zoom=min(250, round(10 * max(1.6, p["MIN_LABEL"]))))
        for other in {p["ADMIN"], p["NAME"], p["NAME_EN"], p["NAME_LONG"], countries[code]["name"], *COUNTRY_ALSO.get(code, ())} - {shown, None}:
            row(other, atlas.COUNTRY, p["LABEL_Y"], p["LABEL_X"], code)
    for name, lat, lon in HOME_NATIONS:
        row(name, atlas.STATE, lat, lon, "GB", zoom=52)

    groups: dict = {}
    for f in earth(folder, "ne_10m_admin_1_states_provinces"):
        p = f["properties"]
        code = a3.get(p["adm0_a3"])
        if not code or p["latitude"] is None:
            continue
        gn = (p["gn_a1_code"] or "").partition(".")[2] if p["gn_level"] == 1 else ""
        st = state(code, gn)
        big = code in ("US", "CA", "AU", "MX", "BR", "IN", "CN")
        shown = p["name_en"] if p["name_en"] and code != "US" else p["name"]
        if shown:
            row(shown, atlas.STATE, p["latitude"], p["longitude"], code, st, zoom=round(10 * max(3.4 if code == "US" else 3.8, p["min_label"] or 9)) if big else 72)
        if p["name"] != shown:
            row(p["name"], atlas.STATE, p["latitude"], p["longitude"], code, st)
        if p["region"] and p["gn_level"] != 1:
            groups.setdefault((code, p["region"]), []).append((p["latitude"], p["longitude"]))
        if code == "US" and p["postal"]:
            row(p["postal"], atlas.STATE, p["latitude"], p["longitude"], code, st)
    for (code, name), pts in groups.items():
        row(name, atlas.STATE, sum(a for a, _ in pts) / len(pts), sum(b for _, b in pts) / len(pts), code)

    for f in earth(folder, "ne_10m_admin_2_counties"):
        p = f["properties"]
        if p["ISO_A2"] == "US" and p["NAME"]:
            kind = p["TYPE_EN"] if p["TYPE_EN"] in ("Parish", "Borough") else "County"
            row(re.sub(r" (County|Parish|Borough)$", "", p["NAME"]) + " " + kind, atlas.NATURE, p["latitude"], p["longitude"], "US", state("US", p["REGION"]))

    others = 0
    for c in geonames(folder, "cities500").values():
        st = state(c["countrycode"], c["admin1code"])
        row(c["name"], atlas.TOWN, c["latitude"], c["longitude"], c["countrycode"], st, c["population"], town_zoom(c["population"]))
        if c["population"] >= 300_000:
            for other in {a for a in c["alternatenames"] if re.fullmatch(r"[A-Za-z][A-Za-z .'-]{3,30}", a) and not a.isupper()}:
                if atlas.fold(other) != atlas.fold(c["name"]):
                    row(other, atlas.TOWN, c["latitude"], c["longitude"], c["countrycode"], st, c["population"] // 4)  # the town really called that goes first
                    others += 1

    def spot(f):
        g = shape(f["geometry"]).representative_point()
        return g.y, g.x

    for line in SIGHTS.strip().splitlines():
        name, code, st, lat, lon = line.split("|")
        row(name, atlas.NATURE, float(lat), float(lon), code, state(code, st), 1, 82 if "National Park" in name else 255)
    for f in earth(folder, "ne_10m_parks_and_protected_lands_point"):
        p = f["properties"]
        short = re.fullmatch(r"(.+?) ((?:N )?[A-Z]+)", p["unit_name"] or "")
        if short and short[2] in PARK:
            row(f"{short[1]} {PARK[short[2]]}", atlas.NATURE, *spot(f), "US", 0, 0, 92)
    for name, field in (("ne_10m_lakes", "name"), ("ne_10m_geography_regions_points", "name"), ("ne_10m_geography_regions_elevation_points", "name"),
                        ("ne_10m_geography_regions_polys", "NAME"), ("ne_10m_geography_marine_polys", "name")):
        for f in earth(folder, name):
            p = f["properties"]
            kind = (p.get("FEATURECLA") or p.get("featurecla") or "").lower()
            label = p.get(field)
            if not label or kind in ("continent", "geoarea", "plateau", "dragons-be-here") or not label.isprintable():
                continue
            low = p.get("min_label") or p.get("MIN_LABEL") or p.get("min_zoom") or 8
            row(label.title() if label.isupper() else label, atlas.NATURE, *spot(f), zoom=min(120, round(10 * low) + 12))

    got = sorted(rows.values(), key=lambda r: (atlas.fold(r[0]).encode(), r[1], -r[5], r))
    blob, starts = bytearray(), array("I")
    for r in got:
        starts.append(len(blob))
        blob += r[0].encode("utf-8") + b"\n"
    columns = [starts, array("I", (min(max(r[6], 0), W - 1) for r in got)), array("I", (min(max(r[7], 0), W - 1) for r in got)),
               array("I", (r[5] for r in got)), array("H", (r[3] for r in got)), array("B", (r[2] for r in got)),
               array("B", (r[1] for r in got)), array("B", (r[4] for r in got))]
    head = json.dumps({"rows": len(got), "countries": ["", *codes], "states": states}, separators=(",", ":")).encode()
    if sys.byteorder == "big":
        for c in columns:
            c.byteswap()
    raw = struct.pack("<I", len(head)) + head + b"".join(c.tobytes() for c in columns) + bytes(blob)
    print(f"names: {len(got)} ({others} other names), {len(raw) / 1e6:.1f} MB")
    return zlib.compress(raw, 9)


def main(folder: str) -> None:
    os.makedirs(folder, exist_ok=True)
    os.makedirs(OUT, exist_ok=True)
    for name, data in (("names.bin", names(folder)), ("world.bin", shapes(folder))):
        with open(os.path.join(OUT, name), "wb") as f:
            f.write(data)
        print(f"{name}: {len(data) / 1e6:.2f} MB, {len(zlib.compress(data, 9)) / 1e6:.2f} MB packed, sha256 {hashlib.sha256(data).hexdigest()[:16]}")


if __name__ == "__main__":
    main(sys.argv[1])

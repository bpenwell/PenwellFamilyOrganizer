"""The photo map: where a photo is (photomap.py), the app's own list of places (atlas.py), and that both stay off the internet."""
import json
import os
import re
import socket
import struct

import pytest

from familyphotos import atlas, claude_tags, paths, photomap, search

from .test_app import call, env, lib, server  # noqa: F401  (fixtures and helper)

LAKE = "SELECT id FROM photos WHERE folder='Pictures/2005 Lake Trip' ORDER BY id"


def ids_of(lib, sql=LAKE):  # noqa: F811
    return [r[0] for r in lib.conn().execute(sql)]


def asked(server, path):  # noqa: F811
    return json.loads(call(server, path)[1])


def km_from(spot, lat, lon):
    return float(atlas.km(*atlas.to_world(lat, lon), spot[0], spot[1]))


@pytest.mark.parametrize("tag, how, lat, lon", [
    ("USA/Maine/Bar Harbor", atlas.EXACT, 44.39, -68.20),
    ("USA/ME/Bar Harbor", atlas.EXACT, 44.39, -68.20),
    ("Maine/Bar Harbor", atlas.EXACT, 44.39, -68.20),
    ("United States/Minnesota/St. Paul", atlas.EXACT, 44.94, -93.1),
    ("USA/Maine/Bar Harbor/The old school", atlas.EXACT, 44.39, -68.20),  # the town it's in
    ("USA/Maine/Acadia National Park", atlas.EXACT, 44.34, -68.27),
    ("USA/Lake Okeechobee", atlas.EXACT, 26.95, -80.8),
    ("USA/Georgia/Macon", atlas.EXACT, 32.84, -83.63),
    ("Georgia/Macon", atlas.EXACT, 32.84, -83.63),
    ("Georgia/Tbilisi", atlas.EXACT, 41.69, 44.83),
    ("Canada/Quebec/Montreal", atlas.EXACT, 45.51, -73.59),
    ("Italy/Rome", atlas.EXACT, 41.9, 12.5),
    ("UK/England/London", atlas.EXACT, 51.51, -.13),
    ("Mexico/Cancun", atlas.EXACT, 21.17, -86.85),
    ("Australia/Tasmania/Hobart", atlas.EXACT, -42.88, 147.33),
    ("Japan/Kyoto", atlas.EXACT, 35.02, 135.75),
    ("Paris", atlas.EXACT, 48.85, 2.35),
    ("Monaco", atlas.EXACT, 43.74, 7.41),
    ("USA/Maine/Cabin", atlas.WIDE, 45.2, -69.2),
    ("USA/New York", atlas.WIDE, 43.2, -75.3),
    ("USA/Vermont", atlas.WIDE, 44.1, -72.7),
])
def test_a_places_tag_is_found_without_the_internet(tag, how, lat, lon):
    spot = atlas.resolve(tag)
    assert spot and spot.how == how, spot
    assert km_from(spot, lat, lon) < 25


@pytest.mark.parametrize("tag", ["Cabin", "Home", "Grandma's house", "the lake", "", "/", "🏠"])
def test_a_name_of_ones_own_is_never_guessed(tag):
    assert atlas.resolve(tag) is None


def test_words_for_a_spot():
    at = lambda lat, lon: atlas.near(*atlas.to_world(lat, lon))  # noqa: E731
    assert at(44.385, -68.21) == "Bar Harbor, Maine"
    assert at(43.77, 11.25) == "Florence, Italy"
    assert at(48.86, 2.34) == "Paris, France"
    assert at(0, -140) == ""  # the middle of the ocean
    named = [n[2] for n in atlas.labels(0, 0, atlas.WORLD, atlas.WORLD, 2)]
    assert {"United States", "China", "Brazil"} <= set(named)


def test_the_map_file_can_be_read_to_the_end():
    with open(os.path.join(paths.web_dir(), "map", "world.bin"), "rb") as f:
        raw = f.read()
    assert raw[:8] == b"HDDMAP1\n"
    n, at, layers = struct.unpack_from("<I", raw, 8)[0], 12, set()
    for _ in range(n):
        level, layer, _, _, rings = struct.unpack_from("<BBBBH", raw, at)
        layers.add((level, layer))
        at += 6
        for _ in range(rings):
            at += 12 + 4 * struct.unpack_from("<I", raw, at + 8)[0]
    assert at == len(raw) and {(0, 0), (1, 0), (1, 3), (1, 5)} <= layers
    assert len(raw) < 7e6 and os.path.getsize(os.path.join(paths.web_dir(), "map", "names.bin")) < 6e6  # it's in every download


def test_where_each_photo_is(lib):  # noqa: F811
    ids = ids_of(lib)
    lib.set_tag(ids[0], "Places", "Italy/Rome", "claude")
    lib.set_tag(ids[0], "Places", "Italy", "user")          # the exact one goes first
    lib.set_tag(ids[1], "Places", "USA/Vermont", "user")
    lib.set_tag(ids[2], "Places", "Our secret spot", "user")
    lib.set_tag(ids[3], "Places", "France/Paris", "claude")
    lib.conn().execute("UPDATE photo_tags SET status='rejected' WHERE photo_id=?", (ids[3],))
    maine = ids_of(lib, "SELECT id FROM photos WHERE lat IS NOT NULL")
    lib.set_tag(maine[0], "Places", "France/Paris", "user")  # it has a location of its own
    lib.conn().commit()
    ix = photomap.index(lib)
    at = {int(i): (int(x), int(y), int(h)) for i, x, y, h in zip(ix.ids, ix.x, ix.y, ix.how)}
    assert km_from(at[ids[0]], 41.9, 12.5) < 10 and at[ids[0]][2] == photomap.PLACE
    assert at[ids[1]][2] == photomap.WIDE
    assert at[ids[2]][2] == at[ids[3]][2] == photomap.NOWHERE
    assert km_from(at[maine[0]], 44.3876, -68.2039) < 1 and at[maine[0]][2] == photomap.GPS

    over = photomap.overview(lib)
    live = lib.conn().execute(f"SELECT COUNT(*) FROM photos p WHERE {photomap.LIVE}").fetchone()[0]
    assert over["on_map"] == sum(p[2] for p in over["points"]) == 3 and over["wide"] == 1
    assert over["on_map"] + over["nowhere"] == live
    assert photomap.overview(lib, {"leaving": {ids[0]}})["on_map"] == 2


def test_a_place_only_the_family_knows_is_where_its_photos_were_taken(lib):  # noqa: F811
    ids = ids_of(lib)
    c = lib.conn()
    for i, lon in zip(ids[:2], (-68.9, -68.901)):
        c.execute("UPDATE photos SET lat=45.4, lon=? WHERE id=?", (lon, i))
    claude_tags.this_is(lib, ids[:3], "Cabin", "USA/Maine")
    ix = photomap.index(lib)
    k = list(ix.ids).index(ids[2])
    assert ix.how[k] == photomap.PLACE and km_from((ix.x[k], ix.y[k]), 45.4, -68.9) < 2
    assert km_from(photomap.place_spot(lib, "Cabin", "USA/Maine", search.place_tag_ids(lib, "Cabin")), 45.4, -68.9) < 2
    c.execute("UPDATE photos SET lat=36, lon=-115 WHERE id=?", (ids[0],))  # one of the two was taken far away: no telling
    c.commit()
    assert photomap.index(lib).how[k] == photomap.WIDE
    assert photomap.place_spot(lib, "Cabin", "USA/Maine", search.place_tag_ids(lib, "Cabin")) is None


def test_a_spot_opens_the_photos_it_counts(lib):  # noqa: F811
    ids = ids_of(lib)
    lib.set_tag(ids[0], "Places", "USA/Maine/Bar Harbor", "user")
    lib.set_tag(ids[1], "Places", "USA/Maine", "user")
    lib.conn().commit()
    points = photomap.overview(lib)["points"]
    for level in (2, 9, photomap.FINEST):
        down, squares = photomap.BITS - level, {}
        for x, y, n, _, _, wide in points:
            key = f"{level}{'w' if wide else 'e'}:{x >> down}_{y >> down}"
            squares[key] = squares.get(key, 0) + n
        for key, n in squares.items():
            assert search.find_photos(lib, {"spot": [key], "nodocs": ["1"]})["total"] == n == photomap.about(lib, key)["total"]
    none = search.find_photos(lib, {"spot": ["none"], "nodocs": ["1"]})
    assert none["total"] == photomap.overview(lib)["nowhere"]
    x, y = next(p for p in points if not p[5])[:2]
    for level in (5, 11):
        down = photomap.BITS - level
        got = photomap.about(lib, f"{level}e:{x >> down}_{y >> down}")
        assert got["name"] == "Near Bar Harbor, Maine" and got["places"][0]["name"] == "Bar Harbor"
    wide = next(p for p in points if p[5])
    assert photomap.about(lib, f"11w:{wide[0] >> 9}_{wide[1] >> 9}")["name"] == "Somewhere in Maine"
    for odd in ("", "11", "99:1_1", "11:1", "11:1_1;DROP", "3:9999999_1"):
        assert photomap.members(lib, odd) == []


def test_archived_and_odd_locations_are_left_out(lib):  # noqa: F811
    c, ids = lib.conn(), ids_of(lib)
    maine = ids_of(lib, "SELECT id FROM photos WHERE lat IS NOT NULL")
    c.execute("UPDATE photos SET status='archived' WHERE id=?", (maine[0],))
    c.execute("UPDATE photos SET lat=999, lon=5 WHERE id=?", (ids[0],))
    c.execute("UPDATE photos SET lat=0, lon=0 WHERE id=?", (ids[1],))
    c.execute("UPDATE photos SET lat=90, lon=180 WHERE id=?", (ids[2],))
    c.commit()
    over = photomap.overview(lib)
    assert over["on_map"] == 1 and all(0 <= v < atlas.WORLD for v in over["points"][0][:2])


def test_a_library_without_photos_has_an_empty_map(lib):  # noqa: F811
    lib.conn().execute("DELETE FROM photos")
    lib.conn().commit()
    assert photomap.overview(lib) == {"points": [], "on_map": 0, "nowhere": 0, "wide": 0}


def test_the_page_gets_it_and_nothing_goes_out(server, lib, monkeypatch):  # noqa: F811
    from familyphotos import server as srv_mod

    srv_mod.open_library(lib.info["volume_id"])
    real = socket.socket.connect

    def only_here(self, address, *a):
        assert not isinstance(address, tuple) or address[0] in ("127.0.0.1", "localhost", "::1"), f"the map asked {address}"
        return real(self, address, *a)
    monkeypatch.setattr(socket.socket, "connect", only_here)
    before = {f: os.stat(os.path.join(lib.lib_dir, f)).st_mtime_ns for f in os.listdir(lib.lib_dir) if f.endswith(".json")}
    got = asked(server, "/api/map")
    assert got["on_map"] == 1
    x, y = got["points"][0][:2]
    assert asked(server, f"/api/map/spot?spot=11:{x >> 9}_{y >> 9}")["total"] == 1
    names = asked(server, f"/api/map/names?x0={x - 9000}&x1={x + 9000}&y0={y - 9000}&y1={y + 9000}&z=8")["names"]
    assert "Bangor" in [n[2] for n in names]
    assert before == {f: os.stat(os.path.join(lib.lib_dir, f)).st_mtime_ns for f in before}
    lib2 = srv_mod.STATE.lib
    lib2.set_tag(ids_of(lib2)[0], "Places", "Italy/Rome", "user")
    lib2.conn().commit()
    assert asked(server, "/api/map")["on_map"] == 2  # a change shows at once


def test_the_map_page_asks_nothing_of_another_computer():
    for name in ("photomap.js", "photomap.css"):
        with open(os.path.join(paths.web_dir(), name), encoding="utf-8") as f:
            assert not re.search(r"https?:|//[a-z]+\.[a-z]", f.read())

"""The × on a word below the search box: what is left of the search without it (`without` on every chip)."""
import pytest

from familyphotos import search, videos
from familyphotos.catalog import Library

from .test_app import env  # noqa: F401  (fixture)


@pytest.fixture()
def lib(tmp_path):
    lib = Library.create(str(tmp_path), str(tmp_path / "_PhotoLibrary"), "Test", "v1", "drive")
    for grp, name in (("People", "Alex"), ("People", "Sam"), ("Places", "Maine"), ("Things", "bonfire"),
                      ("Keywords", "the farm")):
        lib.tag_id(grp, name)
    lib.conn().commit()
    return lib


@pytest.mark.parametrize("q, label, left", [
    ("merv", "merv", ""),
    ("photos of merv", "merv", ""),
    ("Alex and Sam", "Sam", "Alex"),
    ("Alex and Sam", "Alex", "Sam"),
    ("bonfire in Maine", "bonfire", "Maine"),
    ("bonfire in Maine", "Maine", "bonfire"),
    ("Alex merv 1996", "merv", "Alex 1996"),
    ("Alex merv 1996", "1996", "Alex merv"),
    ("Alex, Sam and merv", "Sam", "Alex and merv"),
    ("merv the farm", "merv", "the farm"),
    ("merv zebra Alex", "merv zebra", "Alex"),
    ('"lake house" 1994', "1994", '"lake house"'),
    ('"lake house" 1994', "\u201clake house\u201d", "1994"),
    ("Alex 1990s beach", "1990s", "Alex beach"),
    ("Alex 1995 to 1999", "1995\u20131999", "Alex"),
    ("blurry Alex", "Blurry", "Alex"),
    ("favorite videos of Alex", "Videos", "favorite of Alex"),
    ("Zoe\u0301 Alex", "Alex", "Zoe\u0301"),
])
def test_what_is_left_without_a_word(lib, q, label, left):
    chips = {ch["label"]: ch for ch in search.parse_query(lib, q)}
    assert chips[label]["without"] == left
    assert all("spans" not in ch and "needed_by" not in ch for ch in chips.values())


def test_an_age_goes_with_its_person(lib):
    chips = {ch["type"]: ch for ch in search.parse_query(lib, "Alex when he was 10 in Maine") if ch["label"] != "Maine"}
    assert chips["tag"]["without"] == "Maine"
    assert chips["age"]["without"] == "Alex in Maine"


def test_every_search_can_be_emptied_one_word_at_a_time(lib):
    for q in ("Alex's birthday 1996 bonfire merv", '"lake house" Alex at 10 Sam/Maine', "live photos of Alex, July 4 2005"):
        while q:
            chips = search.parse_query(lib, q)
            assert chips and len(chips[0]["without"]) < len(q)
            q = chips[0]["without"]


def test_videos_keep_the_tape(lib):
    def left(q):
        return {ch["label"]: ch["without"] for ch in videos.find_videos(lib, {"q": [q]})["chips"]}

    assert left("Alex tape 12 merv") == {"Alex": "tape 12 merv", "merv": "Alex tape 12", "Tape 12": "Alex merv"}

"""A search looks everywhere for a word, whatever kind of tag it also is; what it turned out to be is told afterwards."""
import os

import pytest

from familyphotos import search, videos
from familyphotos.catalog import says

from .test_app import env, lib, paths_of, scan  # noqa: F401  (fixtures and helpers)
from .test_exact_search import LAKE, MAINE, _story
from .test_ui import app_url, page  # noqa: F401  (fixtures)

A, B, C, D = LAKE


def _id(lib, path):  # noqa: F811
    return lib.conn().execute("SELECT id FROM photos WHERE path=?", (path,)).fetchone()[0]


def _tag(lib, path, grp, name, status="ok"):  # noqa: F811
    lib.set_tag(_id(lib, path), grp, name, "user", 1.0, status)
    lib.conn().commit()


@pytest.fixture()
def emails(lib):  # noqa: F811
    _tag(lib, A, "Things", "email")
    _tag(lib, B, "Keywords", "Email to Theo")
    _tag(lib, C, "Keywords", "Email to Sam")
    return lib


@pytest.mark.parametrize("text, words, how, yes", [
    ("Emailed pictures", "email", "start", True),
    ("Emailed pictures", "email", "word", False),
    ("Gmail", "mail", "start", False),
    ("Gmail", "mail", "part", True),
    ("Two boats", "boat", "word", True),
    ("Anniversary", "ann", "word", False),
    ("Grandma\u2019s house", "grandma", "word", True),
    ("Grandma's house", "grandmas", "part", True),
    ("Red T-shirt", "tshirt", "start", True),
    ("Bar_Harbor", "bar harbor", "word", True),
    ("Jos\u00e9", "jose", "word", True),
    ("2005Christmas", "christmas", "word", True),
    ("IMG_12005", "2005", "word", False),
    (None, "x", "part", False),
])
def test_says(text, words, how, yes):
    assert says(text, words, how) is yes


def test_a_tag_never_hides_longer_tags(emails):
    assert paths_of(emails, "email") == [A, B, C]  # was only the photo tagged "email"
    assert paths_of(emails, "email to") == [A, B, C]
    assert paths_of(emails, "ema") == [A, B, C]
    for q in ("email to Theo", "Email to theo", "email theo"):
        assert B in paths_of(emails, q) and C not in paths_of(emails, q), q
    assert paths_of(emails, "email to sa") == paths_of(emails, "sam email") == [C]


def test_a_tag_is_also_looked_for_in_every_other_field(lib):  # noqa: F811
    _tag(lib, A, "Things", "canoe")
    _story(lib, B, "We went canoeing all day")
    c = lib.conn()
    c.execute("UPDATE events SET name='Canoe race' WHERE id=(SELECT event_id FROM photos WHERE path=?)", (MAINE,))
    c.execute("UPDATE photos SET camera_model='Canoe 300' WHERE path=?", (D,))
    c.commit()
    got = paths_of(lib, "canoe")
    assert {A, B, MAINE, D} <= set(got)
    assert {A, MAINE, D} <= set(paths_of(lib, "canoes"))
    found = search.find_photos(lib, {"q": ["canoe"]})["found"]
    assert [(t["name"], t["n"]) for t in found["tags"]] == [("canoe", 1)]
    assert found["stories"] == 1 and found["events"] >= 1 and found["camera"] == 1


def test_names_count_only_as_whole_words(lib):  # noqa: F811
    _tag(lib, A, "People", "Ann")
    _tag(lib, B, "Events", "Anniversary")
    _tag(lib, C, "People", "Ann Miller")
    assert paths_of(lib, "Ann") == [A, C]
    # the People page's link is exactly that person
    assert [i["path"] for i in search.find_photos(lib, {"person": ["ann"]})["items"]] == [A]


def test_a_tag_that_was_said_no_to_stays_away(lib):  # noqa: F811
    _tag(lib, A, "Things", "lake", "rejected")
    _tag(lib, B, "Things", "lake")
    assert A not in paths_of(lib, "lake") and B in paths_of(lib, "lake")


def test_dates_the_way_people_type_them(lib):  # noqa: F811
    for q in ("2005-07-04", "7/4/2005", "July 4 2005"):
        assert A in paths_of(lib, q), q
    assert set(LAKE) <= set(paths_of(lib, "2005-07")) and set(LAKE) <= set(paths_of(lib, "7/2005"))
    assert "Pictures/Downloads 2016-03-02/scan0001.jpg" in paths_of(lib, "2016-03-02")  # a folder's name
    assert search._after("2005-12") == "2006-01" and search._after("2005-12-31") == "2006-01-01"
    assert not any(ch["type"] == "date" for ch in search.parse_query(lib, "13/45/2005"))


def test_a_year_in_a_name(lib):  # noqa: F811
    _tag(lib, MAINE, "Keywords", "Class of 1985")
    assert paths_of(lib, "class of 1985") == [MAINE]
    assert paths_of(lib, "1985 class") == [MAINE]
    assert MAINE in paths_of(lib, "1985")


def test_small_words_and_look_words(lib):  # noqa: F811
    assert set(LAKE) <= set(paths_of(lib, "trip")) and MAINE not in paths_of(lib, "trip")  # was every photo
    _tag(lib, MAINE, "Pets", "Fuzzy")
    assert paths_of(lib, "fuzzy") == [MAINE]  # the cat, not blurry photos


def test_a_typo_inside_a_longer_name(lib):  # noqa: F811
    _tag(lib, A, "Events", "Lake Tahoe Trip")
    dym = search.find_photos(lib, {"q": ["taheo"]})["did_you_mean"]
    assert dym["query"] == "tahoe" and dym["total"] == 1


def test_videos_tab_looks_everywhere_too(lib):  # noqa: F811
    c = lib.conn()
    pid = c.execute("SELECT id FROM photos WHERE kind='video' LIMIT 1").fetchone()[0]
    _tag(lib, A, "Things", "email")
    lib.set_tag(pid, "Keywords", "Email to Theo", "user")
    c.commit()
    assert [i["id"] for i in videos.find_videos(lib, {"q": ["email"]})["items"]] == [pid]


def test_page_says_where_it_was_found(page):  # noqa: F811
    from familyphotos import server

    lib_ = server.STATE.require_lib()
    _tag(lib_, A, "Things", "email")
    _tag(lib_, B, "Keywords", "Email to Theo")
    page.locator("header.top input[type=search], .hero-input").first.fill("email")
    page.wait_for_selector(".found-note")
    assert "2 items" in page.inner_text("#chips .total")
    assert "thing" not in page.inner_text("#chips .chip").lower()
    if os.environ.get("SEARCH_SHOT"):
        page.screenshot(path=os.environ["SEARCH_SHOT"])
    page.click(".found-note button:has-text('Email to Theo')")
    page.wait_for_function("document.querySelector('#chips .total').innerText.startsWith('1 ')")
    assert page.locator("#chips .chip", has_text="Email to Theo").count() == 1

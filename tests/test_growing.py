"""Growing up (growing.py, growing.js): a row for every age, the then-and-now pair, and who the home page offers."""
import datetime as dt
import os

import pytest

from familyphotos import growing, server as srv_mod

from .test_app import env, lib  # noqa: F401  (fixtures)
from .test_birthdays import album, playwright  # noqa: F401  (fixture)
from .test_ui import app_url  # noqa: F401  (fixture)

BORN = "2018-06-12"
TODAY = dt.date(2025, 1, 10)


def page(lib, name="Theo"):  # noqa: F811
    return growing.growing(lib, name, TODAY)


def rows(lib, name="Theo"):  # noqa: F811
    return [(r["label"], r["count"]) for r in page(lib, name)["rows"]]


def test_a_row_for_every_age(lib, album):  # noqa: F811
    lib.set_person("Theo", BORN, "")
    for when in ("2018-06-15", "2019-06-11", "2019-06-12", "2021-06-11", "2024-12-01"):
        album(when, "Theo")
    album("2020-01-01", "Sam")
    assert rows(lib) == [("First year", 2), ("1 year old", 1), ("2 years old", 1), ("6 years old", 1)]
    p = page(lib, "theo")  # whatever the capitals
    assert (p["name"], p["shown"], p["tagged"], p["before"], p["unsure"], p["about"], p["now"]) == ("Theo", 5, 5, 0, 0, False, True)
    assert p["rows"][0]["items"][0]["months"] == 0 and p["rows"][0]["items"][1]["months"] == 11


def test_a_full_first_year_gets_a_row_for_every_three_months(lib, album, monkeypatch):  # noqa: F811
    monkeypatch.setattr(growing, "FEW_BABY", 4)
    lib.set_person("Theo", BORN, "")
    for when in ("2018-06-12", "2018-09-11", "2018-09-12", "2019-06-11", "2019-07-01"):
        album(when, "Theo")
    assert rows(lib) == [("Newborn", 2), ("3 to 5 months", 1), ("9 to 11 months", 1), ("1 year old", 1)]
    assert len(growing.one_age(lib, "Theo", "m0")) == 2
    lib.set_person("Theo", "2018", "")  # only the year is known: no months
    assert rows(lib) == [("First year", 3), ("1 year old", 2)]
    assert page(lib)["about"]


def test_grown_ups_get_wider_rows(lib, album):  # noqa: F811
    lib.set_person("Rosa", "1920-02-03", "")
    for when in ("1937-05-01", "1938-05-01", "1940-01-01", "1945-01-01", "1955-01-01", "2021-01-01"):
        album(when, "Rosa")
    assert rows(lib, "Rosa") == [("17 years old", 1), ("18 and 19", 2), ("In their 20s", 1), ("In their 30s", 1), ("100 and over", 1)]
    assert page(lib, "Rosa")["now"] is False  # the last photo is years old: "Later", not "Now"


def test_what_is_left_out_is_counted(lib, album):  # noqa: F811
    lib.set_person("Theo", BORN, "")
    album("2020-01-01", "Theo")
    album("2020-01-02", "Theo", source="folder")  # a guessed date
    album("2010-01-02", "Theo")  # before he was born
    album("2020-01-03", "Theo", status="rejected")  # not him
    away = album("2020-01-04", "Theo")
    c = lib.conn()
    c.execute("UPDATE photos SET status='archived' WHERE path=?", (away,))
    c.commit()
    p = page(lib)
    assert (p["shown"], p["unsure"], p["before"], p["tagged"]) == (1, 1, 1, 3)
    assert p["pairs"] == []  # one age: nothing to compare


def test_without_a_birth_date_or_a_name(lib, album):  # noqa: F811
    album("2020-01-01", "Theo")
    p = page(lib)
    assert p["birth_date"] is None and p["rows"] == [] and p["tagged"] == 1
    assert page(lib, "Nobody") is None and growing.one_age(lib, "Nobody", "1") == []


def test_a_row_picks_favorites_and_spreads_over_the_year(lib, album, monkeypatch):  # noqa: F811
    monkeypatch.setattr(growing, "ALL_IF", 2)
    monkeypatch.setattr(growing, "PER_ROW", 2)
    lib.set_person("Theo", BORN, "")
    first = [album(f"2020-07-0{i}", "Theo", "Sam", "Jo") for i in (1, 2)]
    alone = album("2020-12-01", "Theo")
    album("2020-12-02", "Theo", "Sam", "Jo")
    c = lib.conn()
    c.execute("UPDATE photos SET priority=1 WHERE path=?", (first[1],))
    c.commit()
    r = page(lib)["rows"][0]
    ids = {x[0]: x[1] for x in c.execute("SELECT id, path FROM photos")}
    assert r["count"] == 4 and [ids[i["id"]] for i in r["items"]] == [first[1], alone]
    assert len(growing.one_age(lib, "Theo", "2")) == 4


def test_then_and_now(lib, album):  # noqa: F811
    lib.set_person("Theo", BORN, "")
    baby, clip, big = album("2018-07-01", "Theo"), album("2024-11-02", "Theo"), album("2024-11-01", "Theo")
    c = lib.conn()
    c.execute("UPDATE photos SET kind='video' WHERE path=?", (clip,))
    c.commit()
    ids = {x[0]: x[1] for x in c.execute("SELECT id, path FROM photos")}
    p = page(lib)
    assert [[ids[x["id"]] for x in pair] for pair in p["pairs"]] == [[baby, big]]  # a video is in its row, never in the pair
    assert p["rows"][-1]["count"] == 2


def test_who_the_home_page_offers(lib, album):  # noqa: F811
    lib.set_person("Theo", BORN, "")
    lib.set_person("Sam", "2016-03-14", "")
    lib.set_person("Rosa", "1950-01-01", "")  # scans of her as a child
    lib.set_person("Max", "1980-01-01", "")   # only as a grown-up
    lib.set_person("Kit", "2020-01-01", "")   # one age only
    for when, who in (("2019-07-01", "Theo"), ("2022-07-01", "Theo"), ("2019-07-02", "Sam"), ("2022-07-02", "Sam"), ("1958-01-01", "Rosa"),
                      ("1990-01-01", "Rosa"), ("2010-01-01", "Max"), ("2020-01-01", "Max"), ("2021-02-01", "Kit")):
        album(when, who)
    got = growing.children(lib, TODAY)
    assert [(p["name"], p["child"], p["from_age"], p["to_age"]) for p in got] == [("Sam", True, 3, 6), ("Theo", True, 1, 4), ("Rosa", False, 8, 40)]


# ---- in the browser

def test_on_the_page(app_url):  # noqa: F811
    pw = playwright or pytest.importorskip("playwright.sync_api")
    lib = srv_mod.STATE.require_lib()  # noqa: F811
    c = lib.conn()
    c.execute("DELETE FROM photo_tags")
    ids = [r[0] for r in c.execute("SELECT id FROM photos WHERE thumb IS NOT NULL AND kind='photo' AND status='ok' ORDER BY id LIMIT 4")]
    for pid, when in zip(ids, ("2018-07-01", "2020-07-01", "2020-08-01", "2024-07-01")):
        c.execute("UPDATE photos SET taken_at=?, date_source='exif' WHERE id=?", (when + "T10:00:00", pid))
        lib.set_tag(pid, "People", "Theo", "user", 1.0, "ok")
    c.commit()
    with pw.sync_playwright() as p:
        try:
            exe = "/usr/bin/google-chrome"
            browser = p.chromium.launch(executable_path=exe if os.path.exists(exe) else None)
        except Exception as e:
            if os.environ.get("FAMILYPHOTOS_REQUIRE_UI_TESTS"):
                raise
            pytest.skip(f"no browser: {e}")
        pg = browser.new_page(viewport={"width": 390, "height": 800})
        errors = []
        pg.on("pageerror", lambda e: errors.append(str(e)))
        pg.goto(app_url + "#/photos?q=Theo")
        pg.click(".grow-link")  # a search for one person leads there
        pg.fill(".grow-ask input", "June 12 2018")  # no birth date yet: asked for on the page
        pg.click(".grow-ask button")
        pg.wait_for_selector(".grow-pair")
        assert pg.locator(".grow-age h2").all_inner_texts() == ["First year", "2 years old", "6 years old"]
        assert "Less than a month old" in pg.inner_text(".grow-pair")
        assert pg.evaluate("document.documentElement.scrollWidth <= innerWidth")
        pg.click('[data-age="2"] .grow-tile >> nth=1')
        pg.wait_for_selector(".viewer")
        pg.keyboard.press("Escape")
        pg.wait_for_selector(".viewer", state="detached")
        pg.reload()  # the address keeps the page
        pg.wait_for_selector(".grow-pair")
        pg.click(".logo-btn")
        pg.click('.grow-kid:has-text("Theo")')  # ... and the home page offers him now
        pg.wait_for_selector(".grow-pair")
        assert not errors
        browser.close()

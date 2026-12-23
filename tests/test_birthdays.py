"""Ages on On this day, and the "Theo's birthday" search."""
import json
import os

import pytest

from familyphotos import lucky, search, server as srv_mod, videos

from .test_app import env, lib, paths_of  # noqa: F401  (fixtures and helper)
from .test_ui import app_url  # noqa: F401  (fixture)

BORN = "2021-03-12"


@pytest.fixture()
def album(lib):  # noqa: F811
    """album(when, *people, source="exif", tags=()) gives the next photo that date and only those tags; returns its path."""
    c = lib.conn()
    c.execute("DELETE FROM photo_tags")
    c.execute("DELETE FROM tags")
    c.execute("UPDATE photos SET taken_at='1950-10-10T12:00:00', date_source='exif'")
    c.commit()
    left = [r[0] for r in c.execute("SELECT id FROM photos WHERE thumb IS NOT NULL AND kind='photo' AND status='ok' ORDER BY id")]

    def add(when, *people, source="exif", tags=(), status="ok"):
        pid = left.pop(0)
        c.execute("UPDATE photos SET taken_at=?, date_source=?, quick_hash=? WHERE id=?", (when + "T10:00:00", source, f"q{pid}", pid))
        c.commit()
        for name in people:
            lib.set_tag(pid, "People", name, "user", 1.0, status)
        for grp, name in tags:
            lib.set_tag(pid, grp, name, "user", 1.0, "ok")
        c.commit()
        return c.execute("SELECT path FROM photos WHERE id=?", (pid,)).fetchone()[0]
    return add


def ages(lib, md, y=2026):  # noqa: F811
    r = srv_mod.on_this_day(lib, {"md": [md], "y": [str(y)]})
    return {g["year"]: [(p["name"], p["age"], p["months"]) for p in g["people"]] for g in r["groups"]}


# ---- ages on On this day

def test_age_the_day_before_and_on_a_birthday(lib, album):  # noqa: F811
    lib.set_person("Theo", BORN, "")
    album("2023-03-11", "Theo")
    album("2023-03-12", "Theo")
    assert ages(lib, "03-11") == {2023: [("Theo", 1, None)]}
    assert ages(lib, "03-12") == {2023: [("Theo", 2, None)]}


def test_age_born_on_february_29(lib, album):  # noqa: F811
    lib.set_person("Theo", "2020-02-29", "")
    album("2023-02-28", "Theo")
    album("2024-02-29", "Theo")
    album("2023-03-01", "Theo")
    assert ages(lib, "02-28") == {2023: [("Theo", 2, None)]}
    assert ages(lib, "03-01") == {2023: [("Theo", 3, None)]}
    assert ages(lib, "02-29")[2024] == [("Theo", 4, None)]


def test_a_baby_gets_months(lib, album):  # noqa: F811
    lib.set_person("Theo", BORN, "")
    for when in ("2021-04-11", "2021-04-12", "2021-12-23", "2022-03-11"):
        album(when, "Theo")
    assert ages(lib, "04-11") == {2021: [("Theo", 0, 0)]}  # less than a month old
    assert ages(lib, "04-12") == {2021: [("Theo", 0, 1)]}
    assert ages(lib, "12-23") == {2021: [("Theo", 0, 9)]}
    assert ages(lib, "03-11") == {2022: [("Theo", 0, 11)]}


def test_who_gets_an_age(lib, album):  # noqa: F811
    lib.set_person("Theo", BORN, "")
    lib.set_person("Later", "2024-06-02", "")  # not born yet
    lib.set_person("Yearly", "2015", "")
    lib.set_person("Monthly", "2015-06", "")
    lib.set_person("Grown", "2005-07-04", "")  # turned 18 that day
    lib.set_person("Teen", "2005-07-05", "")  # 17 for one more day
    album("2023-07-04", "Later", "Theo", "Yearly", "Monthly", "Grown", "Teen", "Nobody")
    assert ages(lib, "07-04") == {2023: [("Teen", 17, None), ("Theo", 2, None)]}


def test_rejected_tags_and_the_three_oldest(lib, album):  # noqa: F811
    for i, name in enumerate(("Ann", "Bea", "Cal", "Dov")):
        lib.set_person(name, f"{2018 - i}-01-01", "")
    album("2023-07-04", "Ann", "Bea")
    album("2023-07-04", "Cal", "Dov")
    album("2022-07-04", "Dov", status="rejected")
    assert [n for n, _, _ in ages(lib, "07-04")[2023]] == ["Dov", "Cal", "Bea"]
    assert ages(lib, "07-04")[2022] == []
    assert lucky.children(lib.conn(), []) == []


# ---- the birthday search

def chip(lib, q):  # noqa: F811
    return next(ch for ch in search.parse_query(lib, q) if ch["type"] == "birthday")


@pytest.mark.parametrize("q", ["Theo's birthday", "Theo\u2019s birthday", "theo birthday", "Teddy's birthday", "teddy birthday",
                               "photos from Theo's birthdays"])
def test_every_birthday(lib, album, q):  # noqa: F811
    lib.set_person("Theo", BORN, "Teddy")
    hits = [album(d, "Theo") for d in ("2021-03-14", "2022-03-09", "2023-03-12", "2024-03-15")]
    album("2023-03-08", "Theo")
    album("2023-03-16", "Theo")
    album("2023-03-12", "Sam")
    assert paths_of(lib, q) == sorted(hits)
    assert [(ch["type"], ch["label"]) for ch in search.parse_query(lib, q)] == [("birthday", "Theo's birthday")]
    assert search.facets(lib, {"q": [q]})["years"][0]["y"] == "2024"


@pytest.mark.parametrize("q", ["Theo's 2nd birthday", "Theo's second birthday", "Teddy 2nd birthday", "Theo birthday when he turned 2"])
def test_one_birthday(lib, album, q):  # noqa: F811
    lib.set_person("Theo", BORN, "Teddy")
    album("2022-03-12", "Theo")
    two = album("2023-03-13", "Theo")
    album("2024-03-12", "Theo", tags=[("Occasions", "Birthday")])
    assert paths_of(lib, q) == [two]
    assert chip(lib, q)["label"] == "Theo's 2nd birthday"


def test_ordinals_and_names_that_end_in_s(lib, album):  # noqa: F811
    lib.set_person("James", BORN, "")
    lib.set_person("Grandpa Walt", "1940-05-05", "")
    assert [chip(lib, f"James' {n} birthday")["label"] for n in ("1st", "third", "11th", "22nd")] == [
        "James's 1st birthday", "James's 3rd birthday", "James's 11th birthday", "James's 22nd birthday"]
    assert chip(lib, "James birthday")["person"] == "James"
    assert chip(lib, "Grandpa Walt's 80th birthday")["label"] == "Grandpa Walt's 80th birthday"


def test_birthday_over_new_year(lib, album):  # noqa: F811
    lib.set_person("Theo", "2021-01-01", "")
    hits = [album(d, "Theo") for d in ("2022-12-29", "2023-01-04")]
    album("2022-12-28", "Theo")
    album("2023-01-05", "Theo")
    assert paths_of(lib, "Theo's birthday") == paths_of(lib, "Theo's 2nd birthday") == sorted(hits)
    assert paths_of(lib, "Theo's birthday 2022") == [hits[0]]


def test_birthday_on_february_29(lib, album):  # noqa: F811
    lib.set_person("Theo", "2020-02-29", "")
    hits = [album(d, "Theo") for d in ("2023-02-25", "2023-03-03", "2024-02-26", "2024-03-03")]
    album("2023-03-04", "Theo")
    album("2024-02-25", "Theo")
    assert paths_of(lib, "Theo's birthday") == sorted(hits)


def test_guessed_dates_and_rejected_tags_are_left_out(lib, album):  # noqa: F811
    lib.set_person("Theo", BORN, "")
    for source in ("folder", "suspect", "file"):
        album("2023-03-12", "Theo", source=source)
    album("2023-03-12", "Theo", status="rejected")
    assert paths_of(lib, "Theo's birthday") == []


def test_archived_photos_stay_out(lib, album):  # noqa: F811
    lib.set_person("Theo", BORN, "")
    path = album("2023-03-12", "Theo")
    lib.conn().execute("UPDATE photos SET status='archived' WHERE path=?", (path,))
    lib.conn().commit()
    assert paths_of(lib, "Theo's birthday") == [] and ages(lib, "03-12") == {}


def test_a_birthday_tag_counts_too(lib, album):  # noqa: F811
    lib.set_person("Theo", BORN, "")
    day = album("2023-03-12", "Theo")
    party = album("2023-03-25", "Theo", source="folder", tags=[("Occasions", "Birthday")])
    album("2023-06-02", "Sam", tags=[("Occasions", "Birthday")])
    assert paths_of(lib, "Theo's birthday") == sorted([day, party])
    assert paths_of(lib, "Theo's 2nd birthday") == [day]


def test_a_tag_with_exactly_that_name_still_works(lib, album):  # noqa: F811
    lib.set_person("Theo", BORN, "")
    day = album("2023-03-12", "Theo")
    tagged = album("2023-08-01", tags=[("Events", "Theo's birthday")])
    party = album("2023-08-02", tags=[("Events", "Theo's birthday party")])
    assert paths_of(lib, "Theo's birthday") == sorted([day, tagged])
    assert paths_of(lib, "Theo's birthday party") == [party]


@pytest.mark.parametrize("birth", [None, "2021", "2021-03"])
def test_without_a_full_birth_date(lib, album, birth):  # noqa: F811
    lib.set_person("Theo", birth, "")
    both = sorted([album("2023-03-12", "Theo"), album("2023-07-01", "Theo")])
    album("2023-07-01", "Sam")
    assert chip(lib, "Theo's birthday")["label"] == "Theo's birthday (add birth date)"
    assert chip(lib, "Theo's birthday")["missing_birth_date"]
    assert paths_of(lib, "Theo's birthday") == paths_of(lib, "Theo's 2nd birthday") == both
    tagged = album("2023-08-01", "Theo", tags=[("Occasions", "Birthday")])  # the tag narrows it, as it always has
    assert paths_of(lib, "Theo birthday") == [tagged]


def test_two_people(lib, album):  # noqa: F811
    lib.set_person("Theo", BORN, "")
    lib.set_person("Sam", "2024-06-02", "")
    album("2025-03-12", "Theo")
    both = album("2025-03-12", "Theo", "Sam")
    sams = album("2025-06-02", "Theo", "Sam")
    assert paths_of(lib, "Theo's birthday with Sam") == [both]
    assert paths_of(lib, "Theo and Sam's birthday") == [sams]
    lib.set_person("Theo", BORN, "Bug")  # one nickname, two children: either one's birthday
    lib.set_person("Sam", "2024-06-02", "Bug")
    assert len(paths_of(lib, "Bug's birthday")) == 3
    assert chip(lib, "Bug's birthday")["person"] == "bug"


def test_quotes_and_plain_birthday_are_unchanged(lib, album):  # noqa: F811
    lib.set_person("Theo", BORN, "")
    album("2023-03-12", "Theo")
    party = album("2023-06-02", tags=[("Occasions", "Birthday")])
    assert [ch["type"] for ch in search.parse_query(lib, '"Theo\'s birthday"')] == ["exact"]
    assert paths_of(lib, '"Theo\'s birthday"') == []
    assert [ch["type"] for ch in search.parse_query(lib, "birthday")] == ["tag"]
    assert party in paths_of(lib, "birthday")
    assert [ch["type"] for ch in search.parse_query(lib, "birthday Theo")] == ["tag", "tag"]
    assert not any(ch["type"] == "birthday" for ch in search.parse_query(lib, "Nobody's birthday"))


def test_videos_tab(lib, album):  # noqa: F811
    from familyphotos import transcribe

    lib.set_person("Theo", BORN, "")
    c = lib.conn()
    transcribe.ensure_schema(c)
    day, said, other = album("2023-03-12", "Theo"), album("2023-09-01", "Theo"), album("2023-09-02", "Theo")
    c.execute("UPDATE photos SET kind='video' WHERE path IN (?,?,?)", (day, said, other))
    pid = c.execute("SELECT id FROM photos WHERE path=?", (said,)).fetchone()[0]
    c.execute("INSERT INTO transcript_segments(photo_id, start_ms, end_ms, text) VALUES (?,0,1,'Happy birthday to you')", (pid,))
    c.commit()

    def found(q):
        return sorted(i["path"] for i in videos.find_videos(lib, {"q": [q]})["items"])
    assert found("Theo's birthday") == sorted([day, said])
    assert found("Theo's 2nd birthday") == [day]


# ---- in the browser

if os.environ.get("FAMILYPHOTOS_REQUIRE_UI_TESTS"):
    import playwright.sync_api as playwright
else:
    playwright = None


def test_on_the_page(app_url):  # noqa: F811
    pw = playwright or pytest.importorskip("playwright.sync_api")
    lib = srv_mod.STATE.require_lib()  # noqa: F811
    c = lib.conn()
    c.execute("UPDATE photos SET taken_at='1950-10-10T12:00:00'")
    ids = [r[0] for r in c.execute("SELECT id FROM photos WHERE thumb IS NOT NULL AND kind='photo' AND status='ok' ORDER BY id LIMIT 2")]
    with pw.sync_playwright() as p:
        try:
            exe = "/usr/bin/google-chrome"
            browser = p.chromium.launch(executable_path=exe if os.path.exists(exe) else None)
        except Exception as e:
            if os.environ.get("FAMILYPHOTOS_REQUIRE_UI_TESTS"):
                raise
            pytest.skip(f"no browser: {e}")
        pg = browser.new_page(viewport={"width": 390, "height": 800})
        now = pg.evaluate("[new Date().getFullYear(), new Date().getMonth() + 1, new Date().getDate()]")
        y, md = now[0], f"{now[1]:02d}-{min(now[2], 28):02d}"
        pg.clock.set_fixed_time(f"{y}-{md}T12:00:00")
        c.executemany("UPDATE photos SET taken_at=?, date_source='exif', quick_hash=? WHERE id=?",
                      [(f"{y - 3}-{md}T10:00:00", "a", ids[0]), (f"{y - 3}-{md}T11:00:00", "b", ids[1])])
        c.commit()
        lib.set_person("Theo", f"{y - 5}-{md}", "")
        lib.set_person("Sam", f"{y - 3}-{md}", "")
        lib.set_tag(ids[0], "People", "Theo", "user", 1.0, "ok")
        lib.set_tag(ids[1], "People", "Sam", "user", 1.0, "ok")
        c.commit()
        pg.goto(app_url)
        pg.wait_for_selector(".home-ages")
        assert f"3 years ago · {y - 3} · Theo was 2 and Sam was less than a month old" in pg.inner_text(".home-yh")
        assert pg.evaluate("document.documentElement.scrollWidth <= innerWidth")
        # a changed birth date shows at once, even though the answer is remembered
        lib.set_person("Theo", f"{y - 6}-{md}", "")
        pg.reload()
        pg.wait_for_selector(".home-ages:has-text('Theo was 3')")
        r = pg.request.get(app_url + "api/photos?q=Theo's%20birthday")
        assert json.loads(r.text())["total"] == 1
        pg.fill(".hero-input", "Theo's birthday")
        pg.wait_for_selector("#chips .chip:has-text(\"Theo's birthday\")")
        assert "when" in pg.inner_text("#chips .chip").lower()
        lib.set_person("Theo", None, "")
        pg.reload()
        pg.wait_for_selector("#chips .chip.warn:has-text('add birth date')")
        browser.close()

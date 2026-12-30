"""The Year list on Photos and Videos: several years, whole decades and photos without a date."""
import shutil

import pytest

from familyphotos import bestshot, search, videos

from .test_app import env, lib  # noqa: F401  (fixtures)
from .test_ui import app_url, page, settle, total  # noqa: F401  (fixtures and helpers)


def test_several_years_and_no_date(lib):  # noqa: F811
    c = lib.conn()
    c.execute("UPDATE photos SET taken_at=NULL WHERE id=(SELECT MIN(id) FROM photos WHERE kind='photo')")
    c.commit()

    def n(years):
        return search.find_photos(lib, {"year": [years]})["total"]
    all_years = search.facets(lib, {})
    by = {y["y"]: y["n"] for y in all_years["years"]}
    a, b = sorted(by)[:2]
    assert n(a) == by[a] and n(f"{a},{b}") == by[a] + by[b] and n("none") == all_years["undated"] == 1
    assert n(f"{b},none") == by[b] + 1 and n(",".join([*by, "none"])) == search.find_photos(lib, {})["total"]
    assert n("what") == 0  # nothing that was asked for, not everything
    picked = search.facets(lib, {"year": [a]})
    assert picked["years"] == all_years["years"] and picked["undated"] == 1  # the others are still there to tick
    assert sum(k["n"] for k in picked["kinds"]) == by[a]  # everything else counts what is picked


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="the sample drive has a video only when ffmpeg is on PATH")
def test_videos_keep_every_year_in_the_list(lib):  # noqa: F811
    one = videos.find_videos(lib, {"year": ["1996"]})
    assert one["total"] == 1 and videos.find_videos(lib, {"year": ["1996,2001,none"]})["total"] == 1
    other = videos.find_videos(lib, {"year": ["2001"]})
    assert other["total"] == 0 and other["facets"]["years"] == [{"y": "1996", "n": 1}] and other["facets"]["undated"] == 0


def test_eyes_that_are_closed_beside_a_photo_where_they_are_open():
    rated = {1: {"eyes": [0.8, 0.7]}, 2: {"eyes": [0.8, 0.05]}, 3: {"eyes": [0.5, 0.6]}, 4: {"q": [1], "eyes": []}}
    assert bestshot.eyes_closed([1, 2, 3, 4], rated) == {2}
    assert bestshot.eyes_closed([2, 4], rated) == set()  # nothing to compare with
    assert bestshot.eyes_closed([5], {}) == set()


def test_the_list_on_the_page(page):  # noqa: F811
    everything = total(page)
    assert page.inner_text("#side .yp-btn") == "All years" and not page.locator("#side .yp-list").count()
    page.click("#side .yp-btn")
    page.click("#side .yp-rows [data-pick='2000s']")
    settle(page)
    decade = total(page)
    assert 0 < decade < everything and page.inner_text("#side .yp-btn") == "2000s"
    assert page.locator("#chips .chip", has_text="Years 2000s").count() == 1
    # the list stays open, with the years of that decade ticked: one of them can go again
    year = page.locator("#side .yp-rows .year input:checked").first
    gone = year.get_attribute("data-pick")
    year.click()
    settle(page)
    assert total(page) < decade and not page.locator(f"[data-pick='{gone}']").is_checked()
    assert page.evaluate("document.querySelector(\"[data-pick='2000s']\").indeterminate") or page.locator("#side .yp-rows .year input:checked").count() == 0
    page.click("#side .yp-top button:text-is('Select all')")
    settle(page)
    assert total(page) == everything and page.inner_text("#side .yp-btn") == "All years"
    page.click("#side .yp-top button:text-is('Clear')")
    settle(page)
    assert total(page) == everything and "year=" not in page.url and not page.errors


def test_how_picked_years_are_said(page):  # noqa: F811
    said = page.evaluate("""() => ['1996', '1996,1997', '1990,1991,1992,1993,1994,1995,1996,1997,1998,1999,2000,2001', '2003,none', '1980,1985,1990,1995']
      .map(yearsLabel)""")
    assert said == ["1996", "1996 to 1997", "1990s, 2000 to 2001", "2003, Unknown date", "4 years"]

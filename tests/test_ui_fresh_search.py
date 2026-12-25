"""Browser tests: new search words take off the filters picked before them (Photos and Videos), later ones narrow the
search, and a search shows matching videos among the photos.

Skipped when Playwright or a Chromium build isn't installed. CI installs both.
"""
import os

from .test_app import env  # noqa: F401  (fixture)
from .test_ui import app_url, page, settle, total, year_facet  # noqa: F401  (fixtures and helpers)
from .test_ui_videos import needs_video

BOX = "header.top input[type=search]"


def search(pg, text):
    pg.fill(BOX, text)
    pg.wait_for_timeout(450)  # the box waits for a pause in the typing
    settle(pg)


def filters_on(pg):
    return pg.locator("#chips .chip button, #vchips .chip button").count()


def test_new_words_take_the_old_filter_off(page):  # noqa: F811
    search(page, '"birthday"')
    alone = total(page)
    page.click("#chips >> text=Clear all")
    settle(page)
    page.goto(page.url.split("#")[0] + "#/photos?mode=gallery")
    settle(page)
    year_facet(page, 2005).click()
    settle(page)
    search(page, '"birthday"')
    assert "year=" not in page.url and filters_on(page) == 0
    assert page.locator("#side .facet.on").count() == 0
    assert total(page) == alone
    assert "Year 2005" in page.inner_text(".taken-off")
    # Back goes to the filtered photos
    page.go_back()
    settle(page)
    assert "year=2005" in page.url and page.input_value(BOX) == ""
    assert not page.errors


def test_put_it_back_survives_the_rest_of_the_typing(page):  # noqa: F811
    year_facet(page, 2005).click()
    settle(page)
    search(page, "birth")
    search(page, "birthday")
    page.click(".taken-off .link")
    settle(page)
    assert "year=2005" in page.url and "q=birthday" in page.url
    assert filters_on(page) == 1 and page.locator(".taken-off").count() == 0
    assert not page.errors


def test_a_filter_picked_after_the_search_narrows_it(page):  # noqa: F811
    search(page, "photos")
    year_facet(page, 2005).click()
    settle(page)
    assert "q=photos" in page.url and "year=2005" in page.url
    # the same words again are not a new search
    page.press(BOX, "Enter")
    settle(page)
    assert "year=2005" in page.url
    # dropping the words for the gallery drops the filter that narrowed them
    page.evaluate("S.mode = 'search'; renderView()")
    settle(page)
    page.click("#gtools .seg button:has-text('Gallery')")
    settle(page)
    assert "q=" not in page.url and "year=" not in page.url
    assert not page.errors


def test_searching_from_another_page_starts_fresh(page):  # noqa: F811
    year_facet(page, 2005).click()
    settle(page)
    page.click("#tabs [data-tab=manage]")
    search(page, "birthday")
    assert "#/photos" in page.url and "year=" not in page.url
    assert not page.errors


def test_ticked_photos_are_let_go(page):  # noqa: F811
    page.evaluate("S.selected.add(S.items[0].id); refreshSelection()")
    search(page, "birthday")
    assert page.evaluate("S.selected.size") == 0


@needs_video
def test_videos_tab_follows_the_same_rule(page):  # noqa: F811
    page.click("#tabs [data-tab=videos]")
    page.wait_for_selector("#vside .facet")
    page.locator("#vside .facet", has_text="1996").first.click()
    settle(page)
    assert "year=1996" in page.url
    search(page, "zebra")
    assert "year=" not in page.url and "q=zebra" in page.url
    page.click(".taken-off .link")
    settle(page)
    assert "year=1996" in page.url and "q=zebra" in page.url and filters_on(page) == 1
    assert not page.errors


@needs_video
def test_a_search_shows_matching_videos_among_the_photos(page):  # noqa: F811
    assert page.locator(".cell .vid").count() == 0  # browsing leaves them to the Videos tab
    search(page, "birthday")
    assert page.locator(".cell .vid").count() == 1
    assert page.locator("#side .facet", has_text="Show videos here too").count() == 0
    page.click("#chips >> text=Clear all")
    settle(page)
    assert page.locator(".cell .vid").count() == 0
    assert not page.errors


def test_the_side_list_says_when_it_only_counts_what_matches(page):  # noqa: F811
    """A word left in the search box made the years look nearly empty."""
    note = page.locator("#side-note")
    assert note.count() == 0
    search(page, "photos")
    assert note.inner_text() == "Only counting photos that match “photos”."
    year_facet(page, 2005).click()
    settle(page)
    assert note.inner_text() == "Only counting photos that match “photos” and your filters."
    page.click("#chips >> text=Clear all")
    settle(page)
    page.goto(page.url.split("#")[0] + "#/photos?mode=gallery")
    settle(page)
    assert note.count() == 0
    year_facet(page, 2005).click()
    settle(page)
    assert note.inner_text() == "Only counting photos that match your filters."
    if os.environ.get("SHOT"):
        search(page, "photos")
        page.screenshot(path=os.environ["SHOT"])
    assert not page.errors

"""Browser tests: new search words take off the filters picked before them (Photos and Videos), later ones narrow the
search, and a search shows matching videos among the photos.

Skipped when Playwright or a Chromium build isn't installed. CI installs both.
"""
from .test_app import env  # noqa: F401  (fixture)
from .test_ui import app_url, page, settle, total, year_facet  # noqa: F401  (fixtures and helpers)
from .test_ui_videos import needs_video

BOX = "header.top input[type=search]"


def search(pg, text):
    pg.fill(BOX, text)
    pg.wait_for_timeout(450)  # the box waits for a pause in the typing
    settle(pg)


def filters_on(pg):
    return pg.locator("#chips [aria-label='Remove filter'], #vchips [aria-label='Remove filter']").count()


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
    page.wait_for_selector("#vchips [aria-label='Remove filter']")  # drawn once the videos have come: a slow computer is still at it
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


def test_a_searched_word_can_be_removed(page):  # noqa: F811
    everything = total(page)
    assert page.locator(".counts-note").count() == 0
    search(page, "birthday 2005")
    assert "birthday 2005" in page.inner_text("#side .counts-note")
    page.locator("#chips .chip.word", has_text="2005").locator("button").click()
    settle(page)
    assert page.input_value(BOX) == "birthday" and "q=birthday" in page.url and "2005" not in page.url
    assert page.locator("#chips .chip.word").count() == 1
    # the last word, from the keyboard: every photo is back, and so are the numbers beside the years
    page.locator("#chips .chip.word button").press("Backspace")
    settle(page)
    assert page.input_value(BOX) == "" and "q=" not in page.url
    assert total(page) == everything and page.locator(".counts-note").count() == 0
    assert not page.errors


def test_show_all_photos_from_the_numbers(page):  # noqa: F811
    everything = total(page)
    search(page, "birthday")
    facet = page.locator("#side .facet").first  # the newest year with a birthday in it
    year = facet.locator("span").first.inner_text().split()[0]
    facet.click()
    settle(page)
    assert f"Year {year}" in page.inner_text(".counts-note")
    page.click(".counts-note button")
    settle(page)
    assert total(page) == everything and page.input_value(BOX) == ""
    assert not page.errors


@needs_video
def test_a_searched_word_can_be_removed_from_videos(page):  # noqa: F811
    page.click("#tabs [data-tab=videos]")
    page.wait_for_selector("#vside .facet")
    search(page, "zebra")
    assert "zebra" in page.inner_text("#vside .counts-note")
    page.locator("#vchips .chip.word button").click()
    settle(page)
    assert page.input_value(BOX) == "" and page.locator("#vchips .chip").count() == 0
    assert page.locator(".counts-note").count() == 0
    assert not page.errors

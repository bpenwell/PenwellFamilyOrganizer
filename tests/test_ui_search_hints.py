"""Browser tests: an empty search box shows one thing to try at a time, the search page has no rows of buttons under its
box, and the tabs are in the middle there.

Skipped when Playwright or a Chromium build isn't installed. CI installs both.
"""
from .test_app import env  # noqa: F401  (fixture)
from .test_ui import app_url, page, settle  # noqa: F401  (fixtures and helpers)

HERO, TOP = ".hero-box .try-hint", "header.top .try-hint"


def quiet(pg):
    pg.evaluate("clearInterval(hintTimer)")  # the test does the rolling


def says(pg, hint):
    return pg.locator(hint).text_content()


def roll(pg, hint):
    pg.evaluate("(s) => document.querySelector(s).roll()", hint)
    pg.wait_for_function("(s) => document.querySelector(s).children.length === 1", arg=hint)  # the old one has rolled away
    return says(pg, hint)


def open_home(pg):
    quiet(pg)
    pg.evaluate("PREF.set('recent', ['beach in 2005']); goHomeForTest = () => { S.mode = 'search'; S.q = ''; renderView(); }; goHomeForTest()")
    pg.wait_for_selector(".hero-input")
    settle(pg)


def test_the_top_box_shows_one_example_at_a_time(page):  # noqa: F811
    settle(page)
    quiet(page)
    page.evaluate("document.querySelector('header.top .try-hint').say([...SEARCH_HINTS.photos])")  # from the start
    hints = page.evaluate("SEARCH_HINTS.photos")
    assert says(page, TOP) == hints[0]
    assert [roll(page, TOP) for _ in hints] == [f"Try: {x}" for x in hints[1:]] + [hints[0]]
    # each tab has its own, and starts with what it searches
    page.click("#tabs [data-tab=videos]")
    assert says(page, TOP) == "Search videos and what was said"
    assert roll(page, TOP) == "Try: happy birthday"
    page.fill("header.top input[type=search]", "x")
    assert not page.locator(TOP).is_visible()  # never behind what somebody types
    assert not page.errors


def test_the_search_page_rolls_ideas_and_searches_the_one_showing(page):  # noqa: F811
    open_home(page)
    assert page.locator(".hero-row, .hero-tries, main.hero .pill").count() == 0
    assert says(page, HERO) == "Search your family photos"
    page.click(".hero-actions .primary")  # nothing to look for yet
    assert page.locator(".hero-input").count() == 1
    assert roll(page, HERO) == "Try: Alex"  # somebody in this library
    page.press(".hero-input", "Enter")
    page.wait_for_function("document.querySelector('header.top input[type=search]').value === 'Alex'")
    page.wait_for_selector("#grid .cell")
    assert not page.errors


def test_less_motion_swaps_without_rolling(page):  # noqa: F811
    page.emulate_media(reduced_motion="reduce")
    open_home(page)
    page.evaluate("(s) => document.querySelector(s).roll()", HERO)
    assert page.locator(f"{HERO} > span").count() == 1 and says(page, HERO) == "Try: Alex"


def test_recent_searches_are_in_the_box_and_can_be_cleared(page):  # noqa: F811
    open_home(page)
    page.click(".hero-input")
    page.wait_for_selector(".hero-box .sg-item.recent")
    page.click(".hero-box .sg-item.clear")
    assert page.evaluate("PREF.get('recent', [])") == []
    assert not page.locator(".hero-box .sg-box").is_visible()
    assert page.locator(".hero-input").count() == 1 and not page.errors


def test_the_tabs_are_in_the_middle_and_move_over_for_the_search_box(page):  # noqa: F811
    where = "() => { const t = document.querySelector('#tabs').getBoundingClientRect(); return [t.left, t.right, document.querySelector('header.top').offsetHeight]; }"
    still = "() => document.querySelector('#tabs').getAnimations().length === 0"
    open_home(page)
    page.wait_for_function(still)
    left, right, tall = page.evaluate(where)
    assert abs((left + right) / 2 - page.evaluate("document.documentElement.clientWidth") / 2) < 2
    page.click("text=See every photo")
    page.wait_for_selector("#grid .cell")
    page.wait_for_function(still)
    left2, _, tall2 = page.evaluate(where)
    assert left2 > left and tall2 == tall
    page.evaluate("document.querySelector('.free-badge').hidden = false")
    for width in (1920, 1200, 1000, 930, 860, 800, 700):  # in the middle at every width, and nothing on top of something else
        page.set_viewport_size({"width": width, "height": 800})
        page.evaluate("goHomeForTest()")
        page.wait_for_function(still)
        left, right, _ = page.evaluate(where)
        assert abs((left + right) / 2 - page.evaluate("document.documentElement.clientWidth") / 2) < 2, width
        if width < 760:  # on a row of their own
            continue
        assert page.evaluate("""() => { const b = [...document.querySelectorAll('.top-left > *, #tabs, .top-right > *')].map((e) => e.getBoundingClientRect())
          .filter((r) => r.width); return b.every((r, i) => !i || r.left >= b[i - 1].right - 7) && b[b.length - 1].right <= innerWidth; }""")
    page.set_viewport_size({"width": 390, "height": 800})  # as narrow as a phone: it wraps
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert not page.errors

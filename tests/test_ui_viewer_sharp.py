"""Browser tests: the sharp photo comes before its neighbours, a slow one says so, and one that failed is asked for again.

Skipped when Playwright or a Chromium build isn't installed. CI installs both.
"""
import re

from .test_app import env  # noqa: F401  (fixture)
from .test_ui import app_url  # noqa: F401  (fixture)
from .test_ui_gallery import page  # noqa: F401  (fixture)

MEDIA = re.compile(r"/media/\d+")
SHARP = "() => { const i = document.querySelector('.viewer .stage img'); return !!i && i.src.includes('/media/') && i.naturalWidth > 0; }"


def _open(pg):
    idx = pg.evaluate("S.items.findIndex((x, i) => i && x.kind === 'photo' && x.thumb && S.items[i + 1].kind === 'photo' && S.items[i + 1].thumb)")
    pg.locator("#grid .cell").nth(idx).click(position={"x": 60, "y": 60})
    pg.wait_for_selector(".viewer .stage")
    return pg.evaluate("vItems()[viewerIdx].id")


def test_details_and_the_photo_come_before_its_neighbours(page):  # noqa: F811
    pg, asked = page, []
    pg.on("request", lambda r: asked.append(r.url.split("/", 3)[3]))
    pid = _open(pg)
    pg.wait_for_function(SHARP)
    pg.wait_for_function("viewerPrefetch.size && [...viewerPrefetch.keys()].some((u) => u.includes('/media/'))")
    pg.wait_for_timeout(200)
    media = [u for u in asked if u.startswith("media/")]
    assert media[0].startswith(f"media/{pid}") and len(media) > 1
    others = next(i for i, u in enumerate(asked) if u.startswith("media/") and not u.startswith(f"media/{pid}"))
    assert asked.index(f"api/photo/{pid}") < others
    assert pg.errors == []


def test_a_slow_photo_says_so(page):  # noqa: F811
    pg, held = page, []
    pg.route(MEDIA, lambda r: held.append(r), times=1)  # the drive is busy with something else
    _open(pg)
    pg.wait_for_selector(".viewer .vsharp", timeout=5000)
    assert "Loading the sharp photo" in pg.inner_text(".viewer .vsharp")
    held.pop(0).continue_()
    pg.wait_for_function(SHARP, timeout=15000)
    assert not pg.locator(".viewer .vsharp").count()


def test_a_photo_that_failed_is_asked_for_again(page):  # noqa: F811
    pg, tries = page, []

    def twice_nothing(route):
        tries.append(route.request.url)
        route.abort() if len(tries) <= 2 else route.continue_()

    pg.route(MEDIA, twice_nothing)
    _open(pg)
    pg.wait_for_function(SHARP, timeout=15000)
    assert not pg.locator(".viewer .vsharp").count()


def test_a_photo_that_never_comes_offers_to_try_again(page):  # noqa: F811
    pg, broken = page, [True]
    pg.route(MEDIA, lambda r: r.abort() if broken[0] else r.continue_())
    _open(pg)
    pg.wait_for_selector(".viewer .vsharp button", timeout=20000)
    assert "small copy" in pg.inner_text(".viewer .vsharp")
    broken[0] = False
    pg.click(".viewer .vsharp button")
    pg.wait_for_function(SHARP, timeout=15000)
    assert not pg.locator(".viewer .vsharp").count()
    assert pg.errors == []


def test_similar_photos_of_a_photo_they_left_are_not_waited_for(page):  # noqa: F811
    pg, gone = page, []
    pg.route(re.compile(r"/api/similar/"), lambda r: None)  # never answered
    pg.on("requestfailed", lambda r: gone.append(r.url))
    pid = _open(pg)
    pg.wait_for_function("() => similarAsk")
    pg.keyboard.press("ArrowRight")
    pg.wait_for_function(SHARP)
    pg.wait_for_timeout(300)
    assert any(f"/api/similar/{pid}" in u for u in gone)
    assert pg.errors == []

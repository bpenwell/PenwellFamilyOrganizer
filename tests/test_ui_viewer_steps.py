"""Browser tests for moving between photos in the full-screen viewer: the arrows stay put and never lose a click,
and next/previous follow the photos on the screen the photo was opened from.

Skipped when Playwright or a Chromium build isn't installed. CI installs both.
"""
import os
import re
import time

from .test_app import env  # noqa: F401  (fixture)
from .test_faces import run_faces
from .test_ui import app_url  # noqa: F401  (fixture)
from .test_ui_gallery import page  # noqa: F401  (fixture)
from .manage_boxes import open_tool

CUR = "vItems()[viewerIdx].id"
SHOWN = "S.items.map((x) => x.id)"


def _open(pg, idx=0):
    pg.locator("#grid .cell").nth(idx).click(position={"x": 60, "y": 60})
    pg.wait_for_selector(".viewer .stage")


def _count(pg):
    return pg.inner_text(".viewer .vcount span")


def test_arrows_stay_put_and_every_press_counts(page):  # noqa: F811
    pg = page
    _open(pg)
    ids = pg.evaluate(SHOWN)
    at = 0
    box = pg.locator(".viewer .nav.next").bounding_box()
    for dy in (6, box["height"] / 2, box["height"] - 6):  # near the top, in the middle, near the bottom
        pg.mouse.move(box["x"] + box["width"] / 2, box["y"] + dy)
        pg.mouse.down()
        pg.wait_for_timeout(120)  # longer than the button's press animation
        assert pg.locator(".viewer .nav.next").bounding_box() == box
        pg.mouse.up()
        at += 1
        assert pg.evaluate(CUR) == ids[at]
        assert pg.locator(".viewer .nav.next").bounding_box() == box
    assert pg.errors == []


def test_next_and_previous_follow_the_gallery(page):  # noqa: F811
    pg = page
    ids = pg.evaluate("[...document.querySelectorAll('#grid .cell')].map((c) => S.items[c.dataset.idx].id)")
    _open(pg)
    assert not pg.locator(".viewer .nav.prev").is_visible()  # nothing before the first
    seen = [pg.evaluate(CUR)]
    for i in range(1, len(ids)):
        pg.keyboard.press("ArrowRight")
        seen.append(pg.evaluate(CUR))
        assert _count(pg) == f"{i + 1} of {len(ids)}"
    assert seen == ids
    assert not pg.locator(".viewer .nav.next").is_visible()
    pg.keyboard.press("ArrowRight")  # stays on the last one
    assert pg.evaluate(CUR) == ids[-1]
    for want in reversed(ids[:-1]):
        pg.keyboard.press("ArrowLeft")
        assert pg.evaluate(CUR) == want
    assert pg.errors == []


def test_a_new_search_behind_the_photo_does_not_swap_the_list(page):  # noqa: F811
    pg = page
    ids = pg.evaluate(SHOWN)
    _open(pg, 1)
    pg.evaluate("(async () => { S.order = 'asc'; await loadPhotos(true); })()")
    assert pg.evaluate(SHOWN) != ids
    assert pg.evaluate(CUR) == ids[1]
    pg.keyboard.press("ArrowRight")
    assert pg.evaluate(CUR) == ids[2]
    assert pg.errors == []


def test_steps_past_the_photos_loaded_so_far(page):  # noqa: F811
    pg = page
    ids = pg.evaluate(SHOWN)

    def small_pages(route):
        time.sleep(0.3)  # a slow drive
        route.continue_(url=re.sub(r"limit=\d+", "limit=4", route.request.url))

    pg.route("**/api/photos?*", small_pages)
    pg.evaluate("(() => { window.IntersectionObserver = class { observe() {} disconnect() {} }; return loadPhotos(true); })()")
    assert pg.evaluate("S.items.length") == 4
    _open(pg, 3)
    assert _count(pg) == f"4 of {len(ids)}"
    pg.keyboard.press("ArrowRight")  # while the next ones are already on their way
    pg.wait_for_function(f"{CUR} === {ids[4]}", timeout=5000)
    assert pg.errors == []


def test_closing_lands_on_the_last_photo(page):  # noqa: F811
    pg = page
    pg.eval_on_selector("#tile-size", "r => { r.value = 480; r.dispatchEvent(new Event('input', {bubbles: true})); }")
    pg.evaluate("window.scrollTo(0, 0)")
    _open(pg)
    last = pg.evaluate("S.items.length") - 1
    for _ in range(last):
        pg.keyboard.press("ArrowRight")
    pg.keyboard.press("Escape")
    pg.wait_for_selector(".viewer", state="detached")
    pg.wait_for_timeout(200)
    r = pg.eval_on_selector(f"#grid .cell[data-idx='{last}']", "c => { const b = c.getBoundingClientRect(); return [b.top, innerHeight]; }")
    assert 0 <= r[0] < r[1]
    assert pg.evaluate("document.activeElement.dataset.idx") == str(last)
    assert pg.errors == []


def test_home_page_goes_through_every_row(page):  # noqa: F811
    pg = page
    # "A day from the past" is a random day, and some have one photo (or copies of one): always the day with the most here
    days = pg.evaluate("S.items.filter((x) => x.taken_at).map((x) => x.taken_at.slice(0, 10))")
    most = max(sorted(set(days)), key=days.count)
    pg.route("**/api/lucky/day*", lambda r: r.continue_(url=r.request.url.split("?")[0] + "?date=" + most))
    pg.goto(pg.url.split("#")[0] + "#/photos")
    pg.wait_for_selector(".home-tile")
    pg.wait_for_selector(".lk-dayrow .home-tile")
    ids = pg.evaluate("[...new Set([...document.querySelectorAll('.home-tile')].map((t) => t._photo.id))]")
    assert len(ids) > 1
    pg.locator(".home-tile").first.click()
    seen = [pg.evaluate(CUR)]
    for _ in ids[1:]:
        pg.keyboard.press("ArrowRight")
        seen.append(pg.evaluate(CUR))
    assert seen == ids
    assert pg.errors == []


def test_a_list_of_faces_goes_through_their_photos(page):  # noqa: F811
    from familyphotos import server as srv_mod

    pg = page
    run_faces(srv_mod.STATE.lib)
    pg.click("nav.tabs button:has-text('Manage')")
    open_tool(pg, "people")
    pg.locator(".facegroup").first.locator("button:has-text('Sort')").click()
    dlg = pg.locator(".modal.sorter-modal")
    dlg.locator(".sorter-face").first.wait_for()
    n = dlg.locator(".sorter-face").count()
    dlg.locator(".sorter-face").first.dblclick()
    pg.wait_for_selector(".viewer.over .vface.focus")
    total = int(_count(pg).split(" of ")[1])
    assert 1 < total <= n
    first = pg.evaluate(CUR)
    pg.keyboard.press("ArrowRight")
    pg.wait_for_selector(".viewer .stage img[src*='/media/']")
    assert pg.evaluate(CUR) != first
    pg.wait_for_selector(".viewer.over .vface.focus")  # their face is pointed out on this one too
    assert pg.errors == []


def test_similar_photos_are_a_side_trip(page):  # noqa: F811
    pg = page
    ids = pg.evaluate(SHOWN)
    _open(pg, 2)
    pg.evaluate("openSimilar(vItems()[viewerIdx], [S.items[5], S.items[6]], 0)")
    assert _count(pg) == "Similar photos · 2 of 3"
    pg.click(".viewer .vcount button")
    assert pg.evaluate(CUR) == ids[2]
    pg.keyboard.press("ArrowRight")
    assert pg.evaluate(CUR) == ids[3]
    assert pg.errors == []


def test_swipe_and_touchpad(page):  # noqa: F811
    pg = page
    ids = pg.evaluate(SHOWN)
    _open(pg)
    swipe = """([x0, x1, y1]) => { const s = document.querySelector('.viewer .stage');
      const t = (x, y) => new Touch({ identifier: 1, target: s, clientX: x, clientY: y });
      s.dispatchEvent(new TouchEvent('touchstart', { touches: [t(x0, 300)], changedTouches: [t(x0, 300)], bubbles: true }));
      s.dispatchEvent(new TouchEvent('touchend', { touches: [], changedTouches: [t(x1, y1)], bubbles: true })); }"""
    pg.evaluate(swipe, [500, 300, 310])
    assert pg.evaluate(CUR) == ids[1]
    pg.evaluate(swipe, [300, 500, 310])
    assert pg.evaluate(CUR) == ids[0]
    pg.evaluate(swipe, [300, 320, 600])  # up and down isn't a swipe to the next photo
    assert pg.evaluate(CUR) == ids[0]
    at = pg.evaluate("S.items.findIndex((x) => x.kind === 'photo')")
    pg.evaluate(f"openViewer({at})")
    # one flick on a touchpad is many small steps, and one photo. Sent in one go: a pause between two steps, as on a
    # busy computer, starts a new flick
    pg.evaluate("""() => { const s = document.querySelector('.viewer .stage');
      for (let i = 0; i < 6; i++) s.dispatchEvent(new WheelEvent('wheel', { deltaX: 40, clientX: 400, clientY: 400, bubbles: true, cancelable: true })); }""")
    pg.wait_for_function(f"{CUR} === {ids[at + 1]}")
    pg.wait_for_timeout(300)
    assert pg.evaluate(CUR) == ids[at + 1]
    assert pg.errors == []


def test_similar_photos_say_why_and_only_what_belongs_is_ticked(page):  # noqa: F811
    pg = page

    def answer(route):
        items = pg_items[:3]
        for x, why, together in zip(items, (["Same day", "Same place"], ["Nearby"], ["Looks alike"]), (True, False, True)):
            x.update(why=why, together=together, closeness=60, archived=False)
        route.fulfill(json={"items": items})

    pg_items = pg.evaluate("S.items.slice(1, 4).map((x) => ({...x}))")
    pg.route(re.compile(r"/api/similar/"), answer)
    _open(pg)
    pg.wait_for_selector(".viewer .similar-tile")
    assert pg.locator(".viewer .similar-tile").first.get_attribute("title").endswith("Same day · Same place")
    pg.click(".viewer .similar-move")
    pg.wait_for_selector(".similar-pick")
    boxes = pg.locator(".similar-pick input")
    assert [boxes.nth(i).is_checked() for i in range(4)] == [True, True, False, True]  # the open photo comes first
    assert pg.locator(".similar-pick label span.small").all_inner_texts() == ["This photo", "Same day · Same place", "Nearby", "Looks alike"]
    assert pg.is_visible("button:text-is('Select a folder for 3…')")
    pg.wait_for_timeout(400)
    if shot := os.environ.get("SHOT"):
        pg.screenshot(path=shot)
    assert pg.errors == []

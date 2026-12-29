"""Browser tests for the photo map on People › Places: pictures with a count, splitting them up, and the photos behind one."""
from familyphotos import claude_tags

from .test_app import env  # noqa: F401  (fixture)
from .test_ui import app_url, page, settle, total  # noqa: F401  (fixtures)

PINS = "[...document.querySelectorAll('.pm-pin .pm-n')].map((n) => +n.textContent)"


def _photos_on_the_map():
    """Three in Maine (one has a location of its own), one in Santa Fe, one in Rome, one somewhere in Montana."""
    from familyphotos import server as srv_mod

    lib = srv_mod.STATE.lib
    ids = [r[0] for r in lib.conn().execute("SELECT id FROM photos WHERE lat IS NULL AND kind='photo' AND status='ok' ORDER BY id")]
    claude_tags.this_is(lib, ids[:1], "Portland", "USA/Maine")
    for i, tag in zip(ids[1:5], ("USA/Maine/Bangor", "USA/New Mexico/Santa Fe", "Italy/Rome", "USA/Montana")):
        lib.set_tag(i, "Places", tag, "user")
    lib.conn().commit()


def _open(page):  # noqa: F811
    _photos_on_the_map()
    page.emulate_media(reduced_motion="reduce")
    page.goto(page.url.split("#")[0] + "#/people?sub=places")
    page.wait_for_selector(".pm-pin")


def test_zooming_in_splits_the_pictures_and_one_opens_its_photos(page):  # noqa: F811
    asked = []
    page.on("request", lambda r: asked.append(r.url))
    _open(page)
    assert "6 photos on the map" in page.inner_text(".pm-line")
    # the whole map is in view at first, and every photo is in one of the pictures
    assert sum(page.evaluate(PINS)) == 6 and max(page.evaluate(PINS)) == 3
    maine = page.locator(".pm-pin", has_text="3")
    assert "Portland" not in maine.get_attribute("aria-label")  # only one of the three is there
    maine.click()
    page.wait_for_selector(".pm-card button:has-text('See all 3 photos')")
    assert page.locator(".pm-photos button").count() == 3
    page.click(".pm-card button:has-text('Zoom in here')")
    page.wait_for_function(f"{PINS}.join() === '1,1,1'")
    assert page.locator(".pm-pin[aria-label*='Portland']").count() == 1  # the family named it
    assert page.is_hidden(".pm-card")

    page.click(".pm-zoom button[aria-label='Show all your photos']")
    page.locator(".pm-pin", has_text="3").click()
    page.click(".pm-card button:has-text('See all 3 photos')")
    page.wait_for_selector("#chips .chip")
    settle(page)
    assert total(page) == 3 and "spot=" in page.url
    page.reload()
    page.wait_for_selector("#chips .chip:has-text('A spot on the map')")
    settle(page)
    assert total(page) == 3
    page.click("#chips button:has-text('Clear all')")
    page.wait_for_selector(".pm-pin")
    assert not page.errors
    here = page.url.split("#")[0]
    assert all(u.startswith((here, "data:", "blob:")) for u in asked), asked


def test_photos_without_a_place_are_counted_and_open(page):  # noqa: F811
    _open(page)
    words = page.inner_text(".pm-line button")
    page.click(".pm-line button")
    page.wait_for_selector("#chips .chip:has-text('No place yet')")
    settle(page)
    assert words == f"{total(page)} photos with no place yet"


def test_moving_the_map_by_hand_and_with_keys(page):  # noqa: F811
    _open(page)
    box = page.locator(".pm-box").bounding_box()
    where = lambda: page.locator(".pm-pin").first.evaluate("(e) => e.getBoundingClientRect().x")  # noqa: E731
    page.click(".pm-zoom button[aria-label='Zoom in']")
    page.wait_for_timeout(200)
    page.click(".pm-zoom button[aria-label='Zoom out']")
    page.wait_for_timeout(200)
    page.focus(".pm-box")
    page.keyboard.press("+")
    page.wait_for_timeout(300)
    n = len(page.evaluate(PINS))
    assert n
    x = where()
    # a drag that starts on a picture moves the map and doesn't open it
    pin = page.locator(".pm-pin").first.bounding_box()
    page.mouse.move(pin["x"] + 20, pin["y"] + 20)
    page.mouse.down()
    page.mouse.move(pin["x"] + 60, pin["y"] + 20, steps=4)
    page.mouse.up()
    page.wait_for_timeout(200)
    assert abs(where() - x - 40) < 3 and page.is_hidden(".pm-card")
    page.locator(".pm-pin").first.click()
    page.wait_for_selector(".pm-card:visible")
    page.keyboard.press("Escape")
    assert page.is_hidden(".pm-card")
    page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
    page.mouse.wheel(0, 3000)  # all the way out
    page.wait_for_timeout(300)
    assert sum(page.evaluate(PINS)) == 6 and not page.errors


def test_a_known_place_is_shown_on_the_map(page):  # noqa: F811
    _open(page)
    page.click("button:has-text('Show on the map')")
    page.wait_for_function("[...document.querySelectorAll('.pm-word')].some((w) => w.textContent === 'Portland')")
    assert len(page.evaluate(PINS)) == 1  # close by: only that one is in view
    assert not page.errors

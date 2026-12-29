"""Manage › Thumbnails by color and size: near-black, white and one-color pictures can be found, picked and cleared together."""
import io
import random
import time

import pytest
from PIL import Image, ImageDraw, ImageFont

from familyphotos import jobs, server, tones, toolpics

from .manage_boxes import open_tool
from .test_app import env, lib, scan  # noqa: F401  (fixtures and helper)
from .test_toolpics import _ids, _save, _scene, _shot
from .test_ui_organize import page  # noqa: F401  (fixture)

APPLE = "Old/iPhoto Library/Data"


def _grain(color, size=(360, 270), by=5, seed=1):
    """One color, with the noise a camera leaves in it."""
    noise = Image.frombytes("L", size, random.Random(seed).randbytes(size[0] * size[1])).point(lambda v: v * 2 * by // 255)
    return Image.merge("RGB", [noise.point(lambda v, c=c: max(0, min(255, c - by + v))) for c in color])


def _moon():
    im = _grain((6, 6, 10))
    ImageDraw.Draw(im).ellipse((130, 90, 142, 106), fill=(250, 240, 210))
    return im


def _jpeg(im):
    out = io.BytesIO()
    im.convert("RGB").save(out, "JPEG", quality=78)
    return out.getvalue()


@pytest.mark.parametrize("make, want", [
    (lambda: _grain((4, 4, 4)), ("one", "black")),
    (_moon, ("one", "black")),
    (lambda: _grain((248, 247, 245)), ("one", "white")),
    (lambda: _grain((40, 110, 190)), ("one",)),
    (lambda: _scene(7).resize((360, 270)).convert("L"), ("gray",)),
    (lambda: _scene(7).resize((360, 270)), ()),
])
def test_what_a_picture_looks_like(make, want):
    assert tones.shows(tones.measure(_jpeg(make()))) == want


def test_a_damaged_picture_is_in_no_list():
    assert tones.measure(b"no picture") is None and tones.shows((None,) * 4) == tones.shows(None) == ()


def build(root, more=0):
    """Small copies whose full-size photo is gone: 4 near-black, 1 white, 1 blue, 1 black and white, 5 with a lot in them."""
    for i in range(3):
        _save(root, f"{APPLE}/2005/black{i}.jpg", _grain((4 + i, 4, 4), seed=i))
    _save(root, f"{APPLE}/2005/moon.jpg", _moon())
    _save(root, f"{APPLE}/2006/white.jpg", _grain((248, 247, 245)))
    _save(root, f"{APPLE}/2006/blue.jpg", _grain((40, 110, 190), (120, 90)))
    _save(root, f"{APPLE}/2006/old.jpg", _scene(7).resize((360, 270)).convert("L"))
    for i in range(5):
        _save(root, f"{APPLE}/2004/scene{i}.jpg", _scene(20 + i).resize((400 - 40 * i, 300 - 30 * i)))
    for i in range(more):
        _save(root, f"{APPLE}/2007/dark{i:03d}.jpg", _grain((3, 3, 3 + i % 9), (200, 150), seed=100 + i))


def _measure(lib, everything=False):  # noqa: F811
    seen = toolpics.look(lib)
    m = tones.Measurer(lib, tones.missing(lib, None if everything else seen["why"]), everything).start()
    m.thread.join(60)
    assert m.state == "done"
    return seen, m


def _names(lib, seen, **q):  # noqa: F811
    return [x["filename"] for x in toolpics.listing(lib, seen, {"group": ["check"], **{k: [v] for k, v in q.items()}})["items"]]


def test_lists_by_color_and_size(lib, env):  # noqa: F811
    build(env)
    scan(lib)
    seen, m = _measure(lib)
    assert m.done == 12 and not tones.missing(lib, seen["why"])
    r = toolpics.listing(lib, seen, {"group": ["check"]})
    assert r["colors"] == {"one": 6, "black": 4, "white": 1, "gray": 1} and r["total"] == 12
    assert _names(lib, seen, show="black") == ["black0.jpg", "black1.jpg", "black2.jpg", "moon.jpg"]
    assert _names(lib, seen, show="white") == ["white.jpg"] and _names(lib, seen, show="gray") == ["old.jpg"]
    small = _names(lib, seen, sort="small")
    assert small[:3] == ["blue.jpg", "scene4.jpg", "scene3.jpg"] and small[-1] == "scene0.jpg"
    plain = _names(lib, seen, sort="plain")
    assert "scene" not in "".join(plain[:6]) and plain[4:8] == _names(lib, seen, sort="plain", limit="4", offset="4")
    # "Select all" leaves out what somebody used
    ids = _ids(lib)
    lib.conn().execute("UPDATE photos SET priority=1 WHERE id=?", (ids[f"{APPLE}/2005/moon.jpg"],))
    lib.conn().commit()
    got = toolpics.listing(lib, toolpics.look(lib), {"group": ["check"], "show": ["black"], "ids": ["1"]})
    assert got["left"] == 1 and set(got["ids"]) == {ids[f"{APPLE}/2005/black{i}.jpg"] for i in range(3)}


def _sky(size=(360, 72), date=False):
    """A strip a script cut from a video still, where the date would be."""
    im = Image.linear_gradient("L").resize(size)
    im = Image.merge("RGB", [im.point(lambda v, c=c: c + v * 50 // 255) for c in (85, 100, 160)])
    im = Image.blend(im, _grain((110, 120, 180), size), .5)  # as a camera sees it (a smaller file than that isn't taken for a photo)
    if date:
        ImageDraw.Draw(im).text((200, 40), "JUN 22 1998", fill=(200, 200, 210), font=ImageFont.load_default(18))
    return im


def test_a_blank_strip_does_not_wait_for_a_printed_date(lib, env):  # noqa: F811
    _save(env, "Catalog/scene-output/stamps/00001.png", _sky())
    _save(env, "Catalog/scene-output/stamps/00002.png", _sky(date=True))
    scan(lib)
    ids = _ids(lib)
    blank, dated = (ids[f"Catalog/scene-output/stamps/0000{i}.png"] for i in (1, 2))
    every = lambda **q: toolpics.listing(lib, toolpics.look(lib), {k: [v] for k, v in q.items()})  # noqa: E731
    assert every(all="1")["ids"] == []
    _measure(lib)
    assert every(all="1")["ids"] == [blank] and set(every(all="1", printed="1")["ids"]) == {blank, dated}
    assert every(show="one", ids="1") == {"ids": [blank], "left": 1}  # both are plain, one has a date to read
    assert {x["id"]: x["printed"] for x in every()["items"]} == {blank: False, dated: True}


def test_plain_photos_of_any_size(page, env):  # noqa: F811
    lib = server.STATE.lib  # noqa: F811
    build(env)
    _save(env, "Phone/pocket.jpg", _grain((8, 5, 5), (1600, 1200)), date="2015:05:05 10:00:00", make="Apple")
    _save(env, "Phone/wall.jpg", _grain((180, 170, 150), (1600, 1200), seed=3), date="2015:05:06 10:00:00", make="Apple")
    for i in range(12):
        _save(env, f"Catalog/scene-output/stamps/{i:05d}.png", _sky(date=i % 4 == 3))
    _save(env, "Phone/lake.jpg", _scene(300), date="2015:05:07 10:00:00", make="Apple")
    scan(lib)
    page.reload()
    open_tool(page, "thumbs")
    page.click(".thumbs-view .seg button:has-text('Plain photos')")
    page.wait_for_selector(".seg button.on:has-text('Plain photos (2)')", timeout=30000)
    page.wait_for_function("!document.querySelector('.thumbs-colors').textContent", timeout=30000)
    names = page.locator(".blur-tile .dup-path").all_inner_texts()
    assert [n.split(" ")[0] for n in names[::2]] == ["pocket.jpg", "wall.jpg"]
    _shot(page, "tones-plain")
    page.locator(".blur-tile input.pick").nth(1).check()
    page.click("button:has-text('Keep these')")
    page.wait_for_selector(".seg button.on:has-text('Plain photos (1)')")
    page.wait_for_selector("label:has-text('Show ones you kept (1)')")
    page.click(".thumbs-view .seg button:has-text('Thumbnails (12)')")
    page.wait_for_selector(".thumbs-all:has-text('Clear all 9…')")  # the blank ones, and not the 3 with a date
    page.locator("select[aria-label=Show]").select_option("one")
    page.wait_for_function("document.querySelectorAll('.blur-tile').length === 12")
    _shot(page, "tones-strips")
    page.evaluate("location.hash = '#/photos?order=small&kind=photo'")
    page.wait_for_function("document.querySelector(\"select[aria-label='Sort order']\")?.value === 'small'")
    r = page.evaluate("fetch('/api/photos?order=small').then((r) => r.json())")
    sizes = [x["width"] * x["height"] for x in r["items"] if x["width"]]
    assert sizes == sorted(sizes) and not page.errors


def test_measured_again_only_when_it_changed_and_gone_with_its_photo(lib, env):  # noqa: F811
    build(env)
    scan(lib)
    seen, _ = _measure(lib)
    ids, c = _ids(lib), lib.conn()
    a, b = ids[f"{APPLE}/2005/black0.jpg"], ids[f"{APPLE}/2006/blue.jpg"]
    c.execute("UPDATE photos SET mtime=mtime+5, thumb=NULL WHERE id=?", (a,))  # changed, and its picture can't be read
    c.execute("DELETE FROM photos WHERE id=?", (b,))
    c.commit()
    assert list(tones.missing(lib, seen["why"])) == [a] and not c.execute("SELECT 1 FROM thumb_tones WHERE photo_id=?", (b,)).fetchone()
    _measure(lib)
    assert not tones.missing(lib, seen["why"]) and tones.known(lib, [a]) == {a: (None,) * 4}  # not over and over
    assert _names(lib, toolpics.look(lib), sort="plain")[-1] == "black0.jpg"


def test_a_stop_holds_until_somebody_asks(page, env):  # noqa: F811
    lib = server.STATE.lib  # noqa: F811
    build(env)
    scan(lib)
    seen = toolpics.look(lib)
    server.STATE.tones = m = tones.Measurer(lib, seen["why"])
    m.stop.set()
    m.start().thread.join(20)
    assert m.state == "stopped" and server.thumbs_colors(lib, seen)["state"] == "stopped" and server.STATE.tones is m
    server.thumbs_colors(lib, seen, again=True)
    server.STATE.tones.thread.join(20)
    assert server.STATE.tones is not m and server.thumbs_colors(lib, seen)["state"] == "done"


def test_clearing_black_ones_on_every_page(page, env, monkeypatch):  # noqa: F811
    lib, real = server.STATE.lib, tones.measure  # noqa: F811
    monkeypatch.setattr(tones, "measure", lambda b: (time.sleep(.1), real(b))[1])  # slow enough to see how far it is
    build(env, more=70)
    scan(lib)
    page.reload()
    open_tool(page, "thumbs")
    page.wait_for_selector(".thumbs-colors:has-text('Colors checked')")
    _shot(page, "tones-checking")
    show, sort = page.locator("select[aria-label=Show]"), page.locator("select[aria-label=Sort]")
    page.wait_for_function("!document.querySelector('.thumbs-colors').textContent", timeout=60000)
    show.select_option("black")
    page.wait_for_selector(".thumbs-pick-all:has-text('Select all 74')")
    assert page.locator(".blur-tile").count() == 60 and page.locator(".thumbs-all").count() == 0
    assert "Almost one color (76)" in show.inner_text()
    _shot(page, "tones-black")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.click(".thumbs-pick-all")
    page.wait_for_selector(".blur-bar b:has-text('74 selected')")
    page.click("button:has-text('Archive or delete…')")
    page.wait_for_selector(".modal:has-text('14 of these are on other pages')")
    page.click(".modal button.danger")
    page.wait_for_selector(".modal .last-copy input")
    page.check(".modal .last-copy input")
    page.click(".modal .actions button.danger")
    page.wait_for_selector("#toast:has-text('Deleted 74 files')", timeout=30000)
    page.wait_for_selector("text=No pictures like that here.")
    show.select_option("")
    page.wait_for_function("document.querySelectorAll('.blur-tile').length === 8")
    sort.select_option("small")
    page.wait_for_selector(".blur-tile:first-child:has-text('blue.jpg')")
    _shot(page, "tones-small")
    show.select_option("gray")
    page.wait_for_function("document.querySelectorAll('.blur-tile').length === 1")
    assert page.locator(".thumbs-pick-all").count() == 0  # old family photos: only by hand
    assert not page.errors and jobs.get("tones").state == "done"

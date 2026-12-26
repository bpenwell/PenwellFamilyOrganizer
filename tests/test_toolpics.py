"""Manage › Thumbnails: small pictures other programs made are found for a reason, and nothing that matters goes with them."""
import json
import os
import random

import pytest
from PIL import Image, ImageDraw

from familyphotos import server, toolpics

from .manage_boxes import open_tool
from .test_app import env, lib, scan  # noqa: F401  (fixtures and helper)
from .test_ui_organize import page  # noqa: F401  (fixture)


def _scene(seed, size=(1600, 1200)):
    """A made-up landscape that looks like no other one."""
    rnd = random.Random(seed)
    w, h = size
    im = Image.new("RGB", size, tuple(rnd.randrange(130, 230) for _ in range(3)))
    d = ImageDraw.Draw(im)
    for _ in range(9):
        x, y, r = rnd.randrange(w), rnd.randrange(h), rnd.randrange(w // 12, w // 4)
        c = tuple(rnd.randrange(20, 240) for _ in range(3))
        (d.ellipse if rnd.random() < .5 else d.rectangle)((x - r, y - r // 2, x + r, y + r), fill=c)
    noise = Image.frombytes("L", (160, 120), rnd.randbytes(160 * 120)).resize(size)  # like a real picture, a PNG of it isn't tiny
    return Image.blend(im, Image.merge("RGB", (noise,) * 3), .12)


def _save(root, rel, im, date=None, make=None):
    path = os.path.join(root, *rel.split("/"))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    exif = Image.Exif()
    if date:
        exif.get_ifd(0x8769)[36867] = date
    if make:
        exif[271] = make
    im.save(path, **({"exif": exif, "quality": 92} if rel.endswith(".jpg") else {}))


OUT = "Documents/Catalog/scene-output"


def build(root):
    for i in range(1, 9):
        _save(root, f"{OUT}/stamps/{i:05d}.png", _scene(i, (640, 480)).crop((140, 200, 500, 272)))
        _save(root, f"{OUT}/posters/01-{i * 37:05d}.jpg", _scene(i, (640, 480)).resize((320, 240)))
    _save(root, f"{OUT}/sheets/001.png", _scene(50, (1468, 1216)))
    _save(root, "Scans/lake.jpg", _scene(100))  # no date of its own ...
    _save(root, "Scans/Thumbnails/lake.jpg", _scene(100).resize((320, 240)), date="1994:07:04 12:00:00")  # ... but its thumbnail knows
    _save(root, "Scans/barn_thumb.jpg", _scene(101).resize((160, 120)))
    _save(root, "Scans/barn.jpg", _scene(101), date="1995:08:01 09:00:00", make="Canon")
    _save(root, "Old/iPhoto Library/Data/2005/lost.jpg", _scene(102).resize((320, 240)))  # its photo is gone
    _save(root, "Music/Songs/AlbumArt_{B5020207-474E-4720-EBD1-2C2ED0DB6500}_Large.jpg", _scene(103, (300, 300)))
    _save(root, "Phone/IMG_0001.jpg", _scene(104, (640, 480)), date="2003:05:05 10:00:00", make="Nokia")  # a real, small photo
    _save(root, "Phone/output/2004.jpg", _scene(105, (1600, 1200)), date="2004:05:05 10:00:00", make="Canon")


@pytest.fixture()
def thumbs(lib, env):  # noqa: F811
    build(env)
    scan(lib)
    return lib


def _ids(lib):  # noqa: F811
    return {r[0]: r[1] for r in lib.conn().execute("SELECT path, id FROM photos")}


def _all(lib):  # noqa: F811
    return toolpics.listing(lib, toolpics.look(lib), {"all": ["1"], "printed": ["1"]})


def test_each_reason_and_what_is_never_listed(thumbs):
    ids, seen = _ids(thumbs), toolpics.look(thumbs)
    at = lambda p: (seen["why"].get(ids[p]), seen["group"].get(ids[p]))  # noqa: E731
    assert at(f"{OUT}/stamps/00001.png") == at(f"{OUT}/posters/01-00037.jpg") == ("output", "sure")
    assert at(f"{OUT}/sheets/001.png") == ("output", "check")  # big: somebody looks first
    assert at("Scans/Thumbnails/lake.jpg") == ("folder", "sure") and at("Scans/barn_thumb.jpg") == ("name", "sure")
    assert at("Music/Songs/AlbumArt_{B5020207-474E-4720-EBD1-2C2ED0DB6500}_Large.jpg") == ("cover", "sure")
    assert at("Old/iPhoto Library/Data/2005/lost.jpg") == ("apple", "check")  # the full-size photo isn't here
    for p in ("Phone/IMG_0001.jpg", "Phone/output/2004.jpg", "Scans/lake.jpg", "Scans/barn.jpg"):
        assert at(p) == (None, None), p
    assert seen["full"][ids["Scans/barn_thumb.jpg"]] == ids["Scans/barn.jpg"]
    assert toolpics.count(thumbs) == 21


@pytest.mark.parametrize("path, w, h, want", [
    ("Pics/Photos.photoslibrary/resources/derivatives/a/x_1.jpeg", 360, 270, ("apple", True)),
    ("Pics/Photos.photoslibrary/originals/a/x_1.jpeg", 360, 270, None),
    ("Pics/Photos.photoslibrary/resources/derivatives/a/x_1.jpeg", 2048, 1536, None),  # may be the only big one left
    ("Web/holiday-150x150.jpg", 150, 150, ("name", True)),
    ("Web/tn_holiday.jpg", 120, 90, ("name", True)),
    ("Pics/Thumb wrestling/IMG_1.jpg", 400, 300, None),
    ("Pics/tnt.jpg", 400, 300, None),
    ("Pics/Stamps/00001.png", 360, 72, None),  # a stamp collection is no program's output
    ("Pics/a.gif", 90, 90, ("tiny", False)),
])
def test_judge(path, w, h, want):
    assert toolpics.judge(path, w, h, False, False) == want


def test_still_found_after_sorting_moved_it(thumbs):
    from familyphotos import lineage

    pid = _ids(thumbs)[f"{OUT}/stamps/00002.png"]
    lineage.record(thumbs, pid, "move", "Photos/Date unknown/stamps/00002.png")
    c = thumbs.conn()
    c.execute("UPDATE photos SET path='Photos/Date unknown/stamps/00002.png', folder='Photos/Date unknown/stamps' WHERE id=?", (pid,))
    c.commit()
    assert toolpics.found(thumbs)[pid] == ("output", True)


def test_used_ones_stay_out_of_clear_all(thumbs):
    ids, c = _ids(thumbs), thumbs.conn()
    before = set(_all(thumbs)["ids"])
    from familyphotos import faces, pets

    faces.ensure_schema(c)
    pets.ensure_schema(c)
    p = [ids[f"{OUT}/posters/01-{i * 37:05d}.jpg"] for i in range(1, 9)]
    c.execute("INSERT INTO faces (photo_id, person, person_source) VALUES (?, 'Alex', 'auto')", (p[0],))
    c.execute("INSERT INTO faces (photo_id, person, person_source) VALUES (?, 'Alex', 'suggested')", (p[1],))  # only a guess
    c.execute("INSERT INTO pets (photo_id, name, source) VALUES (?, 'Rex', 'user')", (p[2],))
    c.execute("UPDATE photos SET priority=1 WHERE id=?", (p[3],))
    c.commit()
    thumbs.set_tag(p[4], "Keywords", "tapes", "user", 1.0, "ok")
    c.execute("INSERT INTO stories (target, target_key, body) VALUES ('photo', ?, 'The boat')", (f"{OUT}/posters/01-00222.jpg",))
    toolpics.keep(thumbs, [p[6]])
    c.commit()
    assert before - set(_all(thumbs)["ids"]) == {p[0], p[2], p[3], p[4], p[5], p[6]}
    held = toolpics.held(thumbs, p)
    assert held[p[0]] == "Used for a person" and held[p[2]] == "Used for a pet" and p[1] not in held
    kept = toolpics.listing(thumbs, toolpics.look(thumbs), {"kept": ["1"]})
    assert [x["id"] for x in kept["items"]] == [p[6]] and kept["kept"] == 1


def test_a_still_waits_until_the_date_printed_on_it_was_read(thumbs):
    ids, c = _ids(thumbs), thumbs.conn()
    still = ids[f"{OUT}/posters/01-00037.jpg"]
    some = lambda: toolpics.listing(thumbs, toolpics.look(thumbs), {"all": ["1"]})["ids"]  # noqa: E731
    assert len(some()) == 3 and still not in some()  # the thumbnails and the album cover
    # read: a date that waits for an answer, one somebody said no to, and none at all
    more = [ids[f"{OUT}/stamps/{i:05d}.png"] for i in (1, 2, 3)]
    c.executemany("INSERT INTO printed_dates (photo_id, date, answer) VALUES (?,?,?)",
                  [(more[0], "1998-06-22", None), (more[1], "1998-06-22", "no"), (more[2], None, None)])
    c.execute("UPDATE photos SET taken_at='1998-06-22T12:00:00', date_source='user' WHERE id=?", (still,))  # and a yes
    c.commit()
    assert set(some()) >= {still, more[1], more[2]} and more[0] not in some() and len(some()) == 6


def test_a_date_goes_to_the_photo_only_when_it_is_missing_there(thumbs):
    ids = _ids(thumbs)
    want = [{"thumb": ids["Scans/Thumbnails/lake.jpg"], "photo": ids["Scans/lake.jpg"]}]
    assert _all(thumbs)["dates"] == want
    c = thumbs.conn()
    c.execute("UPDATE photos SET date_source='user' WHERE id=?", (ids["Scans/lake.jpg"],))
    c.commit()
    assert _all(thumbs)["dates"] == []


def _shot(page, name):  # noqa: F811
    d = os.environ.get("SHOTS_DIR")
    if d:
        for scheme, width in (("light", 1280), ("dark", 1280), ("phone", 390)):
            page.emulate_media(color_scheme="dark" if scheme == "dark" else "light")
            page.set_viewport_size({"width": width, "height": 860})
            page.wait_for_timeout(400)
            page.screenshot(path=f"{d}/{name}-{scheme}.png")
        page.emulate_media(color_scheme="light")
        page.set_viewport_size({"width": 1280, "height": 860})


def test_the_page_use_dates_and_clear_all(page, env):  # noqa: F811
    lib = server.STATE.lib  # noqa: F811
    build(env)
    scan(lib)
    ids, c = _ids(lib), lib.conn()
    from familyphotos import faces

    faces.ensure_schema(c)
    c.execute("INSERT INTO faces (photo_id, person, person_source) VALUES (?, 'Alex', 'user')", (ids[f"{OUT}/posters/01-00037.jpg"],))
    c.commit()
    page.reload()
    open_tool(page, "thumbs")
    page.wait_for_selector(".thumbs-view .blur-tile")
    assert page.locator(".blur-tile").count() == 19 and page.locator(".badge:has-text('Used for a person')").count() == 1
    _shot(page, "thumbs-page")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.click("button:has-text('Look at these first')")
    page.wait_for_selector(".blur-tile .badge:has-text('No bigger photo found')")
    assert page.locator(".thumbs-all").count() == 0
    _shot(page, "thumbs-check")
    page.click(".thumbs-view .seg button:has-text('Thumbnails')")
    page.wait_for_selector(".thumbs-all")
    page.click(".thumbs-dates button")
    page.wait_for_selector(".thumbs-dates", state="detached")
    row = lib.conn().execute("SELECT taken_at, date_source FROM photos WHERE id=?", (ids["Scans/lake.jpg"],)).fetchone()
    assert row["taken_at"].startswith("1994-07-04") and row["date_source"] == "user"
    assert "Clear all 3…" in page.inner_text(".thumbs-all")
    page.check(".thumbs-printed")
    page.wait_for_selector(".thumbs-all:has-text('Clear all 18…')")
    page.click(".thumbs-all")
    page.wait_for_selector(".modal .archive-choice")
    assert "1 picture stays" in page.inner_text(".modal") and "15 pictures may show a date" in page.inner_text(".modal")
    _shot(page, "thumbs-ask")
    page.click(".modal button.danger")
    page.wait_for_selector(".modal .last-copy input")
    assert page.locator(".modal .actions button.danger").is_disabled()  # the last copies go: somebody has to say so
    page.check(".modal .last-copy input")
    _shot(page, "thumbs-delete")
    page.click(".modal .actions button.danger")
    page.wait_for_selector("#toast:has-text('Deleted 18 files')", timeout=20000)
    page.wait_for_function("document.querySelectorAll('.blur-tile').length === 1")
    left = {r[0] for r in lib.conn().execute("SELECT id FROM photos")}
    assert {ids["Scans/lake.jpg"], ids["Scans/barn.jpg"], ids[f"{OUT}/posters/01-00037.jpg"], ids[f"{OUT}/sheets/001.png"]} <= left
    assert not os.path.exists(os.path.join(env, *OUT.split("/"), "stamps", "00001.png"))
    assert json.loads(page.evaluate("fetch('/api/manage').then((r) => r.text())"))["thumbs"] == 3
    assert not page.errors

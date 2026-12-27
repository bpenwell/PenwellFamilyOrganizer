"""Duplicates › "Tag all": look-alikes that aren't duplicates get their tags, date, event and story together, and one Undo takes it all back."""
import json
import os

import pytest
from PIL import Image, ImageDraw

from .manage_boxes import open_tool
from .test_app import call, env  # noqa: F401  (fixture)
from .test_ui_manage import page as manage_page  # noqa: F401  (fixture)

PAGES = 4


def diary(folder, n=PAGES, step=23):
    """Pages of a ring binder: the same page with other writing on it."""
    os.makedirs(folder, exist_ok=True)
    for i in range(n):
        im = Image.new("RGB", (900, 1200), (40, 34, 30))
        d = ImageDraw.Draw(im)
        d.rectangle((90, 60, 780, 1140), fill=(244, 240, 226))
        d.rectangle((90, 60, 780, 120), fill=(70, 95, 130))
        for y in range(180, 1100, 46):
            d.line((130, y, 740, y), fill=(170, 180, 200), width=2)
        for k, y in enumerate(range(160, 1080, 46)):
            d.line((140, y, 240 + (k * 97 + i * step) % 460, y), fill=(50, 50, 90), width=7)
        for y in range(180, 1100, 180):
            d.ellipse((750, y, 830, y + 50), outline=(190, 190, 195), width=9)
        im.save(os.path.join(folder, f"page {i + 1}.jpg"), quality=92)


@pytest.fixture()
def page(env, request):  # noqa: F811
    diary(os.path.join(env, "Pictures", "Diary"))
    pg = request.getfixturevalue("manage_page")
    pg.base = pg.url.split("/#")[0]
    open_tool(pg, "dupes")
    pg.wait_for_selector(".dup")
    pg.click(".tier-tabs .tier >> nth=" + ("2" if the_set(pg)["tier"] == "similar" else "1"))
    pg.wait_for_selector(".dup:has-text('page 1.jpg')")
    return pg


def get(base, path):
    return json.loads(call(base, path)[1])


def the_set(pg):
    return next(g for g in get(pg.base, "/api/duplicates?similar=1")["groups"] if any(x["filename"] == "page 1.jpg" for x in g["items"]))


def state(ids):
    """Everything the catalog says about these photos."""
    from familyphotos import server

    c = server.STATE.lib.conn()
    q = ",".join(map(str, ids))
    return [[tuple(r) for r in c.execute(sql)] for sql in (
        f"SELECT id, taken_at, date_source, event_id FROM photos WHERE id IN ({q}) ORDER BY id",
        f"SELECT * FROM photo_tags WHERE photo_id IN ({q}) ORDER BY photo_id, tag_id",
        f"SELECT * FROM photo_dates WHERE photo_id IN ({q})", f"SELECT * FROM date_fixes WHERE photo_id IN ({q})",
        "SELECT * FROM events ORDER BY id", "SELECT target, target_key, body FROM stories", "SELECT grp, name FROM tags ORDER BY id",
        "SELECT name FROM people ORDER BY name", "SELECT key FROM dupe_keep_all")]


def tag(pg, body):
    code, r = call(pg.base, "/api/together", body)[:2]
    return code, json.loads(r)


def test_the_whole_set_from_the_page_and_undo(page):
    g = the_set(page)
    ids = [x["id"] for x in g["items"]]
    assert len(ids) == PAGES
    was = state(ids)
    card = page.locator(".dup", has_text="page 1.jpg")
    card.locator(f"button:text-is('Tag all {PAGES}')").click()
    assert page.locator(".tg-strip img").count() == PAGES
    page.keyboard.press("Enter")  # nothing filled in: it says so and stays open
    page.wait_for_selector("#toast:has-text('at least one')")
    page.keyboard.type("diary")
    page.click("text=+ Another tag")
    page.locator(".tg-tag select").nth(1).select_option("People")
    page.keyboard.type("Grandma Jo")
    page.fill(".tg input[aria-label=Date]", "not a date")
    page.wait_for_selector(".fd-says.fd-bad")
    page.keyboard.press("Enter")
    page.wait_for_timeout(300)
    assert page.locator(".together").count() == 1 and state(ids) == was
    page.fill(".tg input[aria-label=Date]", "July 1987")
    page.wait_for_selector(".fd-says.ok:has-text('July 1987')")
    page.fill(".tg input[aria-label=Event]", "Grandma's diary")
    page.wait_for_selector("text=Starts a new event")
    page.fill(".tg textarea", "She wrote in it at the lake house.")
    page.focus(".tg input[aria-label=Event]")
    page.keyboard.press("Enter")
    page.wait_for_selector(".together", state="detached")
    page.wait_for_selector("#toast:has-text('Saved for 4 photos')")
    assert not page.locator(".dup", has_text="page 1.jpg").count()
    for i in ids:
        d = get(page.base, f"/api/photo/{i}")
        assert {("Things", "diary"), ("People", "Grandma Jo"), ("Events", "Grandma's diary")} <= {(t["grp"], t["name"]) for t in d["tags"]}
        assert d["taken_at"].startswith("1987-07") and d["event"]["name"] == "Grandma's diary" and d["event"]["photo_count"] == PAGES
        assert d["event"]["start_at"].startswith("1987-07") and [s["body"] for s in d["stories"]] == ["She wrote in it at the lake house."]
    assert get(page.base, "/api/photos?q=lake+house")["total"] >= PAGES
    page.click("#toast .toast-act")
    page.wait_for_selector(".dup:has-text('page 1.jpg')")
    assert state(ids) == was
    assert not page.errors


def test_an_event_that_is_there_already_and_a_set_that_stays(page):
    g = the_set(page)
    ids = [x["id"] for x in g["items"]]
    trip = next(e for e in get(page.base, "/api/events")["events"] if e["folder"] != "Pictures/Diary" and e["photo_count"] > 1)
    was = state(ids)
    code, r = tag(page, {"ids": ids, "event": {"id": trip["id"]}, "story": "Found in the attic."})
    assert code == 200 and r["photos"] == PAGES
    now = {e["id"]: e for e in get(page.base, "/api/events")["events"]}
    assert now[trip["id"]]["photo_count"] == trip["photo_count"] + PAGES
    # the event's other photos don't get the story
    assert {s["target"] for s in get(page.base, "/api/stories")["stories"]} == {"photo"} and len(get(page.base, "/api/stories")["stories"]) == PAGES
    assert the_set(page)["key"] == g["key"]
    assert call(page.base, "/api/together/undo", {"run": r["run"]})[0] == 200
    assert state(ids) == was
    assert call(page.base, "/api/together/undo", {"run": r["run"]})[0] == 409  # only once


def test_undo_leaves_what_was_changed_again_since(page):
    ids = [x["id"] for x in the_set(page)["items"]]
    _, r = tag(page, {"ids": ids, "date": "1987", "tags": [{"group": "Things", "name": "diary"}]})
    assert call(page.base, "/api/tags", {"ids": ids[:1], "date": "1990"})[0] == 200
    assert call(page.base, "/api/together/undo", {"run": r["run"]})[0] == 200
    first, second = (get(page.base, f"/api/photo/{i}") for i in ids[:2])
    assert first["taken_at"].startswith("1990") and not second["taken_at"].startswith("1987")
    assert not any(t["name"] == "diary" for t in first["tags"] + second["tags"])


@pytest.mark.parametrize("body", [{}, {"date": "someday"}, {"tags": [{"group": "Nonsense", "name": "x"}], "date": "1987"},
                                  {"tags": [{"group": "Things", "name": "x"}], "event": {"id": 999999}}])
def test_nothing_is_half_saved(page, body):
    ids = [x["id"] for x in the_set(page)["items"]]
    was = state(ids)
    assert tag(page, {"ids": ids, **body})[0] == 400 and state(ids) == was


def test_exact_copies_have_no_tag_button(page):
    page.click(".tier-tabs .tier >> nth=0")
    page.wait_for_selector(".dup:has-text('Exact copies')")
    assert not page.locator(".dup button:has-text('Tag ')").count()

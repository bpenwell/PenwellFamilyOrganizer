"""Manage › Progress (progress.py, progress.js): what was done so far, how it began, and "That's enough"."""
import sqlite3

import pytest

from familyphotos import faces, lineage, progress, server as srv_mod, vault

from .test_app import env, lib  # noqa: F401  (fixtures)
from .manage_boxes import open_checklist
from .test_birthdays import album, playwright  # noqa: F401  (fixture)
from .test_ui import app_url  # noqa: F401  (fixture)


def ids(lib):  # noqa: F811
    return [r[0] for r in lib.conn().execute("SELECT id FROM photos WHERE status='ok' AND kind='photo' ORDER BY id")]


def test_past_work_counts(lib, album):  # noqa: F811
    """Everything on the page comes from what was kept before the page existed."""
    assert progress.counts(lib)["people"] == 0
    album("2019-05-01", "Theo", "Sam")
    album("2020-05-01", "Theo", source="user")
    a, b, c, _ = ids(lib)[2:6]
    size = lib.conn().execute("SELECT size FROM photos WHERE id=?", (a,)).fetchone()[0]
    _delete(lib, a, b)
    _delete(lib, c, None)
    n = progress.counts(lib)
    assert (n["people"], n["dates"], n["copies"], n["photos"]) == (2, 1, 1, 1) and n["freed"] > size
    assert progress.worked(lib)


def _delete(lib, pid, keep):  # noqa: F811
    c = lib.conn()
    lineage.record(lib, pid, "delete" + (f" (kept {keep})" if keep else ""), "")
    c.execute("DELETE FROM photos WHERE id=?", (pid,))
    c.commit()


def test_a_copy_archived_and_then_deleted_counts_once(lib):  # noqa: F811
    a, b = ids(lib)[:2]
    lineage.record(lib, a, f"archive (kept {b})", "x")
    lib.conn().execute("UPDATE photos SET status='archived' WHERE id=?", (a,))
    lib.conn().commit()
    assert progress.counts(lib)["copies"] == 1 and progress.counts(lib)["freed"] == 0  # it still takes room
    _delete(lib, a, None)
    n = progress.counts(lib)
    assert (n["copies"], n["photos"]) == (1, 0) and n["freed"] > 0


def test_faces_by_hand_and_by_the_app_are_apart(lib):  # noqa: F811
    c = lib.conn()
    faces.ensure_schema(c)
    for pid, person, src in zip(ids(lib), ("Theo", "Theo", "Theo", "Sam"), ("user", "auto", "auto", "suggested")):
        c.execute("INSERT INTO faces(photo_id, x, y, w, h, person, person_source, status) VALUES (?,0,0,.1,.1,?,?,'ok')", (pid, person, src))
    c.commit()
    n = progress.counts(lib)
    assert (n["faces"], n["faces_app"]) == (1, 2)  # a guess isn't a name


def test_the_start_and_every_import_after_it(lib):  # noqa: F811
    c = lib.conn()
    c.execute("DELETE FROM photo_tags")  # (names that came with the photos)
    all_ = ids(lib)
    before = c.execute("SELECT COUNT(*) FROM photos WHERE kind!='document' AND status!='missing'").fetchone()[0]
    progress.arrived(lib)
    progress.note(lib, copies=7, blurry=3)
    progress.note(lib, copies=2, face_groups=9)  # what is cleared later doesn't change how it began
    r = c.execute("SELECT * FROM progress_marks").fetchall()
    assert len(r) == 1 and (r[0]["copies"], r[0]["blurry"], r[0]["face_groups"], r[0]["about"]) == (7, 3, 9, 0)
    progress.arrived(lib)  # nothing new
    c.execute("INSERT INTO photos(path, folder, filename, ext, kind, status, added_at) VALUES ('n/1.jpg','n','1.jpg','.jpg','photo','ok','2026-01-01')")
    c.commit()
    progress.arrived(lib)
    assert c.execute("SELECT COUNT(*) FROM progress_marks").fetchone()[0] == 2
    _delete(lib, all_[0], all_[1])
    s = progress.page(lib)["start"]
    assert (s["photos"], s["added"], s["about"], s["nobody"]) == (before, 1, False, True)  # a photo that was cleared was there at the start


def test_a_drive_from_before_this_gets_an_estimated_start(lib):  # noqa: F811
    c = lib.conn()
    c.execute("UPDATE photos SET added_at='2026-03-03T10:00:00'")
    late = ids(lib)[-1]
    c.execute("UPDATE photos SET added_at='2026-06-01T10:00:00' WHERE id>=?", (late,))
    c.commit()
    progress.begin(lib, about=True)
    progress.note(lib, copies=5)  # what is waiting today isn't what was waiting then
    r = c.execute("SELECT * FROM progress_marks").fetchone()
    assert r["about"] == 1 and r["at"].startswith("2026-03-03") and r["upto"] < late and r["copies"] is None


def test_a_copy_handed_down_begins_its_own(lib, album):  # noqa: F811
    album("2019-05-01", "Theo", source="user")
    progress.arrived(lib)
    progress.set_enough(lib, "dupes", True, 4)
    out = sqlite3.connect(lib.db_path)
    progress.forget(out)
    out.commit()
    out.close()
    lib.info["cloned_from"] = "somebody"
    assert progress.enough(lib) == {}
    progress.begin(lib, about=True)
    assert not progress.worked(lib)
    album("2020-05-01", "Sam", source="user")
    n = progress.counts(lib)
    assert (n["people"], n["dates"]) == (1, 1) and progress.page(lib)["start"]["nobody"] is False


def test_a_hidden_photo_is_in_no_number(lib, album):  # noqa: F811
    """Not in what was done, and not as a gap between the start and today either."""
    album("2019-05-01", "Theo", source="user")
    album("2020-05-01", "Theo", source="user")
    progress.arrived(lib)
    pid = lib.conn().execute("SELECT id FROM photos WHERE date_source='user' LIMIT 1").fetchone()[0]
    was = progress.page(lib)
    key, _ = vault.set_up(lib, "passcode-1234")
    vault.hide_one(lib, key, pid)
    now = progress.page(lib)
    assert now["start"]["photos"] == was["start"]["photos"] - 1 and now["done"]["dates"] == 1 and now["people"][0]["photos"] == 1
    assert now["done"]["copies"] == now["done"]["photos"] == 0
    kept = [dict(r) for r in lib.conn().execute("SELECT * FROM progress_marks")]
    assert set(kept[0]) == {"id", "at", "upto", "about", "copies", "blurry", "face_groups", "base"}  # no total of the library


def test_that_is_enough(lib):  # noqa: F811
    assert progress.set_enough(lib, "naming", True, 12) == {"naming": 12}
    assert progress.enough(lib) == {"naming": 12}
    assert progress.set_enough(lib, "naming", False) == {}
    with pytest.raises(ValueError):
        progress.set_enough(lib, "other", True)
    lib.meta_set(progress.ENOUGH, "[broken")
    assert progress.enough(lib) == {}


# ---- on the page

@pytest.fixture()
def page(app_url, monkeypatch):  # noqa: F811
    monkeypatch.setattr(srv_mod.faces, "support", lambda: {"ok": False, "reason": "Not in these tests."})
    pw = playwright or pytest.importorskip("playwright.sync_api")
    with pw.sync_playwright() as p:
        b = p.chromium.launch()
        pg = b.new_page(viewport={"width": 1280, "height": 900})
        pg.errors = []
        pg.on("pageerror", lambda e: pg.errors.append(str(e)))
        pg.url0 = app_url
        yield pg
        b.close()


def test_the_page(page):
    lib = srv_mod.STATE.require_lib()  # noqa: F811
    lib.conn().execute("DELETE FROM photo_tags")
    lib.conn().commit()
    page.goto(page.url0 + "#/manage")
    page.wait_for_selector(".next-up:not(.counting)")
    assert not page.locator(".next-sofar").count()  # nothing was done yet
    some = ids(lib)
    for pid in some[:6]:
        lib.set_tag(pid, "People", "Theo", "user")
    for pid in some[:3]:
        lib.set_tag(pid, "People", "Sam", "user")
    lib.conn().commit()
    page.reload()
    page.click(".next-sofar")
    page.wait_for_selector(".prog-people h3:text-is('You can find Theo in 6 photos now')")
    assert "tool=progress" in page.url and page.locator(".prog-prints img").count() == 5
    assert "Now 2 people do." in page.inner_text(".prog-people")
    page.click(".prog-faces button:has-text('Sam')")
    page.wait_for_selector(".prog-people h3:text-is('You can find Sam in 3 photos now')")
    page.locator(".prog-prints button").first.click()
    page.wait_for_selector(".viewer")
    page.keyboard.press("Escape")
    page.wait_for_selector(".viewer", state="detached")
    page.click(".back")
    page.wait_for_selector(".next-up")
    assert not page.errors


def test_enough_takes_a_step_off_the_list_for_good(page):
    lib = srv_mod.STATE.require_lib()  # noqa: F811
    lib.set_tag(ids(lib)[0], "People", "Theo", "user")
    lib.conn().execute("UPDATE events SET status='review', name='Farm' WHERE id=(SELECT MIN(id) FROM events)")
    lib.conn().commit()
    page.goto(page.url0 + "#/manage?tool=progress")
    page.click(".prog-left li[data-step=events] .prog-enough")
    page.wait_for_selector(".prog-left li.done[data-step=events] .prog-enough:text-is('Open again')")
    assert progress.enough(lib) == {"events": 1}
    lib.conn().execute("UPDATE events SET status='review', name='Lake' WHERE id=(SELECT MAX(id) FROM events)")
    lib.conn().commit()
    page.goto(page.url0 + "#/manage")
    page.reload()
    page.wait_for_selector(".next-up:not(.counting)")
    assert "Events" not in page.inner_text(".next-up")
    open_checklist(page)
    page.wait_for_selector(".step.done[data-step=events]:has-text('Finished. 1 new since')")
    page.click(".box-page > .back")
    page.click(".next-sofar")
    page.click(".prog-left li[data-step=events] .prog-enough")
    page.wait_for_selector(".prog-left li:not(.done)[data-step=events]")
    assert progress.enough(lib) == {} and not page.errors

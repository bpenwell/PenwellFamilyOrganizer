"""Manage › Progress (progress.py, progress.js): what was done so far, how it began, and "Mark done"."""
import sqlite3

import pytest

from familyphotos import faces, lineage, phones, progress, server as srv_mod, vault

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
    c.execute("INSERT INTO photos(path, folder, filename, ext, kind, status, added_at) VALUES ('n/1.jpg','n','1.jpg','.jpg','photo','ok','2099-01-01T10:00:00')")
    c.commit()
    progress.arrived(lib)
    assert c.execute("SELECT COUNT(*) FROM progress_marks").fetchone()[0] == 2
    _delete(lib, all_[0], all_[1])
    s = adds_up(lib)
    assert (s["photos"], s["added"], s["deleted"], s["about"], s["handed"]) == (before, 1, 1, False, False)  # a photo that was cleared was there at the start


def adds_up(lib):  # noqa: F811
    s = progress.story(lib)
    there = lib.conn().execute(f"SELECT COUNT(*) FROM photos WHERE {progress.LIVE} AND kind!='document'").fetchone()[0]
    assert s["photos"] + s["added"] - s["deleted"] - s["archived"] == s["now"] == there, s
    n = progress.counts(lib)
    assert n["copies"] + n["photos"] == s["deleted"] + s["archived"]
    return s


def _add(lib, name, kind="photo", at="2099-01-01T10:00:00"):  # noqa: F811
    """A photo that comes in later, the way the scan saves it."""
    c = lib.conn()
    pid = c.execute("INSERT INTO photos(id, path, folder, filename, ext, kind, status, size, added_at)"
                    f" VALUES ({lineage.NEW_ID},?,'n',?,?,?,'ok',10,?)", (f"n/{name}", name, "." + name.split(".")[1], kind, at)).lastrowid
    c.commit()
    return pid


def test_the_line_on_top_always_adds_up(lib, monkeypatch):  # noqa: F811
    progress.arrived(lib)
    c = lib.conn()
    whole = adds_up(lib)["photos"]
    a, b, d, e = ids(lib)[:4]
    _delete(lib, a, b)
    c.execute("UPDATE photos SET status='archived', archived_at='2099-01-01' WHERE id=?", (b,))
    assert (adds_up(lib)["photos"], adds_up(lib)["archived"]) == (whole, 1)
    c.execute("UPDATE photos SET status='missing' WHERE id=?", (d,))  # gone, or in a folder that was left out: in no number at all
    assert adds_up(lib)["photos"] == whole - 1
    doc = c.execute("SELECT id FROM photos WHERE kind='document' LIMIT 1").fetchone()[0]
    _delete(lib, doc, None)
    monkeypatch.setattr(lineage, "now", lambda: "2099-01-02T10:00:00")
    new = _add(lib, "1.jpg")
    _add(lib, "2.jpg")
    _delete(lib, new, None)
    s = adds_up(lib)
    assert (s["photos"], s["added"], s["deleted"], s["archived"]) == (whole - 1, 2, 2, 1)


def test_a_new_photo_never_gets_the_id_of_a_deleted_one(lib):  # noqa: F811
    """With the id came the deleted photo's original name and folder."""
    last = lib.conn().execute("SELECT MAX(id) FROM photos").fetchone()[0]
    was = lib.conn().execute("SELECT filename FROM photos WHERE id=?", (last,)).fetchone()[0]
    _delete(lib, last, None)
    from PIL import Image

    from .test_app import scan
    Image.new("RGB", (640, 480), (9, 80, 200)).save(lib.abs_path("Pictures/brand new.jpg"))
    scan(lib)
    new = lib.conn().execute("SELECT id FROM photos WHERE filename='brand new.jpg'").fetchone()[0]
    assert new > last and lineage.origin(lib, new) is None and lineage.origin(lib, last)["orig_filename"] == was


def test_ids_an_older_version_gave_twice_still_add_up(lib):  # noqa: F811
    progress.arrived(lib)
    whole = adds_up(lib)["photos"]
    last = ids(lib)[-1]
    c = lib.conn()
    c.execute("DELETE FROM photos WHERE id>?", (last,))
    c.execute("UPDATE progress_marks SET upto=?", (last,))
    c.commit()
    whole = adds_up(lib)["photos"]
    _delete(lib, last, None)
    c.execute("INSERT INTO photos(id, path, folder, filename, ext, kind, status, added_at) VALUES (?,'n/9.jpg','n','9.jpg','.jpg','photo','ok','2099-01-01T10:00:00')", (last,))
    c.commit()
    s = adds_up(lib)
    assert (s["photos"], s["added"], s["deleted"]) == (whole, 1, 1)


def test_the_years(lib, album):  # noqa: F811
    n = lib.conn().execute(f"SELECT COUNT(*) FROM photos WHERE {progress.LIVE} AND kind='photo'").fetchone()[0]
    album("2019-05-01")
    album("2019-06-01")
    assert progress.years(lib) == [[1950, n - 2], [2019, 2]]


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
    assert adds_up(lib)["added"] == c.execute("SELECT COUNT(*) FROM photos WHERE id>=? AND kind!='document' AND status!='missing'", (late,)).fetchone()[0]


def test_the_first_look_at_a_big_drive_can_take_days(lib):  # noqa: F811
    c = lib.conn()
    some = ids(lib)
    c.execute("UPDATE photos SET added_at='2026-03-03T10:00:00'")
    for i, at in ((-3, "2026-03-04T08:00:00"), (-2, "2026-03-05T07:30:00"), (-1, "2026-03-05T20:00:00")):
        c.execute("UPDATE photos SET added_at=? WHERE id=?", (at, some[i]))
    c.commit()
    progress.begin(lib, about=True)
    whole = adds_up(lib)["photos"]
    assert adds_up(lib)["added"] == 0
    for i in (-2, -1):  # a whole day of it is cleared, and the last ones: the start stays where it was
        _delete(lib, some[i], None)
    progress.begin(lib, about=True)
    assert (adds_up(lib)["photos"], adds_up(lib)["added"]) == (whole, 0)


def test_what_a_phone_brought_was_not_there_at_the_start(lib):  # noqa: F811
    c = lib.conn()
    c.execute("UPDATE photos SET added_at='2026-03-03T10:00:00'")
    c.execute("UPDATE photos SET added_at='2026-03-03T20:00:00' WHERE id=?", (ids(lib)[-1],))
    c.execute(f"DROP TABLE IF EXISTS {progress.TABLE}")  # as the version before this one kept it
    c.execute(progress.SCHEMA.replace(", until TEXT", ""))
    c.execute("INSERT INTO progress_marks(at, upto, about) VALUES ('2026-03-03T10:00:00', 999, 1)")
    phones.ensure_schema(c, None)
    c.execute("INSERT INTO phone_imports(device, item_key, name, size, path, outcome, at) VALUES ('p','1','1.jpg',1,'x','added','2026-03-03T19:59:00')")
    c.commit()
    progress.begin(lib, about=True)
    assert adds_up(lib)["added"] == 1


def test_a_photo_put_back_never_gets_the_history_of_another(lib):  # noqa: F811
    c = lib.conn()
    c.execute("DELETE FROM photos WHERE id>?", (ids(lib)[-1],))
    c.commit()
    pid = ids(lib)[-1]
    name = c.execute("SELECT filename FROM photos WHERE id=?", (pid,)).fetchone()[0]
    key, _ = vault.set_up(lib, "passcode-1234")
    entry = vault.hide_one(lib, key, pid)["entry"]
    other = _add(lib, "other.jpg")
    assert other == pid  # nothing tells that one was hidden
    _delete(lib, other, None)
    vault.put_back(lib, key, entry)
    back = c.execute("SELECT id FROM photos WHERE filename=?", (name,)).fetchone()[0]
    assert back != pid and lineage.origin(lib, back)["orig_filename"] == name and lineage.origin(lib, pid)["orig_filename"] == "other.jpg"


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
    assert (n["people"], n["dates"]) == (1, 1)
    c, whole = lib.conn(), adds_up(lib)["photos"]
    c.execute("UPDATE progress_marks SET at='2026-01-01T00:00:00'")
    c.execute("UPDATE photos SET added_at='2025-01-01T00:00:00'")
    c.execute("UPDATE photos SET status='archived', archived_at='2025-06-01' WHERE id=?", (ids(lib)[0],))  # in the Archive when the copy was made
    c.commit()
    _delete(lib, ids(lib)[1], None)
    s = adds_up(lib)
    assert s["handed"] and (s["photos"], s["deleted"], s["archived"]) == (whole - 1, 1, 0)


def test_a_hidden_photo_is_in_no_number(lib, album):  # noqa: F811
    """Not in what was done, and not as a gap between the start and today either."""
    album("2019-05-01", "Theo", source="user")
    album("2020-05-01", "Theo", source="user")
    progress.arrived(lib)
    pid = lib.conn().execute("SELECT id FROM photos WHERE date_source='user' LIMIT 1").fetchone()[0]
    was, faces_ = progress.page(lib), progress.people(lib)["people"][0]["photos"]
    key, _ = vault.set_up(lib, "passcode-1234")
    vault.hide_one(lib, key, pid)
    now = progress.page(lib)
    assert now["story"]["photos"] == was["story"]["photos"] - 1 and now["done"]["dates"] == 1
    assert faces_ == 2 and progress.people(lib)["people"][0]["photos"] == 1 and adds_up(lib)["added"] == 0
    assert now["done"]["copies"] == now["done"]["photos"] == 0
    kept = [dict(r) for r in lib.conn().execute("SELECT * FROM progress_marks")]
    assert set(kept[0]) == {"id", "at", "upto", "about", "copies", "blurry", "face_groups", "base", "until"}  # no total of the library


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
    page.wait_for_selector(".prog-people h3:text-is('Theo · 6 photos')")
    assert "tool=progress" in page.url and page.locator(".prog-prints img").count() == 6
    assert page.inner_text(".prog-done dl > div:has-text('People Named') dd") == "2"
    now = progress.story(lib)["now"]
    assert f"{now}" in page.inner_text(".prog-now") and "No change since" in page.inner_text(".prog-story")
    page.click(".prog-faces button:has-text('Sam')")
    page.wait_for_selector(".prog-people h3:text-is('Sam · 3 photos')")
    page.locator(".prog-prints button").first.click()
    page.wait_for_selector(".viewer")
    page.keyboard.press("Escape")
    page.wait_for_selector(".viewer", state="detached")
    page.click(".back")
    page.wait_for_selector(".next-up")
    assert not page.errors


def test_the_start_stands_on_top_and_a_year_opens_its_photos(page):
    lib = srv_mod.STATE.require_lib()  # noqa: F811
    c = lib.conn()
    c.execute("DELETE FROM progress_marks")
    c.commit()
    progress.begin(lib)
    whole = adds_up(lib)["photos"]
    _delete(lib, ids(lib)[0], ids(lib)[1])
    _add(lib, "1.jpg")
    _add(lib, "2.jpg")
    page.goto(page.url0 + "#/manage?tool=progress")
    page.wait_for_selector(".prog-start")
    assert str(whole) in page.inner_text(".prog-start") and str(whole + 1) in page.inner_text(".prog-now")
    assert "+2 Added" in page.inner_text(".prog-thread").replace("\n", " ") and "Removed" in page.inner_text(".prog-thread li:last-child")
    y, n = progress.years(lib)[-1]
    page.click(f".prog-year[data-tip^='{y}:']")
    page.wait_for_url(f"**year={y}**")
    assert not page.errors


def test_enough_takes_a_step_off_the_list_for_good(page):
    lib = srv_mod.STATE.require_lib()  # noqa: F811
    lib.set_tag(ids(lib)[0], "People", "Theo", "user")
    lib.conn().execute("UPDATE events SET status='review', name='Farm' WHERE id=(SELECT MIN(id) FROM events)")
    lib.conn().commit()
    page.goto(page.url0 + "#/manage?tool=progress")
    page.click(".prog-left li[data-step=events] .prog-enough")
    page.wait_for_selector(".prog-left li.done[data-step=events] .prog-enough:text-is('Reopen')")
    assert progress.enough(lib) == {"events": 1}
    lib.conn().execute("UPDATE events SET status='review', name='Lake' WHERE id=(SELECT MAX(id) FROM events)")
    lib.conn().commit()
    page.goto(page.url0 + "#/manage")
    page.reload()
    page.wait_for_selector(".next-up:not(.counting)")
    assert "Events" not in page.inner_text(".next-up")
    open_checklist(page)
    page.wait_for_selector(".step.done[data-step=events] .st-line:text-is('1 new')")
    page.click(".box-page > .back")
    page.click(".next-sofar")
    page.click(".prog-left li[data-step=events] .prog-enough")
    page.wait_for_selector(".prog-left li:not(.done)[data-step=events]")
    assert progress.enough(lib) == {} and not page.errors


def _hold_counts(page):
    """Counts are answered by the app at once, but reach the page only when the test lets them through."""
    held = []

    def hold(route):
        m = route.fetch().json()
        held.append(lambda: route.fulfill(json={**m, "late": True}))
    page.route("**/api/manage*", hold, times=1)
    return held


def _until(page, held):
    for _ in range(200):
        if held:
            return held.pop()
        page.wait_for_timeout(50)
    raise AssertionError("the page never asked for the counts")


@pytest.mark.parametrize("on", [True, False])
def test_counts_asked_for_before_a_press_dont_take_it_back(page, on):
    lib = srv_mod.STATE.require_lib()  # noqa: F811
    lib.conn().execute("UPDATE events SET status='review', name='Farm' WHERE id=(SELECT MIN(id) FROM events)")
    lib.conn().commit()
    if not on:
        progress.set_enough(lib, "events", True, 1)
    page.goto(page.url0 + "#/manage")
    page.wait_for_function("!!manageSummary.worked || 'events' in manageSummary || 'enough' in manageSummary")
    page.evaluate("clearTimeout(followTimer)")
    held = _hold_counts(page)
    page.evaluate("location.hash = '#/manage?tool=progress'")
    let_through = _until(page, held)
    was, then = (":not(.done)", ".done") if on else (".done", ":not(.done)")
    page.click(f".prog-left li{was}[data-step=events] .prog-enough")
    page.wait_for_selector(f".prog-left li{then}[data-step=events]")
    page.evaluate("document.activeElement.blur()")
    page.mouse.move(0, 0)
    let_through()
    page.wait_for_function("manageSummary.late")  # its other counts are still used
    assert page.evaluate("'events' in manageSummary.enough") is on
    assert page.locator(f".prog-left li{then}[data-step=events]").count() == 1
    assert progress.enough(lib) == ({"events": 1} if on else {}) and not page.errors


def test_late_counts_dont_replace_newer_ones(page):
    page.goto(page.url0 + "#/manage")
    page.wait_for_function("'enough' in manageSummary")
    page.evaluate("clearTimeout(followTimer)")
    held = _hold_counts(page)
    page.evaluate("() => { window.first = askCounts(api); }")
    let_through = _until(page, held)
    page.evaluate("askCounts(api)")
    let_through()
    page.evaluate("window.first")
    assert not page.evaluate("manageSummary.late") and not page.errors

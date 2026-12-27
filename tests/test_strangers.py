"""Somebody nobody needs to name: no name, no count, no question, here or in other photos, and easy to bring back."""
import re

import numpy as np
import pytest

from familyphotos import bestshot, dupes, faces

from .test_app import env, lib  # noqa: F401  (fixtures)
from .test_background_faces import BIG, _add, _face, _vec
from .test_faces import run_faces
from .test_name_group import _group, _like
from .test_people_in_photos import found, one, said  # noqa: F401  (fixture and helpers)
from .test_ui import app_url, page  # noqa: F401  (fixtures)

SIDE = (0.7, 0.2, 0.2, 0.3, 0.9)


def _status(lib, *fids):  # noqa: F811
    return [_face(lib, f)["status"] for f in fids]


def test_a_stranger_is_gone_from_every_list_and_question(lib):  # noqa: F811
    crowd = [_add(lib, n, BIG, _like(1, n)) for n in range(3)]
    _group(lib, crowd)
    other = _add(lib, 4, BIG, _vec((1, 2)))
    r = faces.set_stranger(lib, crowd[:1])
    assert (r["strangers"], r["left"], r["ids"]) == (1, 0, crowd[:1])
    faces.match_all(lib)  # the same person in the other photos goes too
    assert _status(lib, *crowd, other) == ["stranger"] * 3 + ["ok"]
    assert faces.groups(lib)["total"] == 0
    for pile in ({}, {"unknown": True}, {"background": True}):
        assert not {f["id"] for f in faces.unsorted_faces(lib, **pile)["faces"]} & set(crowd)
    assert not set(faces.alike(lib, other)) & set(crowd)
    s = faces.summary(lib)
    assert (s["faces"], s["strangers"]) == (1, 3)
    assert not faces.people_faces(lib)
    assert not lib.conn().execute("SELECT 1 FROM people WHERE name LIKE '%stranger%'").fetchone()  # nobody was made up
    listed = {f["id"]: f["auto"] for f in faces.unsorted_faces(lib, strangers=True)["faces"]}
    assert listed == {crowd[0]: False, crowd[1]: True, crowd[2]: True}
    pid = _face(lib, crowd[0])["photo_id"]
    assert [f["stranger"] for f in faces.photo_faces(lib, pid)] == [1]
    assert pid not in dupes._people_counts(lib.conn(), [pid])


def test_undo_brings_everything_back_and_it_stays_back(lib):  # noqa: F811
    crowd = [_add(lib, n, BIG, _like(1, n)) for n in range(4)]
    _group(lib, crowd)
    r = faces.set_stranger(lib, crowd[:2], crowd[2:])
    assert r["strangers"] == 4 and set(_status(lib, *crowd)) == {"stranger"}
    faces.match_all(lib)
    assert faces.not_stranger(lib, r["ids"])["back"] == 4
    assert set(_status(lib, *crowd)) == {"ok"}
    assert len({_face(lib, f)["cluster_id"] for f in crowd}) == 1 and _face(lib, crowd[0])["cluster_id"] is not None
    faces.match_all(lib)
    assert set(_status(lib, *crowd)) == {"ok"}
    # undoing only the one that was clicked lets the others go as well
    faces.set_stranger(lib, crowd[:1])
    lib.conn().execute("UPDATE faces SET familiar=0")
    lib.conn().commit()
    faces.match_all(lib)
    assert set(_status(lib, *crowd)) == {"stranger"}
    faces.not_stranger(lib, crowd[:1])
    faces.match_all(lib)
    assert set(_status(lib, *crowd)) == {"ok"}


def test_family_is_never_set_aside_by_itself(lib):  # noqa: F811
    alex = _add(lib, 0, BIG, _vec((1, 1)), "Alex", "user")
    sure = _add(lib, 1, BIG, _vec((1, 1), (0.3, 40)))
    # somewhat like the stranger, but more like Alex; and one as much like both
    between = _add(lib, 2, BIG, _vec((1, 1), (0.8, 3)))
    stranger = _add(lib, 3, BIG, _vec((1, 3)))
    same = _add(lib, 4, BIG, _vec((1, 3), (0.3, 41)))
    faces.set_stranger(lib, [stranger, alex])
    faces.match_all(lib)
    assert _face(lib, alex)["person_source"] == "user" and _status(lib, alex, sure, between, same) == ["ok", "ok", "ok", "stranger"]
    assert _face(lib, sure)["person"] == "Alex"


def test_a_stranger_who_was_taken_for_family_loses_the_name(lib):  # noqa: F811
    _add(lib, 0, BIG, _vec((1, 1)), "Alex", "user")
    a, b = (_add(lib, n, BIG, _vec((0.48, 1), (0.87, 3), (0.1, 30 + n))) for n in (1, 2))
    faces.match_all(lib)
    assert _face(lib, a)["person"] == _face(lib, b)["person"] == "Alex"
    faces.set_stranger(lib, [a])
    faces.match_all(lib)
    assert _status(lib, a, b) == ["stranger", "stranger"] and _face(lib, b)["person"] is None


def test_a_name_that_waits_for_its_face_is_asked_about(lib):  # noqa: F811
    a, b = (_add(lib, n, BIG, _like(1, n)) for n in range(2))
    _add(lib, 1, SIDE, _vec((1, 9)))
    lib.set_tag(_face(lib, b)["photo_id"], "People", "Robin", "user", 1.0, "ok", "")
    faces.set_stranger(lib, [a])
    faces.match_all(lib)
    assert _face(lib, b)["status"] == "ok"


def test_a_library_from_before_strangers_opens(lib):  # noqa: F811
    from familyphotos.catalog import Library

    c = lib.conn()
    old = re.sub(r"(background INTEGER NOT NULL DEFAULT 0),(.*)\n.*familiar.*\n.*clear REAL.*", r"\1 \2", faces.SCHEMA)
    c.execute("DROP TABLE faces")
    c.executescript(old)
    assert "familiar" not in {r[1] for r in c.execute("PRAGMA table_info(faces)")}
    fid = _add(lib, 0, BIG, _like(1, 0))
    lib.close()
    again = Library(lib.drive_root, lib.lib_dir)
    assert faces.set_stranger(again, [fid])["strangers"] == 1
    again.close()


def test_only_what_fits_goes_with_a_group(lib):  # noqa: F811
    crowd = [_add(lib, n, BIG, _like(1, n)) for n in range(3)]
    far = _add(lib, 4, BIG, _vec((0.4, 1), (0.9, 4)))
    r = faces.set_stranger(lib, crowd[:2], [crowd[2], far])
    assert (r["strangers"], r["left"]) == (3, 1) and _face(lib, far)["status"] == "ok"
    assert _face(lib, crowd[0])["match"] is None and _face(lib, crowd[2])["match"] is not None


def test_a_name_typed_later_wins(lib):  # noqa: F811
    a = _add(lib, 0, BIG, _like(1, 0))
    faces.set_stranger(lib, [a])
    faces.name_faces(lib, [a], "Robin")
    assert (_face(lib, a)["status"], _face(lib, a)["person"]) == ("ok", "Robin")
    with pytest.raises(ValueError):
        faces.set_stranger(lib, [])


@pytest.mark.parametrize("body,face,match,level", [
    (0.10, 0.85, None, bestshot.NO),
    (0.40, 0.0, None, bestshot.NO),
    (0.70, 0.0, None, bestshot.MAYBE),  # somebody from behind may be there too: whole pages are deleted by a "no"
    (0.10, 0.0, 0.6, bestshot.MAYBE),   # the app only thinks it's the same stranger
])
def test_strangers_are_not_people_in_duplicates(one, body, face, match, level):  # noqa: F811
    c, pid, now = one
    found(c, pid, 0.95, status="stranger")
    c.execute("UPDATE faces SET match=? WHERE photo_id=?", (match, pid))
    assert now() == bestshot.NOT_YET
    said(c, pid, body, face)
    assert now() == level
    found(c, pid, 0.95)  # and somebody else beside them
    assert now() == bestshot.YES


def test_looking_again_at_a_changed_photo_keeps_the_stranger(lib):  # noqa: F811
    run_faces(lib)
    c = lib.conn()
    fid, pid = c.execute("SELECT id, photo_id FROM faces ORDER BY id").fetchone()
    faces.set_stranger(lib, [fid])
    c.execute("UPDATE faces SET match=0.7 WHERE id=?", (fid,))
    row = dict(c.execute("SELECT p.*, 1 AS scanned FROM photos p WHERE id=?", (pid,)).fetchone())
    f = _face(lib, fid)
    job = faces.FaceJob(lib, engine_factory=lambda: None)
    job._save(row, [faces.Face((f["x"], f["y"], f["w"], f["h"]), 0.9, np.frombuffer(f["embedding"], dtype=np.float32), b"")], "preview")
    c.commit()
    new = c.execute("SELECT status, match FROM faces WHERE photo_id=? AND status='stranger'", (pid,)).fetchone()
    assert tuple(new) == ("stranger", 0.7)


# --------------------------------------------------------------------------- in the browser
def _idle(page):  # noqa: F811
    page.wait_for_function("!savesOn()")


def test_viewer_stranger_undo_and_back(page):  # noqa: F811
    from familyphotos import server as srv_mod

    lib = srv_mod.STATE.lib  # noqa: F811
    run_faces(lib)
    c = lib.conn()
    pid, a, b = c.execute("SELECT photo_id, MIN(id), MAX(id) FROM faces GROUP BY photo_id HAVING COUNT(*)=2").fetchone()
    page.evaluate("id => openFacePhoto(id)", pid)
    row = page.locator(f".viewer-faces > .vface[data-face='{b}']")
    assert "won't ask about them again" in row.locator(".vface-stranger").get_attribute("title")
    row.locator(".vface-stranger").click()
    page.wait_for_selector(".vface-strangers summary:has-text('stranger')")
    _idle(page)
    assert row.count() == 0 and _face(lib, b)["status"] == "stranger"
    page.click("#toast .toast-act")
    row.wait_for()
    _idle(page)
    assert _face(lib, b)["status"] == "ok"
    row.locator(".vface-stranger").click()
    page.click(".vface-strangers summary")
    page.locator(f".vface-strangers .vface[data-face='{b}'] .vface-known").click()
    row.wait_for()
    _idle(page)
    assert _face(lib, b)["status"] == "ok" and not page.errors


def test_people_page_group_and_list(page):  # noqa: F811
    from familyphotos import server as srv_mod

    lib = srv_mod.STATE.lib  # noqa: F811
    c = lib.conn()
    faces.ensure_schema(c)
    crowd = [_add(lib, n, BIG, _like(1, n)) for n in range(4)]
    _group(lib, crowd)
    page.evaluate("S.view = 'people'; S.sub = null; renderView()")
    page.locator(".facegroup button:text-is('Strangers')").click()
    page.wait_for_selector("summary:has-text('Strangers (4)')")
    _idle(page)
    assert page.locator(".facegroup").count() == 0 and faces.summary(lib)["strangers"] == 4
    page.click("#toast .toast-act")
    page.wait_for_selector(".facegroup")
    _idle(page)
    assert faces.summary(lib)["strangers"] == 0
    page.locator(".facegroup button:text-is('Strangers')").click()
    page.click("summary:has-text('Strangers (4)')")
    page.locator(".pile .sorter-face").first.click()
    page.locator(".pile button:text-is('Not strangers')").click()
    page.wait_for_selector("summary:has-text('Strangers (')")
    _idle(page)
    assert "ok" in _status(lib, *crowd) and not page.errors

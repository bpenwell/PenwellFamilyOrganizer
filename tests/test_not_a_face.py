"""A hand isn't a face: the second look, what it leaves out, and "Not a face" beside a photo."""
import numpy as np
import pytest

from familyphotos import faces
from familyphotos import server as srv_mod
from familyphotos.faces import Face

from .test_app import env, lib  # noqa: F401  (fixtures)
from .test_background_faces import BIG, _add, _face, _vec
from .test_faces import run_faces
from .test_name_group import _like
from .test_sideways_faces import _engine, _photo
from .test_ui import app_url, page  # noqa: F401  (fixtures)

HAND = (0.6, 0.1, 0.2, 0.25)


class Sees:
    """A face finder that sees the same in every photo."""

    def __init__(self, *found):
        self.found = found

    def analyze(self, img, hint=""):
        return [Face(box, score, np.asarray(v, dtype=np.float32), b"jpg", *more) for box, score, v, clear, *turns in self.found
                for more in [(*(turns or [0]), clear)]]


def _old(lib, n, box, v, score=0.84, **more):  # noqa: F811
    """A face found by a version without the second look."""
    fid = _add(lib, n, (*box[:4], score), v)
    c = lib.conn()
    for k, val in more.items():
        c.execute(f"UPDATE faces SET {k}=? WHERE id=?", (val, fid))
    pid = c.execute("SELECT photo_id FROM faces WHERE id=?", (fid,)).fetchone()[0]
    c.execute("INSERT OR REPLACE INTO face_scans(photo_id, quick_hash, faces, source) SELECT id, quick_hash, 1, 'original' FROM photos WHERE id=?", (pid,))
    c.commit()
    return fid


def _all_scanned(lib):  # noqa: F811
    lib.conn().execute("INSERT OR IGNORE INTO face_scans(photo_id, quick_hash, faces, source) SELECT id, quick_hash, 0, 'original' FROM photos")
    lib.conn().commit()


def test_what_isnt_a_face_is_left_out(lib):  # noqa: F811
    run_faces(lib, Sees(((0.1, 0.2, 0.3, 0.4), 0.95, _vec((1, 1)), None), (HAND, 0.84, _vec((2, 1)), 0.74)))
    rows = lib.conn().execute("SELECT x, clear FROM faces").fetchall()
    assert rows and {(r["x"], r["clear"]) for r in rows} == {(0.1, None)}
    assert {r[0] for r in lib.conn().execute("SELECT faces FROM face_scans")} == {1}


def test_a_poor_face_is_only_a_question(lib):  # noqa: F811
    faces.name_faces(lib, [_add(lib, n, BIG, _like(1, n)) for n in range(3)], "Ann")
    poor = _add(lib, 4, BIG, _vec((0.6, 1), (0.8, 2)))
    close = _add(lib, 5, BIG, _like(1, 9))
    faces.match_all(lib)
    assert _face(lib, poor)["person_source"] == "auto"
    lib.conn().execute("UPDATE faces SET clear=1.05 WHERE id IN (?,?)", (poor, close))
    lib.conn().commit()
    faces.match_all(lib)
    assert (_face(lib, poor)["person"], _face(lib, poor)["person_source"]) == ("Ann", "suggested")
    assert _face(lib, close)["person_source"] == "auto"  # poor, but clearly her


def test_a_poor_face_teaches_nothing_beside_better_ones(lib):  # noqa: F811
    ids = [_add(lib, n, BIG, _like(1, n)) for n in range(5)]
    odd = _add(lib, 5, BIG, _vec((3, 1)))
    faces.name_faces(lib, ids + [odd], "Ann", match=False)
    lib.conn().execute("UPDATE faces SET clear=1.0 WHERE id=?", (odd,))
    lib.conn().commit()
    assert len(faces._person_refs(lib)["Ann"]) == 5
    lib.conn().execute("UPDATE faces SET person='Bea' WHERE id=?", (ids[0],))
    lib.conn().commit()
    assert len(faces._person_refs(lib)["Ann"]) == 5  # four good ones are too few to do without it


def test_faces_found_earlier_are_checked_again(lib):  # noqa: F811
    v = _vec((1, 1))
    hand = _old(lib, 0, HAND, v, person="Ann", person_source="auto", match=0.53)
    named = _old(lib, 1, HAND, v, person="Ann", person_source="user")
    sure = _old(lib, 2, HAND, v, score=0.93)
    unseen = _old(lib, 3, (0.1, 0.6, 0.1, 0.1), v)
    _all_scanned(lib)
    pid = _face(lib, hand)["photo_id"]
    lib.set_tag(pid, "People", "Ann", source="face")
    lib.conn().commit()
    assert faces.doubts_due(lib)
    run_faces(lib, Sees((HAND, 0.84, v, 0.74)))
    assert not faces.doubts_due(lib)
    assert _face(lib, hand) is None
    assert (_face(lib, named)["status"], _face(lib, named)["person"]) == ("ok", "Ann")
    assert _face(lib, sure)["clear"] is None and _face(lib, sure)["status"] == "ok"
    assert _face(lib, unseen)["status"] == "ok" and _face(lib, unseen)["clear"] < faces.CLEAR
    assert not lib.conn().execute("SELECT 1 FROM photo_tags pt JOIN tags t ON t.id=pt.tag_id WHERE t.name='Ann' AND pt.photo_id=?", (pid,)).fetchone()


def test_a_face_the_family_added_is_left_alone(lib):  # noqa: F811
    v = _vec((1, 1))
    added = _old(lib, 0, HAND, v, by_hand=1, person="Ann", person_source="user")
    _all_scanned(lib)
    assert not faces.doubts_due(lib)
    _old(lib, 0, (0.1, 0.6, 0.1, 0.1), v)  # the same photo is looked at again for another face
    before = tuple(_face(lib, added))
    run_faces(lib, Sees((HAND, 0.95, _vec((1, 2)), 0.74, 1)))
    assert tuple(_face(lib, added)) == before


def test_looking_closer_offers_what_the_second_look_would_leave_out():
    e = _engine(0.7)
    e.clearness = lambda *a: 0.5
    assert [f.clear for f in e.look_closer(_photo())] == [None]


def test_a_face_missed_before_is_added(lib):  # noqa: F811
    v = _vec((1, 1))
    old = _old(lib, 0, HAND, v)
    _all_scanned(lib)
    run_faces(lib, Sees((HAND, 0.84, v, 1.3), ((0.1, 0.2, 0.3, 0.4), 0.95, _vec((2, 1)), None)))
    rows = lib.conn().execute("SELECT id, x, status FROM faces WHERE photo_id=? ORDER BY x", (_face(lib, old)["photo_id"],)).fetchall()
    assert [(r["x"], r["status"]) for r in rows] == [(0.1, "ok"), (0.6, "ok")] and rows[1]["id"] == old


def test_a_face_seen_on_its_side_gets_the_better_look(lib):  # noqa: F811
    old = _old(lib, 0, HAND, _vec((1, 1)), person="Ann", person_source="user")
    _all_scanned(lib)
    run_faces(lib, Sees((HAND, 0.95, _vec((1, 2)), None, 1)))
    r = _face(lib, old)
    assert (r["person"], r["person_source"], r["turns"], r["score"]) == ("Ann", "user", 1, 0.95)
    assert r["embedding"] == _vec((1, 2)).tobytes() and faces.read_crop(lib, old) == b"jpg"


@pytest.mark.parametrize("state, starts", [("done", True), ("stopped", False)])
def test_the_check_starts_when_the_drive_opens(lib, monkeypatch, state, starts):  # noqa: F811
    _old(lib, 0, HAND, _vec((1, 1)))
    began = []
    monkeypatch.setattr(srv_mod, "FACES_BY_ITSELF", True)
    monkeypatch.setattr(srv_mod, "_after_photos", lambda lib: began.append(1))
    monkeypatch.setattr(faces, "support", lambda: {"ok": True, "models_ready": True})
    faces.answer(lib, True)
    lib.meta_set("faces_state", state)
    srv_mod._resume_faces(lib)
    assert bool(began) == starts


@pytest.mark.skipif(faces.np is None or faces.cv2 is None, reason="no face support here")
def test_the_second_look_wants_the_face_in_every_view():
    class Again:
        def __init__(self, scores):
            self.scores = list(scores)

        def setInputSize(self, size):
            self.px = size[0]

        def detect(self, part):
            assert part.shape[:2] == (self.px, self.px)
            s, m = self.scores.pop(0), self.px / 2
            side = self.px / {160: 2, 320: 3, 256: 4}[self.px]
            return 1, None if s is None else np.float32([[m - side / 2, m - side / 2, side, side, *[0] * 10, s], [0, 0, 9, 9, *[0] * 10, 0.99]])

    e = faces.Engine.__new__(faces.Engine)
    img = np.zeros((300, 400, 3), np.uint8)
    e.again = Again([0.9, 0.9, 0.9, 0.9])
    assert e.clearness(img, 50, 60, 80, 100, 10) == pytest.approx(1.4)
    e.again = Again([0.8, 0.5, None, 0.5])  # a hand: from one side only; the small face beside it doesn't count
    assert e.clearness(img, 350, 0, 80, 100, 4.5) < faces.NOT_A_FACE


def test_not_a_face_beside_a_photo_and_undo(page):  # noqa: F811
    lib = srv_mod.STATE.lib  # noqa: F811
    run_faces(lib)
    fid = lib.conn().execute("SELECT id FROM faces ORDER BY id").fetchone()[0]
    faces.name_faces(lib, [fid], "Robin")
    pid = _face(lib, fid)["photo_id"]
    page.evaluate("id => openFacePhoto(id)", pid)
    row = page.locator(f".vface[data-face='{fid}']")
    row.locator(".vface-notface").click()
    row.wait_for(state="detached")
    page.click("#toast .toast-act")
    page.locator(f".vface[data-face='{fid}'] b:has-text('Robin')").wait_for()
    assert (_face(lib, fid)["status"], _face(lib, fid)["person_source"]) == ("ok", "user")

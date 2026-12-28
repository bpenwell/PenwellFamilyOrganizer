"""Find face: somebody is tagged on a photo, but the app found no face for them. It looks closer, or the family draws the box."""
import json

import numpy as np
import pytest

from familyphotos import faces

from .test_app import call, env, lib, server  # noqa: F401  (fixtures and helper)
from .test_faces import BASE, FakeEngine, face_ids, run_faces
from .test_sideways_faces import _engine, _photo
from .test_ui import app_url, page  # noqa: F401  (fixtures)
from .test_ui_bottom import STRIP

PHOTO = "Pictures/2005 Lake Trip/DSC0002.jpg"
SPOT = (0.62, 0.55, 0.08, 0.1)  # nobody was found here


class Closer(FakeEngine):
    """Finds one more face when it looks closer, unless `spot` is None."""

    def __init__(self, spot=SPOT):
        super().__init__()
        self.spot = spot

    def look_closer(self, img):
        out = self.analyze(img, PHOTO)
        if self.spot:
            v = np.asarray(next(iter(BASE.values())), np.float32)
            out.append(faces.Face(self.spot, 0.6, v / np.linalg.norm(v), b"jpeg"))
        return out


def _tagged(lib, monkeypatch, name="Sam"):  # noqa: F811
    run_faces(lib)
    monkeypatch.setattr(faces, "find_model", lambda k: "there")
    c = lib.conn()
    pid = c.execute("SELECT id FROM photos WHERE path=?", (PHOTO,)).fetchone()[0]
    c.execute("INSERT INTO photo_tags(photo_id, tag_id, source, confidence, status) VALUES (?,?,'user',1,'ok')", (pid, lib.tag_id("People", name)))
    c.commit()
    for i, fid in enumerate(face_ids(lib, PHOTO)):
        faces.name_faces(lib, [fid], ["Alex", "Robin", "Casey"][i], match=False)
    return pid


def _box(b):
    return dict(zip("xywh", b))


def _tags(lib, pid):  # noqa: F811
    return {r[0] for r in lib.conn().execute("SELECT t.name FROM photo_tags pt JOIN tags t ON t.id=pt.tag_id WHERE pt.photo_id=? AND pt.status='ok'", (pid,))}


def test_a_face_the_app_wasnt_sure_of_is_found_when_it_looks_closer():
    e = _engine(0.7)
    assert e.analyze(_photo()) == []
    for turned in range(4):
        [f] = e.look_closer(faces.turn_image(_photo(), turned))
        assert np.allclose(f.box, faces.turn_box((500 / 800, 100 / 600, 100 / 800, 120 / 600), turned), atol=0.02)
        assert (f.turns + turned) % 4 == 0


def test_the_found_face_is_added_and_can_be_taken_off_again(lib, monkeypatch):  # noqa: F811
    pid = _tagged(lib, monkeypatch)
    before = len(faces.photo_faces(lib, pid))
    assert faces.without_face(lib, pid) == ["Sam"]
    r = faces.look_closer(lib, pid, "Sam", Closer())
    assert [tuple(b.values()) for b in r["boxes"]] == [SPOT]  # the ones with a name aren't asked about
    a = faces.add_face(lib, pid, "sam", r["boxes"][0], Closer())
    assert a["added"] and a["name"] == "Sam" and faces.without_face(lib, pid) == []
    row = lib.conn().execute("SELECT * FROM faces WHERE id=?", (a["face_id"],)).fetchone()
    assert (row["person"], row["person_source"], row["by_hand"]) == ("Sam", "user", 1)
    assert faces.read_crop(lib, a["face_id"]) == b"jpeg" and faces.match_due(lib)
    faces.remove_added(lib, a["face_id"])
    assert len(faces.photo_faces(lib, pid)) == before and faces.without_face(lib, pid) == ["Sam"] and "Sam" in _tags(lib, pid)
    assert faces.crop_store(lib).get(str(a["face_id"])) is None
    again = faces.add_face(lib, pid, "Sam", r["boxes"][0], Closer())
    assert again["added"] and again["face_id"] != a["face_id"]  # and never under the same number
    with pytest.raises(ValueError):
        faces.remove_added(lib, face_ids(lib, PHOTO)[0])  # only faces somebody added


def test_a_drawn_box_is_kept_when_the_app_sees_no_face_there(lib, monkeypatch):  # noqa: F811
    pid = _tagged(lib, monkeypatch)
    a = faces.add_face(lib, pid, "Sam", _box(SPOT), Closer(None))
    row = lib.conn().execute("SELECT * FROM faces WHERE id=?", (a["face_id"],)).fetchone()
    assert np.allclose([row[k] for k in "xywh"], SPOT) and row["embedding"] is None and faces.read_crop(lib, a["face_id"])
    faces.match_all(lib)
    faces.cluster_all(lib)
    assert "Sam" in {f["person"] for f in faces.photo_faces(lib, pid)}
    for bad in (None, {}, _box((0.5, 0.5, 0, 0)), _box((float("nan"),) * 4), _box((2, 2, 1, 1))):
        with pytest.raises(ValueError):
            faces.add_face(lib, pid, "Sam", bad, Closer(None))


def test_a_face_that_has_somebody_elses_name_stays_theirs(lib, monkeypatch):  # noqa: F811
    pid = _tagged(lib, monkeypatch)
    f = faces.photo_faces(lib, pid)[0]
    with pytest.raises(ValueError, match=f["person"]):
        faces.add_face(lib, pid, "Sam", f, Closer(None))


def test_a_face_without_a_name_is_offered_and_not_added_twice(lib, monkeypatch):  # noqa: F811
    pid = _tagged(lib, monkeypatch)
    f = faces.photo_faces(lib, pid)[0]
    lib.conn().execute("UPDATE faces SET person=NULL, person_source=NULL WHERE id=?", (f["id"],))
    lib.conn().commit()
    n = len(face_ids(lib, PHOTO))
    box = faces.look_closer(lib, pid, "Sam", Closer(None))["boxes"][0]
    a = faces.add_face(lib, pid, "Sam", box, Closer(None))
    assert not a["added"] and a["face_id"] == f["id"] and len(face_ids(lib, PHOTO)) == n


def test_boxes_follow_a_photo_turned_for_viewing(lib, monkeypatch):  # noqa: F811
    pid = _tagged(lib, monkeypatch)
    lib.conn().execute("UPDATE photos SET view_turns=1 WHERE id=?", (pid,))
    lib.conn().commit()
    shown = faces.look_closer(lib, pid, "Sam", Closer())["boxes"][0]
    assert np.allclose(list(shown.values()), faces.turn_box(SPOT, 1))
    a = faces.add_face(lib, pid, "Sam", shown, Closer(None))
    row = lib.conn().execute("SELECT * FROM faces WHERE id=?", (a["face_id"],)).fetchone()
    assert np.allclose([row[k] for k in "xywh"], SPOT) and row["turns"] == 1


@pytest.mark.parametrize("again", ["changed", "all"])
def test_looking_for_faces_again_keeps_it(lib, monkeypatch, again):  # noqa: F811
    pid = _tagged(lib, monkeypatch)
    a = faces.add_face(lib, pid, "Sam", _box(SPOT), Closer(None))
    n = len(face_ids(lib, PHOTO))
    c = lib.conn()
    c.execute("UPDATE face_scans SET quick_hash='old' WHERE photo_id=?" if again == "changed" else "DELETE FROM face_scans WHERE ?", (pid,))
    c.commit()
    run_faces(lib)
    assert len(face_ids(lib, PHOTO)) == n and a["face_id"] in face_ids(lib, PHOTO)
    assert {f["person"] for f in faces.photo_faces(lib, pid)} >= {"Alex", "Sam"}


def test_a_crop_moves_it_and_undo_moves_it_back(lib, monkeypatch):  # noqa: F811
    from familyphotos import crop

    pid = _tagged(lib, monkeypatch)
    a = faces.add_face(lib, pid, "Sam", _box(SPOT), Closer(None))
    place = lambda: [lib.conn().execute(f"SELECT {k} FROM faces WHERE id=?", (a["face_id"],)).fetchone()[0] for k in "xywh"]  # noqa: E731
    crop.apply(lib, pid, [0.5, 0.5, 1, 1])
    assert np.allclose(place(), (0.24, 0.1, 0.16, 0.2))
    crop.undo(lib, pid)
    assert np.allclose(place(), SPOT)
    crop.rotate(lib, pid, 1)
    assert np.allclose(place(), faces.turn_box(SPOT, 1))
    crop.undo(lib, pid)
    assert np.allclose(place(), SPOT)
    crop.apply(lib, pid, [0, 0, 0.4, 0.4])  # not in the picture any more
    run_faces(lib)
    assert not lib.conn().execute("SELECT COUNT(*) FROM faces WHERE by_hand=1").fetchone()[0]


def test_over_the_web(server, lib, monkeypatch):  # noqa: F811
    from familyphotos import drives
    from familyphotos import server as srv_mod

    srv_mod.open_library(drives.list_drives()[0]["volume_id"])
    pid = _tagged(lib, monkeypatch)
    monkeypatch.setattr(faces, "Engine", Closer)
    assert json.loads(call(server, f"/api/photo/{pid}")[1])["without_face"] == ["Sam"]
    r = json.loads(call(server, f"/api/faces/look?photo={pid}&name=Sam")[1])
    a = json.loads(call(server, "/api/faces/add", {"photo_id": pid, "name": "Sam", "box": r["boxes"][0]})[1])
    assert a["added"] and a["match_later"]
    assert call(server, "/api/faces/remove", {"face_id": a["face_id"]})[0] == 200
    assert call(server, "/api/faces/remove", {"face_id": a["face_id"]})[0] == 400


def _open(page, monkeypatch, engine):  # noqa: F811
    from familyphotos import server as srv_mod

    lib = srv_mod.STATE.lib  # noqa: F811
    pid = _tagged(lib, monkeypatch)
    monkeypatch.setattr(faces, "Engine", engine)
    page.evaluate("id => openFacePhoto(id)", pid)
    page.click(".vface-missing button:has-text('Find face')")
    page.wait_for_selector(".face-ask")
    return lib, pid


def _saved(page):
    page.wait_for_function("!savesOn() && !SAVES.match && !document.querySelector('.vface-missing')")


def test_the_page_asks_about_the_face_it_found(page, monkeypatch):  # noqa: F811
    lib, pid = _open(page, monkeypatch, Closer)  # noqa: F811
    assert "Is this Sam?" in page.inner_text(".face-ask")
    img, box = page.locator(".stage img").bounding_box(), page.locator(".face-maybe.on").bounding_box()
    assert box["x"] > img["x"] + img["width"] / 2
    page.keyboard.press("Enter")
    _saved(page)
    assert page.locator(".vface b", has_text="Sam").count() == 1
    page.click("#toast .toast-act")  # Undo
    page.wait_for_selector(".vface-missing")
    assert faces.without_face(lib, pid) == ["Sam"] and not page.errors


@pytest.mark.parametrize("width", [1280, 600])
def test_the_question_moves_up_for_the_bar_at_the_bottom(page, monkeypatch, width):  # noqa: F811
    _open(page, monkeypatch, Closer)
    page.set_viewport_size({"width": width, "height": 800})  # after the click: a narrow window has no "Find face"
    ask = page.locator(".viewer .face-ask")
    page.wait_for_function("!document.body.classList.contains('working')")  # nothing loads any more
    low = ask.bounding_box()
    page.evaluate(STRIP)
    page.wait_for_timeout(400)  # the bar slides in
    up, strip = ask.bounding_box(), page.locator("#workbar.on").bounding_box()
    assert up["y"] < low["y"] and up["y"] + up["height"] <= strip["y"]
    page.evaluate("() => { WORK.job = null; renderWorkbar(); }")
    assert ask.bounding_box() == low and not page.errors


def test_a_box_can_be_drawn(page, monkeypatch):  # noqa: F811
    lib, pid = _open(page, monkeypatch, lambda: Closer(None))  # noqa: F811
    assert "Draw a box" in page.inner_text(".face-ask")
    page.keyboard.press("Escape")
    assert page.locator(".face-ask").count() == 0 and page.locator(".viewer .stage img").count()  # only that closed
    page.click(".vface-missing button:has-text('Find face')")
    page.wait_for_selector(".face-pick")
    b = page.locator(".face-pick").bounding_box()
    at = lambda x, y: (b["x"] + x * b["width"], b["y"] + y * b["height"])  # noqa: E731
    page.mouse.move(*at(0.45, 0.65))
    page.mouse.down()
    page.mouse.move(*at(0.5, 0.7), steps=3)
    page.mouse.move(*at(0.55, 0.8), steps=3)
    page.mouse.up()
    page.click(".face-ask button:has-text('Save')")
    _saved(page)
    [f] = [f for f in faces.photo_faces(lib, pid) if f["person"] == "Sam"]
    assert np.allclose([f[k] for k in "xywh"], (0.45, 0.65, 0.1, 0.15), atol=0.01) and not page.errors


def test_with_several_a_click_on_the_right_one_saves_it(page, monkeypatch):  # noqa: F811
    class Two(Closer):
        def look_closer(self, img):
            out = super().look_closer(img)
            out.append(faces.Face((0.3, 0.7, 0.1, 0.12), 0.55, -out[-1].embedding, b"jpeg"))
            return out

    lib, pid = _open(page, monkeypatch, Two)  # noqa: F811
    boxes = page.locator("button.face-maybe")
    assert boxes.count() == 2 and "Click Sam's face" in page.inner_text(".face-ask")
    assert boxes.first.evaluate("b => getComputedStyle(b).backgroundColor") == "rgba(0, 0, 0, 0)"  # the face shows through
    boxes.nth(1).click()
    _saved(page)
    [f] = [f for f in faces.photo_faces(lib, pid) if f["person"] == "Sam"]
    assert abs(f["x"] - 0.3) < 0.01 and not page.errors

"""Faces in photos that lie on their side: found, shown and named like the others, also in photos checked before."""
import re

import numpy as np
import pytest
from PIL import Image

from familyphotos import crop, faces
from familyphotos.catalog import Library

from .test_app import env, lib  # noqa: F401  (fixtures)
from .test_faces import FakeEngine, _by_itself, face_ids, run_faces

PHOTO = "Pictures/2005 Lake Trip/DSC0002.jpg"
RED = (250, 20, 20)


class RedDetector:
    """Stands in for YuNet: a red block with a blue one right under it is a face the right way up. Other ways up it's hardly one."""

    def __init__(self, upright=0.95):
        self.upright, self.sizes = upright, []

    def setInputSize(self, size):
        self.sizes.append(size)

    def setScoreThreshold(self, score):
        self.least = score

    def detect(self, bgr):
        a = bgr.astype(int)
        red, blue = (a[:, :, 2] > 180) & (a[:, :, 0] < 90), (a[:, :, 0] > 180) & (a[:, :, 2] < 90)
        if not red.any():
            return 1, None
        ry, rx = np.nonzero(red)
        by, bx = np.nonzero(blue)
        up = by.mean() > ry.max() and abs(bx.mean() - rx.mean()) < 5
        score = self.upright if up else 0.4
        if score < self.least:
            return 1, None
        x, y, w, h = rx.min(), ry.min(), np.ptp(rx) + 1, np.ptp(ry) + 1
        return 1, np.array([[x, y, w, h, x + w * .3, y + h * .4, x + w * .7, y + h * .4, x + w * .5, y + h * .6,
                             x + w * .3, y + h * .8, x + w * .7, y + h * .8, score]], np.float32)


class Print:
    def alignCrop(self, bgr, row):
        return bgr

    def feature(self, img):
        return np.ones((1, 128), np.float32)


def _engine(upright=0.95):
    e = object.__new__(faces.Engine)
    e.det, e.rec = RedDetector(upright), Print()
    e.clearness = lambda *a: 2.0  # tests/test_not_a_face.py has the second look
    return e


def _photo():
    im = Image.new("RGB", (800, 600), (90, 120, 90))
    im.paste(RED, (500, 100, 600, 220))
    im.paste((20, 20, 250), (500, 220, 600, 300))
    return im


@pytest.mark.parametrize("turned", [0, 1, 2, 3])
def test_a_face_is_found_whichever_way_the_photo_lies(turned):
    e = _engine()
    photo = faces.turn_image(_photo(), turned)
    [f] = e.analyze(photo)
    assert (f.turns + turned) % 4 == 0
    # the box is where the face is in the photo as it lies there
    x, y, w, h = f.box
    W, H = photo.size
    assert photo.getpixel((int((x + w / 2) * W), int((y + h / 2) * H))) == RED
    assert np.allclose(f.box, faces.turn_box((500 / 800, 100 / 600, 100 / 800, 120 / 600), turned), atol=0.01)
    assert e.maybe_turned(photo) == (turned != 0)
    if not turned:
        first = _engine()
        first.analyze(photo)
        assert len(first.det.sizes) == 1  # a clear face: no time is spent on turning the photo
    # its small picture is the right way up: what is under the face is under it there too
    import io

    pic = Image.open(io.BytesIO(f.crop)).convert("RGB")
    r, g, b = pic.getpixel((pic.width // 2, pic.height - 6))
    assert b > 150 > r


def test_a_doubtful_face_in_a_turned_photo_isnt_taken():
    assert len(_engine(0.84).analyze(_photo())) == 1  # enough the right way up
    assert _engine(0.84).analyze(faces.turn_image(_photo(), 1)) == []
    assert _engine(0.86).analyze(faces.turn_image(_photo(), 2)) == []


class Turning(FakeEngine):
    """The old version found nothing; this one sees who is in the photo on its side."""

    def __init__(self, maybe=True):
        super().__init__()
        self.maybe, self.quick = maybe, 0

    def maybe_turned(self, img):
        self.quick += 1
        return self.maybe

    def analyze(self, img, hint=""):
        out = super().analyze(img, hint)
        for f in out:
            f.turns = 1
        return out


def _as_before(lib):
    """Checked by the version that looked one way: one photo without a face, the others with theirs."""
    run_faces(lib)
    c = lib.conn()
    c.execute("UPDATE face_scans SET turned=0")
    c.execute("DELETE FROM faces WHERE photo_id=(SELECT id FROM photos WHERE path=?)", (PHOTO,))
    c.execute("UPDATE face_scans SET turned=1 WHERE faces=0")
    c.execute("UPDATE face_scans SET faces=0, turned=0 WHERE photo_id=(SELECT id FROM photos WHERE path=?)", (PHOTO,))
    c.commit()


def test_photos_without_a_face_are_looked_at_once_more(lib):  # noqa: F811
    _as_before(lib)
    assert faces.turned_due(lib) and faces.summary(lib)["photos_to_check"] == 1
    job, eng = run_faces(lib, Turning())
    assert (job.total, job.faces, eng.quick, eng.calls) == (1, 1, 1, 1)
    assert len(face_ids(lib, PHOTO)) == 1 and not faces.turned_due(lib)
    assert run_faces(lib, Turning())[0].total == 0


def test_the_preview_is_enough_when_nothing_looks_like_a_face(lib):  # noqa: F811
    _as_before(lib)
    job, eng = run_faces(lib, Turning(maybe=False))
    assert (job.total, job.done, eng.quick, eng.calls) == (1, 1, 1, 0)  # the photo itself wasn't opened
    assert not faces.turned_due(lib)


def test_they_are_looked_at_by_themselves_when_the_drive_opens(lib, monkeypatch):  # noqa: F811
    srv_mod, started = _by_itself(monkeypatch)
    asked = []
    monkeypatch.setattr(srv_mod, "_after_photos", lambda lib: asked.append(1))
    _as_before(lib)
    lib.meta_set("faces_state", "stopped")
    srv_mod._resume_faces(lib)  # somebody pressed Stop
    assert not asked
    lib.meta_set("faces_state", "done")
    srv_mod._resume_faces(lib)
    assert asked == [1]
    run_faces(lib, Turning())
    srv_mod._resume_faces(lib)
    assert asked == [1]


def _named(lib):
    [fid] = face_ids(lib, PHOTO)
    faces.name_faces(lib, [fid], "Alex")
    return lib.conn().execute("SELECT * FROM faces WHERE id=?", (fid,)).fetchone()


def test_saving_the_turn_to_the_file_keeps_the_name_and_the_place(lib):  # noqa: F811
    run_faces(lib)
    f = _named(lib)
    pid = f["photo_id"]
    # turned for looking at: the place is given the way the photo is shown
    crop.set_view_turns(lib, pid, 1)
    shown = faces.photo_faces(lib, pid)[0]
    want = faces.turn_box((f["x"], f["y"], f["w"], f["h"]), 1)
    assert np.allclose([shown[k] for k in "xywh"], want)
    assert faces.read_crop(lib, f["id"])
    crop.rotate(lib, pid, 1)
    now = lib.conn().execute("SELECT * FROM faces WHERE id=?", (f["id"],)).fetchone()
    assert np.allclose([now[k] for k in "xywh"], want) and now["turns"] == 3
    assert (now["person"], now["person_source"]) == ("Alex", "user")
    assert np.allclose([faces.photo_faces(lib, pid)[0][k] for k in "xywh"], want)
    assert run_faces(lib)[0].total == 0  # nothing to look at again


def test_a_photo_turned_by_another_program_keeps_the_name(lib):  # noqa: F811
    run_faces(lib)
    f = _named(lib)
    lib.conn().execute("UPDATE photos SET quick_hash='turned' WHERE id=?", (f["photo_id"],))
    lib.conn().commit()

    class Elsewhere(FakeEngine):
        def analyze(self, img, hint=""):
            out = super().analyze(img, hint)
            for x in out:
                x.box = faces.turn_box(x.box, 1)
            return out

    run_faces(lib, Elsewhere())
    [new] = face_ids(lib, PHOTO)
    assert lib.conn().execute("SELECT person, person_source FROM faces WHERE id=?", (new,)).fetchone()[:] == ("Alex", "user")


def test_a_catalog_from_before_gets_the_new_columns(lib):  # noqa: F811
    run_faces(lib)
    c = lib.conn()
    old = {}
    for table, new in (("faces", "turns"), ("face_scans", "turned")):  # as the version before wrote them, comments and all
        sql = c.execute("SELECT sql FROM sqlite_master WHERE name=?", (table,)).fetchone()[0]
        old[table] = re.sub(rf",([^\n]*)\n *{new} INTEGER[^\n]*", r"\1", sql)
        assert new not in old[table].split() and old[table].count("\n") == sql.count("\n") - 1
        c.execute(f"DROP TABLE {table}")
        c.execute(old[table])
    assert "turns" not in {r[1] for r in c.execute("PRAGMA table_info(faces)")}
    c.execute("INSERT INTO faces(photo_id, x, y, w, h) SELECT id, 0, 0, 1, 1 FROM photos WHERE path=?", (PHOTO,))
    c.execute("INSERT INTO face_scans(photo_id, faces) SELECT id, 1 FROM photos WHERE path=?", (PHOTO,))
    c.commit()
    lib.close()
    again = Library(lib.drive_root, lib.lib_dir)
    assert again.conn().execute("SELECT MAX(turns) FROM faces").fetchone()[0] == 0
    assert again.conn().execute("SELECT MAX(turned) FROM face_scans").fetchone()[0] == 0
    again.close()

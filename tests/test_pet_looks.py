"""Pets: the closer looks that tell a pet from somebody's hair, photos lying on their side, and photos looked at before there were any.

A made-up finder stands in for the models: a red patch is a dog, a blue one a person."""
import numpy as np
import pytest
from PIL import Image

from familyphotos import crop, faces, pets
from familyphotos.catalog import Library
from familyphotos.pets import Engine

from .test_app import env, lib  # noqa: F401  (fixtures)
from .test_pets import CAST, LAKE, FakeEngine, paths_of, pet_id, row, run_pets

RED, BLUE = (250, 0, 0), (0, 0, 250)


class Looks(Engine):
    """`close`: how sure it is of the dog from closer up. A dog lying on its side is only seen when the photo is turned upright."""

    def __init__(self, close=0.9, person=0.0, lying=0, lying_person=0.0):
        self.close, self.person, self.lying, self.lying_person, self.sizes = close, person, lying, lying_person, []

    def gate(self, rgb):
        return 0.6

    def _see(self, rgb, floor):
        self.sizes.append(rgb.shape[:2])
        ys, xs = np.nonzero((rgb[:, :, 0] > 200) & (rgb[:, :, 1] < 60))
        if not len(xs):
            return []
        H, W = rgb.shape[:2]
        box = (xs.min() / W, ys.min() / H, (np.ptp(xs) + 1) / W, (np.ptp(ys) + 1) / H)
        upright = np.ptp(ys) > np.ptp(xs)  # the dog sits: taller than wide
        whole = max(H, W) > 500
        if self.lying and not upright:
            return [(pets.PERSON, self.lying_person, box)] if self.lying_person else []
        out = [(16, 0.6 if whole else self.close, box), (pets.PERSON, 0.0 if whole else self.person, box)]
        return [x for x in out if x[1] >= floor]

    def describe(self, crops):
        self.cut = [c.shape[:2] for c in crops]
        v = np.zeros((len(crops), 384), np.float32)
        v[:, 0] = 1
        return v


def picture(box=(200, 100, 260, 200), size=(512, 384)):
    im = Image.new("RGB", size, (90, 120, 90))
    im.paste(RED, box)
    return im


@pytest.mark.parametrize("close, person, found", [(0.9, 0.0, 1), (0.2, 0.0, 0), (0.7, 0.8, 0), (0.8, 0.5, 1)])
def test_a_closer_look_has_to_agree(close, person, found):
    e = Looks(close, person)
    im = picture()
    assert len(e.analyze(im, lambda: im)) == found


def test_a_pet_lying_on_its_side():
    e = Looks(0.95, lying=1)
    im = picture((200, 100, 300, 160))  # the dog lies on its side: wider than tall
    p, = e.analyze(im, lambda: im)
    assert p.turns == 1 and e.cut[0][0] > e.cut[0][1]  # cut out the right way up
    assert np.allclose(p.box, (200 / 512, 100 / 384, 100 / 512, 60 / 384), atol=0.01)  # its place in the photo as it is
    # somebody lying down isn't a dog because the photo was turned
    assert not Looks(lying=1, lying_person=0.95).analyze(im, lambda: im)


class Nothing(FakeEngine):
    def analyze(self, small, whole, hint=""):
        super().analyze(small, whole, hint)
        return []


def looked_long_ago(lib):  # noqa: F811
    lib.conn().execute("UPDATE pet_scans SET look=1")
    lib.conn().commit()


def test_photos_from_before_are_looked_at_again(lib):  # noqa: F811
    run_pets(lib)
    named, out, wrong = pet_id(lib, LAKE % 2), pet_id(lib, "Pictures/Misc/old print.png"), pet_id(lib, LAKE % 4)
    pets.name_pets(lib, [named], "Rex")
    pets.ignore(lib, [out])
    assert row(lib, wrong)["source"] == "auto" and not pets.wanted(lib)
    looked_long_ago(lib)
    assert pets.to_check(lib) == lib.conn().execute("SELECT COUNT(*) FROM pet_scans").fetchone()[0]
    _, eng = run_pets(lib, Nothing())
    assert set(eng.seen[:len(CAST)]) == set(CAST)  # the ones with a pet first
    # what the app only thought it saw is gone, with its tag; what somebody said stays
    assert [r[0] for r in lib.conn().execute("SELECT id FROM pets ORDER BY id")] == sorted([named, out])
    assert row(lib, named)["name"] == "Rex" and paths_of(lib, "Rex") == [LAKE % 2]
    assert pets.to_check(lib) == 0


def test_looking_again_never_doubles_a_pet(lib):  # noqa: F811
    run_pets(lib)
    pets.name_pets(lib, [pet_id(lib, LAKE % 2)], "Rex")
    run_pets(lib, redo_all=True)
    assert lib.conn().execute("SELECT COUNT(*) FROM pets").fetchone()[0] == 9
    assert pets.photo_pets(lib, row(lib, pet_id(lib, LAKE % 2))["photo_id"])[0]["name"] == "Rex"


def test_a_photo_turned_for_viewing(lib):  # noqa: F811
    """The box is kept as the file is, and follows the photo on the screen."""
    run_pets(lib)
    pid = row(lib, pet_id(lib, LAKE % 2))["photo_id"]
    before = pets.photo_pets(lib, pid)[0]
    crop.set_view_turns(lib, pid, 1)
    p = pets.photo_pets(lib, pid)[0]
    assert np.allclose([p[k] for k in "xywh"], faces.turn_box([before[k] for k in "xywh"], 1))
    # an older version kept the place as the photo was shown: the name still finds its pet
    c = lib.conn()
    pets.name_pets(lib, [p["id"]], "Rex")
    c.execute("UPDATE pets SET x=?, y=?, w=?, h=?, embedding=zeroblob(1536) WHERE id=?", (*[p[k] for k in "xywh"], p["id"]))
    looked_long_ago(lib)
    run_pets(lib)
    assert [(q["name"], q["source"]) for q in pets.photo_pets(lib, pid)] == [("Rex", "user")]


def test_an_older_catalog_gets_the_new_columns(lib):  # noqa: F811
    c = lib.conn()
    c.execute("ALTER TABLE pets DROP COLUMN turns")
    c.execute("ALTER TABLE pet_scans DROP COLUMN look")
    c.commit()
    c = Library(lib.drive_root, lib.lib_dir).conn()
    assert "turns" in {r[1] for r in c.execute("PRAGMA table_info(pets)")}
    assert "look" in {r[1] for r in c.execute("PRAGMA table_info(pet_scans)")}

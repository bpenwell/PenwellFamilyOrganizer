"""Rotating a photo from the viewer, and the Similar photos panel."""
import os
import shutil

import pytest
from PIL import Image

from familyphotos import drives
from familyphotos.catalog import Library

from .test_app import env, scan  # noqa: F401  (fixture and helper)


@pytest.fixture()
def lib(env):  # noqa: F811
    src = os.path.join(env, "Pictures", "Maine", "IMG_1001.jpg")
    with Image.open(src) as im:
        im.resize((im.width // 2, im.height // 2)).save(os.path.join(env, "Pictures", "Maine", "small.jpg"), quality=80)
        im.convert("RGB").save(os.path.join(env, "Pictures", "Maine", "art.png"))
    d = drives.list_drives()[0]
    lib = Library.create(d["root"], os.path.join(d["root"], drives.LIB_DIR), "Test", d["volume_id"], "drive")
    scan(lib)
    from familyphotos import dupes

    job = dupes.LookHasher(lib).start()
    job.thread.join(30)
    return lib


def row(lib, rel):
    return lib.conn().execute("SELECT * FROM photos WHERE path=?", (rel,)).fetchone()


def test_rotate_jpeg_is_lossless_and_can_be_undone(lib):
    from familyphotos import crop, lineage

    rel = "Pictures/Maine/IMG_1001.jpg"
    path = lib.abs_path(rel)
    original = open(path, "rb").read()
    before = row(lib, rel)
    with pytest.raises(crop.CantCrop):
        crop.rotate(lib, before["id"], 0)
    r = crop.rotate(lib, before["id"], 1)
    assert r["rotated"] and (r["width"], r["height"]) == (before["height"], before["width"])
    after = row(lib, rel)
    assert after["orientation"] == 6 and after["width"] == before["height"]
    assert after["content_key"] == before["content_key"]  # the picture data is untouched, so copies still match
    assert open(path, "rb").read() != original
    assert open(os.path.join(lib.lib_dir, *r["backup"].split("/")), "rb").read() == original
    assert any(f.startswith("undo-rotate-") for f in os.listdir(os.path.join(lib.lib_dir, "plans")))
    assert lineage.history(lib, before["id"])[-1]["reason"] == "rotate"
    assert crop.last_crop(lib, before["id"])["kind"] == "rotate"
    # turning left twice from there ends at a left turn
    crop.rotate(lib, before["id"], -2)
    assert row(lib, rel)["orientation"] == 8
    crop.undo(lib, before["id"])
    crop.undo(lib, before["id"])
    assert open(path, "rb").read() == original
    assert row(lib, rel)["orientation"] == (before["orientation"] or 1)


def test_rotate_png_turns_the_pixels(lib):
    from familyphotos import crop

    rel = "Pictures/Maine/art.png"
    b = row(lib, rel)
    crop.rotate(lib, b["id"], -1)
    with Image.open(lib.abs_path(rel)) as im:
        assert im.size == (b["height"], b["width"])


def test_similar_finds_the_resized_copy(lib):
    from familyphotos import similar

    big = row(lib, "Pictures/Maine/IMG_1001.jpg")
    small = row(lib, "Pictures/Maine/small.jpg")
    got = similar.similar(lib, big["id"], 10, generation=1)
    assert got and got[0]["id"] in (small["id"], row(lib, "Pictures/Maine/art.png")["id"])
    assert small["id"] in [x["id"] for x in got]
    assert all(x["id"] != big["id"] for x in got)
    assert 0 <= got[0]["closeness"] <= 100

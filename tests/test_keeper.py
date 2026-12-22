"""A copy only goes when the photo to keep is really on the drive (dupes.keeper_problem), and the catalog on a
drive that can be pulled out isn't memory-mapped."""
import os

import pytest

from familyphotos import archive, catalog, dupes, portable, thumbcache

from .test_app import env, lib  # noqa: F401

KEEP, COPY = "Pictures/2005 Lake Trip/DSC0001.jpg", "Pictures/Copies/DSC0001 (copy).jpg"


def _id(lib, rel):  # noqa: F811
    return lib.conn().execute("SELECT id FROM photos WHERE path=?", (rel,)).fetchone()[0]


@pytest.mark.parametrize("how", ["delete", "archive", "job", "tier"])
def test_the_last_copy_stays_when_the_kept_one_was_tidied_away(lib, env, how):  # noqa: F811
    keep, copy = _id(lib, KEEP), _id(lib, COPY)
    os.remove(os.path.join(env, KEEP))  # someone cleared it out in File Explorer; no scan since
    if how == "delete":
        r = dupes.delete_files(lib, [copy], keep_id=keep)
    elif how == "archive":
        r = archive.archive_files(lib, [copy], keep_id=keep)
    elif how == "tier":
        r = dupes.delete_tier(lib, "exact")
        assert r["moved"] == 0
    else:
        d = dupes.Deleter(lib, [([copy], keep)]).start()
        d.thread.join(30)
        assert d.ctl.state == "done"
        r = d.status()
        assert r["deleted"] == 0
    assert os.path.isfile(os.path.join(env, COPY))
    assert "isn't on the drive any more" in r["errors"][0]["error"]
    row = lib.conn().execute("SELECT status FROM photos WHERE id=?", (copy,)).fetchone()
    assert row["status"] == "ok"


def test_a_kept_photo_swapped_or_emptied_since_the_scan_is_not_trusted(lib, env):  # noqa: F811
    keep, copy = _id(lib, KEEP), _id(lib, COPY)
    for data in (b"", b"something else"):
        with open(os.path.join(env, KEEP), "wb") as f:
            f.write(data)
        r = dupes.delete_files(lib, [copy], keep_id=keep)
        assert r["deleted"] == 0 and "changed" in r["errors"][0]["error"]
    assert os.path.isfile(os.path.join(env, COPY))


def test_a_new_date_or_tag_in_the_kept_file_is_fine(lib, env):  # noqa: F811
    import piexif

    keep, copy = _id(lib, KEEP), _id(lib, COPY)
    p = os.path.join(env, KEEP)
    ex = piexif.load(p)
    ex["0th"][piexif.ImageIFD.ImageDescription] = b"written by another program " * 5
    piexif.insert(piexif.dump(ex), p)
    assert os.path.getsize(p) != lib.conn().execute("SELECT size FROM photos WHERE id=?", (keep,)).fetchone()[0]
    assert dupes.delete_files(lib, [copy], keep_id=keep)["deleted"] == 1


def test_a_photo_cropped_in_the_app_is_still_a_keeper(lib, env):  # noqa: F811
    from familyphotos import crop

    keep, copy = _id(lib, KEEP), _id(lib, COPY)
    crop.apply(lib, keep, [0, 0, 0.5, 0.5])
    assert dupes.keeper_problem(lib, keep, COPY) is None
    assert archive.archive_files(lib, [copy], keep_id=keep)["archived"] == 1


def test_two_entries_for_one_file_are_not_copies(lib, env):  # noqa: F811
    keep, copy = _id(lib, KEEP), _id(lib, COPY)
    os.remove(os.path.join(env, COPY))
    try:
        os.link(os.path.join(env, KEEP), os.path.join(env, COPY))
    except OSError:
        pytest.skip("no links on this disk")
    r = dupes.delete_files(lib, [copy], keep_id=keep)
    assert r["deleted"] == 0 and "same file" in r["errors"][0]["error"]
    assert os.path.isfile(os.path.join(env, KEEP))


def test_reads_are_mapped_only_on_the_computers_own_drive(lib, monkeypatch):  # noqa: F811
    def of(where):
        fresh = catalog.Library(lib.drive_root, lib.lib_dir)
        with monkeypatch.context() as m:
            m.setattr(catalog, "mapped_reads", lambda p: where)
            m.setattr(thumbcache, "mapped_reads", lambda p: where)
            store = thumbcache.TileStore(os.path.join(lib.lib_dir, "t.sqlite"))
            got = [x.execute("PRAGMA mmap_size").fetchone()[0] for x in (fresh.conn(), store.conn())]
            store.close_thread()
            fresh.close()
        return got
    assert of(0) == [0, 0]
    assert all(n > 0 for n in of(catalog.MAPPED_READS))
    # a drive Windows calls "fixed" can still be a USB disk: only the system drive counts
    monkeypatch.setattr(catalog.sys, "platform", "win32")
    monkeypatch.setattr(catalog.os.path, "splitdrive", lambda p: (p[:2], p[2:]))
    monkeypatch.setattr(catalog.os.path, "abspath", lambda p: p)
    monkeypatch.setattr(portable, "is_system_drive", lambda r: r == "C:\\")
    assert catalog.mapped_reads("C:\\x\\catalog.sqlite") == catalog.MAPPED_READS
    assert catalog.mapped_reads("E:\\_PhotoLibrary\\catalog.sqlite") == 0

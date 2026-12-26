"""Import › AirDrop on a Mac: which files in Downloads came from an iPhone, and bringing them onto the drive."""
import os
import subprocess
import time

import pytest

from familyphotos import airdrop, drives, licensing, phones, platforms
from familyphotos.catalog import Library

from .sample_drive import _img
from .test_app import env, scan  # noqa: F401
from .test_phones import _mov

MAC = platforms.system() == platforms.MAC


def _mark(program, ago=0):
    return f"0081;{int(time.time() - ago):08x};{program};0B1C2D3E-0000-0000-0000-000000000000"


@pytest.fixture()
def downloads(tmp_path, monkeypatch):
    """A Downloads folder, and `mark(path, program)` to do what macOS does with a file it saves there."""
    d = tmp_path / "Downloads"
    d.mkdir()
    marks = {}
    monkeypatch.setenv("FAMILYPHOTOS_DOWNLOADS", str(d))
    monkeypatch.setattr(airdrop, "SETTLE", 0.0)
    if not MAC:
        monkeypatch.setattr(airdrop, "offered", lambda: True)
        monkeypatch.setattr(platforms, "file_mark", lambda path, name: marks.get(os.path.abspath(path), ""))

    def mark(path, program="sharingd", ago=0):
        if MAC:
            subprocess.run(["xattr", "-w", airdrop.MARK, _mark(program, ago), str(path)], check=True)
        else:
            marks[os.path.abspath(path)] = _mark(program, ago)

    return d, mark


def _photo(d, name, color, day=1):
    p = os.path.join(str(d), *name.split("/"))
    _img(p, color, exif_date=f"2024:05:{day:02} 10:00:00", make="Apple", model="iPhone 15")
    return p


def test_only_what_came_with_airdrop_counts(downloads):
    d, mark = downloads
    mark(_photo(d, "IMG_1.jpg", (10, 90, 200)))
    mark(_photo(d, "old.jpg", (10, 90, 20)), ago=3 * 86400)
    mark(_photo(d, "from the web.jpg", (90, 90, 20)), "Safari")
    _photo(d, "there before.jpg", (90, 10, 20))
    (d / "bill.pdf").write_bytes(b"%PDF")
    mark(d / "bill.pdf")
    # an edited photo comes in a folder of its own, with the note of the edit
    mark(_photo(d, "IMG_2/IMG_2.jpg", (200, 90, 20)))
    (d / "IMG_2" / "IMG_2.AAE").write_text("<plist/>")
    mark(d / "IMG_2")
    _photo(d, "Unpacked/web.jpg", (1, 90, 90))
    mark(d / "Unpacked", "Google Chrome")
    src = airdrop.AirDropSource(since=time.time() + 60)
    assert [i.name for i in src.list_items()] == ["IMG_1.jpg", "IMG_2.AAE", "IMG_2.jpg"]
    assert src.waiting()["count"] == 2
    # without any mark: only what came in after the page was opened
    assert "there before.jpg" in [i.name for i in airdrop.AirDropSource(since=time.time() - 60).list_items()]


def test_a_photo_that_is_still_arriving_waits(downloads, monkeypatch):
    d, mark = downloads
    monkeypatch.setattr(airdrop, "SETTLE", 60.0)
    mark(_photo(d, "IMG_1.jpg", (10, 90, 200)))
    got = airdrop.AirDropSource().waiting()
    assert got["count"] == 0 and got["arriving"] == 1


def test_a_clock_a_moment_behind_the_drive_still_waits(downloads, monkeypatch):
    """Windows' clock goes in steps of 15 ms, so a file just written can look as if it's from a moment ahead."""
    d, mark = downloads
    f = _photo(d, "IMG_1.jpg", (10, 90, 200))
    mark(f)
    st = os.stat(f)
    now = max(st.st_ctime, st.st_mtime) - 0.015
    monkeypatch.setattr(airdrop.time, "time", lambda: now)
    got = airdrop.AirDropSource().waiting()
    assert got["count"] == 0 and got["arriving"] == 1


def test_a_mac_that_says_no_is_told_in_plain_words(downloads, monkeypatch):
    def no(_):
        raise PermissionError(1, "Operation not permitted")

    monkeypatch.setattr(airdrop.os, "scandir", no)
    with pytest.raises(phones.CantImport, match="Downloads folder"):
        airdrop.AirDropSource().list_items()


def test_marks():
    assert airdrop.read_mark("0081;65f00000;sharingd;ABC") == ("sharingd", float(0x65F00000))
    assert airdrop.read_mark("0081;zz;sharingd;ABC") == ("sharingd", None)
    assert airdrop.read_mark("") == ("", None) == airdrop.read_mark("junk")


@pytest.mark.skipif(not MAC, reason="macOS keeps these notes")
def test_the_mark_is_read_from_a_real_mac(tmp_path):
    f = tmp_path / "IMG 1 ü.jpg"
    f.write_bytes(b"x")
    assert platforms.file_mark(str(f), airdrop.MARK) == ""
    subprocess.run(["xattr", "-w", airdrop.MARK, _mark("sharingd"), str(f)], check=True)
    assert airdrop.read_mark(platforms.file_mark(str(f), airdrop.MARK))[0] == "sharingd"
    assert platforms.mac_name()


def test_import_leaves_downloads_as_it_was(env, downloads):  # noqa: F811
    d, mark = downloads
    dr = next(x for x in drives.list_drives() if x["root"] == os.path.abspath(env))
    lib = Library.create(env, os.path.join(env, drives.LIB_DIR), "Test", dr["volume_id"], "drive")
    scan(lib)
    mark(_photo(d, "IMG_1.jpg", (10, 90, 200)))
    mark(_photo(d, "IMG_2/IMG_2.jpg", (200, 90, 20), 2))
    _mov(str(d / "IMG_2" / "IMG_2.MOV"))
    mark(d / "IMG_2")
    before = {p: p.read_bytes() for p in d.rglob("*") if p.is_file()}
    src = airdrop.AirDropSource()

    def bring():
        items = src.list_items()
        phones.classify(lib, src.device_key, items, src.fingerprint)
        new = [i for i in items if i.status == "new"]
        if new:
            imp = phones.Importer(lib, src, new, "From phones", "AirDrop").start()
            imp.thread.join(60)
            assert imp.status()["state"] == "done" and not imp.status()["errors"]
        return len(new)

    assert bring() == 3
    got = os.path.join(env, "From phones", "AirDrop", "2024-05")
    assert sorted(os.listdir(got)) == ["IMG_1.jpg", "IMG_2.MOV", "IMG_2.jpg"]
    assert {p: p.read_bytes() for p in d.rglob("*") if p.is_file()} == before
    assert bring() == 0  # the same photos aren't brought over twice


def test_a_photo_moved_out_of_downloads_is_named_in_its_own_words(downloads, tmp_path):
    from familyphotos import jobs

    d, mark = downloads
    p = _photo(d, "IMG_1.jpg", (10, 90, 200))
    mark(p)
    src = airdrop.AirDropSource()
    items = src.list_items()
    os.remove(p)
    (_, staged, error), = src.fetch(items, str(tmp_path), jobs.Job("t", "t"))
    assert staged is None and "Downloads" in error and "card" not in error


def test_looking_is_free():
    assert "/api/phones/airdrop" in licensing.FREE_POSTS and "/api/phones/import" not in licensing.FREE_POSTS

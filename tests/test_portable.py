"""Hand-Down Drive run from the photo drive itself: the drive opens by itself, the app can be put on the drive,
and a drive that comes back under another letter is picked up again."""
import json
import os
import shutil

import pytest

from familyphotos import __version__, drives, portable
from familyphotos.catalog import Library

from .test_app import call, env, scan  # noqa: F401  (fixture and helpers)
from .test_manage import _start, _stop


@pytest.fixture()
def lib(env):  # noqa: F811
    d = drives.list_drives()[0]
    lib = Library.create(d["root"], os.path.join(d["root"], drives.LIB_DIR), "Test", d["volume_id"], "drive")
    scan(lib)
    return lib


@pytest.fixture()
def exe_here(tmp_path, monkeypatch):
    """A stand-in for HandDownDrive.exe running from this computer (outside the photo drive)."""
    exe = tmp_path / "computer" / "HandDownDrive.exe"
    exe.parent.mkdir()
    exe.write_bytes(b"MZ" + os.urandom(300_000))
    monkeypatch.setenv("FAMILYPHOTOS_EXE", str(exe))
    monkeypatch.setenv("FAMILYPHOTOS_NO_UPDATE_CHECK", "1")
    return str(exe)


def test_home_drive_is_the_drive_the_exe_runs_from(lib, monkeypatch):
    monkeypatch.setenv("SystemDrive", "Z:")  # on Windows the test drive is a folder on C:
    d = drives.list_drives()[0]
    monkeypatch.setenv("FAMILYPHOTOS_EXE", os.path.join(d["root"], "HandDownDrive.exe"))
    assert portable.home_drive()["volume_id"] == d["volume_id"]
    assert portable.home_volume_id() == d["volume_id"]
    assert portable.runs_from_removable()


def test_no_home_drive_from_source_or_elsewhere(lib, exe_here, monkeypatch):
    assert portable.home_volume_id() is None  # the exe isn't on any listed drive
    monkeypatch.delenv("FAMILYPHOTOS_EXE")
    assert portable.home_drive() is None and not portable.runs_from_removable()


def test_app_opens_the_library_on_its_own_drive(lib, monkeypatch):
    from familyphotos import server as srv_mod

    d = drives.list_drives()[0]
    monkeypatch.setenv("FAMILYPHOTOS_EXE", os.path.join(d["root"], "HandDownDrive.exe"))
    monkeypatch.setenv("FAMILYPHOTOS_NO_UPDATE_CHECK", "1")
    srv_mod.STATE.__init__()
    assert srv_mod.open_home_drive() == d["volume_id"]
    srv, url = _start(srv_mod)
    try:
        st, body, _ = call(url, "/api/status")
        assert json.loads(body)["library"]["name"] == "Test"
        st, body, _ = call(url, "/api/drives")
        assert json.loads(body)["home_volume_id"] == d["volume_id"]
        # the copy on the drive notes its version there, so a computer's copy can tell it's out of date
        assert json.loads(open(os.path.join(lib.lib_dir, portable.INFO)).read())["version"] == __version__
        st, body, _ = call(url, "/api/portable")
        p = json.loads(body)
        assert p["here"] and p["up_to_date"] and not p["can_copy"]
    finally:
        _stop(srv_mod, srv)


def test_put_the_app_on_the_drive(lib, exe_here):
    from familyphotos import server as srv_mod

    d = drives.list_drives()[0]
    srv_mod.STATE.__init__()
    srv_mod.open_library(d["volume_id"])
    srv, url = _start(srv_mod)
    try:
        st, body, _ = call(url, "/api/portable")
        p = json.loads(body)
        assert p["can_copy"] and not p["on_drive"] and not p["here"]
        st, body, _ = call(url, "/api/portable/copy", {})
        assert st == 200, body
        r = json.loads(body)
        dest = os.path.join(d["root"], "HandDownDrive.exe")
        assert r["copied"] and os.path.samefile(r["path"], dest)
        assert open(dest, "rb").read() == open(exe_here, "rb").read()
        assert not os.path.exists(dest + ".download")
        assert r["status"]["on_drive"] and r["status"]["up_to_date"]
        # an older copy on the drive is offered an update
        with open(os.path.join(lib.lib_dir, portable.INFO), "w") as f:
            json.dump({"version": "0.1.0"}, f)
        p = json.loads(call(url, "/api/portable")[1])
        assert p["on_drive"] and p["drive_version"] == "0.1.0" and not p["up_to_date"]
    finally:
        _stop(srv_mod, srv)


def test_copy_is_locked_in_the_free_viewer():
    from familyphotos import licensing

    assert "/api/portable/copy" not in licensing.FREE_POSTS


def test_drive_back_under_another_letter_is_opened_again(lib, env, tmp_path, monkeypatch):  # noqa: F811
    from familyphotos import server as srv_mod

    d = drives.list_drives()[0]
    srv_mod.STATE.__init__()
    srv_mod.open_library(d["volume_id"])
    srv, url = _start(srv_mod)
    try:
        lib_id = srv_mod.STATE.lib.info["id"]
        # unplugged: a clear message instead of file errors. (Windows can't move a folder with the catalog open,
        # so the drive comes back as a copy at another place and the old place stops looking like our library.)
        moved = str(tmp_path / "other-letter")
        # the preview cache's side files come and go as the app's threads open and close it, and Windows doesn't let anyone read
        # the catalog's -shm while one of them holds a lock in it (SQLite makes a new one from the -wal)
        shutil.copytree(env, moved, ignore=shutil.ignore_patterns("tiles.sqlite-*", "*.sqlite-shm"))
        marker = os.path.join(env, drives.LIB_DIR, drives.MARKER)
        os.replace(marker, marker + ".gone")
        st, body, _ = call(url, "/api/manage")
        assert st == 409 and "isn't connected" in json.loads(body)["error"]
        st, body, _ = call(url, "/api/status")
        assert json.loads(body)["drive_gone"] is True
        # plugged back in at another place: found again by the library's id
        monkeypatch.setenv("FAMILYPHOTOS_ROOTS", moved)
        st, body, _ = call(url, "/api/manage")
        assert st == 200, body
        assert srv_mod.STATE.lib.drive_root == os.path.abspath(moved)
        assert srv_mod.STATE.lib.info["id"] == lib_id
        assert json.loads(call(url, "/api/status")[1])["drive_gone"] is False
    finally:
        _stop(srv_mod, srv)


def test_another_drive_with_the_same_letter_is_not_taken_for_ours(lib, env, tmp_path):  # noqa: F811
    from familyphotos import server as srv_mod

    srv_mod.STATE.__init__()
    srv_mod.open_library(drives.list_drives()[0]["volume_id"])
    own = srv_mod.STATE.lib
    assert not srv_mod.drive_gone(own)
    marker = os.path.join(own.lib_dir, drives.MARKER)
    info = json.loads(open(marker).read())
    info["id"] = "someone-else"
    with open(marker, "w") as f:
        json.dump(info, f)
    assert srv_mod.drive_gone(own)


def test_preload_imports_the_app():
    assert portable.preload() > 20

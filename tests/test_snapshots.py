"""Spare copies of the catalog (snapshots.py): made daily, checked, never holding up a save, wiped on both sides when a
photo is hidden, left behind by a handed-down copy, and used when the library's file is damaged."""
import glob
import json
import os
import re
import shutil
import sqlite3

import pytest

from familyphotos import clone, diag, drives, jobs, licensing, snapshots, vault
from familyphotos.catalog import Library

from .test_app import call, env, lib, scan  # noqa: F401
from .test_manage import _start, _stop


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    monkeypatch.setattr(jobs, "share_for", lambda n: 1.0)
    snapshots.SUSPECT.clear()


def _job():
    return jobs.Job("snapshot", "test")


def _on_drive(lib):  # noqa: F811
    return snapshots._in(snapshots.drive_dir(lib.lib_dir))


def _on_pc(lib):  # noqa: F811
    return snapshots._in(snapshots.pc_dir(lib.info["id"]))


def _names(path):
    c = sqlite3.connect(path)
    try:
        return {r[0] for r in c.execute("SELECT name FROM people")}
    finally:
        c.close()


def _take(lib, monkeypatch, day):  # noqa: F811
    monkeypatch.setattr(snapshots.time, "strftime", lambda f, *a: f.replace("%Y%m%d-%H%M%S", f"202601{day:02d}-120000"))
    try:
        return snapshots.take(lib, _job())
    finally:
        monkeypatch.undo()
        monkeypatch.setattr(jobs, "share_for", lambda n: 1.0)
        monkeypatch.setenv("FAMILYPHOTOS_ROOTS", lib.drive_root)
        monkeypatch.setenv("FAMILYPHOTOS_DATA", os.environ["SNAP_DATA"])


@pytest.fixture()
def data(env, monkeypatch):  # noqa: F811
    os.environ["SNAP_DATA"] = os.environ["FAMILYPHOTOS_DATA"]
    yield
    os.environ.pop("SNAP_DATA", None)


def test_keeps_three_on_the_drive_and_the_newest_here(lib, data, monkeypatch):  # noqa: F811
    for day in range(1, 6):
        lib.set_person(f"Person{day}", None, "")
        assert _take(lib, monkeypatch, day)
    assert [re.search(r"202601(\d\d)", p).group(1) for p in _on_drive(lib)] == ["05", "04", "03"]
    assert len(_on_pc(lib)) == 1 and "20260105" in _on_pc(lib)[0]
    assert "Person5" in _names(_on_pc(lib)[0]) and "Person5" not in _names(_on_drive(lib)[1])
    # nothing new: no copy, and none pushed out
    assert _take(lib, monkeypatch, 6) is None
    assert len(_on_drive(lib)) == 3 and "20260105" in _on_drive(lib)[0]
    left = os.listdir(snapshots.drive_dir(lib.lib_dir)) + os.listdir(snapshots.pc_dir(lib.info["id"]))
    assert not [n for n in left if n.endswith((".part", "-wal", "-shm", "-journal"))]


def test_about_daily_and_only_after_a_change(lib):  # noqa: F811
    import time

    assert snapshots.due(lib)
    assert snapshots.take(lib, _job())
    assert not snapshots.due(lib)
    assert not snapshots.due(lib, time.time() + 2 * 86400)  # nothing was saved since
    lib.set_person("Robin", None, "")
    assert not snapshots.due(lib) and snapshots.due(lib, time.time() + 2 * 86400)


def test_a_save_goes_through_while_a_copy_is_made(lib, monkeypatch):  # noqa: F811
    monkeypatch.setattr(snapshots, "PAGES", 1)
    job, saved = _job(), []

    def check():
        if len(saved) < 20:  # in the middle of the copy, from another connection that won't wait
            c = sqlite3.connect(lib.db_path, timeout=0)
            c.execute("INSERT INTO people(name) VALUES (?)", (f"P{len(saved)}",))
            c.commit()
            c.close()
            saved.append(1)

    job.check = check
    made = snapshots.take(lib, job)
    assert len(saved) == 20 and made  # one steady view: saving didn't make it start over
    assert not snapshots._damage(made)


def test_pause_lets_go_and_stop_leaves_nothing(lib):  # noqa: F811
    job = _job()
    job.pause()
    with pytest.raises(snapshots.Again):
        snapshots.take(lib, job)
    job = _job()
    job.halt()
    with pytest.raises(jobs.Stopped):
        snapshots.take(lib, job)
    assert not [n for n in os.listdir(snapshots.drive_dir(lib.lib_dir)) if n.startswith("catalog")]
    assert not os.listdir(snapshots.pc_dir(lib.info["id"]))


def test_keeper_makes_a_copy_and_waits_while_busy(lib):  # noqa: F811
    busy = [True]
    k = snapshots.Keeper(lib, busy=lambda: busy[0])
    k.run_once()
    assert not _on_drive(lib)
    busy[0] = False
    k.run_once()
    assert len(_on_drive(lib)) == 1
    assert jobs.get("snapshot").state == "done"


def _all_bytes(*roots):
    out = b""
    for root in roots:
        for d, _, files in os.walk(root):
            for f in files:
                with open(os.path.join(d, f), "rb") as fh:
                    out += fh.read()
    return out


def test_hiding_wipes_every_copy_and_seals_a_damaged_file_set_aside(lib, tmp_path):  # noqa: F811
    assert snapshots.take(lib, _job())
    aside = lib.db_path + ".damaged-20260101-120000"
    with open(aside, "wb") as f:
        f.write(open(_on_drive(lib)[0], "rb").read())
    old_pc = open(_on_pc(lib)[0], "rb").read()
    pid = lib.conn().execute("SELECT id FROM photos WHERE path='Pictures/2005 Lake Trip/DSC0002.jpg'").fetchone()[0]
    key, _ = vault.set_up(lib, "blue canoe summer")
    vault.hide_one(lib, key, pid)
    assert not _on_drive(lib) and not _on_pc(lib) and not os.path.exists(aside)
    sealed = os.path.join(vault.vault_dir(lib), "kept", os.path.basename(aside))
    assert b"DSC0002.jpg" in vault.read_sealed(key, sealed, "kept/" + os.path.basename(aside))  # kept, not readable
    assert vault.entry_count(lib) == 1
    assert b"DSC0002.jpg" not in _all_bytes(vault.vault_dir(lib), snapshots.drive_dir(lib.lib_dir),
                                            snapshots.pc_dir(lib.info["id"]))
    # a computer that was elsewhere during the hide still has its copy: never offered, and wiped at the next opening
    stale = os.path.join(snapshots.pc_dir(lib.info["id"]), "catalog-20260101-120000.sqlite")
    with open(stale, "wb") as f:
        f.write(old_pc)
    assert snapshots.copies(lib.lib_dir) == []
    snapshots.tidy(lib)
    assert not os.path.exists(stale)
    # a fresh one is made right after, without the photo
    assert snapshots.due(lib) and snapshots.take(lib, _job())
    assert b"DSC0002.jpg" not in open(_on_drive(lib)[0], "rb").read()
    snapshots.tidy(lib)
    assert _on_drive(lib) and _on_pc(lib) and len(snapshots.copies(lib.lib_dir)) == 1


def test_a_copy_being_made_during_a_hide_is_thrown_away(lib, monkeypatch):  # noqa: F811
    key, _ = vault.set_up(lib, "blue canoe summer")
    pid = lib.conn().execute("SELECT id FROM photos WHERE path='Pictures/2005 Lake Trip/DSC0002.jpg'").fetchone()[0]
    sha = snapshots._sha

    def hide_now(path):
        other = Library(lib.drive_root, lib.lib_dir)
        vault.hide_one(other, key, pid)
        other.close()
        with open(path, "ab"):
            pass
        return "x"

    real = snapshots._wipe_in
    monkeypatch.setattr(snapshots, "_wipe_in", lambda f, keep=None: None)  # as on Windows: it can't be wiped while in use
    monkeypatch.setattr(snapshots, "_sha", hide_now)
    with pytest.raises((snapshots.Again, OSError)):
        snapshots.take(lib, _job())
    monkeypatch.setattr(snapshots, "_wipe_in", real)
    monkeypatch.setattr(snapshots, "_sha", sha)
    assert not _on_drive(lib) and not _on_pc(lib)


def test_a_handed_down_copy_leaves_them_behind(lib, env, tmp_path, monkeypatch):  # noqa: F811
    assert snapshots.take(lib, _job())
    open(lib.db_path + ".damaged-20260101-120000", "wb").write(b"x")
    gift = tmp_path / "gift"
    gift.mkdir()
    monkeypatch.setenv("FAMILYPHOTOS_ROOTS", os.pathsep.join([env, str(gift)]))
    t = next(x for x in clone.targets(lib) if x["root"] == str(gift))
    c = clone.Cloner(lib, t).start()
    c.thread.join(60)
    assert c.ctl.state == "done", c.result
    got = os.listdir(gift / drives.LIB_DIR)
    assert "snapshots" not in got and not [n for n in got if "damaged" in n]
    gifted = Library(str(gift), str(gift / drives.LIB_DIR))
    assert gifted.describe()["handed_down"]
    assert snapshots.take(gifted, _job())  # and it makes its own (its file isn't in the same mode)
    gifted.close()


# ---- a damaged library
def test_nothing_keeps_the_librarys_file_open(lib):  # noqa: F811
    """On Windows an open file can't be set aside, and keeps the drive from being ejected."""
    import gc
    import threading

    lib.close()
    if os.path.isdir("/proc/self/fd"):  # the scan has let go too
        assert not [p for p in map(os.path.realpath, glob.glob("/proc/self/fd/*")) if p.startswith(lib.db_path)]
    # and a thread that ends without closing doesn't hold it for good
    t = threading.Thread(target=lambda: lib.conn().execute("SELECT 1"))
    t.start()
    ident = t.ident
    t.join()
    gc.collect()
    assert not [r for r in diag._conns.values() if r["tid"] == ident and r["ref"]() is not None]


def _hurt(lib, how="all"):  # noqa: F811
    lib.conn().execute("PRAGMA wal_checkpoint(TRUNCATE)")
    lib.close()
    size = os.path.getsize(lib.db_path)
    with open(lib.db_path, "r+b") as f:
        if how == "cut":
            f.truncate(size // 3)
        elif how == "gone":
            f.truncate(0)
        else:
            f.write(b"\x99" * 60_000)


@pytest.fixture()
def web(lib):  # noqa: F811
    from familyphotos import server as srv_mod

    srv_mod.STATE.__init__()
    srv, url = _start(srv_mod)
    try:
        yield srv_mod, url
    finally:
        srv_mod.close_library()
        _stop(srv_mod, srv)


def _post(url, path, body):
    st, b, _ = call(url, path, body)
    return st, json.loads(b)


@pytest.mark.parametrize("how", ["all", "cut", "gone"])
def test_use_a_copy(lib, web, how, monkeypatch):  # noqa: F811
    srv_mod, url = web
    lib.set_person("Robin", "1990-01-02", "")
    assert snapshots.take(lib, _job())
    vid = drives.list_drives()[0]["volume_id"]
    assert _post(url, "/api/library/repair", {"volume_id": vid, "confirm": True})[0] == 409  # nothing wrong with it
    _hurt(lib, how)
    monkeypatch.setenv("KINSHELF_LICENCE_OVERRIDE", "off")  # with or without a key
    st, r = _post(url, "/api/open", {"volume_id": vid})
    assert st == 200 and r["damaged"] and not r["can_open"] and len(r["copies"]) == 1
    assert srv_mod.STATE.lib is None
    before = open(lib.db_path, "rb").read()
    assert _post(url, "/api/library/repair", {"volume_id": vid, "copy": "drive:../x", "confirm": True})[0] == 409
    assert _post(url, "/api/library/repair", {"volume_id": vid, "copy": r["copies"][0]["id"]})[0] == 400
    st, r = _post(url, "/api/library/repair", {"volume_id": vid, "copy": r["copies"][0]["id"], "confirm": True})
    assert st == 200 and r["opened"], r
    aside = snapshots.aside_files(lib.lib_dir)
    aside = [p for p in aside if not p.endswith(("-shm", "-wal"))]
    assert len(aside) == 1 and open(aside[0], "rb").read() == before  # set aside, untouched
    assert _names(lib.db_path) >= {"Robin"}
    assert len(_on_drive(lib)) == 1  # the copy stays


def _misread(monkeypatch, tmp_path, db, times):
    """The next `times` connections to the library's file read something else."""
    wrong, real, left = str(tmp_path / "wrong.sqlite"), sqlite3.connect, [times]
    with open(wrong, "wb") as f:
        f.write(b"\x99" * 60_000)

    def connect(path, *a, **k):
        if path == db and left[0]:
            left[0] -= 1
            path = wrong
        return real(path, *a, **k)

    monkeypatch.setattr(sqlite3, "connect", connect)
    return left


def test_one_wrong_read_does_not_stop_a_hide_or_call_the_library_damaged(lib, web, monkeypatch, tmp_path):  # noqa: F811
    srv_mod, url = web
    vid = drives.list_drives()[0]["volume_id"]
    left = _misread(monkeypatch, tmp_path, lib.db_path, 1)
    st, r = _post(url, "/api/open", {"volume_id": vid})
    assert st == 200 and r["opened"] and not left[0]
    pid = lib.conn().execute("SELECT id FROM photos WHERE path='Pictures/2005 Lake Trip/DSC0002.jpg'").fetchone()[0]
    key = vault.set_up(lib, "correct horse")[0]
    job = vault.VaultJob(lib, key, [pid], "hide")
    left = _misread(monkeypatch, tmp_path, lib.db_path, 2)
    job._run()
    assert job.result["done"] == 1 and not job.result["errors"] and not left[0]
    assert lib.lib_dir not in snapshots.SUSPECT
    assert "opened when tried again" in diag.errors()[-1]["message"]  # kept for Report a problem


def test_the_copy_on_this_computer_is_enough(lib, web):  # noqa: F811
    _, url = web
    lib.set_person("Robin", None, "")
    assert snapshots.take(lib, _job())
    os.remove(_on_drive(lib)[0])
    _hurt(lib)
    vid = drives.list_drives()[0]["volume_id"]
    r = _post(url, "/api/open", {"volume_id": vid})[1]
    assert [c["where"] for c in r["copies"]] == ["computer"]
    assert _post(url, "/api/library/repair", {"volume_id": vid, "copy": r["copies"][0]["id"], "confirm": True})[1]["opened"]
    assert "Robin" in _names(lib.db_path)


def test_scan_again_brings_back_photos_and_stories(lib, web):  # noqa: F811
    srv_mod, url = web
    before = lib.stats()["photos"]
    lib.save_story("photo", "Pictures/Maine/IMG_1001.jpg", "We ate blueberries.")
    assert snapshots.take(lib, _job())
    _hurt(lib)
    vid = drives.list_drives()[0]["volume_id"]
    assert _post(url, "/api/open", {"volume_id": vid})[1]["damaged"]
    st, r = _post(url, "/api/library/repair", {"volume_id": vid, "confirm": True})
    assert st == 200 and r["scanning"], r
    srv_mod.STATE.scan._thread.join(60)
    fresh = Library(lib.drive_root, lib.lib_dir)
    assert fresh.stats()["photos"] == before and fresh.info["id"] == lib.info["id"]
    assert [s["body"] for s in fresh.stories()] == ["We ate blueberries."]
    fresh.close()
    aside = [os.path.basename(p) for p in snapshots.aside_files(lib.lib_dir) if not p.endswith(("-shm", "-wal"))]
    assert len(aside) == 2 and any(".damaged-" in a for a in aside) and any(".kept-" in a for a in aside)


def test_damage_found_later_is_offered_and_never_pushes_out_a_good_copy(lib, web, monkeypatch):  # noqa: F811
    _, url = web
    assert snapshots.take(lib, _job())
    lib.set_person("Robin", None, "")
    monkeypatch.setattr(snapshots, "_damage", lambda p, job=None: "row 1 missing from index")
    assert snapshots.take(lib, _job()) is None
    assert len(_on_drive(lib)) == 1 and lib.lib_dir in snapshots.SUSPECT
    vid = drives.list_drives()[0]["volume_id"]
    r = _post(url, "/api/open", {"volume_id": vid})[1]
    assert r["damaged"] and r["can_open"]
    assert _post(url, "/api/open", {"volume_id": vid, "anyway": True})[1]["opened"]
    assert json.loads(call(url, "/api/status")[1])["damaged"]


# ---- first photos, names, support, links, headers
def test_an_empty_library_looks_by_itself_once_photos_are_there(tmp_path, monkeypatch):
    from familyphotos import server as srv_mod

    from .sample_drive import build

    root = tmp_path / "HANDDOWN"
    root.mkdir()
    (root / "readme.txt").write_text("welcome")
    monkeypatch.setenv("FAMILYPHOTOS_ROOTS", str(root))
    monkeypatch.setenv("FAMILYPHOTOS_DATA", str(tmp_path / "appdata"))
    vid = drives.list_drives()[0]["volume_id"]
    srv_mod.STATE.__init__()
    srv_mod.start_scan({"volume_id": vid})
    srv_mod.STATE.scan._thread.join(30)
    assert srv_mod.STATE.lib.info["name"] == "Family Photos"  # not the label
    r = srv_mod.open_library(vid)
    assert r["opened"] and "scanning" not in r
    shutil.copytree(build(str(tmp_path / "made")), root, dirs_exist_ok=True)
    r = srv_mod.open_library(vid)
    assert r["scanning"]
    srv_mod.STATE.scan._thread.join(60)
    assert srv_mod.STATE.lib.stats()["photos"] > 0
    assert "scanning" not in srv_mod.open_library(vid)
    srv_mod.close_library()


def test_drive_labels_that_only_name_the_drive():
    for x in ("HANDDOWN", "Hand-Down Drive", "Seagate", "Seagate Backup Plus Drive", "TOSHIBA EXT", "New Volume", "Untitled",
              "My Passport", "Samsung_T7", "T7", "USB DRIVE", "", None, "1234"):
        assert drives.library_name(x) == "Family Photos", x
    for x in ("Grandma's photos", "Lake house 1998", "PHOTOS", "Familia Núñez"):
        assert drives.library_name(x) == x


def test_support_address_is_the_websites_and_the_report_never_has_the_key(monkeypatch, tmp_path):
    monkeypatch.setenv("FAMILYPHOTOS_DATA", str(tmp_path))
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(os.path.join(here, "infra", "cdk.json"), encoding="utf-8") as f:
        assert json.load(f)["context"]["supportEmail"] == diag.SUPPORT_EMAIL
    monkeypatch.setattr(licensing, "status", lambda: {"level": "licensed", "has_key": True,
                                                      "key": {"id": "k-123", "email": "who@example.com", "revoked": False}})
    licensing.paths.save_settings({"licence_key": "KS1.secret.sig"})
    text = diag.report()
    assert "level: licensed" in text and "key id: k-123" in text
    assert "KS1.secret" not in text and "who@example.com" not in text


def test_shop_links_say_where_they_came_from(monkeypatch):
    monkeypatch.setenv("KINSHELF_SITE_URL", "https://x.example/")
    monkeypatch.setenv("KINSHELF_KEYS_REQUIRED", "0")
    assert licensing.shop_link("drives") is None  # nothing for sale yet
    monkeypatch.setenv("KINSHELF_KEYS_REQUIRED", "1")
    assert licensing.status()["buy_url"].endswith("/?ref=app#pricing")
    monkeypatch.setattr(licensing, "handed_down", lambda: True)
    assert licensing.shop_link("drives") == "https://x.example/?ref=handed#drives"
    monkeypatch.setenv("KINSHELF_SITE_URL", "")
    monkeypatch.setattr(licensing, "SITE_URL", "")
    assert licensing.shop_link("drives") is None


def test_other_sites_cant_frame_or_load_anything(lib, web):  # noqa: F811
    srv_mod, url = web
    srv_mod.open_library(drives.list_drives()[0]["volume_id"])
    pid = lib.conn().execute("SELECT id FROM photos WHERE ext='.jpg' AND status='ok' LIMIT 1").fetchone()[0]
    for path, rng in (("/", None), ("/api/status", None), (f"/media/{pid}", None), (f"/media/{pid}", "bytes=0-9"),
                      (f"/media/{pid}", "bytes=99999999-")):
        _, _, h = call(url, path, headers={"Range": rng} if rng else {})
        assert h["X-Frame-Options"] == "SAMEORIGIN" and h["Cross-Origin-Resource-Policy"] == "same-origin", path


def test_open_the_drive_folder_takes_no_path(lib, web, monkeypatch):  # noqa: F811
    import subprocess

    srv_mod, url = web
    ran = []
    popen = subprocess.Popen

    def opened(cmd, *a, **k):  # the app starts other programs behind it, such as a Mac's vm_stat for the free memory
        return ran.append(cmd[-1]) if cmd[0] in ("open", "xdg-open") else popen(cmd, *a, **k)

    monkeypatch.setattr(subprocess, "Popen", opened)
    monkeypatch.setattr(os, "startfile", ran.append, raising=False)
    assert call(url, "/api/drive-folder", {"path": "/etc"})[0] == 409  # no library open
    srv_mod.open_library(drives.list_drives()[0]["volume_id"])
    assert call(url, "/api/drive-folder", {"path": "/etc"})[0] == 200
    assert ran == [lib.drive_root]


def test_gps_is_in_the_consent_list(lib):  # noqa: F811
    from familyphotos import ai_tags

    assert any("GPS" in x for x in ai_tags.preview(lib)["sends"])


def test_opencv_cannot_write_into_a_tests_files(request):
    """pytest.ini says why. Its usual way of catching messages damaged catalogs on Windows."""
    assert request.config.getoption("capture") != "fd"

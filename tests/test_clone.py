"""Manage › Copy drive: a full copy of the drive on another drive, catalog included, that leaves hidden
photos, backups and (unless asked) archived photos behind, never overwrites, and picks up after a stop."""
import json
import os
import sqlite3
import time

import pytest

from familyphotos import clone, drives, jobs, licensing
from familyphotos.catalog import Library

from .test_app import call, env, lib, scan  # noqa: F401
from .test_manage import base  # noqa: F401
from .waiting import wait_for


def _two_drives(env, tmp_path, monkeypatch):  # noqa: F811
    other = tmp_path / "gift"
    other.mkdir()
    monkeypatch.setenv("FAMILYPHOTOS_ROOTS", os.pathsep.join([env, str(other)]))
    return str(other)


def _files(root):
    out = set()
    for d, _, files in os.walk(root):
        for f in files:
            out.add(os.path.relpath(os.path.join(d, f), root).replace(os.sep, "/"))
    return out


def _run(lib, target_root, **kw):  # noqa: F811
    t = next(x for x in clone.targets(lib) if x["root"] == os.path.abspath(target_root))
    c = clone.Cloner(lib, t, **kw).start()
    c.thread.join(60)
    return c


def test_copy_has_everything_but_hidden_backups_and_archived(lib, env, tmp_path, monkeypatch):  # noqa: F811
    gift = _two_drives(env, tmp_path, monkeypatch)
    ld = lib.lib_dir
    for sub, name in (("Vault/abc", "data"), ("backups", "old.jpg"), ("plans", "undo-x.jsonl")):
        os.makedirs(os.path.join(ld, sub), exist_ok=True)
        open(os.path.join(ld, sub, name), "wb").write(b"secret")
    open(os.path.join(ld, "product-key.json"), "w").write('{"key": "KS1.owner"}')  # the owner's, not the copy's
    c = lib.conn()
    archived = c.execute("SELECT id, path FROM photos WHERE status NOT IN ('missing','archived') ORDER BY id LIMIT 1").fetchone()
    c.execute("UPDATE photos SET status='archived' WHERE id=?", (archived["id"],))
    c.commit()
    before = _files(env)
    st = _run(lib, gift)
    assert st.ctl.state == "done", st.result
    # this drive is only read (the app's own databases may tidy up after themselves when they're closed)
    assert {p for p in _files(env) ^ before if not p.endswith(("-wal", "-shm"))} == set()
    got = _files(gift)
    for p in before:
        if p.startswith("System Volume Information/") or os.path.basename(p).lower() in clone.SKIP_FILES or p == archived["path"]:
            assert p not in got, p
            continue
        if p.startswith(drives.LIB_DIR + "/"):
            continue
        assert p in got, p
    assert not [p for p in got if "/Vault/" in p or "/backups/" in p or "/plans/" in p or p.endswith(clone.PART)
                or p.endswith("product-key.json")]
    assert drives.LIB_DIR + "/catalog.sqlite" in got
    info = json.load(open(os.path.join(gift, drives.LIB_DIR, "library.json")))
    assert info["id"] != lib.info["id"] and info["cloned_from"] == lib.info["id"]
    assert not os.path.exists(os.path.join(gift, drives.LIB_DIR, clone.IN_PROGRESS))
    copy = Library(gift, os.path.join(gift, drives.LIB_DIR))
    live = c.execute("SELECT COUNT(*) FROM photos WHERE status NOT IN ('missing','archived')").fetchone()[0]
    assert copy.conn().execute("SELECT COUNT(*) FROM photos").fetchone()[0] == live
    assert copy.conn().execute("SELECT COUNT(*) FROM photos WHERE id=?", (archived["id"],)).fetchone()[0] == 0
    # the copy shows up as a library of its own, which can be updated (test_clone_update.py)
    t = next(x for x in clone.targets(lib) if x["root"] == os.path.abspath(gift))
    assert not t["cant"] and not t["resume"] and t["update"]["made"] == info["cloned_at"]


def test_archived_photos_go_when_asked(lib, env, tmp_path, monkeypatch):  # noqa: F811
    gift = _two_drives(env, tmp_path, monkeypatch)
    c = lib.conn()
    pid = c.execute("SELECT id FROM photos ORDER BY id LIMIT 1").fetchone()[0]
    c.execute("UPDATE photos SET status='archived' WHERE id=?", (pid,))
    c.commit()
    os.makedirs(os.path.join(lib.lib_dir, "Archive", "Old"), exist_ok=True)
    open(os.path.join(lib.lib_dir, "Archive", "Old", "a.jpg"), "wb").write(b"x" * 3000)
    st = _run(lib, gift, include_archive=True)
    assert st.ctl.state == "done", st.result
    assert drives.LIB_DIR + "/Archive/Old/a.jpg" in _files(gift)
    copy = Library(gift, os.path.join(gift, drives.LIB_DIR))
    assert copy.conn().execute("SELECT status FROM photos WHERE id=?", (pid,)).fetchone()[0] == "archived"


def test_never_overwrites_and_picks_up_after_a_stop(lib, env, tmp_path, monkeypatch):  # noqa: F811
    gift = _two_drives(env, tmp_path, monkeypatch)
    rel = sorted(p for p in _files(env) if p.lower().endswith(".jpg") and not p.startswith(drives.LIB_DIR))[0]
    os.makedirs(os.path.dirname(os.path.join(gift, rel)), exist_ok=True)
    open(os.path.join(gift, rel), "wb").write(b"theirs")
    # a stop part way: the marker says whose copy it is, and no half file is left under a real name
    t = next(x for x in clone.targets(lib) if x["root"] == os.path.abspath(gift))
    c = clone.Cloner(lib, t)
    calls = {"n": 0}
    real = c.ctl.checkpoint

    def stop_soon():
        calls["n"] += os.path.exists(os.path.join(gift, drives.LIB_DIR, clone.IN_PROGRESS))  # copying, not measuring
        if calls["n"] == 3:
            c.stop.set()
        return real()
    c.ctl.checkpoint = stop_soon
    c.start().thread.join(60)
    assert c.ctl.state == "stopped", c.result
    assert os.path.exists(os.path.join(gift, drives.LIB_DIR, clone.IN_PROGRESS))
    assert not [p for p in _files(gift) if p.endswith(clone.PART)]
    t = next(x for x in clone.targets(lib) if x["root"] == os.path.abspath(gift))
    assert t["resume"] and not t["cant"]
    st = _run(lib, gift)
    assert st.ctl.state == "done", st.result
    assert open(os.path.join(gift, rel), "rb").read() == b"theirs"
    assert any(s["path"] == rel for s in st.result["skipped"])
    assert st.result["missing"] == 1 and not st.result["finished"]


def test_not_enough_room_is_said_up_front(lib, env, tmp_path, monkeypatch):  # noqa: F811
    gift = _two_drives(env, tmp_path, monkeypatch)
    monkeypatch.setattr(clone, "HEADROOM", 10 ** 18)
    st = _run(lib, gift)
    assert st.ctl.state == "failed" and "free" in st.result["errors"][0]["error"]
    assert not os.path.exists(os.path.join(gift, drives.LIB_DIR))


def test_page_api_and_free_viewer(base, env, tmp_path, monkeypatch):  # noqa: F811
    assert "/api/clone/start" in licensing.FREE_POSTS
    gift = _two_drives(env, tmp_path, monkeypatch)
    info = json.loads(call(base, "/api/clone")[1])
    assert [t["root"] for t in info["targets"]] == [os.path.abspath(gift)]
    assert info["estimate"]["files"] > 0
    st, raw, _ = call(base, "/api/clone/start", {"volume_id": info["targets"][0]["volume_id"]})
    assert st == 400  # confirm first
    st, raw, _ = call(base, "/api/clone/start", {"volume_id": info["targets"][0]["volume_id"], "confirm": True})
    assert st == 200, raw
    wait_for(lambda: json.loads(call(base, "/api/clone")[1])["job"]["state"] not in clone.ACTIVE, "the copy")
    j = json.loads(call(base, "/api/clone")[1])["job"]
    assert j["state"] == "done", j
    assert os.path.exists(os.path.join(gift, drives.LIB_DIR, "library.json"))
    sqlite3.connect(os.path.join(gift, drives.LIB_DIR, "catalog.sqlite")).execute("PRAGMA integrity_check").fetchone()


def _a_photo(env):  # noqa: F811
    return sorted(p for p in _files(env) if p.lower().endswith(".jpg") and not p.startswith(drives.LIB_DIR))[0]


def _damage(monkeypatch, rel, times):
    """The first `times` copies of `rel` arrive with their ends wrong but the right size, as a bad drive does."""
    real = clone.Cloner._copy
    n = {"copies": 0}

    def copy(self, src, dst, done, r, **kw):
        out = real(self, src, dst, done, r, **kw)
        if r.replace(os.sep, "/") == rel:
            n["copies"] += 1
            if n["copies"] <= times:
                with open(dst, "r+b") as f:
                    f.seek(-10, os.SEEK_END)
                    f.write(b"\0" * 10)
        return out
    monkeypatch.setattr(clone.Cloner, "_copy", copy)
    return n


def test_every_file_is_checked_and_a_bad_one_copied_again(lib, env, tmp_path, monkeypatch):  # noqa: F811
    gift = _two_drives(env, tmp_path, monkeypatch)
    rel = _a_photo(env)
    n = _damage(monkeypatch, rel, 1)
    st = _run(lib, gift)
    assert st.ctl.state == "done", st.result
    assert n["copies"] == 2 and st.result["recopied"] == 1 and not st.result["bad"]
    assert st.result["checked"] == st.result["copied"] > 0
    assert open(os.path.join(gift, rel), "rb").read() == open(os.path.join(env, rel), "rb").read()
    assert "ready to hand down" in st.ctl.status()["detail"]


def test_a_file_that_never_matches_is_left_out_and_said(lib, env, tmp_path, monkeypatch):  # noqa: F811
    gift = _two_drives(env, tmp_path, monkeypatch)
    rel = _a_photo(env)
    before = open(os.path.join(env, rel), "rb").read()
    _damage(monkeypatch, rel, 99)
    st = _run(lib, gift)
    assert st.ctl.state == "done", st.result
    assert [b["path"] for b in st.result["bad"]] == [rel]
    assert not os.path.exists(os.path.join(gift, rel))
    assert "ready" not in st.ctl.status()["detail"]
    assert open(os.path.join(env, rel), "rb").read() == before


def test_a_photo_changed_since_the_scan_still_passes(lib, env, tmp_path, monkeypatch):  # noqa: F811
    gift = _two_drives(env, tmp_path, monkeypatch)
    rel = _a_photo(env)
    with open(os.path.join(env, rel), "ab") as f:
        f.write(b"edited in another program")
    st = _run(lib, gift)
    assert st.ctl.state == "done" and not st.result["bad"] and not st.result["recopied"], st.result
    assert os.path.exists(os.path.join(gift, rel))


def test_a_same_size_file_of_theirs_is_found_and_left_alone(lib, env, tmp_path, monkeypatch):  # noqa: F811
    gift = _two_drives(env, tmp_path, monkeypatch)
    rel = _a_photo(env)
    theirs = b"t" * os.path.getsize(os.path.join(env, rel))
    os.makedirs(os.path.dirname(os.path.join(gift, rel)), exist_ok=True)
    open(os.path.join(gift, rel), "wb").write(theirs)
    st = _run(lib, gift)
    assert st.ctl.state == "done", st.result
    assert open(os.path.join(gift, rel), "rb").read() == theirs
    assert rel in [s["path"] for s in st.result["skipped"]] and not st.result["bad"]


def test_unplugged_while_checking_can_be_picked_up(lib, env, tmp_path, monkeypatch):  # noqa: F811
    gift = _two_drives(env, tmp_path, monkeypatch)
    away = str(tmp_path / "away")
    real = clone.Cloner._check_copy

    def unplug(self, placed):
        os.rename(gift, away)
        real(self, placed)
    monkeypatch.setattr(clone.Cloner, "_check_copy", unplug)
    st = _run(lib, gift)
    assert st.ctl.state == "failed" and "unplugged" in st.result["errors"][-1]["error"]
    os.rename(away, gift)
    monkeypatch.setattr(clone.Cloner, "_check_copy", real)
    st = _run(lib, gift)
    assert st.ctl.state == "done", st.result
    assert st.result["copied"] == 0 and st.result["checked"] == st.result["already"] > 0


def _put(root, rel, data=b"x" * 3000):
    p = os.path.join(root, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "wb") as f:
        f.write(data)


def _copied(gift):
    c = sqlite3.connect(os.path.join(gift, drives.LIB_DIR, "catalog.sqlite"))
    try:
        return {r[0] for r in c.execute("SELECT path FROM photos")}
    finally:
        c.close()  # Windows won't replace a file that's open


def _measured(lib):  # noqa: F811
    def over():
        est = clone.estimate(lib)
        return est if not est["measuring"] else None
    return wait_for(over, "the measuring")


def test_only_the_family_library_goes_unless_more_is_picked(lib, env, tmp_path, monkeypatch):  # noqa: F811
    gift = _two_drives(env, tmp_path, monkeypatch)
    _put(env, "Taxes/2024 return.pdf")
    _put(env, "Windows/System32/config.dat")
    _put(env, "Old PC/AppData/Local/Browser/Login Data")
    _put(env, "Old PC/Documents/budget.xlsx", b"y" * 500)
    _put(env, "Old PC/holiday.jpg", b"z" * 4000)
    _put(env, "passwords.txt", b"p" * 10)
    _put(env, "Pictures/Maine/project.psd")
    _put(env, "Pictures/Maine/IMG_1001.xmp", b"<edits/>")
    _put(env, "Pictures/Maine/IMG_1001.AAE", b"recipe")
    _put(lib.lib_dir, "inventory.csv", b"Path,Size,Sha1")
    est = _measured(lib)
    assert not est["failed"]
    others = {o["name"]: o for o in est["others"]}
    assert set(others) == {"Taxes", "Old PC", "Pictures", clone.LOOSE}
    assert (others["Old PC"]["files"], others["Old PC"]["bytes"], others["Old PC"]["media"]) == (2, 4500, 1)
    assert others["Pictures"]["in_library"] and not others["Taxes"]["in_library"]
    plan = clone.make_plan(lib)
    assert est["bytes"] == sum(i[2] for i in plan.items) + os.path.getsize(lib.db_path)
    st = _run(lib, gift)
    assert st.result["finished"], st.result
    got = _files(gift)
    assert "Pictures/Maine/IMG_1001.xmp" in got and "Pictures/Maine/IMG_1001.AAE" in got
    for p in ("Taxes/2024 return.pdf", "passwords.txt", "Old PC/Documents/budget.xlsx", "Pictures/Maine/project.psd",
              "Windows/System32/config.dat", drives.LIB_DIR + "/inventory.csv"):
        assert p not in got, p
    assert not [p for p in got if "AppData" in p]
    assert _copied(gift) <= got

    more = tmp_path / "more"
    more.mkdir()
    monkeypatch.setenv("FAMILYPHOTOS_ROOTS", os.pathsep.join([env, str(more)]))
    st = _run(lib, str(more), extras=["Old PC"])
    got = _files(str(more))
    assert st.result["finished"], st.result
    assert "Old PC/Documents/budget.xlsx" in got and "Old PC/holiday.jpg" in got
    assert not [p for p in got if "AppData" in p or p.startswith(("Taxes", "Windows"))]


def test_system_folders_cant_be_asked_for(lib, env, tmp_path, monkeypatch):  # noqa: F811
    gift = _two_drives(env, tmp_path, monkeypatch)
    _put(env, "Windows/notepad.exe")
    for name in ("Windows", drives.LIB_DIR, "../elsewhere"):
        st = _run(lib, gift, extras=[name])
        assert st.ctl.state == "failed" and "can't be copied" in st.result["errors"][0]["error"]
    assert not _files(gift)


def test_users_folder_of_the_computers_own_drive_is_never_offered(lib, env, monkeypatch):  # noqa: F811
    _put(env, "Users/me/notes.dat")
    assert "Users" in clone.make_plan(lib, look=True).others
    monkeypatch.setattr(clone.sys, "platform", "win32")
    monkeypatch.setattr(clone.portable, "is_system_drive", lambda r: True)
    assert "Users" not in clone.make_plan(lib, look=True).others


def test_photos_gone_from_this_drive_are_not_listed_on_the_copy(lib, env, tmp_path, monkeypatch):  # noqa: F811
    gift = _two_drives(env, tmp_path, monkeypatch)
    rel = _a_photo(env)
    os.remove(os.path.join(env, rel))
    st = _run(lib, gift)
    assert st.result["finished"] and st.result["gone"] == 1, st.result
    assert rel not in _copied(gift) and _copied(gift) <= _files(gift)


def test_missing_files_are_said_and_try_again_finishes_the_same_drive(lib, env, tmp_path, monkeypatch):  # noqa: F811
    gift = _two_drives(env, tmp_path, monkeypatch)
    rel = _a_photo(env)
    with monkeypatch.context() as m:
        _damage(m, rel, 99)
        st = _run(lib, gift)
    assert st.ctl.state == "done" and st.result["missing"] == 1 and not st.result["finished"]
    detail = st.ctl.status()["detail"]
    assert "1 file is missing" in detail and "ready" not in detail
    assert rel not in _copied(gift)
    assert os.path.exists(os.path.join(gift, drives.LIB_DIR, clone.IN_PROGRESS))
    assert not os.path.exists(os.path.join(gift, clone.START_HERE))
    t = next(x for x in clone.targets(lib) if x["root"] == os.path.abspath(gift))
    assert t["resume"] and not t["cant"] and t["resume_with"] == {"archive": False, "extras": [], "labels": None, "kept_back": []}
    again = []
    real = clone.Cloner._copy
    monkeypatch.setattr(clone.Cloner, "_copy", lambda self, src, dst, done, r, **k: (again.append(r.replace(os.sep, "/")), real(self, src, dst, done, r, **k))[1])
    st = _run(lib, gift)
    # the app's own previews may be taken once more: on Windows, just closing them makes them look newer
    assert st.result["finished"] and [r for r in again if not r.endswith(".sqlite")] == [rel], again
    assert rel in _copied(gift) and "ready to hand down" in st.ctl.status()["detail"]
    assert not os.path.exists(os.path.join(gift, drives.LIB_DIR, clone.IN_PROGRESS))
    assert not os.path.exists(os.path.join(gift, drives.LIB_DIR, clone.WROTE))


def test_a_library_made_on_an_unfinished_copy_is_never_replaced(lib, env, tmp_path, monkeypatch):  # noqa: F811
    gift = _two_drives(env, tmp_path, monkeypatch)
    _put(gift, f"{drives.LIB_DIR}/{clone.IN_PROGRESS}", json.dumps({"source": lib.info["id"], "extras": []}).encode())
    _put(gift, f"{drives.LIB_DIR}/library.json", b'{"id": "theirs"}')
    t = next(x for x in clone.targets(lib) if x["root"] == os.path.abspath(gift))
    assert not t["resume"] and "already has" in t["cant"]


def test_a_copy_an_older_version_started_has_to_be_erased_first(lib, env, tmp_path, monkeypatch):  # noqa: F811
    gift = _two_drives(env, tmp_path, monkeypatch)
    _put(gift, f"{drives.LIB_DIR}/{clone.IN_PROGRESS}", json.dumps({"source": lib.info["id"]}).encode())
    t = next(x for x in clone.targets(lib) if x["root"] == os.path.abspath(gift))
    assert "more than your photos" in t["cant"]


def test_picking_up_again_takes_off_what_no_longer_belongs(lib, env, tmp_path, monkeypatch):  # noqa: F811
    gift = _two_drives(env, tmp_path, monkeypatch)
    rel = _a_photo(env)
    _put(env, "Taxes/a.pdf")
    _put(gift, "Taxes/theirs.pdf", b"theirs")
    with monkeypatch.context() as m:
        m.setattr(clone.Cloner, "_catalog", lambda self, *a: (_ for _ in ()).throw(jobs.Stopped()))
        st = _run(lib, gift, extras=["Taxes"])
    assert st.ctl.state == "stopped" and {"Taxes/a.pdf", rel} <= _files(gift)
    lib.conn().execute("DELETE FROM photos WHERE path=?", (rel,))  # hidden since: its row and file are gone
    lib.conn().commit()
    os.remove(os.path.join(env, rel))
    edited = next(p for p in sorted(_copied_photos(gift)) if p != rel)
    with open(os.path.join(env, edited), "ab") as f:  # and another one changed
        f.write(b"new notes")
    st = _run(lib, gift)
    got = _files(gift)
    assert st.result["finished"], st.result
    assert "Taxes/a.pdf" not in got and rel not in got and "Taxes/theirs.pdf" in got
    assert os.path.getsize(os.path.join(gift, edited)) == os.path.getsize(os.path.join(env, edited))


def _copied_photos(root):
    return [p for p in _files(root) if p.lower().endswith(".jpg") and not p.startswith(drives.LIB_DIR)]


def test_fat32_cant_take_big_files(lib, env, tmp_path, monkeypatch):  # noqa: F811
    gift = _two_drives(env, tmp_path, monkeypatch)
    big = max((os.path.getsize(os.path.join(env, p)), p) for p in _files(env) if p.startswith("Pictures/"))
    monkeypatch.setattr(clone, "FAT_MAX", big[0] - 1)
    est = _measured(lib)
    assert est["big"] >= 1
    real = drives.list_drives
    monkeypatch.setattr(drives, "list_drives", lambda: [{**d, "fs": "FAT32"} for d in real()])
    t = next(x for x in clone.targets(lib) if x["root"] == os.path.abspath(gift))
    assert t["small_files"]
    st = _run(lib, gift)
    assert st.result["missing"] == est["big"]
    assert {"path": big[1], "error": "This drive can't hold files over 4 GB."} in st.result["errors"]
    assert big[1] not in _copied(gift)


def test_start_here_note(lib, env, tmp_path, monkeypatch):  # noqa: F811
    gift = _two_drives(env, tmp_path, monkeypatch)
    _put(env, "HandDownDrive.exe", b"MZ" * 40)
    st = _run(lib, gift)
    assert st.result["finished"] and st.result["app"] == "HandDownDrive.exe", st.result
    text = open(os.path.join(gift, clone.START_HERE), encoding="utf-8", newline="").read()
    assert "Double-click HandDownDrive.exe" in text and "Mac" in text and "handdowndrive.com" in text
    assert text.count("\n") == text.count("\r\n")  # Notepad on an old Windows shows it right
    # the copy's own scan and a copy of the copy don't take it for a letter
    copy = Library(gift, os.path.join(gift, drives.LIB_DIR))
    scan(copy)
    assert clone.START_HERE not in {r[0] for r in copy.conn().execute("SELECT path FROM photos")}
    assert clone.LOOSE not in clone.make_plan(copy, look=True).others
    # one the family wrote is theirs: cataloged here, and never written over there
    _put(env, clone.START_HERE, b"Dear kids, start with the blue album")
    scan(lib)
    assert lib.conn().execute("SELECT 1 FROM photos WHERE path=?", (clone.START_HERE,)).fetchone()
    third = tmp_path / "third"
    third.mkdir()
    _put(str(third), clone.START_HERE, b"mine")
    monkeypatch.setenv("FAMILYPHOTOS_ROOTS", os.pathsep.join([env, str(third)]))
    st = _run(lib, str(third))
    assert open(third / clone.START_HERE, "rb").read() == b"mine" and st.result["missing"] == 1


def test_a_preview_taken_out_since_does_not_stay_on_an_unfinished_copy(lib, env, tmp_path, monkeypatch):  # noqa: F811
    from familyphotos.thumbcache import drive_store

    gift = _two_drives(env, tmp_path, monkeypatch)
    store = drive_store(lib)
    c = store.conn()
    key = c.execute("SELECT key FROM tiles LIMIT 1").fetchone()[0]
    with monkeypatch.context() as m:
        m.setattr(clone.Cloner, "_catalog", lambda self, *a: (_ for _ in ()).throw(jobs.Stopped()))
        _run(lib, gift)
    c.execute("DELETE FROM tiles WHERE key=?", (key,))  # as hiding a photo does; still in the write-ahead file
    c.commit()
    st = _run(lib, gift)
    assert st.result["finished"], st.result
    copy = sqlite3.connect(os.path.join(gift, drives.LIB_DIR, "tiles.sqlite"))
    assert not copy.execute("SELECT 1 FROM tiles WHERE key=?", (key,)).fetchone()
    assert copy.execute("SELECT COUNT(*) FROM tiles").fetchone()[0] > 0


def _target(lib, gift):  # noqa: F811
    return next(x for x in clone.targets(lib) if x["root"] == os.path.abspath(gift))


def test_damage_in_the_middle_of_a_file_is_found(lib, env, tmp_path, monkeypatch):  # noqa: F811
    gift = _two_drives(env, tmp_path, monkeypatch)
    _put(env, "Tapes/big.vob", os.urandom(600_000))
    real, hit = clone.Cloner._copy, []

    def copy(self, src, dst, done, rel, report=True):
        out = real(self, src, dst, done, rel, report)
        if rel.endswith("big.vob") and not hit:
            hit.append(rel)
            with open(dst, "r+b") as f:
                f.seek(300_000)
                f.write(b"rot")
        return out
    monkeypatch.setattr(clone.Cloner, "_copy", copy)
    st = _run(lib, gift, extras=["Tapes"])
    assert hit and st.result["recopied"] == 1 and st.result["finished"], st.result
    assert open(os.path.join(gift, "Tapes/big.vob"), "rb").read() == open(os.path.join(env, "Tapes/big.vob"), "rb").read()


def test_a_date_the_other_drive_cant_hold_does_not_lose_the_photo(lib, env, tmp_path, monkeypatch):  # noqa: F811
    gift = _two_drives(env, tmp_path, monkeypatch)
    monkeypatch.setattr(clone.shutil, "copystat", lambda *a, **k: (_ for _ in ()).throw(OSError(22, "Invalid argument")))
    st = _run(lib, gift)
    assert st.result["finished"] and not st.result["errors"], st.result


def test_a_nearly_full_memory_does_not_slow_the_copy(lib, env, tmp_path, monkeypatch):  # noqa: F811
    gift = _two_drives(env, tmp_path, monkeypatch)
    monkeypatch.setattr(jobs, "memory_status", lambda: {"tight": True, "note": "busy"})
    monkeypatch.setattr(jobs, "memory_tight", lambda: True)
    began = time.monotonic()
    assert _run(lib, gift).result["finished"]
    assert time.monotonic() - began < 10


def test_an_unreadable_file_can_be_let_go(lib, env, tmp_path, monkeypatch):  # noqa: F811
    gift = _two_drives(env, tmp_path, monkeypatch)
    rel = _a_photo(env)
    real = clone.Cloner._copy

    def copy(self, src, dst, done, r, report=True):
        if r.replace(os.sep, "/") == rel:
            raise OSError(5, "Input/output error")
        return real(self, src, dst, done, r, report)
    monkeypatch.setattr(clone.Cloner, "_copy", copy)
    st = _run(lib, gift)
    assert st.result["missing"] == 1 and "couldn't read" in st.result["errors"][0]["error"]
    out = st.finish_without()
    assert out["finished"] and "ready to hand down" in out["detail"]
    assert os.path.exists(os.path.join(gift, clone.START_HERE))
    assert not os.path.exists(os.path.join(gift, drives.LIB_DIR, clone.IN_PROGRESS))
    assert rel not in _copied(gift)


def test_a_drive_with_files_says_so_and_a_used_copy_is_never_picked_up(lib, env, tmp_path, monkeypatch):  # noqa: F811
    gift = _two_drives(env, tmp_path, monkeypatch)
    assert _target(lib, gift)["holds"] == []
    _put(gift, "Dads photos/a.jpg")
    assert _target(lib, gift)["holds"] == ["Dads photos"]
    rel = _a_photo(env)
    with monkeypatch.context() as m:
        _damage(m, rel, 99)
        assert _run(lib, gift).result["missing"] == 1
    assert _target(lib, gift)["resume"]
    theirs = Library(gift, os.path.join(gift, drives.LIB_DIR))
    theirs.conn().execute("INSERT INTO stories(target, target_key, body) VALUES('person', 'Alex', 'Added by Dad')")
    theirs.conn().commit()
    theirs.close()
    t = _target(lib, gift)
    assert not t["resume"] and "used it since" in t["cant"]


def test_a_new_drive_set_up_first_can_still_take_the_copy(lib, env, tmp_path, monkeypatch):  # noqa: F811
    gift = _two_drives(env, tmp_path, monkeypatch)
    ld = os.path.join(gift, drives.LIB_DIR)
    empty = Library.create(gift, ld, "Family Photos", "X", "drive")
    empty.conn()
    empty.close()
    _put(gift, f"{drives.LIB_DIR}/product-key.json", b"{}")
    t = _target(lib, gift)
    assert t["empty_library"] and not t["cant"] and t["holds"] == []
    st = _run(lib, gift, name="Dad's photos", note="Merry Christmas")
    assert st.result["finished"] and st.result["photos"] > 0, st.result
    d = Library(gift, ld).describe()
    assert (d["name"], d["note"], d["handed_down"]) == ("Dad's photos", "Merry Christmas", True)
    assert os.path.exists(os.path.join(ld, "product-key.json"))
    assert not _target(lib, gift)["empty_library"]


def test_nothing_stays_behind_without_a_word(lib, env, tmp_path, monkeypatch):  # noqa: F811
    gift = _two_drives(env, tmp_path, monkeypatch)
    _put(env, "BMW/seats.vob")
    _put(env, "Recovery/rescued.jpg")
    _put(env, "Pictures/thumbs/small.jpg")
    _put(env, ".git/a.jpg")
    _put(env, "Locked/a.jpg")
    real = clone._list

    def listing(folder):
        if os.path.basename(folder) == "Locked":
            raise PermissionError(13, "Access is denied")
        return real(folder)
    monkeypatch.setattr(clone, "_list", listing)
    est = _measured(lib)
    bmw = next(o for o in est["others"] if o["name"] == "BMW")
    assert bmw["media"] == 1
    assert est["loud"] == [{"path": "Pictures/thumbs", "media": 1}, {"path": "Recovery", "media": 1}]
    assert est["closed"] == ["Locked"]
    left = _run(lib, gift).result["left"]
    assert "BMW" in [o["name"] for o in left["others"]] and left["closed"] == ["Locked"] and len(left["loud"]) == 2


def test_a_folder_that_wont_open_does_not_lose_its_photos(lib, env, monkeypatch):  # noqa: F811
    from familyphotos import scanner

    rel = _a_photo(env)
    folder = rel.rsplit("/", 1)[0]
    real = os.scandir

    def listing(p="."):
        if str(p).replace(os.sep, "/").endswith(folder):
            raise PermissionError(13, "Access is denied")
        return real(p)
    monkeypatch.setattr(scanner.os, "scandir", listing)
    job = scan(lib)
    assert lib.conn().execute("SELECT status FROM photos WHERE path=?", (rel,)).fetchone()[0] == "ok"
    assert job is None or "wouldn't open" in job.message


def test_a_copy_goes_into_a_folder_and_opens_from_there(base, env, tmp_path, monkeypatch):  # noqa: F811
    from familyphotos import relatives, secondcheck, server
    from familyphotos.scanner import ScanJob

    gift = _two_drives(env, tmp_path, monkeypatch)
    _put(gift, "Dads things/notes.txt")
    lib = server.STATE.lib
    t = next(x for x in clone.targets(lib) if x["root"] == os.path.abspath(gift))
    assert t["can_folder"] and t["folders"] == ["Dads things"]
    for bad in ("", "a/b", "..", "$x", "con", "Windows", "_PhotoLibrary", "x."):
        with pytest.raises(clone.CantClone):
            clone.into(t, bad)
    # cut off: only the marker is there, and the same folder is offered to finish it
    c = clone.Cloner(lib, clone.into(t, "Family Photos"))
    real = c._check_copy
    monkeypatch.setattr(c, "_check_copy", lambda placed: (c.stop.set(), real(placed))[1])
    c.start().thread.join(60)
    assert c.ctl.state == "stopped"
    assert not [d for d in drives.list_drives() if d.get("in_folder")]
    half = next(x for x in clone.targets(lib) if x["in_folder"])
    assert half["resume"] and half["in_folder"] == "Family Photos"
    with pytest.raises(clone.CantClone):
        clone.into(t, "Family Photos")
    c = clone.Cloner(lib, half).start()
    c.thread.join(60)
    assert c.result["finished"], c.result
    assert sorted(os.listdir(gift)) == ["Dads things", "Family Photos"]  # nothing at the top of the drive
    # listed like a drive of its own, and the other pages know it's the copy
    there = next(d for d in drives.list_drives() if d.get("in_folder"))
    assert there["has_library"] and there["volume_id"] == c.result["volume_id"]
    again = clone.targets(lib)
    assert next(x for x in again if x["in_folder"])["update"]
    assert not next(x for x in again if x["root"] == os.path.abspath(gift))["cant"]  # room for another folder
    assert next(x for x in again if x["root"] == os.path.abspath(gift))["folders"] == ["Dads things"]
    relatives.forget()
    assert [r["volume_id"] for r in relatives.related(lib, server.STATE.drive["volume_id"])] == [there["volume_id"]]
    assert [x["guess"] for x in secondcheck.targets(lib)] == [None, ""]
    # a library of the drive itself never takes the copy's photos for its own
    outer = Library.create(gift, os.path.join(gift, drives.LIB_DIR), "Dad", "X", "drive")
    assert not list(ScanJob(outer)._walk(""))
    outer.close()
    server.open_library(there["volume_id"])
    assert server.STATE.lib.drive_root == os.path.join(os.path.abspath(gift), "Family Photos")
    assert server.STATE.lib.conn().execute("SELECT COUNT(*) FROM photos").fetchone()[0]


def test_a_folder_is_picked_through_the_page(base, env, tmp_path, monkeypatch):  # noqa: F811
    gift = _two_drives(env, tmp_path, monkeypatch)
    os.makedirs(os.path.join(gift, "Pictures", "Maine"))
    vid = json.loads(call(base, "/api/clone")[1])["targets"][0]["volume_id"]
    assert call(base, "/api/clone/start", {"volume_id": vid, "folder": "../out", "confirm": True})[0] == 409
    assert call(base, "/api/clone/start", {"volume_id": vid, "folder": "Pictures", "confirm": True})[0] == 200
    from familyphotos import server

    server.STATE.cloning.thread.join(60)
    assert server.STATE.cloning.result["finished"], server.STATE.cloning.result
    assert os.path.isfile(os.path.join(gift, "Pictures", drives.LIB_DIR, "library.json"))

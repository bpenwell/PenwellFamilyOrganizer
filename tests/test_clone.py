"""Manage › Hand down a copy: a full copy of the drive on another drive, catalog included, that leaves hidden
photos, backups and (unless asked) archived photos behind, never overwrites, and picks up after a stop."""
import json
import os
import sqlite3
import time

from familyphotos import clone, drives, jobs, licensing
from familyphotos.catalog import Library

from .test_app import call, env, lib, scan  # noqa: F401
from .test_manage import base  # noqa: F401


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
    c = lib.conn()
    archived = c.execute("SELECT id, path FROM photos WHERE status NOT IN ('missing','archived') ORDER BY id LIMIT 1").fetchone()
    c.execute("UPDATE photos SET status='archived' WHERE id=?", (archived["id"],))
    c.commit()
    before = _files(env)
    st = _run(lib, gift)
    assert st.ctl.state == "done", st.result
    assert _files(env) == before  # this drive is only read
    got = _files(gift)
    for p in before:
        if p.startswith("System Volume Information/") or os.path.basename(p).lower() in clone.SKIP_FILES:
            assert p not in got, p
            continue
        if p.startswith(drives.LIB_DIR + "/"):
            continue
        assert p in got, p
    assert not [p for p in got if "/Vault/" in p or "/backups/" in p or "/plans/" in p or p.endswith(clone.PART)]
    assert drives.LIB_DIR + "/catalog.sqlite" in got
    info = json.load(open(os.path.join(gift, drives.LIB_DIR, "library.json")))
    assert info["id"] != lib.info["id"] and info["cloned_from"] == lib.info["id"]
    assert not os.path.exists(os.path.join(gift, drives.LIB_DIR, clone.IN_PROGRESS))
    copy = Library(gift, os.path.join(gift, drives.LIB_DIR))
    live = c.execute("SELECT COUNT(*) FROM photos WHERE status NOT IN ('missing','archived')").fetchone()[0]
    assert copy.conn().execute("SELECT COUNT(*) FROM photos").fetchone()[0] == live
    assert copy.conn().execute("SELECT COUNT(*) FROM photos WHERE id=?", (archived["id"],)).fetchone()[0] == 0
    # the copy shows up as a library of its own, and can't be picked again
    t = next(x for x in clone.targets(lib) if x["root"] == os.path.abspath(gift))
    assert t["cant"] and "already a copy of this drive" in t["cant"]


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
        calls["n"] += 1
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
    for _ in range(400):
        j = json.loads(call(base, "/api/clone")[1])["job"]
        if j["state"] not in clone.ACTIVE:
            break
        time.sleep(0.05)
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

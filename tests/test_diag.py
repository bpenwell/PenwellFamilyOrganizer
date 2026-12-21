"""Error details, diagnostics and naming what held the catalog when it was locked."""
import json
import sqlite3
import threading
import time

from familyphotos import diag
from familyphotos.catalog import Library

from .test_app import call, env, lib, server  # noqa: F401  (fixtures)


def _hold_catalog(lib, seconds, started):
    """A background save that keeps the catalog's write lock, like a job stuck between commits."""
    other = Library(lib.drive_root, lib.lib_dir)

    def run():
        c = other.conn()
        c.execute("UPDATE photos SET size=size WHERE id=(SELECT MIN(id) FROM photos)")
        started.set()
        time.sleep(seconds)
        c.commit()
        other.close()

    t = threading.Thread(target=run, name="slow-saver", daemon=True)
    t.start()
    return t


def test_holders_and_long_saves_are_named(lib, monkeypatch):
    monkeypatch.setattr(diag, "LONG_HOLD", 0.3)
    started = threading.Event()
    t = _hold_catalog(lib, 1.5, started)
    assert started.wait(5)
    time.sleep(0.8)
    h = diag.holders()
    assert h and h[0]["thread"] == "slow-saver" and h[0]["for_s"] >= 0.5
    assert h[0]["first_statement"].startswith("UPDATE photos SET size=size")
    assert any("test_diag.py" in line for line in h[0]["doing_now"])
    assert "was saving to the catalog" in diag.explain_lock()
    t.join(5)
    assert not [x for x in diag.holders() if x["thread"] == "slow-saver"]
    noted = [x for x in diag._long_holds if x["thread"] == "slow-saver"]
    assert noted and not noted[-1]["open"] and noted[-1]["held_s"] >= 1.0


def test_a_lock_error_says_what_held_the_catalog(lib):
    started = threading.Event()
    t = _hold_catalog(lib, 2.0, started)
    assert started.wait(5)
    c = sqlite3.connect(lib.db_path, timeout=0.2)
    try:
        c.execute("INSERT OR REPLACE INTO meta(key, value) VALUES ('x', '1')")
        raise AssertionError("expected a lock")
    except sqlite3.OperationalError as e:
        eid = diag.record("Test save", e)
    c.close()
    entry = next(x for x in diag.errors() if x["id"] == eid)
    assert entry["lock"]["holders"][0]["thread"] == "slow-saver"
    assert "OperationalError: database is locked" in entry["traceback"]
    text = diag.report(lib, None, eid)
    assert f"[{eid}" in text and "Catalog busy" in text and "slow-saver" in text and "UPDATE photos SET size" in text
    t.join(5)


def test_other_copies_of_the_app_are_found(monkeypatch):
    import os

    me, parent = os.getpid(), os.getppid()
    procs = [
        (parent, 1, "HandDownDrive.exe"), (me, parent, "HandDownDrive.exe"),  # this copy: launcher + app
        (500, 1, "Family Photos.exe"), (501, 500, "Family Photos.exe"),  # a copy left from an update
        (600, 1, "notepad.exe"),
    ]
    monkeypatch.setattr(diag, "_list_processes", lambda: procs)
    copies = diag.other_copies()
    assert copies == [{"name": "Family Photos.exe", "pids": [500, 501]}]
    assert "Another copy of Hand-Down Drive is still running" in diag.explain_lock()


def test_errors_carry_an_id_and_diagnostics_can_be_copied(server, env, monkeypatch):
    from familyphotos import server as srv_mod

    d = json.loads(call(server, "/api/drives")[1])["drives"][0]
    call(server, "/api/scan", {"volume_id": d["volume_id"], "store": "drive", "name": "Fam"})
    for _ in range(200):
        if json.loads(call(server, "/api/scan")[1])["state"] in ("done", "error"):
            break
        time.sleep(0.2)

    def broken(*a, **k):
        raise RuntimeError("something broke deep inside")

    monkeypatch.setattr(srv_mod, "start_faces", broken)
    st, body, _ = call(server, "/api/faces/scan", {})
    out = json.loads(body)
    assert st == 500 and out["error_id"] and "something broke" in out["error"]
    text = json.loads(call(server, f"/api/diagnostics?error={out['error_id']}")[1])["text"]
    assert text.startswith("Hand-Down Drive ") and "RuntimeError: something broke deep inside" in text
    assert "Traceback" in text and "== Library" in text and "journal_mode: wal" in text and "== Background jobs" in text


def test_a_busy_catalog_on_save_names_the_holder(server, env, monkeypatch):
    """A save that still can't get the catalog after the retry says what held it, with an error id."""
    from familyphotos import server as srv_mod

    d = json.loads(call(server, "/api/drives")[1])["drives"][0]
    call(server, "/api/scan", {"volume_id": d["volume_id"], "store": "drive", "name": "Fam"})
    for _ in range(200):
        if json.loads(call(server, "/api/scan")[1])["state"] in ("done", "error"):
            break
        time.sleep(0.2)
    calls = []

    def locked(self, path, body):
        calls.append(path)
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(srv_mod.Handler, "_post", locked)
    monkeypatch.setattr(diag, "_list_processes", lambda: [(4242, 1, "HandDownDrive.exe")])
    st, body, _ = call(server, "/api/photo/1/tags", {"add": []})
    out = json.loads(body)
    assert st == 503 and len(calls) == 2 and out["error_id"]
    assert "wasn't saved" in out["error"] and "Another copy of Hand-Down Drive" in out["error"]

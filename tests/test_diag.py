"""Error details, diagnostics and naming what held the catalog when it was locked."""
import gc
import json
import os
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
    assert "was still saving" in diag.explain_lock()
    t.join(5)
    assert not [x for x in diag.holders() if x["thread"] == "slow-saver"]
    noted = [x for x in diag._long_holds if x["thread"] == "slow-saver"]
    assert noted and not noted[-1]["open"] and noted[-1]["held_s"] >= 1.0


def test_a_lock_error_says_what_held_the_catalog(lib, monkeypatch):
    listed = diag.other_copies
    monkeypatch.setattr(diag, "other_copies", lambda: time.sleep(2.2) or listed())   # listing the programs is slow on a busy computer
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
    assert st == 500 and out["error_id"] and "went wrong" in out["error"] and "RuntimeError" not in out["error"]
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


def test_plain_errors_read_like_sentences():
    """What the page shows for an error: the app's own words as they are, everything else translated."""
    import errno
    import urllib.error

    from familyphotos.sharpen import CantSharpen

    assert diag.plain(CantSharpen("Sharpening took too long and was stopped.")) == "Sharpening took too long and was stopped."
    assert diag.plain(RuntimeError("You already have the newest version.")) == "You already have the newest version."
    assert "free space" in diag.plain(OSError(errno.ENOSPC, "No space left on device"))
    assert "internet connection" in diag.plain(urllib.error.URLError("[Errno 11001] getaddrinfo failed"))
    assert "library was busy" in diag.plain(sqlite3.OperationalError("database is locked"))
    for e in (KeyError("photo_id"), RuntimeError("dictionary changed size during iteration"), ValueError(""),
              PermissionError(errno.EACCES, "Access is denied", "D:/x.jpg"), OSError(errno.EIO, "Input/output error")):
        text = diag.plain(e)
        assert text.endswith(".") and type(e).__name__ not in text and "Errno" not in text and (not str(e) or str(e) not in text)


def test_pages_have_no_developer_words():
    """The family reads these pages: no code hosts, checksums, exception names or old app names in the page's text."""
    import re

    web = os.path.join(os.path.dirname(diag.__file__), "web")
    for name in sorted(os.listdir(web)):
        if name.endswith((".js", ".html")):
            with open(os.path.join(web, name), encoding="utf-8") as f:
                for n, line in enumerate(f, 1):
                    text = line.split("//")[0] if line.lstrip().startswith("//") else re.sub(r"\s//\s.*$", "", line)
                    m = re.search(r"GitHub|[Cc]hecksum|SHA-?\d|\bcatalog\b|ffmpeg is|Kinshelf|byte.for.byte", text)
                    assert not m, f"{name}:{n} says {m[0]!r}: {line.strip()[:160]}"


def test_a_full_or_locked_drive_says_so_when_saving():
    """The library file's own "disk is full" used to read "Something unexpected went wrong. Try again in a moment."""
    for raw, says in (("database or disk is full", "enough free space"), ("attempt to write a readonly database", "locked against changes"),
                      ("disk I/O error", "plugged in"), ("unable to open database file", "plugged in")):
        assert says in diag.plain(sqlite3.OperationalError(raw)), raw
    assert "photos are fine" in diag.plain(sqlite3.DatabaseError("database disk image is malformed"))


def test_counts_use_the_right_word():
    assert [diag.n_of(n, "file") for n in (0, 1, 2300)] == ["0 files", "1 file", "2,300 files"]
    assert diag.n_of(1, "person", "people") == "1 person" and diag.n_of(2, "person", "people") == "2 people"


def test_opening_a_drive_locked_against_changes_explains_it(lib, server, monkeypatch):
    from familyphotos import drives

    d = {**drives.list_drives()[0], "read_only": True}
    monkeypatch.setattr(drives, "get_drive", lambda vid: d)
    st, body, _ = call(server, "/api/open", {"volume_id": d["volume_id"]})
    assert st == 409 and "locked against changes" in json.loads(body)["error"] and "switch" in json.loads(body)["error"]


def test_report_survives_a_save_that_finishes_while_it_looks(monkeypatch):
    class Rec(dict):
        reads = 0

        def __getitem__(self, key):
            if key == "since":
                self.reads += 1
                return 1.0 if self.reads == 1 else None   # the other thread finished its save in between
            return super().__getitem__(key)

    rec = Rec(thread="scan", tid=-1, what="scan", since=1.0, sql=None, noted=None)
    monkeypatch.setattr(diag, "_conns", {1: rec})
    assert [h["what"] for h in diag.holders()] == ["scan"]


def test_a_connection_cleaned_up_while_the_list_is_read_does_not_freeze_the_app():
    """Python can clean one up on the very thread that holds the lock; it must not wait for that lock."""
    done = threading.Event()

    def reader():
        conn = diag.watch(sqlite3.connect(":memory:", factory=diag.Conn))
        key = id(conn)
        with diag._conns_lock:
            del conn
            gc.collect()
            assert key not in diag._conns
        done.set()

    lock, diag._conns_lock = diag._conns_lock, threading.Lock()   # so a failure here can't freeze the tests after it
    try:
        threading.Thread(target=reader, daemon=True).start()
        assert done.wait(60)   # a full clean-up takes a while late in a long run on a slow computer
    finally:
        diag._conns_lock = lock

"""A change that fails halfway never leaves the catalog locked."""
import json
import os
import sqlite3
import threading

from familyphotos import claude_tags, diag, drives
from familyphotos.catalog import Library

from .test_app import env, lib  # noqa: F401  (fixtures)


def _tag_file(lib, note=None, name="job search"):  # noqa: F811
    path = lib.conn().execute("SELECT path FROM photos ORDER BY id LIMIT 1").fetchone()[0]
    with open(os.path.join(lib.lib_dir, "claude-tags", "a.json"), "w") as f:
        json.dump({"photos": [{"path": path, "tags": [{"group": "Keywords", "name": name, "confidence": 0.9, "note": note}]}]}, f)


def _can_save(lib):  # noqa: F811
    c = sqlite3.connect(lib.db_path, timeout=0.2)
    try:
        c.execute("INSERT OR REPLACE INTO meta(key, value) VALUES ('x', '1')")
        c.commit()
        return True
    except sqlite3.OperationalError:
        return False
    finally:
        c.close()


def _fails_after_the_tag(monkeypatch, error):
    def set_tag(self, photo_id, grp, name, *a, **kw):
        self.tag_id(grp, name)  # the catalog is locked from here
        raise error

    monkeypatch.setattr(Library, "set_tag", set_tag)


def test_an_import_that_fails_lets_go_of_the_catalog(lib, monkeypatch):  # noqa: F811
    _tag_file(lib)
    for error in (sqlite3.OperationalError("disk I/O error"), sqlite3.IntegrityError("UNIQUE constraint failed"), RuntimeError("x")):
        with monkeypatch.context() as m:
            _fails_after_the_tag(m, error)
            claude_tags.refresh(lib)
        assert not lib.conn().in_transaction and _can_save(lib), error
    assert any("disk I/O error" in e["traceback"] for e in diag.errors())  # and it is no longer kept quiet
    assert claude_tags.import_pending(lib)["files"] == 1  # nothing is lost: it comes in the next time


def test_opening_the_drive_of_the_app_keeps_no_connection_on_the_window_thread(lib, monkeypatch):  # noqa: F811
    from familyphotos import server as srv_mod

    d = drives.list_drives()[0]
    monkeypatch.setenv("FAMILYPHOTOS_EXE", os.path.join(d["root"], "HandDownDrive.exe"))
    monkeypatch.setenv("FAMILYPHOTOS_NO_UPDATE_CHECK", "1")
    srv_mod.STATE.__init__()
    # something at the end of opening leaves a save half done
    monkeypatch.setattr(srv_mod, "_resume_ai_tags", lambda lb: lb.conn().execute("INSERT INTO tags(grp, name) VALUES ('Keywords', 'left')"))
    try:
        assert srv_mod.open_home_drive() == d["volume_id"]
        assert getattr(srv_mod.STATE.lib._local, "conn", None) is None
        assert not [h for h in diag.holders(exclude_current=False) if "'left'" in (h["first_statement"] or "")]
    finally:
        srv_mod.close_library()


def test_two_threads_add_the_same_tag(lib):  # noqa: F811
    other = Library(lib.drive_root, lib.lib_dir)
    c = lib.conn()
    c.execute("BEGIN IMMEDIATE")
    first = lib.tag_id("Keywords", "job search")
    asked, got = threading.Event(), []

    def second():
        other.conn().set_trace_callback(lambda s: asked.set() if s.startswith("INSERT") or s.startswith("BEGIN") else None)
        try:
            got.append(other.tag_id("Keywords", "job search"))  # looked before the first was saved, adds after
            other.conn().commit()
        except Exception as e:  # noqa: BLE001
            got.append(e)
        finally:
            other.close()

    t = threading.Thread(target=second)
    t.start()
    assert asked.wait(10)
    c.commit()
    t.join(20)
    assert got == [first]


def test_a_note_that_is_a_list_comes_in(lib):  # noqa: F811
    _tag_file(lib, note=["a", "b"])
    r = claude_tags.import_pending(lib)
    assert r["files"] == 1 and r["errors"] == []

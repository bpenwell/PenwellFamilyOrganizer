"""The app asks about a second copy before it sorts, saves dates in files, archives many or deletes, and what it moves by itself waits."""
import ast
import json
import os
import re
import shutil
import time

import pytest

from familyphotos import copycheck, datefix, drives, filing, phones, reorganize
from familyphotos.catalog import Library

from .messy_drive import files_only, fingerprint
from .test_app import call
from .test_clone import _run
from .test_import_drive import _until
from .test_labels import lib  # noqa: F401  (fixture)

HERE = os.path.dirname(__file__)


@pytest.fixture(autouse=True)
def _ask(monkeypatch, _no_question_about_a_copy):
    monkeypatch.setattr(copycheck, "ASK", True)


def post(lib, path, body=None):  # noqa: F811
    st, raw, _ = call(lib.url, path, body or {})
    return st, json.loads(raw)


def ids_of(lib, *paths):  # noqa: F811
    return [lib.conn().execute("SELECT id FROM photos WHERE path=?", (p,)).fetchone()[0] for p in paths]


def some(lib, n):  # noqa: F811
    return [r[0] for r in lib.conn().execute("SELECT id FROM photos WHERE kind='photo' AND status='ok' ORDER BY id LIMIT ?", (n,))]


def copy_to_gift(lib):  # noqa: F811
    job = _run(lib.state.lib, lib.gift)
    assert job.result["finished"], job.result
    return job


def date_fix(lib, pid, date="1999-05-06"):  # noqa: F811
    st, r = post(lib, "/api/tags", {"ids": [pid], "date": date})
    assert st == 200, r
    return r


def preview(lib, **o):  # noqa: F811
    st, p = post(lib, "/api/reorganize/preview", {"options": {"dest": "Sorted", "work": "move", **o}})
    assert st == 200 and p["count"], p
    return p


# ------------------------------------------------------------------ the question, without the page
def test_sorting_asks_once_and_undo_never(lib):  # noqa: F811
    before = files_only(fingerprint(lib.drive_root))
    p = preview(lib)
    st, r = post(lib, "/api/reorganize/apply", {"run": p["run"], "confirm": True})
    assert st == 409 and r["second_copy"] == {"action": "sort", "remembered": True, "files": p["count"], "uncovered": p["count"], "copy": None, "stop": None,
                                                 "here": copycheck._here()}
    assert files_only(fingerprint(lib.drive_root)) == before
    st, r = post(lib, "/api/reorganize/apply", {"run": p["run"], "confirm": True, "without_copy": True})
    assert st == 200, r
    lib.state.reorganizing.thread.join(60)
    assert lib.state.reorganizing.result["moved"] == p["count"]
    st, r = post(lib, "/api/reorganize/undo", {"run": p["run"], "confirm": True})
    assert st == 200, r
    lib.state.reorganizing.thread.join(60)
    p = preview(lib)
    assert post(lib, "/api/reorganize/apply", {"run": p["run"], "confirm": True})[0] == 200  # remembered
    lib.state.reorganizing.thread.join(60)
    assert post(lib, "/api/second-copy/ask-again")[0] == 200
    p = preview(lib, layout="year")
    assert post(lib, "/api/reorganize/apply", {"run": p["run"], "confirm": True})[0] == 409


def whole_tab(ids, **more):
    """What "Archive or delete all" on a tab of Duplicates sends."""
    return {"tier": "exact", "action": "delete", "typed": "DELETE", "confirm": True, "sets": [{"ids": ids, "keep_id": None}], **more}


def test_deleting_a_whole_tab_asks_every_time_and_picked_photos_never(lib):  # noqa: F811
    a, b, c = some(lib, 3)
    before = files_only(fingerprint(lib.drive_root))
    for _ in range(2):
        st, r = post(lib, "/api/duplicates/all", whole_tab([a, b]))
        assert st == 409 and r["second_copy"]["action"] == "delete" and not r["second_copy"]["remembered"]
        assert r["second_copy"]["here"]["name"] == lib.state.drive["label"]  # the question says which drive changes
    picked = {"action": "delete", "confirm": True, "sets": [{"ids": [a], "keep_id": None}]}
    st, r = post(lib, "/api/delete", picked)
    assert st == 400 and "second_copy" not in r  # the last copy on this drive is still refused until the page has said so
    assert post(lib, "/api/duplicates/delete", {"ids": [c]})[0] == 400
    assert files_only(fingerprint(lib.drive_root)) == before
    assert post(lib, "/api/delete", {**picked, "last_ok": True})[0] == 200
    _until(lambda: lib.state.deleting.ctl.state == "done")
    assert lib.state.deleting.result["deleted"] == 1
    assert post(lib, "/api/duplicates/all", whole_tab([b], without_copy=True))[0] == 200


def test_the_old_deleted_folder_asks_too(lib, monkeypatch):  # noqa: F811
    from familyphotos import dupes

    monkeypatch.setattr(dupes, "list_deleted", lambda _lib: [{}, {}])
    st, r = post(lib, "/api/deleted/empty", {"confirm": "DELETE"})
    assert st == 409 and r["second_copy"]["files"] == 2
    assert post(lib, "/api/deleted/empty", {"confirm": "no"})[0] == 400


def test_archiving_picked_photos_is_fine_and_a_big_tab_asks(lib, monkeypatch):  # noqa: F811
    monkeypatch.setattr(copycheck, "MANY", 2)
    ids = some(lib, 3)
    assert post(lib, "/api/duplicates/all", whole_tab(ids, action="archive"))[0] == 409
    assert post(lib, "/api/delete", {"action": "archive", "confirm": True, "sets": [{"ids": ids, "keep_id": None}]})[0] == 200
    _until(lambda: lib.state.deleting.ctl.state == "done")
    assert post(lib, "/api/delete", {"action": "restore", "confirm": True, "sets": [{"ids": ids}]})[0] == 200
    _until(lambda: lib.state.deleting.ctl.state == "done")


def test_saving_dates_asks(lib):  # noqa: F811
    date_fix(lib, some(lib, 1)[0])
    before = files_only(fingerprint(lib.drive_root))
    st, r = post(lib, "/api/datefix/apply")
    assert st == 409 and r["second_copy"]["action"] == "dates"
    assert files_only(fingerprint(lib.drive_root)) == before
    assert post(lib, "/api/datefix/apply", {"without_copy": True})[1]["done"] == 1


def test_a_drive_that_is_never_changed_has_no_question(lib):  # noqa: F811
    lib.state.lib.info["stored_on"] = "computer"
    copycheck.guard(lib.state.lib, "delete", some(lib, 1))
    assert copycheck.summary(lib.state.lib) is None


def test_every_address_that_can_change_files_asks_or_says_why_not():
    """A new address goes into copycheck.GUARDED, or into the list with the reason why it doesn't have to ask."""
    from familyphotos import server

    with open(server.__file__, encoding="utf-8") as f:
        tree = ast.parse(f.read())
    found = {c.value for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and (n.name.endswith("post") or n.name in ("faces_action", "pets_action", "printed_action", "early_action", "file_dates_action"))
             for c in ast.walk(n) if isinstance(c, ast.Constant) and isinstance(c.value, str) and re.fullmatch(r"/api/[a-z/_-]*[a-z]", c.value)}
    with open(os.path.join(HERE, "copy_question_not_asked.json"), encoding="utf-8") as f:
        listed = [p for paths in json.load(f).values() for p in paths]
    assert len(listed) == len(set(listed)) and not set(listed) & set(copycheck.GUARDED)
    assert found == set(listed) | set(copycheck.GUARDED)


# ------------------------------------------------------------------ a copy that was read back
def test_after_a_copy_there_is_no_question_but_for_new_photos(lib):  # noqa: F811
    copy_to_gift(lib)
    all_ = {r[0] for r in lib.conn().execute("SELECT id FROM photos WHERE status='ok'")}
    assert copycheck.covered(lib.state.lib) == all_
    s = copycheck.summary(lib.state.lib)
    assert s["uncovered"] == 0 and s["copy"]["name"] == "gift"
    p = preview(lib)
    assert post(lib, "/api/reorganize/apply", {"run": p["run"], "confirm": True})[0] == 200
    lib.state.reorganizing.thread.join(60)
    assert lib.state.reorganizing.result["moved"] == p["count"]
    assert copycheck.covered(lib.state.lib) == all_  # moved here, and still on the copy
    pid = min(all_)
    date_fix(lib, pid)
    _until(lambda: not filing.pending(lib.state.lib))
    assert post(lib, "/api/datefix/apply")[0] == 200
    assert copycheck.covered(lib.state.lib) == all_  # its untouched original is on the copy
    c = lib.conn()  # a photo that came in later, and one that was changed outside the app
    c.execute("INSERT INTO photos(path, folder, filename, ext, kind, status, size, mtime, quick_hash) VALUES ('n.jpg','','n.jpg','.jpg','photo','ok',5,0,'new')")
    c.execute("UPDATE photos SET quick_hash='other', size=1 WHERE id=?", (max(all_),))
    c.execute("DELETE FROM origins WHERE photo_id=?", (max(all_),))
    c.commit()
    new = c.execute("SELECT id FROM photos WHERE path='n.jpg'").fetchone()[0]
    assert copycheck.look(lib.state.lib, all_ | {new})["uncovered"] == 2
    st, r = post(lib, "/api/duplicates/all", whole_tab([pid, new]))
    assert st == 409 and (r["second_copy"]["files"], r["second_copy"]["uncovered"]) == (2, 1)


def test_the_copy_itself_has_no_copy(lib):  # noqa: F811
    lib.state.lib.meta_set(copycheck.GO_ON, json.dumps({"drive": "x", "sort": "2026"}))
    copy_to_gift(lib)
    copy_to_gift_lib = Library(lib.gift, os.path.join(lib.gift, drives.LIB_DIR))
    c = copy_to_gift_lib.conn()
    assert not c.execute("SELECT 1 FROM sqlite_master WHERE name LIKE 'copy_c%'").fetchone()
    assert not copy_to_gift_lib.meta_get(copycheck.GO_ON)
    copy_to_gift_lib.close()


def test_a_drive_copied_by_hand_is_not_checked(lib, tmp_path, monkeypatch):  # noqa: F811
    """The whole drive with its library, note of the check and all, on another drive: it doesn't inherit anything."""
    copy_to_gift(lib)
    copycheck.guard(lib.state.lib, "sort", some(lib, 1))
    lib.state.lib.meta_set(copycheck.GO_ON, json.dumps({"drive": lib.state.drive["volume_id"], "sort": "2026"}))
    lib.conn().execute("PRAGMA wal_checkpoint(TRUNCATE)")
    twin = tmp_path / "twin"
    shutil.copytree(lib.drive_root, twin, ignore=shutil.ignore_patterns("tiles.sqlite-*"))  # goes away by itself when a job closes it
    monkeypatch.setenv("FAMILYPHOTOS_ROOTS", str(twin))
    d = drives.list_drives()[0]
    monkeypatch.setattr(copycheck, "open_drive", lambda: d)
    other = Library(str(twin), d["library"])
    assert copycheck.covered(other) == set() and copycheck.last_check(other) is None
    with pytest.raises(copycheck.NoSecondCopy):
        copycheck.guard(other, "sort", some(other, 1))
    other.close()


def test_files_missing_from_the_copy_stay_uncovered(lib):  # noqa: F811
    held = [r[0] for r in lib.conn().execute("SELECT path FROM photos WHERE status='ok' ORDER BY id")]
    copycheck.record_copy(lib.state.lib, {"volume_id": "V", "label": "Backup"}, set(held[1:]), missing=1)
    look = copycheck.look(lib.state.lib, ids_of(lib, *held))
    assert look["uncovered"] == 1 and look["copy"]["name"] == "Backup"
    copycheck.record_copy(lib.state.lib, {"volume_id": "V", "label": "Backup"}, set(held[:2]))  # made again on the same drive
    assert copycheck.look(lib.state.lib, ids_of(lib, *held))["uncovered"] == len(held) - 2


# ------------------------------------------------------------------ what the app moves by itself
@pytest.fixture()
def sorted_lib(lib):  # noqa: F811
    p = preview(lib)
    assert post(lib, "/api/reorganize/apply", {"run": p["run"], "confirm": True, "without_copy": True})[0] == 200
    lib.state.reorganizing.thread.join(60)
    copycheck.ask_again(lib.state.lib)  # as after an update: sorted once, never asked
    return lib


def test_a_fixed_date_moves_nothing_until_somebody_answered(sorted_lib):
    lib = sorted_lib  # noqa: F811
    pid = some(lib, 1)[0]
    before = files_only(fingerprint(lib.drive_root))
    r = date_fix(lib, pid)
    assert (r["moving"], r["waits"]) == (0, 1)
    time.sleep(2.5)
    from familyphotos import server

    server._finish_imports(lib.state.lib)  # and the drive is opened again
    time.sleep(1.0)
    assert files_only(fingerprint(lib.drive_root)) == before
    assert copycheck.summary(lib.state.lib)["waiting"] == 1
    assert post(lib, "/api/second-copy/move")[0] == 409
    assert files_only(fingerprint(lib.drive_root)) == before
    assert post(lib, "/api/second-copy/move", {"without_copy": True})[0] == 200
    _until(lambda: not filing.pending(lib.state.lib))
    path = lib.conn().execute("SELECT path FROM photos WHERE id=?", (pid,)).fetchone()[0]
    assert path.startswith("Sorted/1999/May/") and os.path.isfile(lib.state.lib.abs_path(path))
    assert copycheck.summary(lib.state.lib)["waiting"] == 0


def test_what_an_import_brought_is_sorted_and_older_photos_wait(sorted_lib):
    lib = sorted_lib.state.lib  # noqa: F811
    c = lib.conn()
    phones.ensure_schema(c)
    new, old = [r[0] for r in c.execute("SELECT path FROM photos WHERE status='ok' AND kind='photo' ORDER BY id LIMIT 2")]
    c.execute("DELETE FROM origins WHERE photo_id=(SELECT id FROM photos WHERE path=?)", (new,))  # never moved: it just came in
    c.execute("INSERT INTO phone_imports(device, item_key, path, outcome) VALUES ('p','1',?,'added')", (new,))
    c.commit()
    assert copycheck.hold(lib, [new, old]) == ([new], [old])
    copycheck.guard(lib, "sort", [1], go_on=True)
    assert copycheck.hold(lib, [new, old]) == ([new, old], [])


def test_a_photo_that_is_in_the_right_folder_does_not_wait(sorted_lib):
    lib = sorted_lib  # noqa: F811
    r = lib.conn().execute("SELECT id, path, taken_at FROM photos WHERE path LIKE 'Sorted/2%' AND kind='photo' LIMIT 1").fetchone()
    date_fix(lib, r["id"], r["taken_at"][:7])
    _until(lambda: not filing.pending(lib.state.lib))
    assert lib.conn().execute("SELECT path FROM photos WHERE id=?", (r["id"],)).fetchone()[0] == r["path"]
    assert datefix.plan(lib.state.lib)["count"] == 1 and reorganize.out_of_place(lib.state.lib) == 0

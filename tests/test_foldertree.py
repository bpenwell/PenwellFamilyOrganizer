"""The folder list for picking: read ahead, counted however deep, and never taking anything out of the library."""
import json
import os
import shutil
import time

import pytest

from familyphotos import foldertree
from familyphotos.catalog import Library
from familyphotos.scanner import ScanJob

from .test_app import call, env, scan  # noqa: F401  (fixture and helpers)
from .test_filing import _state, _until
from .test_phones import _get, base, setup  # noqa: F401  (fixtures and helpers)


def _put(root, rel, n=1, ext="jpg"):
    d = os.path.join(root, *rel.split("/"))
    os.makedirs(d, exist_ok=True)
    for i in range(n):
        open(os.path.join(d, f"P{i}.{ext}"), "wb").close()


@pytest.fixture()
def tree(tmp_path, monkeypatch):
    root = str(tmp_path / "drive")
    _put(root, "References/IEEE", 2)
    _put(root, "References/IEEE/Pages", 209)
    _put(root, "References/IEEE/Pages/More/Deep", 3)
    _put(root, "Trips/2004", 4)
    _put(root, "Papers", 5, "pdf")
    monkeypatch.setattr(foldertree, "_trees", type(foldertree._trees)())
    t = foldertree.tree({"volume_id": "X", "root": root, "library": None})
    yield t
    t.asked = -1e9  # the reading stops
    _until(lambda: t.reader is None)


def _all_read(t):
    _until(lambda: t.root.left == 0 and t.reader is None)


def _counts(t):
    out, todo = {}, [t.root]
    for n in todo:
        out[n.path()] = n.total
        todo.extend(n.kids or [])
    return out


def test_a_folder_counts_everything_inside_it(tree):
    tree.open()
    _all_read(tree)
    c = _counts(tree)
    assert c["References/IEEE"] == 214 and c["References/IEEE/Pages"] == 212 and c["References"] == 214
    assert c["Papers"] == 0 and c[""] == 218
    f = {f["path"]: f for f in tree.ahead(["References/IEEE"], ["Trips"])["folders"]}
    assert f["References/IEEE"]["inside"] == [{"name": "Pages", "path": "References/IEEE/Pages", "media": 212, "docs": 0, "more": True}]
    assert f["Trips"]["media"] == 4 and "inside" not in f["Trips"] and "counting" not in f["Trips"]


def test_opening_the_list_again_finds_what_changed(tree):
    tree.open()
    _all_read(tree)
    root = tree.drive["root"]
    shutil.rmtree(os.path.join(root, "References", "IEEE", "Pages", "More"))
    _put(root, "Trips/2005/Lake", 6)
    _put(root, "New", 1)
    tree.open()
    assert foldertree.card(tree.reach("Trips"), "Trips")["media"] >= 4  # what was known stays on screen meanwhile
    _all_read(tree)
    c = _counts(tree)
    assert c["References"] == 211 and c["Trips"] == 10 and c["New"] == 1 and c[""] == 222
    assert tree.reach("References/IEEE/Pages/More") is None
    assert tree.ahead(["References/IEEE/Pages/More"])["gone"] == ["References/IEEE/Pages/More"]


def test_what_is_on_screen_comes_first_and_nobody_looking_stops_it(tree, monkeypatch):
    for i in range(60):
        _put(tree.drive["root"], f"A{i:02}/B/C")
    order, real = [], foldertree.look
    monkeypatch.setattr(foldertree, "look", lambda p, step=None: (time.sleep(0.01), order.append(os.path.relpath(p, tree.drive["root"])), real(p, step))[-1])
    tree.open()
    tree.ahead(["Trips"])
    assert order.index("Trips") < 10
    assert tree.reach("Trips").round == tree.round
    monkeypatch.setattr(foldertree, "IDLE", 0.0)
    _until(lambda: tree.reader is None)
    assert tree.root.left > 0
    monkeypatch.setattr(foldertree, "IDLE", 60.0)  # nobody asks again here, as a page does every 3 seconds: on a slow computer 8 weren't enough
    tree.ahead([])  # somebody looks again: it goes on where it was
    _all_read(tree)


def test_a_pulled_out_drive_ends_it(tree, tmp_path):
    tree.open()
    _all_read(tree)
    os.rename(tree.drive["root"], str(tmp_path / "away"))
    with pytest.raises(OSError):
        tree.ahead(["Trips"])
    assert _counts(tree)["Trips"] == 4


def test_a_ticked_folder_brings_in_every_folder_inside(base):  # noqa: F811
    url, lib = base
    vid = _state().drive["volume_id"]

    def scan_(**body):
        st, raw, _ = call(url, "/api/scan", {"volume_id": vid, **body})
        assert st == 200, raw
        _until(lambda: _state().scan.state in ("done", "error"))
        assert _state().scan.state == "done"

    def live():
        return {r[0] for r in lib.conn().execute("SELECT path FROM photos WHERE status NOT IN ('missing','archived')")}

    src = os.path.join(lib.drive_root, "Pictures", "Maine", "IMG_1001.jpg")
    scan_(folders=[""], skip=["Old PC"])
    for rel in ("Old PC", "Old PC/a", "Old PC/a/b/c", "Old PC/left"):
        os.makedirs(os.path.join(lib.drive_root, rel), exist_ok=True)
        shutil.copy2(src, os.path.join(lib.drive_root, rel, "x.jpg"))
    q = json.loads(call(url, f"/api/folders/quick?volume_id={vid}")[1])
    f = {f["path"]: f for f in q["folders"]}
    assert q["here"] and f["Pictures"]["here"] and not f["Old PC"]["here"]
    scan_(folders=[""], skip=["Old PC/left"])  # never opened in the list, apart from the one that was unticked
    assert {p for p in live() if p.startswith("Old PC")} == {"Old PC/x.jpg", "Old PC/a/x.jpg", "Old PC/a/b/c/x.jpg"}
    assert call(url, f"/api/folders/quick?volume_id={vid}&path=../x")[0] == 400
    assert call(url, f"/api/folders/quick?volume_id={vid}&path=Nope")[0] == 404
    assert call(url, f"/api/folders/ahead?volume_id={vid}&path=../x")[0] == 400


def test_documents_only_when_asked_and_those_here_stay(env):  # noqa: F811
    from familyphotos import drives

    d = drives.list_drives()[0]
    lib = Library.create(d["root"], os.path.join(d["root"], drives.LIB_DIR), "Test", d["volume_id"], "drive")

    def run(**kw):
        j = ScanJob(Library(lib.drive_root, lib.lib_dir), **kw).start()
        j._thread.join(60)
        assert j.state == "done", j.message
        return {r[0] for r in lib.conn().execute("SELECT path FROM photos WHERE kind='document' AND status='ok'")}

    assert run() == set()
    had = run(include_documents=True)
    assert "Documents/recipe card.pdf" in had
    with open(os.path.join(env, "Documents", "new one.pdf"), "wb") as f:
        f.write(b"%PDF-1.4 new")
    assert run() == had
    pid = lib.conn().execute("SELECT id FROM photos WHERE path='Documents/recipe card.pdf'").fetchone()[0]
    os.makedirs(os.path.join(env, "Kitchen"))
    os.rename(os.path.join(env, "Documents", "recipe card.pdf"), os.path.join(env, "Kitchen", "recipe.pdf"))
    assert run() == had - {"Documents/recipe card.pdf"} | {"Kitchen/recipe.pdf"}  # moved, not lost
    assert lib.conn().execute("SELECT path FROM photos WHERE id=?", (pid,)).fetchone()[0] == "Kitchen/recipe.pdf"
    os.remove(os.path.join(env, "Kitchen", "recipe.pdf"))
    assert "Kitchen/recipe.pdf" not in run()
    lib.meta_set("include_documents", "1")  # ticked: scans the app starts keep to it
    assert "Documents/new one.pdf" in run()


def test_a_photo_that_was_read_is_never_read_again(base, monkeypatch):  # noqa: F811
    """Adding folders, leaving some out for a while and the clocks changing only read what's new."""
    from familyphotos import scanner

    url, lib = base
    vid = _state().drive["volume_id"]
    read, real = [], scanner.read_file
    monkeypatch.setattr(scanner, "read_file", lambda lib_, rel, *a: (read.append(rel), real(lib_, rel, *a))[-1])

    def scan_(**body):
        read.clear()
        st, raw, _ = call(url, "/api/scan", {"volume_id": vid, **body})
        assert st == 200, raw
        _until(lambda: _state().scan.state in ("done", "error"))
        assert _state().scan.state == "done"
        return sorted(read)

    def live():
        return {r[0]: r[1] for r in lib.conn().execute("SELECT path, id FROM photos WHERE status NOT IN ('missing','archived')")}

    scan_(folders=[], skip=[])
    before = live()
    os.makedirs(os.path.join(lib.drive_root, "New"))
    src = os.path.join(lib.drive_root, "Pictures", "Maine", "IMG_1001.jpg")
    shutil.copy2(src, os.path.join(lib.drive_root, "New", "n.jpg"))
    assert scan_(folders=[], skip=[]) == ["New/n.jpg"]
    assert scan_(folders=[""], skip=["Pictures"]) == [] and not any(p.startswith("Pictures/") for p in live())
    assert scan_(folders=[], skip=[]) == []  # ticked again: all back, the same photos
    after = live()
    assert after.pop("New/n.jpg") and after == before
    for p in before:
        f = lib.abs_path(p)
        t = os.stat(f).st_mtime + 3600
        os.utime(f, (t, t))
    assert scan_() == []
    os.utime(src, (1e9, 1e9))
    assert scan_() == ["Pictures/Maine/IMG_1001.jpg"]  # a file that did change is

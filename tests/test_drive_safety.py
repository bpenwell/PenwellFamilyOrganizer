"""Nobody's drive may be harmed. These tests compare every byte of a messy made-up drive before and after what the app does to it,
cut the power at every single step of a sort, an undo, an archive and a date write, and check that everything can be put back."""
import ast
import gc
import json
import os
import shutil
import sqlite3
from collections import Counter

import pytest

from familyphotos import archive, crop, datefix, drives, dupes, lineage, reorganize, safety
from familyphotos.catalog import Library

from . import messy_drive
from .messy_drive import files_only, fingerprint
from .sample_drive import _img, heic
from .test_app import scan


class PowerCut(BaseException):
    """The computer goes off: nothing after this runs."""


@pytest.fixture(scope="module")
def ready(tmp_path_factory):
    """The messy drive, scanned once; each test works on its own copy."""
    base = tmp_path_factory.mktemp("messy")
    root = messy_drive.build(str(base / "drive"))
    old = os.environ.get("FAMILYPHOTOS_DATA")
    os.environ["FAMILYPHOTOS_DATA"] = str(base / "appdata")
    lib = Library.create(root, os.path.join(root, drives.LIB_DIR), "Test", "vol-1", "drive")
    scan(lib)
    lib.close()
    yield root
    if old is None:
        os.environ.pop("FAMILYPHOTOS_DATA", None)
    else:
        os.environ["FAMILYPHOTOS_DATA"] = old


@pytest.fixture()
def copies(ready, tmp_path, monkeypatch):
    monkeypatch.setenv("FAMILYPHOTOS_DATA", str(tmp_path / "appdata"))
    n = 0

    def make():
        nonlocal n
        n += 1
        root = str(tmp_path / f"drive{n}")
        # the preview cache's side files come and go as threads close it (as in test_portable.py)
        shutil.copytree(ready, root, ignore=shutil.ignore_patterns("tiles.sqlite-*"))
        return root

    return make


def open_lib(root):
    return Library(root, os.path.join(root, drives.LIB_DIR))


def run(lib, run_id, undo=False):
    job = reorganize.Reorganizer(lib, run_id, undo=undo)
    job._run()  # in this thread
    return job


def sort(lib, **opts):
    p = reorganize.plan(lib, {"dest": "Photos", **opts})
    return p, run(lib, p["run"])


def paths_in(lib):
    return {r[0]: r[1] for r in lib.conn().execute("SELECT id, path FROM photos WHERE status NOT IN ('missing')")}


# ------------------------------------------------------------------ nothing is lost, everything goes back
@pytest.mark.parametrize("layout", list(reorganize.LAYOUTS))
def test_a_sort_loses_nothing_and_undo_restores_every_byte(copies, layout):
    root = copies()
    lib = open_lib(root)
    before, rows = fingerprint(root), paths_in(lib)
    p, job = sort(lib, layout=layout, work="move")
    assert job.ctl.state == "done" and not job.result["errors"], job.result
    after = files_only(fingerprint(root))
    # the same files, byte for byte, only elsewhere (Windows' own Thumbs.db may go with an emptied folder)
    assert Counter(after.values()) == Counter(files_only(before).values())
    assert job.result["lost"] == [] and job.result["checked"] == len([k for k in files_only(before) if not k.endswith("Thumbs.db")])
    assert after["Photos/2009/June/DSC0001.jpg"] == before["Photos/2009/June/DSC0001.jpg"]
    job = run(open_lib(root), p["run"], undo=True)
    assert job.ctl.state == "done" and not job.result["errors"], job.result
    assert {k: v for k, v in fingerprint(root).items() if k in before} == before
    assert files_only(fingerprint(root)) == files_only(before)
    assert paths_in(open_lib(root)) == rows


@pytest.mark.parametrize("seed", range(8))
def test_random_drives_sorted_several_ways_and_back(tmp_path, monkeypatch, seed):
    monkeypatch.setenv("FAMILYPHOTOS_DATA", str(tmp_path / "appdata"))
    root = messy_drive.scramble(str(tmp_path / "drive"), seed)
    lib = Library.create(root, os.path.join(root, drives.LIB_DIR), "Test", "vol-1", "drive")
    scan(lib)
    before = files_only(fingerprint(root))
    done = []
    for layout, extra in (("year_folder", {"names": "date"}), ("person", {"work": "move"}), ("year_month", {"undated": "stay", "decades": True})):
        p, job = sort(lib, layout=layout, **extra)
        if not p["moves"]:
            continue
        assert not job.result["errors"], job.result
        assert Counter(files_only(fingerprint(root)).values()) == Counter(before.values())
        done.append(p["run"])
    for r in reversed(done):
        assert not run(open_lib(root), r, undo=True).result["errors"]
    assert files_only(fingerprint(root)) == before


def test_looking_changes_nothing(copies):
    root = copies()
    before = fingerprint(root)
    lib = open_lib(root)
    for layout in reorganize.LAYOUTS:
        reorganize.plan(lib, {"layout": layout, "dest": "Photos"})
    scan(lib)
    assert fingerprint(root) == before


# ------------------------------------------------------------------ the power goes, at every step
def cut_power(monkeypatch, at, after):
    """The `at`-th step that touches the drive (an undo line or a move) is the last one: cut just before it, or just after."""
    n = 0
    real_move, real_write = safety.move_new, safety.Journal.write

    def step(do):
        nonlocal n
        n += 1
        if n == at and not after:
            raise PowerCut
        do()
        if n == at:
            raise PowerCut

    monkeypatch.setattr(safety, "move_new", lambda s, d: step(lambda: real_move(s, d)))
    monkeypatch.setattr(safety.Journal, "write", lambda self, line: step(lambda: real_write(self, line)))


def every_cut(copies, prepare, act, check):
    """Run `act` again and again, each time cut off one step later, until it gets through."""
    for after in (False, True):
        at = 0
        while True:
            at += 1
            assert at < 200
            root = copies()
            ctx = prepare(root)
            with pytest.MonkeyPatch.context() as m:
                cut_power(m, at, after)
                lib = open_lib(root)
                try:
                    act(lib, ctx)
                    through = True
                except PowerCut:
                    through = False
                finally:
                    lib.close()  # what wasn't saved is gone, as with a real power cut
            gc.collect()  # the app is gone, and so is every file it had open
            check(root, ctx, f"cut {'after' if after else 'before'} step {at}")
            shutil.rmtree(root, ignore_errors=True)  # only to save room: Windows keeps a catalog that's still open
            if through:
                assert at > 5
                break


def test_a_sort_cut_off_at_any_step_can_be_undone(copies):
    def prepare(root):
        lib = open_lib(root)
        p = reorganize.plan(lib, {"dest": "Photos", "layout": "year_folder"})
        lib.close()
        return p["run"], files_only(fingerprint(root))

    def check(root, ctx, where):
        run_id, before = ctx
        assert Counter(files_only(fingerprint(root)).values()) == Counter(before.values()), where
        lib = open_lib(root)
        if reorganize._undo_lines(lib, run_id):
            assert [r["run"] for r in reorganize.runs(lib)] == [run_id], where
            assert not run(lib, run_id, undo=True).result["errors"], where
        assert files_only(fingerprint(root)) == before, where
        assert all(os.path.isfile(lib.abs_path(p)) for p in paths_in(lib).values()), where
        lib.close()

    every_cut(copies, prepare, lambda lib, ctx: reorganize.Reorganizer(lib, ctx[0])._apply(), check)


def test_an_undo_cut_off_at_any_step_can_be_finished(copies):
    def prepare(root):
        before = files_only(fingerprint(root))
        lib = open_lib(root)
        p, _ = sort(lib, layout="year_folder")
        lib.close()
        return p["run"], before

    def check(root, ctx, where):
        run_id, before = ctx
        lib = open_lib(root)
        assert not run(lib, run_id, undo=True).result["errors"], where
        assert files_only(fingerprint(root)) == before, where
        assert all(os.path.isfile(lib.abs_path(p)) for p in paths_in(lib).values()), where
        lib.close()

    every_cut(copies, prepare, lambda lib, ctx: reorganize.Reorganizer(lib, ctx[0], undo=True)._put_back(), check)


def test_archiving_cut_off_at_any_step_keeps_track_of_every_photo(copies):
    def prepare(root):
        lib = open_lib(root)
        ids = sorted(paths_in(lib))[:8]
        lib.close()
        return ids, files_only(fingerprint(root))

    def check(root, ctx, where):
        ids, before = ctx
        lib = open_lib(root)
        archive.finish_moves(lib)  # as when the library opens
        assert all(os.path.isfile(lib.abs_path(p)) for p in paths_in(lib).values()), where
        gone = [r[0] for r in lib.conn().execute("SELECT id FROM photos WHERE status='archived'")]
        assert not archive.restore_files(lib, gone)["errors"], where
        assert files_only(fingerprint(root)) == before, where
        lib.close()

    every_cut(copies, prepare, lambda lib, ctx: archive.archive_files(lib, ctx[0]), check)


def test_date_writes_cut_off_at_any_step_can_be_undone(copies):
    def prepare(root):
        messy_drive.build(root)
        src = os.path.join(root, "Archive 2020", "Camera", "P100.jpg")
        for n in (1, 2, 3):
            shutil.copy2(src, os.path.join(root, "Archive 2020", "Camera", f"IMG_2008030{n}.jpg"))
        lib = open_lib(root)
        scan(lib)
        ids = [r[0] for r in lib.conn().execute("SELECT id FROM photos WHERE filename LIKE 'IMG_2008%'")]
        for i in ids:
            lib.conn().execute("UPDATE photos SET taken_at='1999-05-0'||?, date_source='user' WHERE id=?", (1 + i % 9, i))
            datefix.ensure_schema(lib.conn())
            lib.conn().execute("INSERT INTO date_fixes(photo_id, taken_at, fixed_at) VALUES (?, '1999-05-0'||?||'T12:00:00', 'now')", (i, 1 + i % 9))
        lib.conn().commit()
        lib.close()
        return files_only(fingerprint(root))

    def check(root, before, where):
        lib = open_lib(root)
        for r in datefix.runs(lib):
            assert not datefix.undo(lib, r["run"])["errors"], where
        assert files_only(fingerprint(root)) == before, where
        assert all(os.path.isfile(lib.abs_path(p)) for p in paths_in(lib).values()), where
        lib.close()

    every_cut(copies, prepare, lambda lib, ctx: datefix.apply(lib), check)


def cut_at(monkeypatch, at, after):
    """The same for work that replaces and removes files: every such step counts, and every save of the catalog's new preview."""
    n = 0

    def step(real):
        def do(*a, **k):
            nonlocal n
            n += 1
            if n == at and not after:
                raise PowerCut
            out = real(*a, **k)
            if n == at:
                raise PowerCut
            return out
        return do

    for where, names in ((os, ("replace", "rename", "remove")), (safety, ("copy_checked", "to_disk", "move_new")), (crop, ("refresh_row",)), (lineage, ("record", "after"))):
        for name in names:
            monkeypatch.setattr(where, name, step(getattr(where, name)))


@pytest.mark.parametrize("ext", ["jpg", "heic"])
@pytest.mark.parametrize("what", ["crop", "turn", "undo"])
def test_a_crop_or_turn_cut_off_at_any_step_can_be_undone(copies, what, ext):
    name = f"Archive 2020/Camera/PIC1.{ext}"

    def act(lib, pid):
        if what == "crop":
            crop.apply(lib, pid, [0.1, 0.1, 0.8, 0.8])
        elif what == "turn":
            crop.rotate(lib, pid, 1)
        else:
            crop.undo(lib, pid)

    start = copies()
    path = os.path.join(start, *name.split("/"))
    if ext == "heic":
        heic(path, (200, 60, 40))
        with open(path[:-5] + ".aae", "wb") as f:
            f.write(b"how it was edited")
    else:
        shutil.copy2(os.path.join(start, "Archive 2020", "Camera", "P100.jpg"), path)
    lib = open_lib(start)
    scan(lib)
    before = files_only(fingerprint(start))
    pid = next(i for i, p in paths_in(lib).items() if p == name)
    if what == "undo":
        crop.apply(lib, pid, [0.1, 0.1, 0.8, 0.8])
    lib.close()
    gc.collect()

    for after in (False, True):
        for at in range(1, 60):
            root = f"{start}-{after}-{at}"
            shutil.copytree(start, root, ignore=shutil.ignore_patterns("tiles.sqlite-*"))
            where = f"cut {'after' if after else 'before'} step {at}"
            lib = open_lib(root)
            with pytest.MonkeyPatch.context() as m:
                cut_at(m, at, after)
                try:
                    act(lib, pid)
                    through = True
                except PowerCut:
                    through = False
                finally:
                    lib.close()
            gc.collect()
            lib = open_lib(root)
            crop.finish_changes(lib)  # as when the library opens
            assert not crop.finish_changes(lib), where
            now = files_only(fingerprint(root))
            here = paths_in(lib)[pid]
            assert os.path.isfile(lib.abs_path(here)), where
            if now != before:
                assert crop.last_crop(lib, pid), f"{where}: the picture changed and nothing offers to put it back"
            if crop.last_crop(lib, pid):
                crop.undo(lib, pid)
            assert files_only(fingerprint(root)) == before, where
            assert paths_in(lib)[pid] == name, where
            row = lib.conn().execute("SELECT thumb, width, height FROM photos WHERE id=?", (pid,)).fetchone()
            assert os.path.isfile(os.path.join(lib.lib_dir, *row["thumb"].split("/"))), where
            assert not [n for n in os.listdir(os.path.join(lib.lib_dir, "plans")) if n.endswith(".json") and "started" in open(
                os.path.join(lib.lib_dir, "plans", n)).read()], where
            lib.close()
            shutil.rmtree(root, ignore_errors=True)
            if through:
                assert at >= 4
                break
        else:
            raise AssertionError("it never got through")


# ------------------------------------------------------------------ things that go wrong
def test_undo_works_without_the_plan_and_with_a_line_cut_short(copies):
    root = copies()
    before = files_only(fingerprint(root))
    lib = open_lib(root)
    p, _ = sort(lib, layout="year_month")
    plans = os.path.join(lib.lib_dir, "plans")
    os.remove(os.path.join(plans, f"reorganize-{p['run']}.json"))
    with open(os.path.join(plans, f"undo-reorganize-{p['run']}.jsonl"), "a") as f:
        f.write('{"id": 3, "from": "Archive 20')
    assert reorganize.runs(lib)[0]["moved"] == len(p["moves"])
    assert not run(lib, p["run"], undo=True).result["errors"]
    assert files_only(fingerprint(root)) == before
    assert reorganize.runs(lib)[0]["undone"]


def test_an_undo_that_left_files_behind_can_be_tried_again(copies):
    root = copies()
    before = files_only(fingerprint(root))
    lib = open_lib(root)
    p, _ = sort(lib, layout="year_month")
    m = p["moves"][0]
    blocker = lib.abs_path(m["from"])
    os.makedirs(os.path.dirname(blocker), exist_ok=True)
    with open(blocker, "wb") as f:
        f.write(b"new file with the old name")
    job = run(lib, p["run"], undo=True)
    assert len(job.result["errors"]) == 1 and not reorganize.runs(lib)[0]["undone"]
    with open(blocker, "rb") as f:
        assert f.read() == b"new file with the old name"  # never overwritten
    os.remove(blocker)
    assert not run(lib, p["run"], undo=True).result["errors"]
    assert files_only(fingerprint(root)) == before


def test_no_list_of_the_drive_no_sort(copies, monkeypatch):
    root = copies()
    before = fingerprint(root)
    lib = open_lib(root)

    def full(*_a, **_k):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(safety, "take_census", full)
    p, job = sort(lib)
    assert job.ctl.state == "failed" and fingerprint(root) == before
    monkeypatch.undo()
    assert reorganize.Reorganizer(lib, p["run"])  # the preview can still be used


def test_a_file_that_vanishes_during_a_sort_is_reported(copies, monkeypatch):
    root = copies()
    lib = open_lib(root)
    real, victim = reorganize._rmdirs_up, os.path.join(root, "Archive 2020", "Tax", "2011", "return.pdf")

    def rm(*a):
        if os.path.exists(victim):
            os.remove(victim)
        return real(*a)

    monkeypatch.setattr(reorganize, "_rmdirs_up", rm)
    _, job = sort(lib)
    assert job.result["lost"] == ["Archive 2020/Tax/2011/return.pdf"] and job.result["error_id"]


def test_a_file_that_vanishes_during_an_undo_is_reported(copies, monkeypatch):
    root = copies()
    lib = open_lib(root)
    p, _ = sort(lib)
    real, victim = reorganize._rmdirs_up, os.path.join(root, "Archive 2020", "Tax", "2011", "return.pdf")

    def rm(*a):
        if os.path.exists(victim):
            os.remove(victim)
        return real(*a)

    monkeypatch.setattr(reorganize, "_rmdirs_up", rm)
    job = run(lib, p["run"], undo=True)
    assert job.result["lost"] == ["Archive 2020/Tax/2011/return.pdf"] and job.result["error_id"]
    assert job.result["moved"] == len(p["moves"]), "everything else is back"
    assert not [n for n in os.listdir(os.path.join(lib.lib_dir, "plans")) if n.startswith("undo-check-")]


def test_an_undo_looks_at_the_whole_drive_and_a_full_drive_doesnt_stop_it(copies, monkeypatch):
    root = copies()
    before = files_only(fingerprint(root))
    lib = open_lib(root)
    p, _ = sort(lib)
    job = run(lib, p["run"], undo=True)
    assert job.result["lost"] == [] and job.result["checked"] == len(files_only(before)) - sum(k.endswith("Thumbs.db") for k in before)
    p, _ = sort(lib)

    def full(*_a):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(safety, "take_census", full)
    assert not run(lib, p["run"], undo=True).result["errors"]
    assert files_only(fingerprint(root)) == before


def test_a_mac_note_and_a_picasa_file_go_along(tmp_path, monkeypatch):
    monkeypatch.setenv("FAMILYPHOTOS_DATA", str(tmp_path / "appdata"))
    root = str(tmp_path / "drive")
    for n, (folder, name, when) in enumerate((("Lake", "a.jpg", "2009:07:04"), ("Lake", "b.jpg", "2009:07:05"), ("Mixed", "c.jpg", "2010:01:01"),
                                              ("Mixed", "d.jpg", "2011:01:01"))):
        _img(os.path.join(root, folder, name), (50 * n + 40, 90, 120), size=(320, 240), exif_date=when + " 10:00:00")
        with open(os.path.join(root, folder, "._" + name), "wb") as f:
            f.write(b"mac " + name.encode())
    for folder in ("Lake", "Mixed"):
        with open(os.path.join(root, folder, ".picasa.ini"), "w") as f:
            f.write(f"[{folder}]\nstar=yes\n")
    before = files_only(fingerprint(root))
    lib = Library.create(root, os.path.join(root, drives.LIB_DIR), "Test", "vol-1", "drive")
    scan(lib)
    p, job = sort(lib, layout="year")
    assert not job.result["errors"]
    now = files_only(fingerprint(root))
    for new in ("2009/._a.jpg", "2009/._b.jpg", "2009/.picasa.ini", "2010/._c.jpg", "2011/._d.jpg"):
        assert f"Photos/{new}" in now, sorted(now)
    assert "Mixed/.picasa.ini" in now, "its photos went to two places: it stays"
    assert not run(lib, p["run"], undo=True).result["errors"]
    assert files_only(fingerprint(root)) == before


def test_a_long_path_still_fits_in_the_archive(copies, monkeypatch):
    root = copies()
    before = files_only(fingerprint(root))
    lib = open_lib(root)
    pid, path = max(paths_in(lib).items(), key=lambda x: len(x[1]))
    base = archive.archive_rel(lib)
    room = len(os.path.abspath(root)) + 1
    monkeypatch.setattr(archive, "MAX_PATH", room + len(f"{base}/{path}") - 1)  # just too long
    assert archive.archive_files(lib, [pid])["archived"] == 1
    assert paths_in(lib)[pid] == f"{base}/Long names/{pid}/{path.rsplit('/', 1)[1]}"
    assert not archive.restore_files(lib, [pid])["errors"]
    assert files_only(fingerprint(root)) == before
    monkeypatch.setattr(archive, "MAX_PATH", room + 20)  # no room at all: refused, with nothing moved
    r = archive.archive_files(lib, [pid])
    assert r["archived"] == 0 and "too long" in r["errors"][0]["error"]
    assert files_only(fingerprint(root)) == before and paths_in(lib)[pid] == path


@pytest.mark.parametrize("name", ["a.jpg", "Ünï 名.jpg"])
def test_a_move_never_replaces_a_file(tmp_path, name):
    a, b = tmp_path / name, tmp_path / ("b " + name)
    a.write_bytes(b"one")
    b.write_bytes(b"two")
    with pytest.raises(FileExistsError):
        safety.move_new(str(a), str(b))
    assert a.read_bytes() == b"one" and b.read_bytes() == b"two"


def test_a_bad_backup_stops_the_change(tmp_path, monkeypatch):
    a = tmp_path / "a.jpg"
    a.write_bytes(b"x" * 5000)
    monkeypatch.setattr(safety.shutil, "copy2", lambda s, d: open(d, "wb").write(b"x" * 4999 + b"y"))
    with pytest.raises(OSError):
        safety.copy_checked(str(a), str(tmp_path / "b.jpg"))


# ------------------------------------------------------------------ folder names and work
def test_the_first_folder_is_never_forgotten(copies):
    root = copies()
    lib = open_lib(root)
    first = {i: p for i, p in paths_in(lib).items()}
    for layout in ("year_month", "year", "year_folder"):
        sort(lib, layout=layout, work="move")
    moved = [i for i, p in paths_in(lib).items() if p != first[i]]
    assert len(moved) > 8
    assert all(lineage.origin(lib, i)["orig_path"] == first[i] for i in moved)
    party = [i for i, p in first.items() if "Garden Party" in p]
    for i in party:  # found by the event's name although the folder is gone
        assert lib.conn().execute("SELECT 1 FROM photo_tags pt JOIN tags t ON t.id=pt.tag_id WHERE pt.photo_id=? AND t.name='Garden Party'", (i,)).fetchone()
    # and the whole first folder structure, documents too, is on the drive in a list of its own
    lists = sorted(n for n in os.listdir(os.path.join(lib.lib_dir, "plans")) if n.startswith("before-"))
    seen = safety.read_census(os.path.join(lib.lib_dir, "plans", lists[0]))
    assert set(first.values()) <= set(seen) and "Archive 2020/Mail/old.pst" in seen


def test_photos_that_belong_to_work_stay_with_it(copies):
    root = copies()
    lib = open_lib(root)
    p = reorganize.plan(lib, {"dest": "Photos"})
    moved = {m["from"] for m in p["moves"]}
    assert not any(x in f for f in moved for x in ("Acme Radio", "News_files", "VIDEO_TS", ".photolibrary")), moved
    assert p["left_work"] == 6 and "Archive 2020/Acme Radio/Site survey" in p["work_folders"]
    assert any("Garden Party" in f for f in moved)
    assert reorganize.plan(lib, {"dest": "Photos", "work": "move"})["left_work"] == 4  # sets that a program reads stay whole either way


def test_a_folder_full_of_documents_is_never_touched_until_somebody_says_so(copies, monkeypatch):
    root = copies()
    lib = open_lib(root)
    monkeypatch.setattr(reorganize, "ARCHIVE_DOCS", 2)
    p = reorganize.plan(lib, {"dest": "Photos"})
    assert p["kept"] == ["Archive 2020"] and not p["moves"] and p["left_kept"] > 8
    assert not reorganize.plan(lib, {"dest": "Archive 2020/Pictures"})["moves"]  # nor when sorting into it
    p = reorganize.plan(lib, {"dest": "Photos", "loose": ["Archive 2020"], "keep": ["Archive 2020/Pictures"]})
    froms = {m["from"] for m in p["moves"]}
    assert froms and not any(f.startswith("Archive 2020/Pictures/") for f in froms)
    run(lib, p["run"])
    # sorting that runs by itself keeps to it too
    ids = {i for i, x in paths_in(lib).items() if x.startswith("Archive 2020/Pictures/")}
    assert ids and not reorganize.plan(lib, reorganize.saved_options(lib), ids=ids)["moves"]


@pytest.mark.parametrize("folder,others,stays", [
    ("Work/Survey", {"Work/Survey": ["report.docx"]}, True), ("Work/CAD", {"Work/CAD": ["box.iam"]}, True),
    ("Work/images", {"Work": ["report.docx"]}, True), ("Site/images", {"Site": ["index.html"]}, True),
    ("Pictures/Trip", {"Pictures": ["list.pdf"]}, False), ("Trip", {"Trip": ["~$x.docx"]}, False),
    ("Mac/iPhoto Library/2009", {}, True), ("Mac/iPhoto Library.photolibrary/Masters", {}, True),
    ("Phone/MobileSync/Backup/ab", {}, True), ("Locked", {"Locked": None}, True), ("", {"": ["a.docx"]}, False),
])
def test_what_belongs_to_work(folder, others, stays):
    assert safety.WorkFolders(lambda f: others.get(f, [])).belongs(folder) is stays


def test_nothing_is_taken_out_of_an_apple_library_even_when_sorting_into_the_folder_around_it(copies):
    lib = open_lib(copies())
    p = reorganize.plan(lib, {"dest": "Archive 2020", "work": "move"})
    assert p["moves"] and not any(".photolibrary" in m["from"] for m in p["moves"])
    pid = next(i for i, x in paths_in(lib).items() if "VIDEO_TS" in x)
    assert "A DVD stops working" in archive.archive_files(lib, [pid])["errors"][0]["error"]
    assert dupes.delete_files(lib, [pid])["deleted"] == 0


def test_undo_works_with_a_library_made_anew(copies):
    root = copies()
    before = files_only(fingerprint(root))
    lib = open_lib(root)
    p, _ = sort(lib)
    lib.close()
    for ext in ("", "-wal", "-shm"):
        f = os.path.join(root, drives.LIB_DIR, "catalog.sqlite" + ext)
        if os.path.exists(f):
            os.remove(f)
    for scanned in (False, True):  # right away, or after the photos were read in again under other numbers
        lib = Library.create(root, os.path.join(root, drives.LIB_DIR), "Test", "vol-1", "drive")
        if scanned:
            p, _ = sort(lib)
            lib.conn().execute("PRAGMA foreign_keys=OFF")
            lib.conn().execute("UPDATE photos SET id=id+5000")
            lib.conn().commit()
        assert not run(lib, p["run"], undo=True).result["errors"]
        assert files_only(fingerprint(root)) == before
        scan(lib)


# ------------------------------------------------------------------ deleting copies
def _copy_of(root, rel, new, change=None):
    src, dst = os.path.join(root, *rel.split("/")), os.path.join(root, *new.split("/"))
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    data = bytearray(open(src, "rb").read())
    if change:
        data[change:change + 40000] = b"\0" * 40000
    with open(dst, "wb") as f:
        f.write(data)


def test_a_copy_damaged_in_the_middle_never_costs_the_good_one(copies):
    root = copies()
    big = os.path.join(root, "Archive 2020", "Phone", "big.jpg")
    with open(os.path.join(root, "Archive 2020", "Phone", "IMG_7.jpg"), "rb") as f:
        head = f.read()
    with open(big, "wb") as f:
        f.write(head[:-2] + os.urandom(400_000) + b"\xff\xd9")
    _copy_of(root, "Archive 2020/Phone/big.jpg", "Copies/big.jpg", change=200_000)
    _copy_of(root, "Archive 2020/Phone/big.jpg", "Copies/big too.jpg")
    lib = open_lib(root)
    scan(lib)
    ids = {p: i for i, p in paths_in(lib).items()}
    good, bad, same = ids["Archive 2020/Phone/big.jpg"], ids["Copies/big.jpg"], ids["Copies/big too.jpg"]
    r = dupes.delete_files(lib, [good], keep_id=bad)
    assert r["deleted"] == 0 and "damaged" in r["errors"][0]["error"] and os.path.exists(big)
    assert dupes.delete_files(lib, [same], keep_id=good)["deleted"] == 1


def test_a_live_photos_only_clip_is_not_deleted_with_a_copy(copies):
    root = copies()
    _copy_of(root, "Archive 2020/Phone/IMG_7.jpg", "Copies/IMG_7.jpg")
    messy_drive._put(root, "Copies/IMG_7.MOV", b"clip" * 500)
    lib = open_lib(root)
    scan(lib)
    ids = {p: i for i, p in paths_in(lib).items()}
    r = lib.conn().execute("SELECT * FROM photos WHERE id=?", (ids["Copies/IMG_7.jpg"],)).fetchone()
    from familyphotos import livephotos
    if livephotos.companions(lib, r["path"]):
        assert dupes.delete_files(lib, [r["id"]], keep_id=ids["Archive 2020/Phone/IMG_7.jpg"])["deleted"] == 0
    assert os.path.exists(os.path.join(root, "Copies", "IMG_7.MOV"))


def test_the_day_a_computer_was_copied_is_no_photos_date():
    from familyphotos import foldernames, metadata

    assert metadata.date_from_folder("2020-3-9 PC Data/Pictures/Lake House") is None
    assert metadata.folder_date("2020-3-9 PC Data/Pictures/2009-08-10 Canyon 2") == (2009, 8, 10)
    assert metadata.folder_date("Pictures/2008 - Maybe - Lake") is None
    assert foldernames.names("2020-3-9 PC Data/Pictures/Lake House") == ["Lake House"]


def test_a_hidden_photo_leaves_the_lists_and_undo_files(copies):
    root = copies()
    lib = open_lib(root)
    p, _ = sort(lib)
    m = p["moves"][0]
    plans = os.path.join(lib.lib_dir, "plans")
    safety.forget(plans, {m["from"], m["to"]})
    for n in os.listdir(plans):
        full = os.path.join(plans, n)
        text = json.dumps(safety.read_census(full)) if n.endswith(".gz") else open(full, encoding="utf-8").read()
        assert json.dumps(m["from"]) not in text and json.dumps(m["to"]) not in text, n
    assert len(reorganize._undo_lines(lib, p["run"])) == len(p["moves"]) - 1


# ------------------------------------------------------------------ no new way to lose a file slips in
# how often each part of the app may remove, replace or move files. Each was looked at: temporary files, previews, the app's
# own files, or a family file whose backup or journal comes first. A change here needs the same look (docs/data-safety.md).
ALLOWED = json.load(open(os.path.join(os.path.dirname(__file__), "file_changes_allowed.json"), encoding="utf-8"))
RISKY = {("os", x) for x in ("remove", "unlink", "rename", "renames", "replace", "rmdir", "removedirs", "truncate")} | {
    ("shutil", "rmtree"), ("shutil", "move")}


def _risky_calls():
    pkg = os.path.dirname(os.path.abspath(reorganize.__file__))
    found = {}
    for name in sorted(os.listdir(pkg)):
        if not name.endswith(".py"):
            continue
        with open(os.path.join(pkg, name), encoding="utf-8") as f:
            tree = ast.parse(f.read())
        n = Counter()
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and (node.value.id, node.attr) in RISKY:
                n[f"{node.value.id}.{node.attr}"] += 1
            if isinstance(node, ast.ImportFrom) and node.module in ("os", "shutil"):
                assert not any((node.module, a.name) in RISKY for a in node.names), f"{name}: call it as {node.module}.x"
        if n:
            found[name] = dict(sorted(n.items()))
    return found


def test_every_place_that_can_remove_a_file_was_looked_at():
    assert _risky_calls() == ALLOWED, "A new call removes, replaces or moves files. Use safety.move_new, or look at it and update the list."


def test_the_catalog_survives_a_cut(copies):
    root = copies()
    lib = open_lib(root)
    sort(lib)
    lib.close()
    c = sqlite3.connect(os.path.join(root, drives.LIB_DIR, "catalog.sqlite"))
    assert c.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    c.close()

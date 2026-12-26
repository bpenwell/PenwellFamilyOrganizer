"""A DVD that is on the drive twice goes as a whole or not at all (discs.py)."""
import os
import shutil

import pytest

from familyphotos import archive, discs, dupes, labels, samefolders

from .messy_drive import files_only, fingerprint
from .test_app import scan
from .test_drive_safety import PowerCut, copies, open_lib, paths_in, ready  # noqa: F401  (fixtures)

A, B = "Videos/2010 Dance", "Videos/2010 Dance Part 2"
FILES = {"VIDEO_TS/VIDEO_TS.IFO": b"menu" * 90, "VIDEO_TS/VTS_01_0.BUP": b"list" * 50, "VIDEO_TS/VTS_01_1.VOB": b"one" * 90000,
         "VIDEO_TS/VTS_01_2.VOB": b"two" * 40000, "ARABESK/MENU.XML": b"<menu/>"}


def write(root, rel, data):
    p = os.path.join(root, *rel.split("/"))
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "wb") as f:
        f.write(data)


def burn(root, folder):
    for rel, data in FILES.items():
        write(root, f"{folder}/{rel}", data)
    os.makedirs(os.path.join(root, *folder.split("/"), "AUDIO_TS"))


@pytest.fixture()
def root(copies):  # noqa: F811
    root = copies()
    burn(root, A)
    burn(root, B)
    return root


def opened(root):
    lib = open_lib(root)
    scan(lib)
    return lib


def on(lib, folder, n=1):
    return lib.conn().execute("SELECT id FROM photos WHERE path LIKE ?", (f"{folder}/VIDEO_TS/VTS_01_{n}.VOB",)).fetchone()[0]


def go(lib, action="archive"):
    ids = discs.look(lib, on(lib, B), on(lib, A))["ids"]
    job = dupes.Deleter(lib, [(ids, on(lib, A))], action, disc=True)
    job._run()
    return job.result


def test_the_page_knows_which_files_are_part_of_a_dvd(root):
    sets = [g for g in dupes.find_groups(opened(root), include_similar=False)["groups"] if "Dance" in g["items"][0]["path"]]
    assert len(sets) == 2  # both parts of the video
    for g in sets:
        assert {i["part_of"] for i in g["items"]} == {"a DVD"} and {i["disc_kind"] for i in g["items"]} == {"DVD"} and not g["safe"]
        assert {i["disc"] for i in g["items"]} == {f"{A}/VIDEO_TS".lower(), f"{B}/VIDEO_TS".lower()}


def test_look_says_what_would_go(root):
    lib = opened(root)
    d = discs.look(lib, on(lib, B), on(lib, A))
    assert (d["folder"], d["keep_folder"], d["files"], d["bytes"]) == (B, A, 5, sum(map(len, FILES.values())))
    assert d["ids"] == sorted([on(lib, B, 1), on(lib, B, 2)])


def test_archived_whole_and_put_back_whole_from_any_of_its_videos(root):
    lib = opened(root)
    before, rows = files_only(fingerprint(root)), paths_in(lib)
    lib.conn().execute("INSERT INTO stories (target, target_key, body, updated_at) VALUES ('photo', ?, 'Her solo', '')", (rows[on(lib, B)],))
    lib.conn().commit()
    r = go(lib)
    assert (r["archived"], r["errors"]) == (2, [])
    assert not os.path.exists(os.path.join(root, B)) and os.path.isfile(lib.abs_path(f"{archive.archive_rel(lib)}/{B}/VIDEO_TS/VIDEO_TS.IFO"))
    after = files_only(fingerprint(root))
    assert {k: v for k, v in before.items() if not k.startswith(B + "/")} == {k: v for k, v in after.items() if "_PhotoLibrary" not in k}
    assert lib.conn().execute("SELECT target_key FROM stories WHERE body='Her solo'").fetchone()[0] == rows[on(lib, A)]
    gone = [x[0] for x in lib.conn().execute("SELECT id FROM photos WHERE status='archived'")]
    assert archive.restore_files(lib, gone[:1]) == {"restored": 2, "errors": []}
    assert files_only(fingerprint(root)) == before and paths_in(lib) == rows


def test_deleted_for_good_with_its_menus(root):
    lib = opened(root)
    before = files_only(fingerprint(root))
    r = go(lib, "delete")
    assert (r["deleted"], r["errors"], r["freed"]) == (2, [], sum(map(len, FILES.values())))
    assert {k: v for k, v in before.items() if not k.startswith(B + "/")} == files_only(fingerprint(root))
    assert not os.path.exists(lib.abs_path(f"{archive.archive_rel(lib)}/{B}"))


def test_deleting_from_the_archive_later_takes_the_menus_with_the_last_video(root):
    lib = opened(root)
    one, two = on(lib, B, 1), on(lib, B, 2)
    go(lib)
    menu = lib.abs_path(f"{archive.archive_rel(lib)}/{B}/VIDEO_TS/VIDEO_TS.IFO")
    dupes.delete_files(lib, [one])
    assert os.path.isfile(menu)
    dupes.delete_files(lib, [two])
    assert not os.path.exists(menu)


@pytest.mark.parametrize("change", ["byte", "menu size", "only here", "scanned long ago"])
@pytest.mark.parametrize("action", ["archive", "delete"])
def test_nothing_goes_when_anything_differs(root, change, action):
    lib = opened(root)
    ids, keep = sorted([on(lib, B, 1), on(lib, B, 2)]), on(lib, A)
    if change == "byte":  # in the middle, where the quick fingerprint of the scan doesn't look
        with open(os.path.join(root, A, "VIDEO_TS", "VTS_01_1.VOB"), "r+b") as f:
            f.seek(135000)
            f.write(b"!")
    elif change == "menu size":
        write(root, f"{A}/VIDEO_TS/VIDEO_TS.IFO", b"other")
    elif change == "only here":
        write(root, f"{B}/VIDEO_TS/VTS_02_0.IFO", b"more")
    else:
        lib.conn().execute("DELETE FROM photos WHERE id=?", (on(lib, A, 2),))
        lib.conn().commit()
    before = files_only(fingerprint(root))
    job = dupes.Deleter(lib, [(ids, keep)], action, disc=True)
    job._run()
    assert not job.result["archived"] and not job.result["deleted"] and len(job.result["errors"]) == 2
    assert files_only(fingerprint(root)) == before


def test_other_files_beside_the_dvd_stay(root):
    write(root, f"{B}/Program.pdf", b"who danced")
    lib = opened(root)
    before = files_only(fingerprint(root))
    assert discs.look(lib, on(lib, B), on(lib, A))["folder"] == f"{B}/VIDEO_TS"
    r = go(lib)
    assert r["archived"] == 2 and sorted(os.listdir(os.path.join(root, B))) == ["ARABESK", "AUDIO_TS", "Program.pdf"]
    gone = [x[0] for x in lib.conn().execute("SELECT id FROM photos WHERE status='archived'")]
    assert archive.restore_files(lib, gone)["restored"] == 2
    assert files_only(fingerprint(root)) == before


def test_only_one_dvd_or_a_folder_outside_the_library_stays(root):
    lib = opened(root)
    with pytest.raises(discs.Stays):
        discs.look(lib, on(lib, B, 1), on(lib, B, 2))
    with pytest.raises(discs.Stays):
        discs.look(lib, on(lib, B), next(iter(i for i, p in paths_in(lib).items() if "VIDEO_TS" not in p)))
    with pytest.raises(discs.Stays, match="aren't in|isn't in|library"):
        discs.look(lib, on(lib, B), on(lib, A), is_outside=lambda p: p.startswith(B))


@pytest.mark.parametrize("after", [False, True])
@pytest.mark.parametrize("back", [False, True])
def test_a_dvd_cut_off_at_any_step_stays_in_one_piece(root, after, back):
    lib = opened(root)
    before, rows = files_only(fingerprint(root)), paths_in(lib)
    ids = sorted([on(lib, B, 1), on(lib, B, 2)])
    keep = on(lib, A)
    if back:
        go(lib)
    real = os.rename

    def cut(a, b):
        if after:
            real(a, b)
        raise PowerCut

    with pytest.MonkeyPatch.context() as m:
        m.setattr(os, "rename", cut)
        with pytest.raises(PowerCut):
            if back:
                archive.restore_files(lib, ids)
            else:
                discs.take_out(lib, ids, keep, "archive")
    lib.close()
    lib = open_lib(root)
    archive.finish_moves(lib)  # as when the library opens
    assert all(os.path.isfile(lib.abs_path(p)) for p in paths_in(lib).values())
    assert not archive.restore_files(lib, ids)["errors"]
    assert files_only(fingerprint(root)) == before and paths_in(lib) == rows


def test_a_delete_cut_off_half_way_never_touches_the_one_that_stays(root):
    lib = opened(root)
    ids, keep = sorted([on(lib, B, 1), on(lib, B, 2)]), on(lib, A)
    kept = {k: v for k, v in files_only(fingerprint(root)).items() if not k.startswith(B + "/")}
    real, n = os.remove, 0

    def cut(p, *a, **kw):
        nonlocal n
        n += "VTS_01" in str(p)
        if n > 1:
            raise PowerCut
        return real(p, *a, **kw)

    with pytest.MonkeyPatch.context() as m:
        m.setattr(os, "remove", cut)
        with pytest.raises(PowerCut):
            discs.take_out(lib, ids, keep, "delete")
    lib.close()
    lib = open_lib(root)
    left = [x[0] for x in lib.conn().execute("SELECT id FROM photos WHERE status='archived'")]
    assert len(left) == 1 and not dupes.delete_files(lib, left)["errors"]
    assert files_only(fingerprint(root)) == kept


def test_the_drive_is_only_read_while_looking(root):
    lib = opened(root)
    before = fingerprint(root)
    discs.look(lib, on(lib, B), on(lib, A))
    assert fingerprint(root) == before


def test_duplicate_folders_leaves_dvds_to_duplicates(root):
    lib = opened(root)
    job = samefolders.Compare(lib, A, B)
    job._run()
    assert job.result["in_disc"] == 2 and job.result["sets"] == [] and job.result["b_stay"] == 5


def test_a_dvd_at_the_top_of_the_drive(root):
    shutil.copytree(os.path.join(root, A, "VIDEO_TS"), os.path.join(root, "VIDEO_TS"))
    lib = opened(root)
    keep = lib.conn().execute("SELECT id FROM photos WHERE path='VIDEO_TS/VTS_01_1.VOB'").fetchone()[0]
    with pytest.raises(discs.Stays):  # ARABESK is only in the other one
        discs.look(lib, on(lib, B), keep)
    d = discs.look(lib, keep, on(lib, B))
    assert d["folder"] == "VIDEO_TS" and d["files"] == 4
    assert discs.take_out(lib, d["ids"], on(lib, B), "archive")["archived"] == 2 and not os.path.exists(os.path.join(root, "VIDEO_TS"))
    assert labels.outside(lib)

"""Copy drive with labels on folders: only the ticked ones go, and nothing on the copy says what stayed."""
import json
import os

from familyphotos import archive, claude_tags, clone, clone_update, drives, lineage, ownfolders, secondcheck
from familyphotos.catalog import now

from .test_app import call, env, lib, scan  # noqa: F401
from .test_clone import _files, _run, _two_drives
from .test_clone_update import THEN, _open, _photo
from .test_manage import base  # noqa: F401

SECRET = ("quillhouse", "wrenchson", "gutterfix", "tarnbridge", "boilerplate-77")  # words that are only about the house


def _id(lib, rel):  # noqa: F811
    return lib.conn().execute("SELECT id FROM photos WHERE path=?", (rel,)).fetchone()[0]


def _house(lib, env):  # noqa: F811
    """Two photos in a Property folder, with everything the app can know about them, and a third one in the archive."""
    for n, color in (("Boilerplate-77.jpg", "red"), ("Roof.jpg", "blue"), ("Old roof.jpg", "green")):
        _photo(env, f"Quillhouse/Repairs/{n}", color)
    with open(os.path.join(env, "Quillhouse/Repairs/Boilerplate-77.xmp"), "w") as f:
        f.write("gutterfix")
    with open(os.path.join(env, "Quillhouse/Repairs/quote.pdf"), "wb") as f:
        f.write(b"gutterfix" * 4000)
    scan(lib)
    ids = [_id(lib, f"Quillhouse/Repairs/{n}") for n in ("Boilerplate-77.jpg", "Roof.jpg", "Old roof.jpg")]
    c = lib.conn()
    for i in ids:
        lib.set_tag(i, "People", "Pat Wrenchson", "user", 1.0, "ok", note="gutterfix")
        lib.set_tag(i, "Keywords", "Gutterfix", "user", 1.0, "ok")
    c.execute("INSERT OR REPLACE INTO people(name, birth_date, notes) VALUES ('Pat Wrenchson', '1970-01-01', 'does gutterfix')")
    c.execute("INSERT INTO stories(target, target_key, body, created_at) VALUES ('person', 'Pat Wrenchson', 'gutterfix', ?)", (now(),))
    c.execute("INSERT INTO stories(target, target_key, body, created_at) VALUES ('photo', 'Quillhouse/Repairs/Roof.jpg', 'gutterfix', ?)", (now(),))
    c.commit()
    claude_tags.this_is(lib, ids[:2], "Quillhouse", "Tarnbridge", cues="gutterfix")
    lineage.record(lib, ids[0], "sorted", "Quillhouse/Repairs/Boilerplate-77.jpg")
    with open(os.path.join(lib.lib_dir, "claude-tags", "one.json"), "w") as f:
        json.dump({"photos": [{"path": "Quillhouse/Repairs/Roof.jpg"}]}, f)
    assert archive.archive_files(lib, [ids[2]])
    ownfolders.set_label(lib, "Quillhouse", "Property")
    return ids


def _leaks(root):
    out = []
    for rel in _files(root):
        with open(os.path.join(root, rel), "rb") as f:
            data = f.read().lower()
        out += [(w, rel) for w in SECRET if w.encode() in data or w in rel.lower()]
    return out


def _paths(lib):  # noqa: F811
    return {r[0] for r in lib.conn().execute("SELECT path FROM photos WHERE status NOT IN ('missing','archived')")}


def _made(lib, gift, **kw):  # noqa: F811
    c = lib.conn()
    c.execute("UPDATE photos SET added_at='2019-06-01T00:00:00'")
    c.commit()
    st = _run(lib, gift, **kw)
    assert st.result["finished"], st.result
    m = os.path.join(gift, drives.LIB_DIR, "library.json")
    info = json.load(open(m))
    json.dump({**info, "cloned_at": THEN}, open(m, "w"))
    return st


def _update(lib, gift, going):  # noqa: F811
    t = next(x for x in clone.targets(lib) if x["root"] == os.path.abspath(gift))
    u = clone_update.Updater(lib, t, going).start()
    u.thread.join(60)
    assert u.result["finished"], u.result
    return u


def test_only_the_ticked_labels_go_and_nothing_tells_of_the_others(lib, env, tmp_path, monkeypatch):  # noqa: F811
    gift = _two_drives(env, tmp_path, monkeypatch)
    _house(lib, env)
    # with the archive, and with every other file on the drive ticked too
    others = [o["name"] for o in clone.make_plan(lib, look=True).others.values()]
    st = _run(lib, gift, going=["Family"], include_archive=True, extras=others)
    assert st.result["finished"], st.result
    assert st.result["left"]["apart"] >= 2 and st.result["left"]["labels"] == ["Property"]
    assert not _leaks(gift)
    copy = _open(gift)
    assert _paths(copy) == {p for p in _paths(lib) if not p.startswith("Quillhouse")}
    assert ownfolders.used(copy) == [] and copy.info["labels"] == ["Family"]
    assert copy.conn().execute("PRAGMA foreign_key_check").fetchall() == []
    # this drive still has all of it
    assert "Quillhouse/Repairs/Roof.jpg" in _paths(lib) and ownfolders.used(lib) == ["Family", "Property"]
    copy.close()


def test_another_label_goes_with_its_folders(lib, env, tmp_path, monkeypatch):  # noqa: F811
    gift = _two_drives(env, tmp_path, monkeypatch)
    _house(lib, env)
    assert _run(lib, gift, going=["Property"]).result["finished"]
    copy = _open(gift)
    assert _paths(copy) == {p for p in _paths(lib) if p.startswith("Quillhouse")}
    assert ownfolders.Places(copy).label("Quillhouse/Repairs") == "Property"
    assert copy.conn().execute("SELECT 1 FROM people WHERE name='Pat Wrenchson'").fetchone()
    copy.close()


def test_the_page_gets_each_label_by_itself(lib, env):  # noqa: F811
    assert clone._measured(lib, clone.make_plan(lib, look=True))["labels"] == []
    _house(lib, env)
    m = clone._measured(lib, clone.make_plan(lib, include_archive=True, look=True))
    of = {x["name"]: x for x in m["labels"]}
    assert set(of) == {"Family", "Property"}
    assert of["Family"]["files"] + of["Property"]["files"] == m["files"]
    assert sum(x["bytes"] for x in m["labels"]) + m["rest"] == m["bytes"]
    quick = clone._by_label(lib, clone._catalog_by_label(lib))
    assert {x["name"]: x["files"] for x in quick["labels"]} == {k: v["files"] for k, v in of.items()}


def test_an_unfinished_copy_is_picked_up_with_fewer_labels(lib, env, tmp_path, monkeypatch):  # noqa: F811
    gift = _two_drives(env, tmp_path, monkeypatch)
    _house(lib, env)
    real = clone.Cloner._catalog
    monkeypatch.setattr(clone.Cloner, "_catalog", lambda self, *a: (_ for _ in ()).throw(clone.CantClone("cut off")))
    _run(lib, gift, going=["Family", "Property"])
    assert _leaks(gift)
    t = next(x for x in clone.targets(lib) if x["root"] == os.path.abspath(gift))
    assert t["resume"] and t["resume_with"]["labels"] == ["Family", "Property"]
    monkeypatch.setattr(clone.Cloner, "_catalog", real)
    assert _run(lib, gift, going=["Family"]).result["finished"]
    assert not _leaks(gift)


def test_an_update_keeps_to_the_labels_and_brings_what_changed_label(lib, env, tmp_path, monkeypatch):  # noqa: F811
    gift = _two_drives(env, tmp_path, monkeypatch)
    ids = _house(lib, env)
    _made(lib, gift, going=["Family"])
    _photo(env, "Quillhouse/Repairs/Gutterfix 2.jpg", "yellow")
    _photo(env, "Pictures/Party/New.jpg", "purple")
    scan(lib)
    news = clone_update.whats_new(lib, gift).summary()
    assert news["going"] == ["Family"]
    assert {x["name"]: x["files"] for x in news["labels"]}["Family"] == 1
    _update(lib, gift, news["going"])
    assert not _leaks(gift)
    copy = _open(gift)
    assert "Pictures/Party/New.jpg" in _paths(copy)
    copy.close()
    # a sunset from the house is moved to the family's photos: old as it is, it goes along now
    os.makedirs(os.path.join(env, "Pictures/Sunsets"))
    os.rename(os.path.join(env, "Quillhouse/Repairs/Roof.jpg"), os.path.join(env, "Pictures/Sunsets/Roof.jpg"))
    c = lib.conn()
    c.execute("UPDATE photos SET path='Pictures/Sunsets/Roof.jpg', folder='Pictures/Sunsets' WHERE id=?", (ids[1],))
    c.commit()
    _update(lib, gift, ["Family"])
    copy = _open(gift)
    assert "Pictures/Sunsets/Roof.jpg" in _paths(copy) and not any("Quillhouse" in p for p in _paths(copy))
    copy.close()
    # and with Property ticked, the rest of the house does too, under its label
    _update(lib, gift, ["Family", "Property"])
    copy = _open(gift)
    assert {"Quillhouse/Repairs/Boilerplate-77.jpg", "Quillhouse/Repairs/Gutterfix 2.jpg"} <= _paths(copy)
    assert ownfolders.Places(copy).label("Quillhouse/Repairs") == "Property" and copy.info["labels"] == ["Family", "Property"]
    copy.close()


def test_checking_the_copy_never_brings_over_what_stayed(lib, env, tmp_path, monkeypatch):  # noqa: F811
    gift = _two_drives(env, tmp_path, monkeypatch)
    _house(lib, env)
    assert _run(lib, gift, going=["Family"]).result["finished"]
    t = next(x for x in secondcheck.targets(lib) if x["root"] == os.path.abspath(gift))
    for how in ("new", "fill"):
        job = secondcheck.Check(lib, t, how=how).start()
        job.thread.join(60)
        assert job.ctl.state == "done", job.__dict__
        assert job.result["missing"] == 0 and job.result["apart"] >= 2 and job.result["apart_labels"] == ["Property"]
    assert not _leaks(gift)


def test_the_server_never_guesses_which_labels_go(base, env, tmp_path, monkeypatch):  # noqa: F811
    from familyphotos.server import STATE

    gift = _two_drives(env, tmp_path, monkeypatch)
    ownfolders.set_label(STATE.lib, "Pictures/Maine", "Property")
    vid = next(x for x in clone.targets(STATE.lib) if x["root"] == os.path.abspath(gift))["volume_id"]
    for body, said in (({}, 409), ({"labels": ["Family", "Work"]}, 409), ({"labels": []}, 400)):
        st, raw, _ = call(base, "/api/clone/start", {"volume_id": vid, "confirm": True, **body})
        assert st == said, raw
    st, raw, _ = call(base, "/api/clone/start", {"volume_id": vid, "confirm": True, "labels": ["Family"]})
    assert st == 200, raw
    STATE.cloning.thread.join(60)
    assert STATE.cloning.result["finished"] and not any("Maine" in f for f in _files(gift))


def test_a_folder_with_two_labels_goes_with_either_and_is_counted_once(lib, env, tmp_path, monkeypatch):  # noqa: F811
    gift = _two_drives(env, tmp_path, monkeypatch)
    _house(lib, env)
    ownfolders.set_label(lib, "Pictures/Maine", ["Family", "Property"])
    m = clone._measured(lib, clone.make_plan(lib, look=True))
    assert sum(g["files"] for g in m["groups"]) == m["files"] < sum(x["files"] for x in m["labels"])
    assert ["Family", "Property"] in [g["labels"] for g in m["groups"]]
    assert _run(lib, gift, going=["Family"]).result["finished"]
    copy = _open(gift)
    assert any(p.startswith("Pictures/Maine/") for p in _paths(copy)) and ownfolders.used(copy) == []  # and nothing says Property there
    copy.close()


def test_a_photo_on_its_way_goes_only_when_both_folders_do(lib, env, tmp_path, monkeypatch):  # noqa: F811
    gift = _two_drives(env, tmp_path, monkeypatch)
    ids = _house(lib, env)
    os.makedirs(os.path.join(env, "Pictures/Party"), exist_ok=True)
    ownfolders.place(lib, [ids[1]], "Pictures/Party")  # still in the house folder, so its name would tell
    lake = _id(lib, "Pictures/2005 Lake Trip/DSC0001.jpg")
    ownfolders.place(lib, [lake], "Quillhouse")
    assert _run(lib, gift, going=["Family"]).result["finished"]
    assert not _leaks(gift)
    copy = _open(gift)
    assert "Pictures/2005 Lake Trip/DSC0001.jpg" not in _paths(copy)
    copy.close()


def test_a_label_said_after_the_check_counts_when_files_are_added(lib, env, tmp_path, monkeypatch):  # noqa: F811
    gift = _two_drives(env, tmp_path, monkeypatch)
    ownfolders.set_label(lib, "Pictures/Maine", "Work")
    assert _run(lib, gift, going=["Family"]).result["finished"]
    _photo(env, "Quillhouse/Boilerplate-77.jpg", "red")
    scan(lib)
    t = next(x for x in secondcheck.targets(lib) if x["root"] == os.path.abspath(gift))
    for how in ("new", "fill"):
        job = secondcheck.Check(lib, t, how=how).start()
        job.thread.join(60)
        assert job.ctl.state == "done", job.ctl.__dict__
        assert (job.result["missing"], how) in ((1, "new"), (0, "fill"))
        ownfolders.set_label(lib, "Quillhouse", "Property")
    assert not any("Quillhouse" in f for f in _files(gift))

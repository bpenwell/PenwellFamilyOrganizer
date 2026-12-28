"""Manage › Folders: folders of your own and their labels, and photos moved into them by hand."""
import json
import os
import time

import pytest

from familyphotos import drives, labels, ownfolders, reorganize, search
from familyphotos.catalog import Library

from .test_app import call, env, scan  # noqa: F401
from .test_manage import base  # noqa: F401
from .test_reorganize import _files, _ids, _post, _preview, _wait


def _get(base, path):  # noqa: F811
    st, raw, _ = call(base, path)
    assert st == 200, raw
    return json.loads(raw)


def _moved(base, r):  # noqa: F811
    for _ in range(400):
        st = _get(base, "/api/folders/move?run=" + r["run"])
        if st["state"] not in ("waiting", "moving"):
            return st
        time.sleep(0.03)
    raise AssertionError(st)


def _move(base, **body):  # noqa: F811
    r = _post(base, "/api/folders/move", body)
    st = _moved(base, r)
    assert st["state"] == "done" and not st["errors"], st
    return r


@pytest.fixture()
def lib(base):  # noqa: F811
    from familyphotos.server import STATE

    return STATE.lib


LAKE = "Pictures/2005 Lake Trip/DSC0001.jpg"
MAINE = "Pictures/Maine/IMG_1001.jpg"


def test_photos_are_moved_into_a_new_folder_and_back(base, env, lib):  # noqa: F811
    before, ids = _files(env), _ids(base)
    to = _post(base, "/api/folders/new", {"parent": "", "name": "House projects", "tag": "Property"})["path"]
    assert to == "House projects" and os.path.isdir(os.path.join(env, to))
    r = _move(base, ids=[ids[LAKE], ids[MAINE]], to=to)
    assert r["n"] == 2
    now = _ids(base)
    assert now[to + "/DSC0001.jpg"] == ids[LAKE] and now[to + "/IMG_1001.jpg"] == ids[MAINE]
    assert not ownfolders.Places(lib).going
    assert paths(lib, label="Property") == [to + "/DSC0001.jpg", to + "/IMG_1001.jpg"]
    assert to + "/DSC0001.jpg" not in paths(lib, label="Family")
    c = ownfolders.counts(lib)
    assert c["Property"] == 2 and c["Family"] + 2 == sum(ownfolders.counts(lib).values())
    # it's on the list of sorts, with an undo of its own
    run = next(x for x in _get(base, "/api/reorganize")["runs"] if x["run"] == r["run"])
    assert run["layout"] == "Moved by hand" and run["dest"] == to
    _post(base, "/api/reorganize/undo", {"run": r["run"], "confirm": True})
    assert _wait(base)["state"] == "done"
    assert _files(env) == before


def paths(lib, **params):
    return sorted(i["path"] for i in search.find_photos(lib, {k: [v] for k, v in params.items()})["items"])


def test_sorting_leaves_own_folders_alone(base, env, lib):  # noqa: F811
    ids = _ids(base)
    _post(base, "/api/folders/new", {"parent": "", "name": "House"})
    _move(base, ids=[ids[LAKE]], to="House")
    p = _preview(base, layout="year_month", dest="Photos", scope="all")
    assert "House/DSC0001.jpg" not in {m["from"] for m in p["moves"]}
    assert p["left_own"] == 1 and p["own_folders"] == ["House"]
    _post(base, "/api/reorganize/apply", {"run": p["run"], "confirm": True, "without_copy": True, "understood": True})
    _wait(base)
    assert "House/DSC0001.jpg" in _files(env)
    assert reorganize.waiting(lib) == 0
    assert reorganize.out_of_place(lib) == 0
    # moved back into the main folder, it's sorted like the others
    _move(base, ids=[ids[LAKE]], to="Photos")
    assert "Photos/2005/July/DSC0001.jpg" in _files(env)
    # a photo put into a folder sorting made doesn't turn that into a folder of its own
    _move(base, ids=[ids[LAKE]], to="Photos/2012/August")
    assert ownfolders.Places(lib).own("Photos/2012/August") is None


def test_an_own_folder_can_be_sorted_inside(base, env, lib):  # noqa: F811
    ids = _ids(base)
    _post(base, "/api/folders/new", {"parent": "", "name": "House", "tag": "Property"})
    _move(base, ids=[ids[LAKE], ids[MAINE]], to="House")
    p = _preview(base, layout="custom", levels=["year"], within="House")
    assert {m["to"] for m in p["moves"]} == {"House/2005/DSC0001.jpg", "House/2012/IMG_1001.jpg"}
    _post(base, "/api/reorganize/apply", {"run": p["run"], "confirm": True, "without_copy": True, "understood": True})
    _wait(base)
    assert (reorganize.saved_options(lib) or {}).get("within", "") == ""  # the big sort keeps its own options
    assert ownfolders.Places(lib).own("House")["layout"] == "custom"
    # another one follows by itself
    other = next(i for path, i in _ids(base).items() if path.startswith("Pictures/Downloads"))
    _move(base, ids=[other], to="House")
    assert any(f.startswith("House/Date unknown/") for f in _files(env))


@pytest.mark.parametrize("levels, want", [
    (["year", "month"], "Photos/2005/July/DSC0001.jpg"), (["month"], "Photos/July/DSC0001.jpg"),
    (["folder", "year"], "Photos/Lake Trip/2005/DSC0001.jpg"), (["place", "year"], "Photos/Place unknown/2005/DSC0001.jpg"),
])
def test_your_own_order(base, lib, levels, want):  # noqa: F811
    p = _preview(base, layout="custom", levels=levels, dest="Photos", scope="all")
    assert {m["from"]: m["to"] for m in p["moves"]}[LAKE] == want


def test_your_own_order_needs_a_level(base):  # noqa: F811
    _post(base, "/api/reorganize/preview", {"options": {"layout": "custom", "levels": ["nonsense"]}}, 409)


def test_a_whole_folder_moves_with_its_folders(base, env, lib):  # noqa: F811
    inside = {f for f in _files(env) if f.startswith("Pictures/")}
    media = {p for p in _ids(base) if p.startswith("Pictures/")}
    _post(base, "/api/folders/label", {"path": "Pictures/Maine", "tag": "Property"})
    _post(base, "/api/folders/new", {"parent": "", "name": "Old"})
    _move(base, folder="Pictures", to="Old")
    now = _files(env)
    kept = {f for f in inside if "Old/" + f not in now}
    assert "Old/" + LAKE in now and all(f in now for f in kept)  # documents stayed behind, nothing is lost
    assert not any(p in now for p in media if p.endswith(".jpg"))
    assert ownfolders.Places(lib).label("Old/Pictures/Maine") == "Property"  # what it was said to be went along
    for bad in ({"folder": "Old", "to": "Old/Pictures"}, {"folder": "Old/Pictures", "to": "Old"}):
        _post(base, "/api/folders/move", bad, 409)


def test_labels(base, env, lib):  # noqa: F811
    _post(base, "/api/folders/label", {"path": "Pictures", "tag": "Cabin"})
    _post(base, "/api/folders/label", {"path": "Pictures/Maine", "tag": "family"})
    pl = ownfolders.Places(lib)
    assert (pl.label("Pictures/2005 Lake Trip"), pl.label("pictures/maine"), pl.label("")) == ("Cabin", "Family", "Family")
    assert MAINE in paths(lib, label="Family") and LAKE not in paths(lib, label="Family")
    assert paths(lib, label="Cabin", infolder="Pictures/Maine") == []
    st = ownfolders.states(lib, ["Pictures"])["Pictures"]
    assert st["tag"] == "Cabin" and st["tags_inside"] == ["Family"]
    _post(base, "/api/folders/forget-label", {"name": "Cabin"}, 409)
    _post(base, "/api/folders/label", {"path": "Pictures", "tag": "Family", "inside": True})  # everything inside follows
    assert not ownfolders.Places(lib).rows
    _post(base, "/api/folders/forget-label", {"name": "Cabin"})
    assert "Cabin" not in ownfolders.names(lib)
    for bad in ("", "Private", "left out"):
        _post(base, "/api/folders/label", {"path": "Pictures", "tag": bad}, 409)


def test_where_photos_cant_go(base, env, lib):  # noqa: F811
    i = _ids(base)[LAKE]
    os.makedirs(os.path.join(env, "Papers"))
    labels.set_label(lib, "Papers", "private")
    os.makedirs(os.path.join(env, "Office"))
    labels.set_label(lib, "Office", "work")
    for to in ("", "Nowhere", drives.LIB_DIR, "Papers", "Office", "../x"):
        st, raw, _ = call(base, "/api/folders/move", {"ids": [i], "to": to})
        assert st in (400, 409), (to, raw)
    for name in ("", "..", "Pictures"):
        st, raw, _ = call(base, "/api/folders/new", {"parent": "", "name": name})
        assert st in (400, 409), (name, raw)
    assert LAKE in _files(env) and not ownfolders.Places(lib).going


def test_a_move_that_was_cut_off_is_finished(base, env, lib):  # noqa: F811
    from familyphotos import server

    os.mkdir(os.path.join(env, "House"))
    to, ids = ownfolders.place(lib, [_ids(base)[LAKE]], "House")
    ownfolders.set_label(lib, "House", "Property")
    assert paths(lib, label="Property") == [LAKE]  # it counts at once, before the file has followed
    server._finish_moves(lib)
    for _ in range(200):
        if not ownfolders.Places(lib).going:
            break
        time.sleep(0.05)
    assert "House/DSC0001.jpg" in _files(env)


def test_a_folder_renamed_in_file_explorer_keeps_its_label(base, env, lib):  # noqa: F811
    ownfolders.set_label(lib, "Pictures/Maine", "Property")
    os.rename(os.path.join(env, "Pictures", "Maine"), os.path.join(env, "Pictures", "Cabin"))
    scan(lib)
    assert ownfolders.Places(lib).label("Pictures/Cabin") == "Property"


def test_the_page_opens_folders_without_waiting_for_counts(base, env):  # noqa: F811
    vid = drives.list_drives()[0]["volume_id"]
    from urllib.parse import quote

    q = _get(base, f"/api/folders/quick?volume_id={quote(vid)}")
    assert "Pictures" in [f["name"] for f in q["folders"]]
    os.mkdir(os.path.join(env, "Pictures", "Made outside"))
    q = _get(base, f"/api/folders/quick?volume_id={quote(vid)}&path=Pictures&again=1")
    assert "Made outside" in [f["name"] for f in q["folders"]] and q["folders"][0]["tag"] == "Family"
    p = _get(base, "/api/folders/page?path=Pictures")
    assert p["counts"]["pictures/maine"] >= 1 and p["here"]["tag"] == "Family"


def test_pick_all_gives_every_id(base, lib):  # noqa: F811
    every = _get(base, "/api/photos?limit=1&ids=1")["ids"]
    assert len(every) == _get(base, "/api/photos?limit=1")["total"] > 1


def test_no_people(base, lib):  # noqa: F811
    from familyphotos import bestshot

    c = lib.conn()
    bestshot.ensure_schema(c)
    i = _ids(base)
    c.execute("INSERT INTO people_hint(photo_id, faces, body, face, v) VALUES (?,0,0,0,?), (?,1,1,1,?)",
              (i[LAKE], bestshot.HINT_VERSION, i[MAINE], bestshot.HINT_VERSION))
    c.commit()
    assert LAKE in paths(lib, somebody="no") and MAINE not in paths(lib, somebody="no")
    assert MAINE in paths(lib, somebody="yes")
    left = _get(base, "/api/people-look")
    assert left["left"] > 0 or not bestshot.can_see_people()


def test_a_second_move_wins(base, env, lib):  # noqa: F811
    """Sent to one folder and right after to another: the first move leaves it to the second."""
    from familyphotos import server

    i = _ids(base)[LAKE]
    for d in ("House", "Trips"):
        os.mkdir(os.path.join(env, d))
    ownfolders.place(lib, [i], "House")
    ownfolders.place(lib, [i], "Trips")
    server._move_by_hand(lib, reorganize.new_run(), "House", {i: "House"})
    time.sleep(0.5)
    assert ownfolders.Places(lib).going == {i: "Trips"} and LAKE in _files(env)
    server._finish_moves(lib)
    for _ in range(200):
        if not ownfolders.Places(lib).going:
            break
        time.sleep(0.05)
    assert "Trips/DSC0001.jpg" in _files(env)


def test_a_photo_put_into_a_sorted_folder_stays_there(base, env, lib):  # noqa: F811
    p = _preview(base, layout="year_month", dest="Photos", scope="all")
    _post(base, "/api/reorganize/apply", {"run": p["run"], "confirm": True, "without_copy": True, "understood": True})
    _wait(base)
    i = _ids(base)["Photos/2005/July/DSC0001.jpg"]
    _move(base, ids=[i], to="Photos/2012")
    assert "Photos/2012/DSC0001.jpg" in _files(env)
    p = _preview(base, layout="year_month", dest="Photos", scope="all")
    assert i not in {m["id"] for m in p["moves"]}


def test_with_and_without_people(base, lib):  # noqa: F811
    from familyphotos import bestshot

    c = lib.conn()
    bestshot.ensure_schema(c)
    i = _ids(base)
    c.execute("INSERT INTO people_hint(photo_id, faces, body, face, v) VALUES (?,0,0,0,?), (?,1,1,1,?)",
              (i[LAKE], bestshot.HINT_VERSION, i[MAINE], bestshot.HINT_VERSION))
    c.commit()
    p = _preview(base, layout="custom", levels=["people", "year"], dest="Photos", scope="all")
    to = {m["from"]: m["to"] for m in p["moves"]}
    assert to[LAKE] == "Photos/No people/2005/DSC0001.jpg" and to[MAINE] == "Photos/With people/2012/IMG_1001.jpg"
    assert p["not_looked"] > 0
    got = _get(base, f"/api/reorganize/group?run={p['run']}&top=No%20people")
    assert got["ids"] == [i[LAKE]]


def test_more_than_one_label(base, lib):  # noqa: F811
    _post(base, "/api/folders/label", {"path": "Pictures/Maine", "tags": ["Work", "Family"]})
    assert ownfolders.states(lib, ["Pictures/Maine"])["Pictures/Maine"]["tag"] == "Family and Work"
    assert MAINE in paths(lib, label="Family") and MAINE in paths(lib, label="Work")
    _post(base, "/api/folders/forget-label", {"name": "Work"}, 409)
    page = _get(base, "/api/folders/page?path=")
    assert {x["name"]: x["spare"] for x in page["labels"]} == {"Family": False, "Property": False, "Work": False}


def test_a_folder_moved_in_file_explorer_takes_its_label_along(base, env, lib):  # noqa: F811
    ownfolders.set_label(lib, "Pictures/Maine", "Property")
    os.makedirs(os.path.join(env, "Old"))
    os.rename(os.path.join(env, "Pictures", "Maine"), os.path.join(env, "Old", "Maine"))
    scan(lib)
    assert ownfolders.Places(lib).label("Old/Maine") == "Property"


@pytest.mark.parametrize("step", ["photo", "clip"])
def test_a_move_by_hand_cut_off_at_any_step_is_finished_with_all_that_belongs_to_it(base, env, lib, step, monkeypatch):  # noqa: F811
    from familyphotos import server

    beside = os.path.join(env, "Pictures/2005 Lake Trip/DSC0001.xmp")
    with open(beside, "w") as f:
        f.write("a note")
    before = _files(env)
    os.mkdir(os.path.join(env, "House"))
    real, n = reorganize._move, []

    def cut(lib_, a, b, *rest):
        n.append(a)
        if len(n) > (1 if step == "photo" else 2):
            raise SystemExit
        real(lib_, a, b, *rest)
        if len(n) == (1 if step == "photo" else 2):
            raise SystemExit  # the power went right after this file

    i = _ids(base)[LAKE]
    to, ids = ownfolders.place(lib, [i], "House")
    p = reorganize.plan(lib, {}, ids={i}, run=reorganize.new_run(), into=to)
    monkeypatch.setattr(reorganize, "_move", cut)
    job = reorganize.Reorganizer(lib, p["run"])
    try:
        job._work() if hasattr(job, "_work") else job._run()
    except SystemExit:
        pass
    monkeypatch.setattr(reorganize, "_move", real)
    assert not lib.conn().in_transaction or lib.conn().rollback() is None
    server._finish_moves(lib)
    for _ in range(200):
        if not ownfolders.Places(lib).going:
            break
        time.sleep(0.05)
    now = _files(env)
    assert {"House/DSC0001.jpg", "House/DSC0001.xmp"} <= set(now) and len(now) == len(before)
    assert _ids(base)["House/DSC0001.jpg"] == i

"""Manage › Organize folders: a preview that changes nothing, moves that keep the catalog in step, collisions,
sidecars, archived photos left alone, new photos filed later, and Undo."""
import json
import os
import time

import pytest

from familyphotos import drives, reorganize
from familyphotos.catalog import Library

from .sample_drive import _img
from .test_app import call, env, scan  # noqa: F401
from .test_manage import base  # noqa: F401


def _ids(base):  # noqa: F811
    items = json.loads(call(base, "/api/photos?limit=500")[1])["items"]
    return {i["path"]: i["id"] for i in items}


def _post(base, path, body, status=200):  # noqa: F811
    st, raw, _ = call(base, path, body)
    assert st == status, raw
    return json.loads(raw)


def _wait(base):  # noqa: F811
    for _ in range(200):
        st = json.loads(call(base, "/api/reorganize/job")[1])
        if st["state"] not in reorganize.ACTIVE:
            return st
        time.sleep(0.05)
    raise AssertionError("reorganize did not finish")


def _files(root):
    out = set()
    for d, dirs, files in os.walk(root):
        dirs[:] = [x for x in dirs if x != drives.LIB_DIR]
        for f in files:
            out.add(os.path.relpath(os.path.join(d, f), root).replace(os.sep, "/"))
    return out


def _preview(base, **opts):  # noqa: F811
    return _post(base, "/api/reorganize/preview", {"options": opts})


def test_preview_changes_nothing_and_shows_the_new_folders(base, env):  # noqa: F811
    before = _files(env)
    p = _preview(base, layout="year_month", dest="Photos", scope="all")
    assert _files(env) == before  # only the plan file in _PhotoLibrary/plans
    assert os.path.exists(os.path.join(env, drives.LIB_DIR, "plans", f"reorganize-{p['run']}.json"))
    to = {m["from"]: m["to"] for m in p["moves"]}
    assert to["Pictures/2005 Lake Trip/DSC0001.jpg"] == "Photos/2005/2005-07 July/DSC0001.jpg"
    assert to["Pictures/Maine/IMG_1001.jpg"] == "Photos/2012/2012-08 August/IMG_1001.jpg"
    # a date read only from the folder name or the file is a guess: it keeps its folder under "Date unknown"
    assert to["Pictures/Downloads 2016-03-02/scan0001.jpg"] == "Photos/Date unknown/Downloads 2016-03-02/scan0001.jpg"
    # documents and Windows' own files are never moved
    assert not any(k.startswith("Documents/") or k.endswith("Thumbs.db") for k in to)
    tops = {t["name"]: t for t in p["tree"]}
    assert tops["2005"]["count"] == 5 and tops["2005"]["children"][0]["name"] == "2005-07 July"
    # the exact copy keeps its own name; nothing collides
    assert to["Pictures/Copies/DSC0001 (copy).jpg"] == "Photos/2005/2005-07 July/DSC0001 (copy).jpg"


@pytest.mark.parametrize("dest", ["", "..", "_PhotoLibrary", "_PhotoLibrary/x", "System Volume Information", "C:/x"])
def test_bad_destinations_are_refused(base, dest):  # noqa: F811
    assert call(base, "/api/reorganize/preview", {"options": {"dest": dest}})[0] == 409


def test_layouts(base, env):  # noqa: F811
    ids = _ids(base)
    alex = ids["Pictures/Maine/IMG_1001.jpg"]  # tagged Alex and Bar Harbor in its XMP
    _post(base, "/api/tags", {"ids": [ids["Pictures/2005 Lake Trip/DSC0002.jpg"]],
                              "add": [{"group": "People", "name": "Alex"}, {"group": "People", "name": "Sam"}]})
    lake = ids["Pictures/2005 Lake Trip/DSC0001.jpg"]

    def to(**o):
        return {m["id"]: m["to"] for m in _preview(base, dest="Family Photos", scope="all", **o)["moves"]}

    p = to(layout="person")
    assert p[alex] == "Family Photos/Alex/2012/IMG_1001.jpg"
    assert p[ids["Pictures/2005 Lake Trip/DSC0002.jpg"]].startswith("Family Photos/Several people/2005/")
    assert p[lake].startswith("Family Photos/No one named/2005/")
    pl = to(layout="place")
    assert pl[alex] == "Family Photos/USA/Maine/Bar Harbor/2012/IMG_1001.jpg"
    assert pl[lake].startswith("Family Photos/Place unknown/2005/")
    yf = to(layout="year_folder")
    assert yf[lake] == "Family Photos/2005/Lake Trip/DSC0001.jpg"  # "2005 Lake Trip" in 2005 is just "Lake Trip"
    assert to(layout="year")[lake] == "Family Photos/2005/DSC0001.jpg"
    ev = to(layout="year_event")[lake]
    assert ev.startswith("Family Photos/2005/2005-07-0") and ev.endswith("Lake Trip/DSC0001.jpg"), ev
    # file names can start with the date; a name that already has one is left alone
    named = to(layout="year", names="date")
    assert named[lake] == "Family Photos/2005/2005-07-04 DSC0001.jpg"
    assert named[ids["Pictures/Phone Backup/IMG_20090704_153012.jpg"]].endswith("/IMG_20090704_153012.jpg")


def test_apply_keeps_catalog_in_step_and_undo_puts_it_all_back(base, env):  # noqa: F811
    from familyphotos import lineage
    from familyphotos import server as srv_mod

    ids = _ids(base)
    lake = ids["Pictures/2005 Lake Trip/DSC0001.jpg"]
    _post(base, "/api/tags", {"ids": [lake], "add": [{"group": "Things", "name": "canoe"}]})
    _post(base, "/api/stories", {"target": "photo", "key": "Pictures/2005 Lake Trip/DSC0001.jpg", "body": "First canoe ride"})
    # a sidecar from an editing program, and a file already sitting where one photo would go
    with open(os.path.join(env, "Pictures", "Maine", "IMG_1001.xmp"), "w") as f:
        f.write("<x/>")
    os.makedirs(os.path.join(env, "Photos", "2005", "2005-07 July"))
    with open(os.path.join(env, "Photos", "2005", "2005-07 July", "DSC0002.jpg"), "wb") as f:
        f.write(b"someone else's file")
    total = json.loads(call(base, "/api/photos?limit=1")[1])["total"]

    p = _preview(base, layout="year_month", dest="Photos", scope="all")
    to = {m["from"]: m["to"] for m in p["moves"]}
    assert to["Pictures/2005 Lake Trip/DSC0002.jpg"] == "Photos/2005/2005-07 July/DSC0002 (2).jpg"
    assert p["renamed"] == 1 and p["sidecars"] == 1
    assert call(base, "/api/reorganize/apply", {"run": p["run"]})[0] == 400  # not without the confirmation
    _post(base, "/api/reorganize/apply", {"run": p["run"], "confirm": True})
    done = _wait(base)
    assert done["state"] == "done" and not done["errors"], done
    assert done["moved"] == p["count"]
    # the preview can't be used twice
    assert call(base, "/api/reorganize/apply", {"run": p["run"], "confirm": True})[0] == 409

    files = _files(env)
    assert "Photos/2005/2005-07 July/DSC0001.jpg" in files and "Pictures/2005 Lake Trip/DSC0001.jpg" not in files
    assert "Photos/2012/2012-08 August/IMG_1001.xmp" in files  # the sidecar went along
    with open(os.path.join(env, "Photos", "2005", "2005-07 July", "DSC0002.jpg"), "rb") as f:
        assert f.read() == b"someone else's file"  # never overwritten
    assert not os.path.exists(os.path.join(env, "Pictures", "2005 Lake Trip"))  # emptied folders are removed
    assert os.path.exists(os.path.join(env, "Documents", "recipe card.pdf"))
    assert os.path.exists(os.path.join(env, "Pictures", "Misc", "Thumbs.db"))

    # same photo, same tags and story; it still links back to where it was
    d = json.loads(call(base, f"/api/photo/{lake}")[1])
    assert d["path"] == "Photos/2005/2005-07 July/DSC0001.jpg"
    assert any(t["name"] == "canoe" for t in d["tags"])
    assert any(s["body"] == "First canoe ride" for s in srv_mod.STATE.lib.stories_for_photo(lake))
    assert lineage.origin(srv_mod.STATE.lib, lake)["orig_path"] == "Pictures/2005 Lake Trip/DSC0001.jpg"
    # a scan afterwards finds nothing new and nothing missing
    scan(srv_mod.STATE.lib)
    assert json.loads(call(base, "/api/photos?limit=1")[1])["total"] == total
    assert json.loads(call(base, "/api/manage")[1])["organize"] == 0

    info = json.loads(call(base, "/api/reorganize")[1])
    assert info["options"]["layout"] == "year_month" and not info["first_time"]
    assert info["runs"][0]["run"] == p["run"] and info["runs"][0]["moved"] == p["count"]

    # undo: every file back where it was, with its sidecar, story and tags
    _post(base, "/api/reorganize/undo", {"run": p["run"], "confirm": True})
    done = _wait(base)
    assert done["state"] == "done" and not done["errors"] and done["moved"] == p["count"], done
    files = _files(env)
    assert "Pictures/2005 Lake Trip/DSC0001.jpg" in files and "Pictures/Maine/IMG_1001.xmp" in files
    assert "Photos/2005/2005-07 July/DSC0002.jpg" in files  # the other file is still there
    d = json.loads(call(base, f"/api/photo/{lake}")[1])
    assert d["path"] == "Pictures/2005 Lake Trip/DSC0001.jpg" and any(t["name"] == "canoe" for t in d["tags"])
    assert any(s["body"] == "First canoe ride" for s in srv_mod.STATE.lib.stories_for_photo(lake))
    assert call(base, "/api/reorganize/undo", {"run": p["run"], "confirm": True})[0] == 409
    assert json.loads(call(base, "/api/manage")[1])["organize"] is None


def test_new_photos_are_filed_later_and_archived_ones_stay(base, env):  # noqa: F811
    from familyphotos import server as srv_mod

    ids = _ids(base)
    soft = ids["Pictures/Focus/soft.jpg"]
    st, body, _ = call(base, "/api/delete", {"sets": [{"ids": [soft]}], "action": "archive", "confirm": True})
    assert st == 200, body
    from .test_manage import _wait_delete

    assert _wait_delete(base)["archived"] == 1
    p = _preview(base, layout="year", dest="Photos")
    assert soft not in {m["id"] for m in p["moves"]}
    _post(base, "/api/reorganize/apply", {"run": p["run"], "confirm": True})
    assert _wait(base)["state"] == "done"
    assert os.path.exists(os.path.join(env, drives.LIB_DIR, "Archive", "Pictures", "Focus", "soft.jpg"))

    # new photos copied onto the drive later: the Manage card counts them, and "outside" moves only those
    _img(os.path.join(env, "Pictures", "New card", "IMG_2001.jpg"), (10, 200, 30), exif_date="2019:05:01 12:00:00")
    scan(srv_mod.STATE.lib)
    assert json.loads(call(base, "/api/manage")[1])["organize"] == 1
    info = json.loads(call(base, "/api/reorganize")[1])
    assert info["options"]["layout"] == "year" and info["waiting"] == 1
    p2 = _preview(base, **{k: info["options"][k] for k in ("layout", "dest", "scope")})
    assert [m["to"] for m in p2["moves"]] == ["Photos/2019/IMG_2001.jpg"] and p2["considered"] == 1


def test_library_kept_on_computer_can_preview_but_not_move(env, tmp_path):  # noqa: F811
    d = drives.list_drives()[0]
    lib = Library.create(d["root"], str(tmp_path / "local-lib"), "Test", d["volume_id"], "computer")
    scan(lib)
    assert reorganize.can_apply(lib)
    p = reorganize.plan(lib, {"dest": "Photos"}, write=False)
    assert p["moves"]
    with pytest.raises(reorganize.CantReorganize):
        reorganize.Reorganizer(lib, "20260101-000000-000")


def test_claude_tags_still_find_moved_photos(base, env):  # noqa: F811
    from familyphotos import claude_tags
    from familyphotos import server as srv_mod

    p = _preview(base, layout="year", dest="Photos", scope="all")
    _post(base, "/api/reorganize/apply", {"run": p["run"], "confirm": True})
    assert _wait(base)["state"] == "done"
    r = claude_tags.import_batch(srv_mod.STATE.lib, {"photos": [{"path": "Pictures/2005 Lake Trip/DSC0001.jpg",
                                                              "tags": [{"group": "Things", "name": "kayak", "confidence": 0.95}]}]})
    assert r["applied"] == 1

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
    assert to["Pictures/2005 Lake Trip/DSC0001.jpg"] == "Photos/2005/July/DSC0001.jpg"
    assert to["Pictures/Maine/IMG_1001.jpg"] == "Photos/2012/August/IMG_1001.jpg"
    # a date read only from the folder name or the file is a guess: it keeps its folder under "Date unknown"
    assert to["Pictures/Downloads 2016-03-02/scan0001.jpg"] == "Photos/Date unknown/Downloads 2016-03-02/scan0001.jpg"
    # documents and Windows' own files are never moved
    assert not any(k.startswith("Documents/") or k.endswith("Thumbs.db") for k in to)
    tops = {t["name"]: t for t in p["tree"]}
    assert tops["2005"]["count"] == 5 and tops["2005"]["children"][0]["name"] == "July"
    # the exact copy keeps its own name; nothing collides
    assert to["Pictures/Copies/DSC0001 (copy).jpg"] == "Photos/2005/July/DSC0001 (copy).jpg"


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
    assert ev.startswith("Family Photos/2005/July ") and ev.endswith(" Lake Trip/DSC0001.jpg"), ev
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
    os.makedirs(os.path.join(env, "Photos", "2005", "July"))
    with open(os.path.join(env, "Photos", "2005", "July", "DSC0002.jpg"), "wb") as f:
        f.write(b"someone else's file")
    total = json.loads(call(base, "/api/photos?limit=1")[1])["total"]

    p = _preview(base, layout="year_month", dest="Photos", scope="all")
    to = {m["from"]: m["to"] for m in p["moves"]}
    assert to["Pictures/2005 Lake Trip/DSC0002.jpg"] == "Photos/2005/July/DSC0002 (2).jpg"
    assert p["renamed"] == 1 and p["sidecars"] == 1
    assert call(base, "/api/reorganize/apply", {"run": p["run"]})[0] == 400  # not without the confirmation
    _post(base, "/api/reorganize/apply", {"run": p["run"], "confirm": True})
    done = _wait(base)
    assert done["state"] == "done" and not done["errors"], done
    assert done["moved"] == p["count"]
    # the preview can't be used twice
    assert call(base, "/api/reorganize/apply", {"run": p["run"], "confirm": True})[0] == 409

    files = _files(env)
    assert "Photos/2005/July/DSC0001.jpg" in files and "Pictures/2005 Lake Trip/DSC0001.jpg" not in files
    assert "Photos/2012/August/IMG_1001.xmp" in files  # the sidecar went along
    with open(os.path.join(env, "Photos", "2005", "July", "DSC0002.jpg"), "rb") as f:
        assert f.read() == b"someone else's file"  # never overwritten
    assert not os.path.exists(os.path.join(env, "Pictures", "2005 Lake Trip"))  # emptied folders are removed
    assert os.path.exists(os.path.join(env, "Documents", "recipe card.pdf"))
    assert os.path.exists(os.path.join(env, "Pictures", "Misc", "Thumbs.db"))

    # same photo, same tags and story; it still links back to where it was
    d = json.loads(call(base, f"/api/photo/{lake}")[1])
    assert d["path"] == "Photos/2005/July/DSC0001.jpg"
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
    assert "Photos/2005/July/DSC0002.jpg" in files  # the other file is still there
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
    p2 = _preview(base, **{k: info["options"][k] for k in ("layout", "dest")}, scope="outside")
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


# ------------------------------------------------------------------ month names, decades, undated, videos
@pytest.mark.parametrize("name,want", [
    ("Lake trip", "Lake trip"), ("Lake trip videos", "Lake trip"), ("Lake trip - Photos", "Lake trip"),
    ("Lake_trip_videos", "Lake_trip"), ("Lake trip (Home Movies)", "Lake trip"), ("Videos - Lake trip", "Lake trip"),
    ("Photos of Lake trip", "Lake trip"), ("Pictures", ""), ("My Pictures", ""), ("Home Movies", ""), ("DCIM", ""),
    ("100APPLE", ""), ("Camera", ""), ("Videos", ""), ("2005 Lake Trip Videos", "2005 Lake Trip"),
    ("Moviestar party", "Moviestar party"), ("Picnic", "Picnic"),
])
def test_media_words_leave_folder_names(name, want):
    assert reorganize.media_folder_name(name) == want


def test_month_styles_for_year_month_and_year_event(base, env):  # noqa: F811
    lake = _ids(base)["Pictures/2005 Lake Trip/DSC0001.jpg"]

    def to(**o):
        return {m["id"]: m["to"] for m in _preview(base, dest="Photos", scope="all", **o)["moves"]}[lake]

    assert to(layout="year_month") == "Photos/2005/July/DSC0001.jpg"  # month names by default
    assert to(layout="year_month", months="name") == "Photos/2005/July/DSC0001.jpg"
    assert to(layout="year_month", months="number") == "Photos/2005/07/DSC0001.jpg"
    assert to(layout="year_month", months="legacy") == "Photos/2005/2005-07 July/DSC0001.jpg"
    legacy = to(layout="year_event", months="legacy")
    assert legacy.startswith("Photos/2005/2005-07-0") and legacy.endswith(" Lake Trip/DSC0001.jpg"), legacy
    day = legacy.split("/")[2][:10]  # the event's first day
    m, d = int(day[5:7]), int(day[8:10])
    assert to(layout="year_event") == f"Photos/2005/{reorganize.MONTHS[m - 1]} {d} Lake Trip/DSC0001.jpg"
    assert to(layout="year_event", months="number") == f"Photos/2005/{day[5:10]} Lake Trip/DSC0001.jpg"
    # an unknown style falls back to month names
    assert to(layout="year_month", months="roman") == "Photos/2005/July/DSC0001.jpg"


def test_event_without_a_name_is_just_its_date():
    facts = reorganize._Facts.__new__(reorganize._Facts)
    facts.people, facts.places, facts.orig_folder = {}, {}, {}
    facts.events = {1: {"id": 1, "name": "", "place": "", "folder": "", "start_at": "2009-07-04T10:00:00"}}
    r = {"id": 5, "taken_at": "2009-07-04T11:00:00", "date_source": "exif", "event_id": 1, "folder": "", "path": "x.jpg"}
    o = {"layout": "year_event"}
    assert reorganize.target_folder(r, {**o, "months": "name"}, facts) == "2009/July 4"
    assert reorganize.target_folder(r, {**o, "months": "number"}, facts) == "2009/07-04"
    assert reorganize.target_folder(r, {**o, "months": "legacy"}, facts) == "2009/2009-07-04"
    facts.events[1]["name"] = "2009-07-04 Lake trip"  # the date is never there twice
    assert reorganize.target_folder(r, {**o, "months": "name"}, facts) == "2009/July 4 Lake trip"
    assert reorganize.target_folder(r, {**o, "months": "legacy"}, facts) == "2009/2009-07-04 Lake trip"
    # the old way of calling it, with just the layout, still works
    assert reorganize.target_folder(r, "year_month", facts) == "2009/July"


def test_decade_folders(base, env):  # noqa: F811
    ids = _ids(base)
    lake, alex = ids["Pictures/2005 Lake Trip/DSC0001.jpg"], ids["Pictures/Maine/IMG_1001.jpg"]
    scan_ = ids["Pictures/Downloads 2016-03-02/scan0001.jpg"]

    def to(**o):
        return {m["id"]: m["to"] for m in _preview(base, dest="Photos", scope="all", decades=True, **o)["moves"]}

    ym = to(layout="year_month")
    assert ym[lake] == "Photos/2000s/2005/July/DSC0001.jpg"
    assert ym[alex] == "Photos/2010s/2012/August/IMG_1001.jpg"
    assert ym[scan_] == "Photos/Date unknown/Downloads 2016-03-02/scan0001.jpg"  # not inside a decade
    assert to(layout="year")[lake] == "Photos/2000s/2005/DSC0001.jpg"
    assert to(layout="year_folder")[lake] == "Photos/2000s/2005/Lake Trip/DSC0001.jpg"
    assert to(layout="year_event")[lake].startswith("Photos/2000s/2005/July ")
    assert to(layout="person")[alex] == "Photos/Alex/2010s/2012/IMG_1001.jpg"
    assert to(layout="place")[alex] == "Photos/USA/Maine/Bar Harbor/2010s/2012/IMG_1001.jpg"
    p = _preview(base, dest="Photos", scope="all", layout="year", decades=True)
    assert p["options"]["decades"] is True
    assert {t["name"] for t in p["tree"]} >= {"2000s", "2010s", "Date unknown"}
    assert _preview(base, dest="Photos", scope="all")["options"]["decades"] is False


def test_photos_without_a_sure_date_can_stay_where_they_are(base, env):  # noqa: F811
    ids = _ids(base)
    p = _preview(base, layout="year_month", dest="Photos", scope="all", undated="stay")
    froms = {m["from"] for m in p["moves"]}
    assert "Pictures/Downloads 2016-03-02/scan0001.jpg" not in froms and "Pictures/Misc/old print.png" not in froms
    assert "Pictures/2005 Lake Trip/DSC0001.jpg" in froms
    assert not any(m["to"].startswith("Photos/Date unknown/") for m in p["moves"])
    assert p["left_undated"] >= 3 and p["options"]["undated"] == "stay"
    plain = _preview(base, layout="year_month", dest="Photos", scope="all")
    assert plain["left_undated"] == 0 and plain["options"]["undated"] == "folder"
    assert plain["count"] == p["count"] + p["left_undated"]
    # nothing moves for them when applied either
    _post(base, "/api/reorganize/apply", {"run": p["run"], "confirm": True})
    assert _wait(base)["state"] == "done"
    assert os.path.exists(os.path.join(env, "Pictures", "Downloads 2016-03-02", "scan0001.jpg"))
    d = json.loads(call(base, f"/api/photo/{ids['Pictures/Misc/old print.png']}")[1])
    assert d["path"] == "Pictures/Misc/old print.png"


def test_photo_and_video_folders_end_up_together(base, env):  # noqa: F811
    from familyphotos import server as srv_mod

    P = os.path.join(env, "Pictures")
    _img(os.path.join(P, "2005 Lake Trip videos", "MVI_0001.jpg"), (1, 2, 3), exif_date="2005:07:05 10:00:00")
    _img(os.path.join(P, "Lake Trip - Photos", "IMG_0002.jpg"), (4, 5, 6), exif_date="2005:07:05 11:00:00")
    _img(os.path.join(P, "Lake Trip", "Videos", "MVI_0003.jpg"), (7, 8, 9), exif_date="2005:07:05 12:00:00")
    _img(os.path.join(env, "Home Movies", "MVI_0004.jpg"), (10, 11, 12), exif_date="2005:08:01 12:00:00")
    _img(os.path.join(env, "DCIM", "100APPLE", "IMG_0005.jpg"), (13, 14, 15), exif_date="2005:08:02 12:00:00")
    _img(os.path.join(P, "Picnic videos", "clip.png"), (16, 17, 18), fmt="PNG")  # no date
    _img(os.path.join(env, "Videos", "tape.png"), (19, 20, 21), fmt="PNG")  # no date
    scan(srv_mod.STATE.lib)

    def to(**o):
        return {m["from"]: m["to"] for m in _preview(base, dest="Photos", scope="all", **o)["moves"]}

    yf = to(layout="year_folder")
    assert yf["Pictures/2005 Lake Trip/DSC0001.jpg"] == "Photos/2005/Lake Trip/DSC0001.jpg"
    assert yf["Pictures/2005 Lake Trip videos/MVI_0001.jpg"] == "Photos/2005/Lake Trip/MVI_0001.jpg"
    assert yf["Pictures/Lake Trip - Photos/IMG_0002.jpg"] == "Photos/2005/Lake Trip/IMG_0002.jpg"
    assert yf["Pictures/Lake Trip/Videos/MVI_0003.jpg"] == "Photos/2005/Lake Trip/MVI_0003.jpg"  # the parent's name
    assert yf["Home Movies/MVI_0004.jpg"] == "Photos/2005/MVI_0004.jpg"
    assert yf["DCIM/100APPLE/IMG_0005.jpg"] == "Photos/2005/IMG_0005.jpg"
    assert yf["Pictures/Picnic videos/clip.png"] == "Photos/Date unknown/Picnic/clip.png"
    assert yf["Videos/tape.png"] == "Photos/Date unknown/tape.png"
    if os.path.exists(os.path.join(env, "Videos", "1996 Birthday.mp4")):  # made only where ffmpeg is installed
        assert yf["Videos/1996 Birthday.mp4"] == "Photos/1996/1996 Birthday.mp4"  # no "Videos" folder
    # the same folders by month: the undated ones too
    ym = to(layout="year_month")
    assert ym["Pictures/Picnic videos/clip.png"] == "Photos/Date unknown/Picnic/clip.png"
    # kept apart, the old folder names stay as they were, under Videos for videos
    sep = to(layout="year_folder", videos="separate")
    assert sep["Pictures/2005 Lake Trip videos/MVI_0001.jpg"] == "Photos/2005/Lake Trip videos/MVI_0001.jpg"
    assert sep["Pictures/Lake Trip/Videos/MVI_0003.jpg"] == "Photos/2005/Videos/MVI_0003.jpg"
    assert sep["Videos/tape.png"] == "Photos/Date unknown/Videos/tape.png"
    if os.path.exists(os.path.join(env, "Videos", "1996 Birthday.mp4")):
        assert sep["Videos/1996 Birthday.mp4"] == "Photos/Videos/1996/Videos/1996 Birthday.mp4"


def test_options_applied_before_month_styles_keep_the_old_month_folders(base, env):  # noqa: F811
    from familyphotos import server as srv_mod

    lib = srv_mod.STATE.lib
    info = json.loads(call(base, "/api/reorganize")[1])
    assert info["options"]["months"] == "name" and info["options"]["decades"] is False  # a new install
    assert info["options"]["undated"] == "folder" and info["options"]["videos"] == "together"
    assert [s["key"] for s in info["month_styles"]] == ["name", "number", "legacy"]
    assert all(s["title"] and s["example"] for s in info["month_styles"])
    assert {lay["key"]: lay["example"] for lay in info["layouts"]}["year_month"] == "2009/July/IMG_1234.jpg"

    reorganize.save_options(lib, {"layout": "year_month", "dest": "Photos", "scope": "outside", "folder": "",
                                  "videos": "together", "names": "keep", "applied": "2026-01-01T00:00:00"})
    info = json.loads(call(base, "/api/reorganize")[1])
    assert info["options"]["months"] == "legacy" and not info["first_time"]
    p = _preview(base, **info["options"])
    to = {m["from"]: m["to"] for m in p["moves"]}
    assert to["Pictures/2005 Lake Trip/DSC0001.jpg"] == "Photos/2005/2005-07 July/DSC0001.jpg"
    # once they choose, their choice is kept
    reorganize.save_options(lib, {**info["options"], "months": "name", "applied": "2026-02-01T00:00:00"})
    assert json.loads(call(base, "/api/reorganize")[1])["options"]["months"] == "name"
    # saved but never applied: the new default
    reorganize.save_options(lib, {"layout": "year", "dest": "Photos"})
    assert json.loads(call(base, "/api/reorganize")[1])["options"]["months"] == "name"


def test_preview_tree_has_pictures_photos_first(base, env):  # noqa: F811
    p = _preview(base, layout="year_month", dest="Photos", scope="all")
    kinds = {m["id"]: m for m in p["moves"]}
    for t in p["tree"]:
        assert 1 <= len(t["thumbs"]) <= 4 and len(t["thumbs"]) == min(4, t["count"])
        assert all(set(x) == {"id", "thumb"} and x["id"] in kinds for x in t["thumbs"])
        for ch in t["children"]:
            assert 1 <= len(ch["thumbs"]) <= min(4, ch["count"])
    y = {t["name"]: t for t in p["tree"]}["2005"]
    assert all(x["thumb"] for x in y["thumbs"]) and all(kinds[x["id"]]["kind"] == "photo" for x in y["thumbs"])
    assert y["children"][0]["thumbs"][0]["id"] in {m["id"] for m in p["moves"] if "/2005/July/" in m["to"]}

    th = reorganize._Thumbs()
    for m in [{"id": 1, "thumb": None, "kind": "photo"}, {"id": 2, "thumb": "v", "kind": "video"},
              {"id": 3, "thumb": "a", "kind": "photo"}]:
        th.add(m)
    assert [x["id"] for x in th.list()] == [3, 2, 1]


def test_month_folders_sort_by_the_calendar():
    names = ["September", "July 4 Lake trip", "August", "Other photos", "July 10"]
    assert sorted(names, key=reorganize._by_date) == ["July 4 Lake trip", "July 10", "August", "September", "Other photos"]

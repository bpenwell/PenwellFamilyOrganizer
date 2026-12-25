"""Archive: photos set aside in _PhotoLibrary/Archive instead of deleted, hidden from searches and counts,
still shown in Similar photos and Duplicates, and put back or deleted for good from the Archive tab."""
import json
import os

from familyphotos import drives

from .test_app import call, env  # noqa: F401
from .test_filing import _until
from .test_manage import _wait_delete, base, manage  # noqa: F401


def _ids(base):  # noqa: F811
    items = json.loads(call(base, "/api/photos?limit=500")[1])["items"]
    return {i["path"]: i["id"] for i in items}


def _run(base, action, sets):  # noqa: F811
    st, body, _ = call(base, "/api/delete", {"sets": sets, "action": action, "confirm": True, "last_ok": True})
    assert st == 200, body
    done = _wait_delete(base)
    assert done["state"] == "done" and not done["errors"], done
    return done


def test_archive_hides_and_restore_brings_back(base, env):  # noqa: F811
    ids = _ids(base)
    soft = ids["Pictures/Focus/soft.jpg"]
    before = json.loads(call(base, "/api/photos?limit=500")[1])["total"]
    tagged = call(base, "/api/tags", {"ids": [soft], "add": [{"group": "Things", "name": "kite"}]})
    assert tagged[0] == 200, tagged
    blurry_before = manage(base)["blurry"]

    # nothing happens without the confirmation
    assert call(base, "/api/delete", {"sets": [{"ids": [soft]}], "action": "archive"})[0] == 400
    done = _run(base, "archive", [{"ids": [soft], "keep_id": None}])
    assert done["archived"] == 1 and done["action"] == "archive"
    src = os.path.join(env, "Pictures", "Focus", "soft.jpg")
    dst = os.path.join(env, drives.LIB_DIR, "Archive", "Pictures", "Focus", "soft.jpg")
    assert not os.path.exists(src) and os.path.exists(dst)

    # gone from the Photos views, searches and counts
    r = json.loads(call(base, "/api/photos?limit=500")[1])
    assert r["total"] == before - 1 and soft not in {i["id"] for i in r["items"]}
    assert json.loads(call(base, "/api/photos?q=kite")[1])["total"] == 0
    m = manage(base)
    assert m["archived"] == 1 and m["blurry"] == blurry_before - 1

    # listed on the Archive tab, with where it came from and the free space
    a = json.loads(call(base, "/api/archive")[1])
    assert a["total"] == 1 and a["items"][0]["archived_from"] == "Pictures/Focus/soft.jpg"
    assert a["disk"]["free"] > 0 and a["bytes"] > 0
    # the viewer still opens it, marked archived, and its tag is kept
    d = json.loads(call(base, f"/api/photo/{soft}")[1])
    assert d["archived"] and not d["can_crop"] and any(t["name"] == "kite" for t in d["tags"])
    assert d["origin"]["orig_path"] == "Pictures/Focus/soft.jpg"

    # a scan leaves it alone (it isn't marked missing, and nothing new is added)
    from familyphotos import server as srv_mod
    from .test_app import scan

    scan(srv_mod.STATE.lib)
    assert json.loads(call(base, "/api/archive")[1])["total"] == 1
    assert json.loads(call(base, "/api/photos?limit=500")[1])["total"] == before - 1

    # put back where it was, tags and all
    done = _run(base, "restore", [{"ids": [soft], "keep_id": None}])
    assert done["restored"] == 1
    assert os.path.exists(src) and not os.path.exists(dst)
    assert json.loads(call(base, "/api/photos?q=kite")[1])["total"] == 1
    assert json.loads(call(base, "/api/archive")[1])["total"] == 0


def test_archived_copy_shows_in_duplicates_marked_and_delete_for_good(base, env):  # noqa: F811
    ids = _ids(base)
    keep, copy = ids["Pictures/Maine/IMG_1001.jpg"], ids["Copies/IMG_1001 copy.jpg"]
    _run(base, "archive", [{"ids": [copy], "keep_id": keep}])
    # a set with only one photo left outside the Archive has nothing more to clean up
    d = json.loads(call(base, "/api/duplicates?similar=1")[1])
    assert not any(copy in {i["id"] for i in g["items"]} for g in d["groups"])
    # a third copy brings the set back, with the archived one marked and never suggested as the keeper
    import shutil

    shutil.copy(os.path.join(env, "Pictures", "Maine", "IMG_1001.jpg"), os.path.join(env, "Copies", "IMG_1001 (2).jpg"))
    from familyphotos import server as srv_mod
    from .test_app import scan

    scan(srv_mod.STATE.lib)
    found = []

    def back():  # while look-alikes are still being checked in the background, the page keeps the last answer for a moment
        d = json.loads(call(base, "/api/duplicates?similar=1")[1])
        found[:] = [g for g in d["groups"] if copy in {i["id"] for i in g["items"]}]
        return found

    _until(back)
    g = found[0]
    assert g["keep"] != copy
    assert next(i for i in g["items"] if i["id"] == copy)["archived"] is True
    assert sum(1 for i in g["items"] if not i["archived"]) == 2

    # deleting from the Archive removes it for good
    done = _run(base, "delete", [{"ids": [copy], "keep_id": None}])
    assert done["deleted"] == 1
    assert not os.path.exists(os.path.join(env, drives.LIB_DIR, "Archive", "Copies", "IMG_1001 copy.jpg"))
    assert json.loads(call(base, "/api/archive")[1])["total"] == 0


def test_similar_photos_include_archived_marked(base):  # noqa: F811
    from familyphotos import similar
    from familyphotos import server as srv_mod

    lib = srv_mod.STATE.lib
    ids = _ids(base)
    sharp, shaky = ids["Pictures/Focus/sharp.jpg"], ids["Pictures/Focus/shaky.jpg"]
    _run(base, "archive", [{"ids": [shaky], "keep_id": None}])
    got = {x["id"]: x for x in similar.similar(lib, sharp, 10, "after-archive")}
    if shaky in got:  # look-alike enough to be listed: it must say it's archived
        assert got[shaky]["archived"] is True
    assert all(x["archived"] is False for i, x in got.items() if i != shaky)


def test_old_deleted_folder_moves_into_archive(base, env):  # noqa: F811
    """Files older versions put in _PhotoLibrary/Deleted become archived photos with their tags."""
    from familyphotos import dupes
    from familyphotos import server as srv_mod

    lib = srv_mod.STATE.lib
    c = lib.conn()
    dupes.ensure_schema(c)
    ids = _ids(base)
    pid = ids["Pictures/Focus/shaky.jpg"]
    row = dict(c.execute("SELECT * FROM photos WHERE id=?", (pid,)).fetchone())
    row.pop("look", None)  # older versions had no look-alike fingerprint
    trash = os.path.join(lib.lib_dir, "Deleted", "Pictures", "Focus", "shaky.jpg")
    os.makedirs(os.path.dirname(trash))
    os.replace(lib.abs_path(row["path"]), trash)
    c.execute("DELETE FROM photos WHERE id=?", (pid,))
    c.execute("INSERT INTO deleted_files (photo_id, orig_path, trash_path, deleted_at, row_json, tags_json)"
              " VALUES (?,?,?,?,?,?)", (pid, row["path"], "Deleted/Pictures/Focus/shaky.jpg", "2026-01-01T00:00:00",
                                        json.dumps(row), "[]"))
    c.commit()
    assert json.loads(call(base, "/api/archive")[1])["old_deleted"] == 1
    st, body, _ = call(base, "/api/archive/adopt-deleted", {})
    assert st == 200 and json.loads(body)["moved"] == 1, body
    a = json.loads(call(base, "/api/archive")[1])
    assert a["old_deleted"] == 0 and a["total"] == 1
    assert a["items"][0]["archived_from"] == "Pictures/Focus/shaky.jpg"
    assert os.path.exists(os.path.join(env, drives.LIB_DIR, "Archive", "Pictures", "Focus", "shaky.jpg"))
    # and it can be put back from there
    _run(base, "restore", [{"ids": [a["items"][0]["id"]], "keep_id": None}])
    assert os.path.exists(os.path.join(env, "Pictures", "Focus", "shaky.jpg"))

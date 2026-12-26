"""Archive: photos set aside in _PhotoLibrary/Archive instead of deleted, hidden from searches and counts,
still shown in Similar photos, never in Duplicates, and put back or deleted for good from the Archive tab."""
import json
import os

from familyphotos import drives

from .test_app import blur_lib, call, env  # noqa: F401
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


def _find(url):
    """The sets of Duplicates, once the look-alikes in the background are in the answer."""
    from familyphotos import server as srv_mod

    _until(lambda: not (srv_mod.STATE.looks and srv_mod.STATE.looks.state == "working"))
    return json.loads(call(url, "/api/duplicates?similar=1")[1])


def _copy_and_scan(env, src, *names):  # noqa: F811
    import shutil

    from familyphotos import server as srv_mod
    from .test_app import scan

    for name in names:
        os.makedirs(os.path.dirname(os.path.join(env, name)), exist_ok=True)
        shutil.copy(os.path.join(env, src), os.path.join(env, name))
    scan(srv_mod.STATE.lib)


def test_archived_photos_are_in_no_set_and_no_count_of_duplicates(base, env):  # noqa: F811
    src = "Pictures/Maine/IMG_1001.jpg"
    _copy_and_scan(env, src, "Copies/two.jpg", "Copies/three.jpg", "Copies/four.jpg")
    ids = _ids(base)
    keep, gone = ids[src], [ids["Copies/two.jpg"], ids["Copies/three.jpg"], ids["Copies/four.jpg"], ids["Copies/IMG_1001 copy.jpg"]]
    _run(base, "archive", [{"ids": gone, "keep_id": keep}])
    d = _find(base)
    assert not any(keep in {i["id"] for i in g["items"]} for g in d["groups"])  # only the kept one is left: nothing to clean up

    # a new copy comes in: it is shown beside the one that was kept, without the four that were archived
    _copy_and_scan(env, src, "New phone/five.jpg")
    new = _ids(base)["New phone/five.jpg"]
    d = _find(base)
    assert not any(set(gone) & {i["id"] for i in g["items"]} for g in d["groups"])
    g = next(g for g in d["groups"] if new in {i["id"] for i in g["items"]})
    assert {i["id"] for i in g["items"]} == {keep, new} and g["keep"] == keep
    assert "You kept this one before" in g["items"][0]["why"]
    assert d["extra_files"] == sum(len(g["items"]) - 1 for g in d["groups"])

    # one that is put back is a copy again
    _run(base, "restore", [{"ids": gone[:1], "keep_id": None}])
    g = next(g for g in _find(base)["groups"] if new in {i["id"] for i in g["items"]})
    assert {i["id"] for i in g["items"]} == {keep, new, gone[0]}

    # deleting from the Archive removes it for good
    assert _run(base, "delete", [{"ids": gone[1:], "keep_id": None}])["deleted"] == 3
    assert json.loads(call(base, "/api/archive")[1])["total"] == 0


def test_not_duplicates_holds_when_one_of_the_set_was_archived(base, env):  # noqa: F811
    """Older versions counted archived photos in a set, so the ones marked then have them in."""
    from familyphotos import dupes
    from familyphotos import server as srv_mod

    src = "Pictures/Maine/IMG_1001.jpg"
    _copy_and_scan(env, src, "Copies/two.jpg")
    ids = _ids(base)
    trio = [ids[src], ids["Copies/two.jpg"], ids["Copies/IMG_1001 copy.jpg"]]
    _run(base, "archive", [{"ids": trio[1:2], "keep_id": trio[0]}])
    lib = srv_mod.STATE.lib
    has = lambda: any(trio[0] in {i["id"] for i in g["items"]} for g in dupes.find_groups(lib)["groups"])  # noqa: E731
    assert has()
    dupes.keep_all(lib, [dupes.group_key(trio)])
    assert not has()
    # "Show them again" knows the set by the photos that are left in it
    d = dupes.find_groups(lib)
    key = dupes.group_key([trio[0], trio[2]])
    assert key in [k for keys in d["kept_keys"].values() for k in keys]
    dupes.keep_all(lib, [key], on=False)
    assert has()


def test_a_new_photo_like_an_archived_one_is_offered_beside_the_one_kept(blur_lib, env):  # noqa: F811
    """The new one looks like the archived one, and too little like the kept one to be found with it."""
    from familyphotos import archive, dupes
    from .test_app import _textured, scan

    lib, c = blur_lib, blur_lib.conn()
    pid = lambda name: c.execute("SELECT id FROM photos WHERE filename=?", (name,)).fetchone()[0]  # noqa: E731
    kept, old = pid("sharp.jpg"), pid("shaky.jpg")
    assert archive.archive_files(lib, [old], keep_id=kept)["archived"] == 1
    _textured(os.path.join(env, "New phone", "new.jpg"), blur_radius=3)
    scan(lib)
    new = pid("new.jpg")
    look = bytes(range(256))
    c.execute("UPDATE photos SET dhash='', date_source='file'")
    for i, bits in ((kept, 0x0F0F0F0F0F0F0F0F), (old, 0x0F0F0F0F0F0F0F00), (new, 0x0F0F0F0F0F0F0000)):  # 4 bits from one to the next
        c.execute("UPDATE photos SET dhash=?, look=? WHERE id=?", (f"{bits:016x}808080", look, i))
    c.commit()
    sets = lambda: [({i["id"] for i in g["items"]}, g["keep"]) for g in dupes.find_groups(lib)["groups"] if new in {i["id"] for i in g["items"]}]  # noqa: E731
    assert sets() == [({kept, new}, kept)]
    # one that was there already when the other was archived was looked at then
    c.execute("UPDATE photos SET added_at='2001-01-01T00:00:00' WHERE id=?", (new,))
    assert sets() == []
    c.execute("UPDATE photos SET added_at='2999-01-01T00:00:00' WHERE id=?", (new,))
    # the kept one was archived later for a third photo: that one is offered
    third = pid("soft.jpg")
    c.commit()
    assert archive.archive_files(lib, [kept], keep_id=third)["archived"] == 1
    c.execute("UPDATE photos SET dhash='0f0f0f0ff0f0f0f0808080', look=? WHERE id=?", (look, third))
    c.commit()
    assert sets() == [({third, new}, third)]
    # a bigger picture than the one kept before is the one to suggest
    c.execute("UPDATE photos SET width=width*3, height=height*3 WHERE id=?", (new,))
    c.commit()
    assert sets() == [({third, new}, new)]
    dupes.keep_all(lib, [dupes.group_key([third, new])])
    assert sets() == []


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

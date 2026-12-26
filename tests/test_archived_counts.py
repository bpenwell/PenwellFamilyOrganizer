"""Archived photos are set aside: nothing in them is counted as still to do, or as part of the album (the face sorter's own lists
are in test_people.py)."""
import json
import urllib.request

from familyphotos import dupes, faces, people

from .test_app import env, lib  # noqa: F401  (fixtures)
from .test_manage import base  # noqa: F401  (fixture)
from .test_faces import face_ids, group_of, run_faces

LAKE = "Pictures/2005 Lake Trip/DSC000{}.jpg"
SCAN = "Pictures/Downloads 2016-03-02/scan0001.jpg"  # jo and someone else


def _ids(lib, *paths):
    return [lib.conn().execute("SELECT id FROM photos WHERE path=? OR archived_from=?", (p, p)).fetchone()[0] for p in paths]


def _do(lib, ids, action):
    job = dupes.Deleter(lib, [(ids, None)], action=action).start()
    job.thread.join(60)
    assert not job.result["errors"], job.result
    return job.result


def _manage(base):
    with urllib.request.urlopen(base + "/api/manage") as r:
        return json.load(r)


def test_manage_counts_the_same_faces_as_the_people_page(base):
    from familyphotos import server as srv_mod

    lib = srv_mod.STATE.lib
    run_faces(lib)
    faces.name_faces(lib, face_ids(lib, LAKE.format(2)), "Alex")
    c = lib.conn()
    jo = face_ids(lib, SCAN, 0)
    c.execute("UPDATE faces SET person='Alex', person_source='suggested', match=0.45 WHERE id=?", (jo,))
    c.commit()
    before = _manage(base)
    assert before["faces_groups"] == faces.groups(lib)["total"] == 2 and before["faces_guesses"] >= 1
    _do(lib, _ids(lib, LAKE.format(3), LAKE.format(4), SCAN), "archive")  # every photo with Jo in it
    after = _manage(base)
    assert after["faces_groups"] == faces.groups(lib)["total"] == 1
    assert after["faces_guesses"] == faces.summary(lib)["suggested"] == 0  # both guesses were in those photos


def test_archiving_the_other_copies_leaves_no_group_of_one(lib):  # noqa: F811
    run_faces(lib)
    jo = face_ids(lib, SCAN, 0)
    gid = group_of(lib, jo)
    assert len(faces.group_ids(lib, gid)) == 3
    three, four = _ids(lib, LAKE.format(3), LAKE.format(4))
    _do(lib, [three], "archive")
    assert len(faces.group_ids(lib, gid)) == 2  # still two to compare: it stays a group
    _do(lib, [four], "archive")
    assert group_of(lib, jo) is None and all(g["faces"] > 1 for g in faces.groups(lib)["groups"])
    assert jo in [f["id"] for f in faces.unsorted_faces(lib)["faces"]]  # not lost: it waits with the faces without a group
    faces.refresh(lib)  # grouping everything again doesn't bring it back
    assert group_of(lib, jo) is None
    _do(lib, [three, four], "restore")
    faces.refresh(lib)
    assert len(faces.group_ids(lib, group_of(lib, jo))) == 3


def test_a_check_of_the_faces_only_tells_about_photos_that_are_there(lib):  # noqa: F811
    run_faces(lib)
    _do(lib, _ids(lib, LAKE.format(4)), "archive")
    known = faces.summary(lib)["auto"]  # from the names in a photo's own tags
    r = faces.name_faces(lib, face_ids(lib, LAKE.format(2)), "Alex")
    # DSC0001, its copy and the one in Maine; the archived one gets its name too, for when it is put back
    assert r["auto"] == faces.summary(lib)["auto"] == 3 and r["new_auto"] == 3 - known and r["photos"] == 4
    archived = lib.conn().execute("SELECT f.person FROM faces f JOIN photos p ON p.id=f.photo_id WHERE p.status='archived' AND f.person_source='auto'").fetchall()
    assert [x[0] for x in archived] == ["Alex"]


def test_people_map_tags_and_events_leave_archived_photos_out(lib):  # noqa: F811
    c = lib.conn()
    ids = [r[0] for r in c.execute("SELECT id FROM photos WHERE kind='photo' AND event_id=(SELECT event_id FROM photos WHERE path=?)", (LAKE.format(1),))]
    other = c.execute("SELECT id FROM photos WHERE path=?", (SCAN,)).fetchone()[0]
    for i in (*ids, other):
        lib.set_tag(i, "People", "Sam Sample", source="user")
    c.commit()
    before = lib.stats()
    _do(lib, ids, "archive")
    after = lib.stats()
    assert next(n for n in people.graph(lib)["nodes"] if n["name"] == "Sam Sample")["photos"] == 1
    assert after["tagged"] == before["tagged"] - len(ids)
    assert after["events"] == before["events"] - 1 and after["events_untagged"] == before["events_untagged"] - 1


def test_deleting_doesnt_count_archived_photos_back_into_an_event(lib):  # noqa: F811
    c = lib.conn()
    a, b = _ids(lib, LAKE.format(1), LAKE.format(2))
    ev = c.execute("SELECT event_id FROM photos WHERE id=?", (a,)).fetchone()[0]
    n = c.execute("SELECT photo_count FROM events WHERE id=?", (ev,)).fetchone()[0]
    _do(lib, [a], "archive")
    _do(lib, [b], "delete")
    assert c.execute("SELECT photo_count FROM events WHERE id=?", (ev,)).fetchone()[0] == n - 2

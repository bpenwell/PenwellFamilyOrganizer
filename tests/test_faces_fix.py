"""Fixing faces (2.3): moving faces between people fixes the photos' tags, removing a People tag unnames the
face, leftover faces are named from the photo's tags, the "Don't know yet" pile, look-alike counts, People
details and the People map."""
from familyphotos import faces, people
from familyphotos.catalog import Library
from familyphotos.faces import FaceJob

from .test_app import env, lib  # noqa: F401  (fixtures)
from .test_faces import face_ids, group_of, run_faces

LAKE1 = "Pictures/2005 Lake Trip/DSC0001.jpg"   # alex, sam
LAKE2 = "Pictures/2005 Lake Trip/DSC0002.jpg"   # alex
LAKE3 = "Pictures/2005 Lake Trip/DSC0003.jpg"   # sam, jo


def _pid(lib, path):
    return lib.conn().execute("SELECT id FROM photos WHERE path=?", (path,)).fetchone()[0]


def _people_on(lib, path):
    return sorted(t["name"] for t in lib.photo_tags(_pid(lib, path)) if t["grp"] == "People" and t["status"] != "rejected")


def _face(lib, fid):
    return lib.conn().execute("SELECT * FROM faces WHERE id=?", (fid,)).fetchone()


def test_wrong_name_moved_to_the_right_person_fixes_every_photo(lib):
    run_faces(lib)
    # the family names a whole group "Sam" by mistake (it's Alex): every Alex photo gets a Sam tag
    gid = group_of(lib, face_ids(lib, LAKE2, 0))
    alex_faces = [f["id"] for f in faces.group_faces(lib, gid)]
    faces.name_faces(lib, alex_faces, "Sam")
    assert "Sam" in _people_on(lib, LAKE2)
    # fixed from Sam's face list: the wrong ones go to Alex (a new name), and the tags follow
    r = faces.name_faces(lib, alex_faces, "Alex")
    assert r["name"] == "Alex"
    assert _people_on(lib, LAKE2) == ["Alex"]
    assert "Sam" in (_face(lib, alex_faces[0])["rejected"] or "")  # matching never gives them back to Sam
    lake1 = _people_on(lib, LAKE1)
    assert "Alex" in lake1


def test_removing_a_people_tag_unnames_the_face(lib, monkeypatch):
    run_faces(lib)
    fid = face_ids(lib, LAKE2, 0)
    faces.name_faces(lib, [fid], "Megan")
    assert _people_on(lib, LAKE2) == ["Megan"]
    from familyphotos import server as srv

    monkeypatch.setattr(srv.STATE, "require_organize", lambda: lib)
    tid = lib.tag_id("People", "Megan", create=False)
    srv.edit_tags({"ids": [_pid(lib, LAKE2)], "remove": [tid]})
    f = _face(lib, fid)
    assert f["person"] is None and "Megan" in f["rejected"]
    assert not faces.person_faces(lib, "Megan")["user"]


def test_last_face_named_from_the_photos_tags(lib):
    run_faces(lib)
    pid = _pid(lib, LAKE3)
    sam, jo = face_ids(lib, LAKE3)
    lib.set_tag(pid, "People", "Sam", "user")
    lib.set_tag(pid, "People", "Jo", "user")
    lib.conn().commit()
    # two people tagged, two faces, nobody named: can't tell who is who yet
    faces.refresh(lib)
    assert _face(lib, sam)["person"] is None and _face(lib, jo)["person"] is None
    # name one: the other face must be the other tagged person
    faces.name_faces(lib, [sam], "Sam")
    f = _face(lib, jo)
    assert (f["person"], f["person_source"]) == ("Jo", "auto")
    # ...unless the family said it isn't
    faces.not_person(lib, [jo], "Jo")
    assert _face(lib, jo)["person"] is None


def test_dont_know_them_keeps_faces_nameable(lib):
    run_faces(lib)
    gid = group_of(lib, face_ids(lib, LAKE3, 1))
    ids = [f["id"] for f in faces.group_faces(lib, gid)]
    faces.set_unknown(lib, ids)
    assert all(_face(lib, i)["status"] == "ok" and _face(lib, i)["unknown"] == 1 for i in ids)
    assert faces.summary(lib)["unknown"] == len(ids)
    assert gid not in {g["id"] for g in faces.groups(lib)["groups"]}
    faces.refresh(lib)  # regrouping leaves them out
    assert all(_face(lib, i)["cluster_id"] is None for i in ids)
    pile = faces.unsorted_faces(lib, unknown=True)
    assert {f["id"] for f in pile["faces"]} == set(ids)
    assert not {f["id"] for f in faces.unsorted_faces(lib)["faces"]} & set(ids)
    faces.name_faces(lib, ids[:1], "Jo")  # someone knows them after all
    assert _face(lib, ids[0])["unknown"] == 0


def test_unsorted_most_look_alikes_first_and_tag_hints(lib):
    run_faces(lib)
    # break up the groups so everything is unsorted
    c = lib.conn()
    c.execute("UPDATE faces SET cluster_id=NULL, solo=1")
    c.commit()
    out = faces.unsorted_faces(lib)
    alike = [f["alike"] for f in out["faces"]]
    assert alike == sorted(alike, reverse=True) and alike[0] >= 3
    maine = [f for f in out["faces"] if f["path"].endswith("IMG_1001.jpg")]
    assert not maine or maine[0]["tagged"] == ["Alex"]
    first = out["faces"][0]["id"]
    near = faces.alike(lib, first)
    assert near[0] == first and len(near) >= 3


def test_group_faces_most_alike_first(lib):
    run_faces(lib)
    gid = group_of(lib, face_ids(lib, LAKE2, 0))
    fl = faces.group_faces(lib, gid)
    fits = [f["fit"] for f in fl]
    assert fits == sorted(fits, reverse=True)
    pf = faces.person_faces(lib, "Nobody")
    assert pf == {"suggested": [], "auto": [], "user": []}


def test_refresh_job_opens_no_photos(lib):
    run_faces(lib)

    class Boom:
        def analyze(self, img, hint=""):
            raise AssertionError("refresh shouldn't look at photos")

    job = FaceJob(Library(lib.drive_root, lib.lib_dir), engine_factory=Boom, refresh_only=True).start()
    job._thread.join(30)
    assert job.state == "done" and "Checked the other faces again" in job.message and job.result is not None
    assert lib.meta_get("faces_state", "") == "done"  # a refresh never asks to be carried on after a restart


def test_people_details_links_and_map(lib):
    lib.set_tag(_pid(lib, LAKE1), "People", "Sam", "user")
    lib.set_tag(_pid(lib, LAKE1), "People", "Alex", "user")
    lib.conn().commit()
    d = people.save_details(lib, "alex", {"relation": "Brother", "location": "Maine", "known_from": "", "work_school": "Lakeside High"},
                            [{"other": "Sam", "kind": "sibling"}, {"other": "Pat Sample", "kind": "parent"}])
    assert d["name"] == "Alex" and d["relation"] == "Brother" and d["known_from"] is None
    assert {(x["other"], x["kind"]) for x in d["links"]} == {("Sam", "sibling"), ("Pat Sample", "parent")}
    assert people.find(lib, "Pat Sample") == "Pat Sample"  # a new name became a person
    # seen from the other side
    assert people.details(lib, "Pat Sample")["links"] == [{"other": "Alex", "kind": "child", "note": None}]
    g = people.graph(lib, together_min=1)
    assert {n["name"] for n in g["nodes"]} >= {"Alex", "Sam", "Pat Sample"}
    assert {"a": "Alex", "b": "Sam", "photos": 1} in g["together"] or {"a": "Sam", "b": "Alex", "photos": 1} in g["together"]
    # merging and deleting keep the links tidy
    people.merge(lib, "Pat Sample", "Mom")
    assert people.details(lib, "Alex")["links"][0]["other"] in ("Mom", "Sam")
    assert ("Mom", "parent") in {(x["other"], x["kind"]) for x in people.details(lib, "Alex")["links"]}
    assert people.details(lib, "Mom")["relation"] is None
    people.delete(lib, "Sam")
    assert [x["other"] for x in people.details(lib, "Alex")["links"]] == ["Mom"]
    assert people.details(lib, "Alex")["location"] == "Maine"


def test_corrections_are_learned_and_counted(lib):
    """Naming faces matches the others straight away and says how many more it found; a re-match says what
    changed and resets the "corrections since" count shown on the People page."""
    run_faces(lib)
    gid = group_of(lib, face_ids(lib, LAKE2, 0))
    members = [f["id"] for f in faces.group_faces(lib, gid)]
    r = faces.name_faces(lib, members[:2], "Alex")
    assert r["new_auto"] == len(members) - 2  # the rest of the group, newly recognized
    assert faces.summary(lib)["edits_since_rematch"] == 2
    again = faces.match_all(lib)  # nothing new taught: nothing changes
    assert again["new_auto"] == 0 and again["new_suggested"] == 0 and again["dropped"] == 0
    out = faces.not_person(lib, members[2:3], "Alex")
    assert out["new_auto"] == 0
    assert faces.summary(lib)["edits_since_rematch"] == 3
    job = FaceJob(Library(lib.drive_root, lib.lib_dir), refresh_only=True).start()
    job._thread.join(30)
    assert job.state == "done" and job.message.startswith("Checked the other faces again")
    assert faces.summary(lib)["edits_since_rematch"] == 0


def test_alike_faces_lists_the_lookalikes_with_the_clicked_face_first(lib):
    run_faces(lib)
    pile = faces.unsorted_faces(lib)["faces"]
    f = pile[0]
    got = faces.alike_faces(lib, f["id"])
    assert got[0]["id"] == f["id"] and len(got) == f["alike"] + 1
    assert all("path" in x and "tagged" in x for x in got)

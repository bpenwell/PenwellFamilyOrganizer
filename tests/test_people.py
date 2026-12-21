"""People: one name per person, merging, splitting, deleting, clean-up suggestions."""
import json

from familyphotos import people, search

from .test_app import call, env, lib, server  # noqa: F401  (fixtures)


def _pid(lib, name):
    return lib.conn().execute("SELECT id FROM photos WHERE filename=?", (name,)).fetchone()[0]


def _people_on(lib, pid):
    return sorted(t["name"] for t in lib.photo_tags(pid) if t["grp"] == "People" and t["status"] != "rejected")


def _all_people(lib):
    return sorted(r[0] for r in lib.conn().execute("SELECT name FROM tags WHERE grp='People'"))


def test_several_people_in_one_name():
    assert people.several_people("Sam and Alex") == ["Sam", "Alex"]
    assert people.several_people("Sam, Alex") == ["Sam", "Alex"]
    assert people.several_people("Sam & Alex Sample") == ["Sam", "Alex Sample"]
    assert people.several_people("Sam / Alex; Jo") == ["Sam", "Alex", "Jo"]
    assert people.several_people("Andy Sanderson") == []  # "and" inside a word isn't a separator
    assert people.several_people("Sam") == []
    assert people.several_people("Sam, sam") == []


def test_merge_combines_photos_details_and_keeps_the_old_name_searchable(lib):
    a, b = _pid(lib, "DSC0001.jpg"), _pid(lib, "DSC0002.jpg")
    lib.set_tag(a, "People", "sam", "user")
    lib.set_tag(b, "People", "Sam Sample", "user")
    lib.set_tag(a, "People", "Sam Sample", "claude", 0.6, "review")
    lib.set_person("sam", "1990", "Sammy")
    lib.set_person("Sam Sample", None, None)
    lib.conn().commit()
    out = people.merge(lib, "sam", "Sam Sample")
    assert out["name"] == "Sam Sample" and out["merged"]
    assert "sam" not in _all_people(lib)
    assert _people_on(lib, a) == ["Sam Sample"] and _people_on(lib, b) == ["Sam Sample"]
    # the family's own tag beat Claude's unsure one on the photo that had both
    tid = lib.tag_id("People", "Sam Sample", create=False)
    row = lib.conn().execute("SELECT source, status FROM photo_tags WHERE photo_id=? AND tag_id=?", (a, tid)).fetchone()
    assert (row["source"], row["status"]) == ("user", "ok")
    p = lib.conn().execute("SELECT * FROM people WHERE name='Sam Sample'").fetchone()
    assert p["birth_date"] == "1990" and set(p["aliases"].split(",")) == {"Sammy", "sam"}
    assert len(search.find_photos(lib, {"q": ["sam"]})["items"]) >= 2


def test_rename_that_only_changes_capitals_fixes_the_tag(lib):
    a = _pid(lib, "DSC0001.jpg")
    lib.set_tag(a, "People", "sam sample", "user")
    lib.conn().commit()
    out = people.merge(lib, "sam sample", "Sam Sample")
    assert out == {"name": "Sam Sample", "merged": False, "photos": 0}
    assert "sam sample" not in _all_people(lib) and "Sam Sample" in _all_people(lib)
    assert "Sam Sample" in _people_on(lib, a)


def test_split_and_delete(lib):
    a = _pid(lib, "DSC0001.jpg")
    lib.set_tag(a, "People", "Sam and Alex", "user")
    lib.set_tag(a, "People", "Jo", "user")
    lib.set_person("Alex", "1985", None)
    lib.conn().commit()
    out = people.split(lib, "Sam and Alex")
    assert out["names"] == ["Sam", "Alex"]
    assert _people_on(lib, a) == ["Alex", "Jo", "Sam"]
    assert lib.conn().execute("SELECT birth_date FROM people WHERE name='Alex'").fetchone()[0] == "1985"
    assert people.delete(lib, "jo") == {"name": "Jo", "photos": 1}
    assert _people_on(lib, a) == ["Alex", "Sam"] and "Jo" not in _all_people(lib)
    assert len(search.find_photos(lib, {"q": ["DSC0001"]})["items"]) >= 1, "the photo itself stays"


def test_suggestions(lib):
    a, b, c = _pid(lib, "DSC0001.jpg"), _pid(lib, "DSC0002.jpg"), _pid(lib, "DSC0003.jpg")
    lib.set_tag(a, "People", "sam", "user")
    lib.set_tag(b, "People", "Sam Sample", "user")
    lib.set_tag(c, "People", "Sam Sample", "user")
    lib.set_tag(a, "People", "Jo and Alex", "user")
    lib.set_tag(a, "People", "Kim Lee", "user")
    lib.set_tag(b, "People", "kim  lee", "user")
    lib.set_tag(a, "People", "Pat", "user")
    lib.set_tag(b, "People", "Pat One", "user")
    lib.set_tag(c, "People", "Pat Two", "user")  # two full names start with Pat: not suggested
    lib.conn().commit()
    s = people.suggestions(lib)
    merges = {(x["from"], x["into"]) for x in s if x["kind"] == "merge"}
    assert ("sam", "Sam Sample") in merges
    assert any({x["from"], x["into"]} == {"Kim Lee", "kim  lee"} for x in s if x["kind"] == "merge")
    assert not any("Pat" in (x.get("from", "") + x.get("into", "")) for x in s)
    assert any(x["kind"] == "split" and x["parts"] == ["Jo", "Alex"] for x in s)
    people.not_the_same(lib, "sam", "Sam Sample")
    assert ("sam", "Sam Sample") not in {(x["from"], x["into"]) for x in people.suggestions(lib) if x["kind"] == "merge"}


def _post(server, path, body):
    code, data, _ = call(server, path, body)
    return code, json.loads(data)


def test_people_api(lib, server):
    from familyphotos import server as srv_mod

    vid = json.loads(call(server, "/api/drives")[1])["drives"][0]["volume_id"]
    assert _post(server, "/api/open", {"volume_id": vid})[0] == 200

    code, out = _post(server, "/api/people", {"name": "Robin and Casey", "add": True})
    assert code == 200 and out["split"] and out["added"] == ["Robin", "Casey"]
    code, out = _post(server, "/api/people", {"name": "robin", "add": True})
    assert code == 409 and "Robin is already" in out["error"]
    code, out = _post(server, "/api/people", {"name": "Robin", "rename_to": "Casey"})
    assert code == 409 and "Merge Robin into Casey?" in out["error"]
    code, out = _post(server, "/api/people", {"name": "Robin", "rename_to": "Casey", "merge": True})
    assert code == 200 and out["name"] == "Casey"
    code, out = _post(server, "/api/people", {"name": "Casey", "rename_to": "Casey, Jo"})
    assert code == 400 and "several people" in out["error"]
    # Add tag › People with two names makes two tags
    lib = srv_mod.STATE.lib
    pid = lib.conn().execute("SELECT id FROM photos WHERE kind='photo' LIMIT 1").fetchone()[0]
    code, out = _post(server, "/api/tags", {"ids": [pid], "add": [{"group": "People", "name": "Jo and casey"}]})
    assert code == 200 and out["split_into"] == ["Jo", "casey"]
    assert {"Casey", "Jo"} <= set(_people_on(lib, pid)) and "casey" not in _people_on(lib, pid)
    code, out = _post(server, "/api/people/delete", {"name": "Jo"})
    assert code == 200 and out["photos"] == 1


def test_search_for_several_people(lib):
    ids = [r[0] for r in lib.conn().execute("SELECT id FROM photos WHERE kind='photo' ORDER BY id LIMIT 4")]
    for pid, who in zip(ids, (["Robin Sample", "Casey Sample", "Jo Sample"], ["Robin Sample", "Casey Sample"],
                              ["Robin Sample"], ["Jo Sample"])):
        for n in who:
            lib.set_tag(pid, "People", n, "user")
    lib.conn().commit()
    q = "teach todd, robin sample, casey sample, jo sample"  # nobody is called "teach todd"
    r = search.find_photos(lib, {"q": [q]})
    assert r["people"]["mode"] == "some" and r["people"]["all"] == 0
    assert r["people"]["by_count"] == {"3": 1, "2": 1, "1": 2}
    assert [i["id"] for i in r["items"][:2]] == [ids[0], ids[1]], "the photos with the most of them first"
    assert r["total"] == 4 and "teach" in " ".join(r["people"]["ignored"])
    # everyone in one photo: the usual all-of-them search, with a count of the others
    r = search.find_photos(lib, {"q": ["robin sample, casey sample"]})
    assert r["total"] == 2 and r["people"]["all"] == 2 and r["people"]["total"] == 3 and "mode" not in r["people"]
    r = search.find_photos(lib, {"q": ["robin sample, casey sample"], "people": ["any"]})
    assert r["total"] == 3 and r["people"]["mode"] == "some"


def test_archived_photos_leave_the_face_sorter_and_people_counts(lib):  # noqa: F811
    """Archived photos keep their faces and tags (for putting back) but are left out like any live-photos list."""
    import numpy as np

    from familyphotos import faces

    emb = np.ones(128, dtype=np.float32).tobytes()
    c = lib.conn()
    a, b = [r[0] for r in c.execute("SELECT id FROM photos WHERE kind='photo' ORDER BY id LIMIT 2")]
    for pid, person, src in ((a, "Sam Sample", "user"), (b, "Sam Sample", "user"), (a, None, None), (b, None, None)):
        c.execute("INSERT INTO faces(photo_id, x, y, w, h, score, embedding, person, person_source, status)"
                  " VALUES (?,?,?,?,?,?,?,?,?, 'ok')", (pid, 0, 0, 10, 10, 0.9, emb, person, src))
    lib.set_tag(a, "People", "Sam Sample", source="user")
    lib.set_tag(b, "People", "Sam Sample", source="user")
    c.commit()
    before = faces.summary(lib)
    assert before["confirmed"] == 2 and before["unsorted"] == 2
    c.execute("UPDATE photos SET status='archived' WHERE id=?", (b,))
    c.commit()
    after = faces.summary(lib)
    assert after["confirmed"] == 1 and after["unsorted"] == 1
    assert faces.people_faces(lib)["sam sample"]["confirmed"] == 1
    assert [f["photo_id"] for f in faces.person_faces(lib, "Sam Sample")["user"]] == [a]
    assert faces.unsorted_faces(lib)["total"] == 1
    assert faces.person_photo_count(lib, "Sam Sample") == 1
    assert {p["name"]: p["n"] for p in lib.people()}["Sam Sample"] == 1

"""Many changes to who is who in a row: each is saved at once, the other faces are checked once after the last,
only what changed is written, and a check never writes over a change made meanwhile."""
import json

import pytest

from familyphotos import faces, licensing

from .test_app import call, env, lib, server  # noqa: F401  (fixtures and helper)
from .test_faces import face_ids, group_of, run_faces
from .test_faces_fix import LAKE2, _face, _people_on


def _alex(lib):  # noqa: F811
    run_faces(lib)
    ids = [f["id"] for f in faces.group_faces(lib, group_of(lib, face_ids(lib, LAKE2, 0)))]
    faces.name_faces(lib, ids[:1], "Alex")
    return ids


def test_checking_again_writes_only_what_changed(lib):  # noqa: F811
    _alex(lib)
    c = lib.conn()
    before = c.total_changes
    faces.match_all(lib)
    assert c.total_changes - before <= 2  # the note that it's done, not every face and tag again


def test_a_removal_saves_without_checking_every_face(lib, monkeypatch):  # noqa: F811
    _alex(lib)
    fid = face_ids(lib, LAKE2, 0)
    assert "Alex" in _people_on(lib, LAKE2)
    real = faces.match_all
    monkeypatch.setattr(faces, "match_all", lambda *a, **k: pytest.fail("checked every face"))
    faces.not_person(lib, [fid], "Alex", match=False)
    assert _face(lib, fid)["person"] is None and "Alex" not in _people_on(lib, LAKE2)  # the photo's tag went too
    assert faces.match_due(lib)
    real(lib)
    assert not faces.match_due(lib)
    assert "Alex" not in _people_on(lib, LAKE2)


def test_a_check_gives_way_to_a_change_made_meanwhile(lib, monkeypatch):  # noqa: F811
    ids = _alex(lib)
    auto = next(i for i in ids if _face(lib, i)["person_source"] == "auto")
    scores = faces._scores

    def slow(*a):
        monkeypatch.setattr(faces, "_scores", scores)
        faces.not_person(lib, [auto], "Alex", match=False)  # said while the faces were being compared
        return scores(*a)

    monkeypatch.setattr(faces, "_scores", slow)
    assert faces.match_all(lib, give_way=True)["superseded"]
    assert faces.match_due(lib) and _face(lib, auto)["person"] is None
    # a check that doesn't give way (Look for faces) leaves that face alone as well
    monkeypatch.setattr(faces, "_scores", slow)
    faces.match_all(lib)
    assert _face(lib, auto)["person"] is None and faces.match_due(lib)
    assert "superseded" not in faces.match_all(lib, give_way=True)
    assert _face(lib, auto)["person"] is None and not faces.match_due(lib)


def test_the_page_is_told_to_check_later(server, lib):  # noqa: F811
    from familyphotos import drives
    from familyphotos import server as srv_mod

    srv_mod.open_library(drives.list_drives()[0]["volume_id"])
    ids = _alex(lib)
    assert not json.loads(call(server, "/api/status")[1])["match_later"]
    r = json.loads(call(server, "/api/faces/not", {"face_ids": ids[:1], "name": "Alex"})[1])
    assert r["changed"] == 1 and r["match_later"] and "new_auto" not in r
    assert json.loads(call(server, "/api/status")[1])["match_later"]  # still so when the app is opened again
    st, body, _ = call(server, "/api/faces/match", {})
    assert st == 200 and "new_auto" in json.loads(body)
    assert not json.loads(call(server, "/api/status")[1])["match_later"]


def test_without_a_key_the_check_only_follows_a_change(lib, monkeypatch):  # noqa: F811
    monkeypatch.setattr(licensing, "open_library", lambda: lib)
    monkeypatch.setattr(licensing, "status", lambda: {"unlocked": False})
    _alex(lib)
    assert not licensing.allowed("/api/faces/match", {})
    lib.meta_set(faces.MATCH_DUE, 1)
    assert licensing.allowed("/api/faces/match", {})

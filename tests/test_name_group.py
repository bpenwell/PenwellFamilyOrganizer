"""Naming a whole group at once, a few wrong faces and all: what was clicked away is remembered, what doesn't clearly
belong isn't confirmed, and the names and corrections teach the matching."""
import json

import numpy as np
import pytest

from familyphotos import faces

from .test_app import call, env, lib, server  # noqa: F401  (fixtures and helper)
from .test_background_faces import BIG, _add, _face, _vec


def _group(lib, fids):  # noqa: F811
    lib.conn().executemany("UPDATE faces SET cluster_id=? WHERE id=?", [(min(fids), f) for f in fids])
    lib.conn().commit()
    return min(fids)


def _like(seed, n, k=0.4):
    return _vec((1, seed), (k, 1000 * seed + n))


def test_the_whole_group_gets_the_name_but_not_what_doesnt_fit(lib):  # noqa: F811
    alex = [_add(lib, n, BIG, _like(1, n)) for n in range(6)]
    out = _add(lib, 6, BIG, _vec((0.8, 1), (0.8, 3)))
    same_stranger = _add(lib, 7, BIG, _vec((0.8, 1), (0.8, 3), (0.2, 31)))
    far = _add(lib, 8, BIG, _vec((0.4, 1), (0.9, 4)))
    twice = _add(lib, 2, (0.7, 0.2, 0.2, 0.3, 0.9), _like(1, 99, 0.6))  # a second face in a photo Alex is in
    r = faces.name_group(lib, alex[:3], [*alex[3:], same_stranger, far, twice], [out], "Alex", match=False)
    assert (r["named"], r["left"], r["out"]) == (6, 3, 1)
    assert all(_face(lib, f)["person_source"] == "user" for f in alex)
    assert "Alex" in _face(lib, out)["rejected"]
    faces.match_all(lib)
    for f in (out, same_stranger, twice):
        assert _face(lib, f)["person_source"] not in ("user", "auto")
    assert _face(lib, out)["person"] is None and _face(lib, same_stranger)["person"] is None


def test_nothing_changes_without_a_name_or_a_face_that_was_seen(lib):  # noqa: F811
    a, b = (_add(lib, n, BIG, _like(1, n)) for n in (0, 1))
    for seen, out, name in (([], [a], "Alex"), ([a], [a], "Alex"), ([a], [b], " "), ([a], [b], "Alex and Sam")):
        with pytest.raises(ValueError):
            faces.name_group(lib, seen, [b], out, name)
    assert _face(lib, a)["rejected"] is None and _face(lib, b)["rejected"] is None


def test_a_face_named_meanwhile_keeps_its_name(lib):  # noqa: F811
    a, b, c = (_add(lib, n, BIG, _like(1, n)) for n in range(3))
    faces.name_faces(lib, [b, c], "Robin", match=False)
    faces.name_group(lib, [a], [b], [c], "Alex", match=False)
    assert _face(lib, b)["person"] == _face(lib, c)["person"] == "Robin"


def test_a_face_clicked_away_joins_the_group_it_looks_like(lib):  # noqa: F811
    alex = [_add(lib, n, BIG, _like(1, n)) for n in range(4)]
    robin = [_add(lib, n, BIG, _like(2, n)) for n in range(4, 7)]
    wrong = _add(lib, 7, BIG, _like(2, 50))
    _group(lib, [*alex, wrong])
    gid = _group(lib, robin)
    faces.name_group(lib, alex, [], [wrong], "Alex")
    assert _face(lib, wrong)["cluster_id"] == gid


def test_a_no_never_comes_back_in_a_group_that_looks_like_them(lib):  # noqa: F811
    faces.name_faces(lib, [_add(lib, 0, BIG, _vec((1, 1)))], "Alex")
    near = [_add(lib, n, BIG, _vec((0.47, 1), (0.88, 3), (0.1, 30 + n))) for n in (1, 2, 3)]
    faces.refresh(lib)
    assert len({_face(lib, f)["cluster_id"] for f in near} - {None}) == 1
    faces.not_person(lib, near[:1], "Alex")
    # the two others still look like Alex on the card, unless the "no" ruled them out as well: then all three are a stranger
    faces.refresh(lib)
    g = [x for x in faces.groups(lib)["groups"] if near[0] in faces.group_ids(lib, x["id"])]
    assert not g


def test_a_slip_among_the_confirmed_faces_teaches_nothing(lib):  # noqa: F811
    for n in range(5):
        _add(lib, n, BIG, _like(1, n), "Alex", "user")
        _add(lib, n, (0.7, 0.2, 0.2, 0.3, 0.9), _like(2, n), "Robin", "user")
    slip = _like(2, 60)
    fid = _add(lib, 5, BIG, slip, "Alex", "user")
    baby = _add(lib, 6, BIG, _vec((1, 9)), "Alex", "user")
    refs = faces._person_refs(lib)
    assert len(refs["Alex"]) == 6 and len(refs["Robin"]) == 5
    assert not (refs["Alex"] @ slip > 0.99).any() and (refs["Alex"] @ _vec((1, 9)) > 0.99).any()
    assert _face(lib, fid)["person"] == _face(lib, baby)["person"] == "Alex"  # what the family said stays


def test_a_card_shows_typical_faces_and_the_ones_to_check(lib):  # noqa: F811
    c = lib.conn()
    pids = [r[0] for r in c.execute("SELECT id FROM photos WHERE kind='photo' AND status='ok'")]
    ids = []
    for n in range(30):
        ids.append(c.execute("INSERT INTO faces(photo_id, x, y, w, h, score, embedding) VALUES (?,?,?,?,?,?,?)",
                             (pids[n % len(pids)], *BIG, _like(1, n).tobytes())).lastrowid)
    odd = _add(lib, 0, BIG, _vec((0.5, 1), (0.9, 7)))
    gid = _group(lib, [*ids, odd])
    g = next(x for x in faces.groups(lib)["groups"] if x["id"] == gid)
    assert len(g["sample"]) == faces.SAMPLE and len(g["doubts"]) == faces.DOUBTS
    assert g["doubts"][0]["id"] == odd
    assert not {f["id"] for f in g["sample"]} & {f["id"] for f in g["doubts"]}
    assert faces.group_ids(lib, gid) == sorted([*ids, odd])


def test_over_the_api(server, lib):  # noqa: F811
    from familyphotos import drives
    from familyphotos import server as srv_mod

    srv_mod.open_library(drives.list_drives()[0]["volume_id"])
    ids = [_add(lib, n, BIG, _like(1, n)) for n in range(5)]
    gid = _group(lib, ids)
    assert json.loads(call(server, f"/api/faces/group/{gid}?ids=1")[1])["ids"] == ids
    assert len(json.loads(call(server, "/api/faces/groups?limit=1")[1])["groups"]) == 1
    r = json.loads(call(server, "/api/faces/name", {"face_ids": ids[:2], "rest": ids[2:4], "out": ids[4:], "name": "Alex"})[1])
    assert r["named"] == 4 and r["out"] == 1 and r["match_later"]
    assert np.array_equal([_face(lib, i)["person"] for i in ids], ["Alex"] * 4 + [None])

"""People who are only in the background: left out of the groups and guesses, but there when somebody wants them.
And a "no" that sticks: no string of other guesses, and not the same stranger again in the next photo."""
import numpy as np

from familyphotos import faces
from familyphotos.catalog import Library

from .test_app import env, lib  # noqa: F401  (fixtures)

BIG = (0.35, 0.2, 0.3, 0.4, 0.95)


def _vec(*parts):
    """A faceprint: (weight, seed) pairs of made-up directions."""
    v = sum(w * np.random.default_rng(seed).normal(size=128) for w, seed in parts)
    return (v / np.linalg.norm(v)).astype(np.float32)


def _add(lib, n, box, emb, person=None, source=None):  # noqa: F811
    """A face on the n-th photo."""
    c = lib.conn()
    pid = c.execute("SELECT id FROM photos WHERE kind='photo' AND status='ok' ORDER BY id LIMIT 1 OFFSET ?", (n,)).fetchone()[0]
    fid = c.execute("INSERT INTO faces(photo_id, x, y, w, h, score, embedding, person, person_source) VALUES (?,?,?,?,?,?,?,?,?)",
                    (pid, *box, emb.tobytes(), person, source)).lastrowid
    c.commit()
    return fid


def _face(lib, fid):  # noqa: F811
    return lib.conn().execute("SELECT * FROM faces WHERE id=?", (fid,)).fetchone()


def test_who_counts_as_background():
    flags = faces.background_flags
    assert flags([BIG, (0.6, 0.3, 0.06, 0.08, 0.95)]) == [False, True]  # a passer-by
    assert flags([BIG, (0.7, 0.3, 0.2, 0.25, 0.95)]) == [False, False]  # a child beside a grown-up
    small = (0.13, 0.13)
    assert flags([BIG, (0.6, 0.3, *small, 0.95)]) == [False, False]  # further back, but in the middle and clear
    assert flags([BIG, (0.0, 0.3, *small, 0.95)]) == [False, True]   # ... at the edge
    assert flags([BIG, (0.6, 0.3, *small, 0.84)]) == [False, True]   # ... turned away or blurred
    # a big group standing far away is a group of subjects, up to its ends
    assert not any(flags([(0.03 + i * 0.09, 0.4, 0.04, 0.055, 0.93) for i in range(10)]))
    assert flags([(0.45, 0.4, 0.03, 0.04, 0.95)]) == [False]  # one person in a landscape
    assert flags([(0.02, 0.4, 0.03, 0.04, 0.95)]) == [True]
    assert flags([]) == []


def test_background_faces_get_no_group_and_no_guess(lib):  # noqa: F811
    alex = _vec((1, 1))
    _add(lib, 0, BIG, alex, "Alex", "user")
    guess = _add(lib, 1, BIG, _vec((0.42, 1), (0.9, 2)))
    behind = _add(lib, 1, (0.7, 0.3, 0.05, 0.07, 0.95), _vec((0.42, 1), (0.9, 3)))
    sure = _add(lib, 2, (0.7, 0.3, 0.05, 0.07, 0.95), _vec((1, 1), (0.2, 4)))
    _add(lib, 2, BIG, _vec((1, 5)))
    strangers = [_add(lib, n, (0.7, 0.3, 0.05, 0.07, 0.95), _vec((1, 6), (0.1, 60 + n))) for n in (0, 3)]
    _add(lib, 3, BIG, _vec((1, 7)))
    assert faces.match_due(lib)  # an update brought the rule: the page asks for the check by itself
    faces.match_all(lib)
    faces.cluster_all(lib)
    assert not faces.match_due(lib)
    assert _face(lib, guess)["person_source"] == "suggested"
    assert _face(lib, behind)["person"] is None and _face(lib, behind)["background"] == 1
    assert (_face(lib, sure)["person"], _face(lib, sure)["person_source"]) == ("Alex", "auto")  # a sure match keeps its name wherever they stand
    assert [_face(lib, f)["cluster_id"] for f in strangers] == [None, None]
    assert faces.summary(lib)["background"] == 3
    assert {f["id"] for f in faces.unsorted_faces(lib, background=True)["faces"]} == {behind, *strangers}
    assert not {f["id"] for f in faces.unsorted_faces(lib)["faces"]} & {behind, *strangers}
    assert faces.alike(lib, strangers[0]) == strangers or set(faces.alike(lib, strangers[0])) == set(strangers)
    # wanted after all: everyone is treated alike, and back again
    faces.set_show_background(lib, True)
    faces.refresh(lib)
    assert _face(lib, behind)["person_source"] == "suggested" and _face(lib, strangers[0])["cluster_id"] is not None
    faces.set_show_background(lib, False)
    faces.refresh(lib)
    assert _face(lib, behind)["person"] is None and _face(lib, strangers[0])["cluster_id"] is None
    # named by hand it is a face like any other
    faces.name_faces(lib, [behind], "Robin")
    faces.refresh(lib)
    assert _face(lib, behind)["person"] == "Robin" and faces.summary(lib)["background"] == 2


def test_a_pattern_doesnt_make_people_small(lib):  # noqa: F811
    statue = _add(lib, 0, (0.1, 0.05, 0.6, 0.8, 0.95), _vec((1, 1)))
    person = _add(lib, 0, (0.7, 0.3, 0.1, 0.13, 0.95), _vec((1, 2)))
    faces.match_all(lib)
    assert _face(lib, person)["background"] == 1
    faces.ignore(lib, [statue])
    assert _face(lib, person)["background"] == 0


def test_no_doesnt_bring_the_next_guess(lib):  # noqa: F811
    _add(lib, 0, BIG, _vec((1, 1)), "Alex", "user")
    _add(lib, 1, BIG, _vec((1, 2)), "Robin", "user")
    f = _add(lib, 2, BIG, _vec((0.48, 1), (0.44, 2), (0.75, 3)))
    faces.match_all(lib)
    first = _face(lib, f)
    assert first["person_source"] == "suggested"
    faces.not_person(lib, [f], first["person"])
    assert _face(lib, f)["person"] is None


def test_the_same_stranger_isnt_suggested_again(lib):  # noqa: F811
    _add(lib, 0, BIG, _vec((1, 1)), "Alex", "user")
    a, b = (_add(lib, n, BIG, _vec((0.48, 1), (0.87, 3), (0.1, 30 + n))) for n in (1, 2))
    real = _add(lib, 3, BIG, _vec((1, 1), (0.3, 40)))
    faces.match_all(lib)
    assert _face(lib, a)["person"] == _face(lib, b)["person"] == "Alex"
    faces.not_person(lib, [a], "Alex")
    assert _face(lib, b)["person"] is None
    assert _face(lib, real)["person"] == "Alex"


def test_a_check_gives_way_before_its_long_sums(lib, monkeypatch):  # noqa: F811
    _add(lib, 0, BIG, _vec((1, 1)), "Alex", "user")
    f = _add(lib, 1, BIG, _vec((1, 1), (0.1, 5)))
    real = faces._person_refs

    def refs(x):
        faces._edited(x)  # somebody confirms another face meanwhile
        return real(x)

    monkeypatch.setattr(faces, "_person_refs", refs)
    monkeypatch.setattr(faces.np, "partition", None)
    assert faces.match_all(lib, give_way=True)["superseded"] and _face(lib, f)["person"] is None


def test_older_catalog_gets_the_column(lib):  # noqa: F811
    c = lib.conn()
    c.execute("ALTER TABLE faces DROP COLUMN background")
    c.commit()
    lib.close()
    from familyphotos import catalog

    catalog._indexed.discard(lib.db_path)
    again = Library(lib.drive_root, lib.lib_dir)
    assert "background" in {r[1] for r in again.conn().execute("PRAGMA table_info(faces)")}


def test_a_name_on_the_photo_settles_the_face(lib):  # noqa: F811
    _add(lib, 0, BIG, _vec((1, 1)), "Alex", "user")
    _add(lib, 1, BIG, _vec((1, 2)), "Robin", "user")
    f, g = (_add(lib, n, BIG, _vec((0.42, 1), (0.9, 3), (0.1, 30 + n))) for n in (2, 3))
    extra = _add(lib, 2, BIG, _vec((1, 50)))  # so it isn't simply the only face left over
    faces.match_all(lib)
    assert _face(lib, f)["person_source"] == _face(lib, g)["person_source"] == "suggested"
    lib.set_tag(_face(lib, f)["photo_id"], "People", "Alex", "user", 1.0, "ok")
    lib.conn().commit()
    faces.match_all(lib)
    assert (_face(lib, f)["person"], _face(lib, f)["person_source"]) == ("Alex", "auto")
    assert _face(lib, g)["person_source"] == "suggested" and _face(lib, extra)["person"] is None
    # a "no" still wins over the tag
    faces.not_person(lib, [f], "Alex")
    assert _face(lib, f)["person"] is None


def test_the_tag_must_fit_the_face():
    sc = np.array([0.45, 0.43, 0.60], dtype=np.float32)
    assert faces._from_tag(sc[:2], [0], 0.45) == 0
    assert faces._from_tag(sc[:2], [1], 0.45) == 1  # as good as the best
    assert faces._from_tag(sc[:2], [0, 1], 0.45) is None  # both are on the photo: which one?
    assert faces._from_tag(sc, [0], 0.60) is None  # clearly looks like someone else

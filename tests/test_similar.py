"""Similar photos: ranked by date, place, people, tags, event and look together, archived ones last."""
import os

import pytest

from familyphotos import similar
from familyphotos.catalog import Library

LOOK = "0f0f0f0ff0f0f0f0808080"
OTHER = "3c5a96e1d2b4781ec01030"  # nothing like it


@pytest.fixture()
def lib(tmp_path):
    from familyphotos import dupes

    lib = Library.create(str(tmp_path), str(tmp_path / "_PhotoLibrary"), "Test", "TEST", "drive")
    dupes.ensure_schema(lib.conn())
    yield lib
    lib.close()


def add(lib, name, taken=None, look=OTHER, source="exif", tags=(), **more):
    c = lib.conn()
    row = {"path": f"Pictures/{name}.jpg", "folder": "Pictures", "filename": f"{name}.jpg", "ext": ".jpg", "kind": "photo",
           "taken_at": taken, "date_source": source if taken else None, "dhash": look, "quick_hash": name, "status": "ok", **more}
    pid = c.execute(f"INSERT INTO photos({','.join(row)}) VALUES ({','.join('?' * len(row))})", list(row.values())).lastrowid
    for grp, tag in tags:
        c.execute("INSERT OR IGNORE INTO tags(grp, name) VALUES (?,?)", (grp, tag))
        c.execute("INSERT INTO photo_tags(photo_id, tag_id, source) SELECT ?, id, 'user' FROM tags WHERE grp=? AND name=?", (pid, grp, tag))
    c.commit()
    return pid


def filler(lib, n=30):
    for i in range(n):
        add(lib, f"far{i}", f"{1960 + i}-02-03T10:00:00", look=f"{(i * 0x9E3779B97F4A7C15) % 2**64:016x}103050")


def names(lib, pid, n=10):
    return [os.path.splitext(x["filename"])[0] for x in similar.similar(lib, pid, n, object())]


def test_the_same_afternoon_goes_before_a_chance_look_alike(lib):
    filler(lib)
    me = add(lib, "me", "2015-07-04T14:00:00", LOOK, tags=[("People", "Ann"), ("Events", "Picnic")], lat=44.0, lon=-68.0)
    add(lib, "alike", "1998-01-01T09:00:00", LOOK)
    add(lib, "picnic", "2015-07-04T15:00:00", tags=[("People", "Ann"), ("Events", "Picnic")], lat=44.001, lon=-68.0)
    add(lib, "both", "2015-07-04T14:00:30", LOOK, tags=[("People", "Ann"), ("Events", "Picnic")], lat=44.0, lon=-68.0)
    assert names(lib, me) == ["both", "picnic", "alike"]
    got = similar.similar(lib, me, 10, object())
    assert got[0]["why"] == ["Moments apart", "Same place", "Ann", "Picnic", "Looks alike"]
    assert got[1]["why"] == ["Same day", "Same place", "Ann", "Picnic"]
    assert [x["together"] for x in got] == [True, True, True]


def test_archived_photos_come_after_every_other_one(lib):
    me = add(lib, "me", "2015-07-04T14:00:00", LOOK)
    add(lib, "archived", "2015-07-04T14:00:01", LOOK, status="archived")
    add(lib, "week", "2015-07-06T14:00:00")
    add(lib, "day", "2015-07-04T18:00:00")
    assert names(lib, me) == ["day", "week", "archived"]
    assert names(lib, me, 2) == ["day", "week"]


def test_a_photo_without_a_look_or_a_date_goes_by_what_is_known(lib):
    filler(lib)
    me = add(lib, "me", None, look=None, tags=[("People", "Ann"), ("Places", "USA/Maine/Bar Harbor")])
    add(lib, "ann", "2001-01-01T10:00:00", tags=[("People", "Ann")])
    add(lib, "both", "2001-01-01T10:00:00", tags=[("People", "Ann"), ("Places", "USA/Maine/Bar Harbor")])
    add(lib, "utah", "2001-01-01T10:00:00", tags=[("Places", "USA/Utah/Moab")])
    assert names(lib, me) == ["both", "ann"]
    assert similar.similar(lib, add(lib, "nothing", None, look=None), 10, object()) == []


def test_a_rare_name_says_more_than_one_on_every_photo(lib):
    filler(lib)
    for i in range(30):
        add(lib, f"mom{i}", f"{1960 + i}-05-05T10:00:00", look=None, tags=[("People", "Mom")])
    me = add(lib, "me", None, look=None, tags=[("People", "Mom"), ("People", "Great-aunt Vi")])
    add(lib, "vi", None, look=None, tags=[("People", "Great-aunt Vi")])
    assert names(lib, me)[0] == "vi"


def test_a_date_from_a_folder_name_is_no_same_moment(lib):
    me = add(lib, "me", "2004-01-01T00:00:00", LOOK, source="folder")
    add(lib, "guess", "2004-01-01T00:00:00", source="folder")
    add(lib, "alike", "1998-01-01T09:00:00", LOOK)
    got = similar.similar(lib, me, 10, object())
    assert got[0]["filename"] == "alike.jpg"
    assert not any("Same day" in x["why"] or "Moments apart" in x["why"] for x in got)


def test_the_same_picture_is_shown_once_and_a_rejected_tag_never_counts(lib):
    me = add(lib, "me", "2015-07-04T14:00:00", LOOK, tags=[("People", "Ann")])
    add(lib, "own-copy", "2015-07-04T14:00:00", LOOK, content_key="x")
    lib.conn().execute("UPDATE photos SET content_key='x' WHERE id=?", (me,))
    add(lib, "a", "2015-07-04T15:00:00", content_key="y")
    add(lib, "a2", "2015-07-04T15:00:00", content_key="y")
    no = add(lib, "no", "2015-07-04T16:00:00", tags=[("People", "Ann")])
    lib.conn().execute("UPDATE photo_tags SET status='rejected' WHERE photo_id=?", (no,))
    got = similar.similar(lib, me, 10, object())
    assert sorted(x["filename"] for x in got) == ["a.jpg", "no.jpg"]
    assert all("Ann" not in x["why"] for x in got)


def test_same_look_goes_by_the_look_alone_and_only_counts_what_stays(lib):
    me = add(lib, "me", "2015-07-04T14:00:00", LOOK)
    add(lib, "same moment", "2015-07-04T14:00:30")
    add(lib, "set aside", "2015-07-04T14:00:00", LOOK, status="archived")
    assert similar.same_look(lib, me, object()) is None
    other = add(lib, "again", "1998-01-01T09:00:00", LOOK)
    assert similar.same_look(lib, me, object())["id"] == other
    assert similar.same_look(lib, me, object(), leaving={other}) is None

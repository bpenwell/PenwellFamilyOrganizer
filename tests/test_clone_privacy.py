"""Copy drive without labels: nothing on the copy tells about photos that aren't on it."""
import json
import os
import sqlite3

from familyphotos import archive, claude_tags, dupes, labels, lineage, pets, phones, transcribe
from familyphotos.catalog import now

from .test_app import call, env, lib, scan  # noqa: F401
from .test_clone import _files, _run, _two_drives
from .test_clone_update import _open, _photo


def _tell(lib, env):  # noqa: F811
    """Three photos the app knows everything about: one in the archive, one deleted for good, one in a private folder."""
    who = {"Zarchive": "red", "Zdeleted": "blue", "Zprivate": "green"}
    for k, color in who.items():
        _photo(env, f"{k}/{k} one.jpg", color)
    _photo(env, "Zdeleted/IMG_7001.jpg", "purple")
    _photo(env, "Walk/IMG_9.jpg", "orange")
    scan(lib)
    c = lib.conn()
    transcribe.ensure_schema(c)
    phones.ensure_schema(c)
    ids = {k: c.execute("SELECT id FROM photos WHERE path=?", (f"{k}/{k} one.jpg",)).fetchone()[0] for k in who}
    for k, i in ids.items():
        name = "Robin Quill" if k == "Zdeleted" else f"{k} Quill"  # (somebody without a photo may be on the family's map: they stay)
        lib.set_tag(i, "People", name, "user", 1.0, "ok", note=k)
        c.execute("INSERT OR REPLACE INTO people(name, notes) VALUES (?,?)", (name, "" if k == "Zdeleted" else k))
        c.execute("INSERT INTO stories(target, target_key, body, created_at) VALUES ('photo', ?, ?, ?)", (f"{k}/{k} one.jpg", k, now()))
        c.execute("INSERT INTO phone_imports VALUES ('phone', ?, ?, 5, ?, 'added', ?)", (k, f"{k} one.jpg", f"{k}/{k} one.jpg", now()))
        for sub, name in (("transcripts", f"{k} [{i}].srt"), ("live", f"{i}-1-1.mp4")):
            os.makedirs(os.path.join(lib.lib_dir, sub), exist_ok=True)
            with open(os.path.join(lib.lib_dir, sub, name), "w") as f:
                f.write(k)
        lineage.record(lib, i, "sorted", f"{k}/{k} one.jpg")
        claude_tags.this_is(lib, [i], f"{k} house", "Town")
        c.execute("INSERT INTO transcript_segments VALUES (?, 0, 900, ?)", (i, f"{k} said this"))
        lib.set_tag(i, "Pets", f"{k} Rex", "user", 1.0, "ok")
    pets.ensure_schema(c)
    c.execute("INSERT INTO pets(photo_id, x, y, w, h, name, source, rejected) SELECT id, 0, 0, 1, 1, 'Zprivate Rex', 'suggested', 'Zarchive Rex' FROM photos WHERE filename='IMG_9.jpg'")
    c.commit()
    with open(os.path.join(lib.lib_dir, "claude-tags", "one.json"), "w") as f:
        json.dump({"photos": [{"path": f"{k}/{k} one.jpg"} for k in ids] + [{"path": "loose.jpg"}],
                   "events": [{"event_id": 99999, "name": "Zdeleted party"}]}, f)
    assert archive.archive_files(lib, [ids["Zarchive"]])
    camera = c.execute("SELECT id FROM photos WHERE filename='IMG_7001.jpg'").fetchone()[0]
    assert dupes.delete_files(lib, [ids["Zdeleted"], camera])["deleted"] == 2
    labels.set_label(lib, "Zprivate", "private")
    return ids


def _leaks(root, words):
    out = []
    for rel in _files(root):
        with open(os.path.join(root, rel), "rb") as f:
            data = f.read().lower()
        out += [(w, rel) for w in words if w in rel.lower() or w.encode() in data]
    return out


def test_a_copy_says_nothing_about_archived_deleted_and_private_photos(lib, env, tmp_path, monkeypatch):  # noqa: F811
    gift = _two_drives(env, tmp_path, monkeypatch)
    _tell(lib, env)
    thumb = lib.conn().execute("SELECT thumb FROM photos WHERE status='archived'").fetchone()[0]
    st = _run(lib, gift)
    assert st.result["finished"], st.result
    assert _leaks(gift, ("zarchive", "zdeleted", "zprivate")) == []
    assert not os.path.exists(os.path.join(gift, "_PhotoLibrary", *thumb.split("/")))
    copy = _open(gift)
    assert copy.conn().execute("PRAGMA foreign_key_check").fetchall() == []
    assert tuple(copy.conn().execute("SELECT name, source, rejected FROM pets").fetchone()) == (None, None, None)  # the pet itself goes along
    # a phone still doesn't bring back what was deleted here
    size = lib.conn().execute("SELECT size FROM origins WHERE orig_filename='IMG_7001.jpg'").fetchone()[0]
    assert phones.Known(copy).by_name("IMG_7001.jpg", size) == phones.Known.REMOVED
    copy.close()
    with open(os.path.join(gift, "_PhotoLibrary", "claude-tags", "one.json")) as f:
        assert [p["path"] for p in json.load(f)["photos"]] == []
    # and here it's all still there
    assert _leaks(env, ("zarchive",)) and lib.conn().execute("SELECT 1 FROM people WHERE name='Zprivate Quill'").fetchone()


def test_the_archive_goes_with_everything_about_it_when_ticked(lib, env, tmp_path, monkeypatch):  # noqa: F811
    gift = _two_drives(env, tmp_path, monkeypatch)
    ids = _tell(lib, env)
    assert _run(lib, gift, include_archive=True).result["finished"]
    assert _leaks(gift, ("zdeleted", "zprivate")) == []
    copy = _open(gift)
    c = copy.conn()
    assert c.execute("SELECT notes FROM people WHERE name='Zarchive Quill'").fetchone()[0] == "Zarchive"
    assert os.path.exists(os.path.join(copy.lib_dir, "transcripts", f"Zarchive [{ids['Zarchive']}].srt"))
    assert [p["name"] for p in claude_tags.load_known_places(copy)["places"]] == ["Zarchive house"]
    copy.close()


def test_somebody_on_the_family_map_stays_there_though_their_photo_is_archived(lib, env, tmp_path, monkeypatch):  # noqa: F811
    gift = _two_drives(env, tmp_path, monkeypatch)
    _tell(lib, env)
    c = lib.conn()
    one = c.execute("SELECT id FROM photos WHERE status='ok' LIMIT 1").fetchone()[0]
    lib.set_tag(one, "People", "Mia", "user", 1.0, "ok")
    for k in ("Zarchive", "Zprivate"):
        c.execute("INSERT INTO person_links(a, b, kind) VALUES (?, 'Mia', 'grandparent')", (f"{k} Quill",))
    c.commit()
    assert _run(lib, gift).result["finished"]
    out = sqlite3.connect(os.path.join(gift, "_PhotoLibrary", "catalog.sqlite"))
    assert [tuple(r) for r in out.execute("SELECT a, b FROM person_links")] == [("Zarchive Quill", "Mia")]
    out.close()
    assert _leaks(gift, ("zprivate",)) == []

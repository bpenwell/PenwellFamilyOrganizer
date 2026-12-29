"""Share people: a locked file with names and face pictures, opened by a relative who doesn't have the drive."""
import base64
import gzip
import io
import json
import os

import numpy as np
import pytest
from PIL import Image

from familyphotos import faces, merge, ownfolders, people, sharefile

from .test_faces import BASE, face_ids
from .test_merge_faces import path_of, state, tagged, two  # noqa: F401
from .test_app import call, env, server  # noqa: F401


class PictureEngine:
    """Knows who is on a shared picture by its colour, as the real one does by the face."""
    who = {(200, 0, 0): "alex", (0, 0, 200): "sam"}

    def analyze(self, img, hint=""):
        px = img.convert("RGB").getpixel((5, 5))
        best = min(self.who, key=lambda c: sum(abs(a - b) for a, b in zip(c, px)))
        return [faces.Face((0.2, 0.2, 0.6, 0.6), 0.9, BASE[self.who[best]].astype(np.float32), b"")]


def _jpeg(colour, size=160):
    out = io.BytesIO()
    Image.new("RGB", (size, size), colour).save(out, "JPEG")
    return out.getvalue()


@pytest.fixture()
def files(two, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setenv("FAMILYPHOTOS_DOWNLOADS", str(tmp_path / "Downloads"))
    monkeypatch.setattr(faces, "Engine", PictureEngine)
    monkeypatch.setattr(faces, "support", lambda: {"ok": True, "models_ready": True})
    mia, dad = two
    red, blue = _jpeg((200, 0, 0)), _jpeg((0, 0, 200))
    person = lambda fid: mia.conn().execute("SELECT person FROM faces WHERE id=?", (fid,)).fetchone()[0]  # noqa: E731
    monkeypatch.setattr(faces, "read_crop", lambda lib, fid: red if person(fid) == "Alex" else blue)
    return mia, dad


def bring(dad, made, answers=None):
    look = sharefile.Look(dad, sharefile.open_file(sharefile.read_file(made["file"]), made["code"])).start()
    merge.wait(look)
    assert look.state == "ready", look.error
    job = merge.Merger(dad, look, answers).start()
    merge.wait(job)
    assert not job.error, job.error
    return look, job


def test_the_file_names_the_same_photos_as_the_drive_would_and_undo_takes_it_out(files):
    mia, dad = files
    before = state(dad)
    everyone = [e["name"] for e in sharefile.choices(mia)["people"]]
    assert sorted(everyone) == ["Alex", "Sam"]
    made = sharefile.make(mia, everyone, True, "Mia")
    assert made["people"] == 2 and made["pictures"] == 2
    look, job = bring(dad, made)
    assert look.status()["label"] == "Mia" and job.result["pictures"] == 2
    assert tagged(dad, "Alex") == tagged(mia, "Alex") and tagged(dad, "Sam") == tagged(mia, "Sam")
    assert dad.conn().execute("SELECT COUNT(*) FROM person_refs").fetchone()[0] == 2
    again = bring(dad, made)[1]  # a second time adds nothing
    assert not again.result["photos"] and not again.result.get("pictures")
    merge.undo(dad, job.run)
    assert state(dad) == before and not dad.conn().execute("SELECT 1 FROM person_refs").fetchone()


def test_nothing_readable_is_in_the_file(files):
    mia, _ = files
    made = sharefile.make(mia, ["Alex"], True, "Mia")
    raw = sharefile.read_file(made["file"])
    assert b"Alex" not in raw and b"Mia" not in raw and b"JFIF" not in raw
    data = sharefile.open_file(raw, made["code"].lower().replace("-", " "))  # typed any way
    assert [p["name"] for p in data["people"]] == ["Alex"]
    inside = json.dumps(sharefile.collect(mia, ["Alex"], True, "Mia"))
    assert "Sam" not in inside and ".jpg" not in inside and "2005" not in inside  # nobody else, no file names, no dates
    with pytest.raises(sharefile.CantShare, match="code doesn't open"):
        sharefile.open_file(raw, "AAAA-BBBB-CCCC")
    assert not sharefile.collect(mia, ["Alex"], False, "Mia")["people"][0]["pictures"]
    assert sharefile.make(mia, ["Alex"], True, "Mia")["file"] != made["file"]  # never over an earlier one


def test_pictures_find_someone_in_photos_only_the_other_person_has(files):
    mia, dad = files
    data = sharefile.collect(mia, ["Alex"], True, "Mia")
    data["photos"] = []  # not one photo in common
    code = sharefile.new_code()
    opened = sharefile.open_file(sharefile.seal(data, code), code)
    look = sharefile.Look(dad, opened).start()
    merge.wait(look)
    assert [(e["name"], e["photos"]) for e in look.plan] == [("Alex", 0)] and look.source.crop(look.plan[0]["face"])
    job = merge.Merger(dad, look).start()
    merge.wait(job)
    assert not job.error and len(tagged(dad, "Alex")) > 2
    assert {r[0] for r in dad.conn().execute("SELECT DISTINCT person_source FROM faces WHERE person='Alex'")} <= {"auto", "suggested"}


def test_no_face_code_is_made_before_the_receiver_said_yes(files, monkeypatch):
    mia, dad = files
    made = sharefile.make(mia, ["Alex"], True, "Mia")
    faces.delete_all(dad)
    monkeypatch.setattr(faces, "Engine", lambda: pytest.fail("measured a face"))
    look, job = bring(dad, made)
    assert look.status()["pictures_wait"] and not dad.conn().execute("SELECT 1 FROM person_refs").fetchone()
    assert tagged(dad, "Alex")  # the names still go on the photos both have
    assert not dad.conn().execute("SELECT 1 FROM faces WHERE embedding IS NOT NULL").fetchone()


def test_what_the_receiver_knows_better_stays(files):
    mia, dad = files
    # Dad named plenty of Alex himself, and one face Mia calls Alex he calls Theo
    c = dad.conn()
    alex = [face_ids(dad, path_of(dad, f), 0) for f in ("DSC0001.jpg", "DSC0004.jpg", "IMG_1001.jpg")]
    faces.name_faces(dad, alex, "Alex")
    theo = face_ids(dad, path_of(dad, "DSC0002.jpg"), 0)
    faces.name_faces(dad, [theo], "Theo")
    made = sharefile.make(mia, ["Alex"], True, "Mia")
    bring(dad, made, {"Alex": {"as": "same"}})
    assert c.execute("SELECT person FROM faces WHERE id=?", (theo,)).fetchone()[0] == "Theo"
    assert {c.execute("SELECT person_source FROM faces WHERE id=?", (i,)).fetchone()[0] for i in alex} == {"user"}
    assert [(d["mine"], d["theirs"]) for d in merge.differences(dad)["items"]] == [("Theo", "Alex")]
    # own faces enough: the shared pictures aren't used at all
    own = faces.OWN_ENOUGH
    c.executemany("INSERT INTO faces(photo_id, x, y, w, h, score, embedding, person, person_source, status) VALUES (?,0.01,0.01,0.02,0.02,1,?,'Alex','user','ok')",
                  [(p[0], BASE["alex"].astype(np.float32).tobytes()) for p in c.execute("SELECT id FROM photos WHERE kind='photo' LIMIT ?", (own,)).fetchall()])
    c.commit()
    n = c.execute("SELECT COUNT(*) FROM faces WHERE person='Alex' AND person_source='user'").fetchone()[0]
    assert len(faces._person_refs(dad)["Alex"]) == n


def test_a_name_from_outside_never_replaces_one_the_app_is_sure_of(files, monkeypatch):
    mia, dad = files
    face = face_ids(dad, path_of(dad, "IMG_20090704_153012.jpg"), 0)
    dad.conn().execute("UPDATE faces SET person='Theo', person_source='auto', match=0.8 WHERE id=?", (face,))
    dad.conn().commit()
    dad.tag_id("People", "Theo")
    dad.conn().commit()
    made = sharefile.make(mia, ["Sam"], False, "Mia")
    monkeypatch.setattr(faces, "known_well", lambda lib: {"theo"})
    monkeypatch.setattr(faces, "match_all", lambda *a, **k: {})
    bring(dad, made)
    assert dad.conn().execute("SELECT person FROM faces WHERE id=?", (face,)).fetchone()[0] == "Theo"
    assert [(d["mine"], d["theirs"]) for d in merge.differences(dad)["items"]] == [("Theo", "Sam")]


def test_a_renamed_or_deleted_person_takes_the_pictures_along(files):
    from familyphotos import people

    mia, dad = files
    bring(dad, sharefile.make(mia, ["Alex", "Sam"], True, "Mia"))
    who = lambda: sorted(r[0] for r in dad.conn().execute("SELECT person FROM person_refs"))  # noqa: E731
    people.merge(dad, "Alex", "Alexander")
    assert who() == ["Alexander", "Sam"]
    people.delete(dad, "Sam")
    assert who() == ["Alexander"]
    faces.delete_all(dad)
    assert who() == []


@pytest.mark.parametrize("bad", [
    b"", b"\n", b"{}\n", b"x" * 5000, b'{"app":"hand-down-drive-people","v":1}\nxx', b"[1]\nxx",
    b'{"app":"hand-down-drive-people","v":1,"salt":"AA==","nonce":"AA=="}\nxx',
])
def test_a_file_that_is_something_else_is_refused_in_plain_words(bad):
    with pytest.raises(sharefile.CantShare, match="isn't a file with shared people"):
        sharefile.open_file(bad, "AAAA-BBBB-CCCC")


def test_what_is_in_a_file_is_checked():
    code, pic = sharefile.new_code(), lambda b: base64.b64encode(b).decode()
    people = [{"name": "Al\nex\x00 ", "pictures": [pic(_jpeg((1, 2, 3))), pic(b"not a picture"), "!!", 5, pic(_jpeg((0, 0, 0), 900))]}, {"name": ""}, {"name": "alex"}]
    photos = [["abcdefgh12", None, [[0, .1, .1, .2, .2], [0, "x", 1, 1, 1], [9, .1, .1, .1, .1], [1], [2]]], [None, None, [[0]]], [5, "k", [[0]]]]
    d = sharefile.open_file(sharefile.seal({"v": 1, "id": "i", "from": "Mia", "people": people, "photos": photos}, code), code)
    assert [p["name"] for p in d["people"]] == ["Al ex", "alex"] and len(d["people"][0]["pictures"]) == 1
    assert d["photos"] == [("abcdefgh12", None, [(0, (.1, .1, .2, .2)), (1, None)])]
    for junk in ({"people": []}, {"people": 5, "photos": 1}, [1], {"people": [5], "photos": []}):
        with pytest.raises(sharefile.CantShare):
            sharefile.open_file(sharefile.seal(junk, code), code)
    bomb = sharefile.AESGCM  # a tiny file that unpacks to gigabytes is stopped
    first = json.dumps({"app": sharefile.APP, "v": 1, "salt": pic(b"s" * 16), "nonce": pic(b"n" * 12)}).encode()
    key = sharefile.vault._kdf(sharefile._plain_code(code), b"s" * 16, sharefile.vault.SCRYPT)
    big = first + b"\n" + bomb(key).encrypt(b"n" * 12, gzip.compress(b"0" * (sharefile.MAX_OPEN + 10)), first)
    with pytest.raises(sharefile.CantShare):
        sharefile.open_file(big, code)


def test_only_shared_files_in_downloads_can_be_named(tmp_path, monkeypatch):
    monkeypatch.setenv("FAMILYPHOTOS_DOWNLOADS", str(tmp_path / "d"))
    assert sharefile.found() == []
    os.makedirs(tmp_path / "d")
    (tmp_path / "secret.hdpeople").write_text("x")
    (tmp_path / "d" / "notes.txt").write_text("x")
    (tmp_path / "d" / "Shared people.hdpeople").write_text("x")
    assert [f["file"] for f in sharefile.found()] == ["Shared people.hdpeople"]
    for name_ in ("../secret.hdpeople", "notes.txt", "", None, str(tmp_path / "secret.hdpeople")):
        with pytest.raises(sharefile.CantShare):
            sharefile.read_file(name_)


def test_the_page_asks_for_agreement_and_the_code(server, env, tmp_path, monkeypatch):  # noqa: F811
    from familyphotos import licensing, server as srv_mod
    from .test_faces import _wait_for, run_faces

    monkeypatch.setenv("FAMILYPHOTOS_DOWNLOADS", str(tmp_path / "Downloads"))
    monkeypatch.setattr(faces, "support", lambda: {"ok": True, "models_ready": False})  # the app doesn't start a search of its own meanwhile
    d = json.loads(call(server, "/api/drives")[1])["drives"][0]
    call(server, "/api/scan", {"volume_id": d["volume_id"], "store": "drive", "name": "Fam"})
    _wait_for(lambda: srv_mod.STATE.lib and not srv_mod.STATE.scanning())
    lib = srv_mod.STATE.lib
    run_faces(lib)
    faces.name_faces(lib, [face_ids(lib, "Pictures/2005 Lake Trip/DSC0002.jpg", 0)], "Alex")
    assert "Alex" in [p["name"] for p in json.loads(call(server, "/api/share")[1])["people"]]
    assert call(server, "/api/share/make", {"people": ["Alex"]})[0] == 400
    made = json.loads(call(server, "/api/share/make", {"people": ["Alex"], "pictures": False, "from": "Mia", "agreed": True})[1])
    assert json.loads(call(server, "/api/share/found")[1])["files"][0]["file"] == made["file"]
    st, body, _ = call(server, "/api/share/open", {"file": made["file"], "code": "WRONG"})
    assert st == 400 and "code" in body.decode()
    raw = sharefile.read_file(made["file"])
    assert call(server, "/api/share/open", {"data": base64.b64encode(raw).decode(), "code": made["code"]})[0] == 200
    _wait_for(lambda: json.loads(call(server, "/api/merge")[1])["look"]["state"] == "ready")
    look = json.loads(call(server, "/api/merge")[1])["look"]
    assert look["shared"] and look["label"] == "Mia" and [p["name"] for p in look["people"]] == ["Alex"]
    assert all(licensing.allowed(p, {}) for p in ("/api/share/make", "/api/share/open", "/api/share/show"))


def test_the_website_only_hears_that_something_was_shared(monkeypatch):
    from familyphotos import licensing

    sent, answers = [], {"/api/shares": {"ok": True}, "/api/shares/waiting": {"shares": [{"id": "s1", "from": "Mia\n", "email": "mia@example.com", "people": 12}, 5]},
                         "/api/shares/answer": {"ok": True}}

    def post(path, body):
        sent.append((path, body))
        if isinstance(answers[path], Exception):
            raise answers[path]
        return answers[path]
    monkeypatch.setattr(sharefile, "_told", {})
    monkeypatch.setattr(licensing, "current_key", lambda: "")
    assert sharefile.waiting(post) == [] and not sharefile.tell("dad@example.com", 3, "Mia", post)["told"] and sent == []  # no key: nothing is asked
    monkeypatch.setattr(sharefile, "_key", lambda: "KEY")
    assert sharefile.tell(" dad@example.com ", 3, "Mia", post)["told"]
    assert sent.pop() == ("/api/shares", {"key": "KEY", "to": "dad@example.com", "people": 3, "from": "Mia"})
    want = [{"id": "s1", "from": "Mia", "email": "mia@example.com", "people": 12}]
    assert sharefile.waiting(post) == want == sharefile.waiting(post) and len(sent) == 1  # once an hour
    answers["/api/shares/answer"] = ValueError("That isn't the email your key was sent to. Type that one.")
    with pytest.raises(sharefile.CantShare, match="isn't the email"):
        sharefile.answer("s1", True, "x@example.com", post)
    assert sharefile.waiting(post) == want
    answers["/api/shares/answer"] = {"ok": True}
    sharefile.answer("s1", True, "dad@example.com", post)
    assert sharefile.waiting(post) == []
    answers["/api/shares/waiting"] = ValueError(licensing._NO_SITE)  # offline
    sharefile._told["at"] = 0
    assert sharefile.waiting(post) == []
    answers["/api/shares"] = ValueError(licensing._NO_SITE)
    assert "only your email" in sharefile.tell("dad@example.com", 3, "Mia", post)["why"]


def test_photos_with_another_label_stay_out(files):
    mia, _ = files
    names = lambda: [e["name"] for e in sharefile.choices(mia)["people"]]  # noqa: E731
    sam = path_of(mia, "IMG_20090704_153012.jpg").rpartition("/")[0]
    both = {e["name"]: e["photos"] for e in sharefile.choices(mia)["people"]}
    ownfolders.set_label(mia, sam, "Property")
    r = sharefile.choices(mia)
    assert "Sam" not in names() and (r["kept_back"], r["kept_labels"]) == (1, ["Property"])
    with pytest.raises(sharefile.CantShare):
        sharefile.collect(mia, ["Sam"], True, "Mia")
    alex = path_of(mia, "DSC0002.jpg").rpartition("/")[0]
    ownfolders.set_label(mia, alex, "Work")
    left = {e["name"]: e["photos"] for e in sharefile.choices(mia)["people"]}
    assert left.get("Alex", 0) < both["Alex"]
    ownfolders.set_label(mia, sam, ["Family", "Property"])  # it's a family folder too
    assert "Sam" in names()


def test_a_document_and_a_photos_comment_stay_out(files, monkeypatch):
    mia, _ = files
    out = io.BytesIO()
    Image.new("RGB", (160, 160), (200, 0, 0)).save(out, "JPEG", comment=b"our secret")
    monkeypatch.setattr(faces, "read_crop", lambda lib, fid: out.getvalue())
    pics = sharefile.collect(mia, ["Alex"], True, "Mia")["people"][0]["pictures"]
    assert pics and all(b"our secret" not in base64.b64decode(p) for p in pics)
    assert b"our secret" not in sharefile._picture(base64.b64encode(out.getvalue()).decode())  # nor from an older app's file
    n = len(sharefile.collect(mia, ["Alex"], True, "Mia")["photos"])
    mia.conn().execute("UPDATE photos SET kind='document' WHERE id=(SELECT photo_id FROM faces WHERE person='Alex' AND person_source='user' LIMIT 1)")
    mia.conn().commit()
    left = [e for e in sharefile.choices(mia)["people"] if e["name"] == "Alex"]
    assert not left or len(sharefile.collect(mia, ["Alex"], True, "Mia")["photos"]) < n


def test_names_a_relative_sent_say_so(files):
    mia, dad = files
    faces.name_faces(dad, [face_ids(dad, path_of(dad, "IMG_20090704_153012.jpg"), 0)], "Sam")  # Dad knows Sam himself
    bring(dad, sharefile.make(mia, ["Alex", "Sam"], True, "Mia"), {"Sam": {"as": "same"}})
    assert {e["name"]: e["from"] for e in sharefile.choices(dad)["people"]} == {"Alex": "Mia", "Sam": ""}
    assert all(not e["from"] for e in sharefile.choices(mia)["people"])
    # one he names himself makes it his to share
    c = dad.conn()
    mine = c.execute("SELECT f.id FROM faces f JOIN photos p ON p.id=f.photo_id WHERE f.status='ok' AND f.person IS NULL AND p.kind='photo' LIMIT 1").fetchone()
    faces.name_faces(dad, [mine[0]], "Alex")
    assert {e["name"]: e["from"] for e in sharefile.choices(dad)["people"]}["Alex"] == ""


def test_birthdays_and_family_links_go_only_when_ticked(files):
    mia, dad = files
    c = mia.conn()
    people.ensure_schema(c)
    c.execute("INSERT OR IGNORE INTO people(name) VALUES ('Alex')")
    c.execute("INSERT OR IGNORE INTO people(name) VALUES ('Sam')")
    c.execute("UPDATE people SET birth_date='2001-02-03', aliases='Lex', notes='secret note', location='12 Elm Street', relation='my boss' WHERE name='Alex'")
    c.executemany("INSERT INTO person_links(a, b, kind, note) VALUES (?,?,?,'secret note')", [("Alex", "Sam", "parent"), ("Alex", "Zoe", "partner")])
    c.commit()
    assert sharefile.choices(mia)["details"]
    without = json.dumps(sharefile.collect(mia, ["Alex", "Sam"], False, "Mia"))
    assert "2001" not in without and "Lex" not in without and "parent" not in without
    inside = json.dumps(sharefile.collect(mia, ["Alex", "Sam"], False, "Mia", True))
    assert "secret note" not in inside and "Elm" not in inside and "boss" not in inside and "Zoe" not in inside and "partner" not in inside
    assert not sharefile.collect(mia, ["Alex"], False, "Mia", True)["links"]  # Sam isn't in it
    before = state(dad)
    look, job = bring(dad, sharefile.make(mia, ["Alex", "Sam"], False, "Mia", True))
    d = dad.conn()
    assert tuple(d.execute("SELECT birth_date, aliases, notes, location FROM people WHERE name='Alex'").fetchone()) == ("2001-02-03", "Lex", None, None)
    assert [tuple(r) for r in d.execute("SELECT a, b, kind, note FROM person_links")] == [("Alex", "Sam", "parent", None)]
    merge.undo(dad, job.run)
    assert state(dad) == before


def test_birthdays_and_links_in_a_file_are_checked():
    d = {"people": [{"name": "Alex", "born": "2001-02-30", "aka": "x"}, {"name": "Sam", "born": "2001", "aka": ["S\n1", 5, "a,b"]}, {"name": "Theo", "born": "2001-02"}],
         "photos": [], "links": [[0, 1, "parent"], [0, 0, "parent"], [0, 9, "parent"], [0, 1, "boss"], [0, 1, ["x"]], "x", [0, True, "parent"]]}
    out = sharefile._checked(d)
    assert [p["born"] for p in out["people"]] == ["", "2001", "2001-02"] and out["people"][1]["aka"] == ["S 1", "a b"]
    assert out["links"] == [(0, 1, "parent")]
    assert sharefile._checked({"people": [{"name": "Alex"}], "photos": []})["links"] == []  # an older app's file


def test_the_email_is_checked_here_before_anything_is_accepted(monkeypatch):
    from familyphotos import licensing

    monkeypatch.setattr(sharefile, "_key", lambda: "KEY")
    monkeypatch.setattr(licensing, "_site_post", lambda *a: pytest.fail("the website isn't asked"))
    monkeypatch.setattr(licensing, "read_key", lambda key, *a: {"email": "Dad@example.com"})
    sharefile.check_email(" dad@Example.com ")
    monkeypatch.setattr(licensing, "read_key", lambda key, *a: None)
    for email in ("dad@example.com", "", None):
        with pytest.raises(sharefile.CantShare, match="isn't the email"):
            sharefile.check_email(email)


def test_the_website_emails_the_locked_file_and_never_gets_its_code(tmp_path, monkeypatch):
    from familyphotos import licensing

    monkeypatch.setenv("FAMILYPHOTOS_DOWNLOADS", str(tmp_path))
    raw = sharefile.seal({"v": 1, "people": []}, "ABCD-EFGH-JKLM")
    (tmp_path / "Shared people.hdpeople").write_bytes(raw)
    calls = []

    def post(path, body):
        calls.append((path, body))
        return {"emails": ["dad@example.com", 5], "max_file": 4000} if path.endswith("relatives") else {"sent": ["dad@example.com"], "failed": [{"email": "mia@example.com", "why": "No"}, 5]}
    monkeypatch.setattr(sharefile, "_key", lambda: "")
    assert sharefile.relatives(post) == {"emails": [], "max_file": 0} and not calls  # no key: nothing is asked
    with pytest.raises(sharefile.CantShare):
        sharefile.send("Shared people.hdpeople", ["dad@example.com"], 3, "Mia", post)
    monkeypatch.setattr(sharefile, "_key", lambda: "KEY")
    assert sharefile.relatives(post) == {"emails": ["dad@example.com"], "max_file": 4000}
    out = sharefile.send("Shared people.hdpeople", ["dad@example.com", "mia@example.com"], 3, "Mia", post)
    assert out == {"sent": ["dad@example.com"], "failed": [{"email": "mia@example.com", "why": "No"}]}
    path, body = calls[-1]
    assert path == "/api/shares/send" and set(body) == {"key", "to", "people", "from", "file"} and base64.b64decode(body["file"]) == raw
    with pytest.raises(sharefile.CantShare, match="Downloads"):
        sharefile.send("../settings.json", ["dad@example.com"], 3, "Mia", post)

    def offline(path, body):
        raise ValueError(licensing._NO_SITE)
    assert sharefile.relatives(offline)["emails"] == []
    with pytest.raises(sharefile.CantShare, match="can't tell whether"):
        sharefile.send("Shared people.hdpeople", ["dad@example.com"], 3, "Mia", offline)

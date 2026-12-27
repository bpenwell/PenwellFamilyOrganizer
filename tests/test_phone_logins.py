"""Every phone has its own sign-in for Immich (phonelogins.py): names, two iPhones apart, signing in again, removing one, and why a phone went quiet."""
import time

import pytest

from familyphotos import filing, immich, phonelogins, phones

from .test_app import env  # noqa: F401
from .test_immich import Phone
from .test_localsend import _photos, _until
from .test_phones import _req, setup, wifi  # noqa: F401


@pytest.fixture()
def rx(wifi):  # noqa: F811
    wifi[1].use_immich()
    return wifi[1]


def _list(rx):
    return {p["name"]: p for p in rx.immich.status()["phones"]}


@pytest.mark.parametrize("said,name,email", [
    ("Mom", "Mom's phone", "mom@home"), ("  Grandma   Jo ", "Grandma Jo's phone", "grandmajo@home"), ("Theo's iPad", "Theo's iPad", "theo@home"),
    ("Sam's", "Sam's", "sam@home"), ("Zoë", "Zoë's phone", "zoe@home"), ("", "", "me@home"), ("Мама", "Мама's phone", "me@home"), ("a/b\\c", "a b c's phone", "abc@home")])
def test_a_name_makes_a_phone_and_an_address(said, name, email):
    assert phonelogins.label(said) == name and phonelogins.email(name) == email


def test_two_iphones_stay_apart(rx, tmp_path):
    im = rx.immich
    im.rename("", "Mom")
    st = im.status()
    assert st["name"] == "Mom's phone" and st["email"] == "mom@home"
    mom, first = Phone(rx), im.password
    assert mom.sign_in(first)[1]["name"] == "Mom's phone"
    assert im.password != first and im.status()["name"] == ""  # the next phone's sign-in is there at once
    dad = Phone(rx)
    dad.sign_in()
    a, b = mom.ask("GET", "/api/users/me")[1], dad.ask("GET", "/api/users/me")[1]
    assert a["id"] != b["id"] and (a["name"], b["name"]) == ("Mom's phone", "iPhone")
    files = _photos(tmp_path, 3)
    assert mom.send(files[0])[0] == dad.send(files[1])[0] == dad.send(files[2])[0] == 201
    assert rx.folders() == ["From phones/Mom's phone/2025-03", "From phones/iPhone/2025-03"]
    assert {p["device"]: p["sent"] for p in rx.status()["phones"]} == {"Mom's phone": 1, "iPhone": 2}
    assert {n: (p["sent"], p["named"]) for n, p in _list(rx).items()} == {"Mom's phone": (1, True), "iPhone": (2, False)}
    assert dad.send(files[0])[0] == 200 and rx.added == 3  # one photo on both phones is saved once


def test_a_password_is_for_one_phone(rx):
    p, first = Phone(rx), rx.immich.password
    assert p.sign_in(first)[0] == 201 and p.sign_in(first)[0] == 201  # the first answer got lost: it may try again
    assert len(_list(rx)) == 1
    assert p.ask("GET", "/api/users/me")[0] == 200
    assert Phone(rx).sign_in(first)[0] == 401


def test_names_are_never_shared(rx):
    for _ in range(3):
        Phone(rx).sign_in()
    assert list(_list(rx)) == ["iPhone", "iPhone 2", "iPhone 3"]
    im = rx.immich
    im.rename(_list(rx)["iPhone"]["id"], "Mom")
    im.rename(_list(rx)["iPhone 2"]["id"], "mom")
    assert list(_list(rx)) == ["Mom's phone", "mom's phone 2", "iPhone 3"]


def test_signing_in_again_keeps_the_name_and_puts_the_old_one_out(rx):
    old = Phone(rx)
    old.sign_in()
    old.ask("GET", "/api/users/me")
    lid = _list(rx)["iPhone"]["id"]
    rx.immich.again(lid)
    code = _list(rx)["iPhone"]["password"]
    assert old.ask("GET", "/api/users/me")[0] == 200  # until the other one is in
    new = Phone(rx)
    assert new.sign_in(code)[0] == 201
    assert old.ask("GET", "/api/users/me")[0] == 200 and new.ask("GET", "/api/users/me")[0] == 200  # the older one speaking first changes nothing
    assert old.ask("GET", "/api/users/me")[0] == 401
    assert [p["id"] for p in _list(rx).values()] == [lid] and "password" not in _list(rx)["iPhone"]


def test_a_removed_phone_is_out_and_its_photos_stay(rx, tmp_path):
    p, q = Phone(rx), Phone(rx)
    p.sign_in()
    q.sign_in()
    p.send(_photos(tmp_path, 1)[0])
    rx.immich.remove(_list(rx)["iPhone"]["id"])
    assert p.ask("GET", "/api/users/me")[0] == 401 and q.ask("GET", "/api/users/me")[0] == 200
    assert list(_list(rx)) == ["iPhone 2"] and rx.added == 1


def test_a_phone_that_signs_out_stays_on_the_list(rx):
    p = Phone(rx)
    p.sign_in()
    p.ask("POST", "/api/auth/logout", {})
    assert _list(rx)["iPhone"]["state"] == "out"


def test_a_phone_from_before_keeps_its_sign_in(rx):
    """Signed in with an app that had one sign-in for all: it goes on, with the same person as Immich knows it."""
    seen, tokens = rx.immich.seen, []
    for n in range(2):
        tokens.append(f"old-key-{n}")
        with seen.lock, seen.db:
            seen.db.execute("INSERT INTO phones VALUES (?,?,'{}',?)", (seen._print(tokens[n]), "iPhone", immich._utc()))
    assert _list(rx) == {}
    for t, name in zip(tokens, ("iPhone", "iPhone 2")):
        p = Phone(rx)
        p.key = t
        for _ in range(2):
            me = p.ask("GET", "/api/users/me")[1]
            assert (me["id"], me["name"]) == (seen.user, name)
    assert len(_list(rx)) == 2


def test_guessing_changes_every_password_that_waits(rx, monkeypatch):
    monkeypatch.setattr(immich.time, "sleep", lambda s: None)
    p = Phone(rx)
    p.sign_in()
    p.ask("GET", "/api/users/me")
    rx.immich.again(_list(rx)["iPhone"]["id"])
    before = rx.immich.password, _list(rx)["iPhone"]["password"]
    for _ in range(immich.Immich.WRONG_MOST):
        Phone(rx).sign_in("not-it-1")
    after = rx.immich.password, _list(rx)["iPhone"]["password"]
    assert not set(before) & set(after) and all(Phone(rx).sign_in(x)[0] == 401 for x in before)


def test_the_page_behind_the_code(rx):
    im = rx.immich
    im.rename("", "<b>Mom")
    st, page = _req(rx, "GET", f"/{rx.token}/in/{im.password}")
    assert st == 200 and im.password.encode() in page and im.status()["url"].encode() in page and b"&lt;b&gt;Mom" in page and b"<b>Mom" not in page
    assert im.status()["reached"] and "iPhone" not in rx.devices  # it only looked: nobody is signed in yet
    used = im.password
    Phone(rx).sign_in(used)
    for code in (used, "zzzzzzzz"):
        page = _req(rx, "GET", f"/{rx.token}/in/{code}")[1]
        assert b"This sign-in was used" in page and im.password.encode() not in page
    assert _req(rx, "GET", f"/wrong/in/{im.password}")[0] == 404


def test_photos_from_a_named_phone_can_be_found_by_it(rx, tmp_path):
    from familyphotos.scanner import ScanJob

    rx.immich.rename("", "Mom")
    mom, other = Phone(rx), Phone(rx)
    mom.sign_in()
    other.sign_in()
    a, b, *_ = _photos(tmp_path, 2)
    mom.send(a)
    other.send(b)
    job = ScanJob(rx.lib, rx.folders())
    job.before_events = filing.before_events
    job.start()
    _until(lambda: not job.running(), 30)
    got = rx.lib.conn().execute("SELECT p.filename, t.grp, t.name FROM photo_tags pt JOIN tags t ON t.id=pt.tag_id JOIN photos p ON p.id=pt.photo_id"
                                " WHERE pt.note='phone'").fetchall()
    assert [tuple(r) for r in got] == [("IMG_8100.JPG", "Keywords", "Mom's phone")]


def test_a_phone_that_left_the_wifi_is_told_from_one_that_sleeps(wifi, tmp_path, monkeypatch):  # noqa: F811
    there = {"yes": True}
    monkeypatch.setattr(phonelogins, "answers", lambda ip, wait=4.0: there["yes"])
    monkeypatch.setattr(phonelogins.Links, "EVERY", 0.05)
    monkeypatch.setattr(phonelogins.Links, "QUIET", 0.3)
    monkeypatch.setattr(immich.Immich, "QUIET", 1.5)
    rx = wifi[1]
    rx.use_immich()
    p = Phone(rx)
    p.sign_in()
    p.send(_photos(tmp_path, 1)[0])
    time.sleep(1)
    assert rx.immich.why("iPhone") == ""  # quiet, but on the Wi-Fi
    there["yes"] = False
    _until(lambda: rx.immich.why("iPhone") == "away")
    assert _list(rx)["iPhone"]["state"] == "away"
    st = _until(lambda: next((x for x in rx.status()["phones"] if x["phase"] == "finished"), None))
    assert st["cut"]  # there may be more on it
    _until(lambda: "mobile data" in rx.ctl.note)
    there["yes"] = True
    p.ask("GET", "/api/users/me")
    assert rx.immich.why("iPhone") == ""


def test_a_phone_that_never_answers_is_not_called_away(wifi, monkeypatch):  # noqa: F811
    monkeypatch.setattr(phonelogins, "answers", lambda ip, wait=4.0: False)
    monkeypatch.setattr(phonelogins.Links, "EVERY", 0.05)
    monkeypatch.setattr(phonelogins.Links, "QUIET", 0.1)
    rx = wifi[1]
    rx.use_immich()
    p = Phone(rx)
    p.sign_in()
    p.ask("GET", "/api/users/me")
    time.sleep(0.8)
    assert rx.immich.why("iPhone") == ""


def test_knocking():
    assert phonelogins.answers("127.0.0.1")  # nothing listens there, and it says so (Windows needs two seconds for that)


def test_a_few_photos_every_five_minutes_is_icloud(rx, tmp_path):
    im = rx.immich
    p = Phone(rx)
    p.sign_in()
    files = _photos(tmp_path, 14)

    def later(secs):
        im.pace["iPhone"]["at"] -= secs

    p.send(files[0])
    later(120)
    p.send(files[1])
    assert im.why("iPhone") == ""  # somebody looked away for two minutes
    for f in files[2:5]:
        p.send(f)
    later(301)
    p.send(files[5])
    assert im.why("iPhone") == "icloud"
    for f in files[6:13]:
        p.send(f)
    assert im.why("iPhone") == ""  # they come steadily again

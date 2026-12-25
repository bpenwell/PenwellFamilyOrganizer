"""Files from a phone are checked beside the receiving (finishing.py), and how many at once is measured."""
import os
import random
import threading
import time

import pytest

from familyphotos import phones
from familyphotos.finishing import Finisher, Lanes

from .test_app import env  # noqa: F401
from .test_localsend import App, _photos, _say, _until
from .test_phones import setup, wifi  # noqa: F401


def _settles(speed, start=2, most=6, secs=120.0):
    """Lanes on a made-up drive: `speed(n)` MB/s with n at once. How often each number was used in the last half."""
    lanes, t, used = Lanes(1, most, start), 0.0, {}
    rnd = random.Random(3)
    while t < secs:
        size = rnd.randint(1_000_000, 5_000_000)
        dt = (size + 1_000_000) / speed(lanes.n) / 1e6 * rnd.uniform(0.97, 1.03)
        t += dt
        lanes.done(size, t)
        if t > secs / 2:
            used[lanes.n] = used.get(lanes.n, 0) + dt
    return max(used, key=used.get)


def test_it_finds_how_many_at_once_suit_the_drive():
    assert _settles(lambda n: 30 * min(n, 4)) == 4  # faster up to four
    assert _settles(lambda n: 100 / n, start=4) == 1  # a disk that has to jump back and forth
    assert _settles(lambda n: 80) == 1  # it makes no difference: the fewest
    lanes = Lanes(1, 4)
    for t in range(100):  # nothing waiting is no measurement
        lanes.done(5_000_000, t)
        lanes.idle()
    assert lanes.n == 2


def test_only_so_much_waits():
    f, go, ran = Finisher(Lanes(1, 2, 1)), threading.Event(), []
    f.MOST_FILES = 3
    for i in range(3):
        assert f.put(10, lambda i=i: (go.wait(5), ran.append(i)))
    fourth = threading.Thread(target=f.put, args=(10, lambda: ran.append(3)))
    fourth.start()
    time.sleep(0.2)
    assert fourth.is_alive() and not f.wait(0.05)
    go.set()
    fourth.join(5)
    assert f.wait(5) and sorted(ran) == [0, 1, 2, 3] and f.bytes == 0
    f.put(10 ** 12, lambda: ran.append("big"))  # bigger than everything allowed: goes when nothing else is there
    assert f.wait(5) and ran[-1] == "big"
    f.close()
    assert not f.put(1, lambda: None)
    _until(lambda: not f.threads)


@pytest.fixture()
def held(monkeypatch):
    """Checking a file waits until `go` is set."""
    go, real = threading.Event(), phones.check_saved
    monkeypatch.setattr(phones, "check_saved", lambda *a: (go.wait(20), real(*a))[1])
    yield go
    go.set()


def test_the_phone_goes_on_while_files_are_checked_but_hears_finished_only_after(wifi, tmp_path, held):  # noqa: F811
    _, rx = wifi
    app = App(rx)
    _say(rx)
    _, got = app.prepare(_photos(tmp_path, 3))
    assert app.upload(got, "id0") == (200, None) and app.upload(got, "id1") == (200, None)  # answered, not checked yet
    st = rx.status()
    assert rx.added == 0 and (st["phones"][0]["phase"], st["phones"][0]["sent"]) == ("sending", 0)
    assert [a["saving"] for a in st["active"]] == [True, True]
    last = []
    t = threading.Thread(target=lambda: last.append(app.upload(got, "id2")))
    t.start()
    time.sleep(0.6)
    assert not last  # the last one waits for all of them
    held.set()
    t.join(10)
    assert last == [(200, None)] and rx.added == 3 and not rx.active
    assert rx.status()["phones"][0]["phase"] == "finished"


def test_a_file_that_goes_bad_after_its_answer_is_told_and_sent_again(wifi, tmp_path, monkeypatch):  # noqa: F811
    _, rx = wifi
    real, bad = phones.check_saved, []

    def check(path, name, *a):
        if name == "IMG_8100.JPG" and not bad:
            bad.append(1)
            with open(path, "r+b") as f:
                f.write(b"\0" * 50)
        return real(path, name, *a)

    monkeypatch.setattr(phones, "check_saved", check)
    app = App(rx)
    _say(rx)
    files = _photos(tmp_path, 2)
    _, got = app.prepare(files)
    assert app.upload(got, "id0")[0] == 200 and app.upload(got, "id1")[0] == 200
    p = rx.status()["phones"][0]
    assert (p["phase"], p["sent"], p["failed"]) == ("done", 1, 1) and rx.errors[-1]["name"] == "IMG_8100.JPG"
    st, got = app.prepare(files)  # picked again: only that one is asked for
    assert st == 200 and list(got["files"]) == ["id0"]
    assert app.upload(got, "id0")[0] == 200 and rx.added == 2
    folder = rx.lib.abs_path("From phones/iPhone/2025-03")
    assert sorted(os.listdir(folder)) == ["IMG_8100.JPG", "IMG_8101.JPG"]
    assert open(os.path.join(folder, "IMG_8100.JPG"), "rb").read() == open(files[0], "rb").read()


def test_cancelled_on_the_phone_keeps_what_arrived(wifi, tmp_path, held):  # noqa: F811
    _, rx = wifi
    app = App(rx)
    _say(rx)
    _, got = app.prepare(_photos(tmp_path, 3))
    app.upload(got, "id0")
    app.post(f"cancel?sessionId={got['sessionId']}")
    held.set()
    _until(lambda: rx.added == 1 and not rx.active)
    p = _until(lambda: rx.status()["phones"][0]["sent"] and rx.status()["phones"][0])
    assert (p["phase"], p["sent"], p["unsent"]) == ("stopped", 1, 2)


def test_finish_waits_for_what_arrived_and_closing_leaves_nothing_behind(wifi, tmp_path, held):  # noqa: F811
    _, rx = wifi
    app = App(rx)
    _say(rx)
    _, got = app.prepare(_photos(tmp_path, 4))
    app.upload(got, "id0")
    app.upload(got, "id1")
    threading.Timer(0.5, held.set).start()
    rx.stop("finished")
    assert rx.added == 2 and not rx.active and not os.path.exists(rx.staging)


def test_closed_in_the_middle_the_phone_never_heard_finished(wifi, tmp_path, held):  # noqa: F811
    lib, rx = wifi
    app = App(rx)
    _say(rx)
    files = _photos(tmp_path, 3)
    _, got = app.prepare(files)
    app.upload(got, "id0")
    threading.Timer(0.5, held.set).start()
    rx.stop("closed", wait=False)
    assert rx.added == 0 and not os.path.exists(rx.staging)
    again = phones.WifiReceiver(lib, "From phones").start()  # the next time all of them are asked for
    try:
        app = App(again)
        _say(again)
        assert len(app.prepare(files)[1]["files"]) == 3
    finally:
        again.stop("closed", wait=False)


def test_the_same_file_twice_right_after_each_other_is_one_photo(wifi, tmp_path):  # noqa: F811
    _, rx = wifi
    app = App(rx)
    _say(rx)
    one = _photos(tmp_path, 1)
    _, got = app.prepare(one + one + _photos(tmp_path, 1, 8200))
    assert [app.upload(got, f"id{i}")[0] for i in range(3)] == [200, 200, 200]
    assert (rx.added, rx.dupes, rx.errors) == (2, 1, [])


def test_an_iphone_photo_with_the_name_of_a_jpg_that_came_later_is_looked_up(setup):  # noqa: F811
    lib, _ = setup
    placer = phones.Placer(lib, "From phones", "iPhone")
    assert not placer._jpgs_named("IMG_7777")
    lib.conn().execute("INSERT INTO photos(path, folder, filename, ext, kind, size, status) VALUES"
                       " ('x/img_7777 (2).JPG', 'x', 'img_7777 (2).JPG', '.JPG', 'photo', 5, 'ok')")
    assert placer._jpgs_named("IMG_7777") and not placer._jpgs_named("IMG_77")

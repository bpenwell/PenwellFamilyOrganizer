"""The LocalSend app in a browser: the way in on both screens, the question at the computer, and its progress."""
import os

from .test_app import env  # noqa: F401
from .test_localsend import App, _photos, _until
from .test_ui_phones import page  # noqa: F401
from .test_ui_phones_edges import pair  # noqa: F401
from .manage_boxes import open_tool

SHOTS = os.environ.get("KINSHELF_SHOTS", "")


def _shot(page, name):  # noqa: F811
    if SHOTS:
        page.screenshot(path=os.path.join(SHOTS, name + ".png"), full_page=True)


def _open(page):  # noqa: F811
    from familyphotos import server as srv_mod

    open_tool(page, "phones")
    page.wait_for_selector(".ph-qr")
    return srv_mod.STATE.wifi


def _send(app, paths):
    """What LocalSend does once photos are picked and the computer is tapped, in the background."""
    import threading

    out = {}

    def go():
        out["status"], got = app.prepare(paths)
        if out["status"] == 200:
            out["sent"] = [app.upload(got, fid)[0] for fid in got["files"]]

    t = threading.Thread(target=go, daemon=True)
    t.start()
    return t, out


def test_iphone_steps_come_first_and_a_scanned_phone_just_sends(pair, tmp_path):  # noqa: F811
    page, phone, rx = pair  # noqa: F811
    assert "LocalSend" in page.inner_text(".ph-how") and page.is_visible(".ph-qr")
    assert phone.get_attribute("#ls-get", "href").startswith("https://apps.apple.com/")
    app = App(rx)
    app.post("register", app.info)
    page.wait_for_selector(".ph-connected:has-text('Pick your photos in LocalSend')")
    assert page.locator(".ph-how li.done").count() == 2 and page.locator(".ph-flow li.now").inner_text().endswith("Pick photos")
    _shot(page, "pc-localsend")
    _shot(phone, "phone-localsend")
    t, out = _send(app, _photos(tmp_path, 3))
    t.join(20)
    assert out == {"status": 200, "sent": [200, 200, 200]}  # it opened the page from the code, so nobody was asked
    page.wait_for_selector(".ph-finale", timeout=20000)
    assert "3" in page.inner_text(".ph-finale")
    _shot(page, "pc-localsend-done")


def test_picking_in_safari_puts_the_app_card_away(pair, tmp_path):  # noqa: F811
    _, phone, rx = pair
    phone.set_input_files("#file", _photos(tmp_path, 2))
    phone.wait_for_selector("body.over #fin-title", timeout=15000)
    assert not phone.is_visible("#ls-card") and not phone.is_visible("#ls-or") and rx.added == 2


def test_an_unknown_phone_is_let_in_at_the_computer(page, tmp_path):  # noqa: F811
    rx = _open(page)
    t, out = _send(App(rx), _photos(tmp_path, 2))
    page.wait_for_selector(".ph-ask")
    assert "wants to send 2 photos" in page.inner_text(".ph-ask")
    _shot(page, "pc-localsend-ask")
    page.wait_for_selector("#workbar.on .wb-text:has-text('let it in')", timeout=12000)
    page.click(".ph-let-in")
    page.wait_for_selector(".ph-phone[data-phase], .ph-finale")
    page.wait_for_function("!document.querySelector('#workbar .wb-text').textContent.includes('let it in')", timeout=1000)
    t.join(20)
    assert out["sent"] == [200, 200]
    page.wait_for_selector(".ph-finale", timeout=20000)
    assert not page.errors, page.errors


def test_no_means_no_and_the_question_goes_away(page, tmp_path):  # noqa: F811
    rx = _open(page)
    t, out = _send(App(rx), _photos(tmp_path, 1))
    page.click(".ph-keep-out")
    t.join(20)
    assert out == {"status": 403} and rx.added == 0
    page.wait_for_selector(".ph-ask", state="detached")
    assert page.is_visible(".ph-qr")


def test_away_from_the_import_page_the_bottom_bar_says_a_phone_is_waiting(page, tmp_path):  # noqa: F811
    rx = _open(page)
    page.evaluate("history.back()")
    page.wait_for_selector(".ph-qr", state="detached")
    t, out = _send(App(rx), _photos(tmp_path, 1))
    page.wait_for_selector("#workbar.on .wb-text:has-text('let it in')", timeout=12000)
    page.click(".wb-import")
    page.click(".ph-let-in")
    t.join(20)
    assert out["sent"] == [200]


def test_a_stopped_transfer_says_how_to_go_on_in_the_app(pair, tmp_path):  # noqa: F811
    page, _, rx = pair  # noqa: F811
    app = App(rx)
    _, got = app.prepare(_photos(tmp_path, 3))
    assert app.upload(got, "id0")[0] == 200
    app.post(f"cancel?sessionId={got['sessionId']}")
    page.wait_for_selector(".ph-phone-stopped:has-text('in LocalSend again')", timeout=8000)
    assert "1 of 3 saved" in page.inner_text(".ph-phone-stopped")
    _until(lambda: rx.added == 1)


def test_while_photos_come_in_it_says_to_keep_localsend_open_and_stay_on_the_wifi(pair, tmp_path):  # noqa: F811
    page, _, rx = pair  # noqa: F811
    app = App(rx)
    _, got = app.prepare(_photos(tmp_path, 3))
    assert app.upload(got, "id0")[0] == 200
    page.wait_for_selector(".ph-stay:visible", timeout=8000)
    _shot(page, "pc-localsend-sending")
    said = page.inner_text(".ph-focus-foot")
    at = [said.index(s) for s in ("Keep LocalSend open", "off the Wi-Fi", "You can keep using Hand-Down Drive")]
    assert at == sorted(at)
    for fid in ("id1", "id2"):
        assert app.upload(got, fid)[0] == 200
    page.wait_for_selector(".ph-finale", timeout=20000)
    assert not page.is_visible(".ph-stay")
    # a phone that sends from its browser doesn't have LocalSend to keep open
    rx.phone_state({"session": "web", "phase": "sending", "total": 9, "sent": 1, "bytes_total": 900, "bytes_sent": 100}, "iPhone")
    page.wait_for_selector(".ph-stay:visible", timeout=8000)
    assert "Wi-Fi" in page.inner_text(".ph-stay") and "LocalSend" not in page.inner_text(".ph-stay")
    assert not page.errors, page.errors


def test_the_next_batch_doesnt_wait_for_the_library(pair, tmp_path, monkeypatch):  # noqa: F811
    """The finish screen comes as soon as a batch is on the drive, the next one can be sent right away, and the library
    catches up behind both."""
    import threading

    from familyphotos import filing
    from familyphotos import server as srv_mod

    page, _, rx = pair  # noqa: F811
    rx.on_quiet = rx.adds
    hold, real = threading.Event(), srv_mod._settle

    def slow(*a, **kw):
        assert hold.wait(60)
        real(*a, **kw)

    monkeypatch.setattr(srv_mod, "_settle", slow)
    app = App(rx)
    try:
        t, out = _send(app, _photos(tmp_path, 3))
        t.join(20)
        page.wait_for_selector(".ph-finale", timeout=5000)
        assert page.inner_text(".ph-done-title") == "3 photos saved to your drive"
        assert "Ready for the next batch" in page.inner_text(".ph-next") and "Hand-Down Drive" in page.inner_text(".ph-next")
        assert "in the background" in page.inner_text(".ph-adding") and page.locator(".ph-see").is_disabled()
        assert "until you've made a second copy" in page.inner_text(".ph-keep") and page.locator(".ph-clear").is_disabled()
        assert "close this page" not in page.inner_text(".ph-safe")
        assert rx.in_library == 0
        _shot(page, "pc-batch-1-saved")
        _, got = app.prepare(_photos(tmp_path, 4, 8300))
        assert app.upload(got, "id0")[0] == 200
        page.wait_for_selector(".ph-phone[data-phase=sending]", timeout=8000)
        page.wait_for_selector(".ph-behind:has-text('in the background')", timeout=8000)
        assert page.locator(".ph-finale").count() == 0
        _shot(page, "pc-batch-2-sending")
        assert [app.upload(got, f)[0] for f in ("id1", "id2", "id3")] == [200] * 3
        page.wait_for_selector(".ph-done-title:text('7 photos saved to your drive')", timeout=8000)
        assert "4 in the last batch" in page.inner_text(".ph-done-line")
        assert rx.in_library == 0
    finally:
        hold.set()
    page.wait_for_selector(".ph-see:enabled", timeout=40000)
    page.wait_for_selector(".ph-adding", state="hidden")
    _shot(page, "pc-batches-done")
    assert rx.in_library == 7 and not filing.pending(srv_mod.STATE.lib)
    assert not page.errors, page.errors


def test_the_page_says_how_many_are_being_checked(pair, tmp_path, monkeypatch):  # noqa: F811
    import threading

    from familyphotos import phones

    page, _, rx = pair
    go, real = threading.Event(), phones.check_saved
    monkeypatch.setattr(phones, "check_saved", lambda *a: (go.wait(30), real(*a))[1])
    app = App(rx)
    paths = _photos(tmp_path, 8)
    _, got = app.prepare(paths)
    try:
        for i in range(5):
            assert app.upload(got, f"id{i}")[0] == 200
        page.wait_for_selector(".ph-phone[data-phase=sending] .ph-numbers:has-text('checking 5 on your drive')", timeout=10000)
        assert page.inner_text(".ph-phone .ph-line") == "Receiving 6 of 8 from iPhone"
        page.wait_for_selector("#workbar .wb-text:has-text('6 of 8')", timeout=10000)
        assert page.inner_text(".ph-numbers").startswith("6")  # in % of the bytes, counted when they arrive
        _shot(page, "pc-checking")
        assert [app.upload(got, f"id{i}")[0] for i in (5, 6)] == [200, 200]
        last = threading.Thread(target=app.upload, args=(got, "id7"))
        last.start()
        page.wait_for_selector(".ph-line:has-text('Everything arrived. Checking the last 8 on your drive')", timeout=10000)
        _shot(page, "pc-checking-last")
    finally:
        go.set()
    last.join(20)
    page.wait_for_selector(".ph-finale", timeout=20000)
    assert rx.added == 8 and not page.errors, page.errors


def test_the_phone_page_finds_how_many_at_once_are_fastest(pair):  # noqa: F811
    _, phone, _ = pair
    settles = """(speed) => {
      Object.assign(lanes, { n: 3, up: true, base: 0, trial: false, rest: 0, nap: 1, from: 0, bytes: 0 });
      const real = [moreWorkers, queue, workers];
      moreWorkers = () => {}; queue = [{ state: 'waiting', file: {} }];
      const used = {};
      for (let t = 1000; t < 200000; t += 1000) {
        workers = lanes.n; steer(t); lanes.bytes += speed[lanes.n] * 1e6; used[lanes.n] = (used[lanes.n] || 0) + 1;
      }
      [moreWorkers, queue, workers] = real;
      return Number(Object.keys(used).sort((a, b) => used[b] - used[a])[0]);
    }"""
    assert phone.evaluate(settles, [0, 5, 10, 15, 20, 25]) == 5
    assert phone.evaluate(settles, [0, 20, 20, 20, 20, 20]) == 2
    assert phone.evaluate(settles, [0, 5, 10, 20, 14, 10]) == 3


def _two_that_fail(monkeypatch, names):
    """The drive doesn't take these files, until the names are taken out of the set."""
    from familyphotos import phones

    real = phones.check_saved

    def check(path, name, *a, **kw):
        if name in names:
            raise phones.CantImport("It didn't read back the same. Send it again.")
        return real(path, name, *a, **kw)

    monkeypatch.setattr(phones, "check_saved", check)
    return names


def _five_of_eight(page, rx, tmp_path, monkeypatch):  # noqa: F811
    """One was on the drive before, five are saved and two don't copy."""
    app = App(rx)
    files = _photos(tmp_path, 8)
    _, got = app.prepare(files[:1])
    assert app.upload(got, "id0")[0] == 200
    page.wait_for_selector(".ph-done-title:text('1 photo saved to your drive')", timeout=8000)
    page.click(".ph-more")  # seen: from here on it's one that was here before
    page.wait_for_selector(".ph-finale", state="detached")
    bad = _two_that_fail(monkeypatch, {"IMG_8103.JPG", "IMG_8106.JPG"})
    _, got = app.prepare(files)
    for f in got["files"]:
        app.upload(got, f)  # (answered on arrival, so only the last ones can say that they weren't saved)
    page.wait_for_selector(".ph-done-title:text(\"8 photos checked, 5 new ones saved to your drive, 2 didn't copy\")", timeout=8000)
    assert page.locator(".ph-errors li").count() == 2
    _shot(page, "pc-localsend-two-failed")
    return app, files, got, bad


def _all_in(page):  # noqa: F811
    page.wait_for_selector(".ph-done-title:text('8 photos checked, 7 new ones saved to your drive')", timeout=8000)
    assert "didn't copy" not in page.inner_text(".ph-finale") and page.locator(".ph-errors, .ph-not-here, .partly").count() == 0
    assert "Ready for the next batch" in page.inner_text(".ph-next")
    assert not page.errors, page.errors


def test_sending_the_group_again_after_two_failed_counts_every_photo_once(pair, tmp_path, monkeypatch):  # noqa: F811
    page, _, rx = pair  # noqa: F811
    app, files, _, bad = _five_of_eight(page, rx, tmp_path, monkeypatch)
    # still not: the same two, and no others
    _, got = app.prepare(files)
    assert sorted(got["files"]) == ["id3", "id6"]
    for f in got["files"]:
        app.upload(got, f)
    page.wait_for_timeout(2500)
    assert page.inner_text(".ph-done-title") == "8 photos checked, 5 new ones saved to your drive, 2 didn't copy"
    assert page.locator(".ph-errors li").count() == 2
    bad.clear()
    _, got = app.prepare(files)
    assert [app.upload(got, f)[0] for f in got["files"]] == [200, 200]
    _all_in(page)
    assert "2 in the last batch" in page.inner_text(".ph-done-line")
    _shot(page, "pc-localsend-sent-again")
    assert app.prepare(files) == (204, None)  # and once more, with nothing left to send
    page.wait_for_timeout(2500)
    _all_in(page)


def test_retry_in_localsend_carries_on_with_the_same_batch(pair, tmp_path, monkeypatch):  # noqa: F811
    page, _, rx = pair  # noqa: F811
    app, _, got, bad = _five_of_eight(page, rx, tmp_path, monkeypatch)
    bad.clear()
    assert [app.upload(got, f)[0] for f in ("id3", "id6")] == [200, 200]
    _all_in(page)
    assert not rx.errors


def test_only_the_two_that_failed_sent_again(pair, tmp_path, monkeypatch):  # noqa: F811
    page, _, rx = pair  # noqa: F811
    app, files, _, bad = _five_of_eight(page, rx, tmp_path, monkeypatch)
    bad.clear()
    _, got = app.prepare([files[3], files[6]])
    assert [app.upload(got, f)[0] for f in got["files"]] == [200, 200]
    _all_in(page)


def test_a_group_that_stopped_and_was_sent_again_counts_once(pair, tmp_path):  # noqa: F811
    page, _, rx = pair  # noqa: F811
    app = App(rx)
    files = _photos(tmp_path, 5)
    _, got = app.prepare(files)
    assert [app.upload(got, f)[0] for f in ("id0", "id1", "id2")] == [200] * 3
    app.post(f"cancel?sessionId={got['sessionId']}")
    page.wait_for_selector(".ph-phone-stopped", timeout=8000)
    _, got = app.prepare(files)
    assert sorted(got["files"]) == ["id3", "id4"]
    page.wait_for_selector(".ph-phone[data-phase=sending]", timeout=8000)
    assert page.locator(".ph-phone-stopped").count() == 0
    assert page.inner_text(".ph-saved") == "✓ 3 saved to your drive so far"
    assert [app.upload(got, f)[0] for f in got["files"]] == [200, 200]
    page.wait_for_selector(".ph-done-title:text('5 photos saved to your drive')", timeout=8000)
    page.click(".ph-more")
    page.wait_for_selector(".ph-finale", state="detached")
    assert app.prepare(files) == (204, None)  # seen before, so now they are the ones that were here
    page.wait_for_selector(".ph-done-title:text('5 photos checked, all already on your drive')", timeout=8000)
    assert not page.errors, page.errors

"""Import from phone, from the pick until the photos are in the library: both screens show steady, honest progress."""
import json
import re
import threading
import time

from familyphotos import phones

from .sample_drive import _img
from .test_app import env  # noqa: F401  (fixture)
from .test_phones import IPHONE, _req, setup, wifi  # noqa: F401  (fixtures)
from .test_ui_phones import page  # noqa: F401  (fixture)
from .manage_boxes import by_hand, open_tool


def _open(page):  # noqa: F811
    from familyphotos import server as srv_mod

    open_tool(page, "phones")
    by_hand(page)
    return srv_mod.STATE.wifi


def _say(rx, **kw):
    st, raw = _req(rx, "POST", f"/{rx.token}/state", json.dumps({"session": "s1", **kw}))
    assert st == 200, raw
    return json.loads(raw)


def _phone(page, rx, **kw):  # noqa: F811
    ctx = page.context.browser.new_context(user_agent=IPHONE, viewport={"width": 390, "height": 844}, **kw)
    phone = ctx.new_page()
    phone.errors = []
    phone.on("pageerror", lambda e: phone.errors.append(str(e)))
    phone.goto(rx.url)
    phone.click("#fallback summary")  # sending from the browser is folded away under the LocalSend steps
    return phone


# ------------------------------------------------------------------ the numbers
def _run_phone(rx, monkeypatch, rate, seconds, total=2_000_000_000):
    """A phone reporting every second at `rate(second)` bytes a second; what the computer says after each report."""
    clock = [time.time()]
    monkeypatch.setattr(phones.time, "time", lambda: clock[0])
    sent, out = 0, []
    for s in range(seconds):
        a = rx.phone_state({"session": "s1", "phase": "sending", "total": 100, "sent": 0, "bytes_total": total,
                            "bytes_sent": sent}, "iPhone")
        out.append((a["secs_left"], (total - sent) / max(1, rate(s))))
        sent = min(total, sent + rate(s))
        clock[0] += 1
    return out


def test_time_left_is_steady_and_the_same_everywhere(wifi, monkeypatch):  # noqa: F811
    from familyphotos import jobs

    _, rx = wifi
    # Wi-Fi that swings between 4 and 16 MB a second every few seconds
    out = _run_phone(rx, monkeypatch, lambda s: 4_000_000 if s % 6 < 3 else 16_000_000, 120)
    shown = [a for a, _ in out]
    assert shown[:4] == [None] * 4  # not known yet: nothing is shown
    first = next(i for i, v in enumerate(shown) if v is not None)
    assert first <= 6 and None not in shown[first:]  # once there, it stays
    steps = [abs(b - a) for a, b in zip(shown[20:], shown[21:])]
    assert max(steps) <= 15, max(steps)  # out of three minutes
    assert abs(shown[100] - (2_000_000_000 - 100 * 10_000_000) / 10_000_000) < 30
    job = next(j for j in jobs.all_status() if j["key"] == "phone_wifi")
    p = rx.status()["phones"][0]
    assert abs(p["secs_left"] - job["eta_seconds"]) <= 1  # the same estimate, looked at a second apart
    # half of it was here from an earlier try: that says nothing about today's speed
    _say(rx, session="s2", phase="sending", total=9, bytes_total=2_000_000_000, bytes_sent=1_000_000_000)
    rx.phones["s2"]["_t"] -= 5
    assert 450 < _say(rx, session="s2", bytes_sent=1_010_000_000)["secs_left"] < 550
    _say(rx, session="s2", phase="cancelled")
    # the phone goes quiet: no number is better than an old one
    rx.phones["s1"]["at"] -= rx.PHONE_STALE + 1
    rx._sync_job()
    assert next(q for q in rx.status()["phones"] if q["session"] == "s1")["secs_left"] is None
    assert next(j for j in jobs.all_status() if j["key"] == "phone_wifi")["eta_seconds"] is None


def test_bar_waits_while_part_of_a_file_is_sent_again_and_starts_over_for_a_new_batch(wifi):  # noqa: F811
    from familyphotos import jobs

    _, rx = wifi

    def pct():
        j = next(j for j in jobs.all_status() if j["key"] == "phone_wifi")
        p = rx.status()["phones"][0]
        assert round(j["done"] / j["total"] * 100) == round(p["pct"])
        return p["pct"]

    _say(rx, phase="sending", total=10, sent=6, bytes_total=1000, bytes_sent=600)
    assert pct() == 60
    _say(rx, phase="sending", bytes_sent=520)  # the connection dropped: this file carries on from what arrived
    assert pct() == 60 and rx.status()["phones"][0]["bytes_sent"] == 520  # the bar waits, the size is the real one
    _say(rx, phase="sending", bytes_sent=700)
    assert pct() == 70
    _say(rx, phase="done", sent=10, bytes_sent=1000)
    # 5 more, on the same page: their own bar, not the last half of a bar that was full a moment ago
    _say(rx, phase="sending", total=15, sent=10, bytes_total=1500, bytes_sent=1000,
         batch_total=5, batch_done=0, batch_bytes=500, batch_bytes_sent=0)
    p = rx.status()["phones"][0]
    assert pct() == 0 and (p["batch_total"], p["batch_done"], p["sent"]) == (5, 0, 10)
    assert "1 of 5" in rx.ctl.note


def test_a_long_file_is_not_a_quiet_phone(wifi):  # noqa: F811
    _, rx = wifi
    _say(rx, phase="sending", total=3, sent=0, bytes_total=3000, bytes_sent=0)
    rx.phones["s1"]["at"] -= rx.PHONE_STALE + 5
    assert rx.status()["phones"][0]["stale"]
    rx.active["x"] = {"key": "k", "name": "MOV_1.MOV", "size": 9, "done": 1, "device": "iPhone"}
    rx.last_upload = time.time()  # bytes of a long video are still coming in
    assert not rx.status()["phones"][0]["stale"]
    rx.active.clear()


def test_cable_progress_never_steps_back_after_a_batch(tmp_path):
    """A phone on a cable copies a batch, then hands it over file by file: the bar stays where the batch got to."""
    from familyphotos.catalog import Library

    lib = Library.create(str(tmp_path / "d"), str(tmp_path / "d" / "_PhotoLibrary"), "T", "V1", "drive")

    class Batches(phones.Source):
        id = device_key = "t"
        name, kind, category = "Phone", "usb", "phone"

        def fetch(self, items, staging, job):
            for k in (0, 5):
                job.progress(100 * (k + 5))
                for it in items[k:k + 5]:
                    seen.append(job.done)
                    yield it, None, "gone"
                    seen.append(job.done)

    seen = []
    items = [phones.Item(str(i), f"IMG_{i}.JPG", 100) for i in range(10)]
    imp = phones.Importer(lib, Batches(), items, "From phones", "Phone").start()
    imp.thread.join(20)
    assert seen == sorted(seen) and seen[-1] == 1000
    lib.close()


# ------------------------------------------------------------------ the computer's screen
def test_computer_updates_in_place(page):  # noqa: F811
    rx = _open(page)
    _say(rx, phase="sending", total=10, sent=4, bytes_total=10_000_000, bytes_sent=4_000_000)
    page.wait_for_selector(".ph-focus-view .ph-phone[data-phase=sending]")
    page.evaluate("""() => { const v = document.querySelector('.ph-focus-view');
      v.querySelector('.bar').mark = v.querySelector('.bar i').mark = document.querySelector('.ph-flow').mark = 1;
      document.querySelector('.ph-cancel').focus(); }""")
    assert "40%" in page.locator(".ph-numbers").inner_text()
    _say(rx, phase="sending", sent=6, bytes_sent=6_000_000)
    page.wait_for_selector(".ph-numbers:has-text('60%')", timeout=8000)
    assert page.evaluate("""() => { const v = document.querySelector('.ph-focus-view');
      return [v.querySelector('.bar').mark, v.querySelector('.bar i').mark, document.querySelector('.ph-flow').mark,
        document.activeElement.className, v.querySelector('.bar').getAttribute('aria-valuenow'), v.querySelector('.bar i').style.width]; }""") \
        == [1, 1, 1, "ph-cancel", "60", "60%"]
    assert "Receiving 7 of 10 from iPhone" in page.locator(".ph-line").inner_text()
    assert "working out" not in page.locator(".ph-focus-view").inner_text()
    # another step is another card
    _say(rx, phase="checking", total=25)
    page.wait_for_selector(".ph-phone[data-phase=checking]", timeout=8000)
    assert "iPhone picked 25. Checking which are new" in page.locator(".ph-phone").inner_text()
    assert page.locator(".ph-flow li.now").inner_text().endswith("Saving to the drive")
    _say(rx, session="s2", phase="choosing")
    page.wait_for_selector(".ph-phone[data-session=s2]", timeout=8000)
    page.click(".ph-cancel")
    page.wait_for_selector(".ph-qr:visible", timeout=10000)  # nothing had arrived: a fresh start
    assert not rx.on
    assert not page.errors, page.errors


def test_the_photos_land_as_prints_while_they_come_in(page, tmp_path):  # noqa: F811
    rx = _open(page)
    asked = []
    page.on("request", lambda r: asked.append(r.url) if "/arrived" in r.url else None)

    def send(name, data):
        assert _req(rx, "POST", f"/{rx.token}/upload?name={name}&size={len(data)}&offset=0", data)[0] == 200

    files = [open(f, "rb").read() for f in _photos(tmp_path, 10)]
    _say(rx, phase="sending", total=10, sent=0, bytes_total=10_000_000, bytes_sent=0)
    page.wait_for_selector(".ph-phone[data-phase=sending]")
    assert page.locator(".ph-print-place").count() == 0 and not page.is_visible(".ph-prints")  # no gray places before there are photos
    assert page.get_attribute(".ph-prints", "aria-hidden") == "true"
    for i in range(2):
        send(f"IMG_{i}.JPG", files[i])
    send("IMG_2.MOV", b"\0" * 5000)
    send("IMG_3.JPG", b"not a picture")  # just left out
    page.wait_for_function("document.querySelectorAll('.ph-print').length === 3", timeout=8000)
    assert page.locator(".ph-print-place").count() == 3
    assert page.locator(".ph-print-place").first.bounding_box()["width"] > 220  # the photos are what the page is about
    page.evaluate("document.querySelectorAll('.ph-print').forEach((p) => { p.mark = 1; })")
    n = len(asked)
    page.wait_for_timeout(3500)  # two more looks: nothing is asked for again
    assert len(asked) == n == 3
    assert page.evaluate("[...document.querySelectorAll('.ph-print')].every((p) => p.mark)")
    # more than there are places: a new one covers the oldest
    for i in range(4, 8):
        send(f"IMG_{i}.JPG", files[i])
    page.wait_for_function("document.querySelectorAll('.ph-print').length === 7", timeout=8000)
    send("IMG_8.JPG", files[8])
    page.wait_for_function("document.querySelectorAll('.ph-print').length === 8", timeout=8000)
    send("IMG_9.JPG", files[9])
    page.wait_for_function("!document.querySelector('.ph-print-place .ph-print').mark", timeout=8000)
    page.wait_for_function("document.querySelectorAll('.ph-print').length === 8", timeout=8000)
    page.emulate_media(reduced_motion="reduce")
    assert page.evaluate("getComputedStyle(document.querySelector('.ph-print')).animationName") == "none"
    # the page shows how far it is, so the bottom bar doesn't, and a small window fits the whole header
    page.set_viewport_size({"width": 900, "height": 800})
    assert not page.is_visible("#workbar.on")
    assert page.evaluate("(() => { const e = document.querySelector('header.top'); return e.scrollWidth <= e.clientWidth; })()")
    assert not page.errors, page.errors


def test_a_card_says_what_it_is_doing(page, monkeypatch):  # noqa: F811
    go, first = threading.Event(), threading.Event()
    orig = phones.FolderSource.fetch

    def slow(self, items, staging, job):
        first.wait(30)
        for n, x in enumerate(orig(self, items, staging, job)):
            yield x
            if n == 0:
                while not go.is_set() and job.wait_while_paused():
                    time.sleep(0.05)

    monkeypatch.setattr(phones.FolderSource, "fetch", slow)
    _open(page)
    page.click(".ph-found button")
    page.click(".ph-go", timeout=15000)
    page.wait_for_selector(".ph-progress h3:has-text('Getting the first files')")
    page.wait_for_selector(".ph-progress .ph-line:has-text('files')")
    assert page.locator(".ph-progress .bar.ph-unknown").count() == 1
    first.set()
    page.wait_for_selector(".ph-progress h3:has-text('Copying from')")
    assert re.search(r"\d+% · .+ of .+", page.locator(".ph-line").inner_text())
    # Pause answers at once, whatever the computer is busy with
    held = []
    page.route("**/api/jobs/phone_import/pause", lambda r: held.append(r))
    page.click(".ph-pause")
    page.wait_for_function("() => document.querySelector('.ph-progress h3').textContent === 'Pausing…'", timeout=1000)
    assert page.locator(".ph-pause").is_disabled()
    page.wait_for_timeout(700)
    assert page.locator(".ph-progress h3").inner_text() == "Pausing…"  # a look in between doesn't take it back
    held[0].continue_()
    page.wait_for_selector(".ph-progress h3:text-is('Paused')")
    assert page.locator(".ph-pause").inner_text() == "Resume" and page.locator(".ph-pause").is_enabled()
    assert page.locator(".ph-progress .bar.ph-still").count() == 1
    page.click(".ph-pause")
    page.wait_for_selector(".ph-progress h3:has-text('Copying from')")
    page.route("**/api/jobs/phone_import/stop", lambda r: held.append(r))
    page.click(".ph-stop")
    page.wait_for_function("() => document.querySelector('.ph-progress h3').textContent === 'Cancelling…'", timeout=1000)
    assert page.locator(".ph-stop").is_disabled()
    held[1].continue_()
    page.wait_for_selector(".ph-done", timeout=20000)
    assert not page.errors, page.errors


# ------------------------------------------------------------------ the phone's screen
def _photos(tmp_path, n, first=7100):
    out = []
    for i in range(n):
        p = str(tmp_path / f"IMG_{first + i}.JPG")
        _img(p, ((first + i * 37) % 255, (i * 11) % 255, 90), exif_date="2025:03:04 05:06:07")
        out.append(p)
    return out


def test_phone_shows_each_step_and_a_second_batch_has_its_own_bar(page, tmp_path):  # noqa: F811
    rx = _open(page)
    phone = _phone(page, rx)
    # every change of the progress card, as the person would see it
    phone.evaluate("""() => { window.seen = [];
      const note = () => { const d = (id) => document.getElementById(id); if (d('progress').classList.contains('hide')) return;
        window.seen.push([d('step').textContent, d('summary').textContent, d('bar').className, parseFloat(d('overall').style.width) || 0, d('detail').textContent, !d('pick').classList.contains('hide')]); };
      new MutationObserver(note).observe(document.getElementById('progress'), { subtree: true, childList: true, attributes: true, characterData: true }); }""")
    orig_check, gate = rx.check, threading.Event()

    def slow_check(files, device):
        gate.wait(20)
        return orig_check(files, device)

    rx.check = slow_check
    for go_round, (n, first) in enumerate(((8, 7100), (6, 7200))):
        gate.clear()
        phone.evaluate("() => { window.seen = []; }")
        with phone.expect_file_chooser() as chooser:
            phone.click("#fin-more" if go_round else "#pick")
        assert phone.locator("#wait-step").inner_text() == "Step 2 of 4 · Pick photos"
        chooser.value.set_files(_photos(tmp_path, n, first))
        phone.wait_for_selector(f"#summary:has-text('Checking which of {n} are new')")
        assert phone.locator("#bar").get_attribute("class") == "bar wait"
        page.wait_for_selector(f".ph-phone[data-phase=checking]:has-text('picked {n}')", timeout=8000)
        phone.wait_for_timeout(1700)  # a report and its answer meanwhile don't bring the last "Done" back
        assert "Checking" in phone.locator("#summary").inner_text()
        assert not phone.is_visible("#pick")
        gate.set()
        phone.wait_for_selector("#alldone:not(.hide)", timeout=30000)
        seen = [s for s in phone.evaluate("() => window.seen") if s[1].startswith("Sending")]
        assert seen and all(s[0] == "Step 3 of 4 · Saving to the drive" and s[1].endswith(f"of {n}") for s in seen), seen[:3]
        widths = [s[3] for s in seen]
        assert widths == sorted(widths), widths
        assert re.match(r"\d+% · \S+ \S+ of \S+ \S+", seen[-1][4]), seen[-1]
        assert not phone.is_visible("#progress") and not phone.is_visible("#keepopen")
    assert rx.added == 14 and not phone.errors and not page.errors, (phone.errors, page.errors)
    phone.context.close()


def test_phone_says_when_the_connection_is_lost(page, tmp_path):  # noqa: F811
    rx = _open(page)
    phone = _phone(page, rx)
    held = []
    phone.route("**/upload?**", lambda r: held.append(r))
    phone.set_input_files("#file", _photos(tmp_path, 3))
    phone.wait_for_selector("#summary:has-text('Sending 1 of 3')")
    assert phone.locator("#keepopen").inner_text() == "Keep this page open and the screen on."
    for _ in range(50):
        if len(held) == 3:
            break
        phone.wait_for_timeout(100)
    # the flag the uploads keep (`offline`); `var` only makes one where the page has none of its own yet
    phone.evaluate("() => { try { (0, eval)('offline = true'); } catch (e) { window.offline = true; } pc.secs_left = 200; draw(); }")
    phone.wait_for_selector("#paused:has-text('Lost the connection. Carrying on by itself when it')")
    assert phone.locator("#summary").inner_text() == "Paused at 1 of 3"
    assert "min left" not in phone.locator("#detail").inner_text()
    assert phone.locator("#bar").get_attribute("class") == "bar still"
    phone.evaluate("() => { (0, eval)('offline = false'); pc.secs_left = 200; draw(); }")
    phone.wait_for_selector("#detail:has-text('about 3 min left')")
    assert not phone.is_visible("#paused")
    for r in held:
        r.continue_()
    phone.unroute("**/upload?**")
    phone.wait_for_selector("#alldone:not(.hide)", timeout=30000)
    assert not phone.errors, phone.errors
    phone.context.close()


def test_phone_waits_calmly_with_reduced_motion(page):  # noqa: F811
    rx = _open(page)
    phone = _phone(page, rx, reduced_motion="reduce")
    with phone.expect_file_chooser():
        phone.click("#pick")
    phone.evaluate("() => { pickOpened = Date.now() - 25000; waitingText(); }")
    assert phone.locator("#wait-title").inner_text() == "Getting the photos ready to send…"
    assert phone.locator("#wait-step").inner_text() == "Step 2 of 4 · Pick photos"
    assert phone.locator("#wait-time").inner_text() == "1 second so far"
    assert phone.evaluate("() => getComputedStyle(document.querySelector('#waiting .bar'), '::after').animationName") == "none"
    page.wait_for_selector(".ph-phone[data-phase=preparing]", timeout=8000)
    assert page.locator(".ph-flow li.now").inner_text().endswith("Pick photos")
    assert not phone.errors, phone.errors
    phone.context.close()

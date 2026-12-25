"""Browser test for the finish screen of Import from phone: what came in and the next step, nothing else."""
import json
import os

import pytest

from .sample_drive import _img
from .test_app import env  # noqa: F401  (fixture)
from .test_phones import _req
from .test_ui_phones import page  # noqa: F401  (fixture)
from .manage_boxes import open_import, open_tool

SHOTS = os.environ.get("PHONE_SHOTS")
GONE = (".ph-qr", ".ph-head", ".ph-how", ".ph-found", ".ph-finish", ".ph-recv", ".ph-flow li.now", ".ph-phone", ".tool-head")


def shots(pg, name):
    """With PHONE_SHOTS=<folder> each screen is saved wide and phone-sized, light and dark."""
    if not SHOTS:
        return
    for w, hh in ((1280, 900), (390, 844)):
        for theme in ("light", "dark"):
            pg.set_viewport_size({"width": w, "height": hh})
            pg.evaluate("t => { document.documentElement.dataset.theme = t; }", theme)
            pg.wait_for_timeout(700)
            pg.screenshot(path=os.path.join(SHOTS, f"{name}-{w}-{theme}.png"))
    pg.set_viewport_size({"width": 1280, "height": 900})


class Phone:
    def __init__(self, rx, tmp_path, session="s1"):
        self.rx, self.tmp, self.session = rx, tmp_path, session

    def say(self, phase, **kw):
        st, raw = _req(self.rx, "POST", f"/{self.rx.token}/state", json.dumps({"session": self.session, "phase": phase, **kw}))
        assert st == 200, raw

    def send(self, *nums, ext="JPG"):
        for n in nums:
            p = str(self.tmp / f"IMG_{n}.JPG")
            _img(p, (n * 37 % 255, n * 91 % 255, 140), exif_date="2025:03:04 05:06:07")
            data = open(p, "rb").read()
            st, raw = _req(self.rx, "POST", f"/{self.rx.token}/upload?name=IMG_{n}.{ext}&size={len(data)}&offset=0", data)
            assert st == 200, raw


@pytest.fixture()
def wifi(page, tmp_path):  # noqa: F811
    from familyphotos import server as srv_mod

    open_tool(page, "phones")
    page.wait_for_selector(".ph-qr")
    return page, Phone(srv_mod.STATE.wifi, tmp_path), srv_mod.STATE.wifi


def title(pg):
    return pg.locator(".ph-done-title").inner_text()


def only_the_finish(pg):
    for sel in GONE:
        assert not any(x.is_visible() for x in pg.locator(sel).all()), sel


def test_wifi_finish_takes_over_by_itself(wifi):
    pg, ph, rx = wifi
    # note every screen the page goes through from here on
    pg.evaluate("""() => { window.seen = []; setInterval(() => {
      const vis = (s) => { const e = document.querySelector(s); return !!e && e.offsetParent !== null; };
      const now = vis('.ph-finale') ? 'finish' : vis('.ph-qr') ? 'qr' : vis('.ph-phone') ? 'phone' : '';
      if (now && seen[seen.length - 1] !== now) seen.push(now); }, 40); }""")
    ph.say("sending", total=6, bytes_total=600)
    pg.wait_for_selector(".ph-phone[data-phase=sending]")
    ph.send(1, 2, 3, 4, 5, 6)
    ph.say("done", sent=6, bytes_sent=600)
    pg.wait_for_selector(".ph-finale", timeout=5000)  # at once: adding them to the library goes on behind it
    pg.wait_for_selector(".ph-see:enabled", timeout=30000)
    assert title(pg) == "6 photos and videos saved to your drive"
    pg.wait_for_function("() => seen[seen.length - 1] === 'finish'")
    assert pg.evaluate("seen") == ["qr", "phone", "finish"]
    assert rx.on and rx.in_library == 6
    only_the_finish(pg)
    assert pg.locator(".ph-see").is_enabled() and pg.get_by_text("Sort into folders").count() == 0  # it happened by itself
    pg.wait_for_selector(".ph-year")
    assert pg.locator(".ph-year").all_inner_texts() == ["2025 6"] and "under 2025" in pg.inner_text(".ph-years")
    pg.wait_for_function("() => { const i = [...document.querySelectorAll('.ph-fan img')]; return i.length === 5 && i.every((x) => x.naturalWidth); }")
    assert "until you've made a second copy" in pg.inner_text(".ph-keep")
    assert "read back from the drive" in pg.inner_text(".ph-safe")
    shots(pg, "finish")
    pg.wait_for_function("() => document.querySelector('.ph-say').textContent === '6 photos and videos saved to your drive'")
    # polling leaves it alone: focus stays, nothing is rebuilt or read out again
    pg.evaluate("() => { window.changes = 0; new MutationObserver((m) => { changes += m.length; }).observe(document.querySelector('.ph-focus-view'), { childList: true, subtree: true, characterData: true }); }")
    pg.focus(".ph-year")
    ph.say("finished")
    pg.wait_for_timeout(3500)
    assert pg.evaluate("document.activeElement.className").endswith("ph-year") and pg.evaluate("changes") == 0
    # the phone picks more: progress again, then the total of this import
    rx.QUIET_ADD = 0.5
    ph.say("choosing")
    pg.wait_for_selector(".ph-phone[data-phase=choosing]")
    assert pg.locator(".ph-finale").count() == 0
    ph.say("sending", total=8, sent=6)
    ph.send(7, 8)
    ph.say("done", sent=8)
    pg.wait_for_selector(".ph-done-title:text('8 photos and videos saved to your drive')", timeout=20000)
    pg.wait_for_selector(".ph-year:has-text('8')")
    pg.click(".ph-see")
    pg.wait_for_function("() => document.querySelectorAll('.cell').length === 8")
    pg.wait_for_selector(".chip:has-text('Just imported')")
    pg.go_back()
    open_import(pg)
    pg.wait_for_selector(".ph-qr")
    assert not pg.errors, pg.errors


def test_before_you_clear_your_phone(wifi):
    pg, ph, rx = wifi
    rx.QUIET_ADD = 0.5
    ph.say("sending", total=2)
    ph.send(61, 62)
    ph.say("done", sent=2)
    pg.click(".ph-clear", timeout=20000)
    pg.wait_for_selector(".modal.clear-phone")
    steps = pg.locator(".clear-phone .clear-steps li").all_inner_texts()
    assert len(steps) == 5
    for said, words in zip(steps, ("Do they look right?", "Make a second copy on another drive", "never deletes them for you", "on your other devices too", "Recently Deleted")):
        assert words in said
    assert "Live Photos arrive as still photos" in pg.inner_text(".clear-phone")
    shots(pg, "clear")
    pg.click(".clear-phone button:has-text('Close')")
    assert pg.locator(".ph-finale").is_visible()
    pg.click(".ph-clear")
    pg.click(".clear-phone button:has-text('Make a second copy')")
    pg.wait_for_selector(".clone-intro")
    assert not pg.locator(".modal").count()
    assert not pg.errors, pg.errors


def test_import_more_stays_on_the_code(wifi):
    pg, ph, rx = wifi
    rx.QUIET_ADD = 0.5
    ph.say("sending", total=2)
    ph.send(11, 12)
    ph.say("done", sent=2)
    pg.wait_for_selector(".ph-finale", timeout=20000)
    pg.click(".ph-more")
    pg.wait_for_selector(".ph-qr")
    pg.wait_for_timeout(3500)
    assert pg.locator(".ph-qr").is_visible() and pg.locator(".ph-finale").count() == 0
    assert pg.locator(".ph-finish").inner_text() == "Finish" and pg.locator(".ph-recv").inner_text() == ""
    pg.click("#tabs button[data-tab=photos]")
    open_import(pg)
    pg.wait_for_selector(".ph-qr")
    ph.say("finished")  # only tidying up on the phone: nothing new
    pg.wait_for_timeout(2500)
    assert pg.locator(".ph-qr").is_visible() and pg.locator(".ph-finale").count() == 0
    # a picker that fails is still said
    ph.say("picker_failed")
    pg.wait_for_selector(".ph-phone.ph-warn")
    # new photos: only those are counted
    ph.say("sending", total=3, sent=2)
    ph.send(13)
    ph.say("done", sent=3)
    pg.wait_for_selector(".ph-finale", timeout=20000)
    assert title(pg) == "1 photo or video saved to your drive"
    assert not pg.errors, pg.errors


def test_nothing_new_and_a_late_look(wifi):
    pg, ph, rx = wifi
    ph.say("choosing")
    pg.click("#tabs button[data-tab=photos]")
    ph.say("done", total=40, have=40)
    rx.phones["s1"]["at"] -= 500  # the family comes back much later
    rx.phones["s1"]["since"] -= 500
    open_import(pg)
    pg.wait_for_selector(".ph-finale")
    assert title(pg) == "Everything you picked is already in your library"
    assert pg.locator(".ph-see").count() == 0 and pg.locator(".ph-year").count() == 0
    only_the_finish(pg)
    shots(pg, "nothing-new")


def test_not_done_while_a_phone_still_has_photos(wifi, tmp_path):
    pg, ph, rx = wifi
    rx.QUIET_ADD = 0.5
    two = Phone(rx, tmp_path, "s2")
    two.say("sending", total=10, sent=4)
    ph.say("sending", total=2)
    ph.send(21, 22)
    ph.say("done", sent=2)
    pg.wait_for_function("() => document.querySelector('.ph-phone[data-phase=sending]')")
    # that phone goes to sleep: still not done, however long it takes
    rx.phones["s2"]["at"] -= 60
    pg.wait_for_selector(".ph-phone.stale")
    for _ in range(40):
        if rx.in_library == 2:
            break
        pg.wait_for_timeout(250)
    pg.wait_for_timeout(2000)
    assert pg.locator(".ph-finale").count() == 0
    # Cancel: what came in stays, and it says what is missing
    pg.click(".ph-cancel")
    pg.wait_for_selector(".ph-finale.partly")
    assert title(pg) == "Stopped: 2 photos and videos saved to your drive"
    assert "6 were not sent yet" in pg.locator(".ph-done-line").inner_text()
    assert pg.locator(".ph-clear").count() == 0  # not all here: no word about clearing
    assert "only on your phone" in pg.inner_text(".ph-not-here")
    only_the_finish(pg)
    pg.wait_for_selector(".ph-see:enabled", timeout=20000)
    shots(pg, "stopped")
    pg.click(".ph-more")
    pg.wait_for_selector(".ph-qr")
    assert not pg.errors, pg.errors


def test_reopened_phone_page_replaces_the_old_one(wifi, tmp_path):
    pg, ph, rx = wifi
    rx.QUIET_ADD = 0.5
    ph.say("sending", total=3)
    ph.send(31)
    ph.say("sending", sent=1)
    rx.phones["s1"]["at"] -= 60
    again = Phone(rx, tmp_path, "s2")
    again.say("sending", total=3, have=1)
    again.send(32, 33)
    again.say("done", sent=2)
    pg.wait_for_selector(".ph-finale", timeout=20000)
    assert title(pg) == "3 photos and videos saved to your drive"
    assert pg.locator(".ph-done-line").count() == 0  # the one resent isn't called "already there"


def test_failed_files_are_folded_away(wifi):
    pg, ph, rx = wifi
    rx.QUIET_ADD = 0.5
    ph.say("sending", total=4)
    ph.send(41, 42)
    rx.errors += [{"name": "IMG_41.JPG", "error": "Busy, tried again."}, {"name": "IMG_43.JPG", "error": "The drive is <full>."},
                  {"name": "IMG_43.JPG", "error": "The drive is <full>."}]
    ph.say("done", sent=2, failed=1, have=1)
    pg.wait_for_selector(".ph-finale.partly", timeout=20000)
    assert title(pg) == "2 photos and videos saved to your drive"
    assert pg.locator(".ph-done-line").inner_text() == "1 was already in your library"
    assert pg.locator(".ph-errors summary").inner_text() == "1 file didn't copy"
    assert pg.locator(".ph-clear").count() == 0
    assert not pg.locator(".ph-errors ul").is_visible()
    shots(pg, "failed")
    pg.click(".ph-errors summary")
    assert pg.locator(".ph-errors li").all_inner_texts() == ["IMG_43.JPG: The drive is <full>."]
    assert not pg.errors, pg.errors


def test_finish_button_and_videos_only(wifi):
    pg, ph, rx = wifi
    ph.send(51, ext="MOV")
    pg.wait_for_selector(".ph-recv :text('1 saved to your drive')")
    pg.focus(".ph-finish")
    pg.keyboard.press("Enter")
    pg.wait_for_selector(".ph-finale")
    assert title(pg) == "1 photo or video saved to your drive"
    only_the_finish(pg)
    assert pg.evaluate("document.activeElement.className") == "ph-done-title"
    pg.wait_for_selector(".ph-see:enabled", timeout=20000)
    assert not pg.locator(".ph-finale .ph-adding").is_visible()
    pg.click(".ph-see")  # the Photos tab leaves videos out, so ask for them
    pg.wait_for_selector(".cell")
    open_import(pg)  # seen: the page starts fresh
    pg.wait_for_selector(".ph-qr")
    assert not pg.errors, pg.errors


def test_card_finish_and_import_more(page):  # noqa: F811
    open_tool(page, "phones")
    page.wait_for_selector(".ph-qr")
    page.click(".ph-found button")
    page.wait_for_selector(".ph-go", timeout=15000)
    page.click(".ph-go")
    page.wait_for_selector(".ph-finale", timeout=30000)
    assert title(page) == "4 photos and videos saved to your drive"
    assert page.locator(".ph-keep, .ph-clear").count() == 0  # a card isn't a phone
    only_the_finish(page)
    assert page.locator(".ph-flow li.done").count() == 4  # every step ticked
    page.wait_for_function("() => { const i = [...document.querySelectorAll('.ph-fan img')]; return i.length > 1 && i.every((x) => x.naturalWidth); }")
    shots(page, "card")
    page.click("#tabs button[data-tab=photos]")
    open_import(page)
    page.wait_for_selector(".ph-finale")  # not acted on yet: still there
    page.click(".ph-more")  # nothing is left on the card: back to the start, with its line still there
    page.wait_for_selector(".ph-qr")
    assert page.locator(".ph-finale").count() == 0
    page.click(".ph-found button")
    page.wait_for_selector(".ph-allin", timeout=15000)
    page.click(".ph-back")
    page.wait_for_selector(".ph-qr")
    assert not page.errors, page.errors


def test_it_counts_what_is_saved_and_never_calls_a_deleted_photo_here(wifi):
    pg, ph, rx = wifi
    rx.QUIET_ADD = 0.5
    ph.say("sending", total=7, have=3, removed=2, bytes_total=600)
    ph.send(31, 32)
    ph.say("sending", total=7, have=3, removed=2, sent=2, bytes_total=600, bytes_sent=300, batch_total=4, batch_done=2)
    pg.wait_for_selector(".ph-saved:text('2 saved to your drive so far')", timeout=5000)
    assert "1 already here" in pg.inner_text(".ph-numbers")
    ph.send(33, 34)
    ph.say("done", total=7, have=3, removed=2, sent=4)
    pg.wait_for_selector(".ph-finale", timeout=20000)
    assert title(pg) == "4 photos and videos saved to your drive"
    assert pg.inner_text(".ph-done-line") == "1 was already in your library"
    assert "2 were left out: they aren't in your library any more" in pg.inner_text(".ph-left-out")
    shots(pg, "left-out")
    assert not pg.errors, pg.errors


def test_the_finish_screen_says_what_took_the_time(wifi, monkeypatch):  # noqa: F811
    from familyphotos import importclock

    pg, ph, rx = wifi
    importclock.keep({"id": "t1", "at": 1, "files": 2, "bytes": 90_000_000, "at_once": 2, "secs": 95.0, "best": 3e6, "pauses": 0,
                      "share": {"wait": 70.0, "readback": 25.0}})
    rx.timed = "t1"
    ph.say("sending", total=2, bytes_total=100)
    ph.send(1, 2)
    ph.say("finished", total=2, sent=2, bytes_total=100, bytes_sent=100)
    line = pg.locator(".ph-times summary")
    line.wait_for()
    assert line.inner_text() == "Saved in 2 minutes. Most of that was photos coming in over the Wi-Fi."
    line.click()
    rows = pg.locator(".ph-times").inner_text()
    assert "Reading each one back to check it" in rows and "1 min 10 s" in rows and "74%" in rows
    importclock.later("t1", sorting=12)  # known later: it shows up, and what was opened stays open
    pg.wait_for_function("() => document.querySelector('.ph-times[open]') && document.querySelector('.ph-times').innerText.includes('Sorting them')")
    shots(pg, "times")

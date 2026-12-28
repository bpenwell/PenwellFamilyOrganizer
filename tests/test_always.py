"""Import › "Import new photos automatically" (always.py): on while the app is open, off until somebody turns it on."""
import os
import time

import pytest

from familyphotos import always, licensing, phones
from familyphotos import server as srv_mod

from .test_app import env  # noqa: F401
from .test_immich import Phone
from .test_localsend import _photos, _until
from .test_phones import setup  # noqa: F401


@pytest.fixture()
def lib(setup, monkeypatch):  # noqa: F811
    lib, _ = setup
    monkeypatch.setenv("FAMILYPHOTOS_LAN_IP", "127.0.0.1")
    monkeypatch.setattr(srv_mod.STATE, "lib", lib)
    monkeypatch.setattr(srv_mod.STATE, "wifi", None)
    monkeypatch.setattr(srv_mod.STATE, "closing", False)
    yield lib
    if srv_mod.STATE.wifi:
        srv_mod.STATE.wifi.stop("closed", wait=False)
        _until(lambda: not srv_mod.STATE.wifi.adding)


def _on(lib):
    got = srv_mod.phones_post("/api/phones/always", {})
    assert got == {"on": True, "listening": True, "trouble": ""}
    return srv_mod.STATE.wifi


def test_nothing_listens_until_it_is_turned_on(lib):
    srv_mod._always_look()
    assert srv_mod.STATE.wifi is None and srv_mod.always_status(lib) == {"on": False, "listening": False, "trouble": ""}
    rx = _on(lib)
    assert rx.always and rx.immich and rx.ctl.status()["label"] == "Ready for photos from your phone" and not rx.ctl.note
    assert srv_mod.phones_post("/api/phones/always/off", {})["on"] is False and not rx.always
    assert "/api/phones/always/off" in licensing.FREE_POSTS and "/api/phones/always" not in licensing.FREE_POSTS


def test_it_does_not_end_by_itself_and_only_immich_is_answered(lib, tmp_path, monkeypatch):
    rx = _on(lib)
    phone = Phone(rx)
    assert phone.sign_in()[0] == 201
    long_ago = time.time() - 5 * 3600
    rx.last_phone = rx.last_pc = rx.last_upload = long_ago
    time.sleep(2.5)  # it looks every two seconds
    assert rx.on and rx.resting()
    assert phone.send(_photos(tmp_path, 1)[0])[0] == 201 and rx.added == 1
    rx.pc_poll()
    assert not rx.resting()  # the import page is open: LocalSend finds this computer too
    srv_mod.phones_post("/api/phones/always/off", {})
    rx.phone_seen = rx.last_pc = rx.last_upload = long_ago
    rx.phones.clear()
    rx.unscanned = 0
    _until(lambda: not rx.on, 15)  # an import like any other again


def test_it_starts_again_after_finish_but_not_after_cancel(lib, monkeypatch):
    rx = _on(lib)
    srv_mod.phones_post("/api/phones/wifi/stop", {"finish": True})
    srv_mod._always_look()
    assert not srv_mod.STATE.wifi.on  # the finish screen is still being read
    rx.stopped_at -= always.AFTER + 1
    srv_mod._always_look()
    again = srv_mod.STATE.wifi
    assert again is not rx and again.on and again.always and again.immich and again.last_pc == 0
    srv_mod.phones_post("/api/phones/wifi/stop", {"cancel": True})
    assert not always.on(lib)
    rx = _on(lib)
    rx.ctl.cancel()  # Stop in Activity
    _until(lambda: not rx.on, 10)
    srv_mod._always_look()
    assert not always.on(lib) and srv_mod.STATE.wifi is rx


def test_another_network_another_drive_no_key(lib, monkeypatch):
    rx = _on(lib)
    monkeypatch.setattr(rx, "ip", "10.0.0.9")  # the address this computer had before
    srv_mod._always_look()
    assert not rx.on and srv_mod.STATE.wifi.on and srv_mod.STATE.wifi.ip == "127.0.0.1"
    now = srv_mod.STATE.wifi
    info = dict(lib.info)
    monkeypatch.setattr(lib, "info", {**info, "id": "somebody-elses"})
    assert not always.on(lib)
    monkeypatch.setattr(lib, "info", info)
    monkeypatch.setattr(licensing, "unlocked_for", lambda lib: False)
    srv_mod._always_look()
    assert not now.always


def test_without_a_network_it_says_so_and_tries_again(lib, monkeypatch):
    here = phones.lan_ips
    monkeypatch.setattr(phones, "lan_ips", lambda: [])
    got = srv_mod.phones_post("/api/phones/always", {})
    assert got["on"] and not got["listening"] and "Wi-Fi" in got["trouble"]
    monkeypatch.setattr(phones, "lan_ips", here)
    srv_mod._always_look()
    assert srv_mod.always_status(lib)["listening"]


def test_a_photo_deleted_while_it_listens_does_not_come_back(lib, tmp_path):
    """What the library knew when the first photo came is asked again: this stays on for days."""
    from familyphotos import lineage

    rx = _on(lib)
    phone = Phone(rx)
    phone.sign_in()
    assert phone.send(_photos(tmp_path, 1)[0])[0] == 201
    pid, path, qh = lib.conn().execute("SELECT id, path, quick_hash FROM photos WHERE path='Pictures/Maine/IMG_1001.jpg'").fetchone()
    copy = str(tmp_path / "IMG_7777.JPG")
    with open(lib.abs_path(path), "rb") as f, open(copy, "wb") as out:
        out.write(f.read())
    lineage.record(lib, pid, "deleted", None)
    with lib.conn() as c:
        c.execute("DELETE FROM photos WHERE quick_hash=?", (qh,))
    os.remove(lib.abs_path(path))
    rx.saved_at -= 61
    assert phone.send(copy)[0] == 400 and rx.removed == 1 and rx.added == 1


def test_a_stop_counts_from_the_moment_it_is_pressed(lib, monkeypatch):
    """The look every few seconds can come between Stop and the import writing down that it was stopped."""
    monkeypatch.setattr(phones.WifiReceiver, "_watch", lambda self: None)  # it never gets to that
    rx = _on(lib)
    rx.ctl.cancel()
    assert not rx.on and rx.stopped_reason == ""
    srv_mod._always_look()
    assert not always.on(lib) and srv_mod.STATE.wifi is rx
    rx.stop("stopped", wait=False)


def test_an_update_waits_for_a_phone_that_sends_but_not_for_one_that_may(lib, tmp_path, monkeypatch):
    monkeypatch.setattr(srv_mod, "SAVES_QUIET", 0)
    monkeypatch.setattr(srv_mod, "LAST_CHANGE", [-1e9])
    rx = _on(lib)
    assert srv_mod.must_finish() is None
    phone = Phone(rx)
    phone.sign_in()
    assert phone.send(_photos(tmp_path, 1)[0])[0] == 201
    assert srv_mod.must_finish()
    monkeypatch.setattr(rx, "PHONE_STALE", 0)  # nothing more came for a while
    assert srv_mod.must_finish() is None and rx.on


def test_a_phone_that_left_in_the_middle_is_not_in_the_bottom_bar_all_day(lib):
    rx = _on(lib)
    rx.phone_state({"session": "immich-1", "phase": "finished", "open": False, "total": 3, "sent": 2, "cut": True}, "iPhone")
    rx._sync_job()
    assert rx.ctl.note == rx.GO_ON
    for p in rx.phones.values():
        p["at"] -= rx.OLD_NEWS + 1
    rx._sync_job()
    assert not rx.ctl.note and rx.ctl.label == "Ready for photos from your phone"


def test_the_computer_stays_awake_while_photos_come_in_but_not_while_it_waits(lib, tmp_path, monkeypatch):
    from familyphotos import jobs

    said = []
    monkeypatch.setattr(jobs.awake, "__enter__", lambda self: said.append("awake") or self)
    monkeypatch.setattr(jobs.awake, "__exit__", lambda self, *exc: said.append("may sleep"))
    rx = _on(lib)
    phone = Phone(rx)
    assert phone.sign_in()[0] == 201
    time.sleep(2.5)  # it looks every two seconds
    assert not said
    assert phone.send(_photos(tmp_path, 1)[0])[0] == 201
    _until(lambda: said == ["awake"], 10)
    rx.last_upload -= rx.AWAKE + 1
    _until(lambda: said == ["awake", "may sleep"], 10)
    rx.last_upload = time.time()
    _until(lambda: said[2:] == ["awake"], 10)
    rx.stop("closed", wait=False)
    _until(lambda: said[3:] == ["may sleep"], 10)

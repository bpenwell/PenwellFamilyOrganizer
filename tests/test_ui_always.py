"""The switch "Import new photos automatically" on the import page, and what shows while photos come in elsewhere in the app."""
from .test_app import env  # noqa: F401
from .test_immich import Phone
from .test_localsend import _photos
from .test_ui_phones import page  # noqa: F401
from .test_ui_phones_immich import _open
from .test_ui_phones_localsend import _shot


def test_the_switch_stays_on_when_the_drive_answers_slowly(page):  # noqa: F811
    """The page is drawn again after the tick: its new switch says so at once, not only when the next answer is here."""
    _open(page)
    page.wait_for_selector(".ph-always")
    page.evaluate("""() => { const real = window.fetch;
      window.fetch = async (u, o) => { const r = await real(u, o);
        if (String(u).endsWith('/api/phones/always') && (!o || !o.method || o.method === 'GET')) await new Promise((d) => setTimeout(d, 2500));
        return r; };
      document.querySelector('.ph-always').id = 'old'; }""")
    page.click("#old .ph-always-tick")
    page.wait_for_selector(".ph-always:not(#old)", state="attached")
    assert page.is_visible(".ph-always") and page.is_checked(".ph-always-tick")
    assert not page.errors, page.errors


def test_turn_it_on_leave_the_page_and_turn_it_off(page, tmp_path, monkeypatch):  # noqa: F811
    from familyphotos import always, immich
    from familyphotos import server as srv_mod

    _open(page)
    page.wait_for_selector(".ph-always")
    assert not page.is_checked(".ph-always-tick") and page.is_visible(".ph-card .ph-always")
    assert not page.is_visible(".ph-always-needs")
    page.check(".ph-always-tick")
    page.wait_for_selector(".ph-always.on")
    page.wait_for_selector(".ph-type-box", state="visible")  # what to type into Immich
    assert "Background App Refresh" in page.inner_text(".ph-always-needs")  # open right after the tick: the rest is up to the phone
    rx = srv_mod.STATE.wifi
    assert rx.always and always.on(srv_mod.STATE.lib)
    page.wait_for_timeout(1500)
    page.locator(".ph-always").scroll_into_view_if_needed()
    _shot(page, "always-on")

    page.click("header.top >> text=Photos")
    phone = Phone(rx)
    assert phone.sign_in()[0] == 201
    for f in _photos(tmp_path, 3):
        assert phone.send(f)[0] == 201
    page.wait_for_selector("#workbar.on:has-text('Importing from iPhone · 3 so far')", timeout=15000)
    page.wait_for_timeout(600)
    _shot(page, "always-bar")
    monkeypatch.setattr(immich.Immich, "QUIET", 0.5)
    page.wait_for_selector("text=3 photos saved to your drive", timeout=30000)
    page.wait_for_selector("#workbar:not(.on)", state="attached", timeout=30000)  # nothing to see while nothing comes in
    assert rx.on

    from .manage_boxes import open_import
    open_import(page)
    page.wait_for_selector(".ph-always-needs:not([open])")
    page.uncheck(".ph-always-tick")
    page.wait_for_selector(".ph-always:not(.on)")
    assert not rx.always and not always.on(srv_mod.STATE.lib)
    assert not page.errors, page.errors

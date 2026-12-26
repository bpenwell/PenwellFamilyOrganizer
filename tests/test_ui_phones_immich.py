"""LocalSend and Immich side by side on the import page."""
import time

from .test_app import env  # noqa: F401
from .test_immich import Phone
from .test_localsend import _photos
from .test_ui_phones import page  # noqa: F401
from .test_ui_phones_localsend import _open, _shot


def test_immich_can_be_picked_and_the_page_counts_up(page, tmp_path, monkeypatch):  # noqa: F811
    from familyphotos import immich, phones

    rx = _open(page)
    assert page.get_attribute(".ph-apps [data-app=localsend]", "aria-pressed") == "true" and not page.is_visible(".ph-type-box") and rx.immich is None
    page.click(".ph-apps [data-app=immich]")
    page.wait_for_selector(f".ph-type:has-text('{rx.ip}')")
    said = page.locator(".ph-type").all_inner_texts()
    assert said == [f"http://{rx.ip}:{rx.immich.port}", immich.EMAIL, rx.immich.password]
    assert not page.is_visible(".ph-qr") and "Enable Backup" in page.inner_text(".ph-how") and "Free Up Space" in page.inner_text(".ph-do")
    _shot(page, "pc-immich")

    phone = Phone(rx)
    assert phone.sign_in(said[2])[0] == 201
    page.wait_for_selector(".ph-connected:has-text('Choose your albums in Immich')")
    assert page.locator(".ph-how li.done").count() == 2
    page.click(".ph-apps [data-app=localsend]")  # there and back: the other way in is still there
    page.wait_for_selector(".ph-qr", state="visible")
    assert "LocalSend" in page.inner_text(".ph-how") and not page.is_visible(".ph-type-box")
    page.click(".ph-apps [data-app=immich]")

    monkeypatch.setattr(immich.Immich, "QUIET", 4)
    check = phones.check_saved
    monkeypatch.setattr(phones, "check_saved", lambda *a, **k: (time.sleep(0.7), check(*a, **k))[1])  # a slow drive
    for f in _photos(tmp_path, 3):
        assert phone.send(f)[0] == 201
    page.wait_for_selector(".ph-line:has-text('3 photos from iPhone so far')")
    assert page.inner_text(".ph-numbers") == "All new and saved to your drive"
    assert "Keep Immich open" in page.inner_text(".ph-stay") and "shows how many are left" in page.inner_text(".ph-stay")
    assert page.locator(".bar:visible").count() == 1 and not page.is_visible("#workbar.on")
    _shot(page, "pc-immich-sending")
    page.wait_for_selector(".ph-finale", timeout=20000)
    assert "3" in page.inner_text(".ph-done-title") and "Immich" in page.inner_text(".ph-next") and "LocalSend" not in page.inner_text(".ph-finale")
    page.click(".ph-times summary")
    said = page.inner_text(".ph-times")
    assert "saving and checking them on your photo drive" in said and "Reading each one back to check it" in said
    page.wait_for_selector(".ph-finale .ph-see:not([disabled])")
    _shot(page, "pc-immich-done")
    assert not page.errors, page.errors

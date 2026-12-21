"""Browser tests: favorite / low priority from the viewer and the picked-photos bar, and hiding a photo into
the passcode-locked vault, then finding it on Manage › Hidden photos and putting it back."""
import os

from .test_app import env  # noqa: F401
from .test_ui_manage import page  # noqa: F401

PASS = "blue canoe summer"


def _open(page, hash_):  # noqa: F811
    page.goto(page.url.split("#")[0] + hash_)


def test_priority_from_viewer_and_bar(page):  # noqa: F811
    _open(page, "#/photos?mode=gallery")
    page.wait_for_selector(".cell")
    page.locator('.cell img[alt="IMG_1001.jpg"]').click()
    page.wait_for_selector(".viewer .priority-pick")
    page.click(".viewer .priority-pick button:has-text('Favorite')")
    page.wait_for_selector(".viewer .priority-pick button.on:has-text('Favorite')")
    page.keyboard.press("Escape")
    page.wait_for_selector(".viewer", state="detached")
    # pick two photos and set them to low priority from the bar
    cells = page.locator(".cell")
    cells.nth(3).click(modifiers=["Control"])
    cells.nth(4).click(modifiers=["Control"])
    page.click(".actionbar button:has-text('Priority')")
    page.click(".modal button:has-text('Low priority')")
    page.wait_for_selector("#toast:has-text('set to low priority')")
    # the sidebar can show just the favorites, and a search shows the favorite first
    _open(page, "#/photos?q=maine")
    page.wait_for_selector(".cell")
    first = page.locator(".cell").first
    assert first.locator(".fav-badge").count() == 1
    page.wait_for_selector("#side .facet:has-text('Favorites')", state="attached")
    assert not page.errors


def test_hide_from_viewer_and_put_back(page, env):  # noqa: F811
    src = os.path.join(env, "Pictures", "Maine", "IMG_1001.jpg")
    _open(page, "#/photos?mode=gallery")
    page.wait_for_selector(".cell")
    page.locator('.cell img[alt="IMG_1001.jpg"]').click()
    page.wait_for_selector(".viewer button:has-text('Hide')")
    page.click(".viewer button:has-text('Hide')")
    # first time: set a passcode, then the recovery code has to be acknowledged
    page.wait_for_selector(".modal:has-text('Set a passcode')")
    pw = page.locator(".modal input[type=password]")
    pw.nth(0).fill("short")
    pw.nth(1).fill("short")
    page.click(".modal button:has-text('Set passcode')")
    page.wait_for_selector(".modal :text('Use at least 8 characters')")
    pw.nth(0).fill(PASS)
    pw.nth(1).fill(PASS)
    page.click(".modal button:has-text('Set passcode')")
    page.wait_for_selector(".recovery-code")
    assert page.locator(".modal button:has-text('Continue')").is_disabled()
    page.check(".modal label.check input")
    page.click(".modal button:has-text('Continue')")
    # the photo has an exact copy elsewhere on the drive: offered, ticked
    page.wait_for_selector(".modal:has-text('Hide 1 photo?')")
    assert page.locator(".modal label.check:has-text('other copy') input").is_checked()
    page.click(".modal button.primary:has-text('Hide 1 photo')")
    page.wait_for_selector("#toast:has-text('Hid 2 photos')")
    assert not os.path.exists(src)
    assert not os.path.exists(os.path.join(env, "Copies", "IMG_1001 copy.jpg"))
    page.wait_for_selector(".viewer", state="detached")

    # Manage › Hidden photos lists them while unlocked; Lock now hides them, the passcode opens them again
    _open(page, "#/vault")
    page.wait_for_selector(".vault-view .archive-tile")
    assert page.locator(".vault-view .archive-tile").count() == 2
    page.click(".vault-view button:has-text('Lock now')")
    page.wait_for_selector(".vault-locked")
    page.click(".vault-locked button:has-text('Unlock')")
    page.fill(".modal input[type=password]", "wrong passcode")
    page.click(".modal button:has-text('Unlock')")
    page.wait_for_selector(".modal :text(\"That passcode isn't right\")", timeout=15000)
    page.fill(".modal input[type=password]", PASS)
    page.click(".modal button:has-text('Unlock')")
    page.wait_for_selector(".vault-view .archive-tile")
    # open one big, then put both back
    page.locator(".vault-view .blur-img img").first.click()
    page.wait_for_selector(".vault-stage img")
    page.click(".modal.vault-viewer button:has-text('Close')")
    page.click(".vault-view button:has-text('Pick all')")
    page.click(".vault-view button:has-text('Put back 2')")
    page.wait_for_selector("#toast:has-text('Put back 2 photos')")
    assert os.path.exists(src)
    page.wait_for_selector(".vault-view :text('Nothing hidden yet')")
    assert not page.errors

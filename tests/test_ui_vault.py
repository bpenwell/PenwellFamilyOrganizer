"""Browser tests: favorite / low priority from the viewer and the picked-photos bar, and hiding a photo into
the passcode-locked vault, then finding it on Manage › Hidden photos and putting it back."""
import os
import threading

from familyphotos import vault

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
    assert page.locator(".viewer").count() == 1  # it moved on to the next photo
    page.keyboard.press("Escape")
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
    page.click(".vault-view button:has-text('Select all')")
    page.click(".vault-view button:has-text('Put back 2')")
    page.wait_for_selector("#toast:has-text('Put back 2 photos')")
    assert os.path.exists(src)
    page.wait_for_selector(".vault-view :text('Nothing hidden yet')")
    assert not page.errors


def _hide(page, names):  # noqa: F811
    """Set the passcode and hide these photos, the way the page asks for it."""
    page.evaluate("""async ([pass, names]) => {
        const { items } = await apiRaw('/api/photos?limit=500');
        const ids = names.map((n) => items.find((x) => x.path.endsWith(n)).id);
        await apiRaw('/api/vault/setup', { passcode: pass });
        await apiRaw('/api/vault/hide', { ids, confirm: true });
        for (;;) {
          const j = await apiRaw('/api/vault/job');
          if (j.state === 'done') return;
          if (!['working', 'waiting'].includes(j.state)) throw new Error(JSON.stringify(j));
          await new Promise((ok) => setTimeout(ok, 50));
        }
      }""", [PASS, names])


def test_filter_and_sort_hidden_photos(page):  # noqa: F811
    _hide(page, ["Maine/IMG_1001.jpg", "Lake Trip/DSC0001.jpg", "Lake Trip/DSC0003.jpg", "Soft/soft01.jpg"])
    names = lambda: page.locator(".vault-view .dup-name").all_inner_texts()  # noqa: E731

    # from the Photos tab: the line in Filters, and the one above the results of a search for "hidden"
    _open(page, "#/photos?q=hidden+photos")
    page.click("#hiddennote button:has-text('Open Hidden photos')")
    page.wait_for_selector(".vault-view .archive-tile")
    _open(page, "#/photos?mode=gallery")
    page.wait_for_selector(".cell")
    assert page.locator("#hiddennote").is_hidden()
    page.click("#filters-btn")
    page.click("#side .facet:has-text('Hidden photos')")
    page.wait_for_selector(".vault-view .archive-tile")
    assert len(names()) == 4

    sort = page.locator(".vault-filters select[aria-label=Sort]")
    sort.select_option("name")
    assert names() == ["DSC0001.jpg", "DSC0003.jpg", "IMG_1001.jpg", "soft01.jpg"]
    sort.select_option("hidden")
    assert page.locator(".vault-view .blur-foot:has-text('hidden ')").count() == 4

    # what is filtered out is unpicked, so Put back and Delete never touch a photo that isn't on the page
    page.click(".vault-view button:has-text('Select all')")
    page.wait_for_selector(".vault-view button:has-text('Put back 4')")
    page.locator(".vault-filters select[aria-label=Year]").select_option("2005")
    assert sorted(names()) == ["DSC0001.jpg", "DSC0003.jpg"]
    page.wait_for_selector(".vault-view button:has-text('Put back 2')")
    page.wait_for_selector(".vault-view :text('Showing 2 of 4 hidden photos')")
    page.click(".vault-view p button:has-text('Show them all')")
    assert len(names()) == 4

    page.locator(".vault-filters select[aria-label='Person or tag']").select_option("People/Alex")
    assert names() == ["IMG_1001.jpg"]
    page.locator(".vault-filters select[aria-label='Person or tag']").select_option("")
    page.fill(".vault-filters input", "lake dsc0003")
    page.wait_for_selector(".vault-view :text('Showing 1 of 4')")
    assert names() == ["DSC0003.jpg"]
    page.fill(".vault-filters input", "nothing like this")
    page.wait_for_selector(".vault-none")

    # Lock now forgets what was typed
    page.click(".vault-view button:has-text('Lock now')")
    page.wait_for_selector(".vault-locked")
    page.click(".vault-locked button:has-text('Unlock')")
    page.fill(".modal input[type=password]", PASS)
    page.click(".modal button:has-text('Unlock')")
    page.wait_for_selector(".vault-view .archive-tile")
    assert page.input_value(".vault-filters input") == "" and len(names()) == 4

    # putting back the only photo of a year takes that filter off again
    page.locator(".vault-filters select[aria-label='Person or tag']").select_option("People/Alex")
    page.click(".vault-view button:has-text('Select all')")
    page.click(".vault-view button:has-text('Put back 1')")
    page.wait_for_selector("#toast:has-text('Put back 1 photo')")
    page.wait_for_function("document.querySelectorAll('.vault-view .archive-tile').length === 3")
    assert not page.errors


def test_the_page_goes_on_while_photos_are_hidden(page, monkeypatch):  # noqa: F811
    from familyphotos.server import STATE

    go, real = threading.Event(), vault.hide_one

    def slow(*a, **kw):
        assert go.wait(60)
        return real(*a, **kw)
    monkeypatch.setattr(vault, "hide_one", slow)
    page.evaluate("(p) => apiRaw('/api/vault/setup', { passcode: p })", PASS)
    _open(page, "#/photos?mode=gallery")
    page.wait_for_selector(".cell")
    total = page.evaluate("S.total")

    def hide(names):
        for n in names:
            page.locator(f'.cell:has(img[alt="{n}"])').click(modifiers=["Control"])
        page.click(".actionbar button:has-text('Hide')")
        page.click(f".modal button.primary:has-text('Hide {len(names)} photo')")
        page.wait_for_selector(".modal", state="detached")  # nothing to wait for
        page.wait_for_function("(names) => names.every((n) => !document.querySelector(`.cell img[alt=\"${n}\"]`)) && document.querySelector('.cell')", arg=names)
    try:
        hide(["DSC0001.jpg", "DSC0002.jpg"])
        assert page.evaluate("S.total") == total - len(STATE.vault_job.going())  # a copy of one goes too
        page.wait_for_selector("#workbar:has-text('Hiding Photos')")
        hide(["DSC0003.jpg"])  # more, while the first ones are still going
        page.locator(".cell").first.click()  # and every other photo opens
        page.wait_for_selector(".viewer")
        page.keyboard.press("Escape")
        assert page.evaluate("GOING.size") == 4  # and a copy of one
    finally:
        go.set()
    n = len(STATE.vault_job.batches[0].items) + len(STATE.vault_job.batches[1].items)
    page.wait_for_selector(f"#toast:has-text('Hid {n} photos')")
    assert page.evaluate("GOING.size") == 0
    assert page.evaluate("api('/api/photos?' + photoQuery({ offset: 0, limit: 1 }))")["total"] == total - n
    assert not page.errors


def test_a_photo_that_stayed_comes_back(page, monkeypatch):  # noqa: F811
    def no(*a, **kw):
        raise vault.VaultError("The file isn't on the drive any more.")
    monkeypatch.setattr(vault, "hide_one", no)
    page.evaluate("(p) => apiRaw('/api/vault/setup', { passcode: p })", PASS)
    _open(page, "#/photos?mode=gallery")
    page.wait_for_selector(".cell")
    page.locator('.cell:has(img[alt="DSC0001.jpg"])').click(modifiers=["Control"])
    page.click(".actionbar button:has-text('Hide')")
    page.click(".modal button.primary:has-text('Hide 1 photo')")
    page.wait_for_selector("#toast:has-text('2 photos stayed where they were: The file isn')")
    page.wait_for_selector('.cell img[alt="DSC0001.jpg"]')
    assert not page.errors


def test_the_home_page_offers_what_wasnt_hidden_yet(page, env):  # noqa: F811
    from familyphotos import server as srv_mod

    page.evaluate("(p) => apiRaw('/api/vault/setup', { passcode: p })", PASS)
    lib = srv_mod.STATE.lib
    vault.ensure_schema(lib.conn())
    lib.conn().execute("INSERT INTO vault_todo SELECT id FROM photos WHERE filename IN ('DSC0001.jpg', 'DSC0002.jpg')")
    lib.conn().commit()
    _open(page, "#/photos")
    page.wait_for_selector(".unhidden-note:has-text(\"2 photos weren't hidden before the app closed.\")")
    page.click(".unhidden-note button:has-text('Hide them now')")
    page.wait_for_selector("#toast:has-text('Hid 2 photos')")
    assert page.locator(".unhidden-note").count() == 0
    assert not os.path.exists(os.path.join(env, "Pictures", "2005 Lake Trip", "DSC0001.jpg"))
    assert not page.errors


def test_hiding_holds_nobody_up_while_the_app_is_busy(page, env):  # noqa: F811
    from familyphotos import server as srv_mod

    lib = srv_mod.STATE.lib
    key, _ = vault.set_up(lib, PASS)
    vault.SESSION.put(lib, key)
    src = os.path.join(env, "Pictures", "Maine", "IMG_1001.jpg")
    asked = []

    def answer(route):  # the first time the drive is too busy to begin
        asked.append(route)
        if len(asked) > 1:
            route.continue_()

    page.route("**/api/vault/hide", answer)
    _open(page, "#/photos?mode=gallery")
    page.wait_for_selector(".cell")
    page.locator('.cell img[alt="IMG_1001.jpg"]').click()
    page.click(".viewer button:has-text('Hide')")
    page.click(".modal button.primary:has-text('Hide 1 photo')")
    # nothing has answered yet: the dialog is gone, the next photo is there and the app can be used
    page.wait_for_selector(".modal", state="detached")
    page.keyboard.press("Escape")
    page.wait_for_selector(".viewer", state="detached")
    page.wait_for_selector("#workbar.on:has-text('Hiding 2 photos')")
    assert page.locator('.cell img[alt="IMG_1001.jpg"]').count() == 0
    # it couldn't begin: the photo is back, and the bar offers to try again
    asked[0].fulfill(status=503, content_type="application/json", body='{"error": "Your library was busy.", "error_id": "E1"}')
    page.wait_for_selector("#workbar:has-text('Not saved: Hiding 2 photos')")
    page.wait_for_selector('.cell img[alt="IMG_1001.jpg"]')
    assert os.path.exists(src)
    page.click("#workbar .wb-retry")
    page.wait_for_selector("#toast:has-text('Hid 2 photos')")
    assert not os.path.exists(src)

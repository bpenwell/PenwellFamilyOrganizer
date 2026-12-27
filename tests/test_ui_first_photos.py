"""Browser tests: a new, empty drive (set it up, the phone first, three steps, scan), a damaged library put right from the drive list,
Help and Report a problem, and the note on a drive that was handed down. FIRST_SHOT_DIR keeps pictures of each."""
import os
import shutil

import pytest

from familyphotos import drives, licensing, snapshots
from familyphotos.catalog import Library

from .sample_drive import build
from .test_app import env, scan  # noqa: F401
from .test_manage import _start, _stop
from .test_snapshots import _hurt, _job
from .test_ui import playwright
from .manage_boxes import by_hand

SHOTS = os.environ.get("FIRST_SHOT_DIR")


@pytest.fixture()
def web(tmp_path, monkeypatch):
    from familyphotos import server as srv_mod

    monkeypatch.setenv("FAMILYPHOTOS_DATA", str(tmp_path / "appdata"))
    monkeypatch.setenv("FAMILYPHOTOS_NO_UPDATE_CHECK", "1")
    monkeypatch.setenv("SystemDrive", "Z:")
    snapshots.SUSPECT.clear()
    srv_mod.STATE.__init__()
    srv, url = _start(srv_mod)
    with playwright.sync_playwright() as p:
        try:
            exe = "/usr/bin/google-chrome"
            b = p.chromium.launch(executable_path=exe) if os.path.exists(exe) else p.chromium.launch()
        except Exception as e:
            if os.environ.get("FAMILYPHOTOS_REQUIRE_UI_TESTS"):
                raise
            pytest.skip(f"no browser: {e}")
        pg = b.new_page(viewport={"width": 1280, "height": 860})
        pg.errors = []
        pg.on("pageerror", lambda e: pg.errors.append(str(e)))
        yield srv_mod, url, pg
        b.close()
    srv_mod.close_library()
    _stop(srv_mod, srv)


def shot(pg, name):
    """Pictures in both looks and at phone size, and nothing is ever wider than the window."""
    size = pg.viewport_size
    for w, h, look in ((1280, 860, "light"), (1280, 860, "dark"), (390, 800, "light"), (390, 800, "dark")):
        pg.set_viewport_size({"width": w, "height": h})
        pg.evaluate("(t) => applyTheme(t)", look)
        pg.wait_for_timeout(100)
        assert pg.evaluate("document.documentElement.scrollWidth <= innerWidth"), (name, w)
        if SHOTS:
            pg.screenshot(path=f"{SHOTS}/{name}-{w}-{look}.png")
    pg.set_viewport_size(size)
    pg.evaluate("applyTheme('light')")


def test_a_new_drive_from_nothing_to_photos(web, tmp_path, monkeypatch):
    srv_mod, url, pg = web
    drive, other = tmp_path / "HANDDOWN", tmp_path / "Other"
    drive.mkdir()
    other.mkdir()
    made = build(str(tmp_path / "made"))
    monkeypatch.setenv("FAMILYPHOTOS_ROOTS", os.pathsep.join([str(other), str(drive)]))
    monkeypatch.setenv("FAMILYPHOTOS_EXE", str(drive / "HandDownDrive.exe"))
    opened = []
    monkeypatch.setattr(srv_mod, "open_drive_folder", lambda: opened.append(1) or {"ok": True})
    monkeypatch.setenv("KINSHELF_LICENCE_OVERRIDE", "off")  # without a key: the phone card stays and leads to the key
    monkeypatch.setenv("KINSHELF_LICENCE_PUBLIC_KEY", licensing.PUBLIC_KEY_HEX or "11" * 32)
    monkeypatch.setenv("KINSHELF_KEYS_REQUIRED", "0")  # keys aren't on sale yet
    monkeypatch.setenv("FAMILYPHOTOS_LAN_IP", "127.0.0.1")
    pg.add_init_script("window.toasts = []; new MutationObserver((ms) => ms.forEach((m) => m.addedNodes.forEach((n) => toasts.push(n.textContent || '')))).observe(document, { childList: true, subtree: true });")
    pg.goto(url)
    card = pg.wait_for_selector("#drives .drive >> nth=0")
    assert "The app runs from this drive" in card.inner_text() and "Family Photos" in card.inner_text()
    assert not pg.locator(".drive:has-text('Other')").is_visible()
    shot(pg, "new-drive")
    pg.click("text=Set up this drive")
    pg.wait_for_selector(".first-steps .first-step >> nth=2")
    assert pg.locator(".hero-title").inner_text() == "Family Photos"
    pg.wait_for_timeout(300)
    # the phone is the big card, above the three steps, and says it needs a key
    assert pg.locator(".first-photos > *").first.get_attribute("class") == "first-phone"
    assert pg.locator(".first-photos .primary").all_inner_texts() == ["Start with my phone"]
    assert pg.locator(".first-key").is_visible()
    shot(pg, "empty-home")
    pg.wait_for_timeout(1200)
    assert not pg.locator(".modal").count()  # nothing asks for a key over the first screen
    assert not [t for t in pg.evaluate("toasts") if "found here" in t]  # and no "nothing was found"
    pg.click("text=Start with my phone")
    pg.wait_for_selector(".modal.licence-needed")
    assert "bringing in photos from your phone" in pg.inner_text(".modal.licence-needed")
    pg.click(".modal.licence-needed button:has-text('Not now')")
    pg.click("text=Open the folder")
    pg.wait_for_timeout(300)
    assert opened == [1]
    pg.click("[data-tab=manage]")
    pg.wait_for_selector(".first-up .first-steps")
    pg.wait_for_load_state("networkidle")
    text = pg.inner_text("main.manage")
    assert "All caught up" not in text and "tidy:" not in text and "Your checklist" not in text
    shot(pg, "empty-manage")
    monkeypatch.setenv("KINSHELF_LICENCE_OVERRIDE", "on")
    pg.reload()
    pg.wait_for_selector(".first-phone")
    pg.wait_for_load_state("networkidle")
    assert not pg.locator(".first-key").is_visible()
    pg.click(".first-phone button")
    by_hand(pg)
    pg.click("#tabs button[data-tab=manage]")
    pg.wait_for_selector(".first-steps")
    shutil.copytree(made, drive, dirs_exist_ok=True)
    pg.click(".first-steps button:has-text('Refresh')")
    pg.wait_for_selector(".hero-box", timeout=60000)
    assert not pg.locator(".first-steps").count()
    pg.click("[data-tab=manage]")
    pg.wait_for_selector("text=Your checklist")
    assert not pg.errors


def _library(tmp_path, monkeypatch):
    root = build(str(tmp_path / "drive"))
    monkeypatch.setenv("FAMILYPHOTOS_ROOTS", root)
    d = drives.list_drives()[0]
    lib = Library.create(d["root"], os.path.join(d["root"], drives.LIB_DIR), "Penny's photos", d["volume_id"], "drive")
    scan(lib)
    return lib


def test_a_damaged_library_is_put_right(web, tmp_path, monkeypatch):
    srv_mod, url, pg = web
    lib = _library(tmp_path, monkeypatch)
    lib.set_person("Robin", None, "")
    monkeypatch.setattr(snapshots.time, "strftime", lambda f, *a: "catalog-20261218-151002.sqlite")
    assert snapshots.take(lib, _job())
    monkeypatch.undo()
    monkeypatch.setenv("FAMILYPHOTOS_ROOTS", str(tmp_path / "drive"))
    monkeypatch.setenv("FAMILYPHOTOS_DATA", str(tmp_path / "appdata"))
    monkeypatch.setenv("FAMILYPHOTOS_NO_UPDATE_CHECK", "1")
    lib.set_person("Kim", None, "")
    assert snapshots.take(lib, _job())
    _hurt(lib)
    pg.goto(url)
    pg.click(".drive button:text-is('Open')")
    pg.wait_for_selector(".damaged-dialog")
    assert "Your photos are fine." in pg.inner_text(".damaged-dialog")
    assert pg.locator(".damaged-copies input").count() == 2
    shot(pg, "damaged")
    pg.locator(".damaged-copies input").nth(1).check()
    assert "December 18" in pg.inner_text(".use-copy") or "Dec 18" in pg.inner_text(".use-copy")
    pg.click(".use-copy")
    pg.wait_for_selector(".hero-box", timeout=30000)
    names = {p["name"] for p in srv_mod.STATE.lib.people()}
    assert "Robin" in names and "Kim" not in names
    # found while it's open: a note on the home page leads to the same choices
    snapshots.SUSPECT.add(lib.lib_dir)
    pg.reload()
    pg.wait_for_selector(".bad-note")
    shot(pg, "damaged-note")
    pg.click(".bad-note button")
    pg.click(".damaged-dialog button:has-text('Open it anyway')")
    pg.wait_for_selector(".damaged-dialog", state="detached")
    # and scanning again works from the drive list
    pg.click(".hero-title")
    pg.evaluate("api('/api/close', {}).then(() => showPicker())")
    pg.click(".drive button:text-is('Open')")
    pg.click(".damaged-dialog button:text-is('Repair my library')")
    pg.wait_for_selector(".hero-box", timeout=60000)
    assert not pg.errors


def test_help_and_report_a_problem(web, tmp_path, monkeypatch):
    from familyphotos import diag

    srv_mod, url, pg = web
    _library(tmp_path, monkeypatch)
    pg.goto(url)
    pg.click("text=Need help?")
    pg.wait_for_selector(".help-dialog")
    assert pg.get_attribute(".help-dialog .email-us", "href").startswith(f"mailto:{diag.SUPPORT_EMAIL}?subject=")
    assert diag.SUPPORT_EMAIL in pg.inner_text(".help-dialog")
    assert pg.locator(".help-item summary").all_inner_texts()[:2] == ["Bring in photos from my phone", "Make room on my phone"]
    pg.click(".help-item summary >> nth=1")
    assert pg.locator(".help-item .clear-steps li").count() == 6 and not pg.locator(".help-item .clear-steps button").count()
    shot(pg, "help")
    pg.click(".help-dialog .actions button")
    pg.click(".drive button:text-is('Open')")
    pg.wait_for_selector(".hero-box")
    pg.evaluate("document.activeElement.blur()")  # not into the search box
    pg.keyboard.press("?")
    pg.click(".keys-help .open-help")
    pg.wait_for_selector(".help-dialog")
    assert not pg.locator(".keys-help").count()
    pg.keyboard.press("Escape")
    pg.evaluate("S.view = 'manage'; S.tool = 'diagnostics'; renderView()")
    pg.wait_for_selector(".manage-tool .email-us")
    assert "paste them into the email" in pg.inner_text(".manage-tool .panel")
    shot(pg, "report")
    assert not pg.errors


def test_a_handed_down_drive_says_so_once(web, tmp_path, monkeypatch):
    srv_mod, url, pg = web
    lib = _library(tmp_path, monkeypatch)
    lib.info["cloned_from"] = "someone"
    snapshots.paths.write_json(os.path.join(lib.lib_dir, "library.json"), lib.info)
    monkeypatch.setenv("KINSHELF_SITE_URL", "https://x.example")
    monkeypatch.setenv("KINSHELF_KEYS_REQUIRED", "1")
    assert licensing.shop_link()  # there is a website
    pg.goto(url)
    pg.click(".drive button:text-is('Open')")
    pg.wait_for_selector(".handed-note")
    assert pg.get_attribute(".handed-note a", "href") == "https://x.example/?ref=handed#how"
    shot(pg, "handed-down")
    pg.click(".handed-note button")
    assert not pg.locator(".handed-note").count()
    pg.reload()
    pg.wait_for_selector(".hero-box")
    pg.wait_for_timeout(500)
    assert not pg.locator(".handed-note").count() and not pg.errors


def test_a_pdf_still_shows_in_the_app(web, tmp_path, monkeypatch):
    srv_mod, url, pg = web
    lib = _library(tmp_path, monkeypatch)
    pdf = next((r[0] for r in lib.conn().execute("SELECT id FROM photos WHERE ext='.pdf'")), None)
    if pdf is None:
        pdf = lib.conn().execute("SELECT id FROM photos WHERE kind='document'").fetchone()[0]
    srv_mod.open_library(drives.list_drives()[0]["volume_id"])
    blocked = []
    pg.on("console", lambda m: blocked.append(m.text) if "frame" in m.text.lower() else None)
    pg.goto(url)
    pg.wait_for_selector(".hero-box")
    with pg.expect_response(f"**/media/{pdf}") as r:
        pg.evaluate("(id) => { const f = document.createElement('iframe'); f.src = '/media/' + id; document.body.append(f); }", pdf)
    pg.wait_for_timeout(300)
    assert r.value.status == 200 and not blocked

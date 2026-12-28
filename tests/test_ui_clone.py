"""Browser test for Copy drive: in the Share and back up box, the page, a copy."""
import os

from .manage_boxes import open_tool
from .test_ui_manage import env, page  # noqa: F401


def test_share_box_makes_a_copy(page, env, tmp_path, monkeypatch):  # noqa: F811
    gift = tmp_path / "gift"
    gift.mkdir()
    monkeypatch.setenv("FAMILYPHOTOS_ROOTS", os.pathsep.join([env, str(gift)]))
    page.wait_for_selector(".box-card[data-box=share]")
    assert page.evaluate("!STEPS.some((s) => s.key === 'clone')")  # never finished, so it isn't in the checklist
    page.screenshot(path=os.environ.get("CLONE_SHOT_DIR", str(tmp_path)) + "/manage.png", full_page=True)
    open_tool(page, "clone")
    page.wait_for_selector(".clone-drive")
    assert "Copy drive" in page.inner_text(".clone-intro h2")
    assert page.is_checked(".clone-drive input")
    assert "The drive you're on" in page.inner_text(".clone-from")
    assert os.path.basename(env) in page.inner_text(".clone-from") and os.path.basename(env) in page.inner_text(".drive-chip")
    page.screenshot(path=os.environ.get("CLONE_SHOT_DIR", str(tmp_path)) + "/clone.png", full_page=True)
    page.click("text=Make the copy…")
    page.click(".modal button.primary")
    page.wait_for_selector(".clone-done", timeout=30000)
    assert "copied and checked" in page.inner_text(".clone-checked")
    page.screenshot(path=os.environ.get("CLONE_SHOT_DIR", str(tmp_path)) + "/done.png", full_page=True)
    assert os.path.exists(gift / "_PhotoLibrary" / "library.json")
    assert not page.errors


def test_a_file_that_did_not_copy_is_said_plainly(page, env, tmp_path, monkeypatch):  # noqa: F811
    from familyphotos import clone

    gift = tmp_path / "gift"
    gift.mkdir()
    monkeypatch.setenv("FAMILYPHOTOS_ROOTS", os.pathsep.join([env, str(gift)]))
    real = clone.Cloner._matches
    monkeypatch.setattr(clone.Cloner, "_matches",
                        lambda self, src, rel, *a: not rel.lower().endswith(".jpg") and real(self, src, rel, *a))
    page.evaluate("openClone()")
    page.wait_for_selector(".clone-drive")
    page.click("text=Make the copy…")
    page.click(".modal button.primary")
    page.wait_for_selector(".clone-bad", timeout=30000)
    page.screenshot(path=os.environ.get("CLONE_SHOT_DIR", str(tmp_path)) + "/bad.png", full_page=True)
    text = page.inner_text(".clone-bad")
    assert "missing" in text
    assert "didn't copy correctly" in text and "another drive" in text
    assert not page.query_selector(".clone-done")
    assert not page.errors


def test_other_folders_are_offered_unticked_and_try_again_works(page, env, tmp_path, monkeypatch):  # noqa: F811
    from familyphotos import clone, drives

    gift = tmp_path / "gift"
    gift.mkdir()
    shots = os.environ.get("CLONE_SHOT_DIR", str(tmp_path))
    monkeypatch.setenv("FAMILYPHOTOS_ROOTS", os.pathsep.join([env, str(gift)]))
    for rel in ("Taxes/2024.pdf", "Old PC/a.jpg", "Pictures/Maine/edit.psd", "loose.zip"):
        os.makedirs(os.path.dirname(os.path.join(env, rel)), exist_ok=True)
        with open(os.path.join(env, rel), "wb") as f:
            f.write(b"x" * 300_000)
    monkeypatch.setattr(clone, "FAT_MAX", 299_999)
    real = drives.list_drives
    fs = {"fs": "FAT32"}
    monkeypatch.setattr(drives, "list_drives", lambda: [{**d, **(fs if d["root"] == str(gift) else {})} for d in real()])
    page.evaluate("openClone()")
    page.click(".clone-others summary", timeout=20000)
    texts = page.locator(".clone-others .clone-opt").all_inner_texts()
    assert texts.pop(0).startswith("All of it")
    assert [t.split(" ·")[0].strip() for t in texts] == [
        "Old PC", "Other files in Pictures", "Taxes", "Files at the top of the drive, in no folder"]
    assert "not in your library yet" in texts[0]
    assert not page.locator(".clone-others input:checked").count()
    before = page.inner_text(".clone-size")
    page.click(".clone-others .clone-opt:has-text('Taxes')")
    assert page.inner_text(".clone-size") != before
    assert "4 GB" in page.inner_text(".clone-fat")
    for scheme, width in (("light", 1280), ("dark", 1280), ("light", 390), ("dark", 390)):
        page.emulate_media(color_scheme=scheme)
        page.set_viewport_size({"width": width, "height": 844})
        page.screenshot(path=f"{shots}/others-{scheme}-{width}.png", full_page=True)
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.click("text=Make the copy…")
    assert "Taxes" in page.inner_text(".modal")
    page.screenshot(path=f"{shots}/confirm.png")
    page.click(".modal button.primary")
    page.wait_for_selector(".clone-bad", timeout=30000)
    assert "can't hold files over 4 GB" in page.inner_text(".clone-missing")
    page.screenshot(path=f"{shots}/missing-390.png", full_page=True)
    assert page.locator(".clone-others .clone-opt:has-text('Taxes') input").is_checked()
    fs.clear()  # the drive takes them now
    page.click(".clone-again")
    page.wait_for_selector(".clone-done", timeout=30000)
    assert (gift / "Taxes" / "2024.pdf").exists() and not (gift / "Old PC").exists()
    assert not page.errors


def test_the_copy_says_what_stays_and_greets_whoever_opens_it(page, env, tmp_path, monkeypatch):  # noqa: F811
    gift, full = tmp_path / "gift", tmp_path / "full"
    gift.mkdir()
    (full / "Dads photos").mkdir(parents=True)
    os.makedirs(os.path.join(env, "BMW"))
    with open(os.path.join(env, "BMW", "seats.zip"), "wb") as f:
        f.write(b"x" * 5000)
    shots = os.environ.get("CLONE_SHOT_DIR", str(tmp_path))
    monkeypatch.setenv("FAMILYPHOTOS_ROOTS", os.pathsep.join([env, str(full), str(gift)]))
    page.evaluate("openClone()")
    page.wait_for_selector(".clone-others", timeout=20000)
    assert "Dads photos" in page.inner_text(".clone-holds")
    picked = page.locator(".clone-drive:has(input:checked)").inner_text()
    assert "gift" in picked  # never the drive with files of its own
    page.click("text=Make the copy…")
    assert "BMW" in page.inner_text(".clone-stay")
    page.fill("#clone-name", "Dad's photos")
    page.fill("#clone-note", "Merry Christmas, Dad. It's all here.")
    page.screenshot(path=f"{shots}/confirm.png")
    page.click(".modal button.primary")
    page.wait_for_selector(".clone-done", timeout=30000)
    assert "BMW" in page.inner_text(".clone-stayed")
    page.screenshot(path=f"{shots}/finished.png", full_page=True)
    page.click(".clone-open")
    page.wait_for_selector(".home-hello", timeout=20000)
    text = page.inner_text(".home-hello")
    assert "Dad's photos" in page.inner_text("body") and "Merry Christmas, Dad" in text
    for scheme, width in (("light", 1280), ("dark", 390)):
        page.emulate_media(color_scheme=scheme)
        page.set_viewport_size({"width": width, "height": 844})
        page.screenshot(path=f"{shots}/hello-{scheme}-{width}.png")
    page.click(".home-hello button:has-text('Got it')")
    assert not page.query_selector(".home-hello")
    assert not page.errors


def test_finish_without_a_file_that_cant_be_read(page, env, tmp_path, monkeypatch):  # noqa: F811
    from familyphotos import clone

    gift = tmp_path / "gift"
    gift.mkdir()
    monkeypatch.setenv("FAMILYPHOTOS_ROOTS", os.pathsep.join([env, str(gift)]))
    real, bad = clone.Cloner._copy, []

    def copy(self, src, dst, done, rel, report=True):
        if rel.lower().endswith(".jpg") and not rel.startswith("_") and (not bad or bad[0] == rel):
            bad[:] = [rel]
            raise OSError(5, "Input/output error")
        return real(self, src, dst, done, rel, report)
    monkeypatch.setattr(clone.Cloner, "_copy", copy)
    page.evaluate("openClone()")
    page.click("text=Make the copy…", timeout=20000)
    page.click(".modal button.primary")
    page.wait_for_selector(".clone-without", timeout=30000)
    page.screenshot(path=os.environ.get("CLONE_SHOT_DIR", str(tmp_path)) + "/without.png", full_page=True)
    page.click(".clone-without")
    page.wait_for_selector(".clone-done", timeout=10000)
    assert "Finished without 1 file" in page.inner_text(".clone-done")


def test_a_copy_made_earlier_is_brought_up_to_date(page, env, tmp_path, monkeypatch):  # noqa: F811
    from familyphotos import server

    from .test_clone_update import _made, _photo, scan

    gift = tmp_path / "gift"
    gift.mkdir()
    shots = os.environ.get("CLONE_SHOT_DIR", str(tmp_path))
    monkeypatch.setenv("FAMILYPHOTOS_ROOTS", os.pathsep.join([env, str(gift)]))
    lib = server.STATE.lib
    _made(lib, str(gift)).close()
    _photo(env, "Pictures/2024 Picnic/IMG_1.jpg", "green")
    _photo(env, "Pictures/2024 Picnic/IMG_2.jpg", "red")
    scan(lib)
    page.evaluate("openClone()")
    page.wait_for_selector(".clone-news .clone-size b")
    assert "2 new photos" in page.inner_text(".clone-news")
    assert "January 1, 2020" in page.inner_text(".clone-drive")
    for scheme, width in (("light", 1280), ("dark", 390)):
        page.emulate_media(color_scheme=scheme)
        page.set_viewport_size({"width": width, "height": 844})
        page.wait_for_timeout(300)
        page.screenshot(path=f"{shots}/update-{scheme}-{width}.png", full_page=True)
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.click("text=Update the copy…")
    page.screenshot(path=f"{shots}/update-confirm.png")
    page.click(".modal button.primary")
    page.wait_for_selector(".clone-done", timeout=30000)
    assert "up to date" in page.inner_text(".clone-done") and "2 files added" in page.inner_text(".clone-done")
    page.wait_for_selector(".clone-news:has-text('No new photos')")
    page.screenshot(path=f"{shots}/update-done.png", full_page=True)
    assert (gift / "Pictures" / "2024 Picnic" / "IMG_1.jpg").exists()
    assert not page.errors


def test_the_button_never_waits_and_the_copy_goes_into_a_folder(page, env, tmp_path, monkeypatch):  # noqa: F811
    """A big, busy drive takes many minutes to measure: the copy can be started all the same."""
    from familyphotos import clone, drives, licensing

    gift = tmp_path / "Backup Plus"
    (gift / "119APPLE").mkdir(parents=True)
    (gift / "Taxes").mkdir()
    shots = os.environ.get("CLONE_SHOT_DIR", str(tmp_path))
    monkeypatch.setenv("FAMILYPHOTOS_ROOTS", os.pathsep.join([env, str(gift)]))
    monkeypatch.setattr(licensing, "shop_link", lambda anchor="": "https://example.com/#drives")
    monkeypatch.setattr(clone.Survey, "_run", lambda self: None)  # never done
    real, said = drives._posix_drives, {str(gift): {"letter": "F:", "label": "Backup Plus"}}  # as Windows calls them
    monkeypatch.setattr(drives, "_posix_drives", lambda: [{**d, **said.get(d["root"], {})} for d in real()])
    page.evaluate("Object.assign(S.drive, {letter: 'G:', label: 'Family Drive'}); showLibrary()")
    assert page.inner_text(".drive-chip").split() == ["Family", "Drive", "(G:)"]
    page.evaluate("openClone()")
    page.wait_for_selector(".clone-drive")
    assert "Family Drive (G:)" in page.inner_text(".clone-from")
    assert page.evaluate("CLONE.info.estimate.measuring")
    assert "119APPLE" in page.inner_text(".clone-holds")
    assert page.is_disabled("text=Make the copy…")  # no drive with files of its own is picked for them
    page.check(".clone-drive input")
    assert page.is_enabled("text=Make the copy…")
    assert page.input_value("#clone-into") == "new"
    page.select_option("#clone-into", "old:Taxes")
    assert not page.query_selector("#clone-folder")
    page.select_option("#clone-into", "new")
    page.fill("#clone-folder", "From Mom")
    for scheme, width in (("light", 1280), ("dark", 1280), ("dark", 390)):
        page.emulate_media(color_scheme=scheme)
        page.set_viewport_size({"width": width, "height": 844})
        page.wait_for_timeout(300)
        page.screenshot(path=f"{shots}/folder-{scheme}-{width}.png", full_page=True)
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.click("text=Make the copy…")
    assert "From Mom" in page.inner_text(".modal")
    page.screenshot(path=f"{shots}/folder-confirm.png")
    page.click(".modal button.primary")
    page.wait_for_selector(".clone-done", timeout=30000)
    assert "From Mom" in page.inner_text(".clone-done")
    assert (gift / "From Mom" / "_PhotoLibrary" / "library.json").exists()
    page.screenshot(path=f"{shots}/folder-done.png", full_page=True)
    assert "From Mom" in page.inner_text(".clone-drive:has(input:checked)")  # that copy, not the drive around it
    page.click(".clone-open")
    page.wait_for_function("S.drive && S.drive.in_folder === 'From Mom'")
    assert not page.errors


def test_only_the_ticked_labels_go(page, env, tmp_path, monkeypatch):  # noqa: F811
    from familyphotos import ownfolders
    from familyphotos.server import STATE

    gift = tmp_path / "gift"
    gift.mkdir()
    monkeypatch.setenv("FAMILYPHOTOS_ROOTS", os.pathsep.join([env, str(gift)]))
    ownfolders.set_label(STATE.lib, "Pictures/2005 Lake Trip", "Property")
    open_tool(page, "clone")
    page.wait_for_selector(".clone-labels")
    family, house = page.locator(".clone-labels .clone-opt:has-text('Family') input"), page.locator(".clone-labels .clone-opt:has-text('Property') input")
    assert family.is_checked() and not house.is_checked()  # only the family's photos, until somebody says more
    assert "Property stays on this drive" in page.inner_text(".clone-labels-stay")
    family.click()
    assert page.is_disabled("text=Make the copy…")
    page.click(".clone-labels .clone-opt:has-text('Family')")
    page.click("text=Make the copy…")
    assert "Not on the copy: Property" in page.inner_text(".modal .clone-apart")
    page.click(".modal button.primary")
    page.wait_for_selector(".clone-done", timeout=30000)
    assert "Property" in page.inner_text(".clone-done .clone-apart")
    assert not (gift / "Pictures" / "2005 Lake Trip").exists() and (gift / "Pictures").exists()
    # the copy that's there now: the same ticks, for what's new
    page.wait_for_selector(".clone-news .clone-labels")
    assert page.locator(".clone-labels .clone-opt:has-text('Property') input").is_checked() is False
    page.wait_for_function("() => !CLONE.info.estimate.measuring")  # that redraws the page once
    page.click(".clone-labels .clone-opt:has-text('Property')")
    page.wait_for_selector(".clone-news .clone-size:has-text('new photos ·')")
    page.click("text=Update the copy…")
    page.click(".modal button.primary")
    page.wait_for_selector(".clone-done:has-text('up to date')", timeout=30000)
    assert (gift / "Pictures" / "2005 Lake Trip").exists()
    assert not page.errors


def test_pets_and_what_was_said_can_stay_behind(page, env, tmp_path, monkeypatch):  # noqa: F811
    from familyphotos.server import STATE

    from .test_leave_out import _leaks, _tell

    gift = tmp_path / "gift"
    gift.mkdir()
    shots = os.environ.get("CLONE_SHOT_DIR", str(tmp_path))
    monkeypatch.setenv("FAMILYPHOTOS_ROOTS", os.pathsep.join([env, str(gift)]))
    _tell(STATE.lib)
    open_tool(page, "clone")
    page.wait_for_selector(".clone-keep")
    page.wait_for_function("() => !CLONE.info.estimate.measuring")
    assert page.is_checked("#clone-k-speech") and page.is_checked("#clone-k-pets")  # as before, unless somebody says no
    page.click("#clone-k-speech")
    page.click("#clone-k-pets")
    page.mouse.move(0, 0)
    page.locator(".clone-what").screenshot(path=f"{shots}/keep-ticks.png")
    page.click("text=Make the copy…")
    assert "Not on the copy: your pets and what was said in your videos." in page.inner_text(".modal .clone-kept")
    page.wait_for_timeout(300)
    page.locator(".modal").screenshot(path=f"{shots}/keep-confirm.png")
    page.click(".modal button.primary")
    page.wait_for_selector(".clone-done .clone-kept", timeout=30000)
    assert _leaks(str(gift)) == set()
    # the copy that's there now remembers it, for what's new
    page.wait_for_selector(".clone-news .clone-keep")
    assert not page.is_checked("#clone-k-speech") and not page.is_checked("#clone-k-pets")
    page.set_viewport_size({"width": 390, "height": 844})
    page.wait_for_timeout(300)
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.screenshot(path=f"{shots}/keep-update-390.png", full_page=True)
    assert not page.errors

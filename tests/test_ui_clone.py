"""Browser test for the last Manage step, Hand down a copy: the step under the checklist, the page, a copy."""
import os

from .test_ui_manage import env, page  # noqa: F401


def test_last_step_makes_a_copy(page, env, tmp_path, monkeypatch):  # noqa: F811
    gift = tmp_path / "gift"
    gift.mkdir()
    monkeypatch.setenv("FAMILYPHOTOS_ROOTS", os.pathsep.join([env, str(gift)]))
    step = page.wait_for_selector(".steps .step.final[data-tool=clone]")
    assert "Last step" in step.inner_text()
    page.screenshot(path=os.environ.get("CLONE_SHOT_DIR", str(tmp_path)) + "/manage.png", full_page=True)
    page.wait_for_timeout(500)  # the hub draws again once the counts are in
    page.click(".steps .step.final[data-tool=clone]")
    page.wait_for_selector(".clone-drive")
    assert "Hand down a copy" in page.inner_text(".clone-intro h2")
    assert page.is_checked(".clone-drive input")
    page.screenshot(path=os.environ.get("CLONE_SHOT_DIR", str(tmp_path)) + "/clone.png", full_page=True)
    page.click("text=Make the copy…")
    page.click(".modal button.primary")
    page.wait_for_selector(".clone-done", timeout=30000)
    assert "compared with this drive" in page.inner_text(".clone-checked")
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
                        lambda self, src, rel, known: not rel.lower().endswith(".jpg") and real(self, src, rel, known))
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
    page.wait_for_selector(".clone-others", timeout=20000)
    texts = page.locator(".clone-others .clone-opt").all_inner_texts()
    assert [t.split(" ·")[0].strip() for t in texts] == [
        "Old PC", "Other files in Pictures", "Taxes", "Files at the top of the drive, in no folder"]
    assert "not scanned yet" in texts[0]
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
    page.wait_for_selector(".clone-news b")
    assert "2 new photos and videos" in page.inner_text(".clone-news")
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

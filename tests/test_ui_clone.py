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
    page.screenshot(path=os.environ.get("CLONE_SHOT_DIR", str(tmp_path)) + "/done.png", full_page=True)
    assert os.path.exists(gift / "_PhotoLibrary" / "library.json")
    assert not page.errors

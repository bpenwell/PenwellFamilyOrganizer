"""Browser test for Duplicates › Damaged files: what is wrong is said, and nothing goes without a yes."""
import os

import pytest

from .manage_boxes import open_tool
from .test_app import env  # noqa: F401  (fixture)
from .test_broken import WRONG, damaged  # noqa: F401  (fixture)
from .test_ui_manage import page as manage_page  # noqa: F401  (fixture)


@pytest.fixture()
def page(damaged, request):  # noqa: F811
    pg = request.getfixturevalue("manage_page")
    open_tool(pg, "dupes")
    pg.click(".tier:has-text('Damaged files')")
    pg.wait_for_selector(".damaged-files .blur-tile")
    return pg


def test_damaged_files_have_a_list_of_their_own(page, env):  # noqa: F811
    n = len(WRONG)
    tiles = page.locator(".damaged-files .blur-tile")
    assert tiles.count() == n and page.locator(".dup").count() == 0
    first = tiles.filter(has_text="MOV1.mp4").first
    assert "The file is empty" in first.inner_text() and "A video with the same name works." in first.inner_text()
    if os.environ.get("SHOT"):
        page.screenshot(path=os.environ["SHOT"], full_page=True)
    first.locator("button:has-text('Open it')").click()
    page.wait_for_selector(".viewer")
    page.keyboard.press("Escape")
    first.locator("input.pick").check()
    page.click("button:has-text('Leave them alone')")
    page.wait_for_function(f"document.querySelectorAll('.damaged-files .blur-tile').length === {n - 1}")
    page.click(".damaged-files button.link:has-text('Show them')")
    page.wait_for_function("document.querySelectorAll('.damaged-files .blur-tile').length === 1")
    page.click("button:has-text('Back to the list')")
    page.wait_for_function(f"document.querySelectorAll('.damaged-files .blur-tile').length === {n - 1}")
    page.click(f"button:has-text('Move all {n - 1} to the Archive')")
    assert os.path.isfile(os.path.join(env, "Old videos", "MOV2.mov"))  # asked first
    page.click(f".modal button.primary:has-text('Remove {n - 1} files')")
    page.wait_for_function("document.querySelectorAll('.damaged-files .blur-tile').length === 0")
    page.wait_for_selector("#toast:has-text('Archived')")
    assert os.path.isfile(os.path.join(env, "_PhotoLibrary", "Archive", "Old videos", "MOV2.mov")) and os.path.isfile(os.path.join(env, "Old videos", "MOV1.mp4"))
    page.click(".tier:has-text('Exact')")
    page.wait_for_selector(".dup")
    assert not page.errors

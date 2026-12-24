"""Browser test for Manage › Folders you have twice."""
import os
import shutil

from .test_app import env  # noqa: F401
from .test_ui_organize import page  # noqa: F401


def test_compare_two_folders_and_archive_the_copies(page):  # noqa: F811
    from familyphotos.server import STATE

    root = STATE.lib.drive_root
    src = os.path.join(root, "Pictures", "2005 Lake Trip")
    twin = os.path.join(root, "Old PC", "2005 Lake Trip")
    shutil.copytree(src, twin)
    with open(os.path.join(twin, "notes.txt"), "w") as f:
        f.write("only here")
    n = len([x for x in os.listdir(src) if x.lower().endswith(".jpg")])
    page.evaluate("api('/api/scan', {})")
    page.wait_for_function("async () => ['done','idle'].includes((await api('/api/scan')).state)")
    page.click(".tool-card[data-tool=samefolders]")
    pair = page.locator(".same-pair", has_text="Old PC")
    pair.locator("button", has_text="Compare").click()
    page.wait_for_selector(".same-two")
    side = page.locator(".same-side", has_text="Old PC")
    side.locator("summary", has_text="only in this one").click()
    assert side.locator("li").inner_text() == "notes.txt"
    side.locator("button", has_text="Take the copies out").click()
    page.wait_for_selector("text=1 other file stays where it is")
    page.locator(".modal button.primary").click()
    for _ in range(100):  # the state may still say "done" for a job of an earlier test, so look at the folder itself
        if os.listdir(twin) == ["notes.txt"]:
            break
        page.wait_for_timeout(100)
    assert os.listdir(twin) == ["notes.txt"] and len([x for x in os.listdir(src) if x.lower().endswith(".jpg")]) == n
    assert not page.errors

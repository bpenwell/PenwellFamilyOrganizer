"""Browser test for Manage › Check a second copy: pick the drive, the lists, copying missing files over, a passed check."""
import os
import shutil

import pytest

from familyphotos import copycheck, drives

from .manage_boxes import open_tool
from .test_app import env  # noqa: F401  (fixture)
from .test_ui_organize import page  # noqa: F401  (fixture)


@pytest.fixture()
def copy(page, tmp_path, monkeypatch):  # noqa: F811
    from familyphotos import server

    root = server.STATE.lib.drive_root
    other = str(tmp_path / "Backup")
    shutil.copytree(root, other, ignore=shutil.ignore_patterns(drives.LIB_DIR))
    monkeypatch.setenv("FAMILYPHOTOS_ROOTS", os.pathsep.join([root, other]))
    files = [os.path.join(d, f) for d, _, fs in sorted(os.walk(other)) for f in sorted(fs) if f.endswith(".jpg")]
    read = [open(f, "rb").read() for f in files]
    gone = next(f for f, data in zip(files, read) if read.count(data) == 1)  # one the drive has only once
    os.remove(gone)
    return gone


def test_check_fill_and_pass(page, copy, monkeypatch):  # noqa: F811
    monkeypatch.setattr(copycheck, "ASK", True)
    page.goto(page.url.split("#")[0] + "#/manage")
    open_tool(page, "secondcheck")
    page.wait_for_selector(".sc-drive .ok")
    assert "looks like a copy" in page.inner_text(".sc-drive")
    page.click(".sc-where button")
    page.wait_for_selector(".sc-tree input[type=radio] >> nth=1")
    page.click(".sc-go")
    page.wait_for_selector(".sc-problems")
    assert "1 file isn't on the copy" in page.inner_text(".sc-problems")
    page.wait_for_selector(".sc-list[data-kind=missing] li")
    assert os.path.basename(copy) in page.inner_text(".sc-list[data-kind=missing]")
    page.click(".sc-fill")
    page.click(".modal .actions button.primary")
    page.wait_for_selector(".sc-passed")
    assert os.path.isfile(copy) and "has everything" in page.inner_text(".sc-passed")
    page.goto(page.url.split("#")[0] + "#/manage")
    page.reload()
    page.wait_for_selector(".copy-state")
    assert "are also on Backup, checked" in page.inner_text(".copy-state")
    assert not page.errors

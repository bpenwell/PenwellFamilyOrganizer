"""Browser test for Manage › Check copy: pick the drive, the lists, copying missing files over, a passed check."""
import os
import shutil
import threading
import time

import pytest

from familyphotos import copycheck, drives, jobs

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
    page.click(".box-card[data-box=share]")
    page.wait_for_selector(".box-row[data-tool=secondcheck]:has-text('Everything is on Backup')")
    assert not page.errors


SHOTS = os.environ.get("KINSHELF_SHOTS")


def shot(page, name):  # noqa: F811
    if SHOTS:
        page.screenshot(path=os.path.join(SHOTS, f"{name}.png"))


def test_listing_shows_in_the_bottom_bar_and_stop_goes_back(page, copy, monkeypatch):  # noqa: F811
    from familyphotos import safety, secondcheck, server

    real, go = safety.walk, threading.Event()

    def slow(root, leave, step=None):
        for n, row in enumerate(real(root, leave, step)):
            while n >= 5 and not go.is_set():  # a drive with very many files
                if step:
                    step()
                time.sleep(0.05)
            time.sleep(0.1)
            yield row
    monkeypatch.setattr(secondcheck.safety, "walk", slow)
    info = server.second_copy_info

    def late():  # a busy drive: the page's own questions must not take over the bottom bar
        time.sleep(0.6)
        return info()
    monkeypatch.setattr(server, "second_copy_info", late)
    page.goto(page.url.split("#")[0] + "#/manage")
    open_tool(page, "secondcheck")
    page.click(".sc-go")
    page.wait_for_selector(".sc-progress .bar.moving")
    page.wait_for_function("() => /so far/.test(document.querySelector('.sc-progress').innerText)")
    page.wait_for_function("() => /Checking Second Copy · Listing the files on .*so far/.test(document.querySelector('#workbar.on .wb-text').innerText)")
    assert page.is_visible("#workbar .wb-more")
    page.evaluate("""() => { window.seen = []; const bar = document.getElementById('workbar');
      new MutationObserver(() => window.seen.push([bar.classList.contains('on'), bar.querySelector('.wb-text').textContent]))
        .observe(bar, { attributes: true, childList: true, subtree: true }); }""")
    page.wait_for_timeout(2500)
    assert page.evaluate("() => window.seen.filter(([on, words]) => !on || /Getting this page/.test(words))") == []
    box = page.locator("#workbar").bounding_box()
    assert box["y"] + box["height"] <= page.viewport_size["height"]
    shot(page, "check-listing")
    page.click("#workbar .wb-more")
    page.wait_for_selector(".modal .job")
    assert "Listing the files on" in page.inner_text(".modal .job:has-text('Checking Second Copy')")
    shot(page, "check-details")
    page.click(".modal .actions button")
    page.click(".sc-progress button:has-text('Stop')")
    page.wait_for_selector(".box-row[data-tool=secondcheck]")
    assert not page.locator(".sc-progress").count()
    assert "Checking" not in page.inner_text(".box-row[data-tool=secondcheck]")
    page.wait_for_selector("#toast.on:has-text('The check is stopped')")
    shot(page, "check-stopped")
    go.set()
    page.wait_for_function("() => !document.querySelector('#workbar.on')", timeout=15000)
    assert not page.errors


def test_a_waiting_task_says_what_it_waits_for(page):  # noqa: F811
    faces = jobs.register(jobs.Job("faces", "Finding Family and Friends", unit="photos"))
    faces.progress(1000, 1000)
    faces.note = "Almost done: putting the ones that look alike together"
    going = [True]
    best = jobs.register(jobs.Job("bestshot", "Selecting the Best Shots", busy=lambda: going[0] and faces.label))
    best.progress(1, 1000)
    t = threading.Thread(target=best.checkpoint, daemon=True)
    t.start()
    try:
        page.evaluate("() => openJobs()")
        row = page.locator(".modal .job:has-text('best shot')")
        row.get_by_text("Waiting for: Finding Family and Friends").wait_for()
        assert "putting the ones that look alike together" in page.inner_text(".modal .tasks")
        shot(page, "waiting-for-faces")
        going[0] = False
        page.wait_for_function("() => ![...document.querySelectorAll('.modal .job')].some((x) => /Waiting/.test(x.innerText))")
    finally:
        going[0] = False
        t.join(5)
        for j in (faces, best):
            j.finish("done")
            jobs.forget(j.key)

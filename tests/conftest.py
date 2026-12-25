"""The app's tests organize photos, which needs a product key once a release carries the public key
(licensing.PUBLIC_KEY_HEX). Unlock them from source, so filling that in on launch day doesn't fail the build.
Tests about keys (test_licensing.py) take this off again and set their own."""
from .leftovers import nothing_left_running, pytest_addoption, pytest_collection_modifyitems  # noqa: F401
import os
import time

os.environ.setdefault("KINSHELF_LICENCE_OVERRIDE", "on")

import pytest  # noqa: E402


@pytest.fixture(autouse=True)
def _faces_wait(monkeypatch):
    """The app looks for faces by itself after a first scan. Where the face models are there (the build), that would run
    behind every test: only the tests about it turn it on."""
    from familyphotos import server

    monkeypatch.setattr(server, "FACES_BY_ITSELF", False)


@pytest.fixture(autouse=True)
def _no_question_about_a_copy(monkeypatch):
    """Sorting, saving dates and deleting ask about a second copy first. Only the tests about that (test_copycheck.py) are asked."""
    from familyphotos import copycheck

    monkeypatch.setattr(copycheck, "ASK", False)


@pytest.fixture(autouse=True)
def _nothing_left_running():
    """An import goes on adding its photos in the background. Left over from one test, its scan would take the place of the
    scan the next test starts (only one runs at a time), so it's stopped the way closing the app stops it."""
    from familyphotos import server

    yield
    state = server.STATE
    server.AfterPhotos.now = None
    if not server._SETTLE.locked():
        return
    was, state.closing = state.closing, True
    until = time.time() + 60
    while server._SETTLE.locked() and time.time() < until:
        for scan in (state.scan, state.phone_scan):
            if scan:
                scan.cancel()
        time.sleep(0.05)
    state.closing = was


@pytest.fixture(autouse=True)
def _checklist_open(monkeypatch):
    """Manage's checklist starts folded. Tests that click its steps want it open; one that is about the folding
    sets window.name to "folded" and reloads the page."""
    try:
        from playwright.sync_api import Browser
    except ImportError:
        return
    real = Browser.new_page

    def new_page(self, *a, **k):
        pg = real(self, *a, **k)
        # (a page made with set_content has no localStorage, and only asking for it is an error there)
        pg.add_init_script("""try {
            if (window.name !== 'folded' && localStorage.getItem('fp.stepsOpen') === null) localStorage.setItem('fp.stepsOpen', 'true');
        } catch (e) { /* no storage */ }""")
        return pg
    monkeypatch.setattr(Browser, "new_page", new_page)

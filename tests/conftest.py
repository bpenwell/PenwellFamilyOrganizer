"""The app's tests organize photos, which needs a product key once a release carries the public key
(licensing.PUBLIC_KEY_HEX). Unlock them from source, so filling that in on launch day doesn't fail the build.
Tests about keys (test_licensing.py) take this off again and set their own."""
from .leftovers import nothing_left_running, pytest_addoption, pytest_collection_modifyitems, pytest_configure  # noqa: F401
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
def _nothing_counted_ahead(monkeypatch):
    """The numbers for Progress are counted ahead behind the pages (ready.py). Only the tests about that turn it on."""
    from familyphotos import ready

    monkeypatch.setattr(ready, "BY_ITSELF", False)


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

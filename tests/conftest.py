"""The app's tests organize photos, which needs a product key once a release carries the public key
(licensing.PUBLIC_KEY_HEX). Unlock them from source, so filling that in on launch day doesn't fail the build.
Tests about keys (test_licensing.py) take this off again and set their own."""
from .leftovers import nothing_left_running, pytest_addoption, pytest_collection_modifyitems  # noqa: F401
import os

os.environ.setdefault("KINSHELF_LICENCE_OVERRIDE", "on")

import pytest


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
        pg.add_init_script("""if (window.name !== 'folded' && localStorage.getItem('fp.stepsOpen') === null)
            localStorage.setItem('fp.stepsOpen', 'true');""")
        return pg
    monkeypatch.setattr(Browser, "new_page", new_page)

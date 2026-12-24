"""The app's tests organize photos, which needs a product key once a release carries the public key
(licensing.PUBLIC_KEY_HEX). Unlock them from source, so filling that in on launch day doesn't fail the build.
Tests about keys (test_licensing.py) take this off again and set their own."""
import os

os.environ.setdefault("KINSHELF_LICENCE_OVERRIDE", "on")

import pytest  # noqa: E402


@pytest.fixture(autouse=True)
def _faces_wait(monkeypatch):
    """The app looks for faces by itself after a first scan. Where the face models are there (the build), that would run
    behind every test: only the tests about it turn it on."""
    from familyphotos import server

    monkeypatch.setattr(server, "FACES_BY_ITSELF", False)

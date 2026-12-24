"""The app's tests organize photos, which needs a product key once a release carries the public key
(licensing.PUBLIC_KEY_HEX). Unlock them from source, so filling that in on launch day doesn't fail the build.
Tests about keys (test_licensing.py) take this off again and set their own."""
from .leftovers import nothing_left_running, pytest_addoption, pytest_collection_modifyitems  # noqa: F401
import os

os.environ.setdefault("KINSHELF_LICENCE_OVERRIDE", "on")

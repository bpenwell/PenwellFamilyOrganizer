"""tools/get_face_models.py: one broken download doesn't end a build, a lasting one does."""
import pytest

from tools import get_face_models as tool


def test_a_broken_download_is_tried_again(monkeypatch):
    calls = []

    def download(dest, models=None):
        calls.append(dest)
        if len(calls) < 3:
            raise RuntimeError("broken")

    monkeypatch.setattr(tool.faces, "download_models", download)
    tool.fetch("x", wait=0)
    assert len(calls) == 3
    calls.clear()
    with pytest.raises(RuntimeError):
        tool.fetch("x", tries=2, wait=0)
    assert len(calls) == 2

"""changes/*.md become the next version at release time, so pull requests never touch the version number."""
import importlib.util
import warnings
from pathlib import Path

import pytest

from familyphotos import changelog

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("next_release", ROOT / "tools" / "next_release.py")
nr = importlib.util.module_from_spec(spec)
spec.loader.exec_module(nr)


def note(level, name):
    return f"{level}\n\n{name} is better. It was slow before.\n\n- {name} detail.\n"


@pytest.fixture
def repo(tmp_path):
    (tmp_path / "changes").mkdir()
    (tmp_path / "changes" / "README.md").write_text("how to", encoding="utf-8")
    (tmp_path / "familyphotos").mkdir()
    (tmp_path / "familyphotos" / "__init__.py").write_text('"""App."""\n__version__ = "2.13.3"\nX = 1\n', encoding="utf-8")
    (tmp_path / "CHANGELOG.md").write_text(
        "# What's new\n\nIntro.\n\n## 2.13.3 — 2026-12-21\n\nOld one. Really.\n\n- Old detail.\n\n"
        "## 2.13.2 — 2026-12-20\n\nOlder one. Really.\n\n- Older detail.\n", encoding="utf-8")
    return tmp_path


def sections(repo):
    return changelog.parse((repo / "CHANGELOG.md").read_text(encoding="utf-8"))


def test_waiting_notes_in_this_repo_are_ready_to_release():
    for p in nr.waiting(ROOT):
        for tip in nr.too_much(nr.read_note(p)[1]):   # advice only: wording never fails a pull request
            warnings.warn(f"changes/{p.name}: {tip} (changes/README.md)", stacklevel=1)


def test_no_notes_changes_nothing(repo):
    before = (repo / "CHANGELOG.md").read_bytes()
    assert nr.release(repo, "2.13.3", "2026-12-22") is None
    assert (repo / "CHANGELOG.md").read_bytes() == before


def test_notes_from_several_pull_requests_become_one_version(repo):
    (repo / "changes" / "a.md").write_text(note("patch", "Zoom"), encoding="utf-8")
    (repo / "changes" / "b.md").write_text(note("minor", "Import"), encoding="utf-8")
    assert nr.release(repo, "2.13.3", "2026-12-22") == "2.14.0"
    assert '\n__version__ = "2.14.0"\nX = 1\n' in (repo / "familyphotos" / "__init__.py").read_text(encoding="utf-8")
    new, *old = sections(repo)
    assert (new["version"], new["date"]) == ("2.14.0", "2026-12-22")
    assert new["summary"] == "Import is better. It was slow before."   # the bigger change comes first
    assert new["details"].startswith("- Import detail.")
    assert "Zoom is better." in new["details"] and "- Zoom detail." in new["details"]
    assert [s["version"] for s in old] == ["2.13.3", "2.13.2"]
    assert [p.name for p in (repo / "changes").iterdir()] == ["README.md"]
    assert nr.release(repo, "2.14.0", "2026-12-22") is None


@pytest.mark.parametrize("level, version", [("patch", "2.13.3"), ("minor", "2.14.0")])
def test_notes_join_a_version_that_never_got_published(repo, level, version):
    (repo / "changes" / "fix.md").write_text(note(level, "Fix"), encoding="utf-8")
    assert nr.release(repo, "2.13.2", "2026-12-22") == version
    new, *old = sections(repo)
    assert new["version"] == version and new["summary"] == "Old one. Really."
    assert "- Fix detail." in new["details"]
    assert [s["version"] for s in old] == ["2.13.2"]


@pytest.mark.parametrize("text", [
    "One. Two.\n\n- x\n",                        # no level
    "patch\n",                                   # nothing to read
    "patch\n\n- x\n",                            # no opening sentence
    "patch\n\n## 2.14.0 — 2026-12-22\n\nOne. Two.\n\n- x\n",
])
def test_a_note_that_would_break_the_release_is_refused(repo, text):
    p = repo / "changes" / "bad.md"
    p.write_text(text, encoding="utf-8")
    with pytest.raises(ValueError, match="bad.md"):
        nr.read_note(p)


@pytest.mark.parametrize("text", [
    "Fixed: the Activity window could stay empty while the app was busy.",
    "You can now name your pets.\n\n- Open People, then Pets.\n- Your photos are never\n  uploaded.",
])
def test_a_short_note_is_fine(text):
    assert nr.too_much(text) == []


@pytest.mark.parametrize("text, says", [
    ("One. Two. Three.", "one short sentence"),
    ("word " * 26 + "end.", "one short sentence"),
    ("You can do it.\n\n- a\n- b\n- c\n- d", "not 4"),
    ("You can do it.\n\n- " + "word " * 26, "shorten this point"),
    ("You can do it.\n\nMore to read.", "only one list"),
    ("You can do it.\n\n- a\n\nAnother thing.\n\n- b", "only one list"),
    ("The catalog is faster.", "'catalog'"),
])
def test_a_long_or_technical_note_gets_a_tip(text, says):
    assert says in " ".join(nr.too_much(text))


def test_a_long_note_never_stops_a_release(repo):
    """The style is advice, so a longer note still goes out."""
    (repo / "changes" / "old.md").write_text("patch\n\nOne. Two. Three. Four.\n\n- a\n- b\n- c\n- d\n", encoding="utf-8")
    assert nr.release(repo, "2.13.3", "2026-12-22") == "2.13.4"


def test_a_note_can_be_one_sentence(repo):
    (repo / "changes" / "a.md").write_text("patch\n\nFixed: the window could stay empty.\n", encoding="utf-8")
    assert nr.release(repo, "2.13.3", "2026-12-22") == "2.13.4"
    new = sections(repo)[0]
    assert new["summary"] == "Fixed: the window could stay empty." and new["details"] == ""

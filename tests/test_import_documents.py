"""Documents on another drive: they stay there unless somebody ticks "Include documents", and then go into a folder of their own."""
import os
import threading

import pytest

from familyphotos import documents, phones
from familyphotos import server as srv_mod
from familyphotos.scanner import ScanJob

from .test_app import env  # noqa: F401  (fixture)
from .test_app import call
from .test_filing import _photo, _state, _until
from .test_import_drive import _listing, _look, other  # noqa: F401  (fixture and helpers)
from .test_phones import _files, _get, base, setup  # noqa: F401  (fixtures and helpers)

BIG = b"%PDF" + b"s" * 70000


def _put(root, rel, data):
    p = os.path.join(root, *rel.split("/"))
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "wb") as f:
        f.write(data)


@pytest.fixture
def papers(other):  # noqa: F811
    url, lib, root, vid = other
    _put(root, "Pictures/Fargo trip/a.pdf", b"%PDF the hotel")  # beside a.jpg, with its name
    _put(root, "Pictures/Fargo trip/plan.docx", b"PK plan")
    _put(root, "Papers/form.pdf", BIG + b"one" + BIG)
    _put(root, "Papers/copy/form.pdf", BIG + b"two" + BIG)  # another version: the same size, start and end
    _put(root, "Papers/same again.pdf", BIG + b"one" + BIG)
    _put(root, "Papers/README.txt", b"a program's")
    _put(root, "Papers/~$plan.docx", b"a lock file")
    _put(root, "Papers/empty.docx", b"")
    _put(root, "Game/setup.exe", b"MZ")
    _put(root, "Game/credits.txt", b"who made it")
    return other


def _import(url, src, **body):
    st, raw, _ = call(url, "/api/phones/import", {"source": src, **body})
    assert st == 200, raw
    _until(lambda: _state().phone_import_at and not _state().phone_import.running())
    return _get(url, "/api/phones/job")


def _docs(lib):
    return _files(lib.drive_root, phones.DOC_DEST)


def test_documents_stay_behind_unless_asked_for(papers):
    url, lib, root, vid = papers
    src, p = _look(url, vid, [""])
    assert p["documents"] == 5 and p["doc_bytes"] > 400000
    assert p["new"] == p["photos"] + p["videos"] and not [s for s in p["sample"] if s["kind"] == "document"]
    st = _import(url, src)
    assert st["added"] and st["docs_added"] == 0
    assert not os.path.exists(os.path.join(lib.drive_root, phones.DOC_DEST)) and not _photo(lib, "plan.docx")


def test_documents_come_into_their_own_folder(papers):
    url, lib, root, vid = papers
    before = _listing(root)
    src, p = _look(url, vid, [""])
    st = _import(url, src, documents=True)
    assert _listing(root) == before
    assert st["docs_added"] == 4 and not st["errors"]  # one of the five is the same file twice
    got = _docs(lib)
    assert len(got) == 4 and {f.split("/", 1)[1] for f in got if "form" not in f and "same" not in f} == {
        "Pictures/Fargo trip/a.pdf", "Pictures/Fargo trip/plan.docx"}
    texts = set()
    for f in got:
        with open(os.path.join(lib.drive_root, phones.DOC_DEST, *f.split("/")), "rb") as fh:
            texts.add(fh.read())
    assert BIG + b"one" + BIG in texts and BIG + b"two" + BIG in texts
    # the photos beside them are sorted as ever, and the documents are in the tab
    assert {"2014/June/a.jpg", "2015/June/b.jpg"} <= _files(lib.drive_root, "Photos")
    assert documents.find(lib, {"folder": [st["docs_folder"]]})["total"] == 4
    # a second time there's nothing new
    src, p = _look(url, vid, [""])
    assert (p["new"], p["documents"]) == (0, 0)


def test_a_document_deleted_here_does_not_come_back(papers):
    url, lib, root, vid = papers
    src, _ = _look(url, vid, ["Pictures"])
    _import(url, src, documents=True)
    pid = _photo(lib, "plan.docx")["id"]
    st, raw, _ = call(url, "/api/delete", {"sets": [{"ids": [pid], "keep_id": None}], "confirm": True, "last_ok": True, "action": "delete"})
    assert st == 200, raw
    _until(lambda: not _photo(lib, "plan.docx"))
    src, p = _look(url, vid, ["Pictures"])
    assert p["documents"] == 0


def test_only_documents_in_the_folders(papers):
    url, lib, root, vid = papers
    src, p = _look(url, vid, ["Papers"])
    assert p["new"] == p["already"] == 0 and p["documents"] == 3
    assert call(url, "/api/phones/import", {"source": src})[0] == 409  # not ticked: nothing to bring
    assert _import(url, src, documents=True)["docs_added"] == 2


def test_a_scan_later_keeps_them_in_the_library(papers):
    url, lib, root, vid = papers
    src, _ = _look(url, vid, ["Papers"])
    _import(url, src, documents=True)
    srv_mod.labels.tidy(lib)
    job = ScanJob(lib)
    job.skip = srv_mod.labels.left_out(lib)
    job.start()._thread.join(60)
    assert documents.find(lib, {"q": ["form"]})["total"] >= 1


def test_closed_before_they_were_read(papers):
    url, lib, root, vid = papers
    src, _ = _look(url, vid, ["Papers"])
    lst = _state().phone_listers[src]
    imp = phones.Importer(lib, lst.source, lst.docs, phones.DRIVE_DEST, "Old", settle=None)
    imp.start()
    imp.thread.join(30)
    assert imp.result["docs_added"] == 2 and not _photo(lib, "form.pdf")
    assert phones.unlisted_documents(lib)
    srv_mod._finish_imports(_state().lib)
    _until(lambda: documents.find(lib, {"q": ["form"]})["total"] >= 1)
    _until(lambda: not phones.unlisted_documents(lib))


@pytest.mark.parametrize("step", ["move", "remember"])
def test_a_document_import_cut_off_at_any_step_loses_nothing(papers, monkeypatch, step):
    url, lib, root, vid = papers
    before = _listing(root)
    src, _ = _look(url, vid, ["Papers"])
    lst = _state().phone_listers[src]

    def broken(*a, **k):
        raise OSError("the plug was pulled")

    with monkeypatch.context() as m:
        m.setattr(phones, "move_new" if step == "move" else "remember", broken)
        imp = phones.Importer(lib, lst.source, lst.docs, phones.DRIVE_DEST, "Old", settle=None)
        imp.start()
        imp.thread.join(30)
    assert _listing(root) == before
    src, p = _look(url, vid, ["Papers"])
    lst = _state().phone_listers[src]
    imp = phones.Importer(lib, lst.source, lst.docs, phones.DRIVE_DEST, "Old", settle=None)
    imp.start()
    imp.thread.join(30)
    contents = set()
    for f in _docs(lib):
        with open(os.path.join(lib.drive_root, phones.DOC_DEST, *f.split("/")), "rb") as fh:
            contents.add(fh.read())
    assert contents == {BIG + b"one" + BIG, BIG + b"two" + BIG}
    assert _listing(root) == before and threading.active_count()


def test_which_files_are_documents_somebody_would_miss():
    yes = ["Tax 2009.pdf", "letter.txt", "budget.xlsx", "Notes from Dad.docx", "Reading list.txt"]
    no = ["readme.txt", "READ_ME.txt", "LICENSE.txt", "notes.md", "~$plan.docx", "photo.jpg", "setup.exe", "EULA.rtf"]
    assert [n for n in yes if not documents.worth_bringing(n)] == [] == [n for n in no if documents.worth_bringing(n)]
    assert not documents.worth_bringing("credits.txt", beside_program=True) and documents.worth_bringing("manual.pdf", beside_program=True)

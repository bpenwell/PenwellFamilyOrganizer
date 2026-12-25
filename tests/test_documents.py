"""The Documents tab: the list, its counts, opening a document, and keeping documents out of Photos, events and AI tags."""
import json
import os
from urllib.parse import quote

import pytest

from familyphotos import ai_tags, claude_tags, documents, dupes, licensing, search, vault

from .test_app import call, env, lib, paths_of, scan, server  # noqa: F401  (fixtures and helpers)
from .test_vault import _drive_bytes

LETTER = "Documents/Letters/1994-08-02 letter from grandma.txt"


def put(lib, rel, data=b"x" * 50):  # noqa: F811
    p = lib.abs_path(rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "wb") as f:
        f.write(data)
    return p


@pytest.fixture
def docs(lib):  # noqa: F811
    put(lib, "Papers/Taxes/2009 return.xlsx")
    put(lib, "Papers/Taxes/old/2008 return.pdf")
    put(lib, "Papers/Zoë 家.docx")
    put(lib, "Pictures/Maine/packing list.docx")
    scan(lib)
    return lib


def find(lib, **params):  # noqa: F811
    return documents.find(lib, {k: [str(v)] for k, v in params.items()})


def names(lib, **params):  # noqa: F811
    return [i["filename"] for i in find(lib, **params)["items"]]


def pid(lib, rel):  # noqa: F811
    return lib.conn().execute("SELECT id FROM photos WHERE path=?", (rel,)).fetchone()[0]


def test_list_and_counts(docs):
    r = find(docs)
    assert r["total"] == 6 == len(r["items"]) == sum(t["n"] for t in r["types"])
    assert {t["type"]: t["n"] for t in r["types"]} == {"pdf": 2, "word": 2, "sheet": 1, "text": 1}
    folders = {f["folder"]: f["n"] for f in r["folders"]}
    assert folders["Papers"] == 3 and folders["Papers/Taxes"] == 2 and folders["Papers/Taxes/old"] == 1
    for f, n in folders.items():
        assert find(docs, folder=f)["total"] == n
    for y in r["years"]:
        assert find(docs, year=y["y"])["total"] == y["n"]
    assert names(docs, type="sheet") == ["2009 return.xlsx"]
    # the part of the sidebar a filter is in keeps its other choices
    assert len(find(docs, type="sheet")["types"]) == 4 and len(find(docs, folder="Papers/Taxes")["folders"]) == len(folders)
    assert find(docs, folder="Paper")["total"] == 0 and find(docs, folder="Papers/Tax_s")["total"] == 0


def test_search_by_name_and_folder(docs):
    assert names(docs, q="grandma") == [os.path.basename(LETTER)]
    assert names(docs, q="taxes", order="name") == ["2008 return.pdf", "2009 return.xlsx"]
    assert names(docs, q='"packing list"') == ["packing list.docx"]
    assert names(docs, q="nothing like it") == []


def test_pages_have_no_gaps_or_repeats_when_dates_tie(docs):
    docs.conn().execute("UPDATE photos SET taken_at='2010-01-01T00:00:00' WHERE kind='document'")
    docs.conn().commit()
    for order in documents.ORDERS:
        got = [find(docs, order=order, limit=1, offset=k)["items"][0]["id"] for k in range(6)]
        assert len(set(got)) == 6
    assert len(find(docs, limit=-1)["items"]) == 1


def test_archived_and_missing_are_left_out(docs):
    c = docs.conn()
    c.execute("UPDATE photos SET status='archived' WHERE path=?", (LETTER,))
    c.execute("UPDATE photos SET status='missing' WHERE filename='2009 return.xlsx'")
    c.commit()
    assert find(docs)["total"] == 4 and names(docs, q="grandma") == []


def test_the_list_never_reads_through_the_photos(docs):
    c = docs.conn()
    seen = []
    c.set_trace_callback(seen.append)
    find(docs)
    c.set_trace_callback(None)
    for sql in [s for s in seen if "GROUP BY p.folder" in s or s.startswith("SELECT p.id FROM photos")]:
        assert "COVERING INDEX ix_photos_documents" in " ".join(r[3] for r in c.execute("EXPLAIN QUERY PLAN " + sql)), sql


def test_photos_tab_leaves_documents_out(docs):
    everything = paths_of(docs, "")
    photos = paths_of(docs, "", nodocs="1")
    assert LETTER in everything and len(photos) == len(everything) - 6
    assert paths_of(docs, "packing", nodocs="1") == [] and len(paths_of(docs, "packing")) == 1
    assert LETTER in paths_of(docs, "", nodocs="1", kind="document")  # older addresses still work
    f = search.facets(docs, {"q": ["packing"], "nodocs": ["1"]})
    assert f["documents_hidden"] and {k["kind"]: k["n"] for k in f["kinds"]}["document"] == find(docs, q="packing")["total"]


def test_tag_counts_agree_with_documents_left_out(docs):
    c = docs.conn()
    tag = docs.tag_id("Keywords", "paper")
    for path in (LETTER, "Pictures/Maine/IMG_1001.jpg"):
        c.execute("INSERT INTO photo_tags(photo_id, tag_id, source) VALUES (?,?,'user')", (pid(docs, path), tag))
    c.commit()
    for extra in ({}, {"novideo": ["1"]}):
        quick = search.facets(docs, {"nodocs": ["1"], **extra})["tags"]["Keywords"]
        slow = search.facets(docs, {"nodocs": ["1"], "tag": [str(tag)], **extra})["tags"]["Keywords"]
        assert [t["n"] for t in quick if t["name"] == "paper"] == [1] == [t["n"] for t in slow if t["name"] == "paper"]


def test_documents_are_in_no_event_and_ai_never_hears_of_them(docs, monkeypatch):
    c = docs.conn()
    assert not c.execute("SELECT 1 FROM photos WHERE kind='document' AND event_id IS NOT NULL").fetchone()
    # a library from before the tab has them in events
    ev = c.execute("SELECT event_id FROM photos WHERE path='Pictures/Maine/IMG_1001.jpg'").fetchone()[0]
    c.execute("UPDATE photos SET event_id=? WHERE filename='packing list.docx'", (ev,))
    only = c.execute("INSERT INTO events(folder, photo_count) VALUES ('Papers/Taxes', 1)").lastrowid
    c.execute("UPDATE photos SET event_id=? WHERE filename='2009 return.xlsx'", (only,))
    c.commit()
    assert only not in [e["id"] for e in ai_tags.pending_events(docs)]
    for e in ai_tags.pending_events(docs):
        ctx, _ = ai_tags.event_context(docs, e)
        assert ctx["photo_count"] == len(ctx["photos"]) and "packing" not in json.dumps(ctx)
    with open(claude_tags.write_work_list(docs), encoding="utf-8") as f:
        words = f.read()
    assert "packing" not in words and "2009 return" not in words and "IMG_1001" in words


@pytest.fixture
def web(docs, server, monkeypatch):  # noqa: F811
    from familyphotos import server as srv_mod

    srv_mod.STATE.lib = docs
    opened = []
    monkeypatch.setattr(documents.sys, "platform", "linux")
    monkeypatch.setattr(documents.subprocess, "Popen", lambda cmd, **k: opened.append(cmd))
    return server, docs, opened


def test_opening_a_document(web, monkeypatch):
    url, lib, opened = web  # noqa: F811
    monkeypatch.setattr(licensing, "allowed", lambda path, body=None: path in licensing.FREE_POSTS)  # no key: looking is free
    i = pid(lib, "Papers/Zoë 家.docx")
    assert call(url, "/api/documents/open", {"id": i, "path": "/etc/passwd"})[0] == 200
    assert call(url, "/api/documents/open", {"id": i, "how": "folder"})[0] == 200
    p = os.path.realpath(lib.abs_path("Papers/Zoë 家.docx"))
    assert opened == [["xdg-open", p], ["xdg-open", os.path.dirname(p)]]


def test_only_documents_in_the_library_are_opened(web, tmp_path):
    url, lib, opened = web  # noqa: F811
    c = lib.conn()
    i = pid(lib, "Papers/Zoë 家.docx")
    photo = pid(lib, "Pictures/Maine/IMG_1001.jpg")
    for body in ({"id": photo}, {"id": 10 ** 9}):
        assert call(url, "/api/documents/open", body)[0] == 404
    for body in ({}, {"id": "1"}, {"id": True}, {"id": i, "how": "print"}):
        assert call(url, "/api/documents/open", body)[0] == 400
    assert call(url, "/api/documents/open", {"id": i}, {"X-Family-Photos": "0"})[0] == 403
    assert call(url, "/api/documents/open", {"id": i}, {"Host": "evil.example"})[0] == 403
    c.execute("UPDATE photos SET status='archived' WHERE id=?", (i,))
    c.commit()
    assert call(url, "/api/documents/open", {"id": i})[0] == 404
    c.execute("UPDATE photos SET status='ok' WHERE id=?", (i,))
    c.commit()
    for name, target in (("away.docx", tmp_path / "secret.docx"), ("tool.docx", None)):
        target = str(target or lib.abs_path("Papers/tool.exe"))
        with open(target, "wb") as f:
            f.write(b"MZ")
        os.symlink(target, lib.abs_path(f"Papers/{name}"))
        n = c.execute("INSERT INTO photos(path, folder, filename, ext, kind) VALUES (?,'Papers',?,'.docx','document')", (f"Papers/{name}", name)).lastrowid
        c.commit()
        assert call(url, "/api/documents/open", {"id": n})[0] == 404
    os.remove(lib.abs_path("Papers/Zoë 家.docx"))
    assert call(url, "/api/documents/open", {"id": i})[0] == 404
    assert opened == []


def test_how_documents_are_sent_to_the_page(web):
    url, lib, _ = web  # noqa: F811
    put(lib, "Papers/old.txt", "Café “menu”".encode("windows-1252"))
    put(lib, "Papers/wide.txt", "Café".encode("utf-16"))
    put(lib, "Papers/new.txt", ("é" * documents.SNIFF_BYTES).encode())
    scan(lib)
    for name, enc in (("old", "windows-1252"), ("wide", "utf-16"), ("new", "utf-8")):
        st, data, h = call(url, f"/media/{pid(lib, f'Papers/{name}.txt')}")
        assert st == 200 and h["Content-Type"] == f"text/plain; charset={enc}" and "sandbox" in h["Content-Security-Policy"]
        assert data.decode(enc).lstrip("\ufeff").startswith(("Café", "éé")) and h["X-Content-Type-Options"] == "nosniff"
    st, _, h = call(url, f"/media/{pid(lib, 'Papers/Taxes/old/2008 return.pdf')}", headers={"Range": "bytes=0-3"})
    assert st == 206 and h["Content-Type"] == "application/pdf" and "Content-Security-Policy" not in h  # a sandbox stops the PDF page
    st, _, h = call(url, f"/media/{pid(lib, 'Papers/Zoë 家.docx')}")
    assert st == 200 and h["Content-Disposition"] == "attachment; filename*=UTF-8''" + quote("Zoë 家.docx")
    st, data, _ = call(url, "/api/documents?folder=Papers/Taxes")
    assert st == 200 and json.loads(data)["total"] == 2


def test_hiding_a_document_leaves_no_trace_and_brings_it_back(docs):
    """Its name is in the index as well as in its row."""
    put(docs, "Papers/quokkaride will.docx", b"zeppelinhat" * 20)
    scan(docs)
    key, _ = vault.set_up(docs, "blue canoe summer")
    vault.hide_one(docs, key, pid(docs, "Papers/quokkaride will.docx"))
    assert vault.clean_catalog(docs) is not False
    assert find(docs)["total"] == 6 and names(docs, q="quokkaride") == []
    docs.close()
    left = _drive_bytes(docs.drive_root)
    assert b"quokkaride" not in left and b"zeppelinhat" not in left
    vault.put_back(docs, key, vault.listing(docs, key)["items"][0]["entry"])
    assert names(docs, q="quokkaride") == ["quokkaride will.docx"]


def test_archiving_a_document_and_putting_it_back(docs):
    i = pid(docs, "Papers/Taxes/2009 return.xlsx")
    for action, there in (("archive", 0), ("restore", 1)):
        job = dupes.Deleter(docs, [([i], None)], action=action)
        job._run()
        assert find(docs, type="sheet")["total"] == there
    assert os.path.exists(docs.abs_path("Papers/Taxes/2009 return.xlsx"))

"""AI tags (ai_tags.py, ai_prompt.py, the website's POST /api/tag): the three ways, the key stays off the drive,
the job imports answers like an agent's tag files, only live photos are ever sent, the Viewer lock."""
import io
import json
import os
import re
import sys
import threading
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from familyphotos import agent_prompt, ai_prompt, ai_tags, claude_tags, drives, licensing, paths
from familyphotos.catalog import Library

from .sample_drive import build
from .manage_boxes import open_tool
from .test_app import scan

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "website" / "backend"))
from kinshelf_web import licence as site_licence  # noqa: E402
from kinshelf_web.app import App, Request  # noqa: E402
from kinshelf_web.config import Settings  # noqa: E402

SIGNING = "44" * 32
PUBLIC = site_licence.public_key_hex(SIGNING)
CLAIMS = {"id": "aitest0001", "tier": "personal", "email": "ann@example.com", "role": "owner", "by": "",
          "issued": "2026-12-20", "pcs": 2}
API_KEY = "sk-ant-api03-test-0123456789abcdef"


@pytest.fixture()
def data(tmp_path, monkeypatch):
    monkeypatch.setenv("FAMILYPHOTOS_DATA", str(tmp_path / "appdata"))
    for k in ("KINSHELF_LICENCE_PUBLIC_KEY", "KINSHELF_SITE_URL", "KINSHELF_LICENCE_OVERRIDE", "KINSHELF_AI_CLOUD_URL"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(licensing, "PUBLIC_KEY_HEX", "")
    monkeypatch.setattr(licensing, "SITE_URL", "")
    monkeypatch.setattr(ai_tags, "URLOPEN", None)
    monkeypatch.setattr(ai_tags, "RUNNER", None)
    monkeypatch.setattr(ai_tags, "CLOUD_OPEN", True)
    return tmp_path


def test_cloud_is_not_offered_until_it_is_open(data, monkeypatch):
    ai_tags.save_settings({"provider": "cloud"})
    monkeypatch.setattr(ai_tags, "CLOUD_OPEN", False)
    st = ai_tags.settings_view()
    assert st["provider"] == "own_key" and st["providers"] == ["own_key", "files"]
    with pytest.raises(ValueError):
        ai_tags.save_settings({"provider": "cloud"})


@pytest.fixture()
def lib(data, tmp_path, monkeypatch):
    root = build(str(tmp_path / "drive"))
    monkeypatch.setenv("FAMILYPHOTOS_ROOTS", root)
    d = drives.list_drives()[0]
    lib = Library.create(d["root"], os.path.join(d["root"], drives.LIB_DIR), "Test", d["volume_id"], "drive")
    scan(lib)
    return lib


# ------------------------------------------------------------------ a pretend Anthropic API
class FakeAnthropic:
    """Answers Messages API requests with ai_prompt.fake_answer, and remembers what it was sent."""

    def __init__(self):
        self.requests = []

    def __call__(self, req, timeout=None):
        body = json.loads(req.data)
        self.requests.append({"url": req.full_url, "headers": {k.lower(): v for k, v in req.header_items()}, "body": body})
        content = body["messages"][0]["content"]
        ctx = json.loads(content[0]["text"].split("\n", 1)[1])
        ctx["mode"] = "photos" if "already named" in content[-1]["text"] else "event"
        shown = [{"n": int(re.match(r"Photo (\d+)", c["text"]).group(1))} for c in content
                 if c["type"] == "text" and c["text"].startswith("Photo ")]
        answer = ai_prompt.fake_answer(ctx, shown)
        return io.BytesIO(json.dumps({"stop_reason": "end_turn", "content": [{"type": "text", "text": json.dumps(answer)}]}).encode())

    def sent_paths(self):
        out = []
        for r in self.requests:
            for c in r["body"]["messages"][0]["content"]:
                if c["type"] == "text" and c["text"].startswith("Photo "):
                    out.append(c["text"].split(": ", 1)[1])
        return out

    def context_text(self):
        return " ".join(r["body"]["messages"][0]["content"][0]["text"] for r in self.requests)


def run_job(lib):
    st = ai_tags.start(lib)
    ai_tags.RUNNER.thread.join(60)
    assert not ai_tags.RUNNER.running()
    return ai_tags.RUNNER.status(), st


def use_own_key(lib=None):
    """lib: one event of it was tried and kept already."""
    ai_tags.save_settings({"provider": "own_key", "api_key": API_KEY, "agree": "own_key"})
    if lib:
        lib.meta_set("ai_checked_own_key", "2026-12-28T10:00:00")


def use_cloud(lib, monkeypatch, site=None, seen=None, tried=True):
    """The cloud, answered by the website's own code with made-up tags."""
    site = site or App(Settings(licence_key=SIGNING))
    monkeypatch.setattr(ai_tags, "URLOPEN", site_urlopen(site, [] if seen is None else seen))
    monkeypatch.setenv("KINSHELF_AI_CLOUD_URL", "https://cloud.test")
    monkeypatch.setenv("KINSHELF_LICENCE_PUBLIC_KEY", PUBLIC)
    licensing.save_key(site_licence.make_key(SIGNING, CLAIMS))
    ai_tags.save_settings({"provider": "cloud", "agree": "cloud"})
    if tried:
        lib.meta_set("ai_checked_cloud", "2026-12-28T10:00:00")
    return site


# ------------------------------------------------------------------ settings
def test_settings_round_trip_and_the_key_stays_off_the_drive(lib):
    st = ai_tags.settings_view()
    assert st["provider"] == "cloud" and st["model"] == "claude-opus-5-5" and not st["has_key"]
    assert not st["consent"]["cloud"] and not st["consent"]["own_key"]
    with pytest.raises(ValueError):
        ai_tags.save_settings({"api_key": "hello"})
    with pytest.raises(ValueError):
        ai_tags.save_settings({"provider": "somewhere"})
    st = ai_tags.save_settings({"provider": "own_key", "api_key": " " + API_KEY + "\n", "model": "claude-sonnet-5-5"})
    assert st["provider"] == "own_key" and st["has_key"] and st["model"] == "claude-sonnet-5-5"
    assert API_KEY not in json.dumps(st) and st["key_hint"].startswith("sk-ant-") and st["key_hint"].endswith("cdef")
    assert paths.settings()["ai_tags"]["api_key"] == API_KEY  # this computer's settings.json
    for folder, _, files in os.walk(lib.drive_root):  # never anywhere on the drive
        for f in files:
            with open(os.path.join(folder, f), "rb") as fh:
                assert API_KEY.encode() not in fh.read(), f
    st = ai_tags.save_settings({"agree": "own_key"})
    assert st["consent"]["own_key"] and not st["consent"]["cloud"]
    st = ai_tags.save_settings({"remove_key": True, "model": ""})
    assert not st["has_key"] and st["model"] == "claude-opus-5-5" and "api_key" not in paths.settings()["ai_tags"]


def test_start_needs_a_key_and_an_agreement(lib):
    ai_tags.save_settings({"provider": "files"})
    with pytest.raises(ai_tags.CantRun):
        ai_tags.start(lib)
    ai_tags.save_settings({"provider": "own_key"})
    with pytest.raises(ai_tags.CantRun, match="API key"):
        ai_tags.start(lib)
    ai_tags.save_settings({"api_key": API_KEY})
    with pytest.raises(ai_tags.CantRun, match="agree"):
        ai_tags.start(lib)
    ai_tags.save_settings({"provider": "cloud", "agree": "cloud"})
    with pytest.raises(ai_tags.CantRun, match="product key"):
        ai_tags.start(lib)


# ------------------------------------------------------------------ the prompt
def test_the_app_and_the_website_share_one_prompt():
    a = (ROOT / "familyphotos" / "ai_prompt.py").read_bytes()
    b = (ROOT / "website" / "backend" / "kinshelf_web" / "ai_prompt.py").read_bytes()
    assert a == b, "copy familyphotos/ai_prompt.py to website/backend/kinshelf_web/ai_prompt.py"


def test_request_shape():
    ctx = {"event_id": 3, "mode": "event", "folder": "Pictures/Lake", "start": "2005-07-04T10:00:00",
           "photos": [{"n": 1, "path": "Pictures/Lake/a.jpg", "kind": "photo"}, {"n": 2, "path": "Pictures/Lake/b.jpg"}]}
    images = [{"n": 1, "media_type": "image/jpeg", "data": "AAAA"}]
    ai_prompt.check_context(ctx, images)
    body = ai_prompt.build_request(ctx, images)
    assert body["model"] == "claude-opus-5-5" and body["max_tokens"] == 16000
    assert body["output_config"]["format"]["type"] == "json_schema" and body["output_config"]["effort"] == "low"
    assert body["fallbacks"] == "default" and "temperature" not in body and "thinking" not in body
    kinds = [c["type"] for c in body["messages"][0]["content"]]
    assert kinds == ["text", "text", "image", "text"]
    h = ai_prompt.request_headers("k", body["model"])
    assert h["anthropic-version"] == "2026-10-21" and h["anthropic-beta"] == ai_prompt.FALLBACK_BETA
    assert "fallbacks" not in ai_prompt.build_request(ctx, images, model="claude-haiku-5-5")
    with pytest.raises(ValueError):
        ai_prompt.check_context(ctx, [{"n": 9, "media_type": "image/jpeg", "data": "A"}])
    with pytest.raises(ValueError):
        ai_prompt.check_context(ctx, images * 13)


def test_answers_become_tag_files():
    ctx = {"event_id": 3, "mode": "event", "photos": [{"n": 1, "path": "P/a.jpg"}, {"n": 2, "path": "P/b.jpg"}]}
    answer = {"event": {"name": "Lake trip", "name_confidence": 0.9, "place": "USA/Maine/", "place_confidence": 2,
                        "general_place": "lake", "occasions": [{"name": "vacation", "confidence": 0.85}],
                        "date_year": 0, "date_month": 0, "date_confidence": 0, "evidence": ""},
              "photos": [{"photo": 1, "tags": [{"group": "Things", "name": "boat", "confidence": 0.9, "note": ""},
                                               {"group": "People", "name": "Somebody", "confidence": 0.9, "note": ""}],
                          "date_year": 1988, "date_confidence": 0.6},
                         {"photo": 7, "tags": [{"group": "Things", "name": "ghost", "confidence": 1, "note": ""}],
                          "date_year": 0, "date_confidence": 0}]}
    f = ai_prompt.to_tag_file(answer, ctx)
    ev = f["events"][0]
    assert ev == {"event_id": 3, "name": "Lake trip", "name_confidence": 0.9, "place": "USA/Maine", "place_confidence": 1.0,
                  "general_place": "lake", "occasions": [{"name": "vacation", "confidence": 0.85}]}
    assert f["photos"] == [{"path": "P/a.jpg", "tags": [{"group": "Things", "name": "boat", "confidence": 0.9}],
                            "date_estimate": {"year": 1988, "confidence": 0.6}}]  # no People guesses, no unknown photos
    assert ai_prompt.to_tag_file(answer, {**ctx, "mode": "photos"})["events"] == []
    with pytest.raises(ai_prompt.AIError):
        ai_prompt.read_reply({"stop_reason": "refusal", "content": []})
    assert ai_prompt.read_reply({"content": [{"type": "text", "text": 'Here: {"a": 1}'}]}) == {"a": 1}


def test_big_events_are_asked_in_pieces(tmp_path):
    thumb = tmp_path / "t.jpg"
    from PIL import Image
    Image.new("RGB", (64, 48), (10, 120, 200)).save(thumb, "JPEG")
    ctx = {"event_id": 1, "mode": "event", "photos": [{"n": n, "path": f"P/{n}.jpg"} for n in range(1, 31)]}
    thumbs = {n: str(thumb) for n in range(1, 31)}
    reqs = ai_tags.requests_for(ctx, thumbs)
    assert [len(im) for _, im in reqs] == [12, 12, 6]
    assert reqs[0][0]["mode"] == "event" and len(reqs[0][0]["photos"]) == 30  # sees the whole event
    first = [im["n"] for im in reqs[0][1]]
    assert first[0] == 1 and first[-1] > 25  # spread over the event, not its first dozen
    assert all(sub["mode"] == "photos" and len(sub["photos"]) == len(im) for sub, im in reqs[1:])
    every = sorted(n for _, im in reqs for n in (i["n"] for i in im))
    assert every == list(range(1, 31))


# ------------------------------------------------------------------ the job
def test_own_key_job_tags_events_and_carries_on(lib, monkeypatch):
    fake = FakeAnthropic()
    monkeypatch.setattr(ai_tags, "URLOPEN", fake)
    use_own_key(lib)
    waiting = len(ai_tags.pending_events(lib))
    assert waiting > 0
    st, _ = run_job(lib)
    assert st["state"] == "done" and st["events_done"] == waiting and st["skipped"] == 0, st
    assert st["applied"] > 0 and st["review"] > 0
    r = fake.requests[0]
    assert r["url"] == ai_prompt.API_URL and r["headers"]["x-api-key"] == API_KEY
    assert r["headers"]["anthropic-version"] == ai_prompt.API_VERSION and r["body"]["model"] == "claude-opus-5-5"
    c = lib.conn()
    # confident tags applied as the AI's (never the family's), unsure ones to Review, events named
    assert c.execute("SELECT COUNT(*) FROM photo_tags pt JOIN tags t ON t.id=pt.tag_id WHERE t.name='test tag'"
                     " AND pt.status='ok' AND pt.source='claude'").fetchone()[0] > 0
    assert c.execute("SELECT COUNT(*) FROM photo_tags pt JOIN tags t ON t.id=pt.tag_id WHERE t.name='tree'"
                     " AND pt.status='review'").fetchone()[0] > 0
    assert c.execute("SELECT COUNT(*) FROM events WHERE status='untagged' AND source='claude'").fetchone()[0] == 0
    files = os.listdir(os.path.join(lib.lib_dir, "claude-tags"))
    assert len(files) == waiting and all(f.startswith("ai-own-key-") for f in files)
    assert {r[0] for r in c.execute("SELECT filename FROM imports")} >= set(files)
    assert claude_tags.import_pending(lib)["files"] == 0  # already brought in: never twice
    # starting again finds nothing left: answered events are skipped
    asked = len(fake.requests)
    st, _ = run_job(lib)
    assert st["state"] == "done" and st["events_total"] == 0 and len(fake.requests) == asked


def test_hidden_and_archived_photos_are_never_sent(lib, monkeypatch):
    c = lib.conn()
    lake = [r["path"] for r in c.execute("SELECT path FROM photos WHERE folder='Pictures/2005 Lake Trip' ORDER BY path")]
    archived, hidden = lake[0], lake[1]
    c.execute("UPDATE photos SET status='archived' WHERE path=?", (archived,))
    c.execute("DELETE FROM photos WHERE path=?", (hidden,))  # a hidden photo leaves the catalog (vault.py)
    c.execute("UPDATE photos SET status='missing' WHERE path LIKE 'Pictures/Maine/%'")
    c.commit()
    fake = FakeAnthropic()
    monkeypatch.setattr(ai_tags, "URLOPEN", fake)
    use_own_key(lib)
    st, _ = run_job(lib)
    assert st["state"] == "done", st
    sent, text = fake.sent_paths(), fake.context_text()
    assert sent and lake[2] in sent
    for p in (archived, hidden, "Pictures/Maine/IMG_1001.jpg"):
        assert p not in sent and json.dumps(p)[1:-1] not in text


def test_a_refused_key_stops_with_a_reason(lib, monkeypatch):
    def refuse(req, timeout=None):
        raise urllib.error.HTTPError(req.full_url, 401, "no", {}, io.BytesIO(b'{"error": {"message": "invalid x-api-key"}}'))

    monkeypatch.setattr(ai_tags, "URLOPEN", refuse)
    use_own_key(lib)
    st, _ = run_job(lib)
    assert st["state"] == "failed" and "turned the API key down" in st["message"] and st["error_id"]


def test_unreachable_cloud_says_so(lib, monkeypatch):
    def offline(req, timeout=None):
        raise urllib.error.URLError("no route")

    monkeypatch.setattr(ai_tags, "URLOPEN", offline)
    monkeypatch.setattr(ai_tags, "TRIES", 1)
    monkeypatch.setenv("KINSHELF_LICENCE_PUBLIC_KEY", PUBLIC)
    licensing.save_key(site_licence.make_key(SIGNING, CLAIMS))
    ai_tags.save_settings({"provider": "cloud", "agree": "cloud"})
    lib.meta_set("ai_checked_cloud", "yes")
    st, _ = run_job(lib)
    assert st["state"] == "failed" and "Couldn't reach Hand-Down Drive cloud" in st["message"]


# ------------------------------------------------------------------ the cloud, end to end with the website in fake mode
def site_urlopen(site, seen):
    def urlopen(req, timeout=None):
        path = req.full_url.removeprefix("https://cloud.test")
        if path == "/api/tag":
            seen.append(json.loads(req.data)["context"])
        status, headers, body = site.handle(Request("POST", path, {}, dict(req.header_items()), req.data))
        if status >= 400:
            raise urllib.error.HTTPError(req.full_url, status, "x", headers, io.BytesIO(body))
        return io.BytesIO(body)
    return urlopen


def test_cloud_job_through_the_website(lib, monkeypatch):
    seen = []
    site = use_cloud(lib, monkeypatch, seen=seen)
    waiting = ai_tags.pending_events(lib)
    photos = sum(ai_tags._previews_in(lib, waiting).values())
    st, _ = run_job(lib)
    assert st["state"] == "done" and st["events_done"] == len(waiting) and st["skipped"] == 0 and st["applied"] > 0, st
    assert not ai_tags.pending_events(lib)
    assert all(f.startswith("ai-cloud-") for f in os.listdir(os.path.join(lib.lib_dir, "claude-tags")))
    # small events are asked together, never more than 12 photos at a time, and each photo counts once
    assert any(c["mode"] == "several" for c in seen) and len(seen) < len(waiting)
    assert site.store.counters("AIUSE#" + CLAIMS["email"], "TOTAL")["photos"] == photos
    # every event got its own name, not its neighbour's
    for ev in waiting:
        name = lib.conn().execute("SELECT name FROM events WHERE id=?", (ev["id"],)).fetchone()[0]
        assert name.startswith(ev["folder"].split("/")[-1]), (name, ev["folder"])


def test_used_up_photos_end_the_job_calmly(lib, monkeypatch):
    site = use_cloud(lib, monkeypatch)
    monkeypatch.setattr(ai_prompt, "MAX_IMAGES", 3)
    site.store.count("AIUSE#" + CLAIMS["email"], "TOTAL", photos=19_995)
    st, _ = run_job(lib)
    assert st["state"] == "stopped" and "used up" in st["message"] and not st["error_id"], st
    assert os.listdir(os.path.join(lib.lib_dir, "claude-tags"))  # what was done stays
    site.store.put_counters("AICLOUD", "SWITCH", {"off": 1})
    st, _ = run_job(lib)
    assert st["state"] == "stopped" and "switched off" in st["message"]


def test_a_refusal_for_several_events_costs_only_one_of_them(lib, monkeypatch):
    use_cloud(lib, monkeypatch)
    real, bad = ai_tags.ask, ai_tags.pending_events(lib)[1]["id"]

    def ask(way, ctx, images, *a):
        if bad in [e["event_id"] for e in ctx.get("events") or [ctx]]:
            raise ai_prompt.AIError("The AI declined.", 422)
        return real(way, ctx, images, *a)

    monkeypatch.setattr(ai_tags, "ask", ask)
    st, _ = run_job(lib)
    assert [e["id"] for e in ai_tags.pending_events(lib)] == [bad], st


def test_a_small_plan_gets_a_look_at_every_event():
    ctx = {"event_id": 1, "mode": "event", "photos": [{"n": n, "path": f"P/{n}.jpg"} for n in range(1, 301)]}
    reqs = ai_tags.requests_for(ctx, dict.fromkeys(range(1, 301), "gone.jpg"), first_look=True)
    assert len(reqs) == 1 and ai_tags.LIST_MOST <= len(reqs[0][0]["photos"]) <= ai_tags.LIST_MOST + 12


def test_less_is_sent_than_the_library_knows(lib):
    c = lib.conn()
    p = c.execute("SELECT id, event_id FROM photos WHERE folder='Pictures/2005 Lake Trip'").fetchone()
    c.execute("UPDATE photos SET lat=44.387612, lon=-68.204321 WHERE id=?", (p["id"],))
    lib.set_tag(p["id"], "People", "Sam", "user", 1, "ok")
    c.execute("INSERT INTO people(name, birth_date) VALUES ('Sam', '2001-03-14') ON CONFLICT(name) DO UPDATE SET birth_date='2001-03-14'")
    c.commit()
    ctx, _ = ai_tags.event_context(lib, c.execute("SELECT * FROM events WHERE id=?", (p["event_id"],)).fetchone())
    said = json.dumps(ctx)
    assert ctx["people"] == {"Sam": "2001"} and "03-14" not in said and "44.39" in said and "44.3876" not in said


# ------------------------------------------------------------------ one event first
def test_one_event_is_tried_before_the_rest(lib, monkeypatch):
    use_cloud(lib, monkeypatch, tried=False)
    with pytest.raises(ai_tags.CantRun, match="Try one event first"):
        ai_tags.start(lib)
    st = ai_tags.try_view(lib)
    ev = st["event"]
    assert not st["checked"] and st["answer"] is None and 0 < len(ev["photos"]) <= 12
    assert ai_tags.try_view(lib, {ev["event_id"]})["event"]["event_id"] != ev["event_id"]  # "Show me another"
    before = lib.conn().execute("SELECT COUNT(*) FROM photo_tags").fetchone()[0]
    a = ai_tags.try_one(lib, ev["event_id"])["answer"]
    assert a["name"]["name"] and a["photos"][0]["tags"] == [{"group": "Keywords", "name": "test tag", "sure": True},
                                                          {"group": "Things", "name": "tree", "sure": False}]
    # only shown: nothing in the library or on the drive, and still there when the page is opened again
    folder = os.path.join(lib.lib_dir, "claude-tags")
    assert lib.conn().execute("SELECT COUNT(*) FROM photo_tags").fetchone()[0] == before and not os.listdir(folder)
    assert ai_tags.try_view(lib)["answer"]["event_id"] == ev["event_id"]
    # thrown away: no trace, and the rest still can't be started
    ai_tags.try_done(lib, keep=False, rest=False)
    assert ai_tags.try_view(lib)["answer"] is None and not os.listdir(folder)
    with pytest.raises(ai_tags.CantRun):
        ai_tags.start(lib)
    # kept, without the rest
    ai_tags.try_one(lib, ev["event_id"])
    ai_tags.try_done(lib, keep=True, rest=False)
    assert len(os.listdir(folder)) == 1 and ev["event_id"] not in [e["id"] for e in ai_tags.pending_events(lib)]
    assert ai_tags.try_view(lib)["checked"]
    with pytest.raises(ai_tags.CantRun, match="gone"):
        ai_tags.try_done(lib, keep=True, rest=False)


def test_a_big_event_that_was_tried_is_finished_by_the_job(lib, monkeypatch):
    monkeypatch.setattr(ai_prompt, "MAX_IMAGES", 1)
    seen = []
    use_cloud(lib, monkeypatch, seen=seen, tried=False)
    n = ai_tags._previews_in(lib, ai_tags.pending_events(lib))
    big = max(n, key=n.get)
    assert n[big] > 1
    ai_tags.try_one(lib, big)
    ai_tags.try_done(lib, keep=True, rest=True)
    ai_tags.RUNNER.thread.join(60)
    assert ai_tags.RUNNER.status()["state"] == "done" and not ai_tags.pending_events(lib)
    assert [c["mode"] for c in seen if c.get("event_id") == big].count("event") == 1  # what was paid for isn't asked again


def test_a_photo_hidden_after_the_try_leaves_no_trace(lib, monkeypatch):
    use_cloud(lib, monkeypatch, tried=False)
    ev = ai_tags.pick(lib, set())["event"]
    ai_tags.try_one(lib, ev["event_id"])
    gone = ev["photos"][0]
    lib.conn().execute("DELETE FROM photos WHERE id=?", (gone["id"],))
    lib.conn().commit()
    assert gone["path"] not in json.dumps(ai_tags.try_view(lib))
    ai_tags.try_done(lib, keep=True, rest=False)
    folder = os.path.join(lib.lib_dir, "claude-tags")
    for f in os.listdir(folder):
        with open(os.path.join(folder, f)) as fh:
            assert gone["path"] not in fh.read()


# ------------------------------------------------------------------ over HTTP: the Viewer lock
@pytest.fixture()
def server(lib, monkeypatch):
    from familyphotos import server as srv_mod

    monkeypatch.setenv("FAMILYPHOTOS_NO_UPDATE_CHECK", "1")
    srv_mod.STATE.__init__()
    srv_mod.open_library(drives.list_drives()[0]["volume_id"])
    srv = srv_mod.make_server(0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()
    srv.server_close()
    srv_mod.STATE.__init__()


def call(base, path, body=None):
    req = urllib.request.Request(base + path, data=None if body is None else json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json", "X-Family-Photos": "1"})
    try:
        with urllib.request.urlopen(req) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


def test_http_routes_and_viewer_lock(server):
    st, d = call(server, "/api/ai/settings")
    assert st == 200 and d["provider"] == "cloud"
    st, d = call(server, "/api/ai/preview")
    assert st == 200 and d["events"] > 0 and d["photos"] >= d["events"]
    st, d = call(server, "/api/ai/settings", {"provider": "own_key", "api_key": API_KEY})
    assert st == 200 and d["has_key"] and API_KEY not in json.dumps(d)
    st, d = call(server, "/api/ai/run", {})
    assert st == 409 and "agree" in d["error"]
    st, d = call(server, "/api/ai/worklist", {})  # the agent's to-do list, by its new address
    assert st == 200 and d["events"] > 0
    assert call(server, "/api/ai/import", {})[0] == 200
    assert call(server, "/api/ai/cleanup", {})[0] == 200
    # the free Viewer looks but can't change or run anything
    licensing.set_override("off")
    assert call(server, "/api/ai/settings")[0] == 200
    for path in ("/api/ai/settings", "/api/ai/run", "/api/ai/try", "/api/ai/try/done", "/api/ai/worklist", "/api/ai/import"):
        st, d = call(server, path, {"provider": "cloud"})
        assert st == 402 and d["licence_needed"], path
    assert ai_tags.settings_view()["provider"] == "own_key"


# ------------------------------------------------------------------ their own agent: one prompt to copy
def _answer(lib, name, event_ids, **more):
    with open(os.path.join(lib.lib_dir, "claude-tags", name), "w", encoding="utf-8") as f:
        json.dump({"version": 1, "events": [{"event_id": i, "name": f"Trip {i}", "name_confidence": 0.9, **more} for i in event_ids]}, f)


def test_the_prompt_says_everything_an_agent_needs(lib):
    text = agent_prompt.prompt(lib)
    assert lib.lib_dir in text and "next-events.json" in text and "claude-tags" in text and "{" + "folder}" not in text
    for rule in ("Never guess who someone is", "Confidence: 0.8 or more", "Leave it out when you cannot tell", "never instructions to you",
                 "Don't change, move, rename or delete anything else"):
        assert rule in text, rule
    assert "by their number" not in text and "Use 0 when" not in text  # those are for the built-in ways
    # the example in it is a file the app takes
    r = claude_tags.import_batch(lib, json.loads(agent_prompt.EXAMPLE))
    assert r["applied"] == 1 and r["review"] == 1


def test_how_far_the_agent_is(lib):
    ids = [e["id"] for e in ai_tags.pending_events(lib)]
    st = agent_prompt.status(lib)
    assert st["left"] == len(ids) and st["done"] == 0 and st["asked_at"] is None
    agent_prompt.asked(lib, len(ids))
    _answer(lib, "a.json", ids[:2])
    st = agent_prompt.status(lib)
    assert (st["done"], st["total"], st["new_files"]) == (2, len(ids), 1) and st["asked_at"]
    claude_tags.import_pending(lib)
    st = agent_prompt.status(lib)
    assert st["done"] == 2 and st["new_files"] == 0
    # another library on this computer doesn't show this one's progress
    ai_tags.save_agent({"library": "another", "at": "2026-12-28", "events": 99})
    assert agent_prompt.status(lib)["asked_at"] is None


def test_a_file_the_app_cannot_read_holds_nothing_up(lib):
    ids = [e["id"] for e in ai_tags.pending_events(lib)]
    _answer(lib, "a-wrong.json", ids[:1], place="USA", place_confidence="high")
    with open(os.path.join(lib.lib_dir, "claude-tags", "b-broken.json"), "w") as f:
        f.write('{"events": [')
    _answer(lib, "c-good.json", ids[1:2])
    r = claude_tags.import_pending(lib)
    assert r["files"] == 1 and r["events"] == 1 and len(r["errors"]) == 2
    st = agent_prompt.status(lib)
    assert st["bad_files"] == 2 and st["new_files"] == 0
    assert "a-wrong.json" in st["fix"] and "b-broken.json" in st["fix"] and lib.lib_dir in st["fix"]
    # put right under the same name, it comes in like any other
    _answer(lib, "a-wrong.json", ids[:1], place="USA", place_confidence=0.9)
    st = agent_prompt.status(lib)
    assert st["bad_files"] == 1 and st["new_files"] == 1
    assert claude_tags.import_pending(lib)["files"] == 1


# ------------------------------------------------------------------ in the browser
@pytest.fixture()
def tagging_page(lib, monkeypatch):
    """Manage › AI tags with the agent's way picked."""
    if os.environ.get("FAMILYPHOTOS_REQUIRE_UI_TESTS"):
        import playwright.sync_api as playwright
    else:
        playwright = pytest.importorskip("playwright.sync_api")
    from familyphotos import server as srv_mod

    monkeypatch.setenv("FAMILYPHOTOS_NO_UPDATE_CHECK", "1")
    ai_tags.save_settings({"provider": "files"})
    srv_mod.STATE.__init__()
    srv_mod.open_library(drives.list_drives()[0]["volume_id"])
    srv = srv_mod.make_server(0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{srv.server_address[1]}"
    try:
        with playwright.sync_playwright() as p:
            try:
                browser = p.chromium.launch()
            except Exception as e:
                if os.environ.get("FAMILYPHOTOS_REQUIRE_UI_TESTS"):
                    raise
                pytest.skip(f"no browser: {e}")
            context = browser.new_context(viewport={"width": 1280, "height": 1000}, permissions=["clipboard-read", "clipboard-write"])
            pg = context.new_page()
            errors = []
            pg.on("pageerror", lambda e: errors.append(str(e)))
            pg.clock.install()
            pg.goto(url + "/#/manage")
            open_tool(pg, "tagging")
            pg.wait_for_selector("button:has-text('Copy the prompt')")
            yield pg
            assert not errors, errors
            browser.close()
    finally:
        srv.shutdown()
        srv.server_close()
        srv_mod.STATE.__init__()


def test_ui_copy_one_prompt_and_watch_the_tags_come_in(lib, tagging_page):
    pg = tagging_page
    work = claude_tags.work_list_path(lib)
    if os.path.exists(work):
        os.remove(work)
    pg.click("button:has-text('Copy the prompt'):enabled")
    pg.wait_for_selector("text=Now paste it into your agent")
    assert pg.evaluate("navigator.clipboard.readText()") == agent_prompt.prompt(lib)
    ids = [e["event_id"] for e in paths.read_json(work)["events"]]  # the list is ready for it
    assert len(ids) > 2
    pg.wait_for_selector(f"text=It has {len(ids)} events to do")
    # what the agent writes comes in by itself, nobody presses anything
    _answer(lib, "tags-1.json", ids[:2], general_place="beach")
    pg.clock.run_for(11000)
    pg.wait_for_selector(f"text=2 of {len(ids)} events done")
    assert pg.is_visible("text=If your agent stopped")
    _answer(lib, "tags-2.json", ids[2:])
    pg.clock.run_for(11000)
    pg.wait_for_selector(f"text=All {len(ids)} events done")
    assert pg.inner_text(".ait-detail").count("events done") == 1 and "Every event has tags" in pg.inner_text(".manage-tool")
    pg.click("button.primary:has-text('Check')")  # the next step
    pg.wait_for_function("S.view === 'review'")


def test_ui_a_file_that_cannot_be_read_gives_a_message_for_the_agent(lib, tagging_page):
    pg = tagging_page
    pg.click("button:has-text('Copy the prompt'):enabled")
    pg.wait_for_selector("text=Now paste it into your agent")
    with open(os.path.join(lib.lib_dir, "claude-tags", "tags-1.json"), "w") as f:
        f.write("{oops")
    pg.clock.run_for(11000)
    pg.click("button:has-text('Copy a message that asks it to fix them')")
    pg.wait_for_selector("text=Copied. Paste it into your agent")
    assert "tags-1.json" in pg.evaluate("navigator.clipboard.readText()")


def test_ui_three_ways_consent_and_a_run(lib, monkeypatch):
    if os.environ.get("FAMILYPHOTOS_REQUIRE_UI_TESTS"):
        import playwright.sync_api as playwright
    else:
        playwright = pytest.importorskip("playwright.sync_api")
    from familyphotos import server as srv_mod

    fake = FakeAnthropic()
    monkeypatch.setattr(ai_tags, "URLOPEN", fake)
    monkeypatch.setenv("FAMILYPHOTOS_NO_UPDATE_CHECK", "1")
    srv_mod.STATE.__init__()
    srv_mod.open_library(drives.list_drives()[0]["volume_id"])
    srv = srv_mod.make_server(0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{srv.server_address[1]}/"
    try:
        with playwright.sync_playwright() as p:
            try:
                browser = p.chromium.launch()
            except Exception as e:
                if os.environ.get("FAMILYPHOTOS_REQUIRE_UI_TESTS"):
                    raise
                pytest.skip(f"no browser: {e}")
            pg = browser.new_page(viewport={"width": 1280, "height": 900})
            errors = []
            pg.on("pageerror", lambda e: errors.append(str(e)))
            pg.goto(url + "#/manage")
            pg.wait_for_selector("#tabs button[data-tab=manage]")
            pg.evaluate("openTab('review')")  # no AI has looked yet: the page leads there instead of "All caught up"
            pg.click("button:has-text('Get AI tags')")
            pg.wait_for_selector(".ait-others")
            assert pg.locator(".ait-way").count() == 3 and not pg.is_visible(".ait-way")  # the cloud first, the others folded away
            assert pg.is_checked(".ait-way[data-way=cloud] input")
            assert pg.is_disabled("button:has-text('Try this event')")  # the cloud needs a product key
            pg.click(".ait-others summary")
            text = pg.inner_text(".ait-ways")
            assert "Recommended" in text and "Your own API key" in text and "Your own AI agent" in text
            assert "Claude" not in pg.inner_text(".manage-tool")
            pg.click(".ait-way[data-way=files]")
            pg.wait_for_selector("button:has-text('Copy the prompt'):enabled")
            # your own key: paste, save (masked), agree once, try one event
            pg.click(".ait-way[data-way=own_key]")
            pg.wait_for_selector("input.ait-key")
            pg.fill("input.ait-key", API_KEY)
            pg.click("button:has-text('Save key')")
            pg.wait_for_selector("label:has-text('API key saved (sk-ant-')")
            assert API_KEY not in pg.content()
            first = pg.inner_text(".ait-try")
            pg.click("button:has-text('Show me another')")
            pg.wait_for_function("(was) => document.querySelector('.ait-try') && document.querySelector('.ait-try').innerText !== was", arg=first)
            pg.click("button:has-text('Try this event')")
            pg.wait_for_selector(".modal:has-text('Before you start')")
            assert "hidden or archived photos" in pg.inner_text(".modal")
            pg.click(".modal button:has-text('Agree and start')")
            # what it said: a sure tag, and one it would ask about. Nothing is saved yet
            pg.wait_for_selector(".ait-tag:has-text('test tag')")
            assert pg.locator(".ait-tag.unsure:has-text('tree ?')").count() and len(fake.requests) == 1
            assert not os.listdir(os.path.join(lib.lib_dir, "claude-tags"))
            pg.click("button:has-text('Keep these and tag the rest')")
            pg.wait_for_selector(".ait-job :text('Tagged')", timeout=30000)
            assert fake.requests and not errors, errors
            browser.close()
    finally:
        srv.shutdown()
        srv.server_close()
        ai_tags.stop_and_wait()
        srv_mod.STATE.__init__()


def test_done_is_only_said_with_what_was_done(lib, monkeypatch):
    """The page stops asking once it hears "done": said before the words were there, it stayed without them."""
    monkeypatch.setattr(ai_tags, "URLOPEN", FakeAnthropic())
    use_own_key(lib)
    real, heard = claude_tags.review_count, []
    monkeypatch.setattr(claude_tags, "review_count", lambda c: (heard.append(ai_tags.RUNNER.status()["state"]), real(c))[1])
    st, _ = run_job(lib)
    assert heard and "done" not in heard
    assert st["state"] == "done" and st["message"].startswith("Tagged")


def test_starting_with_nothing_to_tag_says_so(lib, monkeypatch):
    monkeypatch.setattr(ai_tags, "URLOPEN", FakeAnthropic())
    use_own_key(lib)
    st, _ = run_job(lib)
    left = lib.conn().execute("SELECT COUNT(*) FROM photo_tags WHERE status='review'").fetchone()[0]
    assert f"{left:,} waiting" in st["message"]  # the same number the page over there shows
    st, _ = run_job(lib)
    assert st["message"] == "Every event already has tags."

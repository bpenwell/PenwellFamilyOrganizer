"""AI tags: places, events, activities and things, three ways (docs/ai-tags.md).

* ``cloud``   Hand-Down Drive cloud tagging: the app sends each event's small previews and its folder/date
              context to the website (POST <site>/api/tag), authorized by the product key. Recommended.
* ``own_key`` Bring your own AI: the family pastes an Anthropic API key and the app asks the Messages API itself.
* ``files``   Your own AI agent: the page gives one prompt to copy (agent_prompt.py), and the agent reads the work list and
              writes tag files (claude_tags.py). Any agent that follows docs/claude-tags-format.md works, on a schedule too.

The first two run as an ``AITagger`` job: one event at a time, its answer written to ``claude-tags/`` as an ordinary
tag file (so ``claude_tags.answered_event_ids`` skips it next time, hiding a photo scrubs it, and a scheduled agent
sees it as done) and imported at once with ``claude_tags.import_batch``. Confident tags are applied, the rest go to
Review, exactly as for an agent's files. Only live photos are ever sent (never archived, missing or hidden ones).

The choice, the model and the pasted API key live in this computer's settings.json (``ai_tags``), never on the drive:
a copy of the drive handed down carries the photos and their tags, not the key.
"""
from __future__ import annotations

import base64
import io
import json
import os
import sys
import threading
import time
import urllib.error
import urllib.request

from . import ai_prompt, claude_tags, diag, jobs, licensing, paths
from .ai_prompt import AIError
from .catalog import Library, now

PROVIDERS = ("cloud", "own_key", "files")
# Hand-Down Drive cloud tagging. The product key's website (licensing.SITE_URL) when one is built in, else this.
CLOUD_URL = "https://handdowndrive.com"
# Turn on in a release once the website can answer (it needs its own Anthropic key, `deploy.py ai`). While it is off the
# page doesn't offer it, so nobody picks something that can only say "not yet".
CLOUD_OPEN = False
CLOUD_TIMEOUT = 120
OWN_KEY_TIMEOUT = 180
TRIES = 3              # a busy or unreachable service is asked again this many times, then the event waits
GIVE_UP_AFTER = 4      # events in a row that fail: stop and say why, instead of failing every event
URLOPEN = None         # tests put a fake urlopen here

_lock = threading.Lock()
RUNNER: "AITagger | None" = None


# ------------------------------------------------------------------ settings (this computer only)
def _raw() -> dict:
    s = paths.settings().get("ai_tags")
    return s if isinstance(s, dict) else {}


def _save(update: dict) -> None:
    with _lock:
        s = paths.settings()
        cur = s.get("ai_tags") if isinstance(s.get("ai_tags"), dict) else {}
        cur.update(update)
        s["ai_tags"] = {k: v for k, v in cur.items() if v not in (None, "")}
        paths.save_settings(s)


def providers() -> list[str]:
    """The ways on offer, the first one being the default."""
    return [p for p in PROVIDERS if p != "cloud" or CLOUD_OPEN]


def provider() -> str:
    p = _raw().get("provider")
    ways = providers()
    return p if p in ways else ways[0]


def model() -> str:
    return _raw().get("model") or ai_prompt.DEFAULT_MODEL


def api_key() -> str:
    return _raw().get("api_key") or ""


def mask(key: str) -> str:
    return f"{key[:7]}…{key[-4:]}" if len(key) > 14 else ("…" if key else "")


def cloud_url() -> str:
    if not getattr(sys, "frozen", False):
        env = (os.environ.get("KINSHELF_AI_CLOUD_URL") or "").strip()
        if env:
            return env.rstrip("/")
    return licensing.site_url() or CLOUD_URL


def agent() -> dict:
    """When somebody last copied the prompt for their own agent, for which library, and how many events it was for."""
    a = _raw().get("agent")
    return a if isinstance(a, dict) else {}


def save_agent(a: dict) -> None:
    _save({"agent": a})


def consented(p: str) -> bool:
    return bool((_raw().get("consent") or {}).get(p))


def settings_view() -> dict:
    """What the page shows. The API key itself never goes back to the page, only its first and last letters."""
    key = api_key()
    lic = licensing.status()
    return {
        "provider": provider(), "providers": providers(), "model": model(),
        "default_model": ai_prompt.DEFAULT_MODEL, "has_key": bool(key), "key_hint": mask(key),
        "consent": {p: consented(p) for p in ("cloud", "own_key")},
        "has_product_key": bool(lic.get("key")) and not (lic.get("key") or {}).get("revoked"),
        "unlocked": lic.get("unlocked"), "buy_url": lic.get("buy_url"),
        "job": RUNNER.status() if RUNNER else None,
    }


def save_settings(body: dict) -> dict:
    """Change the way, the model or the key; ``agree`` records that the family saw what leaves the computer."""
    upd: dict = {}
    if "provider" in body:
        if body["provider"] not in providers():
            raise ValueError("Select one of the ways on the page.")
        upd["provider"] = body["provider"]
    if "model" in body:
        m = str(body.get("model") or "").strip()
        if m and (len(m) > 80 or not all(ch.isalnum() or ch in "-._:@" for ch in m)):
            raise ValueError("That doesn't look like the name of an AI model.")
        upd["model"] = m
    if "api_key" in body:
        k = "".join(str(body.get("api_key") or "").split())
        if k and not k.startswith("sk-ant-"):
            raise ValueError("An Anthropic API key starts with sk-ant-. Copy the whole key.")
        upd["api_key"] = k
    if body.get("remove_key"):
        upd["api_key"] = ""
    if body.get("agree") in ("cloud", "own_key"):
        upd["consent"] = {**(_raw().get("consent") or {}), body["agree"]: now()}
    if upd:
        _save(upd)
    return settings_view()


# ------------------------------------------------------------------ what gets sent
def pending_events(lib: Library) -> list:
    """Untagged events with at least one live photo that no tag file answers yet."""
    c = lib.conn()
    answered = claude_tags.answered_event_ids(lib)
    rows = c.execute(
        "SELECT e.* FROM events e WHERE e.status='untagged' AND EXISTS (SELECT 1 FROM photos p WHERE p.event_id=e.id"
        " AND p.kind!='document' AND p.status NOT IN ('missing','archived')) ORDER BY e.start_at").fetchall()
    return [r for r in rows if r["id"] not in answered]


def preview(lib: Library) -> dict:
    """For the confirmation: how much would be sent, and what."""
    evs = pending_events(lib)
    ids = [e["id"] for e in evs]
    photos = 0
    c = lib.conn()
    for k in range(0, len(ids), 500):
        chunk = ids[k:k + 500]
        photos += c.execute("SELECT COUNT(*) FROM photos WHERE status NOT IN ('missing','archived') AND kind!='document' AND event_id IN (%s)"
                            % ",".join("?" * len(chunk)), chunk).fetchone()[0]
    return {"events": len(evs), "photos": photos,
            "sends": ["small previews (about 512 pixels)", "folder and file names", "dates",
                      "where a photo was taken, when the photo file says so (its GPS location)",
                      "tags you already have", "stories you wrote", "names and birth dates of people already tagged",
                      "places you named with This is…"],
            "never": ["your full-size photos or videos", "hidden or archived photos", "faces for recognition",
                      "anything else on this computer"]}


def _people_in(lib: Library, ctx_photos: list) -> dict:
    names = {t.split("/", 1)[1] for p in ctx_photos for t in p.get("tags") or [] if t.startswith("People/")}
    if not names:
        return {}
    c = lib.conn()
    out = {}
    for r in c.execute("SELECT name, birth_date FROM people WHERE name IN (%s)" % ",".join("?" * len(names)), sorted(names)):
        out[r["name"]] = r["birth_date"]
    return out


def event_context(lib: Library, ev) -> tuple[dict, list]:
    """The event as the prompt sees it, and its photos' preview files (n -> thumb path). Never a document: a letter or a tax
    form in the same folder isn't part of the event, and its name goes nowhere."""
    c = lib.conn()
    rows = c.execute(
        "SELECT id, path, taken_at, date_source, thumb, lat, lon, kind FROM photos WHERE event_id=?"
        " AND kind!='document' AND status NOT IN ('missing','archived') ORDER BY taken_at, id", (ev["id"],)).fetchall()
    photos, thumbs = [], {}
    for n, p in enumerate(rows, 1):
        photos.append({k: v for k, v in {
            "n": n, "path": p["path"], "taken_at": p["taken_at"], "date_source": p["date_source"],
            "gps": [p["lat"], p["lon"]] if p["lat"] is not None else None, "kind": p["kind"] or "photo",
            "tags": [f"{t['grp']}/{t['name']}" for t in lib.photo_tags(p["id"]) if t["status"] != "rejected"],
            "stories": [s["body"] for s in lib.stories("photo", p["path"])],
        }.items() if v not in (None, [], "")})
        if p["thumb"]:
            thumbs[n] = os.path.join(lib.lib_dir, *p["thumb"].split("/"))
    known = [{k: pl.get(k) for k in ("name", "tag", "years", "visual_cues") if pl.get(k)}
             for pl in claude_tags.load_known_places(lib).get("places", [])][:200]
    ctx = {"event_id": ev["id"], "mode": "event", "folder": ev["folder"], "start": ev["start_at"], "end": ev["end_at"],
           "photo_count": len(photos), "stories": [s["body"] for s in lib.stories("event", str(ev["id"]))],
           "people": _people_in(lib, photos), "known_places": known, "photos": photos}
    return ctx, thumbs


def _image(path: str) -> dict | None:
    try:
        with open(path, "rb") as f:
            data = f.read(ai_prompt.MAX_IMAGE_BYTES * 4)
    except OSError:
        return None
    if len(data) > ai_prompt.MAX_IMAGE_BYTES or not data.startswith(b"\xff\xd8"):
        try:
            from PIL import Image

            im = Image.open(io.BytesIO(data))
            im.thumbnail((512, 512))
            buf = io.BytesIO()
            im.convert("RGB").save(buf, "JPEG", quality=80)
            data = buf.getvalue()
        except Exception:
            return None
    return {"media_type": "image/jpeg", "data": base64.b64encode(data).decode("ascii")}


def requests_for(ctx: dict, thumbs: dict) -> list[tuple[dict, list]]:
    """One request for a small event. A big one: the first request sees previews spread over the whole event
    and names it; the rest only tag their photos."""
    with_preview = [p["n"] for p in ctx["photos"] if p["n"] in thumbs]
    size = ai_prompt.MAX_IMAGES
    if len(with_preview) <= size:
        groups = [with_preview]
    else:
        step = len(with_preview) / size
        first = sorted({with_preview[int(i * step)] for i in range(size)})
        rest = [n for n in with_preview if n not in set(first)]
        groups = [first] + [rest[i:i + size] for i in range(0, len(rest), size)]
    out = []
    for i, group in enumerate(groups):
        sub = dict(ctx)
        if i:
            sub["mode"] = "photos"
            sub["photos"] = [p for p in ctx["photos"] if p["n"] in set(group)]
        images = []
        for n in group:
            im = _image(thumbs[n])
            if im:
                images.append({"n": n, **im})
        out.append((sub, images))
    return out


# ------------------------------------------------------------------ asking
def _urlopen():
    return URLOPEN or urllib.request.urlopen


def ask_own_key(ctx: dict, images: list, key: str, model_id: str) -> dict:
    body = ai_prompt.build_request(ctx, images, model=model_id)
    resp = ai_prompt.post_messages(key, body, timeout=OWN_KEY_TIMEOUT, urlopen=_urlopen())
    return ai_prompt.to_tag_file(ai_prompt.read_reply(resp), ctx, written_by="ai-own-key")


def ask_cloud(ctx: dict, images: list, product_key: str) -> dict:
    url = cloud_url() + "/api/tag"
    req = urllib.request.Request(url, data=json.dumps({"context": ctx, "images": images}).encode("utf-8"), method="POST",
                                 headers={"Content-Type": "application/json", "Authorization": "Bearer " + product_key,
                                          "User-Agent": "HandDownDrive"})
    try:
        with _urlopen()(req, timeout=CLOUD_TIMEOUT) as r:
            data = json.loads(r.read(20_000_000))
    except urllib.error.HTTPError as e:
        try:
            msg = json.loads(e.read(100_000)).get("error") or ""
        except (ValueError, AttributeError, OSError):
            msg = ""
        if e.code == 404 and msg.strip(" .").lower() in ("", "not found"):
            msg = "Hand-Down Drive cloud isn't available yet."
        raise AIError(msg or "Hand-Down Drive cloud can't answer right now. Try again later.", e.code,
                      retry=e.code in (429, 500, 502, 503, 504))
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise AIError("Couldn't reach Hand-Down Drive cloud. Check the internet connection and try again later.", 0, retry=True) from e
    tags = data.get("tags") if isinstance(data, dict) else None
    if not isinstance(tags, dict):
        raise AIError("Hand-Down Drive cloud sent an answer this version can't read. Check for a newer version in Manage › Settings and help › Updates.", 200)
    return tags


def merge(files: list[dict]) -> dict:
    out = {"version": 1, "generated": now(), "written_by": files[0].get("written_by", "ai") if files else "ai",
           "events": [], "photos": []}
    for f in files:
        out["events"] += f.get("events") or []
        out["photos"] += f.get("photos") or []
    return out


class CantRun(Exception):
    pass


def check_ready(p: str) -> str:
    """The key the way needs, or CantRun with what to do."""
    if p == "files":
        raise CantRun("Your own AI agent does this. Copy the prompt under Manage › People and tags › AI tags and paste it into your agent.")
    if p == "own_key":
        if not api_key():
            raise CantRun("Paste an Anthropic API key first.")
        return api_key()
    lic = licensing.status()
    key = licensing.current_key()
    if not key or not lic.get("key") or (lic.get("key") or {}).get("revoked"):
        raise CantRun("Hand-Down Drive cloud comes with a product key. Add yours in Manage › Settings and help › Product key, "
                      "or select another way.")
    return key


# ------------------------------------------------------------------ the job
class AITagger:
    """Tags every waiting event, one at a time. Stop and start again carries on where it was."""

    def __init__(self, lib: Library, way: str, key: str, model_id: str, busy=lambda: False):
        self.lib = Library(lib.drive_root, lib.lib_dir)
        self.way, self.key, self.model = way, key, model_id
        self.stop = threading.Event()
        self.ctl = jobs.Job("aitags", "AI Tags", stop=self.stop, busy=busy, unit="events")
        self.thread = threading.Thread(target=self._run, name="ai-tags", daemon=True)
        self.state = "starting"
        self.done = self.total = self.skipped = 0
        self.applied = self.review = 0
        self.message = ""
        self.error_id = None

    def start(self) -> "AITagger":
        jobs.register(self.ctl)
        self.thread.start()
        return self

    def running(self) -> bool:
        return self.thread.is_alive()

    def halt(self) -> None:
        self.ctl.halt()

    def status(self) -> dict:
        st = self.ctl.status()
        st.update(way=self.way, events_done=self.done, events_total=self.total, skipped=self.skipped,
                  applied=self.applied, review=self.review, message=self.message, error_id=self.error_id,
                  state=self.state if self.state in ("done", "stopped", "failed") else st["state"])
        return st

    def _ask(self, ctx: dict, images: list) -> dict:
        if self.way == "own_key":
            return ask_own_key(ctx, images, self.key, self.model)
        return ask_cloud(ctx, images, self.key)

    def _ask_patiently(self, ctx: dict, images: list) -> dict:
        for attempt in range(TRIES):
            try:
                return self._ask(ctx, images)
            except AIError as e:
                if not e.retry or attempt == TRIES - 1:
                    raise
                self.ctl.detail = f"{e} (trying again)"
                if self.stop.wait(5 * (attempt + 1) ** 2):
                    raise jobs.Stopped()
        raise AssertionError("unreachable")

    def _one(self, ev) -> None:
        ctx, thumbs = event_context(self.lib, ev)
        if not ctx["photos"]:
            return
        files = []
        for sub, images in requests_for(ctx, thumbs):
            if not self.ctl.checkpoint():
                raise jobs.Stopped()
            files.append(self._ask_patiently(sub, images))
        if self.stop.is_set():  # stopped (or the app is updating) while the last answer came: write nothing
            raise jobs.Stopped()
        data = merge(files)
        name = f"ai-{self.way.replace('_', '-')}-{time.strftime('%Y%m%d-%H%M%S')}-e{ev['id']}.json"
        paths.write_json(os.path.join(self.lib.lib_dir, "claude-tags", name), data)
        r = claude_tags.import_batch(self.lib, data)
        c = self.lib.conn()
        c.execute("INSERT OR REPLACE INTO imports(filename, imported_at, summary) VALUES (?,?,?)",
                  (name, now(), json.dumps(r)))
        c.commit()
        self.applied += r.get("applied", 0)
        self.review += r.get("review", 0)

    def _run(self) -> None:
        fails = 0
        try:
            events = pending_events(self.lib)
            self.total = len(events)
            self.state = "working"
            self.ctl.progress(0, self.total, "")
            for ev in events:
                if not self.ctl.checkpoint():
                    break
                self.ctl.detail = ev["folder"] or ""
                try:
                    self._one(ev)
                    fails = 0
                except jobs.Stopped:
                    break
                except AIError as e:
                    if e.status in (401, 402, 403):  # the key: every other event would fail the same way
                        self.message = str(e)
                        self.error_id = diag.record("AI tags", e)
                        self.state = "failed"
                        break
                    fails += 1
                    self.skipped += 1
                    self.message = str(e)
                    if fails >= GIVE_UP_AFTER:
                        self.error_id = diag.record("AI tags", e)
                        self.message = f"Stopped after {diag.n_of(fails, 'event')} in a row didn't work: {e}"
                        self.state = "failed"
                        break
                except Exception as e:  # a bad preview or a locked catalog: skip this event, keep going
                    fails += 1
                    self.skipped += 1
                    self.error_id = diag.record(f"AI tags (event {ev['id']})", e)
                    self.message = f"An event was skipped. {diag.plain(e)}"
                    if fails >= GIVE_UP_AFTER:
                        self.state = "failed"
                        break
                self.done += 1
                self.ctl.progress(self.done, self.total)
            if self.state != "failed":
                state = "stopped" if self.stop.is_set() else "done"
                if state == "done" and not self.total:
                    self.message = "Every event already has tags."
                elif state == "done":
                    # what the page over there says too (it counts every photo of an event-wide suggestion)
                    left = claude_tags.review_count(self.lib.conn())
                    self.message = (f"Tagged {diag.n_of(self.done - self.skipped, 'event')}: {diag.n_of(self.applied, 'tag')} added, "
                                    f"{left:,} waiting under AI suggestions."
                                    + (f" {self.skipped} skipped. Press Start tagging to try again." if self.skipped else ""))
                self.state = state  # last: a page that hears "done" doesn't ask again, so the words have to be there
        except Exception as e:
            self.error_id = diag.record("AI tags", e)
            self.message = diag.plain(e)
            self.state = "failed"
        finally:
            self.ctl.finish(self.state, self.message or None)
            self.lib.close()


def start(lib: Library, busy=lambda: False, paused: bool = False) -> dict:
    """Start tagging with the chosen way (after the family agreed to what leaves the computer)."""
    global RUNNER
    way = provider()
    key = check_ready(way)
    if not consented(way):
        raise CantRun("Read what leaves this computer and agree first.")
    with _lock:
        if RUNNER and RUNNER.running():
            return RUNNER.status()
        RUNNER = AITagger(lib, way, key, model(), busy=busy)
        if paused:
            RUNNER.ctl.pause()
        RUNNER.start()
        return RUNNER.status()


def halt() -> None:
    """The library closes, another drive opens or the app updates: stop between events (the finished ones stay)."""
    r = RUNNER
    if r and r.running():
        r.halt()


def stop_and_wait(timeout: float = 10) -> None:
    r = RUNNER
    if r:
        r.halt()
        if r.thread.is_alive():
            r.thread.join(timeout)

"""AI tags: places, events, activities and things, three ways (docs/ai-tags.md).

* ``cloud``   Hand-Down Drive cloud: the app sends small previews and what the library knows about them to the website
              (POST <site>/api/tag), authorized by the product key. A plan comes with a number of photos. Recommended.
* ``own_key`` Bring your own AI: the family pastes an Anthropic API key and the app asks the Messages API itself.
* ``files``   Your own AI agent: the page gives one prompt to copy (agent_prompt.py), and the agent reads the work list and
              writes tag files (claude_tags.py). Any agent that follows docs/claude-tags-format.md works, on a schedule too.

The first two begin with a try of one event (``Try``): its answer is only shown, and kept or thrown away. The rest can't be
started before somebody kept one (the family asked for this: see what comes out before the photos of the plan are spent).
Then they run as an ``AITagger`` job: a few events at a time, each answer written to ``claude-tags/`` as an ordinary
tag file (so ``claude_tags.answered_event_ids`` skips it next time, hiding a photo scrubs it, and a scheduled agent
sees it as done) and imported at once with ``claude_tags.import_batch``. Confident tags are applied, the rest go to
Review, exactly as for an agent's files. Only live photos are ever sent (never archived, missing or hidden ones).

The choice, the model and the pasted API key live in this computer's settings.json (``ai_tags``), never on the drive:
a copy of the drive handed down carries the photos and their tags, not the key.
"""
from __future__ import annotations

import base64
import glob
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
CLOUD_OPEN = True      # off: the page doesn't offer it
CLOUD_TIMEOUT = 120
OWN_KEY_TIMEOUT = 180
TRIES = 4              # a busy or unreachable service is asked again this many times (over a minute), then the event waits
USED_UP = (402, 423)   # the plan's photos are used up, or the cloud is closed for now: nothing is broken
GIVE_UP_AFTER = 4      # events in a row that fail: stop and say why, instead of failing every event
LIST_MOST = 100        # photos of a big event listed for the AI beside the ones it sees: enough to name it and tell its dates
WORDS_MOST = 100_000   # letters about the photos in one request
CONSENT = {"cloud": "cloud-bedrock", "own_key": "own_key"}   # another name asks again, when more leaves or it goes elsewhere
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
    return bool((_raw().get("consent") or {}).get(CONSENT[p]))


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
        upd["consent"] = {**(_raw().get("consent") or {}), CONSENT[body["agree"]]: now()}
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


def _previews_in(lib: Library, events: list) -> dict[int, int]:
    """How many photos of each event have a preview to send."""
    ids = [e["id"] for e in events]
    out = {}
    for k in range(0, len(ids), 500):
        chunk = ids[k:k + 500]
        out.update(tuple(r) for r in lib.conn().execute(
            "SELECT event_id, COUNT(*) FROM photos WHERE status NOT IN ('missing','archived') AND kind!='document' AND thumb IS NOT NULL"
            " AND event_id IN (%s) GROUP BY event_id" % ",".join("?" * len(chunk)), chunk))
    return out


def preview(lib: Library) -> dict:
    """For the page and the confirmation: how much would be sent, and what."""
    evs = pending_events(lib)
    return {"events": len(evs), "photos": sum(_previews_in(lib, evs).values()),
            "sends": ["small previews (about 512 pixels)", "folder and file names", "dates",
                      "roughly where a photo was taken (its GPS location, to about 1 km)",
                      "tags you already have", "stories you wrote", "names of people already tagged, and the year they were born",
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
        out[r["name"]] = str(r["birth_date"] or "")[:4]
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
            "gps": [round(p["lat"], 2), round(p["lon"], 2)] if p["lat"] is not None else None, "kind": p["kind"] or "photo",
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


def _spread(items: list, n: int) -> list:
    """n of them, evenly over the whole list."""
    return items if len(items) <= n else [items[int(i * len(items) / n)] for i in range(n)]


def _fit(ctx: dict) -> dict:
    """Fewer known places when there is too much to read: the photos and their stories come first."""
    while ctx.get("known_places") and len(json.dumps(ctx)) > WORDS_MOST:
        ctx = {**ctx, "known_places": ctx["known_places"][:len(ctx["known_places"]) // 2]}
    return ctx


def together(lib: Library, events: list) -> tuple[dict, dict]:
    """Several small events as one request ("several" in ai_prompt.py): their photos are numbered on, each with its event."""
    ctx = {"mode": "several", "events": [], "people": {}, "known_places": [], "photos": []}
    thumbs: dict[int, str] = {}
    for ev in events:
        one, files = event_context(lib, ev)
        if not one["photos"]:
            continue
        first = len(ctx["photos"])
        ctx["events"].append({k: one[k] for k in ("event_id", "folder", "start", "end", "photo_count", "stories")})
        ctx["people"].update(one["people"])
        ctx["known_places"] = one["known_places"]
        ctx["photos"] += [{**p, "n": first + p["n"], "event_id": one["event_id"]} for p in one["photos"]]
        thumbs.update({first + n: f for n, f in files.items()})
    return ctx, thumbs


def _images(numbers: list, thumbs: dict) -> list:
    return [{"n": n, **im} for n in numbers if (im := _image(thumbs[n]))]


def requests_for(ctx: dict, thumbs: dict, first_look: bool = False) -> list[tuple[dict, list]]:
    """One request for a small event. A big one: the first request sees previews spread over the whole event
    and names it; the rest only tag their photos. first_look: only that first one."""
    with_preview = [p["n"] for p in ctx["photos"] if p["n"] in thumbs]
    size = ai_prompt.MAX_IMAGES
    first = _spread(with_preview, size)
    rest = [] if first_look else [n for n in with_preview if n not in set(first)]
    listed = set(first) | {p["n"] for p in _spread(ctx["photos"], LIST_MOST)}
    out = [(_fit({**ctx, "photos": [p for p in ctx["photos"] if p["n"] in listed]}), _images(first, thumbs))]
    for i in range(0, len(rest), size):
        group = rest[i:i + size]
        out.append((_fit({**ctx, "mode": "photos", "photos": [p for p in ctx["photos"] if p["n"] in set(group)]}), _images(group, thumbs)))
    return out


# ------------------------------------------------------------------ asking
def _urlopen():
    return URLOPEN or urllib.request.urlopen


def ask_own_key(ctx: dict, images: list, key: str, model_id: str) -> dict:
    body = ai_prompt.build_request(ctx, images, model=model_id)
    resp = ai_prompt.post_messages(key, body, timeout=OWN_KEY_TIMEOUT, urlopen=_urlopen())
    return ai_prompt.to_tag_file(ai_prompt.read_reply(resp), ctx, written_by="ai-own-key")


def _cloud(path: str, product_key: str, body: dict, timeout: float) -> dict:
    req = urllib.request.Request(cloud_url() + path, data=json.dumps(body).encode("utf-8"), method="POST",
                                 headers={"Content-Type": "application/json", "Authorization": "Bearer " + product_key,
                                          "User-Agent": "HandDownDrive"})
    try:
        with _urlopen()(req, timeout=timeout) as r:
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
    return data if isinstance(data, dict) else {}


def cloud_left(product_key: str) -> dict:
    """{open, used, limit, left}: the photos this plan has left. Nothing about the library is sent."""
    return _cloud("/api/tag/left", product_key, {}, 20)


def ask_cloud(ctx: dict, images: list, product_key: str) -> dict:
    tags = _cloud("/api/tag", product_key, {"context": ctx, "images": images}, CLOUD_TIMEOUT).get("tags")
    if not isinstance(tags, dict):
        raise AIError("Hand-Down Drive cloud sent an answer this version can't read. Check for a newer version in Manage › Settings and help › Updates.", 200)
    return tags


def ask(way: str, ctx: dict, images: list, key: str, model_id: str) -> dict:
    return ask_own_key(ctx, images, key, model_id) if way == "own_key" else ask_cloud(ctx, images, key)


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
        raise CantRun("Your own AI agent does this. Copy the prompt under Manage › Family, events and tags › AI tags and paste it into your agent.")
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


def save_answer(lib: Library, way: str, name: str, data: dict) -> dict:
    """Write an answer as a tag file and bring it in."""
    name = f"ai-{way.replace('_', '-')}-{time.strftime('%Y%m%d-%H%M%S')}-{name}.json"
    paths.write_json(os.path.join(lib.lib_dir, "claude-tags", name), data)
    r = claude_tags.import_batch(lib, data)
    c = lib.conn()
    c.execute("INSERT OR REPLACE INTO imports(filename, imported_at, summary) VALUES (?,?,?)", (name, now(), json.dumps(r)))
    c.commit()
    return r


# ------------------------------------------------------------------ one event first
_TRY: dict | None = None        # the answer on the page, in memory only: {lib_dir, way, event_id, tags, whole}
_trying = threading.Lock()


def checked(lib: Library, way: str) -> bool:
    """Has somebody seen what this way makes of one event of this library, and kept it?"""
    return bool(lib.meta_get("ai_checked_" + way, "")) or bool(
        glob.glob(os.path.join(glob.escape(lib.lib_dir), "claude-tags", f"ai-{way.replace('_', '-')}-*.json")))


def _event_photos(lib: Library, event_id: int) -> list:
    return lib.conn().execute(
        "SELECT id, path, filename, taken_at, kind, thumb FROM photos WHERE event_id=? AND kind!='document' AND thumb IS NOT NULL"
        " AND status NOT IN ('missing','archived') ORDER BY taken_at, id", (event_id,)).fetchall()


def _show(lib: Library, event_id: int) -> dict | None:
    ev = lib.conn().execute("SELECT * FROM events WHERE id=?", (event_id,)).fetchone()
    photos = _event_photos(lib, event_id) if ev else []
    if not photos:
        return None
    return {"event_id": ev["id"], "folder": ev["folder"], "start": ev["start_at"], "end": ev["end_at"], "photo_count": len(photos),
            "photos": [dict(p) for p in _spread(photos, ai_prompt.MAX_IMAGES)]}


def pick(lib: Library, skip: set[int]) -> dict:
    """An event to try: a small one with a good number of photos, so that one request shows everything. skip: seen already."""
    evs = pending_events(lib)
    n = _previews_in(lib, evs)
    size = ai_prompt.MAX_IMAGES
    ids = [e["id"] for e in evs if n.get(e["id"])]
    fresh = [i for i in ids if i not in skip] or ids
    best = max(fresh, key=lambda i: (n[i] <= size, n[i] if n[i] <= size else -n[i]), default=None)
    return {"events": len(evs), "photos": sum(n.values()), "event": _show(lib, best) if best else None, "more": len(ids) > 1}


def _answer_view(lib: Library, t: dict) -> dict | None:
    """What the AI said, for the page: each tag, and whether it goes on by itself or is asked about first."""
    show = _show(lib, t["event_id"])
    if not show:
        return None
    ev = next(iter(t["tags"].get("events") or []), {})
    sure = claude_tags.AUTO_APPLY

    def tag(group, name, conf):
        return {"group": group, "name": name, "sure": conf >= sure}
    about = [tag("Events", o["name"], o.get("confidence", 0.8)) for o in ev.get("occasions") or []]
    about += [tag("Setting", x.strip(), 0) for x in (ev.get("general_place") or "").replace(",", ";").split(";") if x.strip()]
    said = {p["path"]: p for p in t["tags"].get("photos") or []}
    for p in show["photos"]:
        p["tags"] = [tag(x["group"], x["name"], x.get("confidence", 0.7)) for x in (said.get(p["path"]) or {}).get("tags") or []]
    return {**show, "way": t["way"], "about": about, "evidence": ev.get("evidence") or "",
            "name": tag("Events", ev["name"], ev.get("name_confidence", 0)) if ev.get("name") else None,
            "place": tag("Places", ev["place"], ev.get("place_confidence", 0)) if ev.get("place") else None}


def try_view(lib: Library, skip: set[int] = frozenset()) -> dict:
    """The page's start: an answer that is still waiting for a yes or no, else an event to try."""
    t = _TRY
    if t and (t["lib_dir"] != lib.lib_dir or t["way"] != provider()):
        t = None
    return {"checked": checked(lib, provider()) if provider() != "files" else True,
            "answer": _answer_view(lib, t) if t else None, **pick(lib, skip)}


def _ready(way: str) -> str:
    key = check_ready(way)
    if not consented(way):
        raise CantRun("Read what leaves this computer and agree first.")
    return key


def try_one(lib: Library, event_id: int) -> dict:
    """Ask about one event and only show the answer."""
    global _TRY
    way = provider()
    key = _ready(way)
    if RUNNER and RUNNER.running():
        raise CantRun("AI tags are being added already.")
    ev = next((e for e in pending_events(lib) if e["id"] == event_id), None)
    if not ev:
        raise CantRun("This event has tags by now. Select another one.")
    if not _trying.acquire(blocking=False):
        raise CantRun("The AI is still looking at an event.")
    try:
        ctx, thumbs = event_context(lib, ev)
        reqs = requests_for(ctx, thumbs)
        for attempt in range(2):
            try:
                tags = ask(way, *reqs[0], key, model())
                break
            except AIError as e:
                if not e.retry or attempt:
                    raise CantRun(str(e)) from e
                time.sleep(3)
        _TRY = {"lib_dir": lib.lib_dir, "way": way, "event_id": event_id, "tags": tags, "whole": len(reqs) == 1}
        return try_view(lib)
    finally:
        _trying.release()


def try_done(lib: Library, keep: bool, rest: bool, busy=lambda: False) -> dict:
    """Keep the answer (and tag the rest), or throw it away. Nothing was saved before this."""
    global _TRY
    t, _TRY = _TRY, None
    if not keep or not t or t["lib_dir"] != lib.lib_dir:
        if keep:
            raise CantRun("That answer is gone. Try the event again.")
        return {}
    live = {p["path"] for p in _event_photos(lib, t["event_id"])}   # one that was hidden meanwhile leaves no trace
    tags = {**t["tags"], "photos": [p for p in t["tags"].get("photos") or [] if p.get("path") in live]}
    lib.meta_set("ai_checked_" + t["way"], now())
    seed = {}
    if rest and not t["whole"]:   # a big event: the job goes on with it, and saves all of it together
        seed = {t["event_id"]: tags}
    elif live:
        save_answer(lib, t["way"], f"e{t['event_id']}", tags)
    return start(lib, busy=busy, seed=seed) if rest else {}


# ------------------------------------------------------------------ the job
class AITagger:
    """Tags every waiting event. Stop and start again carries on where it was."""

    def __init__(self, lib: Library, way: str, key: str, model_id: str, busy=lambda: False, seed: dict | None = None):
        self.lib = Library(lib.drive_root, lib.lib_dir)
        self.way, self.key, self.model = way, key, model_id
        self.seed = seed or {}      # event id -> the answer to its first request, when that was the try
        self.first_look = False     # the plan has fewer photos left than are waiting: a look at every event comes first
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

    def _ask_patiently(self, ctx: dict, images: list) -> dict:
        for attempt in range(TRIES):
            try:
                return ask(self.way, ctx, images, self.key, self.model)
            except AIError as e:
                if not e.retry or attempt == TRIES - 1:
                    raise
                self.ctl.detail = f"{e} (trying again)"
                if self.stop.wait(5 * (attempt + 1) ** 2):
                    raise jobs.Stopped()
        raise AssertionError("unreachable")

    def _save(self, name: str, data: dict) -> None:
        if self.stop.is_set():  # stopped (or the app is updating) while the last answer came: write nothing
            raise jobs.Stopped()
        r = save_answer(self.lib, self.way, name, data)
        self.applied += r.get("applied", 0)
        self.review += r.get("review", 0)

    def _one(self, ev) -> None:
        ctx, thumbs = event_context(self.lib, ev)
        if not ctx["photos"]:
            return
        files = []
        for i, (sub, images) in enumerate(requests_for(ctx, thumbs, self.first_look)):
            if not self.ctl.checkpoint():
                raise jobs.Stopped()
            files.append(self.seed[ev["id"]] if not i and ev["id"] in self.seed else self._ask_patiently(sub, images))
        self._save(f"e{ev['id']}", merge(files))

    def _several(self, events: list) -> None:
        if len(events) > 1:
            ctx, thumbs = together(self.lib, events)
            if len(json.dumps(ctx)) <= WORDS_MOST and len(ctx["events"]) > 1:
                try:
                    self._save(f"e{events[0]['id']}-{events[-1]['id']}", self._ask_patiently(ctx, _images(sorted(thumbs), thumbs)))
                    return
                except AIError as e:
                    if e.status != 422:
                        raise       # 422: no tags for these together, perhaps because of one of them
        for ev in events:
            try:
                self._one(ev)
            except AIError as e:
                if e.status != 422 or len(events) == 1:
                    raise
                self.skipped += 1       # this one goes without; the others beside it still get their tags
                self.message = str(e)

    def _parts(self, events: list) -> list[list]:
        """What is asked together: small events after one another, until a request is full. With an own key every event is asked
        about by itself. The event that was tried comes first."""
        events = sorted(events, key=lambda e: e["id"] not in self.seed)
        n = _previews_in(self.lib, events)
        size = ai_prompt.MAX_IMAGES
        out, room = [], 0
        for ev in events:
            k = n.get(ev["id"], 0)
            small = self.way == "cloud" and k and ev["photo_count"] <= 2 * size and ev["id"] not in self.seed
            if small and k <= room and len(out[-1]) < size:
                out[-1].append(ev)
                room -= k
            else:
                out.append([ev])
                room = size - k if small else 0
        if self.way == "cloud":
            left = cloud_left(self.key)
            if not left.get("open"):
                raise AIError("Hand-Down Drive cloud is switched off for a moment. Your tags so far are safe. Try again later.", 423)
            self.first_look = sum(n.values()) > left.get("left", 0)
        return out

    def _run(self) -> None:
        fails = 0
        try:
            events = pending_events(self.lib)
            self.total = len(events)
            self.state = "working"
            self.ctl.progress(0, self.total, "")
            for part in self._parts(events) if events else []:
                if not self.ctl.checkpoint():
                    break
                self.ctl.detail = part[0]["folder"] or ""
                try:
                    self._several(part)
                    fails = 0
                except jobs.Stopped:
                    break
                except AIError as e:
                    if e.status in USED_UP:
                        raise
                    if e.status in (401, 403):  # the key: every other event would fail the same way
                        self.message = str(e)
                        self.error_id = diag.record("AI tags", e)
                        self.state = "failed"
                        break
                    fails += 1
                    self.skipped += len(part)
                    self.message = str(e)
                    if fails >= GIVE_UP_AFTER:
                        self.error_id = diag.record("AI tags", e)
                        self.message = f"Stopped after {diag.n_of(fails, 'event')} in a row didn't work: {e}"
                        self.state = "failed"
                        break
                except Exception as e:  # a bad preview or a locked catalog: skip this event, keep going
                    fails += 1
                    self.skipped += len(part)
                    self.error_id = diag.record(f"AI tags (event {part[0]['id']})", e)
                    self.message = f"An event was skipped. {diag.plain(e)}"
                    if fails >= GIVE_UP_AFTER:
                        self.state = "failed"
                        break
                self.done += len(part)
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
                                    + (f" In big events the AI looked at {ai_prompt.MAX_IMAGES} photos, because your plan has fewer photos left than your library."
                                       if self.first_look else "")
                                    + (f" {self.skipped} skipped. Press Tag the rest to try again." if self.skipped else ""))
                self.state = state  # last: a page that hears "done" doesn't ask again, so the words have to be there
        except AIError as e:   # the plan's photos are used up, or the cloud can't be asked at all
            calm = e.status in USED_UP
            self.message = str(e)
            self.error_id = None if calm else diag.record("AI tags", e)
            self.state = "stopped" if calm else "failed"
        except Exception as e:
            self.error_id = diag.record("AI tags", e)
            self.message = diag.plain(e)
            self.state = "failed"
        finally:
            self.ctl.finish(self.state, self.message or None)
            self.lib.close()


def start(lib: Library, busy=lambda: False, paused: bool = False, seed: dict | None = None) -> dict:
    """Tag the rest with the chosen way, after the family agreed to what leaves the computer and kept the answer for one event."""
    global RUNNER
    way = provider()
    key = _ready(way)
    if not checked(lib, way):
        raise CantRun("Try one event first, under Manage › Family, events and tags › AI tags. Then you can tag the rest.")
    with _lock:
        if RUNNER and RUNNER.running():
            return RUNNER.status()
        RUNNER = AITagger(lib, way, key, model(), busy=busy, seed=seed)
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

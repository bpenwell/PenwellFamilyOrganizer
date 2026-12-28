"""Hand-Down Drive cloud: AI tags for people with a product key (docs/ai-tags.md, "Hand-Down Drive cloud").

  POST /api/tag         {context, images} -> {tags, used, limit, left}   Authorization: Bearer <product key>
  POST /api/tag/left    {} -> {open, used, limit, left}                  the same header: what the app says before anything is sent
  GET  /api/tag/check   {open, works, asks, model, at, why}                           does the AI answer? Tries one made-up picture now and then

A plan comes with a number of photos (tiers.json `ai_photos`), shared by everybody on it. The photos of a request are set aside
before the AI is asked and given back when it fails. Behind that number stands an amount of money for each plan and for the whole service,
counted from what the AI really used, failed tries too. Previews, names and answers are never saved and never logged.
"""
import json
import time

from . import ai_prompt, licence
from .anthropic_api import Anthropic, KeyInSSM
from .bedrock import Bedrock
from .open_models import OpenModel

MAX_BODY = 4_500_000        # Lambda refuses 6 MB
MAX_WORDS = 120_000         # letters of context in one request: keeps it far from the price for long ones
A_MINUTE = 12               # requests a minute for one key
CHECK_EVERY = 6 * 3600      # seconds a good self check counts
CHECK_AGAIN = 60            # and after a bad one
OFF = "Hand-Down Drive cloud is switched off for a moment. Your tags so far are safe. Try again later."
FULL = "Hand-Down Drive cloud has done all it can for today. Your tags so far are safe. Try again tomorrow."
CHECK = {"event_id": 1, "mode": "event", "folder": "Check", "photo_count": 1, "photos": [{"n": 1, "path": "Check/a.jpg", "date_source": "file"}]}
# a drawing of a sailboat at a beach, made for this
PICTURE = (
    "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")


def _day(now=None):
    return time.strftime("%Y-%m-%d", time.gmtime(now))


class CloudTags:
    def __init__(self, app, ai=None):
        self.app, self.s, self.store = app, app.s, app.store
        s, self._ai, self._key = app.s, ai, None
        if ai:
            pass
        elif s.ai_model.startswith("claude-"):   # Anthropic's own name for a model: asked there, once there is a key of ours
            self._key = KeyInSSM(s.ssm_prefix) if s.ssm_prefix else None
        elif s.ai_project:
            self._ai = Bedrock(s.ai_model, s.ai_project, s.ai_effort) if "anthropic." in s.ai_model else OpenModel(s.ai_model, s.ai_project)

    @property
    def ai(self):
        """Who is asked. The one setting for it is ai_model (`aiModel` in infra/cdk.json)."""
        key = self._key() if self._key and not self._ai else ""
        return Anthropic(key, self.s.ai_model, self.s.ai_effort) if key else self._ai

    @ai.setter
    def ai(self, ai):
        self._ai = ai

    def routes(self):
        return {("POST", "/api/tag"): self.tag, ("POST", "/api/tag/left"): self.left, ("GET", "/api/tag/check"): self.check}

    # ---- who is asking ----
    def _holder(self, req):
        """(key id, whose plan, how many photos it has, how much money) for the product key of a request."""
        from .app import ApiError
        h = req.headers.get("authorization", "")
        key = h[7:].strip() if h.lower().startswith("bearer ") else ""
        claims = licence.read_key(self.app.public_key, key) if key and self.app.public_key else None
        if not claims:
            raise ApiError(401, "Hand-Down Drive cloud needs a product key.")
        if claims.get("id") in set(self.store.revoked()):
            raise ApiError(403, "This product key was taken back, so Hand-Down Drive cloud is off for it.")
        plan = claims.get("by") or claims.get("email") or claims["id"]
        owner = self.store.get_user(plan) or {}
        tiers = [lic["tier"] for lic in owner.get("licences", []) if not lic.get("revoked") and lic.get("role") == "owner"]
        photos = sum(int(t.get("ai_photos") or 0) for x in (tiers or [claims.get("tier")]) for t in self.s.tiers["tiers"] if t["id"] == x)
        if not photos:
            raise ApiError(403, "Hand-Down Drive cloud isn't part of this plan.")
        used = self.store.counters("AIUSE#" + plan, "TOTAL")
        photos += used.get("extra", 0)
        return claims["id"], plan, photos, photos * self.s.ai_micros_a_photo, used.get("photos", 0)

    def _open(self):
        return bool(self.ai or self.s.dev) and not self.store.counters("AICLOUD", "SWITCH").get("off")

    @staticmethod
    def _sum(used, limit):
        return {"used": min(used, limit), "limit": limit, "left": max(0, limit - used)}

    def left(self, req):
        _, _, limit, _, used = self._holder(req)
        return {"open": self._open(), **self._sum(used, limit)}

    # ---- one request ----
    def tag(self, req):
        from .app import ApiError
        key_id, plan, limit, money, used = self._holder(req)
        if not self._open():
            raise ApiError(423, OFF)
        if len(req.body) > MAX_BODY:
            raise ApiError(413, "These previews are too big to send together.")
        body = req.json()
        ctx, images = body.get("context"), body.get("images")
        ai_prompt.check_context(ctx, images)
        if len(json.dumps(ctx)) > MAX_WORDS:
            raise ApiError(413, "There is too much to read about these photos.")
        self._speed(key_id)
        today = _day()
        for sk, cap in ((today, self.s.ai_daily_usd), (today[:7], self.s.ai_monthly_usd)):
            if self.store.counters("AICLOUD", sk).get("micros", 0) >= cap * 1_000_000:
                print(f"AI TAGS STOPPED: the ${cap:g} limit for {sk} is reached (infra/README.md, AI tags)", flush=True)
                raise ApiError(423, FULL)
        n = max(1, len(images))
        now_used = self.store.reserve("AIUSE#" + plan, "TOTAL", "photos", n, limit, "micros", money)
        if now_used is None:
            s = self._sum(used, limit)
            raise ApiError(402, "The photos that came with your key are used up. Your tags so far are safe." if s["left"] < n else
                           "Your key has reached its limit for AI tags. Your tags so far are safe. Email us and we'll look at it.", **s)
        try:
            tags, spent = self._ask(ctx, images)
        except ai_prompt.AIError as e:
            self.store.count("AIUSE#" + plan, "TOTAL", photos=-n, micros=e.cost)
            self._spent(today, e.cost)
            if e.status:   # the AI answered, but not with tags: the app skips these photos
                raise ApiError(422, str(e))
            print(f"cloud tagging: {e}", flush=True)   # the kind of error; never the family's data
            raise ApiError(429 if e.retry else 503, "Hand-Down Drive cloud is busy right now. The app tries again in a little while.")
        except Exception:
            self.store.count("AIUSE#" + plan, "TOTAL", photos=-n)
            raise
        self.store.count("AIUSE#" + plan, "TOTAL", micros=spent)
        self._spent(today, spent, n)
        return {"tags": tags, **self._sum(now_used, limit)}

    def _speed(self, key_id):
        from .app import ApiError
        now = int(time.time())
        if self.store.count("AIUSE#" + key_id, time.strftime("MIN#%H%M", time.gmtime(now)) + _day(now), expires=now + 3600, n=1)["n"] > A_MINUTE:
            raise ApiError(429, "That's a lot at once. The app goes on in a minute.")

    def _spent(self, day, micros, photos=0):
        for sk in (day, day[:7]):
            self.store.count("AICLOUD", sk, micros=micros, photos=photos)

    def _ask(self, ctx, images):
        """(tag file, cost). An AIError carries what the try cost, and a status when the AI did answer."""
        ai = self.ai
        if ai is None:   # local testing only: _open() says no anywhere else
            return ai_prompt.to_tag_file(ai_prompt.fake_answer(ctx, images), ctx, written_by="ai-cloud"), 0
        answer, spent = ai.ask(ctx, images)
        try:
            return ai_prompt.to_tag_file(ai_prompt.read_reply(answer), ctx, written_by="ai-cloud"), spent
        except ai_prompt.AIError as e:
            e.cost = spent
            raise

    # ---- does it work ----
    def check(self, req):
        last = self.store.counters("AICLOUD", "CHECK")
        now = int(time.time())
        fresh = last.get("model") == self.s.ai_model and now - last.get("at", 0) < (CHECK_EVERY if last.get("works") else CHECK_AGAIN)
        if self.ai and not fresh and self.store.once_every("ai-check", CHECK_AGAIN):
            why = ""
            try:
                tags, spent = self._ask(CHECK, [{"n": 1, "media_type": "image/jpeg", "data": PICTURE}])
                why = "" if tags["photos"] else "NoTags"
            except ai_prompt.AIError as e:
                why, spent = str(e), e.cost
            self._spent(_day(now), spent)
            last = {"at": now, "works": not why, "why": why, "micros": spent, "model": self.s.ai_model}
            self.store.put_counters("AICLOUD", "CHECK", last)
        works = bool(last.get("works")) if self.ai else self.s.dev
        asks = "anthropic" if isinstance(self.ai, Anthropic) else "bedrock" if self.ai else ""   # the privacy page has to say the same
        return {"open": self._open(), "works": works, "asks": asks, "model": self.s.ai_model if self.ai else "",
                "at": last.get("at", 0), "why": last.get("why", "") if self.ai else "NotSetUp"}

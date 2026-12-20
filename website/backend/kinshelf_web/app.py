"""The website API. One App instance handles requests from Lambda or from the local dev server.

Routes (all JSON):
  GET  /api/tiers                       prices and seats, from tiers.json
  POST /api/checkout                    {tier, email} -> {url} of Stripe Checkout (or the mock page)
  GET  /api/checkout/status?session=    is the order paid yet (the thank-you page polls this)
  POST /api/stripe/webhook              Stripe: checkout.session.completed -> create the account
  POST /api/mock/complete               {session} local testing only: "pay" a mock checkout
  POST /api/login                       {email, password} -> {token, must_change, account}
  POST /api/password                    {new_password[, current_password]}  (signed in)
  POST /api/password/forgot             {email} -> emails a new temporary password
  GET  /api/account                     who you are, your plan, your invites  (signed in)
  POST /api/invites                     {email} owner invites a family member  (signed in)
  POST /api/invites/remove              {email} owner takes an invite back, freeing the seat
  GET  /api/dev/outbox                  local testing only: the mock mailbox
"""
import hmac
import json
import time
import urllib.parse

from . import auth, emails
from .mailer import make_mailer
from .payments import make_payments, verify_stripe_signature
from .store import make_store

MAX_FAILED = 10
LOCK_SECONDS = 15 * 60
RESET_GAP = 10 * 60


class ApiError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status, self.message = status, message


class Request:
    def __init__(self, method, path, query=None, headers=None, body=b""):
        self.method = method.upper()
        self.path = path
        self.query = query or {}
        self.headers = {k.lower(): v for k, v in (headers or {}).items()}
        self.body = body or b""

    def json(self):
        if not self.body:
            return {}
        try:
            data = json.loads(self.body)
        except ValueError:
            raise ApiError(400, "Bad JSON")
        if not isinstance(data, dict):
            raise ApiError(400, "Bad JSON")
        return data


class App:
    def __init__(self, settings, store=None, mailer=None, payments=None):
        self.s = settings
        self.store = store or make_store(settings)
        self.mail = mailer or make_mailer(settings)
        self.pay = payments or make_payments(settings)
        self.routes = {
            ("GET", "/api/tiers"): self.tiers,
            ("POST", "/api/checkout"): self.checkout,
            ("GET", "/api/checkout/status"): self.checkout_status,
            ("POST", "/api/stripe/webhook"): self.stripe_webhook,
            ("POST", "/api/mock/complete"): self.mock_complete,
            ("POST", "/api/login"): self.login,
            ("POST", "/api/password"): self.set_password,
            ("POST", "/api/password/forgot"): self.forgot,
            ("GET", "/api/account"): self.account,
            ("POST", "/api/invites"): self.invite,
            ("POST", "/api/invites/remove"): self.uninvite,
            ("GET", "/api/dev/outbox"): self.dev_outbox,
        }

    # ---- plumbing ----
    def handle(self, req):
        """Return (status, headers, body bytes)."""
        if self.s.origin_secret and not hmac.compare_digest(
                req.headers.get("x-origin-secret", ""), self.s.origin_secret):
            return self._json(403, {"error": "Forbidden"})
        fn = self.routes.get((req.method, req.path.rstrip("/") or "/"))
        if not fn:
            return self._json(404, {"error": "Not found"})
        try:
            return self._json(200, fn(req))
        except ApiError as e:
            return self._json(e.status, {"error": e.message})
        except ValueError as e:
            return self._json(400, {"error": str(e)})

    @staticmethod
    def _json(status, data):
        return status, {"Content-Type": "application/json", "Cache-Control": "no-store"}, \
            json.dumps(data).encode()

    def _tier(self, tier_id):
        for t in self.s.tiers["tiers"]:
            if t["id"] == tier_id:
                return t
        raise ApiError(400, "Unknown plan")

    def _signed_in(self, req):
        h = req.headers.get("authorization", "")
        got = auth.read_token(self.s.session_key, h[7:]) if h.lower().startswith("bearer ") else None
        user = self.store.get_user(got[0]) if got else None
        if not user or user.get("pw_version", 0) != got[1]:
            raise ApiError(401, "Please sign in again")
        return user

    def _summary(self, user):
        out = {"email": user["email"], "role": user["role"], "must_change": bool(user.get("must_change"))}
        owner = user if user["role"] == "owner" else self.store.get_user(user.get("owner", ""))
        if owner:
            t = next((t for t in self.s.tiers["tiers"] if t["id"] == owner.get("tier")), None)
            out["plan"] = {"tier": owner.get("tier"), "name": t["name"] if t else owner.get("tier"),
                           "owner": owner["email"]}
        if user["role"] == "owner":
            members = []
            for m in user.get("members", []):
                mu = self.store.get_user(m)
                members.append({"email": m, "joined": bool(mu and not mu.get("must_change"))})
            out["invites_allowed"] = user.get("invites_allowed", 0)
            out["members"] = members
        return out

    def _new_user(self, email, role, temp, **extra):
        return {"email": email, "role": role, "pw_hash": auth.hash_password(temp), "must_change": True,
                "pw_version": 1, "failed": 0, "locked_until": 0, "created_at": int(time.time()), **extra}

    # ---- buying ----
    def tiers(self, req):
        return {"currency": self.s.tiers["currency"], "payments": self.pay.name,
                "tiers": [{k: t[k] for k in ("id", "name", "price_cents", "invites", "seats", "blurb",
                                              "features", "featured") if k in t} for t in self.s.tiers["tiers"]]}

    def checkout(self, req):
        body = req.json()
        tier = self._tier(body.get("tier"))
        email = auth.normalize_email(body.get("email"))
        sid, url = self.pay.create_checkout(tier, email, self.s.tiers["currency"],
                                            self.s.site_url + "/thanks.html", self.s.site_url + "/#pricing")
        self.store.put_order({"id": sid, "status": "pending", "tier": tier["id"], "email": email,
                              "amount": tier["price_cents"], "created_at": int(time.time())})
        return {"url": url, "session": sid}

    def checkout_status(self, req):
        o = self.store.get_order(req.query.get("session", ""))
        if not o:
            raise ApiError(404, "No such order")
        name, _, domain = o["email"].partition("@")
        return {"status": o["status"], "tier": o["tier"], "email": f"{name[:2]}…@{domain}"}

    def stripe_webhook(self, req):
        if self.pay.name != "stripe":
            raise ApiError(404, "Not found")
        event = verify_stripe_signature(req.body, req.headers.get("stripe-signature", ""),
                                        self.s.stripe_webhook_secret)
        if not event:
            raise ApiError(400, "Bad signature")
        if event.get("type") in ("checkout.session.completed", "checkout.session.async_payment_succeeded"):
            sess = event["data"]["object"]
            if sess.get("payment_status") == "paid":
                self.fulfill(sess["id"])
        return {"received": True}

    def mock_complete(self, req):
        if self.pay.name != "mock":
            raise ApiError(404, "Not found")
        sid = req.json().get("session", "")
        if not self.store.get_order(sid):
            raise ApiError(404, "No such order")
        self.fulfill(sid)
        return {"ok": True, "thanks": "/thanks.html?session=" + urllib.parse.quote(sid)}

    def fulfill(self, order_id):
        """Paid: make (or upgrade) the buyer's account and email a temporary password. Runs once per order."""
        order = self.store.get_order(order_id)
        if not order or not self.store.claim_order(order_id):
            return False
        tier = self._tier(order["tier"])
        email = order["email"]
        user = self.store.get_user(email)
        if user and user["role"] == "owner":
            # bought again: keep the bigger plan
            if tier["invites"] > user.get("invites_allowed", 0):
                user.update(tier=tier["id"], invites_allowed=tier["invites"])
            user.setdefault("orders", []).append(order_id)
            self.store.put_user(user)
            self.mail.send(email, *emails.purchase_added(self.s, tier))
            return True
        if user and user["role"] == "member":
            # a family member bought their own: leave the old family, keep their password
            self._detach(user)
            user.update(role="owner", tier=tier["id"], invites_allowed=tier["invites"], members=[],
                        orders=[order_id])
            user.pop("owner", None)
            self.store.put_user(user)
            self.mail.send(email, *emails.purchase_added(self.s, tier))
            return True
        temp = auth.temp_password()
        self.store.put_user(self._new_user(email, "owner", temp, tier=tier["id"],
                                           invites_allowed=tier["invites"], members=[], orders=[order_id]))
        self.mail.send(email, *emails.welcome(self.s, tier, email, temp))
        return True

    def _detach(self, member):
        owner = self.store.get_user(member.get("owner", ""))
        if owner and member["email"] in owner.get("members", []):
            owner["members"].remove(member["email"])
            self.store.put_user(owner)

    # ---- signing in ----
    def login(self, req):
        body = req.json()
        try:
            email = auth.normalize_email(body.get("email"))
        except ValueError:
            raise ApiError(401, "Wrong email or password")
        pw = body.get("password") or ""
        user = self.store.get_user(email)
        now = time.time()
        if user and user.get("locked_until", 0) > now:
            raise ApiError(429, "Too many tries. Wait 15 minutes, or use Forgot password.")
        ok = user and auth.check_password(pw, user.get("pw_hash"))
        used_reset = False
        if user and not ok and user.get("reset_hash") and user.get("reset_until", 0) > now:
            ok = used_reset = auth.check_password(pw, user["reset_hash"])
        if not ok:
            if user:
                user["failed"] = user.get("failed", 0) + 1
                if user["failed"] >= MAX_FAILED:
                    user["failed"], user["locked_until"] = 0, int(now + LOCK_SECONDS)
                self.store.put_user(user)
            raise ApiError(401, "Wrong email or password")
        user["failed"] = 0
        if used_reset:
            user.update(pw_hash=user["reset_hash"], must_change=True)
        user.pop("reset_hash", None)
        user.pop("reset_until", None)
        self.store.put_user(user)
        return {"token": auth.make_token(self.s.session_key, email, user.get("pw_version", 0)),
                "must_change": bool(user.get("must_change")), "account": self._summary(user)}

    def set_password(self, req):
        user = self._signed_in(req)
        body = req.json()
        if not user.get("must_change") and not auth.check_password(body.get("current_password") or "",
                                                                   user["pw_hash"]):
            raise ApiError(403, "Your current password is wrong")
        new = body.get("new_password")
        auth.check_new_password(new)
        user.update(pw_hash=auth.hash_password(new), must_change=False,
                    pw_version=user.get("pw_version", 0) + 1)
        self.store.put_user(user)
        return {"token": auth.make_token(self.s.session_key, user["email"], user["pw_version"]),
                "account": self._summary(user)}

    def forgot(self, req):
        try:
            email = auth.normalize_email(req.json().get("email"))
        except ValueError:
            return {"ok": True}
        user = self.store.get_user(email)
        now = time.time()
        # same answer whether or not the account exists; at most one email per 10 minutes
        if user and user.get("reset_sent", 0) + RESET_GAP < now:
            temp = auth.temp_password()
            # the old password keeps working until the temporary one is used
            user.update(reset_hash=auth.hash_password(temp), reset_until=int(now + 86400), reset_sent=int(now))
            self.store.put_user(user)
            self.mail.send(email, *emails.reset(self.s, email, temp))
        return {"ok": True}

    # ---- account and invites ----
    def account(self, req):
        return self._summary(self._signed_in(req))

    def _owner(self, req):
        user = self._signed_in(req)
        if user["role"] != "owner":
            raise ApiError(403, "Only the person who bought Kinshelf can invite people")
        if user.get("must_change"):
            raise ApiError(403, "Choose your own password first")
        return user

    def invite(self, req):
        owner = self._owner(req)
        email = auth.normalize_email(req.json().get("email"))
        if email == owner["email"] or email in owner.get("members", []):
            raise ApiError(409, "That person is already on your plan")
        if len(owner.get("members", [])) >= owner.get("invites_allowed", 0):
            raise ApiError(409, "Every invite on your plan is used. Take one back, or move to a bigger plan.")
        temp = auth.temp_password()
        if not self.store.create_user(self._new_user(email, "member", temp, owner=owner["email"])):
            raise ApiError(409, "That email already has a Kinshelf account")
        owner.setdefault("members", []).append(email)
        self.store.put_user(owner)
        self.mail.send(email, *emails.invite(self.s, owner["email"], email, temp))
        return self._summary(owner)

    def uninvite(self, req):
        owner = self._owner(req)
        email = auth.normalize_email(req.json().get("email"))
        if email not in owner.get("members", []):
            raise ApiError(409, "That person isn't on your plan")
        owner["members"].remove(email)
        self.store.put_user(owner)
        member = self.store.get_user(email)
        if member and member.get("role") == "member" and member.get("owner") == owner["email"]:
            self.store.delete_user(email)
        return self._summary(owner)

    def dev_outbox(self, req):
        if not self.s.dev or not hasattr(self.mail, "recent"):
            raise ApiError(404, "Not found")
        return {"emails": self.mail.recent()}

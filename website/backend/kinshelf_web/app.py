"""The website API. One App instance handles requests from Lambda or from the local dev server.

There are no passwords. Paying emails a licence key (checked offline by the app, see licence.py) and a
link to the buyer's keys page; family invites email a key each. The keys page is opened with an
emailed link, which the page swaps for a 30-day session.

Routes (all JSON):
  GET  /api/tiers                       prices and seats, from tiers.json
  GET  /api/config                      browser settings: the public PostHog key, or {} when analytics is off
  GET  /api/ready                       may sales open: Stripe live, email to everyone (website/open_sales_check.py)
  POST /api/checkout                    (403 until tiers.json says sales_open) {tier, drive, email} -> {url}: Stripe Checkout (or the mock page). A key,
                                        a drive we set up and ship, or both (tiers.json "drives")
                                        `gift`: the buyer gets a card with a code instead of the key
  POST /api/gift                        {code} -> {plan, keys, state}: what a gift card's code is for
  POST /api/gift/open                   {code, email} the person who got the card: their key goes to this email. Before this,
                                        nobody but the buyer hears from us
  GET  /api/checkout/status?session=    is the order paid yet (the thank-you page polls this)
  POST /api/stripe/webhook              Stripe: paid -> keys by email; refunded / dispute lost -> key revoked
  POST /api/mock/complete               {session} local testing only: "pay" a mock checkout
  POST /api/mock/refund                 {session} local testing only: refund it (its key is revoked)
  POST /api/link                        {email} -> emails a link to that person's keys page, or one that makes a free account
  GET  /api/signin, POST /api/signin/...  signing in to the app with a free account: see accounts.py
  POST /api/session                     {link} -> {token, account}: open the keys page from the emailed link
  GET  /api/account                     your plan, your keys, your invites  (session)
  POST /api/upgrade                     a Personal key becomes a Family key for the difference in price -> {url}, or {moved} while there is none (upgrades.py)  (session)
  POST /api/signout                     ends every link and session for this email  (session)
  POST /api/invites                     {email} the buyer sends a family member a key  (session)
  POST /api/invites/resend              {email} send that family member their key again  (session)
  POST /api/invites/remove              {email} take a key back: it is revoked and the seat is free  (session)
  POST /api/unlock/ask                  {email, mine?} -> {ask}: the app asks the buyer (by email) to unlock a drive;
                                        `mine`: the relative who is asking
  POST /api/unlock/check                {email, ask} -> {state, key?}: has the buyer answered yet (the app polls this)
  POST /api/unlock/answer               {yes} the buyer approves or refuses on the keys page  (session)
  POST /api/shares                      {key, to, from, people} the app: tell someone on the same family plan that you shared people. Only
                                        who, to whom, how many and when, for a file the family emails itself
  POST /api/shares/relatives            {key} -> {emails, max_file}: who on the plan this key's person can send shared people to
  POST /api/shares/send                 {key, to: [emails], from, people, file} the app: email the locked file to people on the same family
                                        plan. It is passed on and never kept; its code never comes here
  POST /api/shares/waiting              {key} -> {shares}: what relatives told this key's person
  POST /api/shares/answer               {key, id, email, yes} accept (with their own email) or decline: either way it is deleted
  GET  /api/licences/public-key         the public key the app checks licence keys with
  GET  /api/licences/revoked            ids of keys that were taken back
  POST /api/licences/check              {key} -> {valid, revoked, claims}
  POST /api/tag, /api/tag/left, GET /api/tag/check     Hand-Down Drive cloud, AI tags with a product key: see cloud_tags.py
  GET  /api/dev/outbox                  local testing only: the mock mailbox
  GET  /api/waitlist                    the waitlists open now ("windows", the launch list, only until sales open)
  POST /api/waitlist                    {platform, email, consent: true, wants: [plan / drive ids]} join a waitlist,
                                        or "tips", the optional box on the download page (tiers.json "tips_emails")
  POST /api/download-link               {email, ref} a phone: email the download link, to open on a computer
  POST /api/hit, /api/numbers/...       counting visits, and the owner's numbers page: see numbers.py
"""
import base64
import binascii
import hashlib
import hmac
import json
import re
import secrets
import time
import traceback
import urllib.parse

from . import auth, emails, licence, numbers, waitlist
from .accounts import Accounts
from .analytics import make_analytics
from .cloud_tags import CloudTags
from .config import apply_deal
from .mailer import make_mailer
from .payments import PaymentError, make_payments, new_order_id, verify_stripe_signature
from .store import make_store
from .upgrades import Upgrades

UNLOCK_WAIT = 30 * 60   # how long the buyer has to say yes to unlocking a drive
SWAPS_A_YEAR = 3   # computers taken off a key: enough for a new laptop, not for passing a key around
UNLOCK_GAP = 60   # one request a minute for each buyer
LINK_GAP = 10 * 60        # at most one keys-page link email per 10 minutes per address
RESEND_GAP = 10 * 60
SHARE_DAYS = 30           # "Mia shared 12 people with you" waits this long for an answer
SHARE_FILE = 4_000_000    # bytes of a shared file we pass on: AWS takes requests up to 6 MB, and text makes it a third bigger
SHARE_NAME = "Shared people.hdpeople"
SHARE_APP = "hand-down-drive-people"   # how the app marks the file (sharefile.APP); a test keeps them the same
SHARES_A_DAY = 20         # emails with a shared file, for each sender
SHARE_GAP = 60            # seconds: at least this long between two to the same person
INVITES_A_DAY = 20        # family key emails per buyer per day: giving and taking back in a loop can't send endless mail
GIFT_LETTERS = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"   # none that look alike on paper
GIFT_LENGTH = 12
GIFT_STOPPED = "-"        # instead of an email: refunded before anyone opened it
GRANT_TIME = 90           # seconds: a claimed order with no key after this was cut off halfway (the function stops at 70)


class ApiError(Exception):
    def __init__(self, status, message, **more):
        super().__init__(message)
        self.status, self.message, self.more = status, message, more   # more: numbers the app can use, beside the words


class Request:
    def __init__(self, method, path, query=None, headers=None, body=b""):
        self.method = method.upper()
        self.path = path
        self.query = query or {}
        self.headers = {k.lower(): v for k, v in (headers or {}).items()}
        self.body = body or b""
        self.set_cookie = ""   # only ever for the owner's own devices (numbers.py)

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
    def __init__(self, settings, store=None, mailer=None, payments=None, analytics=None):
        self.s = settings
        self.store = store or make_store(settings)
        self.mail = mailer or make_mailer(settings)
        self.pay = payments or make_payments(settings)
        self.analytics = analytics or make_analytics(settings)
        self.public_key = licence.public_key_hex(settings.licence_key) if settings.licence_key else ""
        self.routes = {
            ("GET", "/api/tiers"): self.tiers,
            ("GET", "/api/config"): self.site_config,
            ("GET", "/api/ready"): self.ready,
            ("POST", "/api/checkout"): self.checkout,
            ("GET", "/api/checkout/status"): self.checkout_status,
            ("POST", "/api/gift"): self.gift,
            ("POST", "/api/gift/open"): self.open_gift,
            ("POST", "/api/stripe/webhook"): self.stripe_webhook,
            ("POST", "/api/mock/complete"): self.mock_complete,
            ("POST", "/api/mock/refund"): self.mock_refund,
            ("POST", "/api/link"): self.send_link,
            ("POST", "/api/session"): self.open_session,
            ("GET", "/api/account"): self.account,
            ("POST", "/api/upgrade"): self.upgrade,
            ("POST", "/api/signout"): self.sign_out_everywhere,
            ("POST", "/api/invites"): self.invite,
            ("POST", "/api/invites/resend"): self.resend_invite,
            ("POST", "/api/invites/remove"): self.uninvite,
            ("POST", "/api/unlock/ask"): self.unlock_ask,
            ("POST", "/api/unlock/check"): self.unlock_check,
            ("POST", "/api/unlock/answer"): self.unlock_answer,
            ("POST", "/api/shares"): self.share,
            ("POST", "/api/shares/relatives"): self.share_relatives,
            ("POST", "/api/shares/send"): self.share_send,
            ("POST", "/api/shares/waiting"): self.shares_waiting,
            ("POST", "/api/shares/answer"): self.share_answer,
            ("GET", "/api/licences/public-key"): self.licence_public_key,
            ("GET", "/api/licences/revoked"): self.licences_revoked,
            ("POST", "/api/licences/check"): self.licence_check,
            ("POST", "/api/licences/use"): self.licence_use,
            ("POST", "/api/computers/remove"): self.remove_computer,
            ("GET", "/api/dev/outbox"): self.dev_outbox,
            ("GET", "/api/waitlist"): self.waitlist_platforms,
            ("POST", "/api/waitlist"): self.join_waitlist,
            ("POST", "/api/download-link"): self.download_link,
        }
        self.waitlist_limit = waitlist.RateLimit()
        self.unlock_limit = waitlist.RateLimit()
        self.link_limit = waitlist.RateLimit(limit=20)
        self.gift_limit = waitlist.RateLimit(limit=30)
        self.order_limit = waitlist.RateLimit(limit=30)
        self.numbers = numbers.Numbers(self)
        self.upgrades = Upgrades(self)
        self.routes.update(self.numbers.routes())
        self.accounts = Accounts(self)
        self.routes.update(self.accounts.routes())
        self.cloud = CloudTags(self)
        self.routes.update(self.cloud.routes())

    # ---- plumbing ----
    def handle(self, req):
        """Return (status, headers, body bytes)."""
        if self.s.origin_secret and not hmac.compare_digest(
                req.headers.get("x-origin-secret", ""), self.s.origin_secret):
            return self._json(403, {"error": "Forbidden"})
        fn = self.routes.get((req.method, req.path.rstrip("/") or "/"))
        if not fn:
            return self._json(404, {"error": "Not found"})
        apply_deal(self.s.tiers)
        try:
            status, headers, out = self._json(200, fn(req))
            return status, {**headers, **({"Set-Cookie": req.set_cookie} if req.set_cookie else {})}, out
        except ApiError as e:
            return self._json(e.status, {"error": e.message, **e.more})
        except ValueError as e:
            return self._json(400, {"error": str(e)})
        except Exception:   # still JSON, so the page can say something; a 500 also makes Stripe send its event again
            traceback.print_exc()
            return self._json(500, {"error": "Something went wrong on our side. Please try again in a minute."})

    @staticmethod
    def _json(status, data):
        return status, {"Content-Type": "application/json", "Cache-Control": "no-store"}, \
            json.dumps(data).encode()

    def _tier(self, tier_id):
        for t in self.s.tiers["tiers"]:
            if t["id"] == tier_id:
                return t
        raise ApiError(400, "Unknown plan")

    def _drive(self, drive_id):
        for d in (self.s.tiers.get("drives") or {}).get("options", []):
            if d["id"] == drive_id:
                return d
        raise ApiError(400, "Unknown drive")

    def _order_parts(self, order):
        """(plan or None, drive or None) of an order."""
        return (self._tier(order["tier"]) if order.get("tier") else None,
                self._drive(order["drive"]) if order.get("drive") else None)

    def _price(self, tier, drive):
        cents = (tier["price_cents"] if tier else 0) + (drive["price_cents"] if drive else 0)
        if tier and drive:
            cents -= int((self.s.tiers.get("drives") or {}).get("bundle_discount_cents", 0))
        return cents + (int((self.s.tiers.get("drives") or {}).get("shipping_cents", 0)) if drive else 0)

    def _signed_in(self, req):
        h = req.headers.get("authorization", "")
        got = auth.read_token(self.s.session_key, h[7:]) if h.lower().startswith("bearer ") else None
        user = self.store.get_user(got[0]) if got else None
        if not user or user.get("link_version", 1) != got[1]:
            raise ApiError(401, "This page needs a fresh link. Type your email below and we'll send one.")
        return user

    def _link(self, user):
        return auth.make_token(self.s.session_key, user["email"], user.get("link_version", 1), kind="link")

    def _issue(self, user, tier, role, by="", order=""):
        """A new licence key for this person, kept on their item. The caller saves the user."""
        if not self.s.licence_key:
            raise ApiError(503, "Licence keys can't be made: the signing key is missing")
        lid = licence.new_id()
        claims = {"id": lid, "tier": tier["id"], "email": user["email"], "role": role, "by": by,
                  "issued": time.strftime("%Y-%m-%d", time.gmtime()), "pcs": int(tier.get("pcs", 2))}
        key = licence.make_key(self.s.licence_key, claims)
        user.setdefault("licences", []).append({"id": lid, "key": key, "tier": tier["id"], "role": role,
                                                "by": by, "issued": claims["issued"],
                                                **({"order": order} if order else {})})
        return key

    def _revoke_all(self, user, by=None):
        """Revoke this person's keys (only those `by` gave them, if set)."""
        for lic in user.get("licences", []):
            if not lic.get("revoked") and (by is None or lic.get("by") == by):
                lic["revoked"] = True
                self.store.add_revoked(lic["id"])

    def _summary(self, user):
        keys = [{k: lic.get(k) for k in ("id", "key", "tier", "issued", "revoked")} for lic in user.get("licences", [])]
        for k in keys:
            if not k["revoked"]:
                k.update(pcs=self._pcs(k["key"]), computers=self.store.get_seats(k["id"])["computers"])
        out = {"email": user["email"], "role": user["role"], "presale": bool(self.s.tiers.get("presale")),
               "download_url": (self.s.tiers.get("viewer") or {}).get("download_url", ""),
               "keys": keys}
        owner = user if user["role"] == "owner" else self.store.get_user(user.get("owner", ""))
        if owner and owner.get("tier"):   # no plan left after a full refund
            t = next((t for t in self.s.tiers["tiers"] if t["id"] == owner.get("tier")), None)
            out["plan"] = {"tier": owner.get("tier"), "name": t["name"] if t else owner.get("tier"),
                           "owner": owner["email"], "pcs": t.get("pcs", 2) if t else 2}
        if user["role"] == "owner":
            members = []
            for m in user.get("members", []):
                mu = self.store.get_user(m) or {}
                members.append({"email": m, "sent": mu.get("created_at", 0)})
            out["invites_allowed"] = user.get("invites_allowed", 0)
            out["members"] = members
            up = self.upgrades.offer(user)
            if up:
                out["upgrade"] = up
        ask = self._open_ask(user)
        if ask and ask["state"] == "waiting":
            out["asking"] = {"at": ask["at"], "ago": max(0, int(time.time()) - ask["at"]), "who": ask["who"],
                             "seat": ask["who"] == user["email"] or ask["who"] in user.get("members", [])}
            lic = self._ask_licence(user, ask)
            seats = self.store.get_seats(lic["id"])["computers"] if lic else []
            if lic and self._full(seats, ask.get("computer"), self._pcs(lic["key"])):
                out["asking"]["full"] = seats   # one of these has to make room
        return out

    def _new_user(self, email, role, **extra):
        return {"email": email, "role": role, "link_version": 1, "licences": [],
                "created_at": int(time.time()), **extra}

    # ---- buying ----
    def tiers(self, req):
        return {"currency": self.s.tiers["currency"], "payments": self.pay.name,
                "sales_open": self.s.sales_open, "tips_emails": self.s.tips_open, "presale": bool(self.s.tiers.get("presale")), "viewer": self.s.tiers.get("viewer"),
                "tiers": [{k: t[k] for k in ("id", "name", "price_cents", "list_price_cents", "invites", "seats",
                                              "pcs", "blurb", "features", "featured", "deal") if k in t}
                          for t in self.s.tiers["tiers"]],
                "drives": {k: v for k, v in (self.s.tiers.get("drives") or {}).items() if k != "note"}}   # the note is for us

    def site_config(self, req):
        return {} if self.numbers.ours(req) else self.analytics.browser_config()   # the owner's visits aren't counted

    def ready(self, req):
        """What has to be true before sales open. Says yes or no only, so it can be public."""
        return {"sales_open": self.s.sales_open,
                "payments": "mock" if self.pay.name == "mock" else "live" if self.s.stripe_live else "test",
                "email_everyone": self.mail.reaches_everyone(),
                "orders_mailbox": bool(self.s.orders_email), "sales_tax": self.s.stripe_automatic_tax,
                "public_key": self.public_key}

    def checkout(self, req):
        # Only starting a purchase is closed: the webhook, refunds and the keys page keep working for keys that exist
        if not self.s.sales_open:
            raise ApiError(403, "Hand-Down Drive isn't on sale yet. Join the waitlist and we'll email you when it is.")
        body = req.json()
        if not body.get("tier") and not body.get("drive"):
            raise ApiError(400, "Select a plan or a drive")
        if not self.order_limit.allow(waitlist.client_ip(req.headers)):   # each press makes a payment page at Stripe
            raise ApiError(429, "That's a lot of tries. Nothing was charged. Wait 10 minutes, then try again.")
        tier = self._tier(body["tier"]) if body.get("tier") else None
        drive = self._drive(body["drive"]) if body.get("drive") else None
        if drive and drive.get("sold_out"):   # only here: older orders of this drive still ship and refund
            raise ApiError(409, f"The {drive['name']} is sold out right now. Nothing was charged.")
        if drive and not tier and self.s.tiers["drives"].get("needs_key"):
            raise ApiError(400, "Every drive comes with a key. Select Personal or Family.")
        # one press leads to the payment page, which asks for the email; the order has none ("") until it's paid
        email = auth.careful_email(body["email"]) if body.get("email") not in (None, "") else ""
        return self.start_checkout(tier, drive, email, self.numbers.ref_of(req, body.get("ref")),
                                   gift=body.get("gift") is True and tier is not None)

    def upgrade(self, req):
        if not self.s.sales_open:
            raise ApiError(403, "Hand-Down Drive isn't on sale right now. Your key keeps working.")
        return self.upgrades.start(req)

    def start_checkout(self, tier, drive, email, ref, owner=False, gift=False, upgrade=None):
        """The payment page for an order. `owner`: the owner trying it out from the numbers page, also while sales are closed.
        `upgrade`: {from, name, cents}, a key they have moves up to `tier` for that much (upgrades.py)."""
        oid = new_order_id()
        try:
            out = self.pay.checkout(oid, tier, email, self.s.site_url, drive=drive, owner=owner, gift=gift, **({"upgrade": upgrade} if upgrade else {}))
        except PaymentError as e:
            print(f"CHECKOUT FAILED: {tier and tier['id']} {drive and drive['id']}: {e}", flush=True)
            raise ApiError(502, "The payment page couldn't open. Nothing was charged. Please try again in a minute."
                           + (f" Stripe says: {e}" if owner else ""))
        self.store.put_order({"id": oid, "status": "pending", "tier": tier["id"] if tier else None,
                              "drive": drive["id"] if drive else None, "email": email,
                              "amount": upgrade["cents"] if upgrade else self._price(tier, drive), "created_at": int(time.time()),
                              "live": self._live_money(), "ref": ref, **({"upgrade": upgrade["from"]} if upgrade else {}), **({"gift": True} if gift else {}),
                              **({"stripe_session": out["stripe_session"]} if "stripe_session" in out else {})})
        return {"url": out["url"], "session": oid}

    def _live_money(self):
        """Real sales only: orders paid with test cards never count on the numbers page."""
        return self.pay.name == "stripe" and self.s.stripe_live

    def checkout_status(self, req):
        o = self.store.get_order(req.query.get("session", ""))
        if not o:
            raise ApiError(404, "No such order")
        name, _, domain = o["email"].partition("@")
        return {"status": o["status"], "tier": o["tier"], "drive": o.get("drive"), "email": f"{name[:2]}…@{domain}" if domain else "",
                "meant": auth.slip(o["email"]),   # paid with what looks like a slip: the thank-you page asks about it
                "amount": o.get("amount"), "currency": self.s.tiers["currency"],
                "presale": bool(self.s.tiers.get("presale")), "emailed": not o.get("emails_left"),
                "gift": bool(o.get("gift")),
                "family_keys": self._tier(o["tier"])["invites"] if o["tier"] else 0,
                **({"upgrade": "unused" if o.get("unused") else "done"} if o.get("upgrade") else {})}

    def stripe_webhook(self, req):
        """Stripe events. Paid Checkout -> keys by email (once). A full refund or a lost dispute -> that
        order's key is revoked. Everything else is acknowledged and ignored."""
        if self.pay.name != "stripe":
            raise ApiError(404, "Not found")
        event = verify_stripe_signature(req.body, req.headers.get("stripe-signature", ""),
                                        self.s.stripe_webhook_secret)
        if not event:
            raise ApiError(400, "Bad signature")
        if bool(event.get("livemode")) != self.s.stripe_live:
            return {"received": True, "ignored": "other mode"}
        kind = event.get("type")
        obj = (event.get("data") or {}).get("object") or {}
        if kind in ("checkout.session.completed", "checkout.session.async_payment_succeeded"):
            return self._stripe_paid(obj)
        if kind == "charge.refunded":
            if obj.get("refunded") or obj.get("amount_refunded", 0) >= obj.get("amount", 1):
                return self._stripe_take_back(obj.get("payment_intent"), "refunded",
                                              (obj.get("metadata") or {}).get("order"), (obj.get("billing_details") or {}).get("email"))
            return {"received": True, "ignored": "partial refund"}
        if kind == "charge.dispute.created":
            return self._stripe_hold(obj.get("payment_intent"))
        if kind == "charge.dispute.closed" and obj.get("status") == "lost":
            return self._stripe_take_back(obj.get("payment_intent"), "dispute_lost")
        return {"received": True}

    def _stripe_paid(self, cs):
        if cs.get("mode") != "payment" or cs.get("payment_status") not in ("paid", "no_payment_required"):
            return {"received": True, "ignored": "not paid yet"}   # async methods: wait for async_payment_succeeded
        meta = cs.get("metadata") or {}
        oid = (cs.get("client_reference_id") or meta.get("order") or "")[:64]
        order = self.store.get_order(oid) if oid else None
        paid_email = (cs.get("customer_details") or {}).get("email") or cs.get("customer_email")
        if not order:
            # paid without starting on our page (a Stripe payment link): needs the plan and an email
            drives = {d["id"] for d in (self.s.tiers.get("drives") or {}).get("options", [])}
            tier_ok = meta.get("tier") in {t["id"] for t in self.s.tiers["tiers"]}
            drive_ok = meta.get("drive") in drives
            if not (tier_ok or drive_ok) or not paid_email:
                return {"received": True, "ignored": "not a Hand-Down Drive order"}
            oid = "cs_" + str(cs.get("id", ""))[-60:]
            if not self.store.get_order(oid):
                self.store.put_order({"id": oid, "status": "pending", "tier": meta["tier"] if tier_ok else None,
                                      "drive": meta["drive"] if drive_ok else None,
                                      "email": auth.normalize_email(paid_email), "created_at": int(time.time()),
                                      "live": self._live_money()})
            order = self.store.get_order(oid)
        if order["status"] == "pending":
            if paid_email and paid_email.strip().lower() != order["email"] and not order.get("upgrade"):   # an upgrade is for the key it was started from
                try:
                    order["email"] = auth.normalize_email(paid_email)   # the email typed on Stripe's page wins
                except ValueError:   # a 400 would go by without an alarm
                    raise RuntimeError(f"order {oid} is paid, but its email can't be used") from None
            order.update(stripe_session=cs.get("id"), payment_intent=cs.get("payment_intent"),
                         amount_paid=cs.get("amount_total"), currency=cs.get("currency"),
                         tax=(cs.get("total_details") or {}).get("amount_tax") or 0)
            ship = ((cs.get("collected_information") or {}).get("shipping_details")
                    or cs.get("shipping_details") or {})
            if not order["email"]:   # never a key for nobody: a 500 raises the alarm, and Stripe asks again
                raise RuntimeError(f"order {oid} is paid, but Stripe sent no email for it")
            if order.get("drive") and ship:
                order["ship_to"] = {"name": ship.get("name") or "", "address": ship.get("address") or {},
                                    "phone": (cs.get("customer_details") or {}).get("phone") or ""}
            self.store.put_order(order)
            if cs.get("payment_intent"):
                self.store.put_order({"id": "pi_" + str(cs["payment_intent"]), "status": "link", "order": oid})
        self.fulfill(oid)
        return {"received": True}

    def _order_for_payment(self, payment_intent):
        link = self.store.get_order("pi_" + str(payment_intent)) if payment_intent else None
        return self.store.get_order(link["order"]) if link else None

    def _stripe_take_back(self, payment_intent, why, order_id=None, email=None):
        # order_id (from the payment's own notes) finds an order whose refund arrives before its "paid" does
        order = self._order_for_payment(payment_intent) or (self.store.get_order(str(order_id)) if order_id else None)
        if not order:
            return {"received": True, "ignored": "unknown payment"}
        if not order["email"] and email:   # refunded before its "paid" came, which brings the email
            order["email"] = auth.normalize_email(email)
        if order.get("status") in ("fulfilled", "pending"):   # pending: refunded before its key could be made
            self.take_back_order(order, why)
        else:   # Stripe tries again: only the emails still missing
            self._send_order_emails(order)
        return {"received": True}

    def _stripe_hold(self, payment_intent):
        """A buyer disputes the charge: the key keeps working until it's decided, but a drive shouldn't leave."""
        order = self._order_for_payment(payment_intent)
        if (order and order.get("drive") and order.get("status") == "fulfilled" and not order.get("held")
                and order.get("ship_status", "to_set_up") == "to_set_up"):
            self._tell_shipper(*emails.drive_hold(self.s, self._drive(order["drive"]), order))
            order["held"] = True
            self.store.put_order(order)
        return {"received": True}

    def take_back_order(self, order, why):
        """Refunded or charged back: revoke the key this order made. If that was the buyer's last key,
        the family keys they gave are revoked too and the plan ends."""
        tier, drive = self._order_parts(order)
        if order.get("gift_code"):
            self.store.claim_gift(order["gift_code"], GIFT_STOPPED)   # not opened yet: now nobody can
        user = self.store.get_user(self._key_email(order)) if tier else None
        owed = []
        if user:   # first the keys: if anything after this fails, Stripe's next try finds them already stopped
            for lic in user.get("licences", []):
                if lic.get("order") == order["id"]:
                    lic["revoked"] = True
                    self.store.add_revoked(lic["id"])
            if order.get("upgrade"):
                self.upgrades.take_back(user, order)
            owed = self.upgrades.orphans(user, order)
            if user["role"] == "owner":
                self._fit_plan(user)
            self.store.put_user(user)
        left = []
        if drive and order.get("ship_status", "to_set_up") == "to_set_up":
            order["ship_status"] = "cancelled"
            left.append("dont_ship")
        if owed:   # they paid to move up a key that has just been stopped: that money goes back too
            order["owed"] = owed
            left.append("refund_due")
            if order.get("gift"):   # not the buyer who gets the refund, but whoever opened the gift
                left.append("gift_upgrade_owed")
        if why == "refunded" and order["email"]:
            left.append("refunded")
        order.update(status=why, emails_left=left)
        self.store.put_order(order)
        self._send_order_emails(order)

    def _fit_plan(self, owner):
        """The plan and family seats that the buyer's working keys add up to. Family keys beyond that are taken back,
        the newest first."""
        plans = [self._tier(lic["tier"]) for lic in owner.get("licences", [])
                 if not lic.get("revoked") and lic.get("role") == "owner"]
        seats = sum(t["invites"] for t in plans)
        members = owner.setdefault("members", [])
        while len(members) > seats:
            m = members.pop()
            mu = self.store.get_user(m)
            if mu and mu.get("owner") == owner["email"]:
                self._revoke_all(mu, by=owner["email"])
                self.accounts.drop_key(mu)
        owner.update(tier=max(plans, key=lambda t: t["invites"])["id"] if plans else None, invites_allowed=seats)

    def mock_complete(self, req):
        if self.pay.name != "mock":
            raise ApiError(404, "Not found")
        body = req.json()
        sid = body.get("session", "")
        order = self.store.get_order(sid)
        if not order:
            raise ApiError(404, "No such order")
        if order["status"] == "pending" and not order["email"]:   # as on Stripe's page, which asks for it
            order["email"] = auth.normalize_email(body.get("email"))
            self.store.put_order(order)
        self.fulfill(sid)
        return {"ok": True, "thanks": "/thanks?session=" + urllib.parse.quote(sid)}

    def mock_refund(self, req):
        if self.pay.name != "mock":
            raise ApiError(404, "Not found")
        order = self.store.get_order(req.json().get("session", ""))
        if not order or order.get("status") != "fulfilled":
            raise ApiError(404, "No paid order with that id")
        self.take_back_order(order, "refunded")
        return {"ok": True}

    def fulfill(self, order_id):
        """Paid: make the key once, then send its emails: the key with the keys-page link, and for a drive, the
        order to set up and ship (to the buyer, and to who ships). An email that can't be sent stays in the
        order's `emails_left`, and the 500 makes Stripe send its event again, which tries only those."""
        order = self.store.get_order(order_id)
        if not order:
            return False
        first = self.store.claim_order(order_id)
        if first:
            order = self.store.get_order(order_id)
            try:
                self._grant(order)
            except Exception:
                order["status"] = "pending"   # paid but no key yet: the next try starts over
                self.store.put_order(order)
                raise
        elif order.get("status") != "fulfilled":
            return False   # refunded meanwhile
        elif "emails_left" not in order and order.get("claimed_at"):   # someone took it on and hasn't finished
            if order["claimed_at"] + GRANT_TIME > time.time():
                raise RuntimeError(f"order {order_id} is being made ready right now")   # a 500: Stripe asks again later
            self._grant(order)
        self._send_order_emails(order)
        return first

    def _grant(self, order):
        if order.get("upgrade"):
            return self.upgrades.grant(order)
        tier, drive = self._order_parts(order)
        user = self.store.get_user(order["email"])
        repeat = bool(user and user["role"] == "owner")
        left = (["drive"] if drive else []) + (["ship"] if drive else []) + (["gift" if order.get("gift") else "key"] if tier else [])
        if drive:
            order["ship_status"] = "to_set_up"
        if tier and order.get("gift"):   # the key is made when the card's code is typed in, for the person who does
            if not order.get("gift_code"):
                order["gift_code"] = "".join(secrets.choice(GIFT_LETTERS) for _ in range(GIFT_LENGTH))
            self.store.put_order({"id": "gift_" + order["gift_code"], "status": "link", "order": order["id"]})
        elif tier:
            if self._give_key(order, tier, order["email"]):
                order["added"] = True   # an earlier key is on this email: "was added" instead of a welcome
        order["emails_left"] = left
        order.setdefault("paid_at", int(time.time()))
        self.store.put_order(order)
        self._track_sale(order, tier, drive, repeat=repeat)

    def _give_key(self, order, tier, email):
        """The key of an order, made once, for this email. True: they had an account here already."""
        user = self.store.get_user(email)
        if any(lic.get("order") == order["id"] for lic in (user or {}).get("licences", [])):
            return False
        had = bool(user) and user["role"] != "free"
        if user and user["role"] == "free":
            user.update(role="owner", tier=None, invites_allowed=0, members=[])
        if user and user["role"] == "member":
            # a family member with a key of their own: leave the old family (its key goes back to that family)
            self._detach(user)
            self._revoke_all(user)
            user.update(role="owner", tier=None, invites_allowed=0, members=[])
            user.pop("owner", None)
        if not user:
            user = self._new_user(email, "owner", tier=tier["id"], invites_allowed=tier["invites"], members=[])
        user.setdefault("orders", []).append(order["id"])
        self._issue(user, tier, "owner", order=order["id"])
        self._fit_plan(user)   # keeps the bigger plan, and adds up the family keys
        self.store.put_user(user)
        return had

    # ---- a key as a gift ----
    # The buyer gets a card with a code. The key is made when somebody types that code and their own email on /gift, so the
    # buyer decides when the other person hears of it, and we never ask who it is for.
    def _key_email(self, order):
        """Who has the key of an order: the buyer, or whoever opened the gift ("" while nobody has)."""
        if not order.get("gift"):
            return order["email"]
        link = self.store.get_order("gift_" + order["gift_code"]) if order.get("gift_code") else None
        return (link or {}).get("to", "")

    def _gift_order(self, req, body):
        """(order, who opened it) for the code on a card."""
        if not self.gift_limit.allow(waitlist.client_ip(req.headers)):
            raise ApiError(429, "That's a lot of tries. Wait 10 minutes, then try again.")
        code = "".join(c for c in str(body.get("code") or "").upper() if c.isalnum())
        link = self.store.get_order("gift_" + code) if len(code) == GIFT_LENGTH else None
        order = self.store.get_order(link["order"]) if link else None
        if not order or order.get("gift_code") != code:
            # not a 404: CloudFront puts the site's "not found" page in place of those, and these words would be lost
            raise ApiError(409, f"We don't know that code. Check it against the card: it has {GIFT_LENGTH} letters and numbers.")
        return order, link.get("to", "")

    def gift(self, req):
        order, to = self._gift_order(req, req.json())
        tier = self._tier(order["tier"])
        return {"plan": tier["name"], "keys": tier["invites"] + 1, "drive": bool(order.get("drive")), "code": emails.gift_code(order["gift_code"]),
                "state": "stopped" if order["status"] != "fulfilled" else "opened" if to else "ready"}

    def open_gift(self, req):
        body = req.json()
        order, to = self._gift_order(req, body)
        email = auth.careful_email(body.get("email"), "Your key goes to this address.")
        stopped = ApiError(409, "This gift doesn't work any more. Please ask the person who gave it to you.")
        if order["status"] != "fulfilled":
            raise stopped
        if to and to != email:
            raise ApiError(409, "This gift was already opened with another email address. If that wasn't you, write to us.")
        tier, user = self._tier(order["tier"]), self.store.get_user(email)
        mine = next((lic for lic in (user or {}).get("licences", []) if lic.get("order") == order["id"]), None)
        if mine and mine.get("revoked"):
            raise stopped
        if not mine and self._live_key(user) and not tier["invites"]:
            raise ApiError(409, "That email already has a working key, so this gift wouldn't add anything. The card still works: "
                                "use another email, or pass it on to someone else.")
        if mine and user.get("key_sent", 0) + RESEND_GAP > time.time():
            return {"ok": True, "email": email}   # sent a moment ago
        if not self.store.once_every("gift:" + order["id"], 20):   # pressed twice: one key, one email
            raise ApiError(429, "We're opening your gift. Wait half a minute, then try again.")
        if not self.store.claim_gift(order["gift_code"], email):
            raise ApiError(409, "This gift was opened a moment ago with another email address.")
        self._give_key(order, tier, email)
        user = self.store.get_user(email)
        key = next(lic["key"] for lic in user["licences"] if lic.get("order") == order["id"])
        if not mine and order.get("ref") != numbers.OWN and not self.numbers.ours(req):
            self.analytics.capture("gift_opened", licence.new_id(), {"tier": tier["id"]})   # a throwaway id: no email
        try:
            self.mail.send(email, *emails.given(self.s, tier, key, self._link(user), gift=True))
        except Exception:
            traceback.print_exc()
            raise ApiError(503, "Your gift is open and your key is ready, but the email didn't go out. Wait half a minute, then "
                                "press the button again.")
        user["key_sent"] = int(time.time())
        self.store.put_user(user)
        return {"ok": True, "email": email}

    def give_key(self, email, tier_id, pcs=None):
        """A key nobody pays for (the owner, a tester, a gift). It works like a bought one: keys page, unlocking by email,
        family keys. There is no order, so it never counts as a sale. False when its email couldn't be sent."""
        tier = dict(self._tier(tier_id))
        tier["pcs"] = pcs or tier.get("pcs", 2)
        user = self.store.get_user(email)
        if user and any(not lic.get("revoked") for lic in user.get("licences", [])):
            raise ApiError(409, "That address already has a working key. Its keys page shows it, and the app can unlock with that email.")
        if user and user["role"] != "owner":
            self._detach(user)
            user.update(role="owner", tier=None, invites_allowed=0, members=[])
            user.pop("owner", None)
        if not user:
            user = self._new_user(email, "owner", tier=tier["id"], invites_allowed=tier["invites"], members=[])
        key = self._issue(user, tier, "owner")
        self._fit_plan(user)
        self.store.put_user(user)
        try:
            self.mail.send(email, *emails.given(self.s, tier, key, self._link(user)))
        except Exception:
            traceback.print_exc()   # the key is kept: the keys page still emails a link to it
            return False
        return True

    def _send_order_emails(self, order):
        tier, drive = self._order_parts(order)
        failed = None
        for name in list(order.get("emails_left") or []):
            try:
                if name == "drive":
                    self.mail.send(order["email"], *emails.drive_ordered(self.s, drive, tier, order))
                elif name == "ship":
                    self._tell_shipper(*emails.drive_to_ship(self.s, drive, tier, order))
                elif name == "gift":
                    self.mail.send(order["email"], *emails.gift_card(self.s, tier, drive, order))
                elif name == "key":
                    user = self.store.get_user(order["email"]) or {}
                    lic = next((x for x in user.get("licences", []) if x.get("order") == order["id"]), None)
                    if not lic:   # never tick off a key nobody got
                        raise RuntimeError("the key isn't on the buyer's record")
                    if not lic.get("revoked"):
                        text = emails.purchase_added if order.get("added") else emails.welcome
                        self.mail.send(order["email"], *text(self.s, self._tier(lic["tier"]), lic["key"], self._link(user)))   # moved up since? then that plan
                elif name == "upgraded":
                    user = self.store.get_user(order["email"]) or {}
                    if self.upgrades.of(user, order["id"]):
                        self.mail.send(order["email"], *emails.upgraded(self.s, self._tier(order["upgrade"]), tier, order, self._link(user)))
                elif name == "upgrade_unused":
                    self.mail.send(order["email"], *emails.upgrade_unused(self.s, tier, order))
                elif name == "refund_due":
                    self._tell_shipper(*emails.refund_due(self.s, order, [self.store.get_order(x) or {"id": x} for x in order["owed"]]))
                elif name == "dont_ship":
                    self._tell_shipper(*emails.drive_dont_ship(self.s, drive, order))
                elif name == "refunded":
                    user = self.store.get_user(order["email"]) or {}
                    works = tier and any(not x.get("revoked") for x in user.get("licences", []))   # paid twice, say
                    if order.get("upgrade"):
                        self.mail.send(order["email"], *emails.upgrade_refunded(
                            self.s, tier, self._tier(user["tier"]) if works and user.get("tier") else None, self._link(user) if works else None))
                    else:
                        self.mail.send(order["email"], *emails.refunded(
                            self.s, tier, drive, link=self._link(user) if works else None, gift=bool(order.get("gift")), family_keys=user.get("invites_allowed", 0),
                            also=0 if order.get("gift") else self.upgrades.cents(order.get("owed", []))))
                elif name == "gift_upgrade_owed":
                    self.mail.send(self.store.get_order(order["owed"][0])["email"], *emails.gift_upgrade_owed(self.s, self.upgrades.cents(order["owed"])))
            except Exception as e:
                failed = e
                print(f"order {order['id']}: the {name} email wasn't sent: {type(e).__name__}: {e}", flush=True)
                continue
            order["emails_left"].remove(name)
            self.store.put_order(order)
        if failed:
            raise failed

    def _tell_shipper(self, subject, text):
        if self.s.orders_email:
            self.mail.send(self.s.orders_email, subject, text)
        else:
            print(f"NOBODY WAS TOLD: {subject}. Set KINSHELF_ORDERS_EMAIL or <prefix>/orders-email", flush=True)

    def _track_sale(self, order, tier, drive, repeat):
        if order.get("ref") == numbers.OWN:   # the owner's own order
            return
        cents = order.get("amount", self._price(tier, drive))
        self.analytics.capture("order_fulfilled", order["id"], {
            "tier": tier["id"] if tier else None, "drive": drive["id"] if drive else None, "revenue": cents / 100, "currency": self.s.tiers["currency"].upper(),
            "presale": bool(self.s.tiers.get("presale")), "repeat_buyer": repeat, "upgrade": bool(order.get("upgrade")), "payments": self.pay.name,
            "live": order.get("live") is True, "ref": order.get("ref") or None, "gift": bool(order.get("gift"))})

    def _detach(self, member):
        owner = self.store.get_user(member.get("owner", ""))
        if owner and member["email"] in owner.get("members", []):
            owner["members"].remove(member["email"])
            self.store.put_user(owner)

    # ---- the keys page ----
    def send_link(self, req):
        try:
            email = auth.normalize_email(req.json().get("email"))
        except ValueError:
            return {"ok": True}
        if not self.link_limit.allow(waitlist.client_ip(req.headers)):
            raise ApiError(429, "That's a lot of tries. Wait 10 minutes, then try again.")
        user = self.store.get_user(email)
        now = time.time()
        # same answer whether or not we know the email; at most one email per 10 minutes (a few a day to a new one)
        if not user:   # the account is made when the link opens, so a made-up address leaves nothing behind
            if not self.accounts.may_mail(email):
                self.mail.send(email, *emails.new_account(self.s, auth.make_token(self.s.session_key, email, 1, kind="new", seconds=auth.LINK_DAYS * 86400)))
            return {"ok": True}
        if user and user.get("link_sent", 0) + LINK_GAP < now:
            self.mail.send(email, *emails.sign_in_link(self.s, email, self._link(user)))
            self.store.set_link_sent(email, int(now))   # after sending, so a failed email can be asked for again right away
        return {"ok": True}

    def open_session(self, req):
        link = str(req.json().get("link") or "")
        new = auth.read_token(self.s.session_key, link, kind="new")
        if new and not self.store.get_user(new[0]):
            self.accounts.join(req, new[0])
        got = new or auth.read_token(self.s.session_key, link, kind="link")
        user = self.store.get_user(got[0]) if got else None
        if not user or user.get("link_version", 1) != got[1]:
            raise ApiError(401, "That link doesn't work any more. Ask for a new one below.")
        return {"token": auth.make_token(self.s.session_key, user["email"], user.get("link_version", 1)),
                "account": self._summary(user)}

    def account(self, req):
        return self._summary(self._signed_in(req))

    def sign_out_everywhere(self, req):
        user = self._signed_in(req)
        user["link_version"] = user.get("link_version", 1) + 1
        self.store.put_user(user)
        return {"ok": True}

    # ---- family invites ----
    def _owner(self, req):
        user = self._signed_in(req)
        if user["role"] != "owner":
            raise ApiError(403, "Only the person who bought Hand-Down Drive can send keys")
        return user

    def invite(self, req):
        owner = self._owner(req)
        self._give_family_key(owner, auth.careful_email(req.json().get("email"), "Their key goes to this address."), req)
        return self._summary(owner)

    def _give_family_key(self, owner, email, req):
        """One of the owner's family keys for this email: made, saved and emailed."""
        if email == owner["email"] or email in owner.get("members", []):
            raise ApiError(409, "That person already has a key from you")
        if len(owner.get("members", [])) >= owner.get("invites_allowed", 0):
            raise ApiError(409, "Every key on your plan is in use. Take one back to give it to someone else.")
        today = time.strftime("%Y-%m-%d", time.gmtime())
        sent = owner.get("invites_sent") or {}
        sent = {"day": today, "n": (sent.get("n", 0) if sent.get("day") == today else 0) + 1}
        if sent["n"] > INVITES_A_DAY:
            raise ApiError(429, "That's a lot of keys for one day. Try again tomorrow.")
        member = self.store.get_user(email)
        if member and (member["role"] == "member" or any(not lic.get("revoked") for lic in member.get("licences", []))):
            raise ApiError(409, "That email already has its own Hand-Down Drive key")
        if member:   # a free account, or refunded earlier, so no key works any more: they may join a family
            member.update(role="member", owner=owner["email"])
            for k in ("tier", "invites_allowed", "members"):
                member.pop(k, None)
        else:
            member = self._new_user(email, "member", owner=owner["email"])
            if not self.store.create_user(member):
                raise ApiError(409, "That email already has its own Hand-Down Drive key")
        key = self._issue(member, self._tier(owner["tier"]), "family", by=owner["email"])
        member["key_sent"] = int(time.time())
        self.store.put_user(member)
        owner.setdefault("members", []).append(email)
        owner["invites_sent"] = sent
        self.store.put_user(owner)
        self._send_family_key(owner, member, key)
        if not self.numbers.ours(req):
            self.analytics.capture("family_key_sent", licence.new_id(), {   # a throwaway id: no email
                "tier": owner["tier"], "keys_used": len(owner["members"]), "keys_allowed": owner.get("invites_allowed", 0)})

    def _member_of(self, owner, req):
        email = auth.normalize_email(req.json().get("email"))
        member = self.store.get_user(email)
        if email not in owner.get("members", []) or not member or member.get("owner") != owner["email"]:
            raise ApiError(409, "That person doesn't have a key from you")
        return member

    def resend_invite(self, req):
        owner = self._owner(req)
        member = self._member_of(owner, req)
        now = time.time()
        if member.get("key_sent", 0) + RESEND_GAP > now:
            raise ApiError(429, "Sent a few minutes ago. Ask them to check spam, then try again in 10 minutes.")
        key = next((lic["key"] for lic in reversed(member.get("licences", [])) if not lic.get("revoked")), None)
        if not key:
            raise ApiError(409, "That key was taken back")
        member["key_sent"] = int(now)
        self.store.put_user(member)
        self._send_family_key(owner, member, key)
        return self._summary(owner)

    def _send_family_key(self, owner, member, key):
        try:
            self.mail.send(member["email"], *emails.invite(self.s, owner["email"], key, self._link(member)))
        except Exception:
            traceback.print_exc()
            member["key_sent"] = 0   # "Send again" works right away
            self.store.put_user(member)
            raise ApiError(503, "Their key is ready, but the email didn't go out. Refresh this page, then press "
                                "Send again next to their name.")

    def uninvite(self, req):
        owner = self._owner(req)
        member = self._member_of(owner, req)
        self._revoke_all(member, by=owner["email"])
        owner["members"].remove(member["email"])
        self.store.put_user(owner)
        self.accounts.drop_key(member)
        self._change_shares(member["email"], lambda rows: rows.clear())
        return self._summary(owner)

    # ---- unlocking a drive with the buyer's email ----
    # The app sends the buyer's email, the buyer gets an email and says yes on their keys page, and the app fetches a key
    # it then checks offline like a pasted one. Knowing someone's email is never enough. The request sits on the buyer's
    # item, one at a time, for UNLOCK_WAIT seconds; the app's secret is kept only as a hash.
    @staticmethod
    def _live_licence(user):
        return next((lic for lic in reversed((user or {}).get("licences", [])) if not lic.get("revoked")), None)

    def _live_key(self, user):
        return (self._live_licence(user) or {}).get("key")

    def _ask_licence(self, user, ask):
        """The key a request is about, if that person has one yet."""
        return self._live_licence(user if ask["who"] == user["email"] else self.store.get_user(ask["who"]))

    # ---- the computers a key is used on ----
    # The app makes up a random id for its computer; nothing else about it is sent or kept. Drives and photos aren't counted.
    def _pcs(self, key):
        return int((licence.read_key(self.public_key, key) or {}).get("pcs") or 2)

    @staticmethod
    def _full(computers, computer, pcs):
        return bool(computer) and len(computers) >= pcs and all(c["id"] != computer for c in computers)

    @staticmethod
    def _computer(body):
        c = body.get("computer")
        if c is None:
            return None   # an app from before computers were counted
        if not isinstance(c, str) or not re.fullmatch(r"[0-9a-f]{32}", c):
            raise ApiError(400, "That computer id isn't one of ours")
        return c

    def _change_seats(self, lid, change):
        for _ in range(5):
            row = self.store.get_seats(lid)
            before = json.dumps(row)
            out = change(row)
            if json.dumps(row) == before or self.store.put_seats(lid, row):
                return out
        raise ApiError(503, "Something went wrong on our side. Please try again in a minute.")

    @staticmethod
    def _take_off(row, computer):
        now = int(time.time())
        row["swaps"] = [t for t in row["swaps"] if t > now - 365 * 86400]
        if len(row["swaps"]) >= SWAPS_A_YEAR:
            raise ApiError(409, f"This key has already moved to another computer {SWAPS_A_YEAR} times in a year. Write to us and we'll sort it out.")
        left = [c for c in row["computers"] if c["id"] != computer]
        if len(left) == len(row["computers"]):
            raise ApiError(409, "That computer isn't on the list any more. Refresh this page.")
        row["computers"] = left
        row["swaps"].append(now)

    def _use(self, lic, computer, replace=None):
        """Count this computer for a key. False: every place is taken by other computers."""
        pcs, now = self._pcs(lic["key"]), int(time.time())

        def change(row):
            here = next((c for c in row["computers"] if c["id"] == computer), None)
            if here:
                if here["seen"] < now - 86400:
                    here["seen"] = now
                return True
            if self._full(row["computers"], computer, pcs):
                if not replace:
                    return False
                self._take_off(row, replace)
                if self._full(row["computers"], computer, pcs):
                    return False
            row["computers"].append({"id": computer, "since": now, "seen": now})
            return True
        return self._change_seats(lic["id"], change)

    def licence_use(self, req):
        """The app, when a key is entered or first used on a computer, and once a week."""
        body = req.json()
        claims = licence.read_key(self.public_key, body.get("key")) if self.public_key else None
        computer = self._computer(body)
        if not claims or not computer:
            raise ApiError(400, "That isn't a product key")
        user = self.store.get_user(claims.get("email") or "")
        lic = next((k for k in (user or {}).get("licences", []) if k["id"] == claims["id"] and not k.get("revoked")), None)
        # a key made by hand isn't on record, and a revoked one is told so by the list of revoked keys
        return {"ok": self._use(lic, computer) if lic else True}

    def remove_computer(self, req):
        user, body = self._signed_in(req), req.json()
        lic = next((k for k in user.get("licences", []) if k["id"] == body.get("key") and not k.get("revoked")), None)
        if not lic:
            raise ApiError(409, "That key isn't on this email any more. Refresh this page.")
        self._change_seats(lic["id"], lambda row: self._take_off(row, body.get("computer")))
        return self._summary(user)

    @staticmethod
    def _open_ask(user):
        ask = user.get("unlock")
        return ask if ask and ask["at"] + UNLOCK_WAIT > time.time() else None

    def unlock_ask(self, req):
        body = req.json()
        computer = self._computer(body)
        email = auth.careful_email(body.get("email"), "The request to unlock goes to this address.")
        who = auth.careful_email(body["mine"], "The key is made for this address.") if body.get("mine") else email
        if not self.unlock_limit.allow(waitlist.client_ip(req.headers)):
            raise ApiError(429, "That's a lot of requests. Try again in a few minutes.")
        # from here on the answer is the same whether or not that email has a key
        if not self.store.once_every("unlock:" + hashlib.sha256(email.encode()).hexdigest()[:32], UNLOCK_GAP):
            raise ApiError(429, "A request went to that email a moment ago. Wait a minute, then try again.")
        secret = secrets.token_urlsafe(24)
        user = self.store.get_user(email)
        if user and self._live_key(user):
            user["unlock"] = {"hash": hashlib.sha256(secret.encode()).hexdigest(), "who": who,
                              **({"computer": computer} if computer else {}),
                              "at": int(time.time()), "state": "waiting"}
            self.store.put_user(user)
            self.mail.send(email, *emails.unlock_request(self.s, who if who != email else "", self._link(user)))
        return {"ask": secret, "code": "", "wait": UNLOCK_WAIT}   # apps up to 2.29 stop without a code

    def unlock_check(self, req):
        body = req.json()
        try:
            user = self.store.get_user(auth.normalize_email(body.get("email")))
        except ValueError:
            user = None
        ask = self._open_ask(user) if user else None
        got = hashlib.sha256(str(body.get("ask") or "").encode()).hexdigest()
        if not ask or not hmac.compare_digest(ask["hash"], got):
            return {"state": "waiting"}   # also for an email without a key: the app stops asking by itself
        if ask["state"] != "yes":
            return {"state": ask["state"]}
        key = self._live_key(user if ask["who"] == user["email"] else self.store.get_user(ask["who"]))
        return {"state": "yes", "key": key} if key else {"state": "no"}

    def unlock_answer(self, req):
        user = self._signed_in(req)
        ask = self._open_ask(user)
        if not ask or ask["state"] != "waiting":
            raise ApiError(409, "That request is too old. Ask again in the app.")
        body = req.json()
        if body.get("at") != ask["at"]:   # a newer request came in while this page was open
            raise ApiError(409, "There's a newer request. Refresh this page to see it.")
        yes = body.get("yes") is True
        if yes and ask["who"] != user["email"] and ask["who"] not in user.get("members", []):
            if user["role"] != "owner":
                raise ApiError(403, "Only the person who bought Hand-Down Drive can give someone a key.")
            if not user.get("invites_allowed"):
                raise ApiError(409, "A Personal key is for one person, so it has no key to give. They can still look through "
                                    "their copy of the drive free.")
            self._give_family_key(user, ask["who"], req)
            user = self.store.get_user(user["email"])   # with the new family key on it
        lic = self._ask_licence(user, ask)
        if yes and lic and ask.get("computer") and not self._use(lic, ask["computer"], body.get("replace")):
            raise ApiError(409, "This key is already on as many computers as it covers. Select the one to replace.")
        user["unlock"] = {**ask, "state": "yes" if yes else "no"}
        self.store.put_user(user)
        return self._summary(user)

    # ---- "Mia shared 12 people with you" ----
    # The names and face pictures are in a locked file. The family emails it itself (`share` then only tells the other app to look for it),
    # or has us email it to people on their own plan (`share_send`): passed on in memory, never saved, and we don't have its code.
    def _key_holder(self, body):
        """The person a working product key belongs to."""
        claims = licence.read_key(self.public_key, body.get("key")) if self.public_key else None
        user = self.store.get_user(claims.get("email") or "") if claims else None
        if not user or not any(k["id"] == claims["id"] and not k.get("revoked") for k in user.get("licences", [])):
            raise ApiError(400, "This needs a working product key.")
        return user

    def _change_shares(self, email, change):
        """Change someone's list. What is older than SHARE_DAYS goes each time, and DynamoDB drops the rest on that day."""
        for _ in range(5):
            row, now = self.store.get_shares(email), int(time.time())
            before = json.dumps(row["rows"])
            row["rows"] = [r for r in row["rows"] if r["at"] > now - SHARE_DAYS * 86400]
            out = change(row["rows"])
            if json.dumps(row["rows"]) == before or self.store.put_shares(
                    email, row, max([r["at"] for r in row["rows"]] or [now]) + SHARE_DAYS * 86400):
                return out
        raise ApiError(503, "Something went wrong on our side. Please try again in a minute.")

    def share(self, req):
        body = req.json()
        user = self._key_holder(body)
        to = auth.careful_email(body.get("to"), "They see in their app that you shared people.")
        if to not in self._family_of(user):
            raise ApiError(400, "That email isn't on your family plan, so their app can't tell them. The email you send is enough.")
        self._note_share(user, to, *self._share_words(user, body))
        return {"ok": True}

    def _family_of(self, user):
        """Everybody else on this person's family plan."""
        owner = user if user["role"] == "owner" else self.store.get_user(user.get("owner", "")) or {}
        return [e for e in (owner.get("email"), *owner.get("members", [])) if e and e != user["email"]]

    @staticmethod
    def _share_words(user, body):
        people, name = body.get("people"), body.get("from")
        if type(people) is not int or not 0 < people <= 5000 or not isinstance(name, str):
            raise ApiError(400, "Something is missing. Try again.")
        return people, " ".join("".join(c if c.isprintable() else " " for c in name).split())[:80] or user["email"]

    def _note_share(self, user, to, people, name):
        def change(rows):   # one from each person: the latest file is the one to open
            rows[:] = [r for r in rows if r["email"] != user["email"]]
            rows.append({"id": licence.new_id(), "email": user["email"], "from": name, "people": people, "at": int(time.time())})
        self._change_shares(to, change)

    def share_relatives(self, req):
        """The buyer sees everyone they gave a key. A relative sees only the buyer, whose email is in their own key: the
        others' addresses aren't theirs to see."""
        user = self._key_holder(req.json())
        return {"emails": user.get("members", []) if user["role"] == "owner" else [user["owner"]] if user.get("owner") else [],
                "max_file": SHARE_FILE}

    @staticmethod
    def _shared_file(text):
        """The bytes, if it is a locked file our app made: this never emails anything else."""
        bad = ApiError(400, "That isn't a file from Share people. Make it again.")
        if not isinstance(text, str):
            raise bad
        if len(text) > SHARE_FILE * 4 // 3 + 4:
            raise ApiError(400, "This file is too big for us to send. Share fewer people at a time, or leave out the face pictures.")
        try:
            raw = base64.b64decode(text, validate=True)
            first, _, locked = raw.partition(b"\n")
            head = json.loads(first) if len(first) < 1000 else None
        except (ValueError, binascii.Error, RecursionError):
            raise bad
        if not isinstance(head, dict) or set(head) != {"app", "v", "salt", "nonce"} or head["app"] != SHARE_APP or not locked:
            raise bad
        return raw

    def _just_shared(self, name, pair):
        """Was this pair here in this minute or the one before? Kept so that it goes by itself (`store.once_every` stays for good)."""
        now = int(time.time() // SHARE_GAP)
        again = self.store.count(name, f"TO#{pair}#{now}", expires=int(time.time()) + 86400, n=1)["n"] > 1
        return again or bool(self.store.counters(name, f"TO#{pair}#{now - 1}"))

    def share_send(self, req):
        """Email the locked file to people on the sender's own family plan, one email each. Nobody else can be written to from here."""
        body = req.json()
        user = self._key_holder(body)
        people, name = self._share_words(user, body)
        to = body.get("to")
        if not isinstance(to, list) or not to or not all(isinstance(e, str) for e in to):
            raise ApiError(400, "Select who gets it.")
        to = list(dict.fromkeys(e.strip().lower() for e in to))
        if set(to) - set(self._family_of(user)):
            raise ApiError(400, "Someone you selected isn't on your family plan any more. Nothing was sent. Close this and share again.")
        raw = self._shared_file(body.get("file"))
        day, sent, failed = time.strftime("%Y-%m-%d", time.gmtime()), [], []
        for email in to:
            pair = hashlib.sha256(f"{user['email']} {email}".encode()).hexdigest()[:32]
            if self._just_shared("SHAREMAIL#" + user["email"], pair):
                failed.append({"email": email, "why": "An email went to them a moment ago. Wait two minutes, then try again."})
                continue
            if self.store.count("SHAREMAIL#" + user["email"], day, expires=int(time.time()) + 2 * 86400, n=1)["n"] > SHARES_A_DAY:
                failed.append({"email": email, "why": "That's a lot of emails for one day. Try again tomorrow."})
                continue
            try:
                self.mail.send(email, *emails.shared_people(self.s, name, people, user["email"], SHARE_NAME), attach=(SHARE_NAME, raw), reply_to=user["email"])
            except Exception as e:
                print(f"a shared file wasn't sent: {type(e).__name__}", flush=True)
                failed.append({"email": email, "why": "The email didn't go out. Wait two minutes, then try again."})
                continue
            sent.append(email)
            try:
                self._note_share(user, email, people, name)
            except Exception:   # the email is out, and that is enough
                traceback.print_exc()
        return {"sent": sent, "failed": failed}

    def shares_waiting(self, req):
        user = self._key_holder(req.json())
        return {"shares": self._change_shares(user["email"], lambda rows: [dict(r) for r in rows])}

    def share_answer(self, req):
        body = req.json()
        user = self._key_holder(body)
        if body.get("yes") is True and auth.normalize_email(body.get("email")) != user["email"]:
            raise ApiError(400, "That isn't the email your key was sent to. Type that one.")
        self._change_shares(user["email"], lambda rows: rows.__setitem__(slice(None), [r for r in rows if r["id"] != body.get("id")]))
        return {"ok": True}

    # ---- for the desktop app ----
    def licence_public_key(self, req):
        return {"algorithm": "ed25519", "public_key": self.public_key, "format": licence.PREFIX}

    def licences_revoked(self, req):
        self.numbers.app_checked_in(req)
        return {"revoked": self.store.revoked()}

    def licence_check(self, req):
        claims = licence.read_key(self.public_key, req.json().get("key")) if self.public_key else None
        if not claims:
            return {"valid": False}
        return {"valid": True, "revoked": claims.get("id") in set(self.store.revoked()), "claims": claims}

    def dev_outbox(self, req):
        if not self.s.dev or not hasattr(self.mail, "recent"):
            raise ApiError(404, "Not found")
        return {"emails": self.mail.recent()}

    # ---- waitlists: the launch, and platforms that come later ----
    def waitlist_platforms(self, req):
        return {"platforms": [{"id": k, "name": v} for k, v in waitlist.open_lists(self.s).items()],
                "consent": waitlist.CONSENT}

    def join_waitlist(self, req):
        body = req.json()
        if body.get("website"):   # a hidden field people never see: only bots fill it in
            return {"ok": True}
        platform = str(body.get("platform") or "")
        if platform == waitlist.TIPS:
            return self.join_tips(req, body)
        lists = waitlist.open_lists(self.s)
        if platform not in lists:
            raise ApiError(400, "Select " + ", ".join(lists.values()))
        email = auth.careful_email(body.get("email"), "Our one email goes to this address.")
        if body.get("consent") is not True:
            raise ApiError(400, "Tick the box so we may email you when it's ready")
        if not self.waitlist_limit.allow(waitlist.client_ip(req.headers)):
            raise ApiError(429, "That's a lot of sign-ups. Try again in a few minutes.")
        wants, ref = waitlist.known_wants(self.s, body.get("wants")), self.numbers.ref_of(req, body.get("ref"))
        new = self.store.join_waitlist({"platform": platform, "email": email, "joined_at": int(time.time()),
                                        "consent": waitlist.CONSENT, **({"wants": wants} if wants else {}),
                                        **({"ref": ref} if ref else {})})
        if new and ref != numbers.OWN:
            self.analytics.capture("waitlist_joined", licence.new_id(), {"platform": platform, "wants": wants,
                                                                              "ref": ref or None})   # no email
        # the same answer either way, so the form can't be used to check who signed up
        return {"ok": True, "platform": platform, "name": lists[platform]}

    def download_link(self, req):
        """"Download it free" on a phone. Kept beside the waitlists, and the link is emailed at once."""
        body = req.json()
        if body.get("website"):   # a hidden field people never see
            return {"ok": True}
        if not self.s.sales_open:
            raise ApiError(403, "The download isn't out yet.")
        email = auth.careful_email(body.get("email"), "The link goes to this address.")
        if not self.waitlist_limit.allow(waitlist.client_ip(req.headers)):
            raise ApiError(429, "That's a lot of emails. Try again in a few minutes.")
        ref, now = self.numbers.ref_of(req, body.get("ref")), int(time.time())
        day, who = time.strftime("%Y-%m-%d", time.gmtime(now)), hashlib.sha256(email.encode()).hexdigest()[:32]
        if self.store.count("LINKMAIL#" + who, day, expires=now + 2 * 86400, n=1)["n"] > waitlist.LINKS_EACH:
            raise ApiError(429, "We emailed the link to this address already. Look in your spam folder too.")
        if self.store.count("LINKMAIL", day, expires=now + 2 * 86400, n=1)["n"] > waitlist.LINKS_ALL:
            print("DOWNLOAD LINKS: today's limit is reached (waitlist.LINKS_ALL)", flush=True)
            raise ApiError(429, f"We can't send more emails today. On your computer, open {self.s.site_url.split('//')[-1]}/download")
        try:
            self.mail.send(email, *emails.download_link(self.s, "" if ref == numbers.OWN else ref))
        except Exception as e:
            print(f"a download link wasn't sent: {type(e).__name__}", flush=True)
            raise ApiError(502, "The email didn't go out. Try again in a few minutes.") from None
        self.store.join_waitlist({"platform": waitlist.LINK, "email": email, "joined_at": now, "consent": waitlist.LINK_CONSENT, **({"ref": ref} if ref else {})})
        return {"ok": True}

    def join_tips(self, req, body):
        """The optional box on the download page. Only saved here: the emails are sent from Loops."""
        if not self.s.tips_open:
            raise ApiError(403, "These emails aren't available right now. You can download the app without them.")
        email = auth.careful_email(body.get("email"), "The link goes to this address.")
        if body.get("consent") is not True:
            raise ApiError(400, "We need your yes before we email you")
        if not self.waitlist_limit.allow(waitlist.client_ip(req.headers)):
            raise ApiError(429, "That's a lot of sign-ups. Try again in a few minutes.")
        ref = self.numbers.ref_of(req, body.get("ref"))
        self.store.join_waitlist({"platform": waitlist.TIPS, "email": email, "joined_at": int(time.time()),
                                  "consent": waitlist.TIPS_CONSENT, **({"ref": ref} if ref else {})})
        return {"ok": True}

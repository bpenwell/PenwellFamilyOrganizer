"""Free accounts: an email address somebody showed is theirs, by opening a link we sent to it. No passwords.

  GET  /api/signin           {open}: may the app ask people to sign in? It lets everybody in while this isn't a yes, so trouble here
                             (or "sign_in": false in tiers.json) never keeps a family from their photos
  POST /api/signin/ask       {email, tips, system, version} -> {ask, wait}   the app: emails the link. The same answer for every address
  POST /api/signin/check     {ask} -> {state, email, key?}   the app asks this until the link was used. With it comes the key that
                             belongs to the address, if there is one
  POST /api/signin/look      {token} -> {email, state, ago}   the page the link opens (site/signin.html)
  POST /api/signin/answer    {token, yes} opening the link is not enough: mail programs open links by themselves

On the website "Email me a link" does the same for an address we don't know yet (`App.send_link`): the account is made when the link opens.

Kept: the person's own item in the main table (role "free" until there is a key, `account` true), and one line in the waitlist table,
platform `account`, for the export: email, day, `tips` and the words they said yes to, the kind of computer and the app's version.
Only people with `tips` may get anything beside the emails they ask for.
"""
import hashlib
import re
import secrets
import time

from . import auth, emails, licence, numbers, waitlist

WAIT = 24 * 3600          # how long the link works, and how long the app waits for it
SYSTEMS = ("windows", "mac", "linux")
MAILS_EACH, MAILS_ALL = 6, 2000   # sign-in emails a day to one address, and to everybody: anyone can type any address


class Accounts:
    def __init__(self, app):
        self.app = app
        self.limit = waitlist.RateLimit(limit=20)

    def routes(self):
        return {("GET", "/api/signin"): self.is_open, ("POST", "/api/signin/ask"): self.ask, ("POST", "/api/signin/check"): self.check,
                ("POST", "/api/signin/look"): self.look, ("POST", "/api/signin/answer"): self.answer}

    def _refuse(self, status, message):
        from .app import ApiError
        raise ApiError(status, message)

    def is_open(self, req):
        sent = self.app.store.counters("SIGNINMAIL", time.strftime("%Y-%m-%d", time.gmtime())).get("n", 0)
        return {"open": self.app.s.tiers.get("sign_in") is not False and sent < MAILS_ALL}

    # ---- the app ----
    def may_mail(self, email):
        """Count one more email. "" when it may go, else who has had enough: "address" or "all"."""
        now, day = int(time.time()), time.strftime("%Y-%m-%d", time.gmtime())
        who = hashlib.sha256(email.encode()).hexdigest()[:32]
        if self.app.store.count("SIGNINMAIL#" + who, day, expires=now + 2 * 86400, n=1)["n"] > MAILS_EACH:
            return "address"
        if self.app.store.count("SIGNINMAIL", day, expires=now + 2 * 86400, n=1)["n"] > MAILS_ALL:
            print("SIGN-IN EMAILS: today's limit is reached (accounts.MAILS_ALL)", flush=True)
            return "all"
        return ""

    def ask(self, req):
        body, s = req.json(), self.app.s
        email = auth.careful_email(body.get("email"), "The link goes to this address.")
        if not self.limit.allow(waitlist.client_ip(req.headers)):
            self._refuse(429, "That's a lot of tries. Wait 10 minutes, then try again.")
        full = self.may_mail(email)
        if full == "address":
            self._refuse(429, "We emailed this address several times today. Look for the newest email, in your spam folder too.")
        if full:
            self._refuse(503, "We can't send more emails today.")   # not a 429: the app then lets them in without it
        secret = secrets.token_urlsafe(24)
        name, now = hashlib.sha256(secret.encode()).hexdigest(), int(time.time())
        self.app.store.put_counters("SIGNIN#" + name, "ASK", {
            "email": email, "tips": body.get("tips") is True, "system": body.get("system") if body.get("system") in SYSTEMS else "",
            "version": str(body.get("version") or "")[:20] if re.fullmatch(r"[0-9.]{1,20}", str(body.get("version") or "")) else "",
            "at": now, "state": "waiting", "expires": now + WAIT + 3600})
        token = auth.make_token(s.session_key, email, name, kind="signin", seconds=WAIT)
        try:
            self.app.mail.send(email, *emails.app_sign_in(s, token))
        except Exception as e:
            print(f"a sign-in link wasn't sent: {type(e).__name__}", flush=True)
            self._refuse(502, "The email didn't go out. Try again in a few minutes.")
        return {"ask": secret, "wait": WAIT}

    def _row(self, name):
        row = self.app.store.counters("SIGNIN#" + name, "ASK")
        return row if row and row["at"] + WAIT > time.time() else None

    def check(self, req):
        row = self._row(hashlib.sha256(str(req.json().get("ask") or "").encode()).hexdigest())
        if not row:
            return {"state": "over"}
        out = {"state": row["state"], "email": row["email"]}
        if row["state"] == "yes":
            key = self.app._live_key(self.app.store.get_user(row["email"]))
            if key:
                out["key"] = key
        return out

    # ---- the page the link opens ----
    def _opened(self, req):
        got = auth.read_token(self.app.s.session_key, str(req.json().get("token") or ""), kind="signin")
        row = self._row(got[1]) if got else None
        if not row:
            self._refuse(401, "This link has run out. In the app, press Email me a link again.")
        return got[1], row

    def look(self, req):
        _, row = self._opened(req)
        return {"email": row["email"], "state": row["state"], "ago": max(0, int(time.time()) - row["at"])}

    def answer(self, req):
        name, row = self._opened(req)
        if row["state"] == "waiting":
            yes = req.json().get("yes") is True
            if yes:
                self.join(req, row["email"], row["tips"], system=row["system"], version=row["version"])
            row["state"] = "yes" if yes else "no"
            self.app.store.put_counters("SIGNIN#" + name, "ASK", row)
        return {"email": row["email"], "state": row["state"]}

    # ---- the account itself ----
    def join(self, req, email, tips=None, **more):
        """This address is theirs: make the free account, or note it on the one there is. `tips`: their answer about other emails
        (the latest one counts), None when they weren't asked."""
        store = self.app.store
        user = store.get_user(email)
        if not user:
            user = self.app._new_user(email, "free", account=True)
            if not store.create_user(user):
                user = store.get_user(email)
        if not user.get("account"):
            user["account"] = True
            store.put_user(user)
        ref = numbers.OWN if self.app.numbers.ours(req) else ""
        said = {"tips": tips is True, "consent": waitlist.ACCOUNT_CONSENT if tips is True else ""}
        new = store.join_waitlist({"platform": waitlist.ACCOUNT, "email": email, "joined_at": int(time.time()), **said,
                                   **{k: v for k, v in more.items() if v}, **({"ref": ref} if ref else {})})
        if not new and tips is not None:
            store.set_tips(waitlist.ACCOUNT, email, **said)
        if new and not ref:
            self.app.analytics.capture("account_made", licence.new_id(), {"system": more.get("system") or None})   # a throwaway id: no email
        return user

    def drop_key(self, user):
        """A relative whose key was taken back keeps the free account they made; without one, nothing about them stays."""
        if user.get("account"):
            self.app.store.put_user(self.app._new_user(user["email"], "free", account=True, link_version=user.get("link_version", 1),
                                                       created_at=user.get("created_at", int(time.time()))))
        else:
            self.app.store.delete_user(user["email"])

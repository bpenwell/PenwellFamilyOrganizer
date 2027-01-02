"""Waitlists: one for the launch itself ("windows", until sales open) and one per platform that comes later.
Mac and Linux had a list until those versions came out (December 25, 2026): nobody can join one now, and the names stay for the export.

Nothing is emailed when someone joins one (that would let anyone send mail to any address from this site). The download link for
phones (LINK) is the exception, so it has daily limits.
The owner exports the list with website/waitlist_export.py and writes to each platform's list once it ships.
"""
import threading
import time

# id -> what the page and the export call it
LAUNCH = "windows"   # the launch list, for every computer: joined from every buy and download button while tiers.json says sales_open false
PLATFORMS = {
    LAUNCH: "Windows",
    "mac": "Mac",
    "linux": "Linux",
    "ios": "iPhone and iPad",
    "android": "Android",
}
COMING = ("ios", "android")   # the lists open once sales are
CONSENT = "Email me once when it's ready. Nothing else; I can ask to be removed any time."

# The optional box on the download page: kept in the same table, but nobody in it is waiting for anything, so it isn't one of the
# PLATFORMS and the numbers page leaves it out. Off until tiers.json says "tips_emails": true.
TIPS = "tips"
TIPS_CONSENT = "Email me the link and 3 more emails with tips, over about 10 days. Every email has a link to stop them."


# "Download it free" on a phone: we email the download link, and the address is kept with what was said beside the box (site/topc.js: change both
# together). It is no yes to any other email.
LINK = "link"
LINK_CONSENT = "We'll email you the link, and nothing else."
LINKS_EACH, LINKS_ALL = 3, 300   # emails a day to one address, and to everybody: anyone can type any address here


# Free accounts (accounts.py), in the same table so one export has everybody. `tips` on a row says whether they ticked this (web/account.js in the app:
# change both together). Without it they get the emails they ask for and nothing else.
ACCOUNT = "account"
ACCOUNT_CONSENT = "Also email me tips and news about the app. Every email has a link to stop them."


def open_lists(settings):
    """The lists people can join now. Once sales open, the launch list is closed: it's for sale instead."""
    return {k: v for k, v in PLATFORMS.items() if k in COMING or (k == LAUNCH and not settings.sales_open)}


def known_wants(settings, wants):
    """What someone wanted when they joined (plan, drive or free Viewer ids from tiers.json); anything else is dropped."""
    drives = (settings.tiers.get("drives") or {}).get("options", [])
    ids = {"viewer"} | {t["id"] for t in settings.tiers["tiers"]} | {d["id"] for d in drives}
    return sorted({w for w in wants if isinstance(w, str) and w in ids}) if isinstance(wants, list) else []


IP_LIMIT = 8          # sign-ups per address...
IP_WINDOW = 10 * 60   # ...per 10 minutes (per server instance: enough to stop a script, not a person)


class RateLimit:
    def __init__(self, limit=IP_LIMIT, window=IP_WINDOW):
        self.limit, self.window = limit, window
        self._hits, self._lock = {}, threading.Lock()

    def allow(self, key, now=None):
        now = time.time() if now is None else now
        with self._lock:
            if len(self._hits) > 10_000:   # keep memory small on a long-lived instance
                self._hits = {k: v for k, v in self._hits.items() if v and v[-1] > now - self.window}
            hits = [t for t in self._hits.get(key, []) if t > now - self.window]
            if len(hits) >= self.limit:
                self._hits[key] = hits
                return False
            hits.append(now)
            self._hits[key] = hits
            return True


def client_ip(headers):
    """The visitor's address: x-viewer-ip, set by our CloudFront function over whatever was sent. (The first
    X-Forwarded-For value is whatever the visitor typed; it's only used where there is no CloudFront.)"""
    return headers.get("x-viewer-ip") or (headers.get("x-forwarded-for") or "").split(",")[0].strip() or "unknown"

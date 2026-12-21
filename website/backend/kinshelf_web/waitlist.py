"""Waitlists for the platforms that aren't ready yet. Windows is out; the others take an email.

Nothing is emailed when someone joins (that would let anyone send mail to any address from this site).
The owner exports the list with website/waitlist_export.py and writes to each platform's list once it ships.
"""
import threading
import time

# id -> what the page and the export call it. Windows isn't here: it's available now.
PLATFORMS = {
    "mac": "Mac",
    "linux": "Linux",
    "ios": "iPhone and iPad",
    "android": "Android",
}
CONSENT = "Email me once when it's ready. Nothing else; I can ask to be removed any time."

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
    """The visitor's address: CloudFront puts it first in X-Forwarded-For."""
    return (headers.get("x-forwarded-for") or "").split(",")[0].strip() or "unknown"

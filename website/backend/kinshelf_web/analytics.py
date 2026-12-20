"""Site analytics with PostHog: a few server-side events, and the browser settings for site/analytics.js.

Off unless POSTHOG_KEY is set (the public project key, phc_...), so local testing and the tests send nothing.
Server events never carry an email or a licence key, and never make a person profile: the order id is the
id, and only the plan and the amount go with it. A failed send is ignored; it must never stop a sale.
Event names are listed in website/README.md (Analytics).
"""
import json
import urllib.request

DEFAULT_HOST = "https://us.i.posthog.com"


class Analytics:
    def __init__(self, key="", host=""):
        self.key = (key or "").strip()
        self.host = (host or DEFAULT_HOST).rstrip("/")
        self.sent = []          # what was sent (or would have been), for tests

    @property
    def on(self):
        return bool(self.key)

    def browser_config(self):
        """What the pages need to start PostHog, or {} when analytics is off."""
        return {"posthog": {"key": self.key, "host": self.host}} if self.on else {}

    def capture(self, event, distinct_id, props=None):
        """Sent before the request answers (Lambda stops background threads), with a 2 second limit."""
        if not self.on:
            return
        body = {"api_key": self.key, "event": event, "distinct_id": str(distinct_id),
                "properties": {"$process_person_profile": False, "$lib": "kinshelf-web", "source": "server",
                               **(props or {})}}
        self.sent.append(body)
        self._post(body)

    def _post(self, body):
        try:
            req = urllib.request.Request(self.host + "/i/v0/e/", data=json.dumps(body).encode(),
                                         headers={"Content-Type": "application/json"}, method="POST")
            urllib.request.urlopen(req, timeout=2).close()
        except Exception:   # noqa: BLE001 analytics is never worth a failed request
            pass


class Recorder(Analytics):
    """For tests: keeps events and sends nothing."""

    def __init__(self):
        super().__init__(key="phc_test")

    def _post(self, body):
        pass


def make_analytics(settings):
    return Analytics(settings.posthog_key, settings.posthog_host)

"""Email: Amazon SES in AWS, a folder of .txt files (and the console) when testing locally."""
import json
import time
from pathlib import Path


class Outbox:
    def reaches_everyone(self):
        return True

    def __init__(self, folder=""):
        self.folder = Path(folder) if folder else None
        self.sent = []

    def send(self, to, subject, text, html=None):
        msg = {"to": to, "subject": subject, "text": text, **({"html": html} if html else {}), "at": int(time.time())}
        self.sent.append(msg)
        if self.folder:
            self.folder.mkdir(parents=True, exist_ok=True)
            n = len(list(self.folder.glob("*.json"))) + 1
            (self.folder / f"{n:04d}.json").write_text(json.dumps(msg, indent=1), "utf-8")
            print(f"\n--- mock email to {to}: {subject}\n{text}\n---", flush=True)

    def recent(self, limit=50):
        if self.folder and self.folder.exists():
            files = sorted(self.folder.glob("*.json"))[-limit:]
            return [json.loads(f.read_text("utf-8")) for f in reversed(files)]
        return list(reversed(self.sent[-limit:]))


class Ses:
    def __init__(self, sender, reply_to=""):
        import boto3
        self.client = boto3.client("sesv2")
        self.sender = sender
        self.reply_to = reply_to   # the emails say "just reply", and the sender address has no inbox of its own
        self._access = (0, None)

    def reaches_everyone(self):
        """False while SES only sends to verified addresses (buyers would never get their key); None: can't tell.
        Asked at most once a minute: the answer is public (GET /api/ready)."""
        if time.time() - self._access[0] > 60:
            try:
                ok = bool(self.client.get_account().get("ProductionAccessEnabled"))
            except Exception as e:
                print(f"SES didn't say whether it may email everyone: {type(e).__name__}", flush=True)
                ok = None
            self._access = (time.time(), ok)
        return self._access[1]

    def send(self, to, subject, text, html=None):
        self.client.send_email(
            FromEmailAddress=self.sender,
            Destination={"ToAddresses": [to]},
            **({"ReplyToAddresses": [self.reply_to]} if self.reply_to else {}),
            Content={"Simple": {"Subject": {"Data": subject, "Charset": "UTF-8"},
                                "Body": {"Text": {"Data": text, "Charset": "UTF-8"},
                                         **({"Html": {"Data": html, "Charset": "UTF-8"}} if html else {})}}})


def make_mailer(settings):
    if settings.mail == "ses":
        return Ses(settings.mail_from, settings.support_email)
    return Outbox(settings.outbox_dir)

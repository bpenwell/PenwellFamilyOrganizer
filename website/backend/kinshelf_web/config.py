"""Settings from environment variables, and the price tiers from tiers.json."""
import json
import os
from dataclasses import dataclass, field
from pathlib import Path

TIERS_FILE = Path(__file__).resolve().parent.parent / "tiers.json"


def load_tiers(path=None):
    data = json.loads(Path(path or os.environ.get("KINSHELF_TIERS_FILE") or TIERS_FILE).read_text("utf-8"))
    for t in data["tiers"]:
        t["seats"] = 1 + int(t.get("invites", 0))
    return data


@dataclass
class Settings:
    site_url: str = "http://localhost:8080"
    store: str = "memory"            # memory | file | dynamodb
    store_path: str = ""             # file store
    table: str = ""                  # dynamodb table name
    mail: str = "outbox"             # outbox | ses
    mail_from: str = "Kinshelf <hello@example.com>"
    outbox_dir: str = ""
    payments: str = "mock"           # mock | stripe
    session_key: str = "dev-only-session-key-change-me"
    stripe_secret_key: str = ""
    stripe_webhook_secret: str = ""
    origin_secret: str = ""          # CloudFront adds this header; requests without it are refused
    tiers: dict = field(default_factory=load_tiers)

    @property
    def dev(self):
        return self.payments == "mock"


def _ssm_secrets(prefix):
    """Read SecureString parameters <prefix>/session-key, stripe-secret-key, stripe-webhook-secret,
    and the plain <prefix>/site-url that the CDK stack writes once CloudFront has an address."""
    import boto3
    ssm = boto3.client("ssm")
    names = [f"{prefix}/session-key", f"{prefix}/stripe-secret-key", f"{prefix}/stripe-webhook-secret",
             f"{prefix}/site-url"]
    out = {}
    resp = ssm.get_parameters(Names=names, WithDecryption=True)
    for p in resp.get("Parameters", []):
        out[p["Name"].rsplit("/", 1)[1]] = p["Value"]
    return out


def from_env(env=None):
    env = os.environ if env is None else env
    s = Settings(
        site_url=env.get("KINSHELF_SITE_URL", "http://localhost:8080").rstrip("/"),
        store=env.get("KINSHELF_STORE", "memory"),
        store_path=env.get("KINSHELF_STORE_PATH", ""),
        table=env.get("KINSHELF_TABLE", ""),
        mail=env.get("KINSHELF_MAIL", "outbox"),
        mail_from=env.get("KINSHELF_MAIL_FROM", "Kinshelf <hello@example.com>"),
        outbox_dir=env.get("KINSHELF_OUTBOX_DIR", ""),
        payments=env.get("KINSHELF_PAYMENTS", "mock"),
        session_key=env.get("KINSHELF_SESSION_KEY", "dev-only-session-key-change-me"),
        stripe_secret_key=env.get("STRIPE_SECRET_KEY", ""),
        stripe_webhook_secret=env.get("STRIPE_WEBHOOK_SECRET", ""),
        origin_secret=env.get("KINSHELF_ORIGIN_SECRET", ""),
    )
    prefix = env.get("KINSHELF_SSM_PREFIX")
    if prefix:
        sec = _ssm_secrets(prefix)
        s.session_key = sec.get("session-key", "")
        s.stripe_secret_key = sec.get("stripe-secret-key", s.stripe_secret_key)
        s.stripe_webhook_secret = sec.get("stripe-webhook-secret", s.stripe_webhook_secret)
        if not env.get("KINSHELF_SITE_URL") and sec.get("site-url"):
            s.site_url = sec["site-url"].rstrip("/")
    if s.payments != "mock" and (len(s.session_key) < 32 or s.session_key.startswith("dev-only")):
        raise RuntimeError("A real session key (32+ characters) is needed outside local testing")
    return s

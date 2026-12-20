"""Settings from environment variables, and the prices from tiers.json."""
import json
import os
from dataclasses import dataclass, field
from pathlib import Path

TIERS_FILE = Path(__file__).resolve().parent.parent / "tiers.json"


def load_tiers(path=None):
    data = json.loads(Path(path or os.environ.get("KINSHELF_TIERS_FILE") or TIERS_FILE).read_text("utf-8"))
    for t in data["tiers"]:
        t["seats"] = 1 + int(t.get("invites", 0))
        t.setdefault("list_price_cents", t["price_cents"])
    return data


def parse_prices(text):
    """'personal=pri_1,family=pri_2' -> {'personal': 'pri_1', 'family': 'pri_2'} (Paddle price ids per tier)."""
    out = {}
    for part in (text or "").split(","):
        k, _, v = part.strip().partition("=")
        if k and v:
            out[k.strip()] = v.strip()
    return out


@dataclass
class Settings:
    site_url: str = "http://localhost:8080"
    store: str = "memory"            # memory | file | dynamodb
    store_path: str = ""             # file store
    table: str = ""                  # dynamodb table name
    mail: str = "outbox"             # outbox | ses
    mail_from: str = "Kinshelf <hello@example.com>"
    outbox_dir: str = ""
    payments: str = "mock"           # mock | paddle
    session_key: str = "dev-only-session-key-change-me"
    licence_key: str = ""            # Ed25519 private key, hex; signs licence keys
    paddle_env: str = "sandbox"      # sandbox | production
    paddle_client_token: str = ""    # public: Paddle.js runs in the browser with it
    paddle_prices: dict = field(default_factory=dict)   # tier id -> Paddle price id
    paddle_webhook_secret: str = ""
    paddle_api_key: str = ""         # optional: reads the buyer's email from Paddle
    posthog_key: str = ""            # public PostHog project key (phc_...); empty = no analytics
    posthog_host: str = ""           # PostHog ingest address, e.g. https://us.i.posthog.com
    origin_secret: str = ""          # CloudFront adds this header; requests without it are refused
    tiers: dict = field(default_factory=load_tiers)

    @property
    def dev(self):
        return self.payments == "mock"


def _ssm_secrets(prefix):
    """SecureString parameters <prefix>/session-key, licence-signing-key, paddle-webhook-secret,
    paddle-api-key, and the plain <prefix>/site-url the CDK stack writes once CloudFront has an address."""
    import boto3
    names = [f"{prefix}/{n}" for n in ("session-key", "licence-signing-key", "paddle-webhook-secret",
                                       "paddle-api-key", "site-url")]
    resp = boto3.client("ssm").get_parameters(Names=names, WithDecryption=True)
    return {p["Name"].rsplit("/", 1)[1]: p["Value"] for p in resp.get("Parameters", [])}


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
        licence_key=env.get("KINSHELF_LICENCE_KEY", ""),
        paddle_env=env.get("PADDLE_ENV", "sandbox"),
        paddle_client_token=env.get("PADDLE_CLIENT_TOKEN", ""),
        paddle_prices=parse_prices(env.get("PADDLE_PRICES", "")),
        paddle_webhook_secret=env.get("PADDLE_WEBHOOK_SECRET", ""),
        paddle_api_key=env.get("PADDLE_API_KEY", ""),
        posthog_key=env.get("POSTHOG_KEY", ""),
        posthog_host=env.get("POSTHOG_HOST", ""),
        origin_secret=env.get("KINSHELF_ORIGIN_SECRET", ""),
    )
    prefix = env.get("KINSHELF_SSM_PREFIX")
    if prefix:
        sec = _ssm_secrets(prefix)
        s.session_key = sec.get("session-key", "")
        s.licence_key = sec.get("licence-signing-key", s.licence_key)
        s.paddle_webhook_secret = sec.get("paddle-webhook-secret", s.paddle_webhook_secret)
        s.paddle_api_key = sec.get("paddle-api-key", s.paddle_api_key)
        if not env.get("KINSHELF_SITE_URL") and sec.get("site-url"):
            s.site_url = sec["site-url"].rstrip("/")
    if s.payments != "mock":
        if len(s.session_key) < 32 or s.session_key.startswith("dev-only"):
            raise RuntimeError("A real session key (32+ characters) is needed outside local testing")
        if len(s.licence_key) != 64:
            raise RuntimeError("The licence signing key (64 hex characters) is missing")
    return s

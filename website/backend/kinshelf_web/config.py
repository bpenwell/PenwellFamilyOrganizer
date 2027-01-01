"""Settings from environment variables, and the prices from tiers.json."""
import json
import os
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

DEFAULT_PRODUCTS = {"personal": "kinshelf_personal", "family": "kinshelf_family",  # stripe_setup.py
                    "drive-2tb": "handdown_drive_2tb"}
TIERS_FILE = Path(__file__).resolve().parent.parent / "tiers.json"
SELLER = "InstantlyAnalyze LLC"   # who sells it: the same name as on the terms, privacy, refunds and contact pages


def load_tiers(path=None):
    data = json.loads(Path(path or os.environ.get("KINSHELF_TIERS_FILE") or TIERS_FILE).read_text("utf-8"))
    for t in data["tiers"]:
        t["seats"] = 1 + int(t.get("invites", 0))
        t.setdefault("list_price_cents", t["price_cents"])
    return apply_deal(data)


def apply_deal(data, now=None):
    """Puts the deal in tiers.json on its key while it lasts, and the usual price back after. Asked again for every
    request, because the function on AWS can stay up for days after it read the file."""
    deal = data.get("deal") or {}
    ends = datetime.fromisoformat(deal["ends"].replace("Z", "+00:00")).timestamp() if deal else 0
    on = (time.time() if now is None else now) < ends
    for t in data["tiers"]:
        t.pop("deal", None)
        t["price_cents"] = t.setdefault("usual_cents", t["price_cents"])
        if on and t["id"] == deal["tier"]:
            t["deal"] = {"name": deal["name"], "last_day": deal["last_day"], "ends": int(ends), "then_cents": t["price_cents"]}
            t["price_cents"] = int(deal["price_cents"])
    return data


def parse_prices(text):
    """'personal=prod_1,family=prod_2' -> {'personal': 'prod_1', 'family': 'prod_2'} (Stripe product ids per tier)."""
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
    waitlist_table: str = ""         # dynamodb table for the platform waitlists (keys platform, email)
    mail: str = "outbox"             # outbox | ses
    mail_from: str = "Hand-Down Drive <hello@example.com>"
    outbox_dir: str = ""
    payments: str = "mock"           # mock | stripe
    session_key: str = "dev-only-session-key-change-me"
    licence_key: str = ""            # Ed25519 private key, hex; signs licence keys
    stripe_secret_key: str = ""      # sk_test_... / sk_live_... (or a restricted rk_ key)
    stripe_webhook_secret: str = ""  # whsec_...: checks Stripe-Signature on webhooks
    stripe_products: dict = field(default_factory=lambda: dict(DEFAULT_PRODUCTS))  # tier id -> Stripe product id
    stripe_automatic_tax: bool = False   # Stripe Tax: needs head office address + registrations first
    stripe_promo_codes: bool = False     # show "Add promotion code" on the Stripe page
    posthog_key: str = ""            # public PostHog project key (phc_...); empty = no analytics
    posthog_host: str = ""           # PostHog ingest address, e.g. https://us.i.posthog.com
    origin_secret: str = ""          # CloudFront adds this header; requests without it are refused
    support_email: str = ""          # where a reply to any of our emails goes (the sending address has no mailbox)
    orders_email: str = ""           # who sets up and ships drives: gets an email per paid drive order
    numbers_email: str = ""          # the one address that can ask for a link to the numbers page; empty = nobody
    ai_project: str = ""             # Hand-Down Drive cloud (cloud_tags.py): the Bedrock project that keeps nothing; empty = off,
    #                                  or made-up answers locally. How many photos a plan has is `ai_photos` in tiers.json
    ai_model: str = "google.gemma-4-31b"   # who is asked: Bedrock's name for a model (open_models.py; bedrock.py for "us.anthropic.…"),
    #                                        or Anthropic's own ("claude-…", anthropic_api.py)
    ai_effort: str = "low"           # for Claude only
    ssm_prefix: str = ""             # where the secrets are; <prefix>/anthropic-api-key is for an ai_model at Anthropic
    ai_micros_a_photo: int = 250     # the most a plan may cost, in millionths of a dollar a photo: $5 for 20,000 photos
    ai_daily_usd: float = 5          # and the whole service, a day and a month
    ai_monthly_usd: float = 25
    tiers: dict = field(default_factory=load_tiers)

    @property
    def dev(self):
        """Local testing: fake payments, or Stripe test mode with the mock mailbox (dev_server.py --stripe)."""
        return self.payments == "mock" or (self.mail == "outbox" and not self.stripe_live and not self.origin_secret)

    @property
    def sales_open(self):
        """The launch switch in tiers.json. Anything but true means waitlist only: nothing can be bought. The deployed
        site also stays shut while Stripe is in test mode: a test card would get a real product key for nothing."""
        return self.tiers.get("sales_open") is True and not (self.deployed and self.payments == "stripe"
                                                             and not self.stripe_live)

    @property
    def tips_open(self):
        """The optional email box on the download page (tiers.json "tips_emails")."""
        return self.tiers.get("tips_emails") is True and self.sales_open

    @property
    def deployed(self):
        """Behind CloudFront, not on somebody's computer."""
        return bool(self.origin_secret)

    @property
    def stripe_live(self):
        return self.stripe_secret_key.startswith(("sk_live_", "rk_live_"))


def _ssm_secrets(prefix):
    """SecureString parameters <prefix>/session-key, licence-signing-key, stripe-secret-key,
    stripe-webhook-secret, the plain support-email and orders-email
    (kept here because this repo is public), and <prefix>/site-url, which the CDK stack writes once CloudFront
    has an address. SSM answers at most 10 names a call."""
    import boto3
    names = [f"{prefix}/{n}" for n in ("session-key", "licence-signing-key", "stripe-secret-key",
                                       "stripe-webhook-secret", "site-url", "support-email",
                                       "orders-email")]
    resp = boto3.client("ssm").get_parameters(Names=names, WithDecryption=True)
    return {p["Name"].rsplit("/", 1)[1]: p["Value"] for p in resp.get("Parameters", [])}


def _flag(v):
    return str(v or "").strip().lower() in ("1", "true", "yes", "on")


def from_env(env=None):
    env = os.environ if env is None else env
    s = Settings(
        site_url=env.get("KINSHELF_SITE_URL", "http://localhost:8080").rstrip("/"),
        store=env.get("KINSHELF_STORE", "memory"),
        store_path=env.get("KINSHELF_STORE_PATH", ""),
        table=env.get("KINSHELF_TABLE", ""),
        waitlist_table=env.get("KINSHELF_WAITLIST_TABLE", ""),
        mail=env.get("KINSHELF_MAIL", "outbox"),
        mail_from=env.get("KINSHELF_MAIL_FROM", "Hand-Down Drive <hello@example.com>"),
        outbox_dir=env.get("KINSHELF_OUTBOX_DIR", ""),
        payments=env.get("KINSHELF_PAYMENTS", "mock"),
        session_key=env.get("KINSHELF_SESSION_KEY", "dev-only-session-key-change-me"),
        licence_key=env.get("KINSHELF_LICENCE_KEY", ""),
        stripe_secret_key=env.get("STRIPE_SECRET_KEY", ""),
        stripe_webhook_secret=env.get("STRIPE_WEBHOOK_SECRET", ""),
        stripe_products={**DEFAULT_PRODUCTS, **parse_prices(env.get("STRIPE_PRODUCTS", ""))},  # names only what differs
        stripe_automatic_tax=_flag(env.get("STRIPE_AUTOMATIC_TAX")),
        stripe_promo_codes=_flag(env.get("STRIPE_PROMO_CODES")),
        posthog_key=env.get("POSTHOG_KEY", ""),
        posthog_host=env.get("POSTHOG_HOST", ""),
        origin_secret=env.get("KINSHELF_ORIGIN_SECRET", ""),
        support_email=env.get("KINSHELF_SUPPORT_EMAIL") or env.get("KINSHELF_REPLY_TO", ""),
        orders_email=env.get("KINSHELF_ORDERS_EMAIL", ""),
        numbers_email=env.get("KINSHELF_NUMBERS_EMAIL", ""),
        ai_project=env.get("KINSHELF_AI_PROJECT", ""),
        ai_model=env.get("KINSHELF_AI_MODEL") or Settings.ai_model,
        ai_effort=env.get("KINSHELF_AI_EFFORT") or Settings.ai_effort,
        ai_daily_usd=float(env.get("KINSHELF_AI_DAILY_USD") or Settings.ai_daily_usd),
        ai_monthly_usd=float(env.get("KINSHELF_AI_MONTHLY_USD") or Settings.ai_monthly_usd),
    )
    prefix = s.ssm_prefix = env.get("KINSHELF_SSM_PREFIX", "")
    if prefix:
        sec = _ssm_secrets(prefix)
        s.session_key = sec.get("session-key", "")
        s.licence_key = sec.get("licence-signing-key", s.licence_key)
        s.stripe_secret_key = sec.get("stripe-secret-key", s.stripe_secret_key)
        s.stripe_webhook_secret = sec.get("stripe-webhook-secret", s.stripe_webhook_secret)
        s.support_email = s.support_email or sec.get("support-email", "").strip()
        s.orders_email = s.orders_email or sec.get("orders-email", "").strip()
        if not env.get("KINSHELF_SITE_URL") and sec.get("site-url"):
            s.site_url = sec["site-url"].rstrip("/")
    s.orders_email = s.orders_email or s.support_email   # a paid drive must never wait unseen
    if s.payments != "mock":
        if len(s.session_key) < 32 or s.session_key.startswith("dev-only"):
            raise RuntimeError("A real session key (32+ characters) is needed outside local testing")
        if len(s.licence_key) != 64:
            raise RuntimeError("The licence signing key (64 hex characters) is missing")
        if s.payments == "stripe":
            if not s.stripe_secret_key.startswith(("sk_", "rk_")):
                raise RuntimeError("The Stripe secret key (sk_... or rk_...) is missing")
            if not s.stripe_webhook_secret.startswith("whsec_"):
                raise RuntimeError("The Stripe webhook signing secret (whsec_...) is missing")
    return s

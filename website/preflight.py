"""Before going live: checks the things that are easy to forget and can't be caught by tests.

    python website/preflight.py          lists what's still to do (exit code 1 if anything is)

It reads only files in this repo; it never calls Stripe or AWS.
"""
import json
import os
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent


def problems():
    out = []
    if json.loads((HERE / "backend" / "tiers.json").read_text("utf-8")).get("sales_open") is not True:
        out.append('backend/tiers.json: "sales_open" is false, so the site is waitlist only (set it to true last, to launch)')
    for page in ("terms.html", "privacy.html", "refunds.html"):
        text = (HERE / "site" / page).read_text("utf-8")
        fills = re.findall(r'<span class="fill">\[([^\]]+)\]</span>', text)
        if fills:
            out.append(f"site/{page}: fill in {', '.join(sorted(set(fills)))} (python3 infra/deploy.py setup)")
    for page in ("index.html", "thanks.html", "account.html", "404.html"):
        text = (HERE / "site" / page).read_text("utf-8")
        missing = [p for p in ("terms.html", "privacy.html", "refunds.html") if f'href="{p[:-5]}"' not in text and f'href="/{p[:-5]}"' not in text]
        if missing:
            out.append(f"site/{page}: footer has no link to {', '.join(missing)}")
    ctx = json.loads((ROOT / "infra" / "cdk.json").read_text("utf-8"))["context"]
    zone = ctx.get("domainName") and ctx.get("hostedZoneId")
    if not ctx.get("domainName") or not (ctx.get("hostedZoneId") or ctx.get("certificateArn")):
        out.append("infra/cdk.json: domainName + hostedZoneId (Route 53) or certificateArn for the real address "
                   "(else *.cloudfront.net)")
    if not zone and ("example.com" in (ctx.get("mailFrom") or "example.com") or not ctx.get("mailDomain")):
        out.append("infra/cdk.json: mailFrom + mailDomain for the sender SES verifies (automatic with hostedZoneId)")
    if not ctx.get("alertEmail") and not os.environ.get("KINSHELF_ALERT_EMAIL"):
        out.append("alert email for the AWS budget alarm: the ALERT_EMAIL GitHub repository variable "
                   "(or alertEmail in infra/cdk.json)")
    if not ctx.get("stripeAutomaticTax"):
        out.append("infra/cdk.json: stripeAutomaticTax is off: no sales tax is added (decide, see PRODUCTION.md)")
    app_licensing = ROOT / "familyphotos" / "licensing.py"
    if app_licensing.exists():   # the app's licence check: empty values, or KEYS_REQUIRED off, keep the app in its everything-unlocked mode
        text = app_licensing.read_text("utf-8")
        empty = [n for n in ("PUBLIC_KEY_HEX", "SITE_URL") if re.search(rf'^{n}\s*=\s*(""|\'\')', text, re.M)]
        if empty:
            out.append(f"familyphotos/licensing.py: {' and '.join(empty)} still empty (the public key "
                       "`deploy.py secrets` showed, and the site address)")
        elif re.search(r"^KEYS_REQUIRED\s*=\s*False", text, re.M):
            out.append("familyphotos/licensing.py: KEYS_REQUIRED is False: the app takes keys but locks nothing without one")
    return out


def main():
    todo = problems()
    for t in todo:
        print("TODO", t)
    print("Ready" if not todo else f"{len(todo)} thing(s) left before going live")
    return 1 if todo else 0


if __name__ == "__main__":
    sys.exit(main())

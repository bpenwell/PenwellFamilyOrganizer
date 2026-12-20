"""Before going live: checks the things that are easy to forget and can't be caught by tests.

    python website/preflight.py          lists what's still to do (exit code 1 if anything is)

It reads only files in this repo; it never calls Stripe or AWS.
"""
import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent


def problems():
    out = []
    for page in ("terms.html", "privacy.html", "refunds.html"):
        text = (HERE / "site" / page).read_text("utf-8")
        fills = re.findall(r'<span class="fill">\[([^\]]+)\]</span>', text)
        if fills:
            out.append(f"site/{page}: fill in {', '.join(sorted(set(fills)))}")
    for page in ("index.html", "thanks.html", "account.html", "404.html"):
        text = (HERE / "site" / page).read_text("utf-8")
        missing = [p for p in ("terms.html", "privacy.html", "refunds.html") if p not in text]
        if missing:
            out.append(f"site/{page}: footer has no link to {', '.join(missing)}")
    ctx = json.loads((ROOT / "infra" / "cdk.json").read_text("utf-8"))["context"]
    if "example.com" in ctx.get("mailFrom", "example.com"):
        out.append("infra/cdk.json: set mailFrom to the real sender (and mailDomain so SES verifies it)")
    if not ctx.get("domainName"):
        out.append("infra/cdk.json: domainName + certificateArn for the real address (else *.cloudfront.net)")
    if not ctx.get("alertEmail"):
        out.append("infra/cdk.json: alertEmail so the AWS budget alarm reaches someone")
    if not ctx.get("stripeAutomaticTax"):
        out.append("infra/cdk.json: stripeAutomaticTax is off: no sales tax is added (decide, see PRODUCTION.md)")
    return out


def main():
    todo = problems()
    for t in todo:
        print("TODO", t)
    print("Ready" if not todo else f"{len(todo)} thing(s) left before going live")
    return 1 if todo else 0


if __name__ == "__main__":
    sys.exit(main())

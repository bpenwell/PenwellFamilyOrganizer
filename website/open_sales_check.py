"""May the website go on sale? Asks the live site, needs no sign-in, changes nothing.

    python website/open_sales_check.py              exit code 1 while something is missing
    python website/open_sales_check.py --if-open    the same, but only when tiers.json here says "sales_open": true

GitHub runs it with --if-open on every pull request and before every deploy, so the change that opens sales can't
go live while Stripe is in test mode or Amazon only lets the site email verified addresses. If the site doesn't
answer at all that is only a warning: a broken site must stay fixable.
"""
import argparse
import json
import sys
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent


def fetch(site):
    """The site's GET /api/ready, {} when it is too old to have one, None when it doesn't answer."""
    try:
        with urllib.request.urlopen(site + "/api/ready", timeout=20) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        return {} if e.code == 404 else None
    except (OSError, ValueError):
        return None


def problems(ready):
    if not ready:
        return ["the live site is an older version: deploy main first"]
    out = []
    if ready.get("payments") != "live":
        out.append("Stripe is in test mode: python3 infra/deploy.py stripe, with the live keys")
    if ready.get("email_everyone") is False:
        out.append("Amazon SES only emails verified addresses, so buyers wouldn't get their key: request production access")
    if not ready.get("orders_mailbox"):
        out.append("nobody would be told about a drive order: supportEmail in infra/cdk.json")
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--if-open", action="store_true")
    a = ap.parse_args(argv)
    if a.if_open and json.loads((HERE / "backend" / "tiers.json").read_text("utf-8")).get("sales_open") is not True:
        print("Sales are closed in tiers.json: nothing to check.")
        return 0
    domain = json.loads((HERE.parent / "infra" / "cdk.json").read_text("utf-8"))["context"]["domainName"]
    ready = fetch(f"https://{domain}")
    if ready is None:
        print(f"::warning::{domain} didn't answer, so nothing was checked.")
        return 0 if a.if_open else 1
    todo = problems(ready)
    for t in todo:
        print("NOT READY:", t)
    if ready.get("email_everyone") is None and ready:
        print("Note: Amazon SES didn't say whether it may email everyone. Check SES > Account dashboard.")
    if ready:
        print("Sales tax at checkout:", "on" if ready.get("sales_tax") else "off (the owner's decision, see PRODUCTION.md)")
    print("Ready to open sales" if not todo else f"{len(todo)} thing(s) left before sales can open")
    return 1 if todo else 0


if __name__ == "__main__":
    sys.exit(main())

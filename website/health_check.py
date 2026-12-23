"""Does the live website answer? Opens three public addresses, needs no sign-in, changes nothing.

    python website/health_check.py                      the domain in infra/cdk.json; exit code 1 when it's broken
    python website/health_check.py https://… --tries 10 --wait 30

GitHub runs it after every deploy (website.yml) and every 4 hours (site-health.yml).
What to do when it fails: PRODUCTION.md, When something breaks.
"""
import argparse
import json
import re
import sys
import time
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent


def fetch(url):
    req = urllib.request.Request(url, headers={"User-Agent": "HandDownDrive-health-check", "Cache-Control": "no-cache"})
    with urllib.request.urlopen(req, timeout=20) as r:
        return r.read().decode("utf-8", "replace")


def _home(text):
    return "Hand-Down Drive" in text


def _tiers(text):
    return bool(json.loads(text).get("tiers"))


def _public_key(text):   # empty when the signing key is missing: no key could be made for a buyer
    return bool(re.fullmatch(r"[0-9a-f]{64}", json.loads(text).get("public_key") or ""))


CHECKS = (("/", _home), ("/api/tiers", _tiers), ("/api/licences/public-key", _public_key))


def problems(site, get=fetch):
    out = []
    for path, good in CHECKS:
        try:
            if not good(get(site + path)):
                out.append(f"{path} answered, but not with what belongs there")
        except (OSError, ValueError, AttributeError) as e:
            out.append(f"{path} didn't answer properly: {e}")
    return out


def main(argv=None, get=fetch, sleep=time.sleep):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("site", nargs="?", help="the site's address (default: the domain in infra/cdk.json)")
    ap.add_argument("--tries", type=int, default=3)
    ap.add_argument("--wait", type=float, default=20, help="seconds between tries")
    a = ap.parse_args(argv)
    site = a.site or "https://" + json.loads((HERE.parent / "infra" / "cdk.json").read_text("utf-8"))["context"]["domainName"]
    site = site.rstrip("/")
    for i in range(max(1, a.tries)):
        if i:
            sleep(a.wait)
        todo = problems(site, get)
        if not todo:
            print(f"Live: {site}")
            return 0
    for t in todo:
        print(f"::error::{site}{t}")
    print("The site is broken. What to do: website/PRODUCTION.md, When something breaks.")
    return 1


if __name__ == "__main__":
    sys.exit(main())

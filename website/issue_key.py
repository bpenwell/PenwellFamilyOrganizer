"""Sign a product key by hand: for yourself, a tester or a gift. Offline; nothing is stored or emailed.

    KINSHELF_LICENCE_SIGNING_KEY=<64 hex> python website/issue_key.py you@example.com [--tier family]

The signing key is the private key from make_licence_key.py (in AWS: SSM /handdowndrive/licence-signing-key).
The key works in the app like a bought one. It isn't on the website's records, so it has no keys page and
can't be taken back there (to stop one, add its id to the site's revoked list in DynamoDB).
"""
import argparse
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "backend"))

from kinshelf_web import licence  # noqa: E402


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("email")
    ap.add_argument("--tier", default="family", choices=["personal", "family"])
    ap.add_argument("--pcs", type=int, default=2)
    args = ap.parse_args(argv)
    private = (os.environ.get("KINSHELF_LICENCE_SIGNING_KEY") or "").strip()
    if len(private) != 64:
        ap.error("set KINSHELF_LICENCE_SIGNING_KEY to the 64-hex-character signing key")
    claims = {"id": licence.new_id(), "tier": args.tier, "email": args.email.strip().lower(), "role": "owner",
              "by": "issued", "issued": time.strftime("%Y-%m-%d", time.gmtime()), "pcs": args.pcs}
    print(licence.make_key(private, claims))
    print(f"id {claims['id']}", file=sys.stderr)


if __name__ == "__main__":
    main()

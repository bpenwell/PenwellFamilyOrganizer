"""Export the waitlists ("windows" is the launch list; Mac and Linux, closed now that those versions are out; iPhone and iPad, Android) to a CSV you can mail from.

    python website/waitlist_export.py                         every platform, from AWS (stack HandDownDriveSite)
    python website/waitlist_export.py --platform windows -o launch.csv      everyone waiting for the launch
    python website/waitlist_export.py --table <name>          a table name instead of the stack's output
    python website/waitlist_export.py --local                 the local test site's list (website/.local)

AWS mode uses your own AWS credentials (`aws configure`), read-only: it looks up the stack's
WaitlistTableName output and reads the table. One row per person per list.
Columns: platform, email, joined (UTC), consent, wants (the plans and drives they picked, if any),
ref (the ?ref= name of the link they came from, if any), system (the computer a free account signed in on).
A free account (--platform account) with an empty consent may not be written to.
"""
import argparse
import csv
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "backend"))

from kinshelf_web.store import DynamoStore, FileStore  # noqa: E402
from kinshelf_web.waitlist import ACCOUNT, LINK, PLATFORMS as WAITING, TIPS  # noqa: E402

PLATFORMS = {**WAITING, TIPS: "Tips by email", LINK: "Download link only", ACCOUNT: "Free account"}   # in the same table; the last said yes to that one email and no other


def table_from_stack(stack, region=None):
    import boto3
    cf = boto3.client("cloudformation", region_name=region)
    outputs = cf.describe_stacks(StackName=stack)["Stacks"][0].get("Outputs", [])
    for o in outputs:
        if o["OutputKey"] == "WaitlistTableName":
            return o["OutputValue"]
    sys.exit(f"Stack {stack} has no WaitlistTableName output yet. Deploy it first, or pass --table.")


def plain_cell(v):
    """Spreadsheets run a cell that starts like a formula, and strangers typed these: a ' in front keeps it text."""
    return "'" + v if isinstance(v, str) and v.startswith(("=", "+", "-", "@", "\t", "\r")) else v


def write_csv(rows, out):
    rows = [{**r, "email": plain_cell(r["email"]), "ref": plain_cell(r.get("ref") or "")} for r in rows]
    w = csv.writer(out)
    w.writerow(["platform", "email", "joined", "consent", "wants", "ref", "system"])
    for r in rows:
        joined = time.strftime("%Y-%m-%d %H:%M", time.gmtime(r.get("joined_at", 0)))
        w.writerow([PLATFORMS.get(r["platform"], r["platform"]), r["email"], joined, r.get("consent", ""),
                    " + ".join(r.get("wants", [])), r.get("ref", ""), r.get("system", "")])


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--platform", choices=sorted(PLATFORMS), help="only this platform's list")
    p.add_argument("-o", "--out", help="CSV file to write (default: print it)")
    p.add_argument("--stack", default="HandDownDriveSite", help="CloudFormation stack name (default HandDownDriveSite)")
    p.add_argument("--table", help="the waitlist table's name, instead of looking it up")
    p.add_argument("--region", help="AWS region (default: your AWS settings)")
    p.add_argument("--local", action="store_true", help="read the local test site's website/.local/store.json")
    a = p.parse_args(argv)
    if a.local:
        store = FileStore(HERE / ".local" / "store.json")
    else:
        import boto3
        if a.region:
            boto3.setup_default_session(region_name=a.region)
        store = DynamoStore("unused", a.table or table_from_stack(a.stack, a.region))
    rows = store.waitlist(a.platform)
    if a.out:
        with open(a.out, "w", newline="", encoding="utf-8") as f:
            write_csv(rows, f)
    else:
        write_csv(rows, sys.stdout)
    counts = {PLATFORMS[k]: sum(r["platform"] == k for r in rows) for k in PLATFORMS}
    print(f"{len(rows)} on the waitlist: " + ", ".join(f"{n} {k}" for k, n in counts.items()), file=sys.stderr)


if __name__ == "__main__":
    main()

"""Accounts and orders. In memory (tests), a JSON file (local testing) or DynamoDB (AWS).

One DynamoDB table, keys pk/sk:
  USER#<email>  / ACCOUNT   an owner (bought a licence), a member (invited by an owner) or free (signed in, no key)
  ORDER#<id>    / ORDER     a checkout: pending, then fulfilled once (the webhook can arrive twice)
  ORDER#gift_<code> / ORDER a gift card's code: which order it is for, and who opened it (`to`)
  SIGNIN#<hash> / ASK       somebody signing in to the app, until they used the link (accounts.py): gone after a day (`expires`)
  SIGNINMAIL#<hash> / <day> how many sign-in emails an address got that day, and SIGNINMAIL / <day> everybody: gone after two days
  LICENCES      / REVOKED   ids of licence keys the family took back (a string set)
  AIUSE#<email> / TOTAL     cloud tagging (cloud_tags.py): what the plan this person bought has used: `photos`, `micros` (millionths of
                            a dollar) and `extra`, photos the owner added by hand
  AIUSE#<id>    / MIN#...   requests one licence key made in that minute: gone within days (`expires`)
  AICLOUD       / <day>, <YYYY-MM>, SWITCH, CHECK   the whole service: what it used, `off`, and the last self check
  SHARES#<email> / SHARES   who in the family told this person that they shared people (never what): gone once answered, or after
                            30 days (`expires`, which DynamoDB deletes by itself)
  SHAREMAIL#<email> / <day> how many shared files this person had us email that day: gone after two days (`expires`)
  SHAREMAIL#<email> / TO#<hash>#<minute> somebody was sent one just now: gone after a day
  STATS         / <day>     how many visits, price list views... that day (numbers.py): totals only, nobody's details
  PAGES         / <day>#<page>.<pc or phone>   how that page did that day, a total for each step: apart so they can never fill up STATS
  HOURS, HPAGES / <hour>    the same two again by the hour (UTC), for "the last 24 hours" on that page: gone after a week (`expires`)
  PRESSES       / <hour>    presses of a buy or waitlist button that hour, by page and kind of device: gone after 200 days (`expires`)
  NOTES         / <id>      lines the owner logged on the numbers page
  ONCE          / <name>    when something that may only happen now and then last happened
An owner keeps its member emails in a list on its own item (at most a handful), so no index is needed.
Each person's licence keys (a handful at most) are a list on their own item.

The waitlist (people waiting for the launch, or for iPhone and Android) is its own table, keys platform/email, so it
can be exported or emptied without touching orders and keys. waitlist_export.py turns it into a CSV.
"""
import copy
import json
import os
import threading
import time
from pathlib import Path


# all the numbers page may read of an order or a sign-up: no email, name, address or key
ORDER_FACTS = ("status", "tier", "drive", "amount", "amount_paid", "tax", "created_at", "paid_at", "ship_status", "ref", "live", "upgrade")
WAITLIST_FACTS = ("platform", "joined_at", "wants", "ref")


def _only(row, names):
    return {k: row[k] for k in names if row.get(k) is not None}


def stat_names(events, ref):
    """The totals one hit adds to: each event, and the same again under the name of the link. A visit by itself is `ref:<ref>`."""
    return list(events) + [f"ref:{ref}" + ("" if e == "visit" else f":{e}") for e in events if ref]


class Store:
    def get_user(self, email): raise NotImplementedError
    def create_user(self, user): raise NotImplementedError      # False if it exists
    def put_user(self, user): raise NotImplementedError
    def set_link_sent(self, email, at): raise NotImplementedError
    def delete_user(self, email): raise NotImplementedError
    def get_order(self, order_id): raise NotImplementedError
    def put_order(self, order): raise NotImplementedError
    def claim_order(self, order_id): raise NotImplementedError   # pending -> fulfilled, True once
    def claim_gift(self, code, to): raise NotImplementedError    # the code is `to`'s from now on; False if it is someone else's
    def add_revoked(self, licence_id): raise NotImplementedError
    def revoked(self): raise NotImplementedError                 # sorted list of licence ids
    def join_waitlist(self, entry): raise NotImplementedError    # {platform, email, wants, ...}: False if already on it (new wants are added)
    def set_tips(self, platform, email, tips, consent): raise NotImplementedError   # a later answer about other emails
    def waitlist(self, platform=None): raise NotImplementedError  # entries, oldest first
    # numbers that only ever get added to (cloud_tags.py)
    def counters(self, name, sk): raise NotImplementedError      # {} when there are none
    def put_counters(self, name, sk, row): raise NotImplementedError
    def count(self, name, sk, expires=None, **add): raise NotImplementedError   # adds each one -> all of them
    def reserve(self, name, sk, what, n, limit, also, below): raise NotImplementedError
    # ^ adds n to `what` if that stays within limit and `also` is still below its own -> the new `what`, or None
    # the owner's numbers page (numbers.py)
    def get_seats(self, licence_id): raise NotImplementedError   # {v, computers: [{id, since, seen}], swaps: [times]}
    def put_seats(self, licence_id, row): raise NotImplementedError   # row['v'] is the version it was read at; False if it changed since
    def get_shares(self, email): raise NotImplementedError       # {v, rows: [{id, email, from, people, at}]}
    def put_shares(self, email, row, expires): raise NotImplementedError  # like put_seats; no rows left: the item goes
    def add_stats(self, day, events, ref, max_refs, kind="STATS", expires=None): raise NotImplementedError  # kind: STATS, PAGES, HOURS...; one more of each event, and `ref:<ref>:<event>`
    def stats(self, since, kind="STATS"): raise NotImplementedError            # {day: {event: count}}
    def add_note(self, note): raise NotImplementedError          # {id, at, kind, cents?}
    def delete_note(self, note_id): raise NotImplementedError
    def notes(self): raise NotImplementedError                   # newest first
    def once_every(self, name, seconds): raise NotImplementedError   # True at most once in that time
    def order_facts(self): raise NotImplementedError             # (orders cut down to ORDER_FACTS, family keys in use)
    def waitlist_facts(self): raise NotImplementedError          # waitlist rows cut down to WAITLIST_FACTS


class MemoryStore(Store):
    def __init__(self):
        self._lock = threading.RLock()
        self.users, self.orders, self._revoked = {}, {}, set()
        self._waitlist = {}   # "platform email" -> entry
        self._counters = {}   # "name sk" -> numbers
        self.seats = {}       # licence id -> the computers it is used on
        self.shares = {}      # email -> what relatives told them they shared
        self._stats, self._page_stats, self._notes, self._once = {}, {}, {}, {}
        self._hour_stats = {}   # kind -> {hour: counts}

    def _saved(self):
        pass

    def counters(self, name, sk):
        with self._lock:
            return dict(self._counters.get(f"{name} {sk}", {}))

    def put_counters(self, name, sk, row):
        with self._lock:
            self._counters[f"{name} {sk}"] = dict(row)
            self._saved()

    def count(self, name, sk, expires=None, **add):
        with self._lock:
            row = self._counters.setdefault(f"{name} {sk}", {})
            for k, n in add.items():
                row[k] = row.get(k, 0) + n
            self._saved()
            return dict(row)

    def reserve(self, name, sk, what, n, limit, also, below):
        with self._lock:
            row = self._counters.setdefault(f"{name} {sk}", {})
            if row.get(what, 0) + n > limit or row.get(also, 0) >= below:
                return None
            row[what] = row.get(what, 0) + n
            self._saved()
            return row[what]

    def get_seats(self, licence_id):
        with self._lock:
            return copy.deepcopy(self.seats.get(licence_id)) or {"v": 0, "computers": [], "swaps": []}

    def put_seats(self, licence_id, row):
        with self._lock:
            if self.seats.get(licence_id, {"v": 0})["v"] != row["v"]:
                return False
            self.seats[licence_id] = {**copy.deepcopy(row), "v": row["v"] + 1}
            self._saved()
            return True

    def get_shares(self, email):
        with self._lock:
            return copy.deepcopy(self.shares.get(email)) or {"v": 0, "rows": []}

    def put_shares(self, email, row, expires):
        with self._lock:
            if self.shares.get(email, {"v": 0})["v"] != row["v"]:
                return False
            if row["rows"]:
                self.shares[email] = {"rows": copy.deepcopy(row["rows"]), "v": row["v"] + 1, "expires": expires}
            else:
                self.shares.pop(email, None)
            self._saved()
            return True

    def get_user(self, email):
        with self._lock:
            return copy.deepcopy(self.users.get(email))

    def create_user(self, user):
        with self._lock:
            if user["email"] in self.users:
                return False
            self.users[user["email"]] = copy.deepcopy(user)
            self._saved()
            return True

    def put_user(self, user):
        with self._lock:
            self.users[user["email"]] = copy.deepcopy(user)
            self._saved()

    def set_link_sent(self, email, at):
        with self._lock:
            if email in self.users:
                self.users[email]["link_sent"] = at
                self._saved()

    def delete_user(self, email):
        with self._lock:
            self.users.pop(email, None)
            self._saved()

    def get_order(self, order_id):
        with self._lock:
            return copy.deepcopy(self.orders.get(order_id))

    def put_order(self, order):
        with self._lock:
            self.orders[order["id"]] = copy.deepcopy(order)
            self._saved()

    def claim_order(self, order_id):
        with self._lock:
            o = self.orders.get(order_id)
            if not o or o.get("status") != "pending":
                return False
            o.update(status="fulfilled", claimed_at=int(time.time()))
            self._saved()
            return True

    def claim_gift(self, code, to):
        with self._lock:
            g = self.orders.get("gift_" + code)
            if not g or g.get("to", to) != to:
                return False
            g["to"] = to
            self._saved()
            return True

    def add_revoked(self, licence_id):
        with self._lock:
            self._revoked.add(licence_id)
            self._saved()

    def revoked(self):
        with self._lock:
            return sorted(self._revoked)

    def join_waitlist(self, entry):
        with self._lock:
            k = f"{entry['platform']} {entry['email']}"
            if k in self._waitlist:
                old = self._waitlist[k]
                if set(entry.get("wants", [])) - set(old.get("wants", [])):
                    old["wants"] = sorted({*old.get("wants", []), *entry["wants"]})
                    self._saved()
                return False
            self._waitlist[k] = copy.deepcopy(entry)
            self._saved()
            return True

    def set_tips(self, platform, email, tips, consent):
        with self._lock:
            row = self._waitlist.get(f"{platform} {email}")
            if row:
                row.update(tips=tips, consent=consent)
                self._saved()

    def waitlist(self, platform=None):
        with self._lock:
            rows = [copy.deepcopy(e) for e in self._waitlist.values() if platform in (None, e["platform"])]
        return sorted(rows, key=lambda e: (e.get("joined_at", 0), e["platform"], e["email"]))

    def _kind(self, kind):
        return self._stats if kind == "STATS" else self._page_stats if kind == "PAGES" else self._hour_stats.setdefault(kind, {})

    def add_stats(self, day, events, ref, max_refs, kind="STATS", expires=None):
        with self._lock:
            counts = self._kind(kind).setdefault(day, {})
            names = {k.split(":")[1] for k in counts if k.startswith("ref:")}
            keep = ref and (ref in names or len(names) < max_refs)
            for k in stat_names(events, ref if keep else ""):
                counts[k] = counts.get(k, 0) + 1
            self._saved()

    def stats(self, since, kind="STATS"):
        with self._lock:
            return {d: dict(c) for d, c in self._kind(kind).items() if d >= since}

    def add_note(self, note):
        with self._lock:
            self._notes[note["id"]] = dict(note)
            self._saved()

    def delete_note(self, note_id):
        with self._lock:
            self._notes.pop(note_id, None)
            self._saved()

    def notes(self):
        with self._lock:
            return [dict(self._notes[k]) for k in sorted(self._notes, reverse=True)]

    def once_every(self, name, seconds):
        with self._lock:
            now = int(time.time())
            if self._once.get(name, 0) + seconds > now:
                return False
            self._once[name] = now
            self._saved()
            return True

    def order_facts(self):
        with self._lock:
            return ([_only(o, ORDER_FACTS) for o in self.orders.values() if o.get("status") != "link"],
                    sum(u.get("role") == "member" for u in self.users.values()))

    def waitlist_facts(self):
        with self._lock:
            return [_only(e, WAITLIST_FACTS) for e in self._waitlist.values()]


class FileStore(MemoryStore):
    """MemoryStore saved to one JSON file, for the local dev server."""

    def __init__(self, path):
        super().__init__()
        self.path = Path(path)
        if self.path.exists():
            data = json.loads(self.path.read_text("utf-8"))
            self.users, self.orders = data.get("users", {}), data.get("orders", {})
            self._revoked = set(data.get("revoked", []))
            self._waitlist = {f"{e['platform']} {e['email']}": e for e in data.get("waitlist", [])}
            self._counters = data.get("counters", {})
            self.seats = data.get("seats", {})
            self.shares = data.get("shares", {})
            self._stats, self._page_stats, self._notes, self._once = (data.get(k, {}) for k in ("stats", "page_stats", "notes", "once"))
            self._hour_stats = data.get("hour_stats", {})

    def _saved(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"users": self.users, "orders": self.orders,
                                   "revoked": sorted(self._revoked),
                                   "waitlist": list(self._waitlist.values()),
                                   "counters": self._counters, "seats": self.seats, "shares": self.shares, "stats": self._stats, "page_stats": self._page_stats,
                                   "hour_stats": self._hour_stats,
                                   "notes": self._notes, "once": self._once}, indent=1), "utf-8")
        os.replace(tmp, self.path)


class DynamoStore(Store):
    def __init__(self, table_name, waitlist_table=""):
        import boto3
        db = boto3.resource("dynamodb")
        self.table = db.Table(table_name)
        self.waitlist_table = db.Table(waitlist_table) if waitlist_table else None

    @staticmethod
    def _plain(item):
        if item is None:
            return None
        item = dict(item)
        item.pop("pk", None)
        item.pop("sk", None)
        # boto3 returns numbers as Decimal and string sets as set
        return json.loads(json.dumps(item, default=lambda d: sorted(d) if isinstance(d, (set, frozenset))
                                     else int(d) if d == int(d) else float(d)))

    def get_user(self, email):
        return self._plain(self.table.get_item(Key={"pk": f"USER#{email}", "sk": "ACCOUNT"}, ConsistentRead=True).get("Item"))

    def create_user(self, user):
        from botocore.exceptions import ClientError
        try:
            self.table.put_item(Item={"pk": f"USER#{user['email']}", "sk": "ACCOUNT", **user},
                                ConditionExpression="attribute_not_exists(pk)")
            return True
        except ClientError as e:
            if e.response["Error"]["Code"] == "ConditionalCheckFailedException":
                return False
            raise

    def put_user(self, user):
        self.table.put_item(Item={"pk": f"USER#{user['email']}", "sk": "ACCOUNT", **user})

    def set_link_sent(self, email, at):
        from botocore.exceptions import ClientError
        try:   # only this one value: a purchase saved a moment ago must not be written over
            self.table.update_item(Key={"pk": f"USER#{email}", "sk": "ACCOUNT"}, UpdateExpression="SET link_sent = :t",
                                   ConditionExpression="attribute_exists(pk)", ExpressionAttributeValues={":t": at})
        except ClientError as e:
            if e.response["Error"]["Code"] != "ConditionalCheckFailedException":
                raise

    def delete_user(self, email):
        self.table.delete_item(Key={"pk": f"USER#{email}", "sk": "ACCOUNT"})

    def get_order(self, order_id):
        return self._plain(self.table.get_item(Key={"pk": f"ORDER#{order_id}", "sk": "ORDER"}, ConsistentRead=True).get("Item"))

    def put_order(self, order):
        self.table.put_item(Item={"pk": f"ORDER#{order['id']}", "sk": "ORDER", **order})

    def claim_order(self, order_id):
        from botocore.exceptions import ClientError
        try:
            self.table.update_item(Key={"pk": f"ORDER#{order_id}", "sk": "ORDER"},
                                   UpdateExpression="SET #s = :f, claimed_at = :t",
                                   ConditionExpression="#s = :p",
                                   ExpressionAttributeNames={"#s": "status"},
                                   ExpressionAttributeValues={":f": "fulfilled", ":p": "pending", ":t": int(time.time())})
            return True
        except ClientError as e:
            if e.response["Error"]["Code"] == "ConditionalCheckFailedException":
                return False
            raise

    def claim_gift(self, code, to):
        from botocore.exceptions import ClientError
        try:   # two people with the same card at the same moment: one of them gets it
            self.table.update_item(Key={"pk": f"ORDER#gift_{code}", "sk": "ORDER"}, UpdateExpression="SET #t = :t",
                                   ConditionExpression="attribute_exists(pk) AND (attribute_not_exists(#t) OR #t = :t)",
                                   ExpressionAttributeNames={"#t": "to"}, ExpressionAttributeValues={":t": to})
            return True
        except ClientError as e:
            if e.response["Error"]["Code"] == "ConditionalCheckFailedException":
                return False
            raise

    def add_revoked(self, licence_id):
        self.table.update_item(Key={"pk": "LICENCES", "sk": "REVOKED"}, UpdateExpression="ADD ids :i",
                               ExpressionAttributeValues={":i": {licence_id}})

    def revoked(self):
        item = self.table.get_item(Key={"pk": "LICENCES", "sk": "REVOKED"}, ConsistentRead=True).get("Item") or {}
        return sorted(item.get("ids", set()))

    def counters(self, name, sk):
        return self._plain(self.table.get_item(Key={"pk": name, "sk": sk}, ConsistentRead=True).get("Item")) or {}

    def put_counters(self, name, sk, row):
        self.table.put_item(Item={"pk": name, "sk": sk, **row})

    def count(self, name, sk, expires=None, **add):
        names, values = {f"#{k}": k for k in add}, {f":{k}": n for k, n in add.items()}
        expr = "ADD " + ", ".join(f"#{k} :{k}" for k in add)
        if expires:
            expr, names["#expires"], values[":expires"] = "SET #expires = :expires " + expr, "expires", expires
        r = self.table.update_item(Key={"pk": name, "sk": sk}, UpdateExpression=expr, ExpressionAttributeNames=names,
                                   ExpressionAttributeValues=values, ReturnValues="ALL_NEW")
        return self._plain(r["Attributes"])

    def reserve(self, name, sk, what, n, limit, also, below):
        from botocore.exceptions import ClientError
        if n > limit:
            return None
        try:   # checked and added in one step: two keys of a family can ask at the same moment
            r = self.table.update_item(
                Key={"pk": name, "sk": sk}, UpdateExpression="ADD #w :n",
                ConditionExpression="(attribute_not_exists(#w) OR #w <= :room) AND (attribute_not_exists(#a) OR #a < :below)",
                ExpressionAttributeNames={"#w": what, "#a": also},
                ExpressionAttributeValues={":n": n, ":room": limit - n, ":below": below}, ReturnValues="UPDATED_NEW")
            return int(r["Attributes"][what])
        except ClientError as e:
            if e.response["Error"]["Code"] == "ConditionalCheckFailedException":
                return None
            raise

    def get_seats(self, licence_id):
        item = self.table.get_item(Key={"pk": f"SEATS#{licence_id}", "sk": "SEATS"}, ConsistentRead=True).get("Item")
        return self._plain(item) or {"v": 0, "computers": [], "swaps": []}

    def put_seats(self, licence_id, row):
        from botocore.exceptions import ClientError
        try:   # two computers at the same moment: the second one reads again
            self.table.put_item(Item={"pk": f"SEATS#{licence_id}", "sk": "SEATS", **row, "v": row["v"] + 1},
                                ConditionExpression="attribute_not_exists(pk) OR v = :v", ExpressionAttributeValues={":v": row["v"]})
            return True
        except ClientError as e:
            if e.response["Error"]["Code"] == "ConditionalCheckFailedException":
                return False
            raise

    def get_shares(self, email):
        item = self.table.get_item(Key={"pk": f"SHARES#{email}", "sk": "SHARES"}, ConsistentRead=True).get("Item")
        return self._plain(item) or {"v": 0, "rows": []}

    def put_shares(self, email, row, expires):
        from botocore.exceptions import ClientError
        key = {"pk": f"SHARES#{email}", "sk": "SHARES"}
        same = {"ConditionExpression": "attribute_not_exists(pk) OR v = :v", "ExpressionAttributeValues": {":v": row["v"]}}
        try:
            if row["rows"]:
                self.table.put_item(Item={**key, "rows": row["rows"], "v": row["v"] + 1, "expires": expires}, **same)
            else:
                self.table.delete_item(Key=key, **same)
            return True
        except ClientError as e:
            if e.response["Error"]["Code"] == "ConditionalCheckFailedException":
                return False
            raise

    def _waitlist_table(self):
        if self.waitlist_table is None:
            raise RuntimeError("KINSHELF_WAITLIST_TABLE is not set")
        return self.waitlist_table

    def join_waitlist(self, entry):
        from botocore.exceptions import ClientError
        entry = dict(entry)
        wants = set(entry.pop("wants", []))   # a string set, which can't be empty
        table = self._waitlist_table()
        try:
            table.put_item(Item={**entry, **({"wants": wants} if wants else {})},
                           ConditionExpression="attribute_not_exists(email)")
            return True
        except ClientError as e:
            if e.response["Error"]["Code"] != "ConditionalCheckFailedException":
                raise
        if wants:
            table.update_item(Key={"platform": entry["platform"], "email": entry["email"]},
                              UpdateExpression="ADD wants :w", ExpressionAttributeValues={":w": wants})
        return False

    def set_tips(self, platform, email, tips, consent):
        self._waitlist_table().update_item(Key={"platform": platform, "email": email}, UpdateExpression="SET tips = :t, consent = :c",
                                           ExpressionAttributeValues={":t": tips, ":c": consent})

    def waitlist(self, platform=None):
        table, rows, kw = self._waitlist_table(), [], {}
        if platform:
            from boto3.dynamodb.conditions import Key
            kw["KeyConditionExpression"] = Key("platform").eq(platform)
        while True:
            page = table.query(**kw) if platform else table.scan(**kw)
            rows += [self._plain(i) for i in page.get("Items", [])]
            if "LastEvaluatedKey" not in page:
                break
            kw["ExclusiveStartKey"] = page["LastEvaluatedKey"]
        return sorted(rows, key=lambda e: (e.get("joined_at", 0), e["platform"], e["email"]))

    # ---- the numbers page ----
    def add_stats(self, day, events, ref, max_refs, kind="STATS", expires=None):
        from botocore.exceptions import ClientError
        key = {"pk": kind, "sk": day}

        def adds(names):
            return "ADD " + ", ".join(f"#n{i} :one" for i in range(len(names))), {f"#n{i}": n for i, n in enumerate(names)}
        gone = {":gone": int(expires)} if expires else {}
        until = " SET expires = :gone" if expires else ""
        if ref:   # the names seen that day are kept too, so made-up ones can't grow the item without end
            update, names = adds(stat_names(events, ref))
            try:
                self.table.update_item(
                    Key=key, UpdateExpression=update + ", ref_names :names" + until,
                    ConditionExpression="attribute_not_exists(ref_names) OR size(ref_names) < :max OR contains(ref_names, :ref)",
                    ExpressionAttributeNames=names,
                    ExpressionAttributeValues={":one": 1, ":names": {ref}, ":ref": ref, ":max": max_refs, **gone})
                return
            except ClientError as e:
                if e.response["Error"]["Code"] != "ConditionalCheckFailedException":
                    raise
        update, names = adds(stat_names(events, ""))
        self.table.update_item(Key=key, UpdateExpression=update + until, ExpressionAttributeNames=names,
                               ExpressionAttributeValues={":one": 1, **gone})

    @staticmethod
    def _pages(read, **kw):
        while True:
            page = read(**kw)
            yield from page.get("Items", [])
            if "LastEvaluatedKey" not in page:
                return
            kw["ExclusiveStartKey"] = page["LastEvaluatedKey"]

    def _rows(self, pk, **kw):
        return self._pages(self.table.query, ExpressionAttributeValues={":p": pk, **kw.pop("values", {})}, **kw)

    def stats(self, since, kind="STATS"):
        rows = self._rows(kind, KeyConditionExpression="pk = :p AND sk >= :s", values={":s": since})
        return {r["sk"]: {k: int(v) for k, v in r.items() if k not in ("pk", "sk", "ref_names", "expires")} for r in rows}

    def add_note(self, note):
        self.table.put_item(Item={"pk": "NOTES", "sk": note["id"], **note})

    def delete_note(self, note_id):
        if note_id:
            self.table.delete_item(Key={"pk": "NOTES", "sk": note_id})

    def notes(self):
        return [self._plain(r) for r in self._rows("NOTES", KeyConditionExpression="pk = :p", ScanIndexForward=False)]

    def once_every(self, name, seconds):
        from botocore.exceptions import ClientError
        now = int(time.time())
        try:
            self.table.update_item(Key={"pk": "ONCE", "sk": name}, UpdateExpression="SET last_at = :now",
                                   ConditionExpression="attribute_not_exists(last_at) OR last_at <= :old",
                                   ExpressionAttributeValues={":now": now, ":old": now - seconds})
            return True
        except ClientError as e:
            if e.response["Error"]["Code"] == "ConditionalCheckFailedException":
                return False
            raise

    @staticmethod
    def _projection(names):   # "status" and others are reserved words, so each gets an alias
        return {"ProjectionExpression": ", ".join(f"#{n}" for n in names),
                "ExpressionAttributeNames": {f"#{n}": n for n in names}}

    def order_facts(self):
        want = self._projection(ORDER_FACTS + ("role",))
        rows = [self._plain(r) for r in self._pages(
            self.table.scan, FilterExpression="begins_with(pk, :o) OR begins_with(pk, :u)",
            ExpressionAttributeValues={":o": "ORDER#", ":u": "USER#"}, **want)]
        return ([_only(r, ORDER_FACTS) for r in rows if r.get("status") not in (None, "link")],
                sum(r.get("role") == "member" for r in rows))

    def waitlist_facts(self):
        return [self._plain(r) for r in self._pages(self._waitlist_table().scan, Select="SPECIFIC_ATTRIBUTES",
                                                    **self._projection(WAITLIST_FACTS))]


def make_store(settings):
    if settings.store == "dynamodb":
        return DynamoStore(settings.table, settings.waitlist_table)
    if settings.store == "file":
        return FileStore(settings.store_path)
    return MemoryStore()

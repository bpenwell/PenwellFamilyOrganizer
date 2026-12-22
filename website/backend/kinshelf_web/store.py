"""Accounts and orders. In memory (tests), a JSON file (local testing) or DynamoDB (AWS).

One DynamoDB table, keys pk/sk:
  USER#<email>  / ACCOUNT   an owner (bought a licence) or a member (invited by an owner)
  ORDER#<id>    / ORDER     a checkout: pending, then fulfilled once (the webhook can arrive twice)
  LICENCES      / REVOKED   ids of licence keys the family took back (a string set)
  AIUSE#<id>    / <YYYY-MM> cloud tagging requests one licence key made that month (a number)
An owner keeps its member emails in a list on its own item (at most a handful), so no index is needed.
Each person's licence keys (a handful at most) are a list on their own item.

The waitlist (people waiting for the launch, or for Mac, Linux, iPhone and Android) is its own table, keys platform/email, so it
can be exported or emptied without touching orders and keys. waitlist_export.py turns it into a CSV.
"""
import copy
import json
import os
import threading
import time
from pathlib import Path


class Store:
    def get_user(self, email): raise NotImplementedError
    def create_user(self, user): raise NotImplementedError      # False if it exists
    def put_user(self, user): raise NotImplementedError
    def set_link_sent(self, email, at): raise NotImplementedError
    def delete_user(self, email): raise NotImplementedError
    def get_order(self, order_id): raise NotImplementedError
    def put_order(self, order): raise NotImplementedError
    def claim_order(self, order_id): raise NotImplementedError   # pending -> fulfilled, True once
    def add_revoked(self, licence_id): raise NotImplementedError
    def revoked(self): raise NotImplementedError                 # sorted list of licence ids
    def join_waitlist(self, entry): raise NotImplementedError    # {platform, email, wants, ...}: False if already on it (new wants are added)
    def waitlist(self, platform=None): raise NotImplementedError  # entries, oldest first
    def add_ai_usage(self, licence_id, month, n=1): raise NotImplementedError  # -> that month's new total


class MemoryStore(Store):
    def __init__(self):
        self._lock = threading.RLock()
        self.users, self.orders, self._revoked = {}, {}, set()
        self._waitlist = {}   # "platform email" -> entry
        self.ai_usage = {}    # "licence id month" -> requests

    def _saved(self):
        pass

    def add_ai_usage(self, licence_id, month, n=1):
        with self._lock:
            k = f"{licence_id} {month}"
            self.ai_usage[k] = self.ai_usage.get(k, 0) + n
            self._saved()
            return self.ai_usage[k]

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

    def waitlist(self, platform=None):
        with self._lock:
            rows = [copy.deepcopy(e) for e in self._waitlist.values() if platform in (None, e["platform"])]
        return sorted(rows, key=lambda e: (e.get("joined_at", 0), e["platform"], e["email"]))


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
            self.ai_usage = data.get("ai_usage", {})

    def _saved(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"users": self.users, "orders": self.orders,
                                   "revoked": sorted(self._revoked),
                                   "waitlist": list(self._waitlist.values()),
                                   "ai_usage": self.ai_usage}, indent=1), "utf-8")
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

    def add_revoked(self, licence_id):
        self.table.update_item(Key={"pk": "LICENCES", "sk": "REVOKED"}, UpdateExpression="ADD ids :i",
                               ExpressionAttributeValues={":i": {licence_id}})

    def revoked(self):
        item = self.table.get_item(Key={"pk": "LICENCES", "sk": "REVOKED"}, ConsistentRead=True).get("Item") or {}
        return sorted(item.get("ids", set()))

    def add_ai_usage(self, licence_id, month, n=1):
        r = self.table.update_item(Key={"pk": f"AIUSE#{licence_id}", "sk": month}, UpdateExpression="ADD n :n",
                                   ExpressionAttributeValues={":n": n}, ReturnValues="UPDATED_NEW")
        return int(r["Attributes"]["n"])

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


def make_store(settings):
    if settings.store == "dynamodb":
        return DynamoStore(settings.table, settings.waitlist_table)
    if settings.store == "file":
        return FileStore(settings.store_path)
    return MemoryStore()

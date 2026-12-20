"""Accounts and orders. In memory (tests), a JSON file (local testing) or DynamoDB (AWS).

One DynamoDB table, keys pk/sk:
  USER#<email>  / ACCOUNT   an owner (bought a licence) or a member (invited by an owner)
  ORDER#<id>    / ORDER     a checkout: pending, then fulfilled once (the webhook can arrive twice)
  LICENCES      / REVOKED   ids of licence keys the family took back (a string set)
An owner keeps its member emails in a list on its own item (at most a handful), so no index is needed.
Each person's licence keys (a handful at most) are a list on their own item.
"""
import copy
import json
import os
import threading
from pathlib import Path


class Store:
    def get_user(self, email): raise NotImplementedError
    def create_user(self, user): raise NotImplementedError      # False if it exists
    def put_user(self, user): raise NotImplementedError
    def delete_user(self, email): raise NotImplementedError
    def get_order(self, order_id): raise NotImplementedError
    def put_order(self, order): raise NotImplementedError
    def claim_order(self, order_id): raise NotImplementedError   # pending -> fulfilled, True once
    def add_revoked(self, licence_id): raise NotImplementedError
    def revoked(self): raise NotImplementedError                 # sorted list of licence ids


class MemoryStore(Store):
    def __init__(self):
        self._lock = threading.RLock()
        self.users, self.orders, self._revoked = {}, {}, set()

    def _saved(self):
        pass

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
            o["status"] = "fulfilled"
            self._saved()
            return True

    def add_revoked(self, licence_id):
        with self._lock:
            self._revoked.add(licence_id)
            self._saved()

    def revoked(self):
        with self._lock:
            return sorted(self._revoked)


class FileStore(MemoryStore):
    """MemoryStore saved to one JSON file, for the local dev server."""

    def __init__(self, path):
        super().__init__()
        self.path = Path(path)
        if self.path.exists():
            data = json.loads(self.path.read_text("utf-8"))
            self.users, self.orders = data.get("users", {}), data.get("orders", {})
            self._revoked = set(data.get("revoked", []))

    def _saved(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"users": self.users, "orders": self.orders,
                                   "revoked": sorted(self._revoked)}, indent=1), "utf-8")
        os.replace(tmp, self.path)


class DynamoStore(Store):
    def __init__(self, table_name):
        import boto3
        self.table = boto3.resource("dynamodb").Table(table_name)

    @staticmethod
    def _plain(item):
        if item is None:
            return None
        item = dict(item)
        item.pop("pk", None)
        item.pop("sk", None)
        # boto3 returns numbers as Decimal
        return json.loads(json.dumps(item, default=lambda d: int(d) if d == int(d) else float(d)))

    def get_user(self, email):
        return self._plain(self.table.get_item(Key={"pk": f"USER#{email}", "sk": "ACCOUNT"}).get("Item"))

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

    def delete_user(self, email):
        self.table.delete_item(Key={"pk": f"USER#{email}", "sk": "ACCOUNT"})

    def get_order(self, order_id):
        return self._plain(self.table.get_item(Key={"pk": f"ORDER#{order_id}", "sk": "ORDER"}).get("Item"))

    def put_order(self, order):
        self.table.put_item(Item={"pk": f"ORDER#{order['id']}", "sk": "ORDER", **order})

    def claim_order(self, order_id):
        from botocore.exceptions import ClientError
        try:
            self.table.update_item(Key={"pk": f"ORDER#{order_id}", "sk": "ORDER"},
                                   UpdateExpression="SET #s = :f",
                                   ConditionExpression="#s = :p",
                                   ExpressionAttributeNames={"#s": "status"},
                                   ExpressionAttributeValues={":f": "fulfilled", ":p": "pending"})
            return True
        except ClientError as e:
            if e.response["Error"]["Code"] == "ConditionalCheckFailedException":
                return False
            raise

    def add_revoked(self, licence_id):
        self.table.update_item(Key={"pk": "LICENCES", "sk": "REVOKED"}, UpdateExpression="ADD ids :i",
                               ExpressionAttributeValues={":i": {licence_id}})

    def revoked(self):
        item = self.table.get_item(Key={"pk": "LICENCES", "sk": "REVOKED"}).get("Item") or {}
        return sorted(item.get("ids", set()))


def make_store(settings):
    if settings.store == "dynamodb":
        return DynamoStore(settings.table)
    if settings.store == "file":
        return FileStore(settings.store_path)
    return MemoryStore()

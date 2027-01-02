"""AWS Lambda entry point (function URL, payload format 2.0)."""
import base64

from .app import App, Request
from .config import from_env

_app = None


def handler(event, context):
    global _app
    if _app is None:
        _app = App(from_env())
    http = event.get("requestContext", {}).get("http", {})
    body = event.get("body") or ""
    body = base64.b64decode(body) if event.get("isBase64Encoded") else body.encode()
    req = Request(http.get("method", "GET"), event.get("rawPath", "/"),
                  event.get("queryStringParameters") or {},
                  {**(event.get("headers") or {}), **({"cookie": "; ".join(event["cookies"])} if event.get("cookies") else {})}, body)
    status, headers, out = _app.handle(req)
    cookie = headers.pop("Set-Cookie", "")   # this format wants them apart
    return {"statusCode": status, "headers": headers, "body": out.decode(), **({"cookies": [cookie]} if cookie else {})}

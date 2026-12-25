"""Email to an address of the domain (cdk.json `mailbox`), sent on to the owner's own inbox (`forwardTo`).

SES receives it, puts it in a private bucket and calls this. It goes out again from our own address, because a mail that
claims to be from the sender's domain but comes from us would land in spam; the sender is the reply-to. The body and attachments
aren't touched. If sending fails, Lambda tries twice more, and the words below reach the alarm (site_stack.TROUBLE).
"""
import os
from email import message_from_bytes, policy
from email.header import Header
from email.utils import formataddr, parseaddr

OURS = "X-Hand-Down-Drive-Forwarded"
# ours to set again, or only true for the first delivery. X-SES-* would let a stranger pick our sending settings
DROP = ("from", "sender", "return-path", "dkim-signature", "bcc", "disposition-notification-to", "return-receipt-to")


def split_headers(raw):
    """[(name, all its bytes, folded lines too)], and the rest of the mail from the blank line on."""
    fields, rest = [], raw
    while rest:
        end = rest.find(b"\n") + 1 or len(rest)
        line, after = rest[:end], rest[end:]
        if not line.strip(b"\r\n"):
            break
        if line[:1] in b" \t" and fields:
            fields[-1][1] += line
        else:
            fields.append([line.split(b":")[0].strip().decode("latin-1").lower(), line])
        rest = after
    return fields, rest


def rewrite(raw, address, spam=False):
    """The mail as it goes on, or None when it went through here before."""
    fields, body = split_headers(raw)
    names = {n for n, _ in fields}
    if OURS.lower() in names:
        return None
    head = b"".join(line for _, line in fields)
    sender = message_from_bytes(head + b"\r\n", policy=policy.default)["from"]
    name, sent_by = parseaddr(str(sender or ""))
    show = " ".join((name or sent_by or "Unknown sender").split())
    new = [f"From: {formataddr((str(Header(show + ' (to ' + address.split('@')[0] + ')', 'utf-8').encode(linesep='')), address))}",
           f"{OURS}: 1"]
    if "reply-to" not in names and sent_by.isascii() and "@" in sent_by:
        new.append(f"Reply-To: {' '.join(sent_by.split())}")
    out = "".join(line + "\r\n" for line in new).encode("ascii")
    for field, line in fields:
        if field in DROP or field.startswith("x-ses-"):
            continue
        if field == "subject" and spam:
            line = b"Subject: [Spam?]" + line.split(b":", 1)[1]
        out += line if line.endswith(b"\n") else line + b"\r\n"
    return out + (body or b"\r\n")


def handler(event, context, s3=None, ses=None):
    if s3 is None:
        import boto3
        s3, ses = boto3.client("s3"), boto3.client("sesv2")
    for record in event["Records"]:
        mail, receipt = record["ses"]["mail"], record["ses"]["receipt"]
        if receipt.get("virusVerdict", {}).get("status") == "FAIL":
            print("A mail with a virus was left out:", mail["messageId"])
            continue
        raw = s3.get_object(Bucket=os.environ["BUCKET"], Key=mail["messageId"])["Body"].read()
        address = receipt["recipients"][0].lower()
        out = rewrite(raw, address, spam=receipt.get("spamVerdict", {}).get("status") == "FAIL")
        if out is None:
            print("Went through here before, stopped:", mail["messageId"])
            continue
        try:
            ses.send_email(FromEmailAddress=address, Destination={"ToAddresses": [os.environ["FORWARD_TO"]]},
                           Content={"Raw": {"Data": out}})
        except Exception:
            print("A mail to the owner wasn't sent on:", mail["messageId"])   # no names or addresses in the log
            raise

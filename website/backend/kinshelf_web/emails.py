"""The emails the site sends, as (subject, plain text), and the ones with a key as (subject, plain text, HTML). Readers aren't technical: every email says what to do
next, in steps, with the names they'll see on screen in the app (Manage, More tools, Product key, Save key)."""
import time
from html import escape

from . import email_guide
from .config import SELLER


def _keys_page(s, link):
    return f"{s.site_url}/account.html#link={link}"


def _download(s):
    return (s.tiers.get("viewer") or {}).get("download_url") or s.site_url


def _contact(s):
    return f"reply to this email or write to {s.support_email}" if s.support_email else "just reply to this email"


def _key_block(key):
    return f"Your product key (copy all of it, from KS1 to the end):\n\n{key}\n"


TWO_DRIVES = "Don't delete from your phone until the photos open on two drives."


def _how_to(s):
    """The steps to use a key. During the pre-order there is nothing to unlock yet, so they are for later."""
    presale = s.tiers.get("presale")
    if presale:
        return ("YOU DON'T NEED THE KEY YET\n"
                "This is a pre-order. Until the paid version comes out, everything in Hand-Down Drive is free.\n"
                f"You can start today: {_download(s)}\n\n"
                "WHEN THE PAID VERSION COMES OUT\n"
                "  1. Open Hand-Down Drive. When it offers the new version, click Update and restart.\n"
                "  2. Click Manage, open More tools, and choose Product key.\n"
                "  3. Paste the key and click Save key. (Or type this email address there and approve the email we\n"
                "     send you.) You can now bring in photos from your phone,\n"
                "     name everyone, add stories and tags, fix dates and clean up.\n"
                f"\n{TWO_DRIVES}\n")
    return ("FIRST, GET THE APP\n"
            "On your Windows computer, download Hand-Down Drive. It's free:\n"
            f"{_download(s)}\n"
            "Put the file on your photo drive and double-click it. If Windows says \"Windows protected your PC\", click\n"
            "More info, then Run anyway: it does that for new programs.\n\n"
            "NEXT, IN THE APP\n"
            "The app asks \"Do you have a product key?\". Type the email address this email came to, and click\n"
            "Email me a link. Don't see the question? Click Unlock everything at the top.\n\n"
            "LAST, IN YOUR INBOX\n"
            f"We send you a new email, not this one. Look for \"{email_guide.UNLOCK_SUBJECT}\". Open it, click the link and press\n"
            "Approve. Then go back to the app. It unlocks by itself. Can't find the email? Look in your spam folder.\n\n"
            "You can now bring in photos from your phone, name everyone, add stories and tags, fix dates and clean up.\n"
            f"\n{TWO_DRIVES}\n")


def _key_first(s, key):
    return _key_block(key) + "\n" if s.tiers.get("presale") else ""


def _key_last(s, key):
    """The key is rarely needed (the email address unlocks), so it comes at the end, for whoever would rather paste it."""
    return "" if s.tiers.get("presale") else (
        "\nRATHER PASTE A PRODUCT KEY?\nIn the app, click Paste the key instead, paste it and click Save key. " + _key_block(key))


def _sold_by():
    return f"Hand-Down Drive is sold by {SELLER}.\n"


def _refund_line(s):
    if s.tiers.get("presale"):
        return f"Changed your mind before then? For a full refund, {_contact(s)}.\n" + _sold_by()
    return f"Not right for your family? You have 30 days to get a full refund: {_contact(s)}.\n" + _sold_by()


def _family_page(s, tier, link):
    if tier["invites"]:
        return (f"SHARE IT WITH FAMILY\nYou can send {tier['invites']} more keys to family members. Open your keys page "
                f"and type their\nemail; each person gets a key of their own:\n{_keys_page(s, link)}\n")
    return f"LOST THE KEY LATER?\nYour keys page always has it:\n{_keys_page(s, link)}\n"


LINK_NOTE = ("That link works for 7 days and is only for you. After that, the page emails you a fresh one.\n")


def _guide(s, tier, link, title, intro, **more):
    """The HTML of a key email. None during a pre-order: its steps are for later, so that email stays plain text."""
    if s.tiers.get("presale"):
        return None
    return email_guide.key_email(s, tier, _keys_page(s, link), _download(s), title, intro, **more)


def welcome(s, tier, key, link):
    return (f"Your Hand-Down Drive {tier['name']} key", f"""Thank you for buying Hand-Down Drive {tier['name']}. Please keep this email.

{_key_first(s, key)}{_how_to(s)}
The key works on {tier.get('pcs', 2)} of your computers. You paid once: there is no account, no password and
nothing more to pay. The key is checked on your own computer.

{_family_page(s, tier, link)}{LINK_NOTE}
{_refund_line(s)}{_key_last(s, key)}""", _guide(s, tier, link, "Thank you! Let's get you started.",
                 [f"You bought <b>Hand-Down Drive {escape(tier['name'])}</b>. Please keep this email."]))


def given(s, tier, key, link):
    """A key given away on the numbers page: nobody paid, so no thanks for buying and no refund line."""
    return (f"Your Hand-Down Drive {tier['name']} key", f"""Here is your Hand-Down Drive {tier['name']} key. There's nothing to pay. Please keep this email.

{_key_first(s, key)}{_how_to(s)}
The key works on {tier.get('pcs', 2)} of your computers, and is checked on your own computer.

{_family_page(s, tier, link)}{LINK_NOTE}{_key_last(s, key)}""", _guide(
        s, tier, link, "Hand-Down Drive is yours.",
        [f"It's for <b>Hand-Down Drive {escape(tier['name'])}</b>. There's nothing to pay. Please keep this email."], paid=False))


def purchase_added(s, tier, key, link):
    return (f"Your Hand-Down Drive {tier['name']} key", f"""Thank you! Hand-Down Drive {tier['name']} was added to this email address. Please keep this email.

{_key_first(s, key)}{_how_to(s)}
All your keys are on your keys page:
{_keys_page(s, link)}
{LINK_NOTE}
{_refund_line(s)}{_key_last(s, key)}""", _guide(s, tier, link, "Thank you! It's been added.",
                 [f"<b>Hand-Down Drive {escape(tier['name'])}</b> was added to this email address. Please keep this email. "
                  f"All your keys are on {email_guide._a(_keys_page(s, link), 'your keys page')}."]))


def invite(s, owner_email, key, link):
    who = escape(owner_email)
    return (f"{owner_email} sent you a Hand-Down Drive key", f"""{owner_email} bought Hand-Down Drive for the family and sent you a key of your own.
It's already paid for. You don't need to buy anything or sign up.

Hand-Down Drive shows the photos on the family drive by year, by person and by place, with search.
It runs on your own Windows computer. Anyone can look through the photos free, without a key. With your key
you can also name everyone, add stories and tags, fix dates and clean up duplicates, on your own copy.

The key doesn't include any photos. For those, ask {owner_email} for a copy of the family drive.

{_key_first(s, key)}{_how_to(s)}
Your keys page, if you need the key again:
{_keys_page(s, link)}
{LINK_NOTE}
Don't know {owner_email}? Then ignore this email; nothing happens.
{_key_last(s, key)}""", _guide(s, {"invites": 0}, link, "You've been given a key.", [
        f"<b>{who}</b> bought Hand-Down Drive for the family and sent you a key of your own. "
        "It's already paid for. You don't need to buy anything or sign up.",
        "Hand-Down Drive shows the photos on the family drive by year, by person and by place, with search. It runs on your own "
        "Windows computer. Anyone can look through the photos free, without a key. With your key you can also name everyone, add "
        "stories and tags, fix dates and clean up duplicates, on your own copy.",
        f"The key doesn't include any photos. For those, ask {who} for a copy of the family drive."],
        paid=False, last=f"Don't know {who}? Then ignore this email; nothing happens."))


def unlock_request(s, who, link):
    head = f"{who} wants to unlock Hand-Down Drive with a key from you." if who else \
        "You asked to unlock Hand-Down Drive on a computer."
    return (email_guide.UNLOCK_SUBJECT, f"""{head}

Click this link, then press Approve:
{_keys_page(s, link)}

The app then unlocks by itself. There's nothing to copy or type.

The request lasts 30 minutes. {f"Don't know {who}?" if who else "Wasn't it you?"} Ignore this email and nothing happens.
The link is only for you, so don't forward it.
""")


def sign_in_link(s, email, link):
    return ("Your Hand-Down Drive keys", f"""Here is the link to your Hand-Down Drive keys:

{_keys_page(s, link)}

It works for 7 days and is only for you. If you didn't ask for it, ignore this email: nothing changes.
""")


def refunded(s, tier, drive=None, link=None, family_keys=0):
    """`link`: they have another key that still works (someone who paid twice
    and got one payment back), with `family_keys` to give away."""
    what = " and ".join(x for x in (f"Hand-Down Drive {tier['name']}" if tier else "",
                                    f"the {drive['name']}" if drive else "") if x)
    keys = ("\nThe key from that order no longer works"
            + (", and neither do the family keys that came with it" if tier["invites"] else "") + ".\n"
            "You can still look through your photos, search and play videos free, and nothing on your drive\n"
            "changes: the names, stories, tags and fixes you made stay.\n") if tier else ""
    if tier and link:
        keys = ("\nThe key from that order no longer works. You have another key that does. If the app says yours stopped,\n"
                f"copy the working one from your keys page and paste it in:\n{_keys_page(s, link)}\n"
                + (f"You can still give {family_keys} family keys.\n" if family_keys else
                   "The family keys that came with that order no longer work.\n" if tier["invites"] else ""))
    if drive:
        keys += ("\nSending the drive back? Copy your photos off it first: we wipe every drive that comes back.\n")
    return (f"Your {what} refund".replace("Your the ", "Your "), f"""Your payment for {what} was refunded in full.
Banks usually show it within 5 to 10 days.
{keys}
If this was a mistake, {_contact(s)}.
""")


def _money(s, cents):
    return f"${cents / 100:,.2f}".replace(".00", "") if s.tiers.get("currency", "usd") == "usd" else \
        f"{cents / 100:,.2f} {s.tiers.get('currency', '').upper()}"


def _address(order):
    ship = order.get("ship_to") or {}
    a = ship.get("address") or {}
    lines = [ship.get("name", ""), a.get("line1", ""), a.get("line2", ""),
             " ".join(x for x in (a.get("city", ""), a.get("state", ""), a.get("postal_code", "")) if x), a.get("country", "")]
    return "\n".join("  " + x for x in lines if x) or "  (the address you gave when you paid)"


def _model(drive):
    return f" ({drive['model']}, model {drive['model_number']})" if drive.get("model") else ""


def drive_ordered(s, drive, tier, order):
    ships = (s.tiers.get("drives") or {}).get("ships_in", "It ships in a few business days")
    key = (f"\nYour Hand-Down Drive {tier['name']} key comes in its own email. Keep that email. You can look\n"
           "through your photos without the key, and you need it to bring in phone photos, name everyone and add stories.\n") if tier else \
        ("\nHand-Down Drive is on it. Without a key you can look through your photos, search, play\n"
         f"videos and name three people. To name everyone, add stories or fix dates, buy a key: {s.site_url}/#pricing\n")
    return (f"Your Hand-Down Drive {drive['name']} is being set up", f"""Thank you! We're setting up your {drive['name']}{_model(drive)}.

We put the newest Hand-Down Drive on it, check the drive, and ship it to:
{_address(order)}

{ships}. We'll email you the tracking number. If it can't leave on time,
we'll email you a new date, and you can wait or cancel for a full refund.
{key}
When it arrives:
  1. Plug it into a Windows 10 or 11 computer.
  2. Open the drive and double-click HandDownDrive.exe. If Windows says "Windows protected your PC", click
     More info, then Run anyway: it says that about new programs.
  3. Copy your photos onto it. Already use Hand-Down Drive on another drive? Open that one, click Manage,
     then Hand down a copy, and choose the new drive: every name, tag and story goes with it.

{TWO_DRIVES}

Not right for your family? You have 30 days after it arrives to send it back:
{s.site_url}/refunds.html#returns

Order {order['id']}. Questions? To reach us, {_contact(s)}.
{_sold_by()}""")


def ship_by(paid_at, days=5):
    """The last day a drive may leave: `days` weekdays after payment (tiers.json "ships_in" says 3 to 5)."""
    t = paid_at
    while days:
        t += 86400
        days -= time.gmtime(t).tm_wday < 5
    return time.strftime("%A, %B %d", time.gmtime(t)).replace(" 0", " ")


def drive_to_ship(s, drive, tier, order):
    return (f"Drive order to ship: {drive['name']}{' + ' + tier['name'] if tier else ''}", f"""A paid drive order is waiting to be set up and shipped.

Order:    {order['id']}
Drive:    {drive['name']}{_model(drive)}
Key:      {tier['name'] + ' (emailed to the buyer)' if tier else 'none (free Viewer only)'}
Paid:     {_money(s, order.get('amount_paid') or order.get('amount') or 0)}
Buyer:    {order['email']}
Ship by:  {ship_by(order.get('claimed_at') or time.time())}
Ship to:
{_address(order)}

Can't make that day? Before it passes, email the buyer a new date and offer to cancel for a full refund
(ready-made text: website/PRODUCTION.md, Drives).

Set up: put the latest HandDownDrive.exe at the top of the drive (see website/PRODUCTION.md, Drives).
""")


def drive_hold(s, drive, order):
    return (f"HOLD: {drive['name']} order is disputed", f"""The buyer's bank is disputing this payment. Please don't ship the drive until it's settled.

Order:    {order['id']}
Drive:    {drive['name']}
Buyer:    {order['email']}

Answer the dispute in Stripe (Payments, Disputes) before its deadline. If you win, ship the drive. If you lose, the site
stops the key and sends you a DON'T SHIP email.
""")


def drive_dont_ship(s, drive, order):
    return (f"DON'T SHIP: {drive['name']} order was refunded", f"""This drive order was refunded or charged back.

Order:    {order['id']}
Drive:    {drive['name']}
Buyer:    {order['email']}

If it hasn't left yet, don't send it. If it's on its way or there already, email the buyer the address to send it back to.
""")

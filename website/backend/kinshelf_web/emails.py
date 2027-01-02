"""The emails the site sends, as (subject, plain text), and for the ones with a key (subject, plain text, HTML):
email_receipt.py draws those, with the key behind a link. Change the words in both. Readers aren't technical: every email says what to do
next, in order, with the names they'll see on screen in the app (Unlock everything, Email me a link, Save key)."""
import time

from . import email_receipt, licence
from .config import SELLER


def _keys_page(s, link):
    return f"{s.site_url}/account#link={link}"


def _download(s):
    """Our download page: it has the app for each computer and how to open it. Before launch that page offers nothing yet."""
    return f"{s.site_url}/download" if s.sales_open else (s.tiers.get("viewer") or {}).get("download_url") or s.site_url


def _contact(s):
    return f"reply to this email or write to {s.support_email}" if s.support_email else "just reply to this email"


def _key_block(key):
    return f"Your product key (copy all of it, from KS1 to the end):\n\n{key}\n"


TWO_DRIVES = "Don't delete from your phone until the photos open on two drives."


def _how_to(s):
    """How to unlock. During the pre-order there is nothing to unlock yet, so it is for later."""
    head = ("YOU DON'T NEED THE KEY YET\n"
            "This is a pre-order. Until the paid version comes out, everything in Hand-Down Drive is free.\n"
            f"You can start today: {_download(s)}\n\n"
            "WHEN THE PAID VERSION COMES OUT\n"
            "Open Hand-Down Drive and click Update and restart.\n\n") if s.tiers.get("presale") else \
        ("OPEN HAND-DOWN DRIVE ON YOUR COMPUTER\n"
         f"Don't have it yet? It's a free download for Windows, Mac and Linux:\n{_download(s)}\n"
         "On Windows, put the file on your photo drive and double-click it. If it says \"Windows protected your PC\",\n"
         "click More info, then Run anyway.\n"
         "On a Mac, drag the app onto Applications and open it. If the Mac stops it, click Done, then open System\n"
         "Settings, Privacy & Security, scroll down and click Open Anyway.\n"
         "Computers do that for new programs. The download page has every step, for Linux too.\n\n")
    return head + ("TYPE YOUR EMAIL ADDRESS IN THE APP\n"
                   "When it asks for your email, type this address and click Email me a link. If it doesn't ask, click\n"
                   "Unlock everything at the top.\n\n"
                   "THEN CHECK YOUR EMAIL\n"
                   "Open the new one from us. Click the link in it, then press the button on the page. The app\n"
                   "unlocks by itself, and you can bring in photos from your phone, name everyone, add stories\n"
                   "and tags, fix dates and clean up.\n\n"
                   "Rather use the key? Choose Paste the key instead, paste it and click Save key.\n"
                   f"\n{TWO_DRIVES}\n")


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


LINK_NOTE = ("That link works for 7 days and is only for you. After that, ask for a new one on the same page.\n")


def _html(s, tier, key, link, title, intro, paid=True, invited_by=""):
    """The same email as the plain text beside it, as HTML."""
    if tier["invites"] and not invited_by:
        keys = ("Share it with family", "Type their email address on your keys page. Each person gets a key of their own.", "Send keys to family")
    else:
        keys = ("Your keys page", "Your key is always there if you need it.", "Open your keys page")
    contact = ["reply to this email"] + ([" or write to ", (s.support_email, f"mailto:{s.support_email}")] if s.support_email else [])
    foot = [f"Works on {tier.get('pcs', 2)} of your computers." + (
        " You paid once. There's no password, and nothing more to pay." if paid else "")]
    if paid:
        foot.append([("Changed your mind before then? For a full refund, " if s.tiers.get("presale") else
                      "Not right for your family? You have 30 days to get a full refund: "), *contact, "."])
    if invited_by:
        foot.append(f"Don't know {invited_by}? Then ignore this email; nothing happens.")
    foot.append(_sold_by().strip())
    return email_receipt.page(
        s, title=title, intro=intro, email=licence.key_email(key) or "this email address", download=_download(s), keys_page=_keys_page(s, link),
        keys_head=keys[0], keys_text=keys[1], keys_words=keys[2], link_note=LINK_NOTE.strip(), two_drives=TWO_DRIVES, foot=foot,
        preview="Download the app, then unlock it with your email address.")


def welcome(s, tier, key, link):
    return (f"Your Hand-Down Drive {tier['name']} key", f"""Thank you for buying Hand-Down Drive {tier['name']}. Please keep this email.

{_key_block(key)}
{_how_to(s)}
The key works on {tier.get('pcs', 2)} of your computers. You paid once. There's no password, and nothing
more to pay. Your free account and your key are both on this email address.

{_family_page(s, tier, link)}{LINK_NOTE}
{_refund_line(s)}""", _html(s, tier, key, link, f"Your {tier['name']} plan is ready", [
        f"Thank you for buying Hand-Down Drive {tier['name']}. Please keep this email."]))


def given(s, tier, key, link, gift=False):
    """A key given away on the numbers page, or a `gift` somebody else bought: whoever gets this didn't pay, so no thanks for
    buying and no refund line."""
    here = (f"Here is your Hand-Down Drive {tier['name']} key. " + ("It was a gift, so there's nothing to pay." if gift else "There's nothing to pay.")
            + " Please keep this email.")
    return (f"Your Hand-Down Drive {tier['name']} key", f"""{here}

{_key_block(key)}
{_how_to(s)}
The key works on {tier.get('pcs', 2)} of your computers.

{_family_page(s, tier, link)}{LINK_NOTE}""", _html(s, tier, key, link, f"Your {tier['name']} plan is ready", [here], paid=False))


GIFT_NEEDS = "a computer with Windows 10 or 11, macOS 15 or newer, or 64-bit Linux"


def gift_code(code):
    """As printed on the card: ABCD-EFGH-JKMN."""
    return "-".join(code[i:i + 4] for i in range(0, len(code), 4))


def gift_card(s, tier, drive, order):
    """To the buyer of a gift. The other person hears nothing from us until they type the code themselves."""
    code, site = gift_code(order["gift_code"]), s.site_url.partition("://")[2]
    family = f" That's {tier['invites'] + 1} keys: one for them, and {tier['invites']} they can send to relatives." if tier["invites"] else ""
    days = ("You have 30 days from the day you paid to get a full refund for the key, also if the gift hasn't been opened yet.\n"
            "Opening it later doesn't start the 30 days again.")
    if drive:
        days += " For the drive, the 30 days start the day it arrives."
    return (f"Your Hand-Down Drive {tier['name']} gift card", f"""Thank you for buying Hand-Down Drive {tier['name']} as a gift. We've only written to you. Nothing was sent to anyone else.

PRINT THE CARD
Open this page, add a note if you like, and print it. Give it to them whenever you want:
{s.site_url}/gift-card#code={order['gift_code']}

The code on the card is {code}. Whoever types it first gets the key, so only show it to the person it's for.
Please keep this email, so you can print the card again.

HOW THEY OPEN IT
On their computer they go to {site}/gift, then type the code and their own email address. We email them
their key.{family} The card has no end date.

WHAT THEY NEED
They need {GIFT_NEEDS}. The app doesn't run on a phone or tablet.
A few computers can't open the app: Windows PCs in S mode or with Smart App Control on. If you're not sure about
theirs, they can try the free version first: {_download(s)}

CHANGED YOUR MIND?
{days}
The money goes back to the card you paid with, and the gift stops working, opened or not. To ask, {_contact(s)}.
{_sold_by()}""")


def purchase_added(s, tier, key, link):
    return (f"Your Hand-Down Drive {tier['name']} key", f"""Thank you! Hand-Down Drive {tier['name']} was added to this email address. Please keep this email.

{_key_block(key)}
{_how_to(s)}
All your keys are on your keys page:
{_keys_page(s, link)}
{LINK_NOTE}
{_refund_line(s)}""", _html(s, tier, key, link, f"Your {tier['name']} plan is ready", [
        f"Thank you! Hand-Down Drive {tier['name']} was added to this email address. Please keep this email."]))


def invite(s, owner_email, key, link):
    tier = {"name": "Family", "invites": 0}
    return (f"{owner_email} sent you a Hand-Down Drive key", f"""{owner_email} bought Hand-Down Drive for the family and sent you a key of your own.
It's already paid for. You don't need to buy anything.

Hand-Down Drive shows the photos on the family drive by year, by name and by place, with search.
It runs on your own computer: Windows, Mac or Linux. Anyone can look through the photos free, without a key. With your key
you can also name everyone, add stories and tags, fix dates and clean up duplicates, on your own copy.

The key doesn't include any photos. For those, ask {owner_email} for a copy of the family drive.

{_key_block(key)}
{_how_to(s)}
Your keys page, if you need the key again:
{_keys_page(s, link)}
{LINK_NOTE}
Don't know {owner_email}? Then ignore this email; nothing happens.
""", _html(s, tier, key, link, "Hand-Down Drive is ready for you", [
        f"{owner_email} bought Hand-Down Drive for the family and is sharing it with you. It's already paid for.",
        "It shows the photos on the family drive by year, name and place. Looking is free for anyone. Your key also lets you "
        "name everyone, add stories and tags, fix dates and clean up duplicates, on your own copy.",
        f"The photos aren't included. Ask {owner_email} for a copy of the family drive."],
        paid=False, invited_by=owner_email))


def shared_people(s, name, people, sender, file):
    """The locked file from Share names, for somebody on the same family plan. The code is never known here, so it can't be in it."""
    who = f"{people} names" if people != 1 else "1 name"
    return (f"{name} shared family names with you", f"""{name} ({sender}) shared {who} from your family photos with you.
They're in the file attached to this email. {name} sent it with Hand-Down Drive.

HOW TO ADD THEM
1. On your computer, save the attached file ({file}) to your Downloads folder.
2. Open Hand-Down Drive and go to Manage › Family, events and tags › Family and friends. Press "Open shared names".
3. Select the file and type the code. {name} gives you the code by phone or text.

You'll see who is in it before anything is added.

THE FILE IS LOCKED
Only the code opens it. We don't have the code, so we can't open the file, and we didn't keep a copy.

Don't have Hand-Down Drive on this computer yet? Get it here:
{_download(s)}

Questions about the names or the code? Reply to this email and {name} gets it.
Don't know {name}? Then ignore this email; nothing happens.
""")


def unlock_request(s, who, link):
    head = f"{who} wants to unlock Hand-Down Drive with a key from you." if who else \
        "You asked to unlock Hand-Down Drive on a computer."
    return ("Unlock Hand-Down Drive?", f"""{head}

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


def app_sign_in(s, token):
    return ("Sign in to Hand-Down Drive", f"""Click this link, then press "Yes, sign me in":

{s.site_url}/signin#t={token}

The app then opens by itself. There's no password, and nothing to copy or type.

The link works for 24 hours. It's only for you, so don't forward it.
Wasn't it you? Ignore this email and nothing happens.

Stuck? Just reply to this email.
""")


def new_account(s, link):
    return ("Your free Hand-Down Drive account", f"""Click this link to open your free account:

{_keys_page(s, link)}

There's no password. The link works for 7 days and is only for you.

Did you buy a key? Then it's on another email address: this one has none yet. Try the address you paid with.
Wasn't it you? Ignore this email and nothing happens.
""")


def download_link(s, ref=""):
    """Asked for on a phone, to open on the computer. The only email they agreed to, so nothing else is offered in it."""
    return ("Your Hand-Down Drive download link", f"""Open this link on your computer. The free download starts there:

{s.site_url}/download{f"?ref={ref}" if ref else ""}#start

It's for Windows, Mac and Linux, and the page shows how to open the app.

Stuck? Just reply to this email.

Ben, who makes Hand-Down Drive

You get this one email because somebody typed your address at {s.site_url}. If it wasn't you, ignore it. We won't write again.
""")


def upgraded(s, was, tier, order, link):
    """A Personal key became a Family key (upgrades.py). There's nothing to paste, so the key isn't in it."""
    cents = order.get("amount_paid") if order.get("amount_paid") is not None else order.get("amount") or 0
    money = (f"Changed your mind? For 30 days you can get the {_money(s, cents)} back and return to {was['name']}: {_contact(s)}." if cents else
             f"This move was free, because both keys cost the same right now. Questions? To reach us, {_contact(s)}.")
    return (f"You now have Hand-Down Drive {tier['name']}", f"""Thank you. Your {was['name']} key is now a {tier['name']} key.

NOTHING TO CHANGE IN THE APP
Your key keeps working on the same computers. The app may still say {was['name']}. That's fine, and it still
unlocks everything.

SEND KEYS TO YOUR FAMILY
You have {tier['invites']} keys to give. Open your keys page and type each person's email address:
{_keys_page(s, link)}
{LINK_NOTE}
{money}
{_sold_by()}""")


def upgrade_unused(s, tier, order):
    """Paid, with no key left to move up: paid twice, or the key was refunded meanwhile."""
    cents = order.get("amount_paid") if order.get("amount_paid") is not None else order.get("amount") or 0
    return (f"We're sending back your {_money(s, cents)}", f"""We got your payment of {_money(s, cents)} for Hand-Down Drive {tier['name']}, but there was no key left to move to {tier['name']}.
That happens when it was paid twice, or when the key was refunded.

You don't need to do anything. We'll refund this payment within 2 working days.
Your other keys stay as they are.

Questions? To reach us, {_contact(s)}.
{_sold_by()}""")


def gift_upgrade_owed(s, cents):
    """To the person who opened a gift and paid to move it to Family: the gift itself was refunded to whoever bought it."""
    return ("Your Hand-Down Drive key has stopped", f"""Your key was a gift, and the payment for that gift was returned. So your key no longer works, and neither do
any keys you sent to family.

You paid {_money(s, cents)} to move it to Family. We'll refund that within 2 working days. You don't need to do anything.

You can still look through your photos, search and play videos free, and nothing on your drive changes.

Questions? To reach us, {_contact(s)}.
{_sold_by()}""")


def upgrade_refunded(s, tier, now=None, link=None):
    """`now`: the plan that is left, if a key of theirs still works."""
    if not now:
        rest = "None of your keys work any more. You can still look through your photos, search and play videos free, and\nnothing on your drive changes."
    elif now["invites"]:
        rest = f"You still have {now['name']}, and all your keys keep working."
    else:
        rest = (f"You're back on {now['name']}. Your own key keeps working, with nothing to change in the app. The keys you sent to\n"
                "family no longer work, but they can still look through their copy of the photos free.")
    page = f"\n\nYour keys page:\n{_keys_page(s, link)}\n{LINK_NOTE.strip()}" if link else ""
    return (f"Your {tier['name']} refund", f"""Your payment to move to Hand-Down Drive {tier['name']} was refunded in full.
Banks usually show it within 5 to 10 days.

{rest}{page}

If this was a mistake, {_contact(s)}.
""")


def refund_due(s, order, owed):
    """To the owner: only a person refunds money."""
    rows = "\n".join(f"  {o['id']}  {_money(s, o.get('amount_paid') if o.get('amount_paid') is not None else o.get('amount') or 0)}"
                     f"  payment {o.get('payment_intent') or 'unknown'}" for o in owed)
    return ("REFUND NEEDED: a payment to move to Family", f"""{owed[0].get('email') or order['email']} paid to move a key to Family, and there is no key left that it counts for: it was paid
twice, or the key itself was refunded or charged back. If they paid twice or got a refund, we told them this
money comes back within 2 working days.

Refund in Stripe (Payments, search for the payment, Refund):
{rows}

Already refunded it? Then there's nothing to do.
""")


def refunded(s, tier, drive=None, link=None, family_keys=0, gift=False, also=0):
    """`link`: they have another key that still works (someone who paid twice
    and got one payment back), with `family_keys` to give away. `also`: cents they paid to move that key up, still to go back."""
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
    if tier and gift:
        keys = ("\nThe gift from that order no longer works. If it was opened already, its key stops"
                + (", and so do the family keys that came with it" if tier["invites"] else "") + ".\n"
                "We haven't written to the person you gave it to, so you may want to tell them. Their photos and everything they\n"
                "added stay as they are.\n")
    if drive:
        keys += ("\nSending the drive back? Copy your photos off it first: we wipe every drive that comes back.\n")
    extra = f"\nYou also paid {_money(s, also)} to move that key up. We'll refund that too, within 2 working days.\n" if also else ""
    return (f"Your {what} refund".replace("Your the ", "Your "), f"""Your payment for {what} was refunded in full.
Banks usually show it within 5 to 10 days.
{keys}{extra}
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
    ships = (s.tiers.get("drives") or {}).get("ships_in", "It ships within about a week")
    key = (f"\nYour Hand-Down Drive {tier['name']} key comes in its own email. Keep that email. You can look\n"
           "through your photos without the key, and you need it to bring in phone photos, name everyone and add stories.\n") if tier else \
        ("\nHand-Down Drive is on it. Without a key you can look through your photos, search, play\n"
         f"videos and name three family members or friends. To name everyone, add stories or fix dates, buy a key: {s.site_url}/prices#pricing\n")
    if tier and order.get("gift"):
        key = (f"\nThe gift card for the Hand-Down Drive {tier['name']} key comes in its own email, for you to print. We don't write to\n"
               "the person it's for. If the drive goes straight to them, the steps below are for them.\n")
    return (f"Your Hand-Down Drive {drive['name']} is being set up", f"""Thank you! We're setting up your {drive['name']}{_model(drive)}.

We put the newest Hand-Down Drive on it, check the drive, and ship it to:
{_address(order)}

{ships}. We'll email you the tracking number. If it can't leave on time,
we'll email you a new date, and you can wait or cancel for a full refund.
{key}
When it arrives:
  1. Plug it into your computer.
  2. On Windows, open the drive and double-click HandDownDrive.exe. If Windows says "Windows protected your PC",
     click More info, then Run anyway: it says that about new programs.
     On a Mac or Linux, get the app free at {s.site_url}/download and select the drive in it.
  3. Copy your photos onto it. Already use Hand-Down Drive on another drive? Open that one, click Manage,
     Share and back up, then Copy drive, and choose the new drive: every name, tag and story goes with it.

{TWO_DRIVES}

Not right for your family? You have 30 days after it arrives to send it back:
{s.site_url}/refunds#returns

Order {order['id']}. Questions? To reach us, {_contact(s)}.
{_sold_by()}""")


def ship_by(paid_at, days=5):
    """The last day a drive may leave: `days` weekdays after payment (tiers.json "ships_in": about a week)."""
    t = paid_at
    while days:
        t += 86400
        days -= time.gmtime(t).tm_wday < 5
    return time.strftime("%A, %B %d", time.gmtime(t)).replace(" 0", " ")


def drive_to_ship(s, drive, tier, order):
    return (f"Drive order to ship: {drive['name']}{' + ' + tier['name'] if tier else ''}", f"""A paid drive order is waiting to be set up and shipped.

Order:    {order['id']}
Drive:    {drive['name']}{_model(drive)}
Key:      {tier['name'] + (' (a gift: its card was emailed to the buyer)' if order.get('gift') else ' (emailed to the buyer)') if tier else 'none (free Viewer only)'}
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

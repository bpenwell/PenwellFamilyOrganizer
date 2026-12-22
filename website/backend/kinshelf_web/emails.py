"""The emails the site sends, as (subject, plain text)."""


def _keys_page(s, link):
    return f"{s.site_url}/account.html#link={link}"


def _presale(s):
    if not s.tiers.get("presale"):
        return ""
    return ("\nThis is a pre-order. Until the paid version comes out, the free Hand-Down Drive does everything,\n"
            "so there is nothing to type in yet. When it comes out, paste this key into Hand-Down Drive\n"
            "(Manage > Enter a key). Changed your mind before then? Reply and we refund in full.\n")


def _key_block(s, key):
    how = "" if s.tiers.get("presale") else \
        ("\nTo use it: open Hand-Down Drive, go to Manage, press \"Enter a key\" and paste it.\n"
         f"Don't have the app on this computer yet? Get it at {s.site_url}\n")
    return f"Your product key (copy all of it, from KS1 to the end):\n\n{key}\n{how}"


def welcome(s, tier, email, key, link):
    invites = (f"\nYour family page lets you send {tier['invites']} more keys to family members, one email each:\n"
               f"{_keys_page(s, link)}\n") if tier["invites"] else \
        f"\nYour keys page, if you ever need the key again:\n{_keys_page(s, link)}\n"
    return (f"Your Hand-Down Drive {tier['name']} key", f"""Thank you for buying Hand-Down Drive {tier['name']}.

{_key_block(s, key)}
The key works on {tier.get('pcs', 2)} of your computers. No account, no password: Hand-Down Drive checks
the key on your computer and never sends your photos anywhere.
{invites}{_presale(s)}
That page link works for 7 days; the page can email you a fresh one any time.
""")


def purchase_added(s, tier, key, link):
    return (f"Your Hand-Down Drive {tier['name']} key", f"""Thank you! Hand-Down Drive {tier['name']} was added for this email.

{_key_block(s, key)}
All your keys and family invites: {_keys_page(s, link)}
{_presale(s)}""")


def invite(s, owner_email, email, key, link):
    return (f"{owner_email} sent you a Hand-Down Drive key", f"""{owner_email} bought Hand-Down Drive for the family and sent you a key.

Hand-Down Drive shows the family photos on your copy of the drive the way the photo app on a phone does:
by year, by person, by place, with search. Nothing is uploaded. Anyone can look for free;
this key also lets you organize: name faces, tag, fix dates and clean up duplicates.

{_key_block(s, key)}
Get Hand-Down Drive: {s.tiers.get('viewer', {}).get('download_url', s.site_url)}
Your keys page, if you need the key again: {_keys_page(s, link)}
{_presale(s)}""")


def sign_in_link(s, email, link):
    return ("Your Hand-Down Drive keys", f"""Here is the link to your Hand-Down Drive keys and family invites:

{_keys_page(s, link)}

It works for 7 days. If you didn't ask for it, ignore this email: nothing changes.
""")


def refunded(s, tier, drive=None):
    what = " and ".join(x for x in (f"Hand-Down Drive {tier['name']}" if tier else "",
                                    f"the {drive['name']}" if drive else "") if x)
    keys = ("\nThe key from that order no longer works for organizing (any family keys it gave out stop too).\n"
            "The free Hand-Down Drive Viewer keeps working, and nothing on your drive changes.\n") if tier else \
        "\nThe drive and the free Hand-Down Drive Viewer on it are yours to keep using.\n" if drive else ""
    return (f"Your {what} refund", f"""Your payment for {what} was refunded in full.
Banks usually show it within 5 to 10 days.
{keys}
If this was a mistake, just reply to this email.
""")


def _money(s, cents):
    return f"${cents / 100:,.2f}".replace(".00", "") if s.tiers.get("currency", "usd") == "usd" else \
        f"{cents / 100:,.2f} {s.tiers.get('currency', '').upper()}"


def _address(order):
    ship = order.get("ship_to") or {}
    a = ship.get("address") or {}
    lines = [ship.get("name", ""), a.get("line1", ""), a.get("line2", ""),
             " ".join(x for x in (a.get("city", ""), a.get("state", ""), a.get("postal_code", "")) if x), a.get("country", "")]
    return "\n".join("  " + x for x in lines if x) or "  (on the Stripe payment)"


def drive_ordered(s, drive, tier, order):
    ships = (s.tiers.get("drives") or {}).get("ships_in", "It ships in a few business days")
    key = (f"\nYour Hand-Down Drive {tier['name']} key comes in its own email. Keep it: the drive works\n"
           "without it (looking is free), and the key switches on Organize.\n") if tier else \
        ("\nThe free Viewer is on it: browse, search and play, no key needed. Want to organize too\n"
         f"(name faces, tag, fix dates)? A key is at {s.site_url}/#pricing\n")
    return (f"Your Hand-Down Drive {drive['name']} is being set up", f"""Thank you! We're setting up your {drive['name']} ({drive['capacity']}).

We put the newest Hand-Down Drive on it, check the drive, and ship it to:
{_address(order)}

{ships}. We'll email you the tracking number.
{key}
When it arrives:
  1. Plug it into a Windows 10 or 11 computer.
  2. Double-click HandDownDrive.exe at the top of the drive.
  3. Copy your photos onto it, or in Hand-Down Drive on your own drive pick
     Manage > Hand down a copy and choose this drive: every name, tag and story goes with it.

Order {order['id']}. Questions? Just reply to this email.
""")


def drive_to_ship(s, drive, tier, order):
    return (f"Drive order to ship: {drive['name']}{' + ' + tier['name'] if tier else ''}", f"""A paid drive order is waiting to be set up and shipped.

Order:    {order['id']}
Drive:    {drive['name']} ({drive['capacity']})
Key:      {tier['name'] + ' (emailed to the buyer)' if tier else 'none (free Viewer only)'}
Paid:     {_money(s, order.get('amount_paid') or order.get('amount') or 0)}
Buyer:    {order['email']}
Ship to:
{_address(order)}

Set up: put the latest HandDownDrive.exe at the top of the drive (see website/PRODUCTION.md, Drives).
""")

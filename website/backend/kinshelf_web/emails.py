"""The emails the site sends, as (subject, plain text)."""


def _keys_page(s, link):
    return f"{s.site_url}/account.html#link={link}"


def _presale(s):
    if not s.tiers.get("presale"):
        return ""
    return ("\nThis is a pre-order. Until the paid version comes out, the free Hand-Down Drive does everything,\n"
            "so there is nothing to type in yet. When it comes out, paste this key into Hand-Down Drive\n"
            "(Help > Enter product key). Changed your mind before then? Reply and we refund in full.\n")


def _key_block(key):
    return f"Your product key (copy all of it, from KS1 to the end):\n\n{key}\n"


def welcome(s, tier, email, key, link):
    invites = (f"\nYour family page lets you send {tier['invites']} more keys to family members, one email each:\n"
               f"{_keys_page(s, link)}\n") if tier["invites"] else \
        f"\nYour keys page, if you ever need the key again:\n{_keys_page(s, link)}\n"
    return (f"Your Hand-Down Drive {tier['name']} key", f"""Thank you for buying Hand-Down Drive {tier['name']}.

{_key_block(key)}
The key works on {tier.get('pcs', 2)} of your computers. No account, no password: Hand-Down Drive checks
the key on your computer and never sends your photos anywhere.
{invites}{_presale(s)}
That page link works for 7 days; the page can email you a fresh one any time.
""")


def purchase_added(s, tier, key, link):
    return (f"Your Hand-Down Drive {tier['name']} key", f"""Thank you! Hand-Down Drive {tier['name']} was added for this email.

{_key_block(key)}
All your keys and family invites: {_keys_page(s, link)}
{_presale(s)}""")


def invite(s, owner_email, email, key, link):
    return (f"{owner_email} sent you a Hand-Down Drive key", f"""{owner_email} bought Hand-Down Drive for the family and sent you a key.

Hand-Down Drive shows the family photos on your copy of the drive the way the photo app on a phone does:
by year, by person, by place, with search. Nothing is uploaded. Anyone can look for free;
this key also lets you organize: name faces, tag, fix dates and clean up duplicates.

{_key_block(key)}
Get Hand-Down Drive: {s.tiers.get('viewer', {}).get('download_url', s.site_url)}
Your keys page, if you need the key again: {_keys_page(s, link)}
{_presale(s)}""")


def sign_in_link(s, email, link):
    return ("Your Hand-Down Drive keys", f"""Here is the link to your Hand-Down Drive keys and family invites:

{_keys_page(s, link)}

It works for 7 days. If you didn't ask for it, ignore this email: nothing changes.
""")


def refunded(s, tier):
    return (f"Your Hand-Down Drive {tier['name']} refund", f"""Your payment for Hand-Down Drive {tier['name']} was refunded in full.
Banks usually show it within 5 to 10 days.

The key from that order no longer works for organizing (any family keys it gave out stop too).
The free Hand-Down Drive Viewer keeps working, and nothing on your drive changes.

If this was a mistake, just reply to this email.
""")

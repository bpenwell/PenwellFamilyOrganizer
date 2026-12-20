"""The emails the site sends, as (subject, plain text)."""


def _signin(s):
    return f"{s.site_url}/account.html"


def welcome(s, tier, email, temp):
    return ("Your Kinshelf account is ready", f"""Thank you for buying Kinshelf ({tier['name']}).

Sign in here: {_signin(s)}
Email: {email}
Temporary password: {temp}

You'll choose your own password the first time you sign in. Use the same email and password
in the Kinshelf app. {"You can invite up to " + str(tier['invites']) + " family members from your account page." if tier['invites'] else ""}

Your photos never leave your drive. This account only proves the copy is paid for.
""")


def purchase_added(s, tier):
    return ("Your Kinshelf purchase was added", f"""Thank you! {tier['name']} was added to your Kinshelf account.
Sign in with your usual password: {_signin(s)}
""")


def invite(s, owner_email, email, temp):
    return (f"{owner_email} shared Kinshelf with you", f"""{owner_email} bought Kinshelf for the family and added you.

Kinshelf shows the family photos on your copy of the drive like the photo app on a phone:
by year, by person, by place, with search. Nothing is uploaded.

Sign in here: {_signin(s)}
Email: {email}
Temporary password: {temp}

You'll choose your own password the first time you sign in.
""")


def reset(s, email, temp):
    return ("Your temporary Kinshelf password", f"""Someone (hopefully you) asked to reset the Kinshelf password for {email}.

Temporary password: {temp}
Sign in here within 24 hours: {_signin(s)}

If it wasn't you, ignore this email: your old password still works.
""")

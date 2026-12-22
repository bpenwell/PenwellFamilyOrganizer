# Going live: what's done and what's left

`python website/preflight.py` lists the file-level items below that are still open.

**The switch:** the site is waitlist only until `"sales_open"` in `backend/tiers.json` is `true`. Change it last: merge that one
line and the deploy puts the buy and download buttons back. Then write to the launch list
(`python website/waitlist_export.py --platform windows -o launch.csv`).

## Done

* **Stripe Checkout** replaces the Paddle plan: hosted Stripe page, one-time payment, amount from
  `backend/tiers.json`, the buyer's email carried over, order id as `client_reference_id`.
* **Stripe products**: `kinshelf_personal` (Hand-Down Drive Personal) and `kinshelf_family` (Hand-Down Drive Family; the
  ids keep the old name because Stripe ids can't change, buyers only see the names), tax
  code `txcd_10202000` (Downloadable Software, personal use), each with a default price at the launch amount
  for Dashboard reports. Create the same two product ids in every Stripe account or mode the site uses
  (Hand-Down Drive's own account, test and live). Checkout charges whatever `tiers.json` says, so the
  launch → list price change is a `tiers.json` edit, not a Stripe change.
* **Webhook**: paid → licence key and keys-page link by email, once; full refund or lost dispute → that
  order's key revoked (and the family keys it gave, if it was the buyer's last); other events and the
  other mode (test vs live) ignored. Tested in `tests/test_website_api.py`.
* **Settings** by environment variable and SSM (see `README.md` › Stripe); the Lambda refuses to start
  without real secrets, and `dev_server.py --stripe` refuses live keys.
* **Terms, privacy and refunds** drafts, linked from every page footer and from the Stripe page
  ("By paying you agree to…").

## Before taking real money

1. **Read the three legal drafts** (`site/terms.html`, `privacy.html`, `refunds.html`) and fill in the
   highlighted bits: business legal name, support email, governing state. Have someone qualified look
   them over if you can. The refund promise (full refund before launch, 30 days after) also appears on the
   home page and in the key email.
2. **Sales tax.** Until Stripe Tax has a registration, it adds $0 tax.
   Stripe is not a merchant of record: registering and filing are the seller's job. Decide with an
   accountant: add your home state registration (and others as Stripe's threshold monitoring flags them),
   then set `stripeAutomaticTax: true`. Prices show tax on top ("exclusive").
3. **Statement name.** Card statements read `HANDDOWN* DRIVE`: the account's shortened descriptor plus
   the suffix the site sends. In Settings › Public details set the statement descriptor to `HAND-DOWN DRIVE`
   and the shortened descriptor to `HANDDOWN`, and rename the account itself (still "KinShelf") to
   Hand-Down Drive.
4. **Stripe branding** (Settings › Branding): logo and colours for the checkout page; Settings › Public
   details: support email and the terms/privacy URLs once the domain is known.
5. **Receipts.** Turn on Settings › Customer emails › Successful payments, so Stripe emails a receipt
   (our email carries the key, Stripe's carries the tax receipt).
6. **Restricted key**: create one with *Checkout Sessions: Write* only and store it as
   `/handdowndrive/stripe-secret-key`. Never the full secret key.
7. **Test end to end in test mode first** (`README.md` › With Stripe's test mode): buy, refund, check the
   key is revoked. Then one real $39 purchase with your own card and refund it.

## Drives (selling the hardware)

The site sells a drive on its own, a key on its own, or both (`backend/tiers.json` › `drives`: sizes, prices,
the bundle discount, shipping, countries). Stripe's page asks for the shipping address; a paid drive order
emails the buyer ("being set up") and `KINSHELF_ORDERS_EMAIL` (who ships: drive, key or not, address). The
order record keeps `ship_to` and `ship_status: to_set_up`; Stripe's dashboard has the same address.

Before selling drives:

1. **Pick the drive and supplier, and set the prices** in `tiers.json` from the business analysis (prices
   there now are placeholders that leave room for the drive, shipping and Stripe's fee).
2. **Run `stripe_setup.py` again**: it makes the drive products (`handdown_drive_2tb`, `handdown_drive_5tb`,
   tax code "General - Tangible Goods").
3. **Set `KINSHELF_ORDERS_EMAIL`** to whoever sets up and ships.
4. **Shipping and returns**: the refunds page promises 30-day returns and a replacement for a broken drive;
   change it if that isn't the plan. Sales tax on goods shipped to a state usually applies there: tell the
   accountant drives are part of it.

Setting up one drive: format it exFAT and name it "Hand-Down Drive", copy the newest `HandDownDrive.exe`
from the GitHub release to the top of it, double-click it once to check it opens, eject, ship. Email the
buyer the tracking number (reply to the "being set up" email).

## Infra and hosting

Deploys go through GitHub Actions into the `HandDownDriveSite` CloudFormation stack; the one-time AWS setup
is `infra/DEPLOY-SETUP.md`. Left to do:

1. **AWS access**: launch `infra/github-deploy-access.yaml`, `cdk bootstrap`, store the secrets in
   `/handdowndrive/` and set the `AWS_DEPLOY_ROLE_ARN` / `AWS_PLAN_ROLE_ARN` repository variables.
2. **Domain**: register `handdowndrive.com` (Route 53) and put its hosted zone id in `infra/cdk.json`
   (`hostedZoneId`); the certificate, DNS and SES records follow on the next deploy.
3. **SES production access** (SES › Account dashboard), else key emails only reach verified addresses.
4. **Stripe webhook** at the `StripeWebhookUrl` output with the four events in `infra/DEPLOY-SETUP.md`,
   and its `whsec_…` secret in `/handdowndrive/stripe-webhook-secret`.
5. **Stripe account name**: the account is still called "KinShelf" (Settings › Business details and
   Public details), which shows on the checkout page and receipts.
6. `alertEmail` in `infra/cdk.json` for the budget alarm.
7. **Code-signing the Windows app**: the build is ready; follow `docs/signing.md` to turn it on.

`python website/preflight.py` lists the file-level items still open (legal blanks, domain, tax, alert email).

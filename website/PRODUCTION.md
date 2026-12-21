# Going live: what's done and what's left

`python website/preflight.py` lists the file-level items below that are still open.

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
7. Code-signing the Windows app, so the download isn't flagged by SmartScreen.

`python website/preflight.py` lists the file-level items still open (legal blanks, domain, tax, alert email).

# Going live: what's done and what's left

`python website/preflight.py` lists the file-level items below that are still open.

## Done

* **Stripe Checkout** replaces the Paddle plan: hosted Stripe page, one-time payment, amount from
  `backend/tiers.json`, the buyer's email carried over, order id as `client_reference_id`.
* **Stripe products**: `kinshelf_personal` (Hand-Down Drive Personal) and `kinshelf_family` (Hand-Down Drive Family), tax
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
3. **Statement name.** Card statements show the account's short descriptor plus `* KINSHELF`; set the
   Hand-Down Drive account's descriptor to `KINSHELF` in Settings › Public details.
4. **Stripe branding** (Settings › Branding): logo and colours for the checkout page; Settings › Public
   details: support email and the terms/privacy URLs once the domain is known.
5. **Receipts.** Turn on Settings › Customer emails › Successful payments, so Stripe emails a receipt
   (our email carries the key, Stripe's carries the tax receipt).
6. **Restricted key**: create one with *Checkout Sessions: Write* only and store it as
   `/kinshelf/stripe-secret-key`. Never the full secret key.
7. **Test end to end in test mode first** (`README.md` › With Stripe's test mode): buy, refund, check the
   key is revoked. Then one real $39 purchase with your own card and refund it.

## Infra and hosting (separate work)

* Domain + ACM certificate (`domainName`, `certificateArn`), SES domain verification and SES production
  access (`mailDomain`, `mailFrom`), `alertEmail` for the budget alarm.
* Deploy, then add the Stripe webhook endpoint at the `StripeWebhookUrl` output with the four events listed
  in `infra/README.md`, and store its `whsec_…` secret.
* The licence signing key (`python website/make_licence_key.py`), with an offline copy.
* Code-signing the Windows app, so the download isn't flagged by SmartScreen.

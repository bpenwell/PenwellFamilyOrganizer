# Going live: what's done and what's left

The day itself, in order, with checks and how to undo each step: [LAUNCH-DAY.md](LAUNCH-DAY.md).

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

1. **Legal pages** (`site/terms.html`, `privacy.html`, `refunds.html`) are filled in with the seller's name, state and
   support email only. The street address and phone number stay off the site on purpose (this repo is public too).
   Have someone qualified look them over if you can. California's rule for online sellers (Business and Professions
   Code 17538) asks for a street address, or that of a private mailbox service, before payment: ask about it.
   The 30-day promise is also on the home page, in the key and drive emails and on Stripe's page.
2. **US buyers only, for now.** The terms and Stripe's page say so; drives can only ship to the US. Stripe can't refuse a card
   by country on its page, so if a key order with a foreign billing address comes in, refund it. Selling abroad can mean
   registering for VAT there; to widen it, change `payments.py` and `site/terms.html`.
   **Sales tax.** Until Stripe Tax has a registration, it adds $0 tax.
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
6. **Restricted key**: create one with *Checkout Sessions: Write* only; `python3 infra/deploy.py stripe` asks for it, tries it
   on an unpaid payment page for every plan and drive, and stores it. Never the full secret key.
7. **Test end to end in test mode first** (`README.md` › With Stripe's test mode): buy, refund, check the
   key is revoked. Then one real $39 purchase with your own card and refund it.

## Drives (selling the hardware)

The site sells a drive on its own, a key on its own, or both (`backend/tiers.json` › `drives`: sizes, prices,
the bundle discount, shipping, countries). Stripe's page asks for the shipping address; a paid drive order
emails the buyer ("being set up") and `KINSHELF_ORDERS_EMAIL` (who ships: drive, key or not, address). The
order record keeps `ship_to` and `ship_status: to_set_up`; Stripe's dashboard has the same address.

Before selling drives:

1. **Buy these drives, and check the prices** in `tiers.json` against what they cost that week. Both are portable
   hard drives (not SSDs), still in the maker's box:

   | Drive | Buy | Instead, if it's cheaper that week |
   |---|---|---|
   | 2 TB | Seagate Portable 2 TB, `STGX2000400` | Toshiba Canvio Basics 2 TB, `HDTB520XK3AA` |
   | 4 TB | Seagate Expansion Portable 4 TB, `STNN4000400` | Seagate One Touch 4 TB, `STKZ4000400` |

   Each has to keep at least 20% of its price, free shipping included, even with only the free Viewer on it:

   | Drive | Price | Drive cost | Other costs | Left over | Pay at most |
   |---|---|---|---|---|---|
   | 2 TB | $209 | $135 | $31.76 | $42.24 (20.2%) | $135 |
   | 4 TB | $279 | $185 | $35.79 | $58.21 (20.9%) | $187 |

   Other costs: shipping $13, packaging $4, setting up $3, 4% of the drive's cost for returns, and Stripe's
   2.9% + $0.30. "Pay at most" is the drive cost where the margin drops to 20%. The lowest price that works is
   (drive cost x 1.04 + 20.30) / 0.771, rounded up. Drive costs are December 2026 store prices; when they
   change, update them here and in `tests/test_drive_margins.py`, which fails if any drive or bundle falls under
   20%. A promotion code comes straight out of this margin.
2. **Run `stripe_setup.py` again**: it makes the drive products (`handdown_drive_2tb`, `handdown_drive_4tb`,
   tax code "General - Tangible Goods").
3. **Set who ships**: the SSM parameter `/handdowndrive/orders-email` (or `support-email`, used when it's missing;
   see LAUNCH-DAY.md). Without either, a paid drive order tells nobody.
4. **Shipping and returns**, as `site/refunds.html` promises them: US only, free, out within 3 to 5 business days,
   30-day returns (the buyer pays the postage if they just changed their mind, the seller if the drive is broken or wrong),
   a new drive or a refund if it's lost or damaged. Sales tax on goods shipped to a state usually applies there: tell the
   accountant drives are part of it.

Setting up one drive: format it exFAT and name it "Hand-Down Drive", copy the newest `HandDownDrive.exe`
from the GitHub release to the top of it, double-click it once to check it opens, eject, ship. Email the
buyer the tracking number (write to the address in the order email).

* **Can't ship within 5 business days?** Email the buyer *before* that day with the new date and "wait, or cancel for a full
  refund". That is the FTC's rule for online orders, not only a courtesy; refund a cancelled order within 7 working days.
  > Your Hand-Down Drive order is running late: it will now ship by **DATE** instead of **DATE**. If that works for you, there is
  > nothing to do. If you'd rather not wait, just reply "cancel" and we'll refund you in full.
  >
  > (If it slips a second time, or by more than 30 days, the order is cancelled and refunded unless they write back to say they'll wait.)

* **Out of drives?** Add `"sold_out": true` to that drive in `tiers.json`. Never delete it: its older orders still need it.
* **A HOLD email:** the buyer's bank disputes the payment. Don't ship until it's settled in Stripe.
* **A return:** reply with the address to send it to (it is never on the site). When it's back, refund in Stripe and wipe it.
  Returning only the drive of a drive with a key: refund the drive's price (a partial refund, so the key keeps working).
  Returning only the key: refund the key's price. That key keeps working, because only a full refund takes it back.

## Infra and hosting

Deploys go through GitHub Actions into the `HandDownDriveSite` CloudFormation stack; the one-time AWS setup
is `infra/DEPLOY-SETUP.md`. Left to do:

1. ~~AWS access~~: done, `main` deploys by itself.
2. ~~Domain~~: done, `handdowndrive.com` with its certificate and email records.
3. **SES production access** (SES › Account dashboard), else key emails only reach verified addresses.
4. **Live Stripe keys**: `python3 infra/deploy.py stripe` (it makes the live products and webhook too).
5. **Stripe account name**: the account is still called "KinShelf" (Settings › Business details and
   Public details), which shows on the checkout page and receipts.
6. ~~Budget alarm~~: done, from the `ALERT_EMAIL` repository variable.
7. **Code-signing the Windows app**: the build is ready; follow `docs/signing.md` to turn it on.

`python website/preflight.py` lists the file-level items still open (legal blanks, domain, tax, alert email).

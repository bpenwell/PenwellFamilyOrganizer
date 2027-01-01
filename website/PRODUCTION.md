# Going live: what's done and what's left

The day itself, in order, with checks and how to undo each step: [LAUNCH-DAY.md](LAUNCH-DAY.md).

`python website/preflight.py` lists the file-level items below that are still open.

**The switch:** the site is waitlist only until `"sales_open"` in `backend/tiers.json` is `true`. Change it last: merge that one
line and the deploy puts the buy and download buttons back. Then write to the launch list
(`python website/waitlist_export.py --platform windows -o ../launch.csv`).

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

1. **Legal pages** (`site/terms.html`, `privacy.html`, `refunds.html`) name the seller (InstantlyAnalyze LLC), its
   street address and the support email; emails and Stripe's page say the name too (`config.py` `SELLER`). California's rule for online sellers (Business and Professions Code 17538) asks for the
   address before payment. The phone number stays off the site. Have someone qualified look them over if you can.
   The 30-day promise is also on the home, phone and prices pages, in the key and drive emails and on Stripe's page.
2. **US buyers only, for now.** The terms and Stripe's page say so; drives can only ship to the US. Stripe can't refuse a card
   by country on its page, so if a key order with a foreign billing address comes in, refund it. Selling abroad can mean
   registering for VAT there; to widen it, change `payments.py` and `site/terms.html`.
   **Sales tax.** Until Stripe Tax has a registration, it adds $0 tax.
   Stripe is not a merchant of record: registering and filing are the seller's job. `stripeAutomaticTax` in
   `infra/cdk.json` is on, so Stripe Tax needs its live setup before the live keys go in: the head office address, and your
   home state once you're registered there (others as Stripe's threshold monitoring flags them). `deploy.py stripe` stops
   without changing anything if Stripe refuses. Prices show tax on top ("exclusive").
3. **Statement name.** Card statements read `HANDDOWN* DRIVE`: the account's shortened descriptor plus
   the suffix the site sends. In Settings › Public details set the statement descriptor to `HAND-DOWN DRIVE`
   and the shortened descriptor to `HANDDOWN`, and rename the account itself (still "KinShelf") to
   Hand-Down Drive.
4. **Stripe branding**: the site sends the payment page's name, icon and colours itself; Settings › Branding is for receipts. Settings › Public
   details: support email and the terms/privacy URLs once the domain is known.
5. **Receipts.** Turn on Settings › Customer emails › Successful payments, so Stripe emails a receipt
   (our email carries the key, Stripe's carries the tax receipt).
6. **Restricted key**: create one with *Checkout Sessions: Write* only; `python3 infra/deploy.py stripe` asks for it, tries it
   on an unpaid payment page for every plan and drive, and stores it. Never the full secret key.
7. **Test end to end in test mode first** (`README.md` › With Stripe's test mode): buy, refund, check the
   key is revoked. Then one real $39 purchase with your own card and refund it.

## Drives (selling the hardware)

The site sells a key on its own, or our one drive with a key (`backend/tiers.json` › `drives`: the exact model, price,
the bundle discount, shipping, countries). Stripe's page asks for the shipping address; a paid drive order
emails the buyer ("being set up") and `KINSHELF_ORDERS_EMAIL` (who ships: drive, key or not, address). The
order record keeps `ship_to` and `ship_status: to_set_up`; Stripe's dashboard has the same address.

Before selling drives:

1. **Buy this exact drive**, new and in the maker's box: **Seagate Portable 2 TB, model `STGX2000400`** (a portable hard drive,
   not an SSD). The site names this model, so never ship another one in its place. If it can't be bought, set `"sold_out": true`,
   or change `model` and `model_number` in `tiers.json` and the "Which drive do you send" answer in `site/prices.html` first.

   It is only sold with a key (`needs_key`). Every order has to keep at least 20%, free shipping included:

   | Order | Price | Drive cost | Other costs | Left over | Pay at most |
   |---|---|---|---|---|---|
   | 2 TB + Personal | $209 | $130 | $31.56 | $47.44 (22.7%) | $135 |
   | 2 TB + Family | $239 | $130 | $32.43 | $76.57 (32.0%) | $157 |

   Other costs: shipping $13, packaging $4, setting up $3, 4% of the drive's cost for returns, and Stripe's
   2.9% + $0.30. "Pay at most" is the drive cost, any sales tax you pay on it included, where the margin drops to 20%. The
   lowest price that works is (drive cost x 1.04 + 20.30) / 0.771, rounded up. The drive's cost is its December 2026 store
   price without tax; when it changes, update it here and in `backend/costs.json`. `tests/test_drive_margins.py` fails if an
   order falls under 20%. A promotion code comes straight out of this margin. $209 leaves less than 30%, so it has no room
   for paid ads.
   On Stripe's page and the receipt the price shows as two lines: the drive ($179) and the key ($30, or $60 for Family).
2. **Run `stripe_setup.py` again**: it makes the drive's product (`handdown_drive_2tb`,
   tax code "General - Tangible Goods").
3. **Set who ships**: the SSM parameter `/handdowndrive/orders-email` (or `support-email`, used when it's missing;
   see LAUNCH-DAY.md). Without either, a paid drive order tells nobody.
4. **Shipping and returns**, as `site/refunds.html` promises them: US only, free, out within about a week (5 business days),
   30-day returns (the buyer pays the postage if they just changed their mind, the seller if the drive is broken or wrong),
   a new drive or a refund if it's lost or damaged. Sales tax on goods shipped to a state usually applies there: tell the
   accountant drives are part of it.

### Setting up a drive

**`tools/prepare_drive.ps1` has not been tried on a real Windows computer yet. Try it on a spare drive first**, one with nothing on it
you need, and open the result on another computer before the first order.

Only on a **new** drive, on Windows, in PowerShell opened with *Run as administrator*, in the repository folder:

```
powershell -ExecutionPolicy Bypass -File tools\prepare_drive.ps1 -Order ord_abc123
```

It downloads the newest app and checks it against GitHub's SHA-256, shows the USB drives, and erases the one you select only after
you type `ERASE` and its number. It refuses drives that aren't USB, that Windows runs from, or with a photo library on them.
Then it formats the drive exFAT with the name `HANDDOWN` (exFAT names have at most 11 characters), copies the app, `START HERE.txt` and the
notices file if the release has one, asks you to unplug the drive and plug it back in, reads everything back, and checks nothing else is on it.
The log, with the drive's serial number, goes to `Documents\Hand-Down Drive orders`. Only ship a drive whose log says `Result: OK`.

Once per new version, open the app on your own computer (not from a drive you'll ship: it would leave its library folder there).

### Packing

- [ ] `python website/orders.py to-ship`: the order is still there (not refunded), the address, and the drive's label says `STGX2000400`
- [ ] The log says `Result: OK`, and its serial number is the one on the drive's sticker
- [ ] In the box: the drive in the maker's box, its cable, the quick-start card
- [ ] At least 2 inches of padding on every side; nothing moves when you shake it
- [ ] Label: the buyer's address as in the order. **Never write "photos" or the value on the outside**
- [ ] **Insured for the full price** ($209, or $239 with a Family key). USPS Ground Advantage includes only $100; the rest is about $4.50
- [ ] Get an acceptance scan or a receipt: a claim needs it, and so does a card dispute
- [ ] `python website/orders.py shipped <order> usps <tracking> --serial <serial>` emails the buyer

What it costs: about $8 to $10 for 1 lb by Ground Advantage with a label bought online (more at the counter), nearest to farthest state,
plus about $4.50 insurance: **$12.50 to $14.50**. The table above counts $13, so the farthest states leave a little less than it says.
Prices from May 2026: check usps.com before the first parcel, and look for holiday surcharges from October to January.

### Quick-start card (print it, one per box)

> **Your Hand-Down Drive**
>
> 1. Plug it into your computer.
> 2. **On a Mac or Linux**, get the app free at **handdowndrive.com/download** and select the drive in it.
>    **On Windows**, open the drive **HANDDOWN** and double-click **HandDownDrive**.
>    Windows says "Windows protected your PC"? Click **More info**, then **Run anyway**.
> 3. New here? Copy your photo folders onto the drive. Already use it? On your old drive: **Manage**, **Share and back up**, then **Copy drive**.
> 4. Keep your originals until you've looked through the copy.
>
> Bought a key too? It's in your email. Paste it under **Manage › Settings and help › Product key**.
>
> Help, or want to send it back? 30 days, any reason: **handdowndrive.com/refunds**, or reply to your order email.

### Late, lost and returned

* **Can't ship within 5 business days?** `python website/orders.py delay <order> <new date>`, *before* that day: it emails the buyer
  the new date and a free way to cancel. That is the FTC's rule for online orders, not only a courtesy. The first notice, for up to 30 days, counts
  silence as a yes; a second one, or a longer wait, needs their WAIT, and without it the order is refunded. Refund a cancelled order within 7 working days.
* **Out of drives?** Add `"sold_out": true` to that drive in `tiers.json`. Never delete it: its older orders still need it.
* **A HOLD email:** the buyer's bank disputes the payment. Don't ship until it's settled in Stripe.
* **Lost or broken on the way:** send another one or refund, their choice, right away; then claim the insurance (USPS takes claims from 15
  days after mailing for a lost parcel, at once for a damaged one, for 60 days). Ask for photos of the box first.
* **A return:** reply with the address to send it to. When it's back, refund in Stripe and wipe it
  (File Explorer › right-click the drive › Format, with *Quick Format* off).
  **Never sell a returned drive as new**, however good it looks: someone's photos were on it, and selling used goods as new is against
  the law. Keep it for testing.
  Returning only the drive of a drive with a key: refund the drive's price (a partial refund, so the key keeps working).
  Returning only the key: refund the key's price. That key keeps working, because only a full refund takes it back.

## Infra and hosting

Deploys go through GitHub Actions into the `HandDownDriveSite` CloudFormation stack; the one-time AWS setup
is `infra/DEPLOY-SETUP.md`. Left to do:

1. ~~AWS access~~: done, `main` deploys by itself.
2. ~~Domain~~: done, `handdowndrive.com` with its certificate and email records.
3. ~~SES production access~~: done, key emails reach every address.
4. ~~Live Stripe keys~~: done, with the live products and webhook (`python3 infra/deploy.py stripe` replaces them).
5. **Stripe account**: its business details must say InstantlyAnalyze LLC (tax id and bank account of the company), like the terms. It is still called "KinShelf" (Settings › Business details and
   Public details), which shows on the checkout page and receipts.
6. ~~Budget alarm~~: done, from the `ALERT_EMAIL` repository variable. The same address gets the site's alarms and bounced emails,
   **once you click Confirm subscription** in the email AWS sends after the deploy.
7. **Code-signing the Windows app**: the build is ready; follow `docs/signing.md` to turn it on.

`python website/preflight.py` lists the file-level items still open (legal blanks, domain, tax, alert email).

## When something breaks

### How you hear about it

| What | Where it comes from |
| --- | --- |
| An error on the site, or an email to a buyer or to who ships drives that didn't go out | AWS email, `HandDownDriveSite-TroubleAlarm`, within about 5 minutes |
| The site's API failing again and again | AWS email, `HandDownDriveSite-ServerErrorAlarm` |
| An email that bounced, or was marked as spam | AWS email with the address in it (`"notificationType"` or `"eventType": "Bounce"`): usually a typo, so `orders.py change-email` |
| The site doesn't answer | GitHub email about *Is the website up* (every 4 hours) or a red *Website and infra* deploy |
| AWS costs near $10 | AWS Budgets email |
| AI tags reached their limit for the day or month | AWS email, `HandDownDriveSite-TroubleAlarm`; the log says `AI TAGS STOPPED` |

Test it once after the first deploy (it sends one alarm email and changes nothing):

```
aws cloudwatch set-alarm-state --region us-east-2 --alarm-name HandDownDriveSite-TroubleAlarm --state-value ALARM --state-reason "test"
```

What went wrong is in CloudWatch › Log groups › the ApiLogs group: search `Traceback` or `wasn't sent`. An alarm emails when trouble starts,
not again while it goes on.

### AI tags cost too much, or answer badly

`python3 infra/deploy.py ai off` closes them at once, without a deploy. The app tells people to try again later, and the tags they have stay.
`python3 infra/deploy.py ai` shows what was used, and `ai on` opens them again. More in `infra/README.md`, "AI tags".

### A bad website deploy

1. GitHub › Pull requests › Closed › the one that broke it › **Revert** › merge. It deploys by itself in about 5 minutes, and the end of the
   deploy checks the site (red: still broken).
2. The deploy itself failed: AWS already put the old site back. Read the error in CloudFormation › `HandDownDriveSite` › Events.
   If the stack says `UPDATE_ROLLBACK_FAILED`: Stack actions › Continue update rollback, then deploy again.
3. Paid orders during the trouble aren't lost: Stripe sends each event again for up to 3 days. Afterwards, look at Stripe › Webhooks and
   `python website/orders.py list` for EMAIL NOT SENT.

Orders, keys and the waitlist are not part of a deploy: a revert never changes them.

### A bad app release

The app looks for a new version every 5 minutes while it's open, so be quick:

1. Make the last good release the latest one again (GitHub › Releases › it › Edit › *Set as the latest release*, or):

   ```
   gh release edit v2.19.1 --latest --repo bpenwell/PenwellFamilyOrganizer
   ```

   From now on nobody is offered the bad one, and the website's download button gives the good one. Don't delete the bad release or its tag.
   For Macs, also tick *Set as a pre-release* on the bad one: the download page takes the newest release with Mac files that isn't a pre-release.
   Never delete the release that the Mac links in `backend/tiers.json` name: they are what the page falls back on.
2. Computers that already have the bad one stay on it: the app only moves to a **higher** version. So revert the pull request that broke
   it, with a new `changes/` file (`patch`), and merge. The build makes the next higher version and marks it latest by itself.
3. Check on a computer with the bad version that Updates offers the new one and it opens.
4. If a photo library may have been harmed, say so in the release text, and email the buyers.

### Lost or wrong orders, keys or sign-ups

Both tables can't be deleted by accident (deletion protection), and AWS keeps every version of every row for 35 days (point-in-time recovery).
A restore always goes into a **new** table; the site keeps using its own. In CloudShell, us-east-2:

1. Which tables, and when was it still right? (times are UTC)

   ```
   aws cloudformation describe-stacks --stack-name HandDownDriveSite --query "Stacks[0].Outputs[?ends_with(OutputKey,'TableName')]" --output table
   LIVE=<TableName or WaitlistTableName from above>
   WHEN=2027-01-31T14:05:00Z
   ```

2. Keep what is there now too: `python3 website/orders.py backup ~/before-restore.json`

3. Restore to a new table (10 to 30 minutes, a few cents) and wait for it:

   ```
   aws dynamodb restore-table-to-point-in-time --source-table-name "$LIVE" --target-table-name handdown-restored --restore-date-time "$WHEN"
   aws dynamodb wait table-exists --table-name handdown-restored
   ```

4. Copy the rows back into the live table. Only rows that are **missing** are put back; rows that are there stay as they are now. As it stands this
   only lists them: read the list, because rows removed on purpose since then (family keys taken back, an address changed with
   `orders.py change-email`) would come back too. Then run it again with `GO=yes` in front:

   ```
   LIVE="$LIVE" python3 - <<'PY'
   import os, boto3
   go = os.environ.get("GO") == "yes"
   db = boto3.resource("dynamodb", region_name="us-east-2")
   old, live = db.Table("handdown-restored"), db.Table(os.environ["LIVE"])
   names = [k["AttributeName"] for k in live.key_schema]
   back, kw = 0, {}
   while True:
       page = old.scan(**kw)
       for row in page["Items"]:
           key = {n: row[n] for n in names}
           if "Item" in live.get_item(Key=key, ConsistentRead=True):
               continue
           print("missing:", *key.values())
           if go:
               live.put_item(Item=row, ConditionExpression="attribute_not_exists(#k)", ExpressionAttributeNames={"#k": names[0]})
               back += 1
       if "LastEvaluatedKey" not in page:
           break
       kw["ExclusiveStartKey"] = page["LastEvaluatedKey"]
   print(back, "rows put back")
   PY
   ```

   A row that is there but **wrong**: look at both (DynamoDB › Explore items) and correct that one row by hand. Don't copy a whole old
   table over the live one: orders and taken-back keys since then would be undone.
5. Check: `python3 website/orders.py list`, and open the keys page of one buyer. Then delete the restored copy (it costs, and it holds
   addresses): `aws dynamodb delete-table --table-name handdown-restored`

If a table itself is gone: DynamoDB › Backups has a system backup of it for 35 days. Restore that one **under the table's old name**, and the site
finds it by itself; then turn point-in-time recovery and deletion protection on again (a restored table starts without them).

Once a month: `python website/orders.py backup <file>`, kept somewhere encrypted that isn't AWS.

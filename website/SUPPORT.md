# Answering people

Ready answers to copy, the routine, and what is known to be wrong. Change the words to fit, keep them this plain.
Commands run in the repository folder, signed in to AWS (CloudShell works). This repo is public: never write a buyer's name, address or
question in it.

**First, find them:** `python website/orders.py find <email, order id or Stripe payment id>`.

**Before you send a key or change an address,** be sure who is asking. Writing from the address they bought with is enough. From another
address, ask for the order id, or the date, the amount and the last 4 digits of the card, and compare with Stripe. Never ask for a full card number.

## Ready answers

### "Windows protected your PC"

> That's Windows being careful about a program it hasn't seen often yet; it says it about most new programs from small makers. Click
> **More info** on that window, then **Run anyway**. You only do it once. Only do this with a copy from handdowndrive.com or from the drive we sent you.

### A Mac says it can't check the app ("Apple could not verify...")

> Macs do that with new programs from small makers. Click **Done**. Then open **System Settings**, click **Privacy & Security**, scroll down and click
> **Open Anyway**, and type your Mac's password. You only do it once. The button shows for about an hour after you tried to open the app, so if it
> isn't there, open the app again first. Only do this with a copy from handdowndrive.com.

### "Smart App Control blocked an app" (Windows 11)

There is no "Run anyway" here: Windows allows no exception for one app. Don't push anyone to switch it off.

> Your computer has Smart App Control on, and it only opens programs that are signed or that it already knows. It doesn't let you make an exception for one
> program. You can use Hand-Down Drive on another computer, or switch Smart App Control off for the whole computer
> (Windows Security › App & browser control › Smart App Control settings), which makes it less strict about every program. That's your
> choice, and if you'd rather not, I'll refund you in full.

Signing the app is what ends this: `docs/signing.md`.

### Lost the key, or the email never came

Run `python website/orders.py resend <email>`. If `find` shows a bounce-looking typo in the address, see *Wrong email*.

> I've just sent your key again. It can take a few minutes; look in spam too, for "Hand-Down Drive". You can also get it any time at
> handdowndrive.com/account: type the email you bought with. Then in the app: **Unlock everything** at the top, and
> type that same email. We email you a link to approve it, so there's nothing to copy. (Or press **Copy my key** on the keys page and paste it in the app.)

### Wrong email, or a new address

`python website/orders.py change-email <old> <new>`. The old key stops working, a new one is emailed, family keys carry on.

> Done: your purchase is now under your new address, and a new key is on its way there. The old key stops working, so paste the new one on each
> of your computers. Your photos, names and tags don't change, and your family's keys keep working.

### "I have a second drive with different photos. Do I need another key?"

> No. Your key isn't tied to one drive. On a computer where you've entered your key, a new drive is unlocked already. On another
> computer, type the email your key was bought with or sent to when the app asks, then click the link we email you and press Approve.

### "It says my key is already used on 2 computers"

> Each key covers 2 of your computers. To move it, open the app on the new one, press **Email me a link** and click the link we email you. The page shows
> the 2 computers with the days they were used; press **Replace** next to the one you no longer need. If family members need their
> own, the Family plan has a key for each of them.

### "Can I move from Personal to Family?"

> Yes, and you only pay the difference. Open your keys page at handdowndrive.com/account and press **Move to Family**. Your own key keeps working,
> and you can send 4 more keys right away.

While the launch price makes both keys cost the same (through January 10, 2027), the move is free: one press and no payment page. After that it
costs the difference again by itself. After a free move, refunding the first payment is all there is to refund.

It can be refunded on its own within 30 days: they are back on Personal, and the family keys stop. Refunding the first payment stops their key, so
refund the second one too. An email called "REFUND NEEDED" says which payment that is.

A key can move 3 times a year. For a good reason, `python website/orders.py reset-computers <key id>` starts its count again (`find <email>`
shows the key id). Looking at a drive never counts, only changing something, and nothing locks while a computer is offline.

### "The app says my key doesn't work"

Is it whole (from `KS1` to the end, one long line)? Does `find` say TAKEN BACK (refunded, moved to another address, taken back by whoever gave it)?

> Please copy the whole key, from KS1 to the very end; it's long, and it's easy to miss the last part. The **Copy my key** button on
> handdowndrive.com/account gets all of it.

### A gift: lost card, wrong email, "can I still get a refund?"

`find <the buyer's email, or the code>` says whether it was opened, and by whom. Lost the card: `resend <order id>` emails it to the buyer again. Opened with a mistyped
email: `change-email <wrong> <right>`. Don't tell the buyer the email it was opened with. The 30 days start the day they paid, and only the buyer can ask.

> I've sent your gift card again. Open the link in that email, add a note if you like, and print it. The code on it has no end date.

### Refund

Refund in Stripe › Payments › the payment › Refund. A full refund stops the key and emails them by itself. Part of an order: see
`PRODUCTION.md` › Late, lost and returned. For a key, within 2 working days; no need to ask why more than once.

> I've refunded you in full. Your bank usually shows it within 5 to 10 days. Looking, searching and playing videos stay free, and every name and tag
> you made stays on your drive. If something about it didn't work for you, I'd be glad to know, but you don't have to say.

### The computer or the app doesn't see the drive

> Let's go one step at a time:
> 1. Unplug the drive, wait 5 seconds and plug it straight into the computer (not through a hub), then try another USB port.
> 2. Does it show in File Explorer under **This PC**? If it does, open it and double-click HandDownDrive. On a Mac it shows in Finder on the left, and you
>    open Hand-Down Drive from Applications and select the drive there.
> 3. If it doesn't, try it on another computer.
>
> If your computer offers to **format**, **initialize** or **erase** the drive, say no: formatting erases everything on it. Tell me what you see and I'll help from there.

### A drive arrived dead, or broken

Send another or refund, their choice, and pay the return postage. Claim the insurance.

> I'm sorry, that's not how it should arrive. Would you like a new drive or your money back? Either way it costs you nothing. Could you send me a photo of the box
> and the drive? If you've already put photos on it and it stops working, don't format it, and keep your originals.

### The parcel is late

Look at the tracking first. No movement for 7 days, or 10 business days since it left: treat it as lost.

> Your parcel is with the carrier; the last scan was on [day] in [place]: [tracking link]. If it isn't there by [date], I'll send a new one or refund you, whichever you
> prefer. You don't have to chase the carrier.

Not sent yet and can't leave in time? `python website/orders.py delay <order> <new date>` before the promised day.

### Mac or Linux

> Yes, it works on a Mac with macOS 15 or newer and on 64-bit Linux, and your key works there too. Get it at handdowndrive.com/download, which also says how to
> open it the first time.

**The Mac shows the photos, but the app can't open the drive:** the drive is in Windows' own format (NTFS), which a Mac can only read.

> Your drive is set up in a way only Windows can write to. The way around it is a drive in the exFAT format, which works on both: on a Windows computer, use
> **Manage**, **Share and back up**, **Copy drive** to copy everything onto one. Please don't change the format of the drive you have: that erases it.

### Phone or tablet

> Hand-Down Drive needs a Windows, Mac or Linux computer. There's no phone or tablet version yet; if you leave your email at handdowndrive.com, I'll write once
> when there is. Bought it for a phone or tablet? I'll refund you, no problem.

### Something in the app doesn't work

> I'm sorry about that. In the app, open **Manage › Settings and help › Report problem**, click the copy button, and paste it into a reply to me, with a line about what you were
> doing. It has technical details, no photos. Your photos are safe: please don't delete or move anything while we look at it.

If photos seem to be missing: say to **stop using the drive**, and answer the same day. First questions: were they deleted or archived in the app
(Manage › Clean up › Archive)? Hidden (Manage › Share and back up › Hidden photos)? Is it the same drive?

### A family member was sent a key and doesn't know why

> Someone in your family bought Hand-Down Drive and sent you a key with your email address. There's nothing to pay. If you don't want it,
> just ignore it.

### "Delete my details"

Waitlist or free account: delete their rows in DynamoDB (Explore items › the waitlist table, platform `account` for a free account, and in the main table
`USER#<email>` when it says role `free`). A buyer: their name, address and email can go when they ask, but keep what the tax
records need (Stripe keeps its own). Answer within 30 days.

## Every day (10 minutes)

1. The support mailbox: answer everyone within one working day.
2. AWS and GitHub alert emails: `PRODUCTION.md` › When something breaks.
3. `python website/orders.py list`: any EMAIL NOT SENT? `resend` it.
4. `python website/orders.py to-ship`: pack what's due, then `shipped`; `delay` what can't make it.

## Every week (20 minutes)

1. Stripe: open disputes (answer within the date shown, with the tracking number), failed webhooks, payouts.
2. Parcels sent more than 10 business days ago: did they arrive?
3. New questions that came up twice: write the answer here, or fix the app or page that caused them.
4. GitHub › Actions: *Is the website up* still runs (GitHub switches it off after 60 days without a commit).

Once a month: `python website/orders.py backup <file>`, and what drives cost now (`PRODUCTION.md` › Drives).

## Known issues

What people may run into that we know about. Add a line when it's found, remove it when the fix is released.

| What they see | What to say | Until |
| --- | --- | --- |
| "Windows protected your PC" on first open | the answer above | the app is signed, and then some time |
| A Mac says it can't check the app on first open | the answer above | not planned |
| Smart App Control blocks the app | the answer above | the app is signed |
| No phone or tablet version | the answer above | |
| Refunding only the key of a drive with a key doesn't stop that key | nothing: it's in their favour (`orders.py revoke-key` if it matters) | |
| A refunded or replaced key can go on working for about a week, or longer on a computer that is never online | nothing | |

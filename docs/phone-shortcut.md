# The Kinshelf shortcut (send whole years from an iPhone)

A web page on an iPhone can only see the photos someone taps in the photo picker: Safari has no way to
ask for the whole library, and every picked photo is copied (and often converted) before the page gets
it. That is why picking hundreds of photos is slow and fills the phone's storage.

The Shortcuts app can read the whole library. The Kinshelf shortcut does the library work, and the phone
page (the one the QR code opens) does the choosing and shows the progress:

1. On the phone page, **Count my photos by year** runs the shortcut. It counts the photos and videos of
   every year and reports them to the computer, then Safari comes back to the phone page.
2. The phone page lists the years with their counts. The family ticks some and taps **Send**.
3. That runs the shortcut again. This time the computer tells it which years to send, and it sends them
   one by one, oldest first, asking first whether the computer already has each one (so a run that was
   cut off carries on where it stopped, and photos already on the drive are skipped).
4. Both the phone page and the computer show "312 of 1,840" while it runs.

The shortcut talks only to the address in the QR code (`http://<computer>:<port>/<token>/`), which works
only while the Import from phone page is open on the computer.

## Routes the shortcut uses (all under `/<token>/`)

| Route | What it does |
|---|---|
| `GET job` | `{"do": "count", "years": [...]}` or, after years were picked on the page, `{"do": "send", "years": [...], "total": n}`. Each year is `{"year": 2019, "from": "2019-01-01 00:00:00", "to": "2019-12-31 23:59:59"}`. |
| `GET count?year=2019&n=1234` | One year's count (POST with a JSON body `{"year", "n"}` works too). |
| `GET has?name=IMG_1234&modified=<ISO date taken>` | `{"have": bool, "send": "yes"/"no"}`. Once the computer stops receiving, always `"no"`. |
| `POST upload?name=IMG_1234&modified=<ISO date taken>` | The file as the request body. Size and file type may be left out: the computer uses the request's length and looks at the first bytes. |
| `GET finished` | The run is over (the page shows Done). |

The phone page uses `GET years` (counts and progress) and `POST years` (`{"years": [2019, 2020]}`).

## Building it (once, on an iPhone)

Make a new shortcut named exactly **Kinshelf** (the page runs it by that name). In its details set
**Receive Text input from Nowhere**, *If there's no input:* **Ask For
Text** (prompt: "Kinshelf address from the computer"). Then add these actions:

1. **Set Variable** `Base` to *Shortcut Input*.
2. **Get Contents of URL** `Base` + `job` (method GET). Call the result `Job`.
3. **Get Dictionary Value** `do` in `Job` → **Set Variable** `Do`.
4. **Get Dictionary Value** `years` in `Job` → **Set Variable** `Years`.
5. **If** `Do` *is* `count`
   1. **Repeat with Each** item in `Years`
      1. **Get Dictionary Value** `from` in *Repeat Item* → **Date** (*Specified Date*: that value) → **Set Variable** `From`.
      2. **Get Dictionary Value** `to` in *Repeat Item* → **Date** → **Set Variable** `To`.
      3. **Get Dictionary Value** `year` in *Repeat Item* → **Set Variable** `Year`.
      4. **Find Photos** where *Date Taken is between* `From` *and* `To` (no limit).
      5. **Count** *Items* in *Photos*.
      6. **Get Contents of URL** `Base` + `count?year=` + `Year` + `&n=` + *Count* (GET).
   2. **End Repeat**
6. **Otherwise**
   1. **Repeat with Each** item in `Years`
      1. `From`, `To` as in 5.1.1 and 5.1.2.
      2. **Find Photos** where *Date Taken is between* `From` *and* `To`, *Sort by* Date Taken, *Order* Oldest First, no limit.
      3. **Repeat with Each** item in *Photos*
         1. **Get Name** of *Repeat Item 2* → **URL Encode** → **Set Variable** `Name`.
         2. **Get Details of Images**: *Date Taken* of *Repeat Item 2* → **Format Date** (*ISO 8601*, include time) → **URL Encode** → **Set Variable** `Taken`.
         3. **Get Contents of URL** `Base` + `has?name=` + `Name` + `&modified=` + `Taken` (GET).
         4. **Get Dictionary Value** `send` in *Contents of URL*.
         5. **If** *Dictionary Value* *is* `yes`
            1. **Get Contents of URL** `Base` + `upload?name=` + `Name` + `&modified=` + `Taken`, *Method* POST,
               *Request Body* **File**, *File* = *Repeat Item 2*.
         6. **End If**
      4. **End Repeat**
   2. **End Repeat**
   3. **Get Contents of URL** `Base` + `finished`.
7. **End If**

No "Open URLs" at the end: the page's run link brings Safari back when the shortcut finishes.

The first run asks for Photos access (choose **Allow Full Access**: with limited access Find Photos only
sees the photos picked there), maybe for the local network (**Allow**), and to allow sending to the
computer's address (**Always Allow**, or it asks every run). For big batches, turn on **Settings › Apps ›
Shortcuts › Advanced › Allow Sharing Large Amounts of Data**. The phone page lists these steps.

The page runs the shortcut with `shortcuts://x-callback-url/run-shortcut?name=Kinshelf&input=text&text=<page>`
and `x-success`/`x-cancel`/`x-error` back to the page. The shortcut's first request (`job`) tells the computer
it's installed: if the page comes back without that request, it says the shortcut didn't start and offers
the Add button again.

Only Shortcuts on an Apple device can make a shortcut others can install (since iOS 15 an unsigned file
can't be imported, and `shortcuts sign` needs a Mac signed into iCloud, which CI runners aren't), so the
shortcut is built by hand once and shared as an iCloud link, which installs with one tap on **Add Shortcut**.
To share it: in Shortcuts, press and hold the shortcut › Share › **Copy iCloud Link**. A link is a copy of
the shortcut as it was then: after changing the shortcut, share it again and update the link. Put that link in
`SHORTCUT_URL` in `familyphotos/phones.py` (or the `FAMILYPHOTOS_SHORTCUT_URL` setting) and the phone
page shows "Get the Kinshelf shortcut" with it.

## Limits

* Shortcuts runs in the foreground: the phone has to stay unlocked with Shortcuts open. If it locks, the
  run stops; the page shows *Paused* and **Carry on sending** runs it again (what arrived is skipped).
* Live Photos arrive as the still photo (the short clip needs the cable).
* Shortcuts holds each file in memory while sending it, so very long 4K videos can make it stop. Run it
  again; that video can come by cable.
* Photos only in iCloud ("Optimize iPhone Storage") are downloaded by the phone first, which is slower.

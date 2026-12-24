"""The product key email as a picture guide (HTML), for people who don't use computers much: three
steps with pictures (in the browser, in the app, in the inbox), what they can relax about, then the family keys. emails.py has the same words as plain text.

Email programs are old browsers: tables for layout, every style inline, no web fonts. Outlook draws with Word, so
widths and colors are also given as attributes. The pictures are on the website (tools/make_email_pictures.py), and
everything they show is also said in words, because many programs hide pictures at first."""
from html import escape

from .config import SELLER

MILK, PAPER, WALNUT, RUST, SUN, SKY, MINT = "#fffaf0", "#f3e6cf", "#3b2416", "#b0451c", "#ffcf5c", "#aadcea", "#d3e8b8"
SANS = "font-family:'Segoe UI',Helvetica,Arial,sans-serif;"
SLAB = "font-family:Rockwell,'Roboto Slab',Georgia,serif;"
TABLE = '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0"'

UNLOCK_SUBJECT = "Unlock Hand-Down Drive?"   # the subject of emails.unlock_request


def _p(html, size=18, below=16):
    return f'<p style="margin:0 0 {below}px;{SANS}font-size:{size}px;line-height:1.5;color:{WALNUT};">{html}</p>'


def _h(text, size=24, tag="h2", below=12):
    return f'<{tag} style="margin:0 0 {below}px;{SLAB}font-size:{size}px;line-height:1.25;font-weight:bold;color:{WALNUT};">{text}</{tag}>'


def _a(url, text):
    return f'<a href="{escape(url)}" style="color:{RUST};font-weight:bold;text-decoration:underline;">{text}</a>'


def _button(url, text):
    return (f'<table role="presentation" cellpadding="0" cellspacing="0" border="0" style="margin:0 0 16px;"><tr>'
            f'<td align="center" bgcolor="{RUST}" style="background:{RUST};border-radius:8px;mso-padding-alt:16px 28px;">'
            f'<a href="{escape(url)}" style="display:inline-block;padding:16px 28px;{SANS}font-size:20px;line-height:1.2;'
            f'font-weight:bold;color:{MILK};text-decoration:none;">{text}</a></td></tr></table>')


def _picture(s, name, w, h, alt):
    return (f'<img src="{escape(s.site_url)}/assets/email/{name}.png" width="{w}" height="{h}" alt="{escape(alt)}" '
            f'style="display:block;width:100%;max-width:{w}px;height:auto;border:0;margin:0 0 20px;{SANS}font-size:16px;'
            f'line-height:1.4;color:{WALNUT};">')


def _band(html, color=MILK, pad="32px 40px"):
    return f'<tr><td class="pad" bgcolor="{color}" style="background:{color};padding:{pad};">{html}</td></tr>'


def _note(html, color):
    return f'{TABLE}><tr><td bgcolor="{color}" style="background:{color};border-radius:10px;padding:18px 20px;">{html}</td></tr></table>'


def _step(when, title, html):
    return _band(
        f'<table role="presentation" cellpadding="0" cellspacing="0" border="0" style="margin:0 0 10px;"><tr><td bgcolor="{RUST}" '
        f'style="background:{RUST};border-radius:6px;padding:4px 12px;{SANS}font-size:16px;line-height:1.4;font-weight:bold;'
        f'color:{MILK};">{when}</td></tr></table>{_h(title, 26)}{html}', pad="24px 40px 12px")


def _inbox_line():
    """What to look for in the inbox, drawn as a line of one. The words are the unlock email's sender and subject."""
    return (f'{TABLE} style="margin:0 0 16px;"><tr><td bgcolor="#ffffff" style="background:#ffffff;border:3px solid {SUN};border-radius:8px;'
            f'padding:14px 18px;{SANS}font-size:18px;line-height:1.4;color:{WALNUT};">Hand-Down Drive<br><b>{UNLOCK_SUBJECT}</b></td></tr></table>')


def _show_key(keys_page):
    """The key itself stays off the email: most people never need it. Email programs can't open and close a part of an
    email, so the way to see it is the keys page, with its Copy my key button. The plain text version has the key in it."""
    return _p(f"<b>Rather paste a product key?</b> {_a(keys_page, 'Show my key')}, press <b>Copy my key</b>, then in the app click "
              "<b>Paste the key instead</b>, paste it and click <b>Save key</b>.", 16)


def _steps(s, download, keys_page):
    contact = f'<a href="mailto:{escape(s.support_email)}" style="color:{RUST};">write to us</a>' if s.support_email else "reply to this email"
    return (
        _step("First", "Get the app",
              _p("Do this on your <b>Windows computer</b>, with your photo drive plugged in.")
              + _button(download, "Download Hand-Down Drive")
              + _p("Open your <b>Downloads</b> folder and drag <b>HandDownDrive</b> onto your photo drive. Then <b>double-click it</b> there.")
              + _p("Already have the app? Just open it.", 16)
              + _note(_h("If Windows shows a blue box", 20, below=8)
                      + _p("It says <b>&ldquo;Windows protected your PC&rdquo;</b>. Nothing is wrong. Windows does that for new programs it "
                           "hasn't seen much of yet.")
                      + _p("Click <b>More info</b>.", below=10)
                      + _picture(s, "windows-1", 480, 231, "Drawing of the blue Windows box. More info is the underlined link below the message.")
                      + _p("Then click <b>Run anyway</b>.", below=10)
                      + _picture(s, "windows-2", 480, 231, "Drawing of the same box after that click. Run anyway is a button at the bottom.")
                      + _p("Only do this for the file you got from the button in this email.", 16, 0), PAPER))
        + _step("Next, in the app", "Type your email address",
                _p("The app asks <b>&ldquo;Do you have a product key?&rdquo;</b> Type the email address <b>this email came to</b>, "
                   "and click <b>Email me a link</b>.")
                + _picture(s, "app-unlock", 520, 392, "The app's question, Do you have a product key? The box for your email address "
                                                      "is in the middle, with the Email me a link button under it.")
                + _p("<b>Don't see the question?</b> Click <b>Unlock everything</b> at the top.", 16))
        + _step("Last, in your inbox", "Press Approve",
                _p("We send you <b>a new email</b>, not this one. Look in your inbox for:", below=10)
                + _inbox_line()
                + _p("Open it, click the link and press <b>Approve</b>. Then go back to the app. It unlocks by itself.")
                + _p("Can't find it after a few minutes? Look in your spam folder.", 16)
                + _p("<b>That's it.</b> You can now bring in photos from your phone, name everyone, add stories and tags, "
                     "fix dates and clean up.")
                + _show_key(keys_page)
                + _p(f"<b>Stuck?</b> Just {contact}, and tell us what you see.", 16))
        + _band(_note(_h("Before you clear your phone", 20, below=6)
                      + _p("Don't delete from your phone until the photos open on two drives.", below=0), SKY), pad="8px 40px 32px"))


def _relax(paid):
    rows = ([("You paid once.", "There is nothing more to pay.")] if paid else []) + [
        ("No account and no password.", "Your email address is all you need."),
        ("It's private.", "The key is checked on your own computer. Your photos stay on your drive, and nothing is uploaded unless you turn on AI tags.")]
    return _band(_h("Good to know") + TABLE + ">" + "".join(
        f'<tr><td width="34" valign="top" style="width:34px;{SANS}font-size:22px;line-height:27px;font-weight:bold;color:{RUST};">&#10003;</td>'
        f'<td valign="top">{_p(f"<b>{a}</b> {b}", below=12)}</td></tr>' for a, b in rows) + "</table>", PAPER, "32px 40px 20px")


def _family(tier, keys_page):
    link_note = _p("The links to your keys page work for 7 days and are only for you, so please don't forward this email. "
                   "After that, the page emails you a fresh link.", 16, 0)
    if tier["invites"]:
        return _band(_h("Share it with family")
                     + _p(f"You can send <b>{tier['invites']} more keys</b> to family members. Open your keys page and type their email. "
                          "Each person gets a key of their own.")
                     + _button(keys_page, "Send a key to family") + link_note, MINT)
    return _band(_h("Need your key later?") + _p("Your keys page always has it.") + _button(keys_page, "Open your keys page") + link_note, MINT)


def key_email(s, tier, keys_page, download, title, intro, *, paid=True, last=""):
    """The whole email. `title` is text; `intro` (above the steps) and `last` (small print) are HTML the caller has escaped."""
    if paid and s.support_email:
        mail = escape(s.support_email)
        reach = f'reply to this email or write to <a href="mailto:{mail}" style="color:{WALNUT};">{mail}</a>'
    else:
        reach = "just reply to this email"
    small = (_p(f"<b>Not right for your family?</b> You have 30 days to get a full refund: {reach}.", 16) if paid else "") \
        + (_p(last, 16) if last else "") + _p(f"Your key works on {tier.get('pcs', 2)} of your computers. Hand-Down Drive is sold by {escape(SELLER)}.", 14, 0)
    body = (
        _band(f'<a href="{escape(s.site_url)}" style="text-decoration:none;"><img src="{escape(s.site_url)}/assets/email/logo.png" '
              f'width="260" height="78" alt="Hand-Down Drive" style="display:block;width:260px;height:auto;border:0;{SLAB}font-size:24px;'
              f'font-weight:bold;color:{WALNUT};"></a>', pad="20px 28px 8px")
        + _band(_h(escape(title), 32, "h1") + "".join(_p(x) for x in intro), pad="12px 40px 12px")
        + _steps(s, download, keys_page) + _relax(paid)
        + _family(tier, keys_page) + _band(small, pad="28px 40px 36px"))
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="color-scheme" content="light"><meta name="supported-color-schemes" content="light">
<title>{escape(title)}</title>
<style>@media (max-width:620px){{.pad{{padding-left:18px!important;padding-right:18px!important}}}}</style></head>
<body style="margin:0;padding:0;background:{PAPER};-webkit-text-size-adjust:100%;">
<div style="display:none;max-height:0;overflow:hidden;mso-hide:all;">How to start using it, with pictures. Please keep this email.</div>
{TABLE} bgcolor="{PAPER}" style="background:{PAPER};"><tr><td align="center">
<!--[if mso]><table role="presentation" width="600" cellpadding="0" cellspacing="0" border="0"><tr><td><![endif]-->
{TABLE} style="max-width:600px;text-align:left;">{body}</table>
<!--[if mso]></td></tr></table><![endif]-->
</td></tr></table></body></html>"""

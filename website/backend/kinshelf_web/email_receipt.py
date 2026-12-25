"""The HTML version of the emails that carry a product key, laid out like a receipt: one button, then
what to do, in the order it happens. People unlock with their email address, and a second email comes only after they type
it in the app: say so, or they go looking for something in this one. The key itself isn't shown here: "Get my key" opens the keys
page, where it can be copied. emails.py writes the plain text that goes with it, and that one has the key.

Mail programs are old browsers: tables for layout, every style inline, the logo a PNG on the website, the device's own
fonts. The <style> block only adds to that (phone sizes), because some programs drop it."""
from html import escape

RUST, WALNUT, SOFT, LINE, MILK = "#b0451c", "#3b2416", "#6f5a4b", "#eadfcd", "#fffaf0"
SANS = "-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,Helvetica,Arial,sans-serif"

STYLE = """
body { margin: 0; padding: 0; }
@media (max-width: 480px) {
  .outer { padding: 0 !important; }
  .card { border-width: 0 !important; border-radius: 0 !important; }
  .pad { padding-left: 22px !important; padding-right: 22px !important; }
  .title { font-size: 26px !important; line-height: 32px !important; }
  .btn a { display: block !important; }
  .btn { width: 100% !important; }
}
"""


def _link(url, words):
    return f'<a href="{escape(url)}" style="color:{RUST};text-decoration:underline">{escape(words)}</a>'


def _table(rows, style="", attrs='width="100%"'):
    return f'<table role="presentation" {attrs} cellpadding="0" cellspacing="0" border="0" style="{style}">{rows}</table>'


def _row(inner, top=0, bottom=0):
    return (f'<tr><td class="pad" style="padding:{top}px 40px {bottom}px;font-family:{SANS};font-size:16px;line-height:24px;'
            f'color:{WALNUT}">{inner}</td></tr>')


def _heading(words):
    return (f'<h2 style="margin:0 0 8px;font-family:{SANS};font-size:18px;line-height:24px;font-weight:700;color:{WALNUT}">'
            f'{escape(words)}</h2>')


def _rule():
    return _row(f'<div style="border-top:1px solid {LINE};font-size:0;line-height:0">&nbsp;</div>', 28, 0)


def _button(url, words):
    # Outlook on Windows ignores padding on a link: mso-padding-alt gives the cell that room instead
    return _table(
        f'<tr><td align="center" bgcolor="{RUST}" style="border-radius:8px;background-color:{RUST};mso-padding-alt:15px 34px">'
        f'<a href="{escape(url)}" style="display:inline-block;padding:15px 34px;font-family:{SANS};font-size:17px;'
        f'line-height:22px;font-weight:700;color:#ffffff;text-decoration:none">{escape(words)}</a></td></tr>',
        "border-collapse:separate", 'class="btn"')


def _windows_box(s):
    """The blue warning Windows shows for new programs, with a drawing of each click."""
    def picture(n, alt):
        return (f'<img src="{escape(s.site_url)}/assets/email/windows-{n}.png" width="400" alt="{escape(alt)}" '
                f'style="display:block;width:100%;max-width:400px;height:auto;border:0;font-size:14px;line-height:20px;color:{SOFT}">')

    return _table(
        f'<tr><td style="padding:16px 18px 18px;background-color:{MILK};border:1px solid {LINE};border-radius:10px;font-family:{SANS};'
        f'font-size:15px;line-height:22px;color:{WALNUT}"><b>If Windows shows a blue box</b><br>It says "Windows protected your PC". '
        'It does that for new programs.'
        '<div style="padding:12px 0 8px">Click <b>More info</b>.</div>'
        + picture(1, "Drawing of the blue Windows box: More info is the underlined link below the message.")
        + '<div style="padding:14px 0 8px">Then click <b>Run anyway</b>.</div>'
        + picture(2, "Drawing of the same box after that click: Run anyway is a button at the bottom.")
        + f'<div style="padding-top:12px;font-size:14px;line-height:21px;color:{SOFT}">Only do this for the file from this email.</div>'
        "</td></tr>", "border-collapse:separate;margin:0 0 22px")


def _mac_box():
    """The same warning on a Mac, in words."""
    return _table(
        f'<tr><td style="padding:16px 18px 18px;background-color:{MILK};border:1px solid {LINE};border-radius:10px;font-family:{SANS};'
        f'font-size:15px;line-height:22px;color:{WALNUT}"><b>If a Mac won\'t open it</b><br>It says it can\'t check the app. It does that for '
        'new programs. Click <b>Done</b>. Then open <b>System Settings</b>, click <b>Privacy &amp; Security</b>, scroll down and click '
        "<b>Open Anyway</b>.</td></tr>", "border-collapse:separate;margin:0 0 22px")


def _steps(steps):
    """[(what to do, how, a box to go under it)], the first in bold on a line of its own. No numbers: they read as something to look for."""
    return "".join(f'<p style="margin:0 0 18px"><b style="font-size:17px">{escape(head)}</b><br>{how}</p>{"".join(box)}'
                   for head, how, *box in steps)


def _use_the_key(s, email):
    """(button words, line under the button, steps). During a pre-order unlocking is for later."""
    who = f'<b style="color:{RUST}">{escape(email)}</b>'
    unlock = [
        ("Type your email address in the app",
         f"When it asks for a key, type {who} and click <b>Email me a link</b>."
         f'<br><span style="font-size:14px;line-height:21px;color:{SOFT}">If it doesn\'t ask, click <b>Unlock everything</b> at '
         "the top.</span>"),
        ("Then check your email",
         "Open the new one called <b>Unlock Hand-Down Drive?</b> Click the link in it, then <b>Approve</b>. The app "
         "unlocks by itself, and you can bring in photos from your phone, name everyone, add stories and tags, fix dates and clean up.")]
    if s.tiers.get("presale"):
        return ("Download it free",
                "This is a pre-order. Until the paid version comes out, everything is free and there is nothing to unlock.",
                [("When the paid version comes out", "Open Hand-Down Drive and click <b>Update and restart</b>."), *unlock])
    return ("Download Hand-Down Drive", "Free for Windows, Mac and Linux. Already have it? Just open it.",
            [("Open Hand-Down Drive on your computer",
              "On Windows, put the download on your photo drive and double-click it. On a Mac, drag the app onto <b>Applications</b> and open it. "
              "The download page has every step, for Linux too.", _windows_box(s), _mac_box()), *unlock])


def page(s, *, title, intro, email, download, keys_page, keys_head, keys_text, keys_words, link_note, two_drives, foot,
         preview):
    """The whole email. `intro` and `foot` are lists of paragraphs in plain words; `foot` may hold (words, url) pairs."""
    def para(p, style):
        inner = "".join(_link(x[1], x[0]) if isinstance(x, tuple) else escape(x) for x in ([p] if isinstance(p, str) else p))
        return f'<p style="margin:0 0 10px;{style}">{inner}</p>'

    button, under, steps = _use_the_key(s, email)
    small = f"font-size:14px;line-height:21px;color:{SOFT}"
    rows = "".join([
        _row(f'<img src="{escape(s.site_url)}/assets/email/logo.png" width="256" height="48" alt="Hand-Down Drive" '
             f'style="display:block;border:0;width:256px;height:48px;font-family:{SANS};font-size:22px;font-weight:700;'
             f'color:{WALNUT}">', 32, 28),
        _row(f'<h1 class="title" style="margin:0 0 10px;font-family:{SANS};font-size:30px;line-height:36px;font-weight:700;'
             f'color:{WALNUT}">{escape(title)}</h1>' + "".join(para(p, "") for p in intro), 0, 12),
        _row(_button(download, button) + f'<div style="padding-top:10px;{small}">{escape(under)}</div>', 8),
        _rule(),
        _row(_steps(steps), 26),
        _row(f'<b>{escape(two_drives)}</b>'),
        _row(f'<div style="{small}">Rather use the product key? {_link(keys_page, "Get my key")}: click <b>Copy my key</b> there, '
             'then choose <b>Paste the key instead</b> in the app and click <b>Save key</b>.</div>', 12),
        _rule(),
        _row(_heading(keys_head) + para(keys_text, "") + para([(keys_words, keys_page)], "font-weight:700")
             + para(link_note, small), 24),
        _rule(),
        _row("".join(para(p, small) for p in foot), 20, 26),
    ])
    card = _table(rows, f"max-width:600px;background-color:#ffffff;border:1px solid {LINE};border-radius:14px;"
                  "border-collapse:separate", 'class="card" width="100%" bgcolor="#ffffff"')
    # Outlook on Windows doesn't know max-width, so it gets a table of its own
    return (
        '<!DOCTYPE html>\n<html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        '<meta name="color-scheme" content="light"><meta name="supported-color-schemes" content="light">'
        f"<title>{escape(title)}</title><style>{STYLE}</style></head>\n"
        f'<body style="margin:0;padding:0;background-color:{MILK}">'
        f'<div style="display:none;max-height:0;overflow:hidden;color:{MILK}">{escape(preview)}</div>'
        + _table(f'<tr><td class="outer" align="center" style="padding:28px 12px">'
                 '<!--[if mso]><table role="presentation" width="600" cellpadding="0" cellspacing="0" border="0"><tr><td><![endif]-->'
                 f"{card}<!--[if mso]></td></tr></table><![endif]--></td></tr>",
                 f"background-color:{MILK}", f'width="100%" bgcolor="{MILK}"')
        + "</body></html>\n")

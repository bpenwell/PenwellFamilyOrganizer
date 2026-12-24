"""The HTML version of the emails that carry a product key, laid out like a receipt: the email address
that unlocks the app first, one button, three short steps. The key itself isn't shown here: "Show my key" opens the keys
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
  .email { font-size: 19px !important; line-height: 26px !important; }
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


def _unlock_box(email):
    return _table(
        f'<tr><td style="padding:18px 20px;background-color:{MILK};border:2px solid {RUST};border-radius:10px;'
        f'font-family:{SANS}"><div style="font-size:14px;line-height:20px;font-weight:700;color:{RUST}">Unlock with your '
        f'email address</div><div class="email" style="padding:4px 0 6px;font-size:22px;line-height:30px;font-weight:700;'
        f'color:{WALNUT};word-break:break-word;overflow-wrap:anywhere"><a href="mailto:{escape(email)}" style="color:{WALNUT};'
        f'text-decoration:none">{escape(email)}</a></div><div style="font-size:14px;line-height:21px;color:{SOFT}">There\'s no '
        'long key to copy. Type this address in the app and approve the email we send you.</div></td></tr>',
        "table-layout:fixed;border-collapse:separate")


def _facts(facts):
    cell = f"padding:10px 0;border-bottom:1px solid {LINE};font-family:{SANS};font-size:15px;line-height:22px"
    return _table("".join(
        f'<tr><td valign="top" style="{cell};color:{SOFT};padding-right:16px">{escape(k)}</td>'
        f'<td valign="top" align="right" style="{cell};color:{WALNUT};font-weight:600">{escape(v)}</td></tr>'
        for k, v in facts))


def _button(url, words):
    # Outlook on Windows ignores padding on a link: mso-padding-alt gives the cell that room instead
    return _table(
        f'<tr><td align="center" bgcolor="{RUST}" style="border-radius:8px;background-color:{RUST};mso-padding-alt:15px 34px">'
        f'<a href="{escape(url)}" style="display:inline-block;padding:15px 34px;font-family:{SANS};font-size:17px;'
        f'line-height:22px;font-weight:700;color:#ffffff;text-decoration:none">{escape(words)}</a></td></tr>',
        "border-collapse:separate", 'class="btn"')


def _steps(steps):
    return _table("".join(
        f'<tr><td width="30" valign="top" style="padding:8px 0;font-family:{SANS};font-size:16px;line-height:24px;'
        f'font-weight:700;color:{RUST}">{n}.</td><td valign="top" style="padding:8px 0;font-family:{SANS};font-size:16px;'
        f'line-height:24px;color:{WALNUT}">{step}</td></tr>' for n, step in enumerate(steps, 1)))


def _use_the_key(s, download, email):
    """(button words, line under the button, heading, steps). During a pre-order it is for later."""
    save = [
        "Click <b>Manage</b>, open <b>More tools</b>, and choose <b>Product key</b>.",
        f"Type <b>{escape(email)}</b> and click <b>Ask to unlock</b>. Then press <b>Approve</b> in the email we send you."
        " You can now bring in photos from your phone, name everyone, add stories and tags, fix dates and clean up."]
    if s.tiers.get("presale"):
        return ("Download free for Windows",
                "You don't need to unlock anything yet. This is a pre-order: until the paid version comes out, everything in "
                "Hand-Down Drive is free, so you can start today.",
                "When the paid version comes out",
                ["Open Hand-Down Drive. When it offers the new version, click <b>Update and restart</b>.", *save])
    return ("Download for Windows", "It's a free download. Already have it? Go straight to step 2.",
            "How to use it",
            [f"Open Hand-Down Drive on your Windows computer. Don't have it yet? {_link(download, 'Download it')}, put the "
             "file on your photo drive and double-click it."
             f'<div style="padding-top:4px;font-size:14px;line-height:21px;color:{SOFT}">If Windows says "Windows '
             'protected your PC", click <b>More info</b>, then <b>Run anyway</b>: it does that for new programs.</div>',
             *save])


def page(s, *, title, intro, email, facts, download, keys_page, keys_head, keys_text, keys_words, link_note, two_drives, foot,
         preview):
    """The whole email. `intro` and `foot` are lists of paragraphs in plain words; `foot` may hold (words, url) pairs."""
    def para(p, style):
        inner = "".join(_link(x[1], x[0]) if isinstance(x, tuple) else escape(x) for x in ([p] if isinstance(p, str) else p))
        return f'<p style="margin:0 0 10px;{style}">{inner}</p>'

    button, under, how, steps = _use_the_key(s, download, email)
    small = f"font-size:14px;line-height:21px;color:{SOFT}"
    rows = "".join([
        _row(f'<img src="{escape(s.site_url)}/assets/email-logo.png" width="256" height="48" alt="Hand-Down Drive" '
             f'style="display:block;border:0;width:256px;height:48px;font-family:{SANS};font-size:22px;font-weight:700;'
             f'color:{WALNUT}">', 32, 28),
        _row(f'<h1 class="title" style="margin:0 0 10px;font-family:{SANS};font-size:30px;line-height:36px;font-weight:700;'
             f'color:{WALNUT}">{escape(title)}</h1>' + "".join(para(p, "") for p in intro), 0, 12),
        _row(_unlock_box(email)),
        _row(_button(download, button) + f'<div style="padding-top:10px;{small}">{escape(under)}</div>', 24),
        _row(_facts(facts), 20),
        _row(_heading(how) + _steps(steps), 28),
        _row(f'<b>{escape(two_drives)}</b>', 12),
        _row(f'<div style="{small}">Rather use the product key? {_link(keys_page, "Show my key")}, copy it, then choose <b>Paste the key '
             'instead</b> in the app and click <b>Save key</b>.</div>', 12),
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

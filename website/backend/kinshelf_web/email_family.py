"""The formatted (HTML) side of the emails that carry a product key: warm, with the drawn family from the website.

Every fact is also in the plain text next to it (emails.py). Mail programs are picky, so: tables for layout, styles on
each element, no web fonts, pictures from the site (assets/email/, drawn from brand/email-family-*.svg by tools/make_og.py)
with words that make sense when pictures are switched off."""
from html import escape as esc

from .config import SELLER

MILK, PAPER, WALNUT, SOFT, RUST = "#fffaf0", "#f3e6cf", "#3b2416", "#5b4332", "#b0451c"
SUN, SKY, BLUSH, MINT = "#ffcf5c", "#aadcea", "#ffc2a8", "#d3e8b8"
SANS = "'Segoe UI',Roboto,Helvetica,Arial,sans-serif"
SLAB = "'Roboto Slab',Rockwell,Georgia,'Times New Roman',serif"   # Georgia almost everywhere: nothing is downloaded


def _p(html, size=16, color=WALNUT, gap=14):
    return f'<p style="margin:0 0 {gap}px;font-family:{SANS};font-size:{size}px;line-height:1.55;color:{color}">{html}</p>'


def _h(text, size=23, gap=10):
    return (f'<h2 style="margin:0 0 {gap}px;font-family:{SLAB};font-size:{size}px;line-height:1.25;font-weight:bold;'
            f'color:{WALNUT}">{text}</h2>')


def _a(url, text):
    return f'<a href="{esc(url)}" style="color:{RUST};text-decoration:underline">{text}</a>'


def _button(url, text):
    return (f'<table role="presentation" cellpadding="0" cellspacing="0" border="0" style="margin:0 0 14px"><tr>'
            f'<td bgcolor="{RUST}" style="border-radius:10px;mso-padding-alt:13px 24px"><a href="{esc(url)}" '
            f'style="display:inline-block;padding:13px 24px;font-family:{SANS};font-size:16px;line-height:1.3;font-weight:bold;'
            f'color:#ffffff;text-decoration:none">{text}</a></td></tr></table>')


def _row(html, bg=MILK, pad="28px 36px 14px"):
    return f'<tr><td class="pad" bgcolor="{bg}" style="padding:{pad};background-color:{bg}">{html}</td></tr>'


def _picture(s, name, alt, height, bg):
    return (f'<tr><td bgcolor="{bg}" style="padding:0;background-color:{bg};font-size:0;line-height:0">'
            f'<img src="{esc(s.site_url)}/assets/email/family-{name}.jpg" width="600" height="{height}" alt="{alt}" '
            f'style="display:block;width:100%;max-width:600px;height:auto;border:0;font-family:{SANS};font-size:15px;'
            f'line-height:1.5;color:{WALNUT};text-align:center"></td></tr>')


def _steps(steps):
    """What to do, in order, each under a coloured label that says where: people looked in their inbox too early."""
    rows = ""
    for i, (where, body) in enumerate(steps):
        rows += (f'<tr><td style="padding:0 0 8px"><table role="presentation" cellpadding="0" cellspacing="0" border="0"><tr>'
                 f'<td bgcolor="{(SUN, BLUSH, MINT)[i % 3]}" style="padding:5px 14px;border-radius:14px;font-family:{SANS};'
                 f'font-size:15px;line-height:1.3;font-weight:bold;color:{WALNUT}">{where}</td></tr></table></td></tr>'
                 f'<tr><td style="padding:0 0 14px">{body}</td></tr>')
    return f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0">{rows}</table>'


def _how_to(s, keys_url, download):
    """The same steps as emails._how_to, with the names they'll see on screen. The key itself isn't in sight: the app
    needs only the email address, and whoever wants the key opens it on the keys page."""
    get = _button(download, "Download Hand-Down Drive")
    unlock = [("In Hand-Down Drive", _p(
        "It asks for your email when it opens. Type the address this email came to, and click <b>Email me a link</b>. "
        "Not asked? Click <b>Unlock everything</b> at the top.")),
        ("Then in your email", _p("Look for a new email from us called <b>Unlock Hand-Down Drive?</b> Click the link in it, "
                                  "then <b>Approve</b>. That&rsquo;s it: the app unlocks by itself."))]
    paste = _p(f"Rather paste a key? {_a(keys_url, 'Show my key')}. {LINK_NOTE}", 14, SOFT)
    if s.tiers.get("presale"):
        return _row(_h("You don&rsquo;t need the key yet") + _p(
            "This is a pre-order. Until the paid version comes out, everything in Hand-Down Drive is free. You can start today.")
            + get + _h("When the paid version comes out", 20) + _p(
                "Open Hand-Down Drive. When it offers the new version, click <b>Update and restart</b>.") + _steps(unlock) + paste,
            pad="8px 36px 14px")
    return _row(_h("How to unlock it", gap=14) + _steps([("On your Windows computer", _p(
        "Open Hand-Down Drive. Don&rsquo;t have it yet? It&rsquo;s a free download.", gap=10) + get + _p(
        "Put the file on your photo drive and double-click it. If Windows says &ldquo;Windows protected your PC&rdquo;, click "
        "<b>More info</b>, then <b>Run anyway</b>: it does that for new programs.", 14, SOFT, 6)), *unlock]) + paste, pad="8px 36px 14px")


def page(s, subject, title, intro, keys_url, download, after):
    """A whole email. `intro` and `after` are ready HTML; `title` and `subject` are plain text."""
    rows = (
        f'<tr><td class="pad" bgcolor="{MILK}" style="padding:24px 36px 20px;background-color:{MILK}">'
        f'<a href="{esc(s.site_url)}" style="text-decoration:none"><img src="{esc(s.site_url)}/assets/email/family-logo.png" '
        f'width="232" height="42" alt="Hand-Down Drive" style="display:block;border:0;width:232px;height:42px;font-family:{SLAB};'
        f'font-size:22px;font-weight:bold;color:{WALNUT}"></a></td></tr>'
        + _picture(s, "hero", "Drawn family photos: the beach, a birthday cake, first steps", 250, SUN)
        + _row(f'<h1 class="big" style="margin:0 0 12px;font-family:{SLAB};font-size:32px;line-height:1.2;font-weight:bold;'
               f'color:{WALNUT}">{esc(title)}</h1>{intro}', pad="30px 36px 10px")
        + _how_to(s, keys_url, download)
        + _row(f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0"><tr><td bgcolor="{SUN}" '
               f'style="padding:16px 20px;background-color:{SUN};border-radius:12px">'
               + _p("<b>Don&rsquo;t delete from your phone until the photos open on two drives.</b>", gap=0)
               + '</td></tr></table>', pad="0 36px 24px")
        + after)
    return (
        '<!DOCTYPE html>\n<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">'
        '<meta name="x-apple-disable-message-reformatting"><meta name="format-detection" content="telephone=no,date=no,address=no,email=no">'
        f'<meta name="color-scheme" content="light"><meta name="supported-color-schemes" content="light"><title>{esc(subject)}</title>'
        '<style>:root{color-scheme:light}@media (max-width:480px){.pad{padding-left:20px!important;padding-right:20px!important}'
        '.big{font-size:27px!important}}</style></head>\n'
        f'<body style="margin:0;padding:0;background-color:{PAPER}">'
        '<div style="display:none;max-height:0;overflow:hidden;mso-hide:all">How to unlock Hand-Down Drive. Please keep this email.'
        + "&#847;&zwnj;&nbsp;" * 40 + '</div>'
        f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" bgcolor="{PAPER}" style="background-color:{PAPER}">'
        '<tr><td align="center" style="padding:0">'
        '<!--[if mso]><table role="presentation" width="600" cellpadding="0" cellspacing="0" border="0"><tr><td><![endif]-->'
        '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="max-width:600px;margin:0 auto">\n'
        + rows.replace("</tr><tr>", "</tr>\n<tr>")
        + '</table><!--[if mso]></td></tr></table><![endif]--></td></tr></table></body></html>')


LINK_NOTE = "That link works for 7 days and is only for you. After that, the page emails you a fresh one."


def computers(n, paid):
    """Where the key works; `paid` adds that there is nothing more to pay."""
    more = "You paid once: there is no account, no password and nothing more to pay. " if paid else ""
    return _row(_p(f"{more}The key works on {n} of your computers, and is checked on your own computer.", 14, SOFT), pad="0 36px 12px")


def family(s, invites, keys_url):
    """The keys to give away, for a plan that has them. The keys page says how many are left."""
    if not invites:
        return ""
    return (_picture(s, "sofa", "A drawn grandmother and two children looking at photos together", 200, SKY)
            + _row(_h("Share it with family") + _p("Your family can have keys of their own. Type their email on your keys "
                                                   "page, and we send them one.")
                   + _button(keys_url, "Send a key to family"), "#c6e8f2"))


def footer(s, first=""):
    """`first`: the refund line or the like, ready HTML."""
    return _row((_p(first, 15) if first else "") + _p(
        f"<b>Keep them. Relive them. Hand them down.</b><br>Hand-Down Drive is sold by {esc(SELLER)}.<br>"
        f"{_a(s.site_url, esc(s.site_url.split('//')[-1]))}", 14, SOFT), PAPER, "24px 36px 22px")


def refund(s):
    contact = (f'reply to this email or write to {_a("mailto:" + s.support_email, esc(s.support_email))}' if s.support_email
               else "just reply to this email")
    if s.tiers.get("presale"):
        return f"<b>Changed your mind before then?</b> For a full refund, {contact}."
    return f"<b>Not right for your family?</b> You have 30 days to get a full refund: {contact}."


def plain(*paragraphs):
    """Paragraphs of ready HTML, for an intro."""
    return "".join(_p(x) for x in paragraphs)


def strip(html):
    return _row(html, pad="0 36px 12px")

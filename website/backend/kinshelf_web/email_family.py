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


def _key_box(keys_url):
    """No key in sight: the app needs only this email address. Whoever wants the key opens it on the keys page."""
    return _row(
        f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0">'
        f'<tr><td bgcolor="#ffffff" style="padding:20px 20px 8px;background-color:#ffffff;border:2px dashed {RUST};border-radius:14px">'
        + _h("Your email address is your way in", 20, 6)
        + _p("Type it in Hand-Down Drive, press Approve in the email we send you, and everything unlocks. Nothing to copy.", gap=10)
        + _p(f"Rather paste a key? {_a(keys_url, 'Show my key')}. {LINK_NOTE}", 14, SOFT) + "</td></tr></table>", pad="4px 36px 20px")


def _steps(steps):
    rows = ""
    for i, (title, body) in enumerate(steps):
        rows += (f'<tr><td width="52" valign="top" style="width:52px;padding:0 0 12px"><table role="presentation" cellpadding="0" '
                 f'cellspacing="0" border="0"><tr><td width="38" height="38" align="center" valign="middle" '
                 f'bgcolor="{(SUN, BLUSH, MINT)[i % 3]}" style="width:38px;height:38px;border-radius:19px;font-family:{SLAB};'
                 f'font-size:19px;font-weight:bold;color:{WALNUT}">{i + 1}</td></tr></table></td>'
                 f'<td valign="top" style="padding:6px 0 12px">{_p(f"<b>{title}</b>", 17, gap=4)}{body}</td></tr>')
    return f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0">{rows}</table>'


def _how_to(s, download):
    """The same steps as emails._how_to, with the names they'll see on screen."""
    windows = ('If Windows says &ldquo;Windows protected your PC&rdquo;, click <b>More info</b>, then <b>Run anyway</b>: '
               'it does that for new programs.')
    enter = ('Type this email address', _p(
        'Click <b>Ask to unlock</b>. We email you; press <b>Approve</b>, and you&rsquo;re in.', gap=8) + _p(
        'You can now bring in photos from your phone, name everyone, add stories and tags, fix dates and clean up.'))
    find = ('Find the Product key page', _p('Click <b>Manage</b>, open <b>More tools</b>, and choose <b>Product key</b>.'))
    if s.tiers.get("presale"):
        return _row(_h("You don&rsquo;t need the key yet") + _p(
            "This is a pre-order. Until the paid version comes out, everything in Hand-Down Drive is free. You can start today.")
            + _button(download, "Download Hand-Down Drive") + _h("When the paid version comes out", 20) + _steps([
                ("Update Hand-Down Drive", _p("Open it. When it offers the new version, click <b>Update and restart</b>.")), find, enter]))
    return _row(_h("Three steps, and you&rsquo;re in", gap=16) + _steps([
        ("Open Hand-Down Drive on your Windows computer",
         _p("Don&rsquo;t have it yet? It&rsquo;s a free download.", gap=10) + _button(download, "Download Hand-Down Drive")
         + _p(f"Put the file on your photo drive and double-click it. {windows}", 15, SOFT)), find, enter]))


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
        + _key_box(keys_url) + _how_to(s, download)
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
        '<div style="display:none;max-height:0;overflow:hidden;mso-hide:all">Three steps to start, and nothing to copy. Please keep this email.'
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
    more = ("You paid once: there is no account, no password and nothing more to pay. " if paid else "")
    return _row(_h(f"It works on {n} of your computers", 20, 6)
                + _p(f"{more}The key is checked on your own computer."), pad="0 36px 12px")


def family(s, invites, keys_url):
    """The keys to give away, for a plan that has them."""
    if not invites:
        return ""
    n = f"{invites} more key{'' if invites == 1 else 's'}"
    return (_picture(s, "sofa", "A drawn grandmother and two children looking at photos together", 200, SKY)
            + _row(_h("Share it with family") + _p(
                f"You can send <b>{n}</b> to family members. Open your keys page and type their email; each person gets a "
                "key of their own.") + _button(keys_url, "Send a key to family"), "#c6e8f2"))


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

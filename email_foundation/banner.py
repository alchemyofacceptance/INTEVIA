"""The shared rendering for INTEVIA's transactional mail."""
from html import escape
from pathlib import Path
from urllib.parse import urlsplit

from .contracts import base_url, privacy_notice_url

COMPANY_FOOT = (
    "Open INTEVIA Ltd. Registered in England and Wales, number 17384336. "
    "Registered office: 71-75 Shelton Street, Covent Garden, London WC2H 9JQ."
)
TREE_CID = "intevia-email-tree"
TREE_PATH = Path(__file__).with_name("assets") / "email-tree.png"
COPY_ADDRESS = "If the button does not open, copy this address into your browser:"
SANS = "font-family:Inter,Arial,sans-serif;"
SERIF = "font-family:'EB Garamond',Georgia,serif;"


def plain_body(body, *, last=None):
    if last:
        body += f"\n\n{last[0]}:\n{last[1]}"
    foot = COMPANY_FOOT
    notice = privacy_notice_url()
    if notice:
        foot += "\nPrivacy notice: " + notice
    return body + "\n\n" + foot


def _own_address(line, origin):
    if not line.startswith(origin + "/") or any(c.isspace() or ord(c) < 32 or c == "\\" for c in line):
        return False
    parsed, own = urlsplit(line), urlsplit(origin)
    return (parsed.scheme, parsed.netloc) == (own.scheme, own.netloc)


def _body_html(body, button):
    origin = base_url()
    parts, lines = [], []
    used_button = False

    def paragraph():
        if lines:
            parts.append('<p class="words" style="' + SANS +
                         'font-size:16px;line-height:1.55;color:#21152f;margin:0 0 14px;overflow-wrap:anywhere">' +
                         '<br>'.join(escape(line) for line in lines) + '</p>')
            lines.clear()

    for line in body.splitlines():
        if _own_address(line, origin):
            paragraph()
            label = button if button and not used_button else "Open in INTEVIA"
            used_button = True
            address = escape(line, quote=True)
            parts.append(
                '<table role="presentation" cellpadding="0" cellspacing="0" style="margin:6px 0 14px">'
                '<tr><td class="button" bgcolor="#4b0082" style="background:#4b0082;border-radius:8px">'
                f'<a href="{address}" style="{SANS}display:inline-block;padding:12px 22px;color:#fff;'
                f'font-weight:600;font-size:16px;text-decoration:none">{escape(label)}</a></td></tr></table>'
                f'<p class="muted" style="{SANS}font-size:13px;line-height:1.5;color:#665c70;margin:0 0 18px">'
                f'{COPY_ADDRESS}<br><a class="address" href="{address}" style="color:#4b0082;'
                f'word-break:break-all;overflow-wrap:anywhere">{address}</a></p>'
            )
        elif line:
            lines.append(line)
        else:
            paragraph()
    paragraph()
    return "".join(parts)


def html_body(subject, body, *, title=None, button=None, last=None):
    privacy = ""
    notice = privacy_notice_url()
    if notice:
        privacy = (f'<p style="{SANS}font-size:13px;line-height:1.5;margin:8px 0 0">'
                   f'<a class="address" href="{escape(notice)}" style="color:#4b0082">Privacy notice</a></p>')
    words = _body_html(body, button)
    if last:  # A quiet link of its own, never a second button.
        words += (f'<p class="words" style="{SANS}font-size:16px;line-height:1.55;margin:0 0 14px">'
                  f'<a class="address" href="{escape(last[1], quote=True)}" style="color:#4b0082">{escape(last[0])}</a></p>')
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="color-scheme" content="light dark"><meta name="supported-color-schemes" content="light dark">
<style>
@media (prefers-color-scheme:dark) {{
  .surround {{background:#05060d!important}}
  .letter {{background:#14121d!important;border-color:#2d2740!important}}
  .heading {{color:#3fc6c6!important}}
  .words {{color:#f3eefb!important}}
  .muted {{color:#b5abc4!important}}
  .foot {{border-color:#2d2740!important}}
  .address {{color:#b799ff!important}}
  .button {{background:#6a22d6!important}}
}}
@media (max-width:420px) {{
  .padding {{padding-left:16px!important;padding-right:16px!important}}
}}
</style></head>
<body class="surround" style="margin:0;background:#f8f6fb">
<table role="presentation" class="surround" width="100%" cellpadding="0" cellspacing="0" style="background:#f8f6fb;table-layout:fixed"><tr><td align="center" style="padding:20px 10px">
<!--[if mso]><table role="presentation" width="600" cellpadding="0" cellspacing="0"><tr><td><![endif]-->
<table role="presentation" class="letter" width="100%" cellpadding="0" cellspacing="0" style="width:100%;max-width:600px;table-layout:fixed;background:#ffffff;border:1px solid #ded5e8;border-radius:10px;overflow:hidden">
<tr><td class="padding" bgcolor="#1b0736" style="background:#1b0736;background-image:linear-gradient(100deg,#12041f,#3a0a78);padding:18px 24px;border-bottom:3px solid #1fa3a8">
<table role="presentation" cellpadding="0" cellspacing="0"><tr>
<td style="padding-right:14px"><img src="cid:{TREE_CID}" width="41" height="56" alt="" style="display:block;border:0"></td>
<td><div style="{SANS}font-size:22px;font-weight:700;letter-spacing:.06em;color:#ffffff">INTEVIA</div>
<div style="{SERIF}font-style:italic;font-size:17px;color:#7fe0dd;padding-top:2px">Decide together. Remember why.</div></td>
</tr></table></td></tr>
<tr><td class="padding" style="padding:26px 24px 10px;overflow-wrap:anywhere">
<h1 class="heading" style="{SERIF}font-size:27px;line-height:1.2;font-weight:500;color:#007a82;margin:0 0 14px;overflow-wrap:anywhere">{escape(title if title is not None else subject)}</h1>
{words}</td></tr>
<tr><td class="foot padding" style="padding:14px 24px 18px;border-top:1px solid #ded5e8">
<p class="muted" style="{SANS}font-size:13px;line-height:1.5;margin:0;color:#665c70">{escape(COMPANY_FOOT)}</p>{privacy}
</td></tr></table>
<!--[if mso]></td></tr></table><![endif]-->
</td></tr></table></body></html>"""

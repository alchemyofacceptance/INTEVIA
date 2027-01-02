import re
import sys
from hashlib import sha256
from html import escape
from uuid import UUID

from django.conf import settings
from django.core.exceptions import RequestAborted
from django.http import HttpResponse, UnreadablePostError

from core import models, support
from email_foundation.contracts import privacy_notice_url
from intevia.settings import valid_release


def report(request, error):
    match = getattr(request, "resolver_match", None)
    page = match.view_name if match else "before-resolution"
    org = match.kwargs.get("org") if match else None
    if isinstance(org, str):
        try:
            org = UUID(org)
        except ValueError:
            org = None
    owner = (models.LivingOrganism.objects.only("pk").filter(organism_id=org).first()
             if isinstance(org, UUID) else None)
    kind = type(error).__name__
    trace = error.__traceback__
    while trace and trace.tb_next:
        trace = trace.tb_next
    # Only code identifiers. Never send a filesystem prefix, request path, exception text or frame contents.
    module = trace.tb_frame.f_globals.get("__name__", "") if trace else ""
    source = module.replace(".", "/") + ".py" if re.fullmatch(r"[a-zA-Z_][.\w]*", module) else "unknown"
    line = trace.tb_lineno if trace else 0
    version = settings.INTEVIA_RELEASE
    if not valid_release(version):
        version = "unknown"
    facts = {"Page": page, "Error": kind, "File": source, "Line": line, "INTEVIA": version}
    identity = "\0".join((page, kind, source, str(line)))
    return support.fault("page-failure:" + sha256(identity.encode()).hexdigest(),
                         f"Page unavailable · {page}", f"{kind} in {source}, line {line}",
                         organisation=owner, facts=facts, group_minute=True)


def server_error(request):
    error = sys.exception()
    if isinstance(error, (RequestAborted, UnreadablePostError, BrokenPipeError, ConnectionResetError, ConnectionAbortedError)):
        return HttpResponse(status=500)
    try:
        told = bool(report(request, error))
    except Exception:
        told = False
    sending = request.method not in ("GET", "HEAD", "OPTIONS", "TRACE")
    return HttpResponse(page_html(told, sending), status=500, headers={"Cache-Control": "private, no-store"})


# No template loader, URL reversing, static storage, session, context processors or database.
def page_html(told, sending):
    notice = ("INTEVIA Support has been told. You don’t need to report this yourself." if told else
              'We couldn’t tell INTEVIA Support. You can email '
              '<a href="mailto:support@openintevia.org">support@openintevia.org</a>.')
    warning = ("<p class=check>We don’t know whether what you sent was saved. "
               "Please check before sending it again.</p>" if sending else "")
    address = privacy_notice_url()
    privacy = f'<p><a href="{escape(address)}" rel="noopener">Privacy notice</a></p>' if address else ""
    return _PAGE.replace("NOTICE", notice).replace("WARNING", warning).replace("PRIVACY", privacy)


_PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>This page couldn’t be shown · INTEVIA</title>
<style>
:root{color-scheme:light dark;--page:#f8f6fb;--surface:white;--text:#21152f;--line:#ded5e8;--brand:#7027e4;
--accent:#007a82;--soft:#eaf5f4;--heading:#21152f}
@media (prefers-color-scheme:dark){
:root{--page:#05060d;--surface:#0d0f1c;--text:#f5f7ff;--line:#24223a;--brand:#c9b2ff;
--accent:#2fc4cd;--soft:#0c2a2e;--heading:#c9b2ff}}
body{margin:0;background:var(--page);color:var(--text);font:1.075rem/1.55 system-ui,sans-serif}
header{background:var(--surface);border-bottom:1px solid var(--line);padding:.65rem 4%;display:flex;
align-items:center;gap:1rem;color:var(--accent);font-size:.92rem;font-weight:600}
strong{display:flex;align-items:center;gap:.55rem;letter-spacing:.08em;color:var(--brand);font-size:1.15rem}
img{height:2.75rem;width:auto}
main{max-width:34rem;margin:clamp(2rem,11vh,8rem) auto;padding:0 1.25rem;overflow-wrap:anywhere}
h1{color:var(--heading);font-size:clamp(1.65rem,5vw,2.15rem);line-height:1.2;letter-spacing:-.025em}
.check{border-left:.25rem solid var(--accent);background:var(--soft);padding:.85rem 1rem;border-radius:.25rem}
a{color:var(--accent);text-underline-offset:.18em}
.back{display:inline-block;margin-top:.65rem;border-radius:.7rem;padding:.72rem 1.25rem;
background:#7027e4;color:white;text-decoration:none;font-weight:650}
a:focus-visible{outline:3px solid var(--accent);outline-offset:4px}
@media(max-width:30rem){header{font-size:.8rem;gap:.6rem}strong{font-size:1rem}span{max-width:9em}}
</style></head><body>
<header><strong><picture><source media="(prefers-color-scheme:dark)" srcset="/static/core/brand/tree-dark-title.png">
<img alt="" src="/static/core/brand/tree.png"></picture>INTEVIA</strong><span>Decide together. Remember why.</span></header>
<main><h1>We couldn’t show this page</h1>WARNING<p>NOTICE</p>
<a class="back" href="/">Back to Home</a>PRIVACY</main></body></html>"""

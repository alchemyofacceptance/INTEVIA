"""Draft-free, authenticated permission checks. The browser owns the words.

Use the original GET admission and form decision, including command-specific
permissions. Never dispatch a path supplied unsigned by the client. A signed
locator is only an address, never an access grant.
"""
from contextlib import nullcontext
from copy import copy
from html import escape
from html.parser import HTMLParser
import json
import re
from urllib.parse import urlencode
from uuid import UUID

from django.core import signing
from django.db import connection, transaction
from django.http import QueryDict
from django.template.response import SimpleTemplateResponse
from django.urls import resolve, reverse
from django.utils.crypto import salted_hmac
from django.utils.deprecation import MiddlewareMixin

from src.intevia.services import _draft_snapshot

from .fly_warning import authenticated, member_key

READS = frozenset({
    "study_note_write", "study_note_edit", "library_document_edit", "library_document_add",
    "library_document_new_version", "education_task", "circle_page", "circle_birth", "discussion_start_form", "discussion_topic",
    "discussion_edit_form", "policy_suggestion", "alternative_policy_suggestion",
    "result_policy_suggestion", "bundle_policy", "bundle_edit", "organisation_apply",
})
POSTS = READS | {"discussion_start", "discussion_reply", "discussion_edit",
                 "discussion_clarity_conflict", "discussion_clarity_question", "circle_join"}
PARAMS = frozenset(("circle", "group", "course", "version", "session", "revision", "release",
                    "thread", "policy", "offer", "office", "category", "clarity", "target",
                    "question", "lesson", "reading", "item", "contact", "curriculum", "result",
                    "declarer", "person", "edit", "topic", "record", "part", "reference", "source", "unit", "document", "event", "project"))
SALT = "fly.editor.location.v1"
NONCE = "_intevia_draft_submission"


def scope(request, member):
    route = getattr(request, "resolver_match", None)
    if not route or getattr(request, "_scope_probe", False):
        return ""
    destination = {"discussion_start": "discussion_start_form", "discussion_reply": "discussion_topic",
                   "discussion_edit": "discussion_edit_form", "circle_join": "circle_page"}
    if route.url_name in destination:
        name = destination[route.url_name]
        where = [reverse(name, kwargs={k: v for k, v in route.kwargs.items() if k != "operation"}), ""]
        about = getattr(request, "_draft_document", None)
        if name == "discussion_start_form" and about:
            query = {about.get("kind", "DOCUMENT").lower(): about["key"]}
            if about["version"] is not None:
                query["version"] = about["version"]
            where[1] = urlencode(query)
        return signing.Signer(salt=SALT).sign_object([member, request.get_host(), name, where])
    if route.url_name not in READS:
        return ""
    if route.url_name == "organisation_apply":
        # Never index the shared Apply link or a session-bound selection token.
        from src.intevia.services import organism_application_reads as reads

        target = getattr(request, "_draft_application", None)
        if not target:
            return ""
        where = [str(target.organism_id), reads._decode_shared_link(route.kwargs["token"]) is None]
    else:
        query = []
        for name in sorted(PARAMS.intersection(request.GET)):
            values = request.GET.getlist(name)
            if len(values) != 1 or not re.fullmatch(r"[a-zA-Z0-9._-]{1,100}", values[0]):
                return ""
            query.append((name, values[0]))
        where = [request.path_info, urlencode(query)]
    return signing.Signer(salt=SALT).sign_object([member, request.get_host(), route.url_name, where])


def revision(value):
    return salted_hmac("fly.editor.revision", json.dumps(value, sort_keys=True, default=str),
                       algorithm="sha256").hexdigest()


class Editable(HTMLParser):
    """Extract only the currently offered POST fields. Never return their contents."""
    def __init__(self):
        super().__init__()
        self.forms = []
        self.current = self.text = None
        self.prefix = ""

    def handle_starttag(self, tag, attrs):
        attr = dict(attrs)
        if tag == "form":
            self.prefix = "clarity." if attr.get("id") == "clarity-input" else ""
            self.current = {} if attr.get("method", "").lower() == "post" else None
            return
        if self.current is None or not attr.get("name") or "disabled" in attr or "readonly" in attr:
            return
        name = self.prefix + attr["name"]
        if tag == "textarea":
            self.text = name
            self.current[name] = ""
        if tag == "input" and attr.get("type", "text").lower() in {"text", "url"}:
            self.current[name] = attr.get("value", "")

    def handle_data(self, data):
        if self.text and self.current is not None:
            self.current[self.text] += data

    def handle_endtag(self, tag):
        if tag == "textarea":
            self.text = None
        if tag == "form":
            if self.current:
                self.forms.append(self.current)
            self.current = self.text = None


def _application(member, where):
    from src.intevia.services import organism_application_reads as reads

    org, listed = where
    reader = reads.OrganismApplicationReader(authority=None, clock=None)
    reader._discovery_account(member.intevia_identity)
    rows = reader._discover(member.intevia_identity, None, UUID(org), listed, 1)
    reader._discovery_account(member.intevia_identity)
    if not rows:
        return None
    owner, _, current, question, maximum, state = rows[0]
    if str(owner) != org or not current or not question or not maximum or state != "READY":
        return None
    return {"reason": revision([org, current])}


def _read(request, member, name, where):
    if name == "organisation_apply":
        return _application(member, where)
    path, query = where
    match = resolve(path)
    if name not in READS or name != match.url_name:
        raise ValueError
    page = copy(request)
    page.path = page.path_info = path
    page.META = {"REQUEST_METHOD": "GET", "PATH_INFO": path, "QUERY_STRING": query,
                 "HTTP_HOST": request.get_host(), "HTTP_FLY_FORWARDED_PORT": "443",
                 "SERVER_NAME": request.get_host(), "SERVER_PORT": "443"}
    page.GET = QueryDict(query)
    page.COOKIES = {}
    page.__dict__.pop("headers", None)
    page.user, page.session = member.user, member.session
    page.intevia_identity = member.intevia_identity
    page.resolver_match = match
    page._scope_probe = True
    # Only dispatch the non-writing GET branch, never a normal locking read.
    # There is no request pipeline, wake, session save or outbound page.
    if not _draft_snapshot.active() or page.method != "GET":
        raise RuntimeError("Editor read outside its snapshot.")
    response = match.func(page, *match.args, **match.kwargs)
    if response.status_code in (403, 404):
        return None
    # Direct dispatch skips Django's template-response phase. Library add
    # and edit return deferred forms. Finish them inside this same read-only
    # snapshot, then validate the response returned by any render callback.
    if (response.status_code == 200 and isinstance(response, SimpleTemplateResponse)
            and not response.is_rendered):
        response = response.render()
    if response.status_code != 200 or response.streaming:
        raise ValueError
    return field_versions(page, response)


def field_versions(page, response):
    """Use the very same form fingerprint on the original GET and on revalidation."""
    parser = Editable()
    parser.feed(response.content.decode(response.charset))
    parser.close()
    result = {}
    for fields in parser.forms:
        fingerprint = revision([fields, getattr(page, "_draft_revision", None)])
        for field in fields:
            if field in result:
                raise ValueError
            result[field] = fingerprint
    target = getattr(page, "_draft_application", None)
    if target and "reason" in result:
        result["reason"] = revision([str(target.organism_id), target.question_version_uuid])
    return result


def attach_baseline(request, response):
    """Reuse the authorised GET. Emit opaque revisions only, never POST values."""
    marker = b'data-draft-baseline=""'
    if (request.method != "GET" or response.status_code != 200 or response.streaming
            or response.has_header("Content-Encoding") or not getattr(request, "_draft_locator", "")
            or marker not in response.content):
        return
    try:
        versions = field_versions(request, response)
        if not versions:
            return
        payload = escape(json.dumps(versions, separators=(",", ":")), quote=True)
        attr = ('data-draft-baseline="' + payload + '"').encode("ascii")
    except Exception:
        # A new or ambiguous form must still reach the member. Without its
        # original revision, a retained copy can only be offered for copying.
        return
    response.content = response.content.replace(marker, attr, 1)
    for header in ("ETag", "Content-Length", "Last-Modified"):
        response.headers.pop(header, None)


def permission(request, binding):
    identity = binding.intevia_identity
    member = member_key(identity)
    result = {"member": member}
    nonce = request.headers.get("X-Draft-Submission", "")
    if re.fullmatch("[a-f0-9]{32}", nonce):
        result["confirmed"] = request.get_signed_cookie(
            "__Host-iv-" + nonce, default="", salt="draft.saved", max_age=180) == member
    value = request.headers.get("X-Draft-Scope", "")
    if not value:
        return result
    subject, host, name, where = signing.Signer(salt=SALT).unsign_object(value)
    if subject != member or host != request.get_host():
        return dict(result, fields={})
    if identity.access_state != identity.AccessState.ACTIVE:
        return dict(result, fields={}, denied=True)
    # Fly is PostgreSQL. A view that ever attempts a write cannot give clearance.
    if connection.vendor != "postgresql" or connection.in_atomic_block or not connection.get_autocommit():
        raise RuntimeError("Cannot isolate draft check.")
    errors = []

    def observe(execute, sql, params, many, context):
        try:
            return execute(sql, params, many, context)
        except Exception:
            # Some product views deliberately collapse database trouble into a 404.
            errors.append(True)
            raise

    with transaction.atomic(), connection.execute_wrapper(observe):
        with connection.cursor() as cursor:
            cursor.execute("SET TRANSACTION READ ONLY")
        # Apply requires current (read committed) records. Other routes use
        # a single read-only snapshot in place of their command-time locks.
        mode = nullcontext() if name == "organisation_apply" else _draft_snapshot.editor_read()
        with mode:
            # Re-bind inside the read. This also gives the synthetic GET its
            # own transient session object, never saved by session middleware.
            current = authenticated(request)
            if (current is None or current.user.pk != binding.user.pk or
                    current.intevia_identity.identity_id != identity.identity_id or
                    current.intevia_identity.access_epoch != identity.access_epoch or
                    current.intevia_identity.access_state != identity.AccessState.ACTIVE):
                raise RuntimeError("Editor sign-in changed.")
            fields = _read(request, current, name, where)
        if errors or connection.needs_rollback:
            raise RuntimeError("Form access could not be confirmed.")
    # Distinguish definitive refusal from an unreadable or changed field layout.
    if fields is None:
        return dict(result, fields={}, denied=True)
    return dict(result, fields=fields)


class Submission(MiddlewareMixin):
    """Take an optional random correlation nonce out after CSRF, before command validation."""
    def process_view(self, request, view_func, view_args, view_kwargs):
        if (request.method == "POST" and getattr(request, "intevia_identity", None)
                and request.resolver_match.url_name in POSTS and NONCE in request.POST):
            values = request.POST.getlist(NONCE)
            if len(values) == 1 and re.fullmatch("[0-9a-f]{32}", values[0]):
                request._draft_nonce = values[0]
                data = request.POST.copy()
                del data[NONCE]
                data._mutable = False
                request.POST = data

    def process_response(self, request, response):
        nonce = getattr(request, "_draft_nonce", None)
        if (nonce and getattr(response, "_draft_saved", False)
                and response.status_code in (200, 302, 303) and not connection.in_atomic_block):
            response.set_signed_cookie("__Host-iv-" + nonce, member_key(request.intevia_identity),
                                       salt="draft.saved", secure=True, httponly=True, samesite="Strict",
                                       path="/", max_age=180)
        return response

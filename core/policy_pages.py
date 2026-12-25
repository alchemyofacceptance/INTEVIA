"""Read legacy Policy bookmarks and record declarations on admitted private receipts."""

from unicodedata import normalize
from hashlib import sha256
from uuid import UUID

from django.contrib.auth.decorators import login_required
from django.db import DatabaseError, transaction
from django.http import HttpResponseRedirect
from django.shortcuts import render
from django.urls import Resolver404, resolve, reverse
from django.views import View

from core.cache import personal_response
from core.discussion_forms import _envelope, reader_help, issue_form
from core.law_pages import _unavailable, law_text_parts, policy_display_parts, split_policy_heading
from core.ui_views import is_prefetch
from src.intevia.services import discussion, library_laws, library_policy, policy_work


# The page returns this only on a private denial before a write or after
# rollback. Ordinary responses, including uncertain saves, pass through.
_PRIVATE_UNCHANGED = object()


class _FormPage(View):
    def get(self, request, page, *args):
        outcome = page(request, *args, submitted=False)
        if outcome is _PRIVATE_UNCHANGED:
            return _unavailable(request)
        return outcome

    def post(self, request, page, *args):
        outcome = page(request, *args, submitted=True)
        if outcome is _PRIVATE_UNCHANGED:
            return _unavailable(request, refused_submission=True)
        return outcome


_form_page = _FormPage.as_view()


class FormInput(ValueError):
    """The reader can correct this entry on the open form."""


class Unconfirmed(Exception):
    """A write was attempted. Its exact receipt is the next place to check."""


def _record(destination, writer, **values):
    """Dispatch one confirmed command and redirect the browser to its natural address."""
    try:
        writer(**values)
    except DatabaseError as exc:
        raise Unconfirmed(destination) from exc
    response = HttpResponseRedirect(destination)
    response.status_code = 303
    return response


def _one(values, name):
    """Read exactly one browser value. Missing and ambiguous inputs have no effect."""
    items = values.getlist(name)
    return items[0] if len(items) == 1 else ""


def _post_review(request, operation, org, target, number):
    """Verify this session, user, operation, organisation and exact addressed version."""
    return _envelope(request, _one(request.POST, "review"), operation, org, target, number)


def _refuse(request, reason, back, *, declaration=False):
    """Use the shared five-part refusal card with an actual way back."""
    effect = "This request recorded no declaration." if declaration else "This request recorded no new version."
    facts = {
        "stale": (409, "The draft could not be saved.", "The Policy has a newer version than the one you reviewed.",
                  effect, "Review the Policy"),
        "authority": (403, "The draft could not be saved.", "Your role no longer allows you to revise this Policy.",
                      effect, "Back to Policy"),
        "conflict": (409, "The draft could not be saved.", "This form already recorded a different draft.",
                     effect, "Review the Policy"),
        "unknown": (503, "Your change could not be confirmed.", "The cause is unknown.",
                    "Your declaration may already be recorded." if declaration else "A new version may already be recorded.",
                    "Check the draft before trying again."),
        "read": (503, "The page could not be shown.", "The record could not be read just now.",
                 "This request saved nothing.", "Try opening the page again."),
        "csrf": (403, "The form could not be submitted.", "The form’s security check did not pass.",
                 effect, "Reopen the form."),
        "method": (405, "This request could not be used.", "This page accepts a visit or a submitted form.",
                   "This request saved nothing.", "Reopen the page."),
        "preview": (400, "The form could not be submitted.", "A preview cannot submit this form.",
                    effect, "Reopen the form."),
    }
    status, title, why, result, action = facts[reason]
    return render(request, "core/action_refusal.html", dict(
        title=title, why=why, effect=result, action=action if back else "Your organisations in INTEVIA",
        next_url=back or reverse("f0-organisation"),
        help_text=reader_help(request, None if reason in ("method", "csrf", "preview", "unknown", "read", "authority") else "Policy")), status=status)


def csrf_refusal(request):
    """Provide the Policy form's way back when middleware refuses its security check."""
    return _refuse(request, "csrf", request.path, declaration=request.resolver_match.url_name == "policy_draft_receipt")


def _speculative(request):
    """Keep prefetch and prerender POSTs read-only."""
    return is_prefetch(request) or any("prerender" in request.headers.get(key, "").lower()
                                       for key in ("Purpose", "Sec-Purpose"))


def _draft_fields(content, data=None):
    """Edit the wording of the released clauses, keeping their locators off the keyboard."""
    parts = [(key, value) for key, value in law_text_parts(content) if key != "payment-result"]
    fields = []
    for index, (key, value) in enumerate(parts or [(None, "")]):
        name = f"text_{index}"
        fields.append(dict(key=key, name=name, value=_one(data, name) if data is not None else value,
                           required=bool(value.strip()) or key is None))
    return fields


def _draft_content(fields, result, heading_line):
    """Serialize one server-chosen payment locator and preserve the reviewed clause identities."""
    lines = []
    for field in fields:
        value = field["value"].replace("\r\n", "\n").replace("\r", "\n")
        has_locator = any(key for key, _ in law_text_parts(normalize("NFC", value.strip())))
        if (field["required"] and not value.strip()) or has_locator or "\x00" in value:
            raise FormInput("Enter the Policy text in the labelled fields, without clause markers.")
        lines.append(f"[#{field['key']}] {value}" if field["key"] else value)
    if heading_line and not heading_line.endswith(("\r", "\n")):
        heading_line += "\n"
    return heading_line + "\n".join([*lines, f"[#payment-result] {result['post_uuid']}"])


def _author_keys(authors):
    """Return stable public identities for the complete reviewed roster."""
    return [str(row["identity_id"]) for row in authors]


def _legacy_receipt(request, org, binding, number, law, access):
    """Read an exact earlier save using only its signed payment and its existing private receipt."""
    try:
        token = _post_review(request, "revise_policy", org, binding, number)
    except discussion.DiscussionRefused:
        return None
    saved = token.get("confirmation", {})
    if (_one(request.POST, "action") != "save" or saved.get("predecessor") != law["version"]
            or saved.get("reference") != law["library_reference"]):
        return None
    roster = sorted(set(access["author_ids"]) | {access["reader"]})
    authors = policy_work.contributor_rows(roster, access["author_ids"], access["reader"])
    if saved.get("authors") != _author_keys(authors):
        return None
    try:
        match = resolve(saved.get("payment") or "/")
        if match.url_name != "discussion_result" or match.kwargs["org"] != org:
            return None
        coords = match.kwargs
        payment = policy_work.payment_citation(request.user, org, coords["circle"], coords["thread"], coords["result"])
        heading, body = split_policy_heading(law["content"])
        content = _draft_content(_draft_fields(body, request.POST), payment, heading)
        digest = sha256(content.strip().encode("utf-8")).hexdigest()
        if not policy_work.legacy_save_matches(UUID(token["request"]), law, access["reader"], roster, digest):
            return None
        receipt = policy_work.draft_receipt(request.user, org, law["library_reference"], number + 1)
    except (FormInput, Resolver404, discussion.DiscussionUnavailable, library_laws.LawReadUnavailable):
        return None
    if receipt["own"] and receipt["content_sha256"] == digest:
        return reverse("policy_draft_receipt", args=(org, law["library_reference"], number + 1))
    return None


def _revise(request, org, binding, number, *, submitted):
    """Keep old bookmarks and authenticated receipts while retiring the page's write."""
    from core.policy_suggestions import entry_url
    from src.intevia.services import policy_proposals

    page = library_laws.our_law_version_page(credential=request.user, organism_uuid=org,
                                             binding=binding, version_number=number)
    law, status = page["law"], page["status"]
    access = policy_work.revision_access(request.user, org, law, status)
    if not access:
        return _PRIVATE_UNCHANGED
    if submitted and not _speculative(request):
        existing = _legacy_receipt(request, org, binding, number, law, access)
        if existing:
            response = HttpResponseRedirect(existing)
            response.status_code = 303
            return response
    try:
        policy_proposals.destination(request.user, org)
    except discussion.DiscussionUnavailable:
        return _PRIVATE_UNCHANGED
    current = page["current_version"] or {"binding": binding, "version_number": number}
    back = reverse("organisation_law_version", args=(org, current["binding"], current["version_number"]))
    if submitted:
        return render(request, "core/action_refusal.html", dict(
            title="This revision form has been retired.", why="A Policy change now starts as a Board Suggestion.",
            effect="This request recorded no new version.", action="Back to Policy", next_url=back,
            help_text=reader_help(request, "Policy")), status=409)
    target = entry_url(request.user, org, law=law) if status == "In force now" else None
    return HttpResponseRedirect(target or back)


def _receipt(request, org, reference, version_number, *, submitted):
    """Bind the drafter’s affirmative response to the same bytes and complete roster they saw."""
    work = policy_work.draft_receipt(request.user, org, reference, version_number)
    target = dict(content_sha256=work["content_sha256"], authors=_author_keys(work["authors"]))
    back = (reverse("organisation_law_version", args=(org, work["binding"], work["version_number"]))
            if work["binding"] is not None else None)
    context = dict(work=work, back=back, catalogue_domains=True)
    if submitted:
        if not work["own"]:
            return _unavailable(request, refused_submission=True)
        token = _post_review(request, "declare_policy", org, reference, version_number)
        reviewed = token["confirmation"]
        if reviewed != target:
            return _unavailable(request, refused_submission=True)
        if _speculative(request):
            return _refuse(request, "preview", request.path, declaration=True)
        if _one(request.POST, "affirm") == "yes":
            return _record(request.path, library_policy.declare_authorship, credential=request.user, version_id=work["id"],
                content_sha256=reviewed["content_sha256"], authors=[UUID(value) for value in reviewed["authors"]],
                affirm=True)
        if not work["claim"]:
            context["help_text"] = reader_help(request, "Policy")
            context["error"] = "Confirm your authorship before submitting your declaration."
    if work["own"] and not work["claim"]:
        context["review"] = issue_form(request, "declare_policy", org, reference, thread=version_number,
                                       confirmation=target)
    context["parts"] = policy_display_parts(request.user, org, work["content"])
    context["title"] = library_laws.recorded_titles([(reference, version_number)]).get((reference, version_number), "")
    if not context.get("error"):
        context["library_org"] = org
    return render(request, "core/policy_receipt.html", context, status=400 if context.get("error") else 200)


def _page(request, handler, org, target, number):
    """Finish the transaction before reporting a write, distinguishing a failed read from an uncertain save."""
    if request.method not in ("GET", "HEAD", "POST"):
        response = _refuse(request, "method", request.path)
        response["Allow"] = "GET, HEAD, POST"
        return response
    return _form_page(request, _policy_action, handler, org, target, number)


def _policy_action(request, handler, org, target, number, *, submitted):
    response = None
    declaring = handler is _receipt
    try:
        with transaction.atomic():
            response = handler(request, org, target, number, submitted=submitted)
        return response
    except (library_laws.LawReadUnavailable, discussion.DiscussionRefused):
        return _PRIVATE_UNCHANGED
    except library_policy.PolicyRefused as exc:
        reason = {"LIB_STALE_HEAD": "stale", "LIB_AUTHORITY_SOURCE_REQUIRED": "authority",
                  "LIB_REQUEST_CONFLICT": "conflict"}.get(exc.code)
        if declaring or not reason:
            return _PRIVATE_UNCHANGED
        return _refuse(request, reason, reverse("organisation_law_version", args=(org, target, number)))
    except Unconfirmed as exc:
        return _refuse(request, "unknown", exc.args[0], declaration=declaring)
    except DatabaseError:
        if declaring and response is not None and response.status_code == 303:
            # The service returned before the outer transaction could confirm its commit.
            return _refuse(request, "unknown", response["Location"], declaration=declaring)
        return _refuse(request, "read", request.path, declaration=declaring)


@personal_response
@login_required(login_url="login")
def revise(request, org, binding, version_number):
    """Resolve an old bookmark or existing signed receipt without issuing a draft command."""
    return _page(request, _revise, org, binding, version_number)


@personal_response
@login_required(login_url="login")
def receipt(request, org, reference, version_number):
    """Read the private draft or record the drafter's explicit, exact-version declaration."""
    return _page(request, _receipt, org, reference, version_number)

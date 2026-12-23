"""Member law pages. Exact-version release precedes every display of law text."""

import json
import re
from decimal import Decimal, InvalidOperation

from core.office_journey import office_return
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.shortcuts import render
from django.views.decorators.http import require_safe

from core.cache import personal_response
from src.intevia.services import library_laws, member_navigation, policy_work
from src.intevia.services.office_record import adoption_disclosure
from src.intevia.services.policy_provenance import board_publication

# Match the two line-start locator forms in 0067, public.l_clauses.
_LOCATOR = r"[A-Za-z0-9]+(?:[.-][A-Za-z0-9]+)*"
_MARKER = re.compile(rf"^[ \t]*(?:\[#({_LOCATOR})\]|§({_LOCATOR})(?=\s|$))[ \t]?", re.MULTILINE)


def _distinct_fields(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError
    return obj


def _version_words(source, parts):
    # Only inspect words already released through the clause reader. A heading or
    # a second provision prevents a complete-document interpretation.
    source = source.replace("\r\n", "\n").replace("\r", "\n")
    visible = [text.replace("\r\n", "\n").replace("\r", "\n")
               for key, text in parts if key != "payment-result"]
    decoder = json.JSONDecoder(parse_int=str, parse_float=str)
    starts = ((text, match.start(1)) for text in visible
              for match in re.finditer(r"(?m)^[ \t\ufeff]*([\[{])", text))
    machine_start = re.compile(r'\{\s*"|\[\s*(?:[\[{"0-9-]|true\b|false\b|null\b)')
    prose_marker = re.compile(
        r'\[[ \t]*(?:[0-9]+[A-Za-z]?|-|(?:true|false|null)(?:[ \t]+[A-Za-z]+)+)[ \t]*\][ \t]+(?=[^\W_])'
    )
    for text, start in starts:
        try:
            _, end = decoder.raw_decode(text, start)
        except (RecursionError, OverflowError):
            return False
        except ValueError:
            if prose_marker.match(text, start):
                continue
            if machine_start.match(text, start):
                return False
            continue
        # A numbered paragraph or checkbox can itself be a valid JSON prefix.
        # Keep a standalone array, but do not treat a prose marker as a provision.
        if (re.fullmatch(r"\[[ \t]*(?:[0-9]+[ \t]*)?\]", text[start:end])
                and text.strip() != text[start:end]):
            continue
        break
    else:
        return None
    if len(parts) != 1 or parts[0][0] is not None or visible[0] != source:
        return False
    try:
        document = json.loads(source, object_pairs_hook=_distinct_fields, parse_int=Decimal, parse_float=Decimal)
        if not isinstance(document, dict) or document.keys() != {"board_makeup"}:
            return False
        limits = document["board_makeup"]
        if not isinstance(limits, dict) or not limits or limits.keys() - {"minimum", "maximum"}:
            return False
        for n in limits.values():
            if (not isinstance(n, Decimal) or not n.is_finite() or n < 1
                    or n.adjusted() > 1000 or n != n.to_integral_value()):
                return False
        low, high = limits.get("minimum"), limits.get("maximum")
        if low and high and low > high:
            return False
        count = int(high or low)
        trustees = "trustee" if count == 1 else "trustees"
        if low == high:
            return f"This version sets the Board size at {count} {trustees}."
        if low and high:
            return f"This version sets a minimum of {int(low)} and a maximum of {count} {trustees} for the Board."
        bound = "minimum" if low else "maximum"
        return f"This version sets a {bound} of {count} {trustees} for the Board."
    except (ValueError, InvalidOperation, OverflowError, RecursionError):
        return False


def law_text_parts(content):
    """Split presentation labels from adopted text, preserving lines and unmarked prose."""
    body = content.replace("\r\n", "\n").replace("\r", "\n")
    # A BOM is ignored for recognition only, just as on the first line of l_clauses.
    offset = 1 if body.startswith("\ufeff") else 0
    matches = list(_MARKER.finditer(body[offset:]))
    if not matches:
        return [(None, content)] if body[offset:].strip() else []
    parts = []
    prefix = body[:offset + matches[0].start()].removesuffix("\n")
    if prefix[offset:].strip():
        parts.append((None, prefix))
    for index, match in enumerate(matches):
        last = index + 1 == len(matches)
        end = len(body) if last else offset + matches[index + 1].start() - 1
        parts.append((match.group(1) or match.group(2), body[offset + match.end():end]))
    return parts


def law_display_parts(credential, org, content):
    """Prepare both law cards; render the payment clause only through its own reader grant."""
    parts = []
    for locator, words in law_text_parts(content):
        if locator == "payment-result":
            payment = policy_work.cited_payment(credential, org, words)
            parts.append((locator, payment))
        else:
            parts.append((locator, words))
    return parts


def split_policy_heading(content, title=None):
    """Separate the exact opening title line from the wording a reader may edit or see."""
    heading, body = library_laws.law_heading(content)
    if heading is None or (title is not None and heading != title):
        return "", content
    return content[:len(content) - len(body)], body


def policy_display_parts(credential, org, content, title=None):
    """Render the Policy body with the same clause and payment grants as the law page."""
    _, body = split_policy_heading(content, title)
    return law_display_parts(credential, org, body)


def _unavailable(request, *, refused_submission=False):
    return render(request, "core/organisation_unavailable.html",
                  {"refused_submission": refused_submission}, status=404)


@personal_response
@login_required(login_url="login")
@require_safe
def law_list(request, org):
    """Show released laws in the law engine's class order."""
    scope = dict(credential=request.user, organism_uuid=org)
    try:
        with transaction.atomic():
            release = library_laws.our_laws(**scope)
            rows = library_laws.law_display_rows(org, release["laws"])
            # The same test the law's own page uses to say "Inherited from INTEVIA".
            foreign = {law["binding"] for law in release["laws"] if law.get("issuer", org) != org}
            groups = library_laws.law_class_groups([row for row in rows if row["binding"] not in foreign])
            # One list in the register's own rank order, for the one card that holds them.
            inherited = [row for group in library_laws.law_class_groups(
                [row for row in rows if row["binding"] in foreign]) for row in group["rows"]]
            owner = member_navigation.member_organisation_name(**scope)
    except (library_laws.LawReadUnavailable, member_navigation.NavigationUnavailable):
        return _unavailable(request)
    return render(request, "core/organisation_laws.html", {
        "organisation": owner, "library_org": org, "groups": groups, "catalogue_domains": True,
        "inherited": inherited,
    })


@personal_response
@login_required(login_url="login")
@require_safe
def law_version(request, org, binding, version_number):
    """Show the one adoption this address names, with the same private refusal as the home."""
    scope = dict(credential=request.user, organism_uuid=org)
    try:
        with transaction.atomic():
            page = library_laws.our_law_version_page(
                **scope, binding=binding, version_number=version_number)
            owner = member_navigation.member_organisation_name(**scope)
            row = page["law"]
            access = policy_work.revision_access(request.user, org, row, page["status"])
            mark = page["display"]
            heading, remaining = library_laws.law_heading(row["content"])
            content = remaining if heading == mark["title"] else row["content"]
            parts = law_display_parts(request.user, row["issuer"], content)
            adoption = adoption_disclosure(request.user, org, row, board_name_allowed=True,
                                           end_at=page["end_at"], include_people=True)
            publication = board_publication(request.user, org, row)
            applies_from = page.get("applies_from")
    except (library_laws.LawReadUnavailable, member_navigation.NavigationUnavailable):
        return _unavailable(request)
    from core.policy_suggestions import law_entry_state
    entry = law_entry_state(request.user, org, row, access) if access and page["status"] == "In force now" else {}
    class_label = mark["display_class"] or mark["class_name"]
    named = mark["title"] != class_label or (heading == class_label and heading != mark["reference"])
    page_title = f'{class_label}: {mark["title"]}' if named else class_label
    version_words = _version_words(row["content"], parts)
    return render(request, "core/organisation_law_version.html", {
        **entry, "library_org": org, "office_return": office_return(request, org),
        "organisation": owner, "catalogue_domains": True, "mark": mark, "earlier": page["earlier"],
        "title": page_title, "version": row["version_number"],
        "is_current": page["status"] == "In force now", "status": page["status"],
        "current_version": page["current_version"], "adoption": adoption, "publication": publication,
        "parts": parts, "version_words": version_words,
        "applies_from": applies_from, "applied_until": page["end_at"],
    })

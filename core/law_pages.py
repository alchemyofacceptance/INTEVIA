"""Member law pages. Exact-version release precedes every display of law text."""

import json
import re
from decimal import Decimal, InvalidOperation

from core.office_journey import office_return
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.http import require_safe

from core.cache import personal_response
from core.paging import page_list
from src.intevia.services import first_laws, library_laws, library_policy, member_navigation, policy_work
from src.intevia.services.office_record import adoption_disclosure, law_ending_result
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
        if (not isinstance(document, dict) or "board_makeup" not in document
                or document.keys() - {"title", "date", "board_makeup"}):
            return False
        dated = library_laws.document_day(document) if "date" in document else None
        if ("title" in document and library_laws.governing_document(source) is None) or (
                "date" in document and dated is None):
            return False
        opening = f"This document is dated {dated}.\n" if dated else ""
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
            return opening + f"This version sets the Board size at {count} {trustees}."
        if low and high:
            return opening + f"This version sets a minimum of {int(low)} and a maximum of {count} {trustees} for the Board."
        bound = "minimum" if low else "maximum"
        return opening + f"This version sets a {bound} of {count} {trustees} for the Board."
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
def law_proposed(request, org, reference):
    try:
        owner = member_navigation.member_organisation_name(credential=request.user, organism_uuid=org)
        rows = first_laws.proposed(org, reference)
    except member_navigation.NavigationUnavailable:
        rows = []
    if not rows:
        return _unavailable(request)
    from core import outside_meeting, policy_add
    row = rows[0]
    words = row["content"].split("\n", 1)[1].strip() if "\n" in row["content"] else ""
    again = first_laws.can_put_again(row) and policy_add.may_put_again(request.user, org, row)
    from src.intevia.services import voting_policy
    drafted = again and row["law_class"] == "POLICY" and voting_policy.wrote(org, row["content"])
    return render(request, "core/law_proposed.html", {
        "organisation": owner, "home": reverse("organisation_home", args=(org,)),
        "laws": reverse("organisation_laws", args=(org,)), "law": row, "particulars": first_laws.line(row["id"]),
        "question_notice": outside_meeting.question_notice(row["vote"]["thread"]) if row["vote"] else "",
        "paragraphs": [part.strip() for part in words.split("\n\n") if part.strip()],
        "vote_url": reverse("discussion_topic", args=(org, row["vote"]["circle"], row["vote"]["thread"])) + "#vote"
        if row["vote"] else None,
        # The button stands only where its press can work (direction 213): the Board is open and this person may ask.
        "meeting_only": outside_meeting.only_words() if outside_meeting.meeting_only(org) else "",
        "can_again": again and not drafted, "draft_url": reverse("voting_policy", args=[org]) if drafted else None})


def _add_policy(credential, org):
    from core import policy_add
    place = policy_add.standing(credential, org)
    if place is None or (place["open"] and policy_add.asking_place(credential, org) is None):
        return None
    if place["open"]:
        from core import outside_meeting
        if outside_meeting.meeting_only(org):
            return None
        return {"why": policy_add.OPEN, "label": "Write a Policy"}
    return {"why": policy_add.NOT_OPEN if place["board"] else policy_add.NO_BOARD, "label": "Add a Policy you already have"}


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
            rows = library_laws.register_rows(org, release["laws"], rows)
            # The same test the law's own page uses to say "Inherited from INTEVIA".
            foreign = {law["binding"] for law in release["laws"] if law.get("issuer", org) != org}
            from core.founding import constitution_words
            # A constitution read from its file is listed once, by its own words (direction 112, answer 1).
            once = constitution_words.shown_once(org, [law["binding"] for law in release["laws"]])
            groups = library_laws.law_class_groups(
                [row for row in rows if row["binding"] not in foreign and str(row["binding"]) not in once])
            # One list in the register's own rank order, for the one card that holds them.
            inherited = [row for group in library_laws.law_class_groups(
                [row for row in rows if row["binding"] in foreign]) for row in group["rows"]]
            owner = member_navigation.member_organisation_name(**scope)
            from core import law_find
            found = law_find.find(request.user, org, law_find.asked(request.GET), release=release, once=once)
    except (library_laws.LawReadUnavailable, member_navigation.NavigationUnavailable):
        return _unavailable(request)
    paging = page_list(found["found"] or [], request.GET, page_key="found_page", size_key="found_show", anchor="found",
                       label="laws found")
    return render(request, "core/organisation_laws.html", {
        "find": found, "found": {**paging, "back": "Previous", "on": "Next"}, "laws": reverse("organisation_laws", args=(org,)),
        "organisation": owner, "library_org": org, "groups": groups, "catalogue_domains": True,
        "add_policy": _add_policy(request.user, org), "proposed": first_laws.proposed(org),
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
            # INTEVIA's Board minimum is one provision for the Board rule with its words beside it. A person
            # reads the words; the provision stays exactly as adopted, in the same text. Any other law is shown whole.
            content = library_laws.words_for_reading(row) or content
            parts = law_display_parts(request.user, row["issuer"], content)
            adoption = adoption_disclosure(request.user, org, row, board_name_allowed=True,
                                           end_at=page["end_at"], include_people=True)
            publication = board_publication(request.user, org, row)
            ending_result = law_ending_result(request.user, org, row, page["end_at"])
            applies_from = page.get("applies_from")
            from core import record_check
            checks = record_check.law_links(request.user, org, [(binding, version_number), *(
                (law["binding"], law["version_number"]) for law in page["earlier"])])
    except (library_laws.LawReadUnavailable, member_navigation.NavigationUnavailable):
        return _unavailable(request)
    from core.policy_suggestions import law_entry_state
    from core import voting_policy_pages
    drafted = voting_policy_pages.instead(request, org, row["library_reference"]) if access and page["status"] == "In force now" else None
    entry = {"drafted": drafted} if drafted else law_entry_state(request.user, org, row, access) if access and page["status"] == "In force now" else {}
    class_label = mark["display_class"] or mark["class_name"]
    named = mark["title"] != class_label or (heading == class_label and heading != mark["reference"])
    page_title = f'{class_label}: {mark["title"]}' if named else class_label
    version_words = _version_words(row["content"], parts)
    from core import board_confirmation
    from core.founding import constitution_words
    from core import service_project_review
    review = service_project_review.law_page(org, binding, request.intevia_identity)
    from core.objective_pages import from_law
    return render(request, "core/organisation_law_version.html", {
        "objectives": from_law(request, org, binding, row.get("version")),
        # The Organisation Coordinator is offered the clause on officers as the start of the election rule.
        "lineage": constitution_words.lineage(org, binding, rule_start=(
            constitution_words.election_rule_start(org) if _add_policy(request.user, org) else None)),
        "recorded_as_own": row.get("version") and library_policy.recorded_as_own(row["version"], owner["full_name"]),
        "copy_needs": constitution_words.for_founder(request, org, binding),
        # Where the Board's own review has reached its vote, that vote is what the page reports.
        "review": review,
        "confirmation": None if review and review["replaces"] else board_confirmation.status(
            org, binding, lambda: board_confirmation.may_ask(request.user, org)),
        "wrong_here": board_confirmation.wrong_here(org, binding, entry.get("suggest_url")),
        "corrected": board_confirmation.corrected(org, binding),
        **entry, "library_org": org, "office_return": office_return(request, org),
        # A reference that INTEVIA made for a constitution's words is no name anybody gave, so nobody is shown it.
        "named_by": "" if mark.get("words") or mark.get("recorded") or mark["reference"].startswith("constitution-words-") else mark["reference"],
        "organisation": owner, "catalogue_domains": True, "mark": mark, "check_url": checks.get(binding),
        "earlier": [dict(law, check_url=checks.get(law["binding"])) for law in page["earlier"]],
        "as_of": page.get("evaluated_at"),
        "title": page_title, "version": row["version_number"],
        "is_current": page["status"] == "In force now", "status": page["status"],
        "current_version": page["current_version"], "adoption": adoption, "publication": publication, "ending_result": ending_result,
        "parts": parts, "version_words": version_words,
        "version_lines": version_words.split("\n") if version_words else [],
        "applies_from": applies_from, "applied_until": page["end_at"],
        "particulars": first_laws.line_for_binding(binding),
        "flag_url": _flag_offer(request, org, binding, row["version_number"]) if page["status"] == "In force now" else None,
    })


def _flag_offer(request, org, binding, version_number):
    """Give back the address at which this reader can flag this version of the law, or None where they may not
    or it could not be told."""
    from core import law_flag_pages
    return law_flag_pages.offer(getattr(request, "intevia_identity", None), org, binding, version_number)

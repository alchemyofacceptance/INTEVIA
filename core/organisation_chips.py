"""The chips: which organisation a page belongs to, and the way to the others. One place for every page (direction 258)."""
import logging

from django.db import DatabaseError, InterfaceError, transaction
from django.urls import reverse

from src.intevia.services import member_navigation as navigation

log = logging.getLogger(__name__)
# Said under the chips, and on the Education entry, when one of the person's organisations could not be read.
UNREAD = "We could not show all your organisations just now. Try again in a moment."

# The pages of an organisation's laws that the bar does not mark, though they stand under Library with the others.
_LAWS = {"organisation_laws", "organisation_law_version", "constitution_document", "election_rule", "election_rules", "policy_add",
         "board_confirmation_ask", "law_proposed", "law_propose_again", "policy_revise", "policy_draft_receipt"}
_LIBRARY = {"organisation_library", "library_document", "library_document_version", "library_document_add", "library_document_edit",
            "library_document_new_version", "library_document_review", "library_document_hand_over"}
# The two tabs beside an organisation's first page. Whoever has a chip may open both there, in every state of membership that
# gives a chip (own_organisations and _admitted_scope name the same four).
_TABS = {"organisation_people", "organisation_circles"}
# These pages know their organisation by their address alone. A page that says "unavailable" is never among them: it
# looks the same to every reader. The chips show only where the address names an organisation of the reader's own.
_BY_ADDRESS = {"core/" + name + ".html" for name in (
    "action_refusal", "application_confirm", "application_link_replace", "application_message", "application_queue",
    "application_reason", "application_settings", "bundle_edit", "circle_birth", "circle_join_failure", "office_application",
    "organisation_people_failed", "policy_receipt", "policy_suggestion", "vote_result_problem", "founding/birth", "founding/continue",
    "founding/germinate", "founding/constitution_approve", "founding/constitution_change", "founding/constitution_clause",
    "founding/constitution_list", "founding/constitution_upload")}
# A person's own pages, which name an organisation and stand under You or before it.
_PERSONAL = {"my_membership", "f0-you", "my_application", "withdraw_application", "organisation_apply", "organisation_directory", "my_applications"}


def domain(route, *, events=False, discussion=False):
    """The domain that a page is in, by its route. None for the organisation's own pages, a Circle, the Board and the settings."""
    if events or discussion:
        return "events" if events else "discussion"
    if route.startswith(("circle_event", "organisation_event")):
        return "events"
    if route in _LAWS | _LIBRARY:
        return "library"
    return next((name for name in ("education", "service") if route.startswith(name + "_")), None)


def place(route, *, events=False, discussion=False):
    """What another organisation's chip keeps: the domain, or the tab People or Circles. The bar marks the domain alone."""
    return domain(route, events=events, discussion=discussion) or (route if route in _TABS else None)


def present(context, request, route, memberships, *, events=False):
    """The organisation that this page belongs to, where it is one of the reader's own. Otherwise None."""
    if route in _PERSONAL:
        return None
    named = context.get("library_org")
    if named is None and isinstance(context.get("organisation"), dict):
        named = context["organisation"].get("organism_uuid")
    if named is None and events:
        # No event records its organisation. The address carries the one that the person came from.
        named = getattr(request, "GET", {}).get("org") or (memberships[0] if len(memberships) == 1 else None)
    if named is None and getattr(context, "template_name", None) in _BY_ADDRESS and request.resolver_match:
        named = request.resolver_match.kwargs.get("org")
    address = request.resolver_match.kwargs.get("org") if request.resolver_match else None
    if address is not None and str(address) != str(named):
        return None
    return next((org for org in memberships if str(org) == str(named)), None)


def events_address(org):
    return reverse("event-list") + (f"?org={org}" if org else "")


def _way(row, into, boards):
    """Where a chip leads: the same domain or tab where this person can open it there, or the organisation's first page."""
    org = row["organism_uuid"]
    if into == "library":
        return reverse("organisation_library", args=[org])
    if into == "service":
        return reverse("service_org", args=[org])
    if into == "events":
        return events_address(org)
    if into == "education" and row["active"]:
        return reverse("education_org", args=[org])
    if into == "discussion":
        return reverse("discussion_index", args=[org])
    if into in _TABS:
        return reverse(into, args=[org])
    return reverse("organisation_home", args=[org])


def _names(identity, memberships):
    """These organisations in the order they were founded, and whether one could not be read. No lock is taken. All are
    read at once; only when that fails, each by itself, so that one that cannot be read hides no other."""
    if not memberships:
        return [], False
    try:
        with transaction.atomic():
            return navigation.own_organisations(identity=identity, organisms=memberships), False
    except (DatabaseError, InterfaceError) as exc:
        # Driver errors can contain private parameters.
        log.error("The chips could not be read together. %s", type(exc).__name__)
    found, failed = [], False
    for org in memberships:
        try:
            with transaction.atomic():
                found += navigation.own_organisations(identity=identity, organisms=[org])
        except (DatabaseError, InterfaceError) as exc:
            log.error("One of this person's organisations could not be read. %s", type(exc).__name__)
            failed = True
    return sorted(found, key=lambda row: row["owner_id"]), failed


def read(identity, memberships, *, chosen=None, into=None, boards=(), route=None):
    """One chip for each of these organisations of this person's own, and whether one could not be read. The chosen one is marked, and leads to its first page.
    A route, where one is given, is where every chip leads: the choosers and You."""
    rows, failed = _names(identity, memberships)
    return [{**row, "current": row["organism_uuid"] == chosen,
             "url": reverse(route, args=[row["organism_uuid"]]) if route else
             _way(row, None if row["organism_uuid"] == chosen else into, boards)} for row in rows], failed

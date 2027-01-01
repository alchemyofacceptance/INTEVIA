"""Small reusable renderers for F0's component kit."""
import re

from django import template
from django.db import DatabaseError, transaction
from django.urls import reverse
from django.utils.html import escape, format_html
from core import glossary, organisation_chips
from src.intevia.services import discussion, discussion_posts
from src.intevia.services.clock import database_now
from src.intevia.services.organism_membership_service import OrganismMembershipReader
from core.office_journey import office_destination, office_onward, office_origin
from core.paging import page_list
from core.ui import DOMAINS, initials, topic_type_label

register = template.Library()

register.filter("initials", initials)
register.filter("topic_type_label", topic_type_label)


_GLOSSARY_SEEN = object()


# A person's own requests to Support sit under You (unit 22).
SUPPORT_ROUTES = ("support_requests", "support_ask", "support_request", "support_removal", "privacy_office")


@register.simple_tag(takes_context=True)
def care_reply_needs_intro(context):
    return "CARE" not in context.render_context.dicts[1].get(_GLOSSARY_SEEN, ())


@register.simple_tag
def waiting_card():
    # The class of a card that waits for somebody's answer. One word, in this one place: teal, the notice's own
    # colour (rulings YU1 and YY2, 25 December 2026: teal is INTEVIA speaking, green is a success).
    return "notice"


@register.simple_tag
def pop_out_icon():
    return format_html(
        '<svg class="pop-out-icon" viewBox="0 0 24 24" aria-hidden="true" focusable="false">'
        '<path d="{}"/></svg>',
        "M10 5H4v15h15v-6M14 3h7v7M21 3 11 13",
    )


class GlossaryTermNode(template.Node):
    def __init__(self, entry):
        self.entry = entry

    def render(self, context):
        entry = self.entry
        # The first render frame sits above builtins and survives include ... only.
        page = context.render_context.dicts[1]
        seen = page.setdefault(_GLOSSARY_SEEN, set())
        if entry.term in seen:
            return escape(entry.term)
        seen.add(entry.term)
        return format_html(
            '<span class="glossary-use">'
            '<a class="glossary-link" href="{}#{}" target="_blank" rel="noopener" '
            'aria-label="{} — {}. Opens the INTEVIA Glossary in a new tab.">'
            '{}{}</a>'
            '<span class="glossary-tip" aria-hidden="true" hidden>{}</span></span>',
            reverse("glossary"), entry.anchor, entry.term, entry.expansion,
            entry.term, pop_out_icon(), entry.expansion,
        )


@register.tag
def glossary_term(parser, token):
    parts = token.split_contents()
    if len(parts) == 2:
        for entry in glossary.ENTRIES:
            if parts[1] in (f'"{entry.term}"', f"'{entry.term}'"):
                return GlossaryTermNode(entry)
    raise template.TemplateSyntaxError("glossary_term needs one quoted Glossary term.")


class PlainGlossaryNode(template.Node):
    def __init__(self, nodelist):
        self.nodelist = nodelist

    def render(self, context):
        page = context.render_context.dicts[1]
        visible = page.setdefault(_GLOSSARY_SEEN, set())
        page[_GLOSSARY_SEEN] = {entry.term for entry in glossary.ENTRIES}
        try:
            return self.nodelist.render(context)
        finally:
            page[_GLOSSARY_SEEN] = visible


@register.tag
def glossary_plain(parser, token):
    body = parser.parse(("endglossary_plain",))
    parser.delete_first_token()
    return PlainGlossaryNode(body)


@register.filter
def terms_text(text, top=2):
    """Words that a person agrees to, with their headings, and not one word changed (core/terms_text.py)."""
    from core import terms_text as terms
    return terms.shown(text, top)


@register.filter
def quote_excerpt(text):
    """Return a folded preview only for quotes longer than 180 characters."""
    limit = 180
    if len(text) <= limit:
        return ""
    prefix = text[:limit]
    if not prefix[-1].isspace() and not text[limit].isspace():
        # Keep an unbroken first token recognisable when it exceeds the limit.
        words = prefix.rsplit(None, 1)
        if len(words) == 2:
            prefix = words[0]
    return re.sub(r"[\s,.:;]+$", "", prefix) + "…"


@register.filter
def circle_kind_label(kind):
    return "General Circle" if kind == "GENERIC" else f"{kind.title()} Circle"


def _frame_memberships(request, identity):
    if not getattr(identity, "pk", None):
        return []
    try:
        with transaction.atomic():
            if getattr(getattr(request, "resolver_match", None), "url_name", None) == "shell":
                from core.home_memberships import candidate_organisations
                return list(candidate_organisations(request, identity))
            return [row.organism_id for row in OrganismMembershipReader().list_own_memberships(identity)]
    except DatabaseError:
        return []


def _boards(request, memberships):
    """The Board discussions that this person can read, in every organisation at once."""
    if not memberships:
        return []
    try:
        return discussion_posts.visible_boards(credential=request.user, governance_only=True)
    except (discussion.DiscussionUnavailable, DatabaseError):
        return []


def _discussion_url(request, memberships, rows, *, library_org=None):
    coords = request.resolver_match.kwargs if request.resolver_match else {}
    org, circle = library_org or coords.get("org"), coords.get("circle")
    member_orgs = {str(member_org) for member_org in memberships}
    if not circle and org is None and len(memberships) == 1:
        return reverse("discussion_index", args=[memberships[0]])
    destinations = [row for row in rows if str(row["organism_uuid"]) in member_orgs
                    and (org is None or str(row["organism_uuid"]) == str(org))
                    and (circle is None or str(row["circle_uuid"]) == str(circle))]
    if len(destinations) == 1:
        row = destinations[0]
        return reverse("board_discussion", args=(row["organism_uuid"], row["circle_uuid"]))
    if destinations:
        return reverse("f0-organisation")
    return None


def _library_url(request, memberships, admitted_org):
    # Only an admitted page supplies library_org. The route alone cannot select a Library.
    if admitted_org is None or not request.resolver_match:
        return None
    if request.resolver_match.url_name in {"library_document", "library_document_version"}:
        return reverse("organisation_library", args=[admitted_org])
    # ILC and adoption routes carry canonical strings, the other routes UUIDs.
    if str(request.resolver_match.kwargs.get("org")) != str(admitted_org):
        return None
    if request.resolver_match.url_name != "organisation_library" and admitted_org not in memberships:
        return None
    return reverse("organisation_library", args=[admitted_org])


_SENTENCE_END = __import__("re").compile(r"(?<=[.!?])[\"”’')]?\s+(?=[A-Z0-9“\"‘'(])")
_NOT_AN_END = ("St.", "Dr.", "Mr.", "Mrs.", "Ms.", "No.", "e.g.", "i.e.", "etc.", "vs.", "Ltd.", "Co.")


@register.filter
def sentences(value):
    """A refusal's words, one sentence to a paragraph (ruling EM1): what was not done, why, what to do next.

    A list is taken as it is. Text is parted after a full stop, question mark or exclamation mark that is followed
    by a space and a capital or a figure. A title ("Dr."), an initial ("J.") and a numbered clause ("12.") do not
    end a sentence, so a person's or an organisation's name is never broken.
    """
    if isinstance(value, (list, tuple)):
        return [str(line) for line in value if str(line).strip()]
    text, parts, start = str(value or "").strip(), [], 0
    for found in _SENTENCE_END.finditer(text):
        before = text[start:found.start()].split()
        last = before[-1] if before else ""
        if last in _NOT_AN_END or (len(last) == 2 and last[0].isupper() and last[1] == ".") or last[:-1].isdigit():
            continue
        parts.append(text[start:found.start()].strip())
        start = found.end()
    parts.append(text[start:].strip())
    return [part for part in parts if part]


@register.filter
def paragraphs(value):
    """A message sent as several lines is one card with a paragraph for each line, not a card for each (ruling EM1)."""
    return [line.strip() for line in str(value or "").split("\n") if line.strip()]
_CHIP = object()


@register.simple_tag(takes_context=True)
def below_the_chip(context, ancestors):
    """The path to a page, from below the organisation that the chip above it already names and leads to."""
    frames = context.render_context.dicts
    home, name = frames[1].get(_CHIP, (None, None)) if len(frames) > 1 else (None, None)
    ancestors = list(ancestors or ())
    for place, (label, url) in enumerate(ancestors):
        if home and (url == home or not url and label == name):
            return ancestors[place + 1:]
    return ancestors


# The pages that refuse a read of an organisation or an office. They must look the same to every reader.
REFUSED_PAGES = {"core/organisation_unavailable.html", "core/office_unavailable.html"}


@register.simple_tag(takes_context=True)
def ui_frame(context):
    """Give back what the frame of every page needs: the tabs, the domains and which of each is marked, the
    colour mode and the initials. It gives nobody access: each page checks for itself. Memberships that the
    database cannot give are read as none."""
    request = context["request"]
    signed_in = request.user.is_authenticated
    identity = getattr(request, "intevia_identity", None) if signed_in else None
    colour_mode = getattr(identity, "colour_mode", "device")
    restricted = getattr(identity, "access_state", "") == "restricted"
    name = (getattr(identity, "display_name", "") or request.user.get_full_name()) if signed_in else ""
    you_url = reverse("restricted") + "#you" if restricted else reverse("f0-you")
    current = request.resolver_match.url_name if request.resolver_match else ""
    active = {
        "shell": "home", "founding-four-paths": "home", "f0-explore": "explore", "f0-history": "history",
        "f0-you": "you", "glossary": "you", "login": "you", "restricted": "you",
        "f0-organisation": "organisation", "office_page": "organisation", "board_meeting_rules": "organisation",
        "organisation_directory": "organisation", "my_applications": "organisation",
        "organisation_apply": "organisation",
        "application_link": "organisation",
        "application_settings": "organisation",
        "decline_application": "organisation",
        "accept_application": "organisation",
        "claim_application": "organisation",
        "office_application": "organisation",
        "application_queue": "organisation",
        "withdraw_application": "organisation",
        "my_application": "organisation",
        "office_adoption_act": "organisation", "ilc_office_entry": "organisation", "ilc_record_check": "organisation", "law_record_check": "organisation", "organisation_home": "organisation", "organisation_leave": "organisation",
        "organisation_recovery": "organisation",
        "organisation_people": "organisation", "organisation_circles": "organisation", "organisation_setting_up": "organisation", "organisation_member": "organisation", "my_membership": "you",
        "organisation_settings": "organisation", "organisation_assistance_change": "organisation",
        "library_document_edit": "organisation", "library_document_new_version": "organisation", "library_document_review": "organisation", "library_document_add": "organisation", "organisation_library": "organisation", "organisation_laws": "organisation", "organisation_law_version": "organisation",
        "policy_revise": "organisation", "policy_draft_receipt": "organisation",
        "circle_page": "organisation", "circle_birth": "organisation", "library_entry": "organisation",
        "service_org": "organisation", "service_circle": "organisation", "service_project": "organisation", "service_activity": "organisation", "service_new": "organisation", "service_new_where": "organisation", "service_work_start": "organisation", "service_work_add": "organisation", "service_work_answer": "organisation", "service_project_correct": "organisation", "service_project_remove": "organisation",
        "support_team": "organisation", "support_team_request": "organisation",
    }.get(current, "")
    # Personal Library pages sit under You and show the bottom bar (HG capture AA of 13 Dec 2026).
    personal_library = current in {"my_reading_list", "reading_list_add", "reading_status",
                                   "reading_list_remove", "reading_list_unavailable",
                                   "my_study_notes", "document_study_notes", "study_note", "study_note_write",
                                   "study_note_edit", "study_note_remove", "notes_source_missing", "note_missing"}
    # Every page whose address is under You stands under You, and has the bar at the foot.
    under_you = bool(request.resolver_match and (request.resolver_match.route or "").lstrip("^").startswith("you/"))
    if under_you:
        active = "you"
    document_route = current in {"library_document", "library_document_version", "library_unavailable"}
    if document_route:
        active = "organisation"
    restricted_page = current == "restricted"
    refused_page = getattr(context, "template_name", None) in REFUSED_PAGES
    memberships = [] if restricted or context.get("hide_membership_navigation") else _frame_memberships(request, identity)
    tabs = [
        {"id":"home", "label":"Home", "icon":"home", "url":reverse("shell")},
        {"id":"explore", "label":"Explore", "icon":"explore", "url":reverse("f0-explore")},
        {"id":"organisation", "label":"Organisations" if len(memberships) > 1 else "Organisation", "icon":"organisation", "url":reverse("f0-organisation")},
        {"id":"history", "label":"History", "icon":"history", "url":reverse("f0-history")},
        {"id":"you", "label":"You" if signed_in else "Sign in", "icon":"you", "url":you_url if signed_in else reverse("login")},
    ]
    scope = "you" if current in {"f0-you", "glossary", "my_membership", *SUPPORT_ROUTES} or under_you else "organisation"
    in_discussion = current.startswith("discussion_") or current in {
        "board_discussion", "bundle_split", "bundle_edit", "bundle_policy", "independent_action",
        "restart_payment", "alternative_policy_suggestion", "withdraw_policy_suggestion",
        "result_policy_suggestion", "policy_suggestion",
    }
    event_history = current in {"registration-history", "attendance-history", "registration-detail", "attendance-detail"}
    in_events = event_history or current.startswith("event-")
    if event_history:
        active = "history"
    elif in_events or in_discussion:
        active = "organisation"
    show_domains = document_route or under_you or current == "library_entry" or in_discussion or in_events or current in {
        "application_link",
        "application_settings",
        "decline_application",
        "accept_application",
        "claim_application",
        "office_application",
        "application_queue",
        "withdraw_application",
        "my_application",
        "f0-explore", "organisation_directory", "my_applications", "organisation_apply",
        "organisation_people", "organisation_circles", "organisation_setting_up", "organisation_member", "my_membership",
        "f0-organisation", "f0-you", "glossary", *SUPPORT_ROUTES, "office_page", "ilc_office_entry", "ilc_record_check", "law_record_check", "office_adoption_act", "organisation_home",
        "library_document_edit", "library_document_new_version", "library_document_review", "library_document_add", "organisation_library", "organisation_settings", "organisation_assistance_change", "circle_page", "f0-domain",
        "service_org", "service_circle", "service_project", "service_activity", "service_new", "service_new_where", "service_work_start", "service_work_add", "service_work_answer", "service_project_correct", "service_project_remove", "support_team", "support_team_request",
    } or (current == "circle_birth" and context.get("library_org") is not None) or context.get("catalogue_domains", False)
    if current == "f0-domain":
        scope = request.resolver_match.kwargs.get("scope", "organisation")
        active = "you" if scope == "you" else "organisation"
    event_page = in_events and not event_history
    mine = [] if refused_page else memberships
    chosen = organisation_chips.present(context, request, current, mine, events=event_page)
    library_org = chosen if event_page else context.get("library_org")
    explicit_events = event_page and bool(getattr(request, "GET", {}).get("org"))
    domain_org = chosen if (signed_in and not restricted and not refused_page and
                            scope == "organisation" and (not event_page or explicit_events)) else None
    if domain_org:
        show_domains = True
        active = "organisation"
    boards, discussion_url = [], None
    if show_domains and scope == "organisation" and not restricted:
        if domain_org:
            discussion_url = reverse("discussion_index", args=[domain_org])
        else:
            boards = _boards(request, memberships)
            discussion_url = _discussion_url(request, memberships, boards, library_org=library_org if document_route or event_page else None)
    chips, unread = organisation_chips.read(
        identity, mine if chosen or event_page else [], chosen=chosen, boards=boards,
        into=organisation_chips.place(current, events=event_page, discussion=in_discussion))
    marked = next((chip for chip in chips if chip["current"]), None)
    if marked:
        context.render_context.dicts[1][_CHIP] = (marked["url"], marked["short_label"])
    # An event does not record its organisation, so for somebody in several the address says which one they came from.
    events_org = domain_org or (chosen if len(memberships) > 1 else None)
    in_library = document_route or current in {"library_document_edit", "library_document_new_version", "library_document_review", "library_document_add", "organisation_library", "organisation_laws", "organisation_law_version"}
    domains=[]
    scoped_addresses = {}
    if domain_org:
        scoped_addresses = {
            "library": reverse("organisation_library", args=[domain_org]),
            "education": reverse("education_org", args=[domain_org]),
            "events": organisation_chips.events_address(domain_org),
            "service": reverse("service_org", args=[domain_org]),
            "discussion": reverse("discussion_index", args=[domain_org]),
        }
    into = organisation_chips.domain(current, events=event_page, discussion=in_discussion)
    for slug,label in DOMAINS.items():
        if scoped_addresses:
            domains.append(dict(slug=slug, label=label, enabled=True, current=slug == into, url=scoped_addresses[slug]))
            continue
        if slug == "education" and signed_in and not restricted:
            org = library_org if scope == "organisation" else None
            domains.append(dict(slug=slug, label=label, enabled=True,
                                current=current.startswith("education_") if current else False,
                                url=reverse("education_org", args=[org]) if org else reverse("education_home")))
            continue
        if slug == "service" and signed_in and not restricted and scope == "organisation" and not refused_page:
            # Service opens the Service Projects of the organisation the page is in, or of a member's one organisation.
            # A refused page shows the placeholder to everybody, as the Library does: the link would otherwise say
            # which organisation the reader belongs to (U2B-09).
            org = library_org or (memberships[0] if len(memberships) == 1 else None)
            if org is not None and org in memberships:
                domains.append({"slug": slug, "label": label, "enabled": True,
                                "current": bool(current) and current.startswith("service_"),
                                "url": reverse("service_org", args=[org])})
                continue
        if slug == "library" and (personal_library or current == "library_entry") and signed_in and not restricted:
            # The member's Library, or "Choose a Library" for a member of several organisations (capture X).
            # Unlike f0-you, whose Library stays a placeholder, personal Library pages open it (capture AA).
            domains.append({"slug": slug, "label": label, "enabled": True, "current": current == "library_entry",
                            "url": reverse("library_entry")})
            continue
        if slug == "library" and scope == "organisation":
            library_url = _library_url(request, memberships, context.get("library_org")) if show_domains else None
            domains.append({"slug": slug, "label": label, "enabled": bool(library_url),
                            "current": in_library, "url": library_url or reverse("f0-domain", args=[scope, slug])})
            continue
        if slug == "discussion" and scope == "organisation":
            domains.append({"slug": slug, "label": label, "enabled": bool(discussion_url),
                            "current": in_discussion, "url": discussion_url})
            continue
        enabled=slug=="events" and scope=="organisation"
        domains.append({"slug":slug,"label":label,"enabled":enabled,"current":(enabled and in_events) or (current == "glossary" and slug == "library"),
                        "url":organisation_chips.events_address(events_org) if enabled else reverse("f0-domain",args=[scope,slug])})
    return {"colour_mode":colour_mode,"tabs":tabs,"active":active,"initials":initials(name),"you_url":you_url,
            "restricted_page":restricted_page,"show_domains":show_domains and not restricted_page,"domains":domains,
            "chips":chips,"chips_unread":organisation_chips.UNREAD if unread else "","organisation_word":"Organisations" if len(memberships) > 1 else "Organisation",
            "events_query":f"?org={events_org}" if event_page and events_org else ""}

@register.simple_tag
def field_control(field):
    """Keep Django's bound widget, escaping and password non-redisplay policy."""
    described=[]
    if field.help_text: described.append(field.auto_id+"_help")
    if field.errors: described.append(field.auto_id+"_errors")
    attrs={}
    if described: attrs["aria-describedby"]=" ".join(described)
    if field.errors: attrs["aria-invalid"]="true"
    return field.as_widget(attrs=attrs)


_PROVISION_LABELS = {
    "OFFICE_BASIS": "Establishes this office",
    "APPOINTING_AUTHORITY": "Appointing authority",
    "ALTERNATIVE_ROUTE": "Alternative route",
    "NOMINATION_ROUTE": "Nomination route",
    "PARTICIPATION_REQUIRED": "Required participation",
    "EX_OFFICIO_SEAT": "Seat held by virtue of office",
}


@register.inclusion_tag("core/components/office_provisions.html")
def office_provisions(record, request=None):
    """Place released text beside its unique current source in this office payload."""
    provisions = record.get("provisions", ())
    setting = record.get("care", {})
    observation = setting.get("observation") if setting.get("enabled") else None
    source = None
    if observation:
        matches = [
            row for row in provisions
            if row["relationship"] == "OFFICE_BASIS" and row["status"] in ("cited_and_in_force", "in_force_now")
            and row.get("locator") and row["locator"] == observation["source_locator"]
            and row["version"] == observation["source_version"]
        ]
        if len(matches) == 1:
            source = matches[0]

    groups = {}
    for index, provision in enumerate(provisions):
        tier = (provision.get("tier") or "").strip()
        law_class = provision.get("class_name")
        family = provision.get("film_family") if law_class == "POLICY" else None
        # Unclassified or unlabelled rows keep their own slot.
        key = law_class if tier and law_class else index
        group = groups.setdefault(key, {"tier": tier, "family": family, "rows": []})
        # A tier heading can name a family only when it applies to every row.
        if group["family"] != family:
            group["family"] = None
        group["rows"].append({
            "provision": provision,
            "label": _PROVISION_LABELS[provision["relationship"]],
            "title": provision.get("film_title"),
            "observation": observation if provision is source else None,
        })
    for group in groups.values():
        # Keep each relationship's slots in tier order. Partition its peers stably.
        positions = {}
        rows = group["rows"]
        for index, row in enumerate(rows):
            positions.setdefault(row["provision"]["relationship"], []).append(index)
        for slots in positions.values():
            ordered = sorted((rows[index] for index in slots),
                             key=lambda row: row["provision"]["status"] == "cited_at_definition")
            for index, row in zip(slots, ordered):
                rows[index] = row
    office = record["office"]
    return {"office": office, "groups": groups.values(), "as_of": record.get("evaluated_at"),
            "office_return": office_origin(request, office.get("requested_definition"), "office-provisions")}


@register.filter
def short_label_in_notice(text):
    # Only the two quoted short-label slots and the admitted help suffix use this filter.
    prefix = "If you need help, contact a Circle Coordinator for "
    if text.startswith(prefix) and text.endswith("."):
        return format_html('{}<span class="short-label">{}</span>.', prefix, text[len(prefix):-1])
    before, start, rest = text.partition("‘")
    label, end, after = rest.partition("’")
    if start and end:
        return format_html('{}‘<span class="short-label">{}</span>’{}', before, label, after)
    return text


@register.simple_tag
def site_release():
    # The release number, the source code's address and the privacy notice's, for the footer of every page (rulings IL2, HN1; C1-2679).
    from django.conf import settings
    from email_foundation.contracts import privacy_notice_url
    return {"number": "test site" if settings.INTEVIA_TEST_SITE else settings.INTEVIA_RELEASE, "source": settings.INTEVIA_SOURCE_URL, "privacy": privacy_notice_url(),
            "about": settings.INTEVIA_ABOUT_URL, "copyright": settings.INTEVIA_COPYRIGHT}


@register.simple_tag(takes_context=True)
def closing_time(context):
    # The closing banner in the reader's own time (direction 778). Where their zone cannot be read, UTC: the banner is
    # never lost for want of a clock.
    from datetime import datetime, timezone
    from django.conf import settings
    from core import event_hours
    from django.db import connection, transaction
    person = getattr(context.get("request"), "intevia_identity", None)
    zone = "UTC"
    try:
        if person and connection.in_atomic_block:
            # Its own savepoint (direction 787): a zone question that fails cannot spoil the rest of the page.
            with transaction.atomic():
                zone = event_hours.own_zone(person)
        elif person:
            zone = event_hours.own_zone(person)
    except Exception:
        zone = "UTC"
    words = ""
    if context.get("warning_time"):
        moment, now = (datetime.fromtimestamp(float(context[name]), timezone.utc) for name in ("warning_target", "warning_now"))
        words = event_hours.clock_words(moment, zone, now)
    return {"zone": zone, "words": words, "stage": settings.INTEVIA_STAGE_LABEL}


@register.simple_tag
def terms_page():
    # The address of the terms in force, or nothing where there are none (direction 778). This one link never stops a
    # page: where the terms cannot be read, for whatever reason, the page is shown without it.
    from core.accounts.join import _terms
    try:
        return reverse("terms") if _terms() else ""
    except Exception:
        return ""


@register.simple_tag
def path_rows(*said, as_of=None):
    # Rows for core/components/path.html, from words and moments given in turn (ruling XD3: any list of dates
    # is the path here). The newest is at the top and the oldest at the bottom; two at the same moment keep the
    # order given. A moment that is missing gives no row; one still to come is marked ahead.
    # as_of is the moment the page was read, where the page has it. Otherwise the INTEVIA Clock is read.
    now = as_of or database_now()
    rows = [{"at": at, "strong": words, "ahead": at > now} for words, at in zip(said[::2], said[1::2]) if at]
    return sorted(rows, key=lambda row: row["at"], reverse=True)


@register.inclusion_tag("core/components/record_breadcrumb.html")
def record_breadcrumb(current, organisation, organisation_url=None, circle=None, circle_url=None):
    # ``current`` names the page for whoever reads the template. It is not shown: the page's heading says it (capture AQC).
    ancestors = [(label, url) for label, url in ((organisation, organisation_url), (circle, circle_url)) if label]
    parent, parent_url = ancestors[-1] if ancestors else (None, None)
    return {"ancestors": ancestors, "parent": parent, "parent_url": parent_url}


def _page_versions(record):
    """Index Policy versions in this office record only.

    Existing families stay the base; gaps can be filled later.
    A truthy reference fills only a truthy unmapped binding.
    The first mapping wins. Successors can change binding.

    Only provisions put a version into shown.
    No falsey binding, and no version of None, enters shown.
    Shown stores that binding and version, not the family key.
    History and decisions raise the maximum only.
    They do not enter shown.
    The binding and version are address positions 1 and 2.

    Return (highest, shown, family). Each key in highest
    is a truthy family reference or the binding itself.
    Its value is the maximum observed version. Missing
    collection keys default to empty. The record stays
    unchanged and no external data is fetched.
    """
    family = dict(record.get("law_families") or {})
    for provision in record.get("provisions", ()):
        if provision.get("binding") and provision.get("library_reference"):
            family.setdefault(provision["binding"], provision["library_reference"])
    highest, shown = {}, set()

    def seen(binding, version):
        """Update the enclosing Policy maximum in place.

        Group by family reference or, if falsey, binding.
        Seed a new key with version. Keep the greater
        value thereafter. Return None.
        """
        policy = family.get(binding) or binding
        highest[policy] = max(highest.get(policy, version), version)

    for provision in record.get("provisions", ()):
        binding, version = provision.get("binding"), provision.get("version")
        if binding and version is not None:
            seen(binding, version)
            shown.add((binding, version))
    for row in (*record.get("history", ()), *record.get("decisions", ())):
        address = row.get("law_address")
        if address:
            seen(address[1], address[2])
    return highest, shown, family


def _version_link_wanted(address, highest, shown, family):
    """Decide whether to offer this row's version link.

    Return False for a falsey address. Use address[1] as
    the binding and its truthy family value, or the
    binding itself, as the key in highest.

    Withhold only if the version at address[2] is 1, the
    recorded maximum for that key is 1 (default 1),
    and shown contains this exact (binding, version).
    Otherwise return True, including for an unshown
    first version or one with a later family version.

    Leave the row's address intact for link construction.
    HG capture I, 2 Dec 2026, narrows capture H point 1.
    """
    if not address:
        return False
    policy = family.get(address[1]) or address[1]
    only_version = address[2] == 1 and highest.get(policy, 1) == 1
    return not (only_version and (address[1], address[2]) in shown)


@register.simple_tag
def office_version_link(record, address):
    """Return whether to offer the addressed version link.

    This template tag indexes the record first, even
    for a falsey address. It returns a Boolean
    and builds neither a URL nor markup.
    """
    return _version_link_wanted(address, *_page_versions(record))


@register.inclusion_tag("core/components/office_timeline.html")
def office_timeline(record, query=None, request=None):
    """Render the delivered history in order, joining only this reader's returned facts."""
    versions = {(p["adoption_record"], p["binding"]): p["version"]
                for p in record.get("provisions", ()) if p.get("adoption_record") and p.get("binding")}
    decisions = {(d["result_uuid"], d["result_link"]): d
                 for d in record.get("decisions", ()) if d.get("result_uuid") and d.get("result_link")}
    titles = {t["thread_link"]: t["title"] for t in record.get("topics", ()) if t.get("thread_link")}
    enabled = record.get("care", {}).get("enabled", False)
    page_versions = _page_versions(record)
    rows = []
    for entry in record.get("history", ()):
        kind = entry.get("kind")
        key = (entry.get("ilc_link"), entry.get("source_link"))
        address = entry.get("result_address")
        law = entry.get("law_address")
        attribution = entry.get("attribution")
        # Where the sentence names the version its law link serves: (words before, the version's words, words after).
        named = None
        if kind == "law_adoption":
            version = law[2] if law else versions.get(key)
            sentence = (f"Version {version} of the office provision came into force." if version is not None
                        else "The office provision came into force.")
            if law:
                named = ("", f"Version {version} of the office provision", " came into force.")
        elif kind == "decision":
            decision = decisions.get(key, {})
            address = decision.get("result_address")
            law = decision.get("law_address")
            attribution = decision.get("attribution")
            if decision.get("purpose") == "standing_adoption" and decision.get("adopted_version") is not None:
                sentence = (f'The Board voted to adopt version {decision["adopted_version"]} of the Policy.' if law else
                            f'The Board voted to adopt version {decision["adopted_version"]} of the Policy in force.')
                if law and law[2] == decision["adopted_version"]:
                    named = ("The Board voted to adopt ", f"version {law[2]} of the Policy", ".")
            elif decision.get("purpose") == "one_payment":
                sentence = f'The Board approved the one payment {decision["label"]}.'
            else:
                sentence = "The Board carried the vote."
        elif kind == "publication":
            subject = entry["subject"]
            sentence = f'{subject} published version {entry["version"]} of the Policy.'
            if law and law[2] == entry["version"]:
                named = (f"{subject} published ", f"version {law[2]} of the Policy", ".")
        elif kind == "topic":
            sentence = titles.get(entry.get("source_link"), "A Topic about this office was started.")
        elif kind == "setting_change":
            sentence = "The organisation turned CARE (AI assistance) on." if entry["enabled"] else "The organisation turned CARE (AI assistance) off."
        elif kind == "care_observation" and (enabled or entry.get("summary_only")):
            sentence = entry["words"] if enabled else "CARE recorded an observation here. You can read it in the ILC while assistance is off."
        else:
            continue
        row = {"at": entry["at"], "action": entry["label"], "sentence": sentence,
               "law_address": law, "attribution": attribution}
        if _version_link_wanted(law, *page_versions):
            if named:
                row["sentence_link"] = dict(zip(("before", "words", "after"), named))
            else:
                row["version_beneath"] = True
        if kind == "setting_change":
            row["setting_change"] = True
        row["ilc_address"] = entry.get("ilc_address")
        row["ilc_check"] = entry.get("ilc_check")
        if kind == "care_observation":
            row["care"] = True
            if enabled:
                row.update(locator=entry["source_locator"], version=entry["source_version"])
        if address:
            row["result_address"] = address
        rows.append(row)

    paging = page_list(rows, query or {}, page_key="page", size_key="show",
                       anchor="office-history", label="Office history")
    first = paging["total"] - paging["start"]
    for index, row in enumerate(paging["rows"]):
        row["number"] = first - index
    return {
        "request": request, "office": record.get("office", {}).get("requested_definition"),
        "rows": paging["rows"], "paging": paging, "total": paging["total"], "pages": paging["pages"],
        "first": first, "last": first - len(paging["rows"]) + 1,
    }


register.simple_tag(office_onward)


@register.simple_tag
def office_record_href(request, office, section, route, address):
    return office_destination(request, office, section, route, address)


@register.simple_tag
def office_check_href(request, address):
    coordinates = (address.organism_uuid, address.office_definition_uuid, address.kind, address.key)
    return office_destination(request, address.office_definition_uuid, "office-history", "ilc_record_check", coordinates)


@register.simple_tag
def office_entry_href(request, address):
    coordinates = (address.organism_uuid, address.office_definition_uuid, address.kind, address.key)
    return office_destination(request, address.office_definition_uuid, "office-history", "ilc_office_entry", coordinates)

"""Small reusable renderers for F0's component kit."""
import re

from django import template
from django.conf import settings
from django.urls import reverse
from core.ui import DOMAINS, initials, topic_type_label

register = template.Library()

register.filter("initials", initials)
register.filter("topic_type_label", topic_type_label)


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


@register.simple_tag(takes_context=True)
def ui_frame(context):
    request = context["request"]
    signed_in = request.user.is_authenticated
    identity = getattr(request, "intevia_identity", None) if signed_in else None
    colour_mode = getattr(identity, "colour_mode", "device")
    restricted = getattr(identity, "access_state", "") == "restricted"
    name = (getattr(identity, "display_name", "") or request.user.get_full_name()) if signed_in else ""
    you_url = reverse("restricted") + "#you" if restricted else reverse("f0-you")
    current = request.resolver_match.url_name if request.resolver_match else ""
    active = {"shell":"home", "f0-explore":"explore", "f0-organisation":"organisation", "office_page":"organisation", "organisation_home":"organisation", "organisation_settings":"organisation", "organisation_assistance_change":"organisation", "organisation_laws":"organisation", "organisation_law_version":"organisation", "alternative_policy_suggestion":"organisation", "withdraw_policy_suggestion":"organisation", "policy_suggestion":"organisation", "result_policy_suggestion":"organisation", "policy_revise":"organisation", "policy_draft_receipt":"organisation", "circle_page":"organisation", "board_discussion":"organisation", "discussion_care_version":"organisation", "discussion_topic":"organisation", "discussion_start_form":"organisation", "discussion_start":"organisation", "discussion_reply":"organisation", "discussion_edit_form":"organisation", "discussion_edit":"organisation", "discussion_put_forward":"organisation", "discussion_prepare":"organisation", "discussion_confirm_clarity":"organisation", "discussion_clarity_question":"organisation", "discussion_result":"organisation", "f0-history":"history", "f0-you":"you", "login":"you", "restricted":"you"}.get(current, "organisation" if current.startswith("event-") else "history" if current in {"registration-history","attendance-history","registration-detail","attendance-detail"} else "")
    restricted_page = current == "restricted"
    tabs = [
        {"id":"home", "label":"Home", "icon":"home", "url":reverse("shell")},
        {"id":"explore", "label":"Explore", "icon":"explore", "url":reverse("f0-explore")},
        {"id":"organisation", "label":"INTEVIA", "icon":"organisation", "url":reverse("f0-organisation")},
        {"id":"history", "label":"History", "icon":"history", "url":reverse("f0-history")},
        {"id":"you", "label":"You" if signed_in else "Sign in", "icon":"you", "url":you_url if signed_in else reverse("login")},
    ]
    scope = "you" if current == "f0-you" else "organisation"
    if current.startswith("discussion_clarity_"):
        active = "organisation"
    show_domains = current.startswith("discussion_clarity_") or current in {"f0-organisation", "f0-you", "office_page", "organisation_home", "organisation_settings", "organisation_assistance_change", "circle_page", "board_discussion", "discussion_topic", "discussion_care_version", "discussion_start_form", "discussion_start", "discussion_reply", "discussion_edit_form", "discussion_edit", "discussion_put_forward", "discussion_prepare", "discussion_confirm_clarity", "discussion_clarity_question", "discussion_result"} or current.startswith("event-") or current == "f0-domain" or context.get("catalogue_domains", False)
    if current == "f0-domain":
        scope = request.resolver_match.kwargs.get("scope", "organisation")
        active = "you" if scope == "you" else "organisation"
    domains=[]
    for slug,label in DOMAINS.items():
        enabled=slug=="events" and scope=="organisation"
        domains.append({"slug":slug,"label":label,"enabled":enabled,"current":enabled and current.startswith("event-"),
                        "url":reverse("event-list") if enabled else reverse("f0-domain",args=[scope,slug])})
    return {"colour_mode":colour_mode,"tabs":tabs,"active":active,"initials":initials(name),"you_url":you_url,
            "restricted_page":restricted_page,"show_domains":show_domains and not restricted_page,"domains":domains,"off_style":settings.INTEVIA_OFF_DOMAIN_STYLE}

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
def office_provisions(record):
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
    return {"office": record["office"], "groups": groups.values()}


@register.inclusion_tag("core/components/record_breadcrumb.html")
def record_breadcrumb(current, organisation, organisation_url=None, circle=None, circle_url=None):
    ancestors = [(label, url) for label, url in ((organisation, organisation_url), (circle, circle_url)) if label]
    parent, parent_url = ancestors[-1] if ancestors else (None, None)
    return {"current": current, "ancestors": ancestors, "parent": parent, "parent_url": parent_url}


_HISTORY_SIZES = (10, 20, 50, 100, 200)


@register.inclusion_tag("core/components/office_timeline.html")
def office_timeline(record, query=None, request=None):
    """Render the delivered history in order, joining only this reader's returned facts."""
    versions = {(p["adoption_record"], p["binding"]): p["version"]
                for p in record.get("provisions", ()) if p.get("adoption_record") and p.get("binding")}
    decisions = {(d["result_uuid"], d["result_link"]): d
                 for d in record.get("decisions", ()) if d.get("result_uuid") and d.get("result_link")}
    titles = {t["thread_link"]: t["title"] for t in record.get("topics", ()) if t.get("thread_link")}
    enabled = record.get("care", {}).get("enabled", False)
    rows = []
    for entry in record.get("history", ()):
        kind = entry.get("kind")
        key = (entry.get("ilc_link"), entry.get("source_link"))
        address = entry.get("result_address")
        law = entry.get("law_address")
        attribution = entry.get("attribution")
        if kind == "law_adoption":
            version = law[2] if law else versions.get(key)
            sentence = (f"Version {version} of the office provision came into force." if version is not None
                        else "The office provision came into force.")
        elif kind == "decision":
            decision = decisions.get(key, {})
            address = decision.get("result_address")
            law = decision.get("law_address")
            attribution = decision.get("attribution")
            if decision.get("purpose") == "standing_adoption" and decision.get("adopted_version") is not None:
                sentence = (f'The Board voted to adopt version {decision["adopted_version"]} of the Policy.' if law else
                            f'The Board voted to adopt version {decision["adopted_version"]} of the Policy in force.')
            elif decision.get("purpose") == "one_payment":
                sentence = f'The Board approved the one payment {decision["label"]}.'
            else:
                sentence = "The Board carried the vote."
        elif kind == "publication":
            sentence = f'The Board published version {entry["version"]} of the Policy.'
        elif kind == "topic":
            sentence = titles.get(entry.get("source_link"), "A Topic about this office was started.")
        elif kind == "setting_change":
            sentence = "CARE assistance was turned on." if entry["enabled"] else "CARE assistance was turned off."
        elif kind == "care_observation" and enabled:
            rows.append({"at": entry["at"], "care": True, "sentence": entry["words"],
                         "locator": entry["source_locator"], "version": entry["source_version"]})
            continue
        else:
            continue
        row = {"at": entry["at"], "action": entry["label"], "sentence": sentence,
               "law_address": law, "attribution": attribution}
        if address:
            row["result_address"] = address
        rows.append(row)

    query = query or {}
    size = next((n for n in _HISTORY_SIZES if str(n) == query.get("show")), 10)
    total = len(rows)
    pages = max(1, (total + size - 1) // size)
    digits = query.get("page", "").strip().removeprefix("+").lstrip("0")
    page = 1
    if digits.isascii() and digits.isdecimal():
        # Clamp even a decimal too long for Python's integer conversion.
        page = pages if len(digits) > len(str(pages)) else min(int(digits), pages)
    start = (page - 1) * size
    visible = rows[start:start + size]
    for index, row in enumerate(visible, start):
        row["number"] = total - index
    return {
        "request": request, "office": record.get("office", {}).get("requested_definition"),
        "rows": visible, "total": total, "size": size, "sizes": _HISTORY_SIZES,
        "first": total - start, "last": total - start - len(visible) + 1,
        "page": page, "pages": pages, "newer": page - 1, "older": page + 1,
    }


@register.simple_tag
def office_record_href(request, office, section, route, address):
    from core.office_journey import office_destination
    return office_destination(request, office, section, route, address)

"""Which jurisdictions a founder is offered, and the template version in effect on a day."""

from core.models import ConstitutionTemplate

ELSEWHERE = "ELSEWHERE"
ELSEWHERE_LABEL = "Somewhere else"
QUESTION = "Where is your charity registered?"
ELSEWHERE_WORDS = ("INTEVIA does not yet know the usual constitution of that jurisdiction. "
                   "It will still read your file by its numbers and headings, and you check every clause.")


def in_effect(jurisdiction, on):
    rows = ConstitutionTemplate.objects.filter(jurisdiction=jurisdiction, offered=True, in_effect_from__lte=on)
    return rows.exclude(in_effect_until__lt=on).order_by("-in_effect_from", "-version").first()


def choices(on):
    seen, offered = set(), []
    current = ConstitutionTemplate.objects.filter(offered=True, in_effect_from__lte=on).exclude(in_effect_until__lt=on)
    for row in current.order_by("label", "-in_effect_from", "-version"):
        if row.jurisdiction not in seen:
            seen.add(row.jurisdiction)
            offered.append((row.jurisdiction, row.label))
    return offered + [(ELSEWHERE, ELSEWHERE_LABEL)]

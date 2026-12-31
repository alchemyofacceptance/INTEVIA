"""Interim display names for already admitted organisation and Circle reads."""

from django.db import connection
from django.db.transaction import TransactionManagementError

from core.models import Circle, CircleBirthDescription, LOFoundingContentVersion


_CIRCLE_NAMES = {
    "GOVERNANCE": ("Board of Trustees", "Board"),
    "APPLICATION": ("Applications", "Applications"),
    "FINANCE": ("Finance", "Finance"),
    "OPERATIONS": ("Operations", "Operations"),
}
_ROOT_NAMED = ("FINANCE", "OPERATIONS")


def organisation_labels(*, owner_ids, cut):
    """The full name and short label of each of these organisations, in one question. The caller admits the reader first."""
    if not connection.in_atomic_block:
        raise TransactionManagementError("Resolve display names inside the admitted read's transaction.")
    names = dict(LOFoundingContentVersion.objects.filter(
        living_organism_id__in=owner_ids, version=1, received_at__lte=cut, effective_at__lte=cut, recorded_at__lte=cut,
    ).values_list("living_organism_id", "name"))
    return {owner: _organisation_label(names.get(owner)) for owner in owner_ids}


def _organisation_label(name):
    label = name if name and name.strip() else "This organisation"
    return label, label


def _intevias_own(owner_id, cut, circles):
    owner = Circle._meta.get_field("parent_organism")
    asked = [circle for circle in circles if circle.kind in _ROOT_NAMED]
    if not asked or any(owner.is_cached(circle) and not circle.parent_organism.platform_root for circle in asked):
        return False
    with connection.cursor() as cur:
        cur.execute("SELECT public.r_circle_root_qualified(%s,%s,%s)", [owner_id, cut, cut])
        return cur.fetchone()[0] is True


def _fixed_labels(kind, own):
    full, short = _CIRCLE_NAMES[kind]
    return ("INTEVIA " + full if own and kind in _ROOT_NAMED else full), short


def circle_labels(*, owner_id, cut, circles, platform_root=True):
    if not connection.in_atomic_block:
        raise TransactionManagementError("Resolve display names inside the admitted read's transaction.")
    circles = list(circles)
    if any(circle.parent_organism_id != owner_id for circle in circles):
        raise ValueError("The Circle does not belong to the admitted organisation.")
    generic = [circle.pk for circle in circles if circle.kind == "GENERIC"]
    stored = {pk: (name, short) for pk, name, short in CircleBirthDescription.objects.filter(
        circle_id__in=generic, circle__parent_organism_id=owner_id,
        effective_at__lte=cut, recorded_at__lte=cut,
    ).values_list("circle_id", "name", "short_label")}
    own = platform_root and _intevias_own(owner_id, cut, circles)
    labels = {}
    for circle in circles:
        if circle.kind in _CIRCLE_NAMES:
            labels[circle.pk] = _fixed_labels(circle.kind, own)
        elif circle.kind == "GENERIC":
            name, short = stored.get(circle.pk, ("", ""))
            labels[circle.pk] = (name, short or name) if name.strip() else ("Circle", "Circle")
        else:
            raise ValueError("Unrecognised Circle kind.")
    return labels


def full_name_and_short_label(*, owner_id, cut, circle=None):
    """Use the enclosing read's admitted owner, optional Circle row and time cut.

    The caller admits the reader and selects the Circle before calling this
    helper. Only the caller's permitted payload may expose the resulting names.
    """
    if not connection.in_atomic_block:
        raise TransactionManagementError("Resolve display names inside the admitted read's transaction.")

    if circle is None:
        name = LOFoundingContentVersion.objects.filter(
            living_organism_id=owner_id,
            version=1,
            received_at__lte=cut,
            effective_at__lte=cut,
            recorded_at__lte=cut,
        ).values_list("name", flat=True).first()
        return _organisation_label(name)
    if circle.parent_organism_id != owner_id:
        raise ValueError("The Circle does not belong to the admitted organisation.")
    if circle.kind in _CIRCLE_NAMES:
        return _fixed_labels(circle.kind, _intevias_own(owner_id, cut, (circle,)))
    if circle.kind != "GENERIC":
        raise ValueError("Unrecognised Circle kind.")
    pair = CircleBirthDescription.objects.filter(
        circle_id=circle.pk,
        circle__parent_organism_id=owner_id,
        effective_at__lte=cut,
        recorded_at__lte=cut,
    ).values_list("name", "short_label").first()
    if not pair or not pair[0].strip():
        return "Circle", "Circle"
    return pair[0], pair[1] or pair[0]


def office_label(code):
    """Render the admitted office's code for display."""
    return " ".join("INTEVIA" if word.upper() == "INTEVIA" else word.title() for word in code.split("_"))


def adopting_body_name(issuer, organisation, organisation_name, route, board_name):
    """Name the adopting body from the visible route and the page's admitted names."""
    if issuer != organisation:
        return "Inherited from INTEVIA"
    if route == "Board vote" and board_name:
        return f"{board_name} · {organisation_name}"
    return organisation_name

"""Interim display names for already admitted organisation and Circle reads."""

from django.db import connection, connections
from django.db.transaction import TransactionManagementError

from core.models import CircleBirthDescription, LOFoundingContentVersion


_CIRCLE_NAMES = {
    "GOVERNANCE": ("Board of Trustees", "Board"),
    "APPLICATION": ("Applications", "Applications"),
    "FINANCE": ("Finance", "Finance"),
    "OPERATIONS": ("Operations", "Operations"),
}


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
        return _CIRCLE_NAMES[circle.kind]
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


def circle_heading(*, owner_id, cut, circle, full_name, alias="default"):
    """Presentation only. The caller must admit the reader and select this Circle first."""
    db = connections[alias]
    if not db.in_atomic_block:
        raise TransactionManagementError("Resolve the heading inside the admitted read.")
    if circle.parent_organism_id != owner_id:
        raise ValueError("The Circle does not belong to the admitted organisation.")
    if circle.kind in {"FINANCE", "OPERATIONS"}:
        with db.cursor() as cur:
            cur.execute("SELECT public.r_circle_root_qualified(%s,%s,%s)", [owner_id, cut, cut])
            if cur.fetchone()[0] is True:
                return "INTEVIA " + _CIRCLE_NAMES[circle.kind][0]
    return full_name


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

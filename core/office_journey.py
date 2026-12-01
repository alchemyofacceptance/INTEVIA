"""Carry an office section across an independently authorised law or vote read."""
from urllib.parse import urlencode
from uuid import UUID

from django.core import signing
from django.urls import reverse

from src.intevia.services import care_assistance


_SALT = "intevia.office.record.return.v1"
_SECTIONS = {"office-history": "The path here", "office-decisions": "Decisions",
             "office-provisions": "Constitutional Law related to this office"}


def office_destination(request, office, section, route, address):
    target = reverse(route, args=address)
    return office_onward(target, office_origin(request, office, section))


def office_origin(request, office, section):
    if section not in _SECTIONS or not office or not getattr(getattr(request, "user", None), "pk", None):
        return None
    query = {}
    if section == "office-history":
        for key in ("show", "page"):
            value = request.GET.get(key, "")
            if (key == "show" and value == "all") or (value.isascii() and value.isdecimal() and len(value) <= 9):
                query[key] = value
    return {"origin": (request.user.pk, office, section, query)}


def _signed_destination(target, viewer, office, section, query):
    token = signing.Signer(salt=_SALT).sign_object([viewer, str(office), section, target, query], compress=True)
    return target + "?" + urlencode({"from_office": token})


def office_onward(target, office_return):
    if office_return and office_return.get("origin"):
        return _signed_destination(target, *office_return["origin"])
    return target


def office_return(request, org):
    token = request.GET.get("from_office")
    if not token or len(token) > 2048:
        return None
    try:
        viewer, office, section, target, query = signing.Signer(salt=_SALT).unsign_object(token)
        if viewer != request.user.pk or section not in _SECTIONS or target != request.path:
            return None
        office = UUID(office)
        care_assistance.read_assistance(credential=request.user, organism_uuid=org, office_definition_uuid=office)
    except (ValueError, signing.BadSignature, care_assistance.SettingRefused):
        return None
    path = reverse("office_page", args=(org, office))
    if query:
        path += "?" + urlencode(query)
    return dict(url=path + "#" + section, label="Back to office · " + _SECTIONS[section],
                origin=(viewer, office, section, query))

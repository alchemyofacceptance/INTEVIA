"""Serve a personal read of an office's lineage entry."""
from uuid import UUID

from django.contrib.auth.decorators import login_required
from django.core.exceptions import ObjectDoesNotExist
from django.db import DatabaseError, transaction
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.http import require_safe

from core.cache import personal_response
from core.office_journey import office_onward, office_return
from src.intevia.services.care_assistance import SettingRefused
from src.intevia.services.discussion import DiscussionUnavailable
from src.intevia.services import care_assistance, library_laws, library_policy
from src.intevia.services.clock import database_now
from src.intevia.services.library_laws import LawReadUnavailable
from src.intevia.services.member_navigation import NavigationUnavailable
from src.intevia.services.ilc_entry_read import ilc_entry_read, known_entry
from src.intevia.services.ilc_roles import released_event
from src.intevia.services.ilc_sources import OfficeSourceAddress, lock_adoption_owners, resolve_office_source


def _declared(version_id):
    # Who agreed an organisation's own document, when and by which resolution, as the person entering it declared.
    # Read from the version's own record: the lineage entry is not changed and carries no new fact (direction 148).
    own = version_id and library_policy.recorded_as_own(version_id)
    return own["how"] if own else None


def how_agreed(credential, org, binding, version_number):
    """The same lines for a lineage entry, under the reader's own grant to the law. None where it is not theirs to read."""
    try:
        law, _ = library_laws.our_law_version(credential=credential, organism_uuid=org, binding=binding,
                                               version_number=version_number)
        return _declared(law.get("version"))
    except (LawReadUnavailable, NavigationUnavailable, DiscussionUnavailable, DatabaseError):
        return None


@personal_response
@login_required(login_url="login")
@require_safe
def office_entry(request, org, office, kind, key):
    template = "core/ilc_office_entry.html"
    try:
        source_org, source_office, source_key = UUID(org), UUID(office), UUID(key)
    except ValueError:
        return render(request, template, status=404)
    if (str(source_org), str(source_office), str(source_key)) != (org, office, key):
        return render(request, template, status=404)
    try:
        entry = ilc_entry_read(credential=request.user, address=OfficeSourceAddress(source_org, source_office, kind, source_key))
        origin = office_return(request, source_org) if entry is not None else None
        read_at = database_now()
    except (DiscussionUnavailable, LawReadUnavailable, NavigationUnavailable, SettingRefused, ObjectDoesNotExist):
        return render(request, template, status=404)
    except DatabaseError:
        return render(request, template, {"outage": True}, status=503)
    if entry is None:
        return render(request, template, status=404)
    how = None
    if entry.get("act"):
        how = how_agreed(request.user, source_org, entry["act"]["binding"], entry["act"]["version"])
    check = None
    if entry["state"] == "released" and kind != "publication" and not entry.get("inherited"):
        check = office_onward(reverse("ilc_record_check", args=(source_org, source_office, kind, source_key)), origin)
    return render(request, template, {"entry": entry, "check_url": check, "how_agreed": how, "library_org": source_org, "org": source_org, "office": source_office,
                                      "office_return": origin, "read_at": read_at})


@personal_response
@login_required(login_url="login")
@require_safe
def adoption_act(request, org, office, binding, version_number):
    template = "core/ilc_office_entry.html"
    try:
        coordinates = tuple(UUID(value) for value in (org, office, binding))
        if tuple(map(str, coordinates)) != (org, office, binding):
            raise ValueError
        if not version_number.isascii() or not version_number.isdecimal() or len(version_number) > 10:
            raise ValueError
        version = int(version_number)
        if str(version) != version_number or not 1 <= version <= 2147483647:
            raise ValueError
    except ValueError:
        return render(request, template, status=404)
    version_number = version
    org, office, binding = coordinates
    try:
        with transaction.atomic():
            lock_adoption_owners(care_assistance._actor(request.user), org, binding)
            law, _ = library_laws.our_law_version(credential=request.user, organism_uuid=org,
                                                   binding=binding, version_number=version_number)
            address = OfficeSourceAddress(org, office, "law_adoption", law["act"])
            source = resolve_office_source(credential=request.user, address=address)
            act = source.get("act") if source else None
            if act:
                if (act["binding"], act["version"]) != (binding, version_number):
                    raise LawReadUnavailable
                event = released_event(source) if source["state"] == "released" else None
                if source["state"] == "released" and event is None:
                    raise LawReadUnavailable
                template = "core/ilc_adoption_act.html"
                context = {"key": law["act"], "kind": source["kind_name"], "act": act, "event": event,
                           "issuer_name": source.get("issuer_name"),
                           "how_agreed": event and _declared(law.get("version"))}
            elif (source and source["state"] == "known" and source.get("issuer_name")
                  and source["version_address"] == (org, binding, version_number)):
                context = {"entry": known_entry(source)}
            else:
                raise LawReadUnavailable
            context.update(org=org, office=office, office_return=office_return(request, org), read_at=database_now())
    except (DiscussionUnavailable, LawReadUnavailable, NavigationUnavailable, SettingRefused, ObjectDoesNotExist):
        return render(request, "core/ilc_office_entry.html", status=404)
    except DatabaseError:
        return render(request, "core/ilc_office_entry.html", {"outage": True}, status=503)
    return render(request, template, dict(context, library_org=org))

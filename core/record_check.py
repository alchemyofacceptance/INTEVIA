"""Check this record: a reader presses, INTEVIA compares, and one plain sentence answers.

Whoever may open a record may check it. The page says only what was compared. It shows no fingerprint and no number:
the public list gives the length of each line beside its fingerprint, and a member who held one could read from it how
many records the organisation has, and so that some are hidden from them.
"""
import re

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ObjectDoesNotExist
from django.db import DatabaseError, transaction
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.http import require_safe

from core import models, stamp_watch, support
from core.cache import personal_response
from core.office_journey import office_onward, office_return
from src.intevia.services import collective_voice, discussion, library_laws, member_navigation, record_check
from src.intevia.services.care_assistance import SettingRefused
from src.intevia.services.clock import database_now
from src.intevia.services.discussion import DiscussionUnavailable
from src.intevia.services.ilc_entry_read import ilc_entry_read
from src.intevia.services.ilc_sources import OfficeSourceAddress
from src.intevia.services.record_check import DIFFERS, MATCH, NOT_YET, SHORTER, UNCERTAIN

REFUSED = (library_laws.LawReadUnavailable, member_navigation.NavigationUnavailable, DiscussionUnavailable, SettingRefused,
           ObjectDoesNotExist)
SAME, NEUTRAL, WRONG = "ok", "neutral", "warning"
#: A publication's own fact stands in the Library and not in this line of records, so it has no fingerprint here.
NOT_HERE = ("publication",)


def law_links(credential, org, laws):
    """The addresses at which this reader may check the adoption of these laws: {binding: address}. laws: (binding, version)."""
    may = record_check.open_laws(credential, org, [binding for binding, _ in laws])
    return {binding: reverse("law_record_check", args=(org, binding, version)) for binding, version in laws if binding in may}


def _moment(at):
    return f"{at.day} {at:%B %Y, %H:%M} UTC"


def browse(base):
    # Where a person reads the public lists. The setting names the address of the files alone.
    raw = re.fullmatch(r"https://raw\.githubusercontent\.com/([\w.-]+/[\w.-]+)/([\w./-]+?)/?", base)
    return f"https://github.com/{raw[1]}/tree/{raw[2]}" if raw else base


def words(found, base):
    """What the page says of a comparison: the answer, the three things compared, and what was not."""
    at = _moment(found["list_at"]) if found["list_at"] else ""
    own = ["INTEVIA's own record agrees with itself.", "It has not been compared with a public list."]
    if found["state"] == DIFFERS:
        why = ("Its fingerprint is not the one that was written with it." if not found["whole"] else
               "A record that came after it no longer follows the one before." if not found["follows"] else
               f"The public list of {at} does not hold it.")
        answer = ("refusal", "This record does not match", [why])
    elif found["state"] in (SHORTER, UNCERTAIN):
        difference = (f"INTEVIA’s record for this organisation is shorter than the public list says it was on {at}."
                      if found["state"] == SHORTER else
                      "INTEVIA’s record may be shorter than the public list says, or it may have been changed. "
                      "The list does not name organisations, so we can’t tell which.")
        answer = ("refusal", "The public list can’t confirm this record",
                  ["This record agrees with its fingerprint. Each record after it follows the one before.", difference])
    elif found["state"] == MATCH:
        answer = ("success", "This record matches the public list", [f"It is the same now as when the list of {at} was made."])
    elif found["state"] == NOT_YET:
        answer = ("info", "No public list holds this record yet", [*own, "A list is due each hour, so you can check again later."])
    elif base:
        answer = ("info", "INTEVIA could not read the public list", [*own, "You can check again later."])
    else:
        answer = ("info", "No public list was compared", [*own, "INTEVIA does not publish its lists from this website yet."])
    if found["list_at"] is None:
        third = ("Not compared", NEUTRAL)
    elif found["state"] in (SHORTER, UNCERTAIN):
        third = ("The organisation’s record is shorter" if found["state"] == SHORTER else "Could not confirm", WRONG)
    elif found["held"]:
        third = ("It holds the same fingerprint", SAME) if found["whole"] else ("It holds the stored fingerprint", SAME)
    else:
        third = ("It does not hold this record", WRONG) if found["due"] else ("This list does not cover it yet", NEUTRAL)
    return {"kind": answer[0], "title": answer[1], "lines": answer[2], "compared": [
        ("This record", *(("Its fingerprint is the same", SAME) if found["whole"] else ("Its fingerprint is different", WRONG))),
        ("The records that follow it" + (", up to the list" if found["held"] else ""),
         *(("Each follows the one before", SAME) if found["follows"] else ("One does not follow the one before", WRONG))),
        ("The public list", *third)]}


def _page(request, org, admit, what, back, law, *, reasons=None):
    # admit(): the owner's key and the record's, for a reader who may open it. It is asked again with the comparison, so
    # that no wait for the public list stands between the permission and the answer.
    with transaction.atomic():
        admit()
    now = database_now()
    base = stamp_watch.public_base(settings.INTEVIA_RECEIPTS_ADDRESS)
    listed = stamp_watch.newest_list(base, now)
    with transaction.atomic():
        owner, event = admit()
        found = record_check.compare(owner, event, listed)
        missing = reasons is not None and found is None
        if missing:
            found = dict(state=DIFFERS, whole=False, follows=False, held=None, due=False,
                         list_at=None, recorded_at=reasons["written"])
        elif reasons is not None and not reasons["valid"]:
            found.update(state=DIFFERS, whole=False)
        organisation = member_navigation.member_organisation_name(credential=request.user, organism_uuid=org)
    if found is None:
        raise ObjectDoesNotExist
    said = words(found, base)
    if missing:
        said.update(title="The link for these reasons is missing", lines=["INTEVIA could not find this version in the record."],
                    compared=[("This version", "No link found", WRONG), ("The public list", "Not compared", NEUTRAL)])
    elif reasons is not None and not reasons["valid"]:
        said["lines"] = ["The reasons and their link do not agree."]
    if found["state"] in (DIFFERS, SHORTER, UNCERTAIN):
        if found["state"] == DIFFERS:
            told = support.changed_record(event, said["lines"][0])
        else:
            # One request for what one list shows. A gap against a later list is another finding.
            told = support.fault(f"public-list-gap:{owner}:{found['state']}:{found['list_at'].isoformat()}",
                                 "The public list cannot confirm an organisation’s record",
                                 "Records missing after a restore, or changed", organisation=models.LivingOrganism(pk=owner),
                                 facts={"Comparison": said["lines"][1]}, once=True)
        said["lines"] += ["Do not rely on this record until INTEVIA Support has answered.", "INTEVIA Support has been told."] if told else [
            "Do not rely on this record until INTEVIA Support has answered.",
            "INTEVIA Support could not be told, so please ask INTEVIA Support yourself."]
    rows = [{"at": now, "strong": "Checked by INTEVIA for you", "sentences": ["The check changed no record."]}]
    if found["list_at"] is not None:
        rows.append({"at": listed["at"], "strong": "Public list made", "link": {"url": listed["address"], "words": "Read this list"}})
    if reasons is not None and not missing:
        rows.append({"at": found["recorded_at"], "strong": "Link made"})
    rows.append({"at": reasons["written"] if reasons is not None else found["recorded_at"], "strong": "Recorded",
                 "link": {"url": back, "words": "Open the record"}})
    rows.sort(key=lambda row: row["at"], reverse=True)
    return render(request, "core/record_check.html", {
        "organisation": organisation, "library_org": org, "what": what(), "reasons": reasons, "answer": said, "back": back, "law": law(), "rows": rows,
        "lists": browse(base) if base else "", "time_proven": settings.INTEVIA_RECEIPTS_PROVE_TIME})


@personal_response
@login_required(login_url="login")
@require_safe
def law(request, org, binding, version_number):
    said = {}

    def admit():
        row, _ = library_laws.our_law_version(credential=request.user, organism_uuid=org, binding=binding, version_number=version_number)
        if binding not in record_check.open_laws(request.user, org, [binding]):
            raise library_laws.LawReadUnavailable
        mark, = library_laws.law_display_rows(org, [row])
        said.update(kind=mark["display_class"] or mark["class_name"], title=mark["title"])
        return models.LivingOrganism.objects.values_list("pk", flat=True).get(organism_id=org), row["act"]

    def what():
        named = f"the {said['kind']}" + ("" if said["title"] == said["kind"] else f" “{said['title']}”")
        return f"This is the record that version {version_number} of {named} was adopted."

    try:
        return _page(request, org, admit, what, reverse("organisation_law_version", args=(org, binding, version_number)),
                     lambda: said["kind"])
    except REFUSED:
        return render(request, "core/organisation_unavailable.html", {"refused_submission": False}, status=404)
    except DatabaseError:
        return render(request, "core/ilc_office_entry.html", {"outage": True}, status=503)


@personal_response
@login_required(login_url="login")
@require_safe
def office_entry(request, org, office, kind, key):
    address = OfficeSourceAddress(org, office, kind, key)
    refused = "core/ilc_office_entry.html"
    what = None

    def admit():
        nonlocal what
        entry = ilc_entry_read(credential=request.user, address=address)
        if not entry or entry["state"] != "released" or entry.get("inherited") or kind in NOT_HERE:
            raise ObjectDoesNotExist
        what = entry.get("sentence") or "This is the record of an observation by CARE."
        # The released office address names the local entry by its event UUID.
        return models.LivingOrganism.objects.values_list("pk", flat=True).get(organism_id=org), key

    try:
        back = office_onward(reverse("ilc_office_entry", args=(org, office, kind, key)), office_return(request, org))
        return _page(request, org, admit, lambda: what, back, lambda: "law" if kind == "law_adoption" else "")
    except REFUSED:
        return render(request, refused, status=404)
    except DatabaseError:
        return render(request, refused, {"outage": True}, status=503)


@personal_response
@login_required(login_url="login")
@require_safe
def voice(request, org, circle, thread, result, version):
    reasons = {}

    def admit():
        _, decision = collective_voice._admit(request.user, org, circle, thread, result)
        found = discussion._rows("""
            SELECT r.recorded_at AS written, r.version, public.cv_matches(r,e) AS valid,
                   e.evidence_reference='voice-later:'||r.id AS later,
                   EXISTS(SELECT FROM public.core_removedtext g WHERE g.kind='VOICE' AND g.version_uuid=r.id) AS removed
            FROM public.core_decisionreasons r LEFT JOIN public.core_livingorganismevent e ON e.event_uuid=r.id
            WHERE r.id=%s AND r.result_uuid=%s AND r.organism_id=%s AND r.circle_id=%s AND r.thread_uuid=%s""",
            [version, result, decision["organism"], decision["circle"], thread])
        if not found:
            raise ObjectDoesNotExist
        reasons.update(found[0])
        return decision["organism"], version

    def what():
        line = f"This checks version {reasons['version']} of the Board’s reasons."
        if reasons["later"]:
            line += " The link was made later. It cannot show whether the reasons changed before then."
        if reasons["removed"]:
            line += " The words were removed. Only the fingerprint that remains can be checked."
        return line

    try:
        back = reverse("discussion_result", args=(org, circle, thread, result)) + "#collective-voice"
        return _page(request, org, admit, what, back, lambda: "", reasons=reasons)
    except REFUSED:
        return render(request, "core/discussion_unavailable.html", {"refused_submission": False}, status=404)
    except DatabaseError:
        return render(request, "core/ilc_office_entry.html", {"outage": True}, status=503)

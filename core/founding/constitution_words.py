"""At Birth, record the founder's approved copy of the constitution as one Article, a marker for each clause."""

import logging
import re
from urllib.parse import urlencode
from uuid import UUID, uuid5

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import HttpResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.http import require_http_methods, require_safe

from core import models
from core.cache import personal_response
from core.founding import answers, constitution_import, press, progress
from src.intevia.services import constitution_reader as reader
from src.intevia.services import law_acts, library_laws, library_policy, person_names

log = logging.getLogger(__name__)
BOARD_FACTS = ("board_min", "board_max")
BUTTON = "Record your constitution"
RECORDED = "Your constitution is recorded."
NOT_RECORDED = "The words of your constitution are not recorded yet. Nothing is lost."
FAILURE = "We could not record your constitution. Nothing is lost. Please try again."
_KINDS = {"pdf": "application/pdf",
          "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document"}


def names(organism_id):
    # The same names on every press, so a repeat is answered from the first and records nothing more.
    made = {part: uuid5(organism_id, "founding-constitution-words:" + part)
            for part in ("draft", "publication", "binding", "adoption")}
    made["reference"] = "constitution-words-" + organism_id.hex
    return made


def rule_binding(organism_id):
    # The Article that Birth records from Germinate's answers, which holds the Board's size as INTEVIA reads it.
    return uuid5(organism_id, "founding-governing-document:binding")


def _kept(copy):
    used = {}
    for clause in copy.clauses.filter(left_out_note=""):
        mark = re.sub(r"[^A-Za-z0-9]+", "-", clause.number).strip("-") or str(clause.position)
        used[mark] = used.get(mark, 0) + 1
        yield (mark if used[mark] == 1 else f"{mark}-{used[mark]}"), clause


def wording(copy):
    # The title the founder confirmed or corrected, not the one INTEVIA first read (direction 140).
    lines = ["# " + (constitution_import.confirmed_title(copy) or "Constitution"), ""]
    for mark, clause in _kept(copy):
        lines += [f"[#{mark}] {clause.heading}".rstrip(), clause.words]
    return "\n".join(lines)


def recorded(credential, organisation):
    binding = names(organisation.organism_id)["binding"]
    laws = library_laws.our_laws(credential=credential, organism_uuid=organisation.organism_id)["laws"]
    return any(not row["inherited"] and str(row["binding"]) == str(binding) for row in laws)


def record(credential, person, organisation):
    copy = constitution_import.approved(organisation)
    # Who agreed the constitution and when are the founder's answers at Germinate. Without them nothing is declared.
    kept = answers.kept(organisation)
    if copy is None or kept is None or not kept.agreed_by or organisation.founder_identity_id != person.pk:
        return False
    if progress.read(organisation)["next"] != progress.BORN or recorded(credential, organisation):
        return False
    made = names(organisation.organism_id)
    scope = dict(credential=credential, organism_uuid=organisation.organism_id)
    # The same three acts that record the governing document: draft, publish, adopt as an Article.
    version = library_policy.draft_own_document(
        **scope, route="COORDINATOR_ROUTE", request_uuid=made["draft"], resource_reference=made["reference"],
        content=wording(copy), agreed_by=kept.agreed_by, agreed_on=kept.document_date,
        agreed_resolution=kept.agreed_resolution)
    library_policy.publish_policy(**scope, route="COORDINATOR_ROUTE", version_id=version.pk,
                                  request_uuid=made["publication"])
    receipt = law_acts.OrganismLawService().adopt_law(law_acts.AdoptLawCommand(
        credential=credential, idempotency_key=made["adoption"].hex,
        request_reference="law:" + made["adoption"].hex,
        proposal=law_acts.LawProposal(
            organism=organisation.organism_id, resource=made["reference"], proposal=made["binding"],
            law_class="ARTICLE", operation="ADOPT", intent="ADOPT", version=1)))
    if receipt.status != "ADOPT":
        log.warning("Constitution words not adopted. %s", receipt.message)
        return False
    return True


def record_quietly(credential, person, organisation):
    # Birth stands whatever happens here. A failure is logged; the next press of the same button tries again.
    try:
        return record(credential, person, organisation)
    except Exception as exc:
        log.error("Constitution words could not be recorded. %s", type(exc).__name__)
        return None


def owed(credential, organisation):
    # Born, with an approved copy, and its words not on the record: the button for the copy alone is shown.
    return (constitution_import.approved(organisation) is not None and answers.kept(organisation) is not None
            and not answers.unanswered(organisation)
            and progress.read(organisation)["next"] == progress.BORN and not recorded(credential, organisation))


def record_copy(request, org):
    # One press records the approved copy and nothing else. It is the same act Birth tries, so a repeat adds nothing.
    organisation = models.LivingOrganism.objects.filter(
        organism_id=org, founder_identity=request.intevia_identity).first()
    if organisation is None:
        log.warning("Record constitution refused. Not this person's organisation.")
        return render(request, "core/organisation_unavailable.html", {"refused_submission": True}, status=404)
    try:
        with press.hold(organisation):
            try:
                record(request.user, request.intevia_identity, organisation)
            except Exception as exc:
                # Refusal and driver errors can contain private parameters.
                log.error("Constitution words could not be recorded. %s", type(exc).__name__)
            try:
                done = recorded(request.user, organisation)
            except Exception as unread:
                log.error("Constitution words could not be read back. %s", type(unread).__name__)
                done = False
            if done:
                messages.success(request, RECORDED)
            else:
                messages.error(request, FAILURE)
    except press.Taken:
        return press.busy(request, BUTTON)
    return redirect("founding-continue", org=org)


@personal_response
@login_required(login_url="login")
@require_http_methods(["POST"])
def record_pressed(request, org):
    return record_copy(request, org)


def for_founder(request, org, binding):
    # On the constitution's own page, the founder alone is told what the copy still needs.
    if str(binding) != str(rule_binding(org)):
        return {}
    organisation = models.LivingOrganism.objects.filter(
        organism_id=org, founder_identity=request.intevia_identity).first()
    if organisation is None:
        return {}
    if constitution_import.open_reading(organisation) is not None:
        return {"words": constitution_import.WAITING, "label": "Check and approve it",
                "url": reverse("founding-constitution-list", args=[org])}
    if owed(request.user, organisation):
        return {"words": NOT_RECORDED, "label": "Go to " + BUTTON, "url": reverse("founding-continue", args=[org])}
    return {}


_TERM = re.compile(reader._N + r"\s+(year|month)", re.IGNORECASE)


def election_rule_start(org):
    # What the founder confirmed about how the Board's officers are chosen, as the starting values the election
    # rule page already takes: a field, and the same field followed by "_from". Nothing is recorded here. The
    # rule becomes a Bylaw on that page, once the office it fills exists.
    organisation = models.LivingOrganism.objects.filter(organism_id=org).first()
    copy = organisation and constitution_import.approved(organisation)
    if not copy:
        return None
    said = [fact for fact in copy.facts.select_related("clause").filter(confirmed__isnull=False, clause__isnull=False)
            if (fact.found if fact.confirmed else fact.entered).strip()]
    officers = next((fact for fact in said if fact.key == "officers" and not fact.clause.left_out_note), None)
    if officers is None:
        return None
    number = officers.clause.number
    start, found = rule_values(said, officers.clause_id, number)
    return {"clause": number, "clause_id": officers.clause_id, "found": found,
            "url": reverse("election_rule", args=[org]) + "?" + urlencode(start)}


def rule_values(said, clause_id, number):
    # From the answered facts of one clause: the election rule form's starting values, each with its "_from".
    # Nothing about counting starts from a reading: an election follows the rules a person has checked, as
    # main holds them, unless the person says this office's clause is different (direction 196, point 8).
    start, found = {"clause": number[:20]}, []
    for fact in said:
        if fact.clause_id != clause_id:
            continue
        value = (fact.found if fact.confirmed else fact.entered).strip()
        if fact.key == "term" and _TERM.search(value):
            length, unit = _TERM.search(value).groups()
            start.update(term_length=reader._count(length), term_unit=unit.lower() + "s", term_length_from=number)
            found.append(fact.label)
    return start, found


def library_entry(credential, org, name=""):
    # The constitution as the Library lists it: its title, who recorded it and in what words, its clauses and
    # its original file. Nothing is copied; the row points at the law page and the kept file.
    organisation = models.LivingOrganism.objects.filter(organism_id=org).first()
    copy = organisation and constitution_import.approved(organisation)
    if not copy:
        return None
    binding = names(org)["binding"]
    laws = library_laws.our_laws(credential=credential, organism_uuid=org)["laws"]
    row = next((law for law in laws if not law["inherited"] and str(law["binding"]) == str(binding)), None)
    if row is None:
        return None
    return {
        "title": constitution_import.confirmed_title(copy) or "Constitution", "file_name": copy.file.name,
        "origin": library_policy.recorded_as_own(row["version"], name),
        "clauses_url": reverse("organisation_law_version", args=[org, binding, row["version_number"]]),
        "document_url": reverse("constitution_document", args=[org]),
    }


def shown_once(org, bindings):
    # On the list of laws a member sees one constitution: the document's own words. The rule INTEVIA
    # follows is reached from the clause it came from.
    listed = {str(binding) for binding in bindings}
    org = org if isinstance(org, UUID) else UUID(str(org))
    return {str(rule_binding(org))} if str(names(org)["binding"]) in listed else set()


def lineage(org, binding, listed=(), rule_start=None):
    """Give back what the page of the constitution's own law shows of where it came from: the approved file, who
    approved it, a row for each clause kept, the clauses left out, and one sentence where the size of the Board
    in the clause and in the rule differ.

    None where ``binding`` is not that law's, or there is no organisation or no approved copy. The two are
    compared only where both numbers of the clause were answered as whole numbers. ``listed`` is not used."""
    org = org if isinstance(org, UUID) else UUID(str(org))
    if str(binding) != str(names(org)["binding"]):
        return None
    organisation = models.LivingOrganism.objects.filter(organism_id=org).first()
    copy = organisation and constitution_import.approved(organisation)
    if not copy:
        return None
    kept = answers.kept(organisation)
    board_rule = kept is not None and kept.smallest_board is not None and kept.smallest_board >= progress.BOARD_FLOOR
    edition = copy.facts.filter(key="date", confirmed__isnull=False).first()
    # A clause is marked as followed only where the number the founder confirmed is the number the rule holds.
    held = {"board_min": kept.smallest_board, "board_max": kept.board_seats} if board_rule else {}
    follows = {fact.clause_id for fact in copy.facts.filter(key__in=BOARD_FACTS, confirmed=True)
               if fact.found.strip() == str(held.get(fact.key))}
    said = {fact.key: (fact.found if fact.confirmed else fact.entered).strip()
            for fact in copy.facts.filter(key__in=BOARD_FACTS, confirmed__isnull=False)}
    differs = ""
    if board_rule and len(said) == 2 and all(value.isdigit() for value in said.values()) and (
            int(said["board_min"]), int(said["board_max"])) != (kept.smallest_board, kept.board_seats):
        differs = (f"The constitution's clause says the Board has {said['board_min']} to {said['board_max']} trustees. "
                   f"The rule INTEVIA follows says {kept.smallest_board} to {kept.board_seats}, as "
                   f"{person_names.shown(copy.approved_by)} entered it.")
    rows = [{"mark": mark, "number": clause.number, "page": clause.page,
             "changed": not clause.added_by_person and clause.words != clause.words_read,
             "added": clause.added_by_person, "follows": board_rule and clause.pk in follows,
             "rule_url": rule_start["url"] if rule_start and rule_start["clause_id"] == clause.pk else ""}
            for mark, clause in _kept(copy)]
    return {
        "size_differs": differs,
        "edition": edition and (edition.found if edition.confirmed else edition.entered),
        "approved_by": person_names.shown(copy.approved_by), "approved_at": copy.approved_at, "file_name": copy.file.name,
        "document_url": reverse("constitution_document", args=[org]), "rows": rows,
        "left_out": list(copy.clauses.exclude(left_out_note="").values_list("number", "left_out_note")),
        "rule_url": reverse("organisation_law_version", args=[org, rule_binding(org), 1]) if board_rule else "",
    }


@personal_response
@login_required(login_url="login")
@require_safe
def document(request, org):
    # The original file, for the organisation's members. It is sent as a download and never shown inside an
    # INTEVIA page; INTEVIA does not open it again.
    try:
        library_laws.our_laws(credential=request.user, organism_uuid=org)
    except library_laws.LawReadUnavailable:
        return render(request, "core/organisation_unavailable.html", {"refused_submission": False}, status=404)
    copy = models.ConstitutionImport.objects.filter(
        living_organism__organism_id=org, approved_at__isnull=False).order_by("-approved_at", "-pk").first()
    if copy is None:
        return render(request, "core/organisation_unavailable.html", {"refused_submission": False}, status=404)
    original = copy.file
    response = HttpResponse(bytes(original.content), content_type=_KINDS[original.kind])
    safe = re.sub(r"[^A-Za-z0-9._-]+", "_", original.name)[:120] or "constitution"
    response["Content-Disposition"] = f'attachment; filename="{safe}"'
    response["X-Content-Type-Options"] = "nosniff"
    response["Content-Security-Policy"] = "default-src 'none'; sandbox"
    return response

"""After Birth, record the governing document from the answers kept at Germinate, once."""

import json
import logging
from uuid import uuid5

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.shortcuts import redirect, render
from django.views.decorators.http import require_http_methods

from core import models
from core.cache import personal_response
from core.founding import answers, press, progress
from src.intevia.services import law_acts, library_laws, library_policy

log = logging.getLogger(__name__)
BUTTON = "Record your governing document"
NOT_RECORDED = "Its governing document is not recorded yet. Nothing is lost."
BEFORE_BIRTH = "The governing document is recorded after Birth. Nothing has changed."
NOTHING_KEPT = "No governing document was given for this organisation. Nothing has changed."
FAILURE = "We could not record the governing document. Nothing is lost. Please try again."
# Said when the record could not be read after the adoption was tried. Recorded or not is never guessed.
UNCONFIRMED = ("We could not confirm whether your governing document is recorded. Nothing is lost. "
               "Go back to see what is recorded before you press again.")
# After Birth or a press, the adoption answered yes and the record could not be read back. The next page is told,
# so that it does not say "not recorded yet" straight after "could not confirm" (direction 155).
STILL_UNCONFIRMED = ("We could not confirm whether its governing document is recorded. Nothing is lost. "
                     "The button checks first, and records the document only if it is missing.")
FLOOR = 3


def _unsure_key(organisation):
    return f"governing-document-unconfirmed:{organisation.organism_id}"


def carry_unconfirmed(request, organisation, unsure):
    """Keep, or clear, what the last press knew: the document may be recorded, and INTEVIA could not confirm it."""
    if unsure:
        request.session[_unsure_key(organisation)] = True
    else:
        request.session.pop(_unsure_key(organisation), None)


def carried_unconfirmed(request, organisation):
    return bool(request.session.get(_unsure_key(organisation)))


class DocumentRefused(Exception):
    pass


def _names(organisation):
    # The same names on every press, so a repeat is answered from the first and records nothing more.
    base = organisation.organism_id
    made = {part: uuid5(base, "founding-governing-document:" + part)
            for part in ("draft", "publication", "binding", "adoption")}
    made["reference"] = "constitution-" + base.hex
    return made


def wording(kept, board):
    """The Article's text. The document's own date is part of the wording, apart from when the law takes effect."""
    if board:
        # The Board reader takes its smallest and largest number from this one document.
        return json.dumps({"title": kept.document_title, "date": kept.document_date.isoformat(),
                           "board_makeup": {"minimum": kept.smallest_board, "maximum": kept.board_seats}})
    day = kept.document_date
    return f"# {kept.document_title}\n\nDated {day.day} {day:%B %Y}."


def recorded(credential, organisation):
    binding = _names(organisation)["binding"]
    laws = library_laws.our_laws(credential=credential, organism_uuid=organisation.organism_id)["laws"]
    return any(not row["inherited"] and row["binding"] == binding for row in laws)


def owed(credential, organisation):
    """True when the organisation is born, answers were kept, and the document is not on the record."""
    return answers.kept(organisation) is not None and not recorded(credential, organisation)


def record(credential, person, organisation):
    """Publish and adopt the kept answers by the two existing acts. Returns False when already recorded."""
    kept = answers.kept(organisation)
    if organisation.founder_identity_id != person.pk or kept is None:
        raise DocumentRefused(NOTHING_KEPT)
    if progress.read(organisation)["next"] != progress.BORN:
        raise DocumentRefused(BEFORE_BIRTH)
    if recorded(credential, organisation):
        return False
    if not kept.agreed_by:
        # Kept before Germinate asked who agreed it. The founder says so first; it is never answered for them.
        raise DocumentRefused(answers.AGREED)
    names = _names(organisation)
    scope = dict(credential=credential, organism_uuid=organisation.organism_id)
    board = (kept.smallest_board is not None and kept.smallest_board >= FLOOR and models.Circle.objects.filter(
        parent_organism=organisation, kind="GOVERNANCE").exists())
    version = library_policy.draft_own_document(
        **scope, route="COORDINATOR_ROUTE", request_uuid=names["draft"], resource_reference=names["reference"],
        content=wording(kept, board), agreed_by=kept.agreed_by, agreed_on=kept.document_date,
        agreed_resolution=kept.agreed_resolution)
    library_policy.publish_policy(**scope, route="COORDINATOR_ROUTE", version_id=version.pk,
                                  request_uuid=names["publication"])
    receipt = law_acts.OrganismLawService().adopt_law(law_acts.AdoptLawCommand(
        credential=credential, idempotency_key=names["adoption"].hex,
        request_reference="law:" + names["adoption"].hex,
        proposal=law_acts.LawProposal(
            organism=organisation.organism_id, resource=names["reference"], proposal=names["binding"],
            law_class="ARTICLE", operation="ADOPT", intent="ADOPT", version=1)))
    if receipt.status != "ADOPT":
        log.warning("Governing document adoption refused. %s", receipt.message)
        raise DocumentRefused(FAILURE)
    if not recorded(credential, organisation):
        # The adoption answered that it was made. A read that does not show it yet is not a failure.
        log.error("Governing document adopted but not read back.")
        raise DocumentRefused(UNCONFIRMED)
    return True


@personal_response
@login_required(login_url="login")
@require_http_methods(["POST"])
def record_document(request, org):
    organisation = models.LivingOrganism.objects.filter(
        organism_id=org, founder_identity=request.intevia_identity).first()
    if organisation is None:
        log.warning("Record governing document refused. Not this person's organisation.")
        return render(request, "core/organisation_unavailable.html", {"refused_submission": True}, status=404)
    try:
        # The same hold as the Birthing pages: Birth records this document itself, straight after the birth.
        with press.hold(organisation):
            _press(request, organisation)
    except press.Taken:
        return press.busy(request, "Record governing document")
    return redirect("founding-continue", org=org)


def _press(request, organisation):
    try:
        if answers.unanswered(organisation) and request.POST.get("agreed"):
            answers.say_who_agreed(request.intevia_identity, organisation, request.POST["agreed"])
        made = record(request.user, request.intevia_identity, organisation)
        carry_unconfirmed(request, organisation, False)
        if made:
            messages.success(request, "Your governing document is recorded.")
        from core.founding import constitution_words
        constitution_words.record_quietly(request.user, request.intevia_identity, organisation)
    except answers.AnswersRefused as exc:
        messages.error(request, str(exc))
    except DocumentRefused as exc:
        log.warning("Record governing document refused. %s", exc)
        if str(exc) == UNCONFIRMED:
            carry_unconfirmed(request, organisation, True)
            messages.warning(request, UNCONFIRMED)
        else:
            messages.error(request, str(exc))
    except Exception as exc:
        # Refusal and driver errors can contain private parameters.
        log.error("Record governing document failed. %s", type(exc).__name__)
        # The reply can be lost just after the adoption. The record is read before saying it was not recorded.
        try:
            done = recorded(request.user, organisation)
        except Exception as unread:
            log.error("Governing document could not be read back. %s", type(unread).__name__)
            done = None
        if done:
            messages.success(request, "Your governing document is recorded.")
        elif done is None:
            messages.warning(request, UNCONFIRMED)
        else:
            messages.error(request, FAILURE)

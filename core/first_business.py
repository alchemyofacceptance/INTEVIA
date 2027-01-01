# The Board's first business (direction 751, the plan of 742, captures APC, APD and APE).
# An organisation that read its constitution from a file confirms it, with its rules, before its Board decides anything else.
# The wait ends with that first vote, carried or not. It also ends by itself, so that nobody is held for ever.
from datetime import timedelta

from django.urls import reverse

from core import models

CODE = "CQ_FIRST_BUSINESS"
HELD = "Other motions wait until your Board's first vote, which confirms its constitution and its rules, has ended."
# If nobody asks the Board, the wait ends after as many days as a vote usually lasts.
WAIT_DAYS = 7


def _first_votes(organisation):
    # The Topics that put the imported constitution itself to the Board, as migration 0420 knows them, and how each stands.
    from core import board_confirmation
    from src.intevia.services import discussion
    threads = [row["thread_uuid"] for row in discussion._rows(
        """SELECT DISTINCT item.thread_uuid FROM public.core_boardconfirmationitem item
           JOIN public.core_livingorganism lo ON lo.id=item.living_organism_id
           JOIN public.core_libraryresource r ON r.id=item.resource_id
           JOIN public.core_organismlawbinding law ON law.organism_id=lo.id
             AND law.resource_id=r.id AND law.version_id=item.version_id AND law.law_class='ARTICLE'
           WHERE lo.id=%s AND r.resource_id='constitution-words-'||replace(lo.organism_id::text,'-','')""",
        [organisation.pk])]
    return board_confirmation.rounds_of(threads) if threads else []


def standing(organisation):
    # None where nothing waits: no constitution read from a file, no open Board, a first vote that has ended, or the days gone by.
    from django.conf import settings
    from core.founding import constitution_import
    from src.intevia.services.clock import database_now
    # On wherever reading a constitution from its file is open. Only the tests' own settings can name it apart.
    if not getattr(settings, "INTEVIA_FIRST_BUSINESS", settings.INTEVIA_CONSTITUTION_IMPORT_OPEN):
        return None
    if organisation.platform_root or constitution_import.approved(organisation) is None:
        return None
    board = models.Circle.objects.filter(parent_organism=organisation, kind="GOVERNANCE", state="ACTIVE").first()
    if board is None:
        return None
    rounds = _first_votes(organisation)
    if any(row["result"] for row in rounds):
        return None
    if rounds:
        return {"state": "VOTING", "board": board, "thread": rounds[-1]["thread"]}
    opened = models.CircleStateEvent.objects.filter(circle=board, resulting_state="ACTIVE").order_by("-sequence").first()
    until = opened.effective_at + timedelta(days=WAIT_DAYS) if opened else None
    if until is None or database_now() >= until:
        return None
    return {"state": "NOT_ASKED", "board": board, "until": until}


def _exempt(organisation, thread_uuid, attachment):
    # The first vote itself, a check of the rules, the filling of an empty seat and the choice of who leads do not wait.
    from core import board_confirmation
    from src.intevia.services import discussion
    org = organisation.organism_id
    asked = len(board_confirmation.askings(org))
    if thread_uuid in {board_confirmation._thread(org, number) for number in range(1, asked + 2)}:
        return True
    if isinstance(attachment, dict) and attachment.get("kind") == "ELECTION":
        return True
    if models.BoardVoteSubject.objects.filter(thread_uuid=thread_uuid, living_organism=organisation, act="fill").exists():
        return True
    if models.ReviewRuleVote.objects.filter(thread_uuid=thread_uuid).exists():
        return True
    return bool(discussion._rows("SELECT 1 FROM public.core_chairappointmentvote WHERE thread_uuid=%s", [thread_uuid]))


def hold(organism_uuid, circle_uuid, thread_uuid, attachment=None):
    # Called where every motion is put to a vote. It refuses a Board's other motion while its first vote has not ended.
    from src.intevia.services import cq
    if circle_uuid is None:
        return
    organisation = models.LivingOrganism.objects.filter(organism_id=organism_uuid).first()
    held = standing(organisation) if organisation else None
    if held is None or held["board"].circle_uuid != circle_uuid or _exempt(organisation, thread_uuid, attachment):
        return
    raise cq.CQRefused(CODE)


def link(organism_uuid):
    # Where the page that says why sends its reader: the first vote, or the Board's page while nobody has asked.
    organisation = models.LivingOrganism.objects.filter(organism_id=organism_uuid).first()
    held = standing(organisation) if organisation else None
    if held is None:
        return None
    if held["state"] == "VOTING":
        return (reverse("discussion_topic", args=(organism_uuid, held["board"].circle_uuid, held["thread"])) + "#vote",
                "Open the Board's first vote")
    return reverse("organisation_laws", args=[organism_uuid]), "Read the constitution that waits"


def home(request):
    # For the Organisation Coordinator: one row for each organisation whose Board has not been asked yet. It goes once they ask.
    from core import board_confirmation, support_look
    person = getattr(request, "intevia_identity", None)
    rows = []
    if person is None:
        return rows
    members = models.OrganismMembership.objects.filter(identity=person, living_organism__platform_root=False).select_related(
        "living_organism")
    for membership in members:
        organisation = membership.living_organism
        held = standing(organisation)
        org = organisation.organism_id
        if held and held["state"] == "NOT_ASKED" and board_confirmation.may_ask(request.user, org) and board_confirmation.waiting(org):
            rows.append({"url": reverse("organisation_laws", args=[org]),
                         "label": "Ask your Board to confirm its constitution and its rules",
                         "line": f"Its other motions wait until {held['until'].day} {held['until']:%B %Y}, or until this first vote has ended.",
                         "organisation": support_look.organisation_name(organisation)})
    return rows

"""On a real database: voting switched on with the constitution's rules, the page for a member, and the resolution kept."""
import json
import re
from datetime import date
from types import SimpleNamespace

from django.db import connection
from django.test import TransactionTestCase, override_settings
from django.urls import reverse

from core import models, voting_rules
from core.founding import constitution_words, governing_document as document
from src.intevia.services import cq, law_acts, library_policy
from src.intevia.services.clock import database_now
from tests import cq_authority_support as board_support
from tests import test_law_acts as law
from tests.test_uc1_office_page import signed_in

QUORUM = "The quorum is four trustees"


def terms_of(key, said, number, heading="Proceedings of trustees"):
    clause = SimpleNamespace(number=number, heading=heading, left_out_note="")
    return SimpleNamespace(pk=1, key=key, label="Majorities", found=said, entered="", confirmed=True, quote=said, clause=clause)


def motions_free_change(scope, predecessor, changes):
    """A settings change sent straight to main, as a page would send it."""
    from uuid import uuid4
    return cq.change_settings(**scope, request_uuid=uuid4(), predecessor=predecessor, changes=changes)


def yes_to_every_suggestion(lo, person):
    """The founder reads each rule beside its whole clause and presses "Yes, this is our rule" (direction 196).

    For fixtures whose clause INTEVIA reads right. A line INTEVIA asks about has no suggestion to say yes to:
    such a test says its own rule with voting_rules.say.
    """
    for (body, line), made in voting_rules.suggested(lo).items():
        assert made["rule"] is not None, (body, line, made["ask"])
        voting_rules.say(lo, person, body, line, made["rule"], made["clauses"][0] if made["clauses"] else None)


def switch_voting_on(client, lo, page=None):
    """The Organisation Coordinator reads the Board's page, or the one they opened earlier, and presses "Switch voting on"."""
    board = models.Circle.objects.get(parent_organism=lo, kind="GOVERNANCE")
    page = page or client.get(reverse("circle_page", args=[lo.organism_id, board.circle_uuid]))
    shown = re.search(r'name="shown" value="([0-9a-f]*)"', page.content.decode())
    return client.post(reverse("board_voting_on", args=[lo.organism_id]), {"shown": shown[1] if shown else ""}, follow=True)


def board_with_a_confirmed_constitution(quorum=QUORUM):
    """A Board of three, and an approved copy whose clause 15 gives the trustees' quorum, with its words on the record.

    The constitution's words are recorded while the founder is the only member, as Birth does it, and the other
    two trustees are seated afterwards (Alpha-9's finding on the review's fixture, commission 145).
    """
    lo, founder = law.ordinary_birth(offering_choice="FREE", board_seats=3)
    scope = {"credential": founder.credential, "organism_uuid": lo.organism_id}
    board = models.Circle.objects.get(parent_organism=lo, kind="GOVERNANCE")
    now = database_now()
    kept = models.ConstitutionFile.objects.create(living_organism=lo, sha256="0" * 64, name="our-constitution.pdf", kind="pdf",
                                                  size=1, content=b"%", added_at=now, added_by=founder)
    copy = models.ConstitutionImport.objects.create(living_organism=lo, file=kept, jurisdiction="ENGLAND_AND_WALES",
                                                    title="Our constitution", read_at=now, approved_at=now, approved_by=founder)
    clause = models.ConstitutionClause.objects.create(reading=copy, position=1, number="15", heading="Proceedings of trustees",
                                                      words=quorum + ".", checked=True)
    models.ConstitutionFact.objects.create(reading=copy, clause=clause, key="quorum", label="Quorum", found=quorum, quote=quorum,
                                           confirmed=True)
    # The same three acts by which Birth records the copy's words as the constitution.
    made = constitution_words.names(lo.organism_id)
    version = library_policy.draft_own_document(
        **scope, route="COORDINATOR_ROUTE", request_uuid=made["draft"], resource_reference=made["reference"],
        content="[#15] Proceedings of trustees\n" + quorum + ".", agreed_by="MEMBERS", agreed_on=date(2019, 5, 1))
    library_policy.publish_policy(**scope, route="COORDINATOR_ROUTE", version_id=version.pk, request_uuid=made["publication"])
    receipt = law_acts.OrganismLawService().adopt_law(law_acts.AdoptLawCommand(
        credential=scope["credential"], idempotency_key=made["adoption"].hex, request_reference="law:" + made["adoption"].hex,
        proposal=law_acts.LawProposal(organism=lo.organism_id, resource=made["reference"], proposal=made["binding"],
                                      law_class="ARTICLE", operation="ADOPT", intent="ADOPT", version=1)))
    assert receipt.status == "ADOPT", receipt.message
    people = [founder] + [board_support.seat_trustee(lo, founder, board, number) for number in (1, 2)]
    return lo, scope, people, board


@override_settings(ALLOWED_HOSTS=["testserver"])
class VotingRulesOnTheRecordTests(TransactionTestCase):
    def test_switching_voting_on_records_the_constitutions_quorum_with_its_clause(self):
        """Direction 148 box 3: one press switches voting on and main then holds "at least 4" for the Board, cited to clause 15."""
        lo, scope, people, board = board_with_a_confirmed_constitution()
        self.assertFalse(cq.settings(**scope)["settings"]["enabled"], "The fixture must start with voting off.")
        yes_to_every_suggestion(lo, people[0])
        pressed = switch_voting_on(signed_in(people[0]), lo)
        self.assertContains(pressed, "How your organisation votes is recorded from your constitution.")
        settings = cq.settings(**scope)["settings"]
        self.assertTrue(settings["enabled"])
        self.assertEqual([(law["provision"], law["body"], law["setting"], law["value"]) for law in settings["provisions"]], [
            ("15", str(board.circle_uuid), "CQPT", {"quorum_form": "ABSOLUTE", "quorum_value": 4, "waive_minimum": False})])
        page = signed_in(people[0]).get(reverse("voting_rules", args=[lo.organism_id]))
        self.assertContains(page, "At least 4 people")
        self.assertContains(page, "Constitution, clause 15")
        self.assertContains(page, "Your constitution sets this. Change the clause first.")

    def test_two_trustees_or_one_third_whichever_is_greater_is_recorded_and_said(self):
        """Direction 172: the Charity Commission's model quorum. The Coordinator's press records the number and the
        share as two rules of clause 15, and the page says it as a person would. The share alone is refused."""
        greater = "The quorum is two trustees, or the number nearest to one third of the trustees, whichever is greater"
        lo, scope, people, board = board_with_a_confirmed_constitution(greater)
        yes_to_every_suggestion(lo, people[0])
        before = cq.settings(**scope)
        rules = voting_rules.changes(people[0].credential, lo, board.circle_uuid, before["settings"])["provisions"]
        with self.assertRaises(cq.CQRefused) as refused:
            motions_free_change(scope, before["version"], {"provisions": [law for law in rules if law["setting"] == "CQPT_SHARE"]})
        self.assertEqual(refused.exception.code, "CQ_LAW")
        pressed = switch_voting_on(signed_in(people[0]), lo)
        self.assertContains(pressed, "How your organisation votes is recorded from your constitution.")
        held = cq.settings(**scope)
        share = {"quorum_share_numerator": 1, "quorum_share_denominator": 3, "quorum_share_rounding": "NEAREST"}
        self.assertEqual(sorted((law["setting"], json.dumps(law["value"], sort_keys=True)) for law in held["settings"]["provisions"]), [
            ("CQPT", json.dumps({"quorum_form": "ABSOLUTE", "quorum_value": 2, "waive_minimum": True}, sort_keys=True)),
            ("CQPT_SHARE", json.dumps(share, sort_keys=True))])
        page = signed_in(people[1]).get(reverse("voting_rules", args=[lo.organism_id]))
        self.assertContains(page, "At least 2 trustees, or one third of them, to the nearest whole person, whichever is greater.")

    def test_a_member_who_is_no_trustee_reads_how_the_organisation_votes(self):
        """Direction 148 box 3: the page opens for an ordinary member and shows the members' rules, before voting is on."""
        lo, scope, people, board = board_with_a_confirmed_constitution()
        member = signed_in(law.add_member(lo))
        page = member.get(reverse("voting_rules", args=[lo.organism_id]))
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "How your organisation votes")
        self.assertContains(page, "When the members vote")
        self.assertContains(page, "Voting is not switched on yet.")


@override_settings(ALLOWED_HOSTS=["testserver"])
class ResolutionOnTheRecordTests(TransactionTestCase):
    def test_the_resolution_the_founder_names_reaches_the_record_and_the_page(self):
        """Direction 148 box 3: the resolution kept at Step 2 is on the version's own record and under "How it was agreed"."""
        lo, founder = law.ordinary_birth(offering_choice="FREE", board_seats=0, board_minimum=None)
        named = "Special resolution 2, annual general meeting"
        models.FoundingAnswers.objects.create(living_organism=lo, document_title="Alder Beck Constitution",
                                              document_date=date(2024, 3, 5), agreed_by="MEMBERS", agreed_resolution=named)
        client = signed_in(founder)
        client.post(reverse("founding-record-document", args=[lo.organism_id]))
        with connection.cursor() as cursor:
            cursor.execute("SELECT agreed_resolution FROM public.core_libpolicyversion WHERE organism_id=%s AND origin='OWN_DOCUMENT'",
                           [lo.pk])
            self.assertEqual([row[0] for row in cursor.fetchall()], [named])
        page = client.get(reverse("organisation_law_version", args=[lo.organism_id, document._names(lo)["binding"], 1]))
        self.assertContains(page, "<dt>Resolution</dt><dd>Special resolution 2, annual general meeting</dd>")


class CountedFromAllTheTrusteesTests(TransactionTestCase):
    def test_two_thirds_of_the_trustees_counts_a_trustee_who_does_not_vote(self):
        """Direction 155: of five trustees, three in favour and two silent is not two thirds of the trustees; four in favour is."""
        reading = voting_rules.read([terms_of("majority", "a two-thirds majority of the trustees", "15")])
        rules = dict(voting_rules.USUAL_VALUES, waive_minimum=False)
        for line in ("carried", "base"):
            rules.update(reading["found"][("BOARD", line)]["value"])
        self.assertEqual(rules["threshold_base"], "ELIGIBLE")

        def counted(in_favour):
            with connection.cursor() as cursor:
                cursor.execute("SELECT public.cq_count_decision(%s::jsonb,5,%s,0,0)->>'kind'", [json.dumps(rules), in_favour])
                return cursor.fetchone()[0]

        self.assertNotEqual(counted(3), "QUALIFIED")
        self.assertEqual(counted(4), "QUALIFIED")

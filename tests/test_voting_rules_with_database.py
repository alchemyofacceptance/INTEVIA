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
    outside_answer(lo, person)
    for (body, line), made in voting_rules.suggested(lo).items():
        assert made["rule"] is not None, (body, line, made["ask"])
        voting_rules.say(lo, person, body, line, made["rule"], made["clauses"][0] if made["clauses"] else None)


def outside_answer(lo, person):
    """Give the Board an explicit answer for fixtures testing the other rules."""
    from core import essential_answers
    panel = essential_answers.panel(lo)
    if panel and not panel["saved"]:
        essential_answers.save(lo, person, panel, dict(mark=panel["mark"], members="YES", abstain="NO", participates="SILENT"))
    models.VotingRuleCheck.objects.get_or_create(living_organism=lo, body="BOARD", line="outside",
                                                 defaults={"checked_by": person, "rule": {"answer": "SILENT"}})


def switch_voting_on(client, lo, page=None):
    """The Organisation Coordinator reads the Board's page, or the one they opened earlier, and presses "Switch voting on"."""
    outside_answer(lo, lo.founder_identity)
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

    def test_a_rule_main_refuses_is_told_to_support_and_the_person_is_shown_how_to_ask(self):
        """C1-1821: voting stays off, the Coordinator reads the refusal and "Ask INTEVIA Support", and Support holds one fault naming the rule and clause 15 with no words of the constitution."""
        from unittest import mock
        lo, scope, people, board = board_with_a_confirmed_constitution()
        # Every line is said first (direction 196): only a checked rule is sent, and only a sent rule can be refused.
        yes_to_every_suggestion(lo, people[0])
        with mock.patch.object(cq, "change_settings", side_effect=cq.CQRefused("CQ_SETTINGS_INPUT")):
            pressed = switch_voting_on(signed_in(people[0]), lo)
        self.assertFalse(cq.settings(**scope)["settings"]["enabled"])
        self.assertContains(pressed, "Voting is not switched on.")
        # The link carries the reference of this very refusal, which Support gave when it was told (direction 188).
        self.assertRegex(pressed.content.decode(),
                         '<a href="' + reverse("support_ask") + r'\?from=voting&amp;about=[^"]+">Ask INTEVIA Support</a>')
        # One card for the whole refusal, a sentence to a paragraph, and not a card for each line (ruling EM1).
        self.assertEqual(pressed.content.decode().count('<aside class="notice error"'), 1)
        self.assertContains(pressed, "<p>Clause 15, for the Board: how many must take part, at least 4 people.</p>", html=True)
        known = models.SupportFault.objects.get()
        self.assertEqual(known.times.get().facts, {"The rule": "How many must take part, the Board", "Clause": "15",
                                                   "Main's reason": "CQ_SETTINGS_INPUT"})
        self.assertNotIn("four trustees", json.dumps(known.times.get().facts) + known.key + known.title + known.cause)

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

    def test_a_share_nobody_said_how_to_round_is_asked_after_birth_and_intevia_never_chooses(self):
        """C1-1835: the clause gives two trustees or one third and no rounding, and Birth never asked. The Coordinator is asked on How your organisation votes; another trustee is told who can say; the answer is kept and shown."""
        silent = "The quorum is two trustees or one third of the trustees, whichever is the greater"
        lo, scope, people, board = board_with_a_confirmed_constitution(quorum=silent)
        page, press = reverse("voting_rules", args=[lo.organism_id]), reverse("voting_rules_rounding", args=[lo.organism_id])
        fact = models.ConstitutionFact.objects.get(reading__living_organism=lo, key="quorum")
        asked = signed_in(people[0]).get(page)
        self.assertContains(asked, "How is the share in clause 15 rounded?")
        self.assertContains(asked, f'name="round-{fact.pk}"')
        told = signed_in(people[2]).get(page)
        self.assertContains(told, "Your Organisation Coordinator can say, on this page.")
        self.assertNotContains(told, f'name="round-{fact.pk}"')
        self.assertIsNone(voting_rules.read(voting_rules.answered(lo), voting_rules.chosen(lo))["found"].get(("BOARD", "share")), "INTEVIA does not choose.")
        # Another trustee cannot answer, and an empty answer chooses nothing.
        self.assertEqual(signed_in(people[2]).post(press, {f"round-{fact.pk}": "UP"}).status_code, 404)
        self.assertContains(signed_in(people[0]).post(press, {}, follow=True), voting_rules.ROUNDING_NOT_KEPT)
        self.assertFalse(models.VotingRuleChoice.objects.exclude(rounding="").exists())
        kept = signed_in(people[0]).post(press, {f"round-{fact.pk}": "UP"}, follow=True)
        self.assertContains(kept, "Recorded. INTEVIA now reads clause 15 with the share rounded up")
        self.assertNotContains(kept, "How is the share in clause 15 rounded?")
        self.assertEqual(voting_rules.read(voting_rules.answered(lo), voting_rules.chosen(lo))["found"][("BOARD", "share")]["value"][
                             "quorum_share_rounding"], "UP")

    def share_to_round(self):
        """A share nobody has said how to round, and a trustee who is a second Organisation Coordinator."""
        from tests import ilc_entry_support
        lo, scope, people, board = board_with_a_confirmed_constitution(
            quorum="The quorum is two trustees or one third of the trustees, whichever is the greater")
        ilc_entry_support.appoint_coordinator(lo, people[0], people[1])
        fact = models.ConstitutionFact.objects.get(reading__living_organism=lo, key="quorum")
        return lo, people, fact, reverse("voting_rules_rounding", args=[lo.organism_id])

    def end_office(self, lo, founder, person):
        """Main's own command ends the office, on a connection of its own."""
        from django.db import connections
        from tests import test_sr_office_actions
        try:
            sample = test_sr_office_actions.SROfficeActionTests()
            sample.actor, sample.organism = founder, lo
            office = models.ContextualRoleAssignment.objects.get(membership__living_organism=lo, membership__identity=person,
                                                                 role_definition__code="COORDINATOR", circle=None, state="ACTIVE")
            board_support.OrganismRoleService(authority=board_support.authority(), clock=board_support.support.database_now) \
                .transition_assignment(sample._transition_command(office, "END", person))
        finally:
            connections.close_all()

    def test_a_coordinator_whose_office_has_just_ended_records_no_rounding(self):
        """Direction 325, finding 45, on two connections: the office ends after the page checked it and before the answer is written."""
        from concurrent.futures import ThreadPoolExecutor
        from unittest.mock import patch
        lo, people, fact, press = self.share_to_round()
        take, reader = voting_rules.taking_turns, signed_in(people[1])

        def ends_first(organisation):
            with ThreadPoolExecutor(1) as other:
                other.submit(self.end_office, lo, people[0], people[1]).result(30)
            return take(organisation)

        with patch.object(voting_rules, "taking_turns", ends_first):
            told = reader.post(press, {f"round-{fact.pk}": "UP"})
        self.assertFalse(models.VotingRuleChoice.objects.filter(fact=fact).exists(), "Nothing is written.")
        self.assertEqual(told.status_code, 404)

    def test_an_office_cannot_end_between_the_check_and_the_write(self):
        """Direction 325, finding 45, on two connections: the end of the office waits until the answer is written."""
        from concurrent.futures import ThreadPoolExecutor, TimeoutError
        from unittest.mock import patch
        lo, people, fact, press = self.share_to_round()
        keep, reader, waited = voting_rules.keep_rounding, signed_in(people[1]), []
        with ThreadPoolExecutor(1) as other:
            def while_writing(*args):
                ending = other.submit(self.end_office, lo, people[0], people[1])
                try:
                    ending.result(2)
                except TimeoutError:
                    waited.append(ending)
                return keep(*args)

            with patch.object(voting_rules, "keep_rounding", while_writing):
                self.assertEqual(reader.post(press, {f"round-{fact.pk}": "UP"}).status_code, 302)
            self.assertEqual(len(waited), 1, "The office ended while the answer was being written.")
            waited[0].result(30)
        self.assertEqual(models.VotingRuleChoice.objects.get(fact=fact).rounding, "UP")
        self.assertEqual(reader.post(press, {f"round-{fact.pk}": "DOWN"}).status_code, 404)

    def quarter_to_round(self):
        """A share that can fall on exactly half a person, a second Organisation Coordinator, and their two browsers."""
        lo, people, fact, press = self.share_to_round()
        fact.found = fact.quote = "The quorum is two trustees or one quarter of the trustees, whichever is the greater"
        fact.save()
        return lo, people, fact, press, [signed_in(person) for person in people]

    def test_nearest_is_not_offered_or_taken_where_a_share_can_fall_on_half_a_person(self):
        """Direction 350, finding 75. The page offers up and down, says why in one sentence, and a press of "nearest" keeps nothing."""
        lo, people, fact, press, browsers = self.quarter_to_round()
        why = "“Nearest” is not offered, because this share can fall on exactly half a person."
        page = browsers[0].get(reverse("voting_rules", args=[lo.organism_id]))
        self.assertEqual(re.findall(rf'name="round-{fact.pk}" value="([A-Z]+)"', page.content.decode()), ["UP", "DOWN"])
        self.assertContains(page, why)
        told = browsers[0].post(press, {f"round-{fact.pk}": "NEAREST"}, follow=True)
        self.assertContains(told, why + " Nothing was recorded.")
        self.assertFalse(models.VotingRuleChoice.objects.filter(fact=fact).exists())

    def test_a_page_drawn_before_an_answer_does_not_write_over_it(self):
        """Direction 350, finding 75. The second Coordinator is shown the first answer, with its speaker and day."""
        lo, people, fact, press, (first, second, _) = self.quarter_to_round()
        self.assertContains(second.get(reverse("voting_rules", args=[lo.organism_id])), f'name="round-{fact.pk}"')
        first.post(press, {f"round-{fact.pk}": "UP"})
        kept = models.VotingRuleChoice.objects.get(fact=fact)
        told = second.post(press, {f"round-{fact.pk}": "DOWN"}, follow=True)
        row, day = models.VotingRuleChoice.objects.get(fact=fact), f"{kept.rounding_at.day} {kept.rounding_at:%B %Y}"
        self.assertEqual((row.rounding, row.rounding_by, row.rounding_at), ("UP", people[0], kept.rounding_at))
        self.assertContains(told, f"Nothing was recorded, because {people[0].display_name} said on {day} that the share in "
                                  "clause 15 is rounded up.")

    def test_an_answer_that_could_not_be_used_is_not_written_over_by_an_older_page(self):
        """Direction 350, finding 75. A "nearest" kept before this release is still asked about. Only a page that showed it completes it."""
        lo, people, fact, press, (_, second, _) = self.quarter_to_round()
        voting_rules._keep_answer(fact.pk, "rounding", "NEAREST", people[0])
        second.post(press, {f"round-{fact.pk}": "DOWN"})
        self.assertEqual(models.VotingRuleChoice.objects.get(fact=fact).rounding, "NEAREST")
        page = second.get(reverse("voting_rules", args=[lo.organism_id])).content.decode()
        seen = re.search(rf'name="seen-{fact.pk}" value="([^"]+)"', page)[1]
        second.post(press, {f"round-{fact.pk}": "DOWN", f"seen-{fact.pk}": seen})
        self.assertEqual(models.VotingRuleChoice.objects.get(fact=fact).rounding, "DOWN")

    def test_a_cut_name_stays_cut_beside_what_was_said_about_a_clause(self):
        """Direction 350, finding 72. Both answers of one clause name their speakers as every other page does."""
        from src.intevia.services.person_names import FORMER_MEMBER
        lo, people, fact = self.old_row_with_both_answers()
        models.VotingRuleChoice.objects.filter(pk=fact.pk).update(whose_unnamed=False, rounding_unnamed=False, rounding_by=people[1])
        for person in people[:2]:
            # Owner power, named (item 121): no service cuts a name yet, so the row is removed directly.
            with connection.cursor() as cursor:
                cursor.execute("DELETE FROM public.core_identityresolution WHERE identity_id=%s", [person.pk])
        self.assertEqual([line.count(f"Said by {FORMER_MEMBER} on ") for line in voting_rules.chosen_lines(lo)], [1, 1])

    def old_row_with_both_answers(self):
        """As migration 0258 leaves a row that held both answers and one name (finding 56)."""
        lo, people, fact, press = self.share_to_round()
        fact.found = fact.quote = "The quorum is two or one third, whichever is the greater"
        fact.save()
        fact.clause.heading = "Proceedings"
        fact.clause.save()
        voting_rules.keep(lo, people[0], {f"whose-{fact.pk}": "MEMBERS"})
        voting_rules._keep_answer(fact.pk, "rounding", "UP", people[0])
        models.VotingRuleChoice.objects.filter(pk=fact.pk).update(whose_unnamed=True, rounding_unnamed=True)
        return lo, people, fact

    def test_an_old_answer_whose_speaker_cannot_be_known_names_nobody(self):
        """56. Both answers are said, and neither is credited to a person."""
        lo, people, fact = self.old_row_with_both_answers()
        lines = voting_rules.chosen_lines(lo)
        self.assertEqual([line.partition(". ")[2] for line in lines], [voting_rules.SAID_BEFORE_NAMES] * 2)

    def test_a_new_answer_on_an_old_row_credits_that_answer_alone(self):
        """56. The other answer of the row stays credited to nobody."""
        lo, people, fact = self.old_row_with_both_answers()
        voting_rules._keep_answer(fact.pk, "rounding", "DOWN", people[1])
        whose, rounding = voting_rules.chosen_lines(lo)
        self.assertTrue(whose.endswith(voting_rules.SAID_BEFORE_NAMES), whose)
        name = people[1].display_name
        self.assertIn(f"Said by {name} on ", rounding)

    def test_two_answers_about_one_clause_keep_two_people_and_two_dates(self):
        """Direction 325, finding 44: the founder says whose rule it is, and another Coordinator later says how the share is rounded."""
        lo, people, fact, press = self.share_to_round()
        fact.found = fact.quote = "The quorum is two or one third, whichever is the greater"
        fact.save()
        fact.clause.heading = "Proceedings"
        fact.clause.save()
        founder, other = people[0], people[1]
        voting_rules.keep(lo, founder, {f"whose-{fact.pk}": "MEMBERS"})
        self.assertEqual(signed_in(other).post(press, {f"round-{fact.pk}": "UP"}).status_code, 302)
        whose, rounding = voting_rules.chosen_lines(lo)
        name = {person: person.display_name for person in (founder, other)}
        self.assertIn(f"is taken as the members’ rule. Said by {name[founder]} on ", whose)
        self.assertIn(f"the share is rounded up. Said by {name[other]} on ", rounding)
        row = models.VotingRuleChoice.objects.get(fact=fact)
        self.assertLess(row.whose_at, row.rounding_at)
        models.VotingRuleChoice.objects.filter(pk=fact.pk).update(whose_at=row.whose_at.replace(year=2020, month=2, day=3))
        self.assertContains(signed_in(people[2]).get(reverse("voting_rules", args=[lo.organism_id])),
                            f"Said by {name[founder]} on 3 February 2020.")

    def test_a_general_meeting_is_not_a_members_discussion_rule(self):
        """A general meeting supplies neither the quorum nor the majority for members in Discussion."""
        from core import voting_rules_check

        lo, _, people, _ = board_with_a_confirmed_constitution()
        copy = models.ConstitutionImport.objects.get(living_organism=lo)
        quorum = "The quorum is five members"
        majority = "A decision needs two thirds of the votes cast"
        clause = models.ConstitutionClause.objects.create(
            reading=copy, position=2, number="5", heading="General meetings of members", checked=True,
            words=f"{quorum}. Each member has one vote. {majority}.")
        for key, text in (("quorum", quorum), ("majority", majority)):
            models.ConstitutionFact.objects.create(reading=copy, clause=clause, key=key, label=key,
                                                   found=text, quote=text, confirmed=True)
        cards = [c for c in voting_rules_check.cards(lo) if c["body"] == "MEMBERS"]
        self.assertEqual(len(cards), 2)
        for card in cards:
            self.assertFalse(card["found"])
            self.assertEqual(card["meeting_numbers"], ["5"])
            self.assertNotIn(clause.pk, [row["pk"] for row in card["name_clause"]])
            with self.assertRaisesMessage(ValueError, voting_rules.MEETING_ONLY):
                voting_rules.say(lo, people[0], "MEMBERS", card["line"], card["rule"], clause)
        self.assertFalse(voting_rules.checked(lo))

    def test_a_meetings_share_is_not_asked_about_where_discussion_follows_another_rule(self):
        """Direction 300: a quorum for meetings with no rounding, beside a quorum for decisions in writing. Discussion follows the second. No question promises a count INTEVIA does not make."""
        lo, scope, people, board = board_with_a_confirmed_constitution(
            quorum="The quorum is two trustees or one third of the trustees, whichever is the greater")
        copy, page = models.ConstitutionImport.objects.get(living_organism=lo), reverse("voting_rules", args=[lo.organism_id])
        copy.clauses.filter(number="15").update(heading="Board meetings")
        self.assertEqual(voting_rules.rounding_asked(lo), [])
        reading = voting_rules.reading_of(lo)
        self.assertNotIn(("BOARD", "take_part"), reading["found"])
        self.assertTrue(reading["meeting"][("BOARD", "take_part")][0]["ask_rounding"])
        said = "The quorum for a decision in writing is three trustees"
        clause = models.ConstitutionClause.objects.create(reading=copy, position=2, number="16", heading="Decisions without a meeting",
                                                          words=said + ".", checked=True)
        models.ConstitutionFact.objects.create(reading=copy, clause=clause, key="quorum", label="Quorum", found=said, quote=said,
                                               confirmed=True)
        self.assertEqual(voting_rules.rounding_asked(lo), [])
        shown = signed_in(people[0]).get(page)
        self.assertNotContains(shown, "How is the share in clause 15 rounded?")
        self.assertContains(shown, voting_rules.NO_MEETING_VOTE)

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


@override_settings(ALLOWED_HOSTS=["testserver"])
class TheBoardsOwnFormsTests(TransactionTestCase):
    def test_every_press_of_the_boards_card_carries_its_token(self):
        """TAR-1: finding 1 of direction 231. The Circle page's own include line is drawn for each of the card's five presses. Then the founder switches voting on and opens the Board from the full page, with the form check on, as a browser meets it."""
        from pathlib import Path
        from uuid import uuid4

        from django.conf import settings
        from django.template import Context, Template

        # The Board's own governance partial draws this card for the Board and for another Circle.
        source = Path(settings.BASE_DIR, "core/templates/core/components/circle_page_governance.html").read_text(encoding="utf-8")
        includes = re.findall(r'{% include "core/components/board_seats\.html"[^%]*%}', source)
        guarded = re.findall(r'{% if board_seats %}{% include "core/components/board_seats\.html"[^%]*%}{% endif %}', source)
        self.assertTrue(includes)
        self.assertEqual(len(guarded), len(includes), "Every card include remains guarded by board_seats.")
        self.assertEqual(len(set(includes)), 1, "Every place that draws the card hands it the same things.")
        line, = set(guarded)
        for press, more in (("voting", {}), ("open", {}), ("seat", {"offers": [{"offer": uuid4()}]}),
                            ("ready", {"ready": [{"member": 1}]}), ("offer", {"coordinator": True, "people": [{"membership": 1}]})):
            with self.subTest(press=press):
                drawn = Template(line).render(Context({"board_seats": {"org": uuid4(), "press": press, **more}, "csrf_token": "t"}))
                forms = re.findall(r'<form\b[^>]*method="post".*?</form>', drawn, re.S)
                self.assertEqual([form.count('name="csrfmiddlewaretoken"') for form in forms], [1])
        lo, scope, people, circle = board_with_a_confirmed_constitution()
        yes_to_every_suggestion(lo, people[0])
        outside_answer(lo, people[0])
        client = signed_in(people[0])
        client.handler.enforce_csrf_checks = True
        for label in ("Switch voting on", "Open the Board"):
            page = client.get(reverse("circle_page", args=[lo.organism_id, circle.circle_uuid])).content.decode()
            form, = [one for one in re.findall(r'<form\b[^>]*method="post".*?</form>', page, re.S) if label in one]
            sent = client.post(re.search(r'action="([^"]*)"', form)[1], dict(re.findall(r'name="([^"]*)" value="([^"]*)"', form)))
            with self.subTest(press=label):
                self.assertEqual(sent.status_code, 302, "A browser's press is not refused for its token.")
        circle.refresh_from_db()
        self.assertEqual(circle.state, "ACTIVE")

"""The page's words for an election rule are the database's words for it, whatever the offices are called.

From Astra's reading of release 5 (direction 224, part 23, findings 180, 184 and 185), brought in by direction 397."""
import json
from dataclasses import replace
from unittest.mock import patch
from uuid import uuid4

from django.test import SimpleTestCase, TransactionTestCase, override_settings

from core import board_offices, election_rule, election_rules
from src.intevia.services import cq, discussion, first_laws
from src.intevia.services import organism_role_definition_service as definitions
from tests import cq_settings_support as motions
from tests import test_election_rule_form as form
from tests import test_election_rules_together as together
from tests import test_first_law as firsts
from tests.test_the_board_votes_on_what_it_reads import carried
from tests.test_the_coordinator_asks_the_board import RULE, category, opened


class TheOrderOfOfficesTests(SimpleTestCase):
    def test_the_words_name_offices_by_their_codes_in_one_order(self):
        """The words name the offices in the order of their codes, whatever order the page listed them in (185)."""
        offices = [together.office("VICE_CHAIR", "Vice Chair", "14"),
                   together.office("VICEPRESIDENT", "Vicepresident", "15")]
        form = together.filled(offices, [o["code"] for o in offices])
        self.assertTrue(form.is_valid(), form.errors.as_text())
        words = election_rules.words(form.cleaned_data)
        self.assertEqual(words[0], "The Board elects each of these offices: Vicepresident and Vice Chair.")
        self.assertIn("the Vicepresident in clause 15 and the Vice Chair in clause 14.", words[1])


@override_settings(ALLOWED_HOSTS=["testserver"])
class AnElectionRuleSaysItselfTests(TransactionTestCase):
    def test_an_office_named_with_a_digit_and_a_letter_can_be_asked_about(self):
        """A rule for an office such as B2B Lead is put to the Board and comes into force (180)."""
        def define(lo, person):
            for code in ('B2B_LEAD', 'CHAIR'):
                board_offices.add_office(person.credential, lo.organism_id, uuid4(), code, '12.3', '1')
        clerk = opened(first=define)
        offices = [election_rule.office_facts(r) for r in election_rule.offices(clerk.org) if r['code'] in ('B2B_LEAD', 'CHAIR')]
        self.assertEqual([r['label'] for r in offices], ['B2B Lead', 'Chair'])
        data = form.cleaned()
        content = election_rule.bylaw(data, offices[0])
        words = election_rule.words(data, offices[0])
        thread = first_laws.send(**clerk.scope(), key=uuid4(), category_uuid=category(clerk), law_class="BYLAW",
            content=json.dumps(content), heading="Adopt: " + content['title'], markdown=election_rule.topic_words(words, []))
        self.assertEqual(carried(clerk, thread)['disposition'], 'APPLIED')

    def test_one_question_keeps_each_offices_own_nomination(self):
        """One question for two offices keeps each office's own way to be nominated, and comes into force (185)."""
        def define(lo, person):
            service = definitions.OrganismRoleDefinitionService
            record = service.record_role_definition

            def member_nomination(instance, command):
                c = command.content
                c = replace(c, nomination_basis="CONSTITUTION", nomination_policy="A",
                    provisions=c.provisions + (definitions.DefinitionProvision("NOMINATION_ROUTE", "12.4", "1"),))
                return record(instance, replace(command, content=c))
            with patch.object(service, "record_role_definition", member_nomination):
                board_offices.add_office(person.credential, lo.organism_id, uuid4(), "CHAIR", "12.3", "1")
            board_offices.add_office(person.credential, lo.organism_id, uuid4(), "TREASURER", "12.3", "1")
        clerk = opened(first=define)
        offices = [election_rule.office_facts(r) for r in election_rule.offices(clerk.org) if r['code'] in ('CHAIR', 'TREASURER')]
        self.assertEqual([row["nomination"] for row in offices], [election_rule.NOMINATION[r] for r in ('A', 'C')])
        both = together.filled(offices, [r['code'] for r in offices])
        self.assertTrue(both.is_valid(), both.errors.as_text())
        content = election_rules.bylaw(both.cleaned_data)
        words = election_rules.words(both.cleaned_data)
        for row in offices:
            self.assertIn("For the " + row['label'] + ": " + row['nomination'], words)
        key = uuid4()
        thread = first_laws.send(**clerk.scope(), key=key, category_uuid=category(clerk), law_class="BYLAW",
            content=json.dumps(content), heading="Adopt: " + content['title'], markdown=election_rule.topic_words(words, []))
        db = first_laws.question(clerk.org, first_laws.reference('BYLAW', key))
        self.assertEqual(words, db['words'].split('\n\n'))
        self.assertEqual(carried(clerk, thread)['disposition'], 'APPLIED')

    def test_offices_listed_in_english_order_can_be_asked_about(self):
        """Offices that a page lists in English order are put to the Board in one question, and it comes into force (185)."""
        codes = ["VICE_CHAIR", "VICEPRESIDENT"]

        def offices(lo, person):
            for i, code in enumerate(codes, 14):
                board_offices.add_office(person.credential, lo.organism_id, uuid4(), code, str(i), "1")
        clerk = opened(first=offices)
        # A database in British English lists the two in this order. One in "C" order does not, so the order is given here.
        facts = {row["code"]: election_rule.office_facts(row) for row in election_rule.offices(clerk.org)}
        waiting = [facts[code] for code in codes]
        form = together.filled(waiting, codes)
        self.assertTrue(form.is_valid(), form.errors.as_text())
        content = election_rules.bylaw(form.cleaned_data)
        lines = election_rules.words(form.cleaned_data)
        key = uuid4()
        thread = first_laws.send(**clerk.scope(), category_uuid=category(clerk), key=key,
            law_class="BYLAW", content=json.dumps(content), heading="Adopt: " + content["title"],
            markdown=election_rule.topic_words(lines, []))
        question = first_laws.question(clerk.org, first_laws.reference("BYLAW", key))
        self.assertEqual(lines, question["words"].split("\n\n"))
        self.assertEqual(carried(clerk, thread)["disposition"], "APPLIED")

    def test_an_incomplete_election_is_refused_from_a_seated_coordinator(self):
        """An election rule with a part missing is refused, and nothing is put to the Board, even from a Coordinator with a seat (184)."""
        lo, scope, people, officer, board, where = firsts.FirstLawTests().open_board()
        law = json.loads(RULE)
        del law["vacancies"]
        try:
            thread = first_laws.send(**board, category_uuid=where, key=uuid4(), law_class="BYLAW",
                content=json.dumps(law), heading="Adopt: Election of the Chair", markdown="The members elect the Chair.")
        except discussion.DiscussionRefused as error:
            self.assertEqual(error.code, "DISC_POST_INPUT")
            self.assertEqual(first_laws.proposed(lo.organism_id), [])
            return
        journey = board | {"thread_uuid": thread}
        ballot = motions.open_motion(journey | {"credential": officer.credential}, cq.phase(**journey)["version"], people)
        result = motions.settle(journey, ballot, people)
        self.fail("Incomplete Board election described as members' election: " + result["disposition"])

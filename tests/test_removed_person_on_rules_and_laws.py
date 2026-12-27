"""A removed person who checked a voting rule or entered a law reads "Former member" there, never a username (direction 221)."""

from django.db import connection
from django.test import TransactionTestCase

from core import models, removal, voting_rules, voting_rules_check
from src.intevia.services import first_laws, person_names
from src.intevia.services.clock import database_now
from tests.test_voting_rules_with_database import board_with_a_confirmed_constitution, yes_to_every_suggestion


class RemovedPersonOnRulesAndLawsTests(TransactionTestCase):
    def test_who_checked_a_rule_said_a_rule_or_entered_a_law_reads_former_member(self):
        """F4 and direction 221. These three readers came after the removal was built and read the username, which the press replaces."""
        lo, scope, people, board = board_with_a_confirmed_constitution()
        person = people[0]
        yes_to_every_suggestion(lo, person)
        check = models.VotingRuleCheck.objects.filter(checked_by=person).first()
        fact = models.ConstitutionFact.objects.get(reading__living_organism=lo, key="quorum")
        models.VotingRuleChoice.objects.update_or_create(fact=fact, defaults={
            "whose": "BOARD", "whose_by": person, "whose_at": database_now()})
        law = models.LibraryResource.objects.first()
        models.LawParticulars.objects.update_or_create(resource=law, defaults={
            "organism": lo, "law_class": next(iter(first_laws.CLASSES)), "entered_by": person})

        def shown():
            return (voting_rules_check._name(check.checked_by), voting_rules.chosen_lines(lo)[0], first_laws.line(law.pk))

        name = person_names.shown(person)
        for words in shown():
            self.assertIn(name, words)
        with connection.cursor() as cursor:
            cursor.execute("DELETE FROM public.core_identityresolution WHERE identity_id=%s", [person.pk])
        for words in shown():
            self.assertIn(person_names.FORMER_MEMBER, words)
            self.assertNotIn(person.credential.username, words)
        counted = {row["key"]: row["count"] for row in removal.report(person)["places"]}
        self.assertGreaterEqual(counted["rules"], 2)
        self.assertGreaterEqual(counted["laws"], 1)

    def test_each_of_two_answers_on_one_clause_is_told_to_the_person_who_gave_it(self):
        """Direction 384. Release 2 gave each answer its own person (migration 0258). The report and the person's own page
        still asked for the one column that went, so neither could read which voting rules somebody had spoken for."""
        lo, scope, people, board = board_with_a_confirmed_constitution()
        fact = models.ConstitutionFact.objects.get(reading__living_organism=lo, key="quorum")
        models.VotingRuleChoice.objects.update_or_create(fact=fact, defaults={
            "whose": "BOARD", "whose_by": people[0], "whose_at": database_now(),
            "rounding": "UP", "rounding_by": people[1], "rounding_at": database_now()})
        self.assertEqual([removal.held(person, {"rules"})["rules"] for person in people[:2]], [1, 1])

    def test_somebody_whose_only_answer_is_an_earlier_one_is_counted_and_reads_former_member(self):
        """Direction 396: an earlier answer is counted for removal and changes from the person's name to 'Former member' when the name lookup is deleted."""
        lo, scope, people, board = board_with_a_confirmed_constitution()
        fact = models.ConstitutionFact.objects.get(reading__living_organism=lo, key="quorum")
        voting_rules._keep_answer(fact.pk, "rounding", "NEAREST", people[0])
        voting_rules._keep_answer(fact.pk, "rounding", "UP", people[1])
        name = person_names.shown(people[0])
        self.assertIn(name, voting_rules.earlier_lines(lo)[0])
        self.assertNotIn(name, " ".join(voting_rules.chosen_lines(lo)))
        self.assertEqual(removal.held(people[0], {"rules"})["rules"], 1)
        with connection.cursor() as cursor:
            cursor.execute("DELETE FROM public.core_identityresolution WHERE identity_id=%s", [people[0].pk])
        line, = voting_rules.earlier_lines(lo)
        self.assertIn(f"Said by {person_names.FORMER_MEMBER} on ", line)
        self.assertNotIn(name, line)

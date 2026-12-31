"""Find a law: the search shows a reader only what they may open, and its address gives the same laws again."""
from dataclasses import replace
from unittest.mock import patch
from uuid import uuid4

from django.template.loader import render_to_string
from django.test import TransactionTestCase
from django.urls import reverse

from core import law_find
from src.intevia.services import circle_commands, law_acts, member_navigation, policy_work
from tests import s015_0021_support as support
from tests import test_law_acts as acts
from tests.test_f0_ui import Markup
from tests.test_law_records import Document
from tests.test_uc1_office_page import signed_in
from tests.test_uc2_law_pages import adopt


class FindALaw(TransactionTestCase):
    def setUp(self):
        self.owner, self.founder = acts.ordinary_birth()
        self.org = self.owner.organism_id
        self.member = acts.add_member(self.owner)
        self.page = reverse("organisation_laws", args=[self.org])
        self.client = signed_in(self.member)

    def law(self, content):
        return adopt(self, self.owner, self.founder, Document(self.founder, content=content))

    def find(self, client=None, **asked):
        return (client or self.client).get(self.page, asked)

    def titles(self, response):
        return [law["title"] for law in response.context["find"]["found"]]

    def test_a_payment_that_the_reader_may_not_open_is_never_found(self):
        """A payment decision inside a Policy gives another reader no result, no count, no wording and no trace of its reference."""
        payment = str(uuid4())
        self.law(f"# Spending Policy\n[#1] The Board keeps the accounts.\n[#payment-result] {payment}")
        own = {"wording": "Approve the £84 door repair.", "body": "Board", "recorded_at": None, "address": ()}

        def cited(credential, org, stored):
            return own if credential.pk == self.founder.credential.pk else None

        with patch.object(policy_work, "cited_payment", side_effect=cited):
            for words in ("door repair", payment, payment[:8], "payment-result"):
                page = self.find(words=words)
                self.assertEqual(page.context["find"]["found"], [], words)
                self.assertContains(page, "No law matches this search.")
            self.assertEqual(self.titles(self.find(words="accounts")), ["Spending Policy"])
            self.assertEqual(self.titles(self.find(signed_in(self.founder), words="door repair")), ["Spending Policy"])

    def test_a_circle_that_the_reader_may_not_see_is_not_named(self):
        """A Circle withheld from a reader is in no list and no result, and its address is answered as one that does not exist."""
        circle = circle_commands.form(credential=self.founder.credential, organism_uuid=self.org, circle_uuid=uuid4(),
                                      kind="GENERIC", purpose="River stewards", request_uuid=uuid4())
        spec = replace(acts.adoption(self.owner, Document(self.founder, content="# Otters\n[#1] Keep away from the bank."),
                                     "TERMS_OF_REFERENCE"), scope="CIRCLE", circle=circle.circle_uuid)
        self.assertEqual(law_acts.OrganismLawService().adopt_law(acts.command(self.founder, spec)).status, "ADOPT")
        address = str(circle.circle_uuid)

        def circles(page):
            return [value for one in law_find_choices(page) if one["name"] == "circle" for value, _ in one["options"]]

        def law_find_choices(page):
            return page.context["find"]["fields"]

        self.assertEqual(self.titles(self.find(circle=address)), ["Otters"])
        with patch.object(member_navigation, "visible_circles", return_value=set()):
            seen = self.find(words="bank")
            self.assertEqual(self.titles(seen), ["Otters"], "The law itself is open to every member.")
            self.assertNotContains(seen, address)
            refused, unknown = self.find(circle=address), self.find(circle=str(uuid4()))
            for page in (refused, unknown):
                self.assertIsNone(page.context["find"]["found"])
                self.assertEqual(page.context["find"]["problems"], {"circle": law_find.NOT_A_CHOICE})
                self.assertEqual(circles(page), [""])

    def test_somebody_outside_learns_nothing_from_a_search(self):
        """Somebody who is no member gets the same refusal whether the words stand in a law or not."""
        self.law("# Reserves Policy\n[#1] Six months of running costs.")
        outside = signed_in(support.register_test_learner(username="outside-" + uuid4().hex))
        answers = [self.find(outside), self.find(outside, words="reserves"), self.find(outside, words="nothing")]
        self.assertEqual([page.status_code for page in answers], [404] * 3)
        self.assertEqual(len({page.content for page in answers}), 1)

    def test_an_ended_version_is_found_only_when_asked_for(self):
        """Words that only an ended version holds are found under "No longer in force" alone, and the link opens at that clause."""
        document = Document(self.founder, content="# Otters\n[#1] Members meet.\n[#2] Otters cross by the old weir.")
        first = adopt(self, self.owner, self.founder, document)
        second = document.next_version()
        document.transition("publish_library_resource")
        spec = replace(first, proposal=uuid4(), predecessor=first.proposal, version=second.version_number)
        self.assertEqual(law_acts.OrganismLawService().adopt_law(acts.command(self.founder, spec)).status, "ADOPT")
        self.assertEqual(self.find(words="weir").context["find"]["found"], [])
        for show in ("past", "all"):
            found, = self.find(words="WEIR old", show=show).context["find"]["found"]
            self.assertEqual((found["binding"], found["version"], found["clause"]), (first.proposal, 1, "2"))
            self.assertIn(" until ", found["standing"])
            self.assertEqual(found["passage"], "Otters cross by the old weir.")
        address, clause = found["url"].split("#")
        self.assertContains(self.client.get(address), f'id="{clause}"')
        everything = self.find(show="all").context["find"]["found"]
        self.assertEqual({law["binding"] for law in everything if law["title"] == "Otters" or law["binding"] == spec.proposal},
                         {first.proposal, spec.proposal})

    def test_the_address_keeps_the_search_and_a_mistake_keeps_the_form(self):
        """A link with a search gives the same laws again; nothing found offers the whole list; a wrong day keeps what was typed."""
        self.law("# Réserves Policy\n[#1] The Trust keeps six months of its costs.")
        self.law("# Spending\n[#1] Nothing.\n[#4] Only the Board spends from the reserves.")
        page = self.find(words="reserve", kind="POLICY")
        self.assertEqual(self.titles(page), ["Réserves Policy", "Spending"], "The law named with the word comes first.")
        again = signed_in(self.founder).get(page.request["PATH_INFO"] + "?" + page.request["QUERY_STRING"])
        self.assertEqual(self.titles(again), self.titles(page))
        self.assertContains(page, 'name="words" maxlength="200" value="reserve"')
        none = Markup(self.find(words="otter <crossing>").content.decode())
        card, = none.select("aside", classes=("notice", "warning"))
        self.assertIn("No law matches this search.", card["text"])
        self.assertEqual([link["attrs"]["href"] for link in none.select("a", within=card)], [self.page])
        wrong = self.find(words="reserve", **{"from": "2026-02-31"})
        self.assertContains(wrong, law_find.NOT_A_DAY)
        self.assertContains(wrong, 'value="reserve"')
        self.assertContains(wrong, "Laws in force")
        self.assertEqual(self.titles(self.find(words="reserve", **{"from": "2099-01-01"})), [])
        part = render_to_string("core/components/law_find_fields.html", {"find": law_find.find(
            self.member.credential, self.org, law_find.asked({"law_words": "reserve"}, "law_"))})
        self.assertNotIn("<form", part, "Another form draws these fields inside itself.")
        self.assertIn('name="law_words"', part)

    def test_a_long_search_is_not_a_different_search(self):
        """A search over 200 characters keeps the words and asks for a shorter search instead of answering only the first part."""
        words = "law " * 50 + "otters"
        answer = self.find(words=words)
        self.assertContains(answer, "Use at most 200 characters.")
        self.assertContains(answer, f'value="{words}"')
        self.assertIsNone(answer.context["find"]["found"])

    def test_the_only_selected_kind_is_kept_on_the_form(self):
        """A selected kind stays on the form even when it is the only choice."""
        self.law("# Otters\n[#1] We meet.")
        original = law_find._choices

        def one_kind(wanted, shelf, circles):
            return original(wanted, [entry for entry in shelf if entry["class"] == "POLICY"], circles)

        with patch.object(law_find, "_choices", side_effect=one_kind):
            self.assertContains(self.find(kind="POLICY"), 'value="POLICY" selected')

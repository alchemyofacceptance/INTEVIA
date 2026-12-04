"""The £84 decision remains readable through a change of Policy and reader."""
from urllib.parse import urlsplit
from uuid import uuid4

from django.test import TransactionTestCase, override_settings
from django.urls import reverse

from core import models
from core.management.commands import setup_alpha_trustee as alpha
from intevia.test_postgresql_backend import clock
from src.intevia.services import bundled_ballots, care_assistance, cq, cq_reads, discussion
from src.intevia.services import library_laws, office_record, policy_proposals
from tests import cq_settings_support as ballots
from tests import test_alpha_trustee_setup as alpha_setup
from tests import test_cq_clarity as clarity
from tests.test_c500_joint_settlement import approvals
from tests.test_c500_mandates import read_mandate
from tests.test_f0_ui import Markup
from tests.test_uc1_office_page import signed_in
from tests.test_uc2_pages import FIXTURE_HASHERS


PAYMENT = "Approve the £84 repair to the community room door."
VACANCY = "While the office is vacant, the Board may approve ordinary payments."
SUCCESSOR = "While the office is vacant, two trustees must review each ordinary payment."


@override_settings(ALLOWED_HOSTS=["testserver"], PASSWORD_HASHERS=FIXTURE_HASHERS, INTEVIA_TIMED_EVENTS_WAKE=False)
class FilmRecordTests(TransactionTestCase):
    ISOLATION_FULL_CAPTURE = True

    def setUp(self):
        rehearsal = alpha_setup.AlphaTrusteeSetupTests()
        self.addCleanup(rehearsal.doCleanups)
        rehearsal.setUp()
        owner = rehearsal.through("activate")
        rehearsal.supply(rehearsal.accounts, departure=True)
        rehearsal.stage("depart")
        self.org = owner.organism_id
        self.rowan = owner.founder_identity
        self.remy = models.Identity.objects.get(canonical_username=alpha.PEOPLE["later-reader"][0])
        board = models.Circle.objects.get(parent_organism=owner, kind="GOVERNANCE")
        self.trustees = [place.membership.identity for place in models.CircleParticipation.objects.filter(
            circle=board).select_related("membership__identity").order_by("seat_id")]
        self.scope = dict(organism_uuid=self.org, circle_uuid=board.circle_uuid, credential=self.rowan.credential)
        self.office = models.OrganismRoleDefinition.objects.get(living_organism=owner, code=alpha.TREASURER_CODE).role_uuid
        self.office_url = reverse("office_page", args=(self.org, self.office))
        office_record.office_record(credential=self.rowan.credential, organism_uuid=self.org,
                                   office_definition_uuid=self.office, present_care=True)
        law, = [row for row in library_laws.our_laws(credential=self.rowan.credential, organism_uuid=self.org)["laws"]
                if row["library_reference"] == alpha.DUTIES_REF]
        self.journey, _, opening = clarity.CQClarityTests.topic(self, self.scope, title=PAYMENT, markdown=PAYMENT)
        thread = self.journey["thread_uuid"]
        offer, = discussion._rows("""SELECT receipt FROM public.core_c500guidance
            WHERE kind='PAYMENT_GAP' AND thread_uuid=%s AND cause=%s""", [thread, opening["version"]])
        self.offer = offer["receipt"]
        bundled_ballots.form(**self.scope, payment_opening=opening["version"], offer=self.offer, origin_kind="LIVE_PAYMENT",
                             origin_thread=thread, binding=law["binding"], head=law["version"], text_basis=law["version"],
                             request_uuid=uuid4(), wording=alpha.DUTIES_TEXT + " " + VACANCY,
                             affirm=True, author_ids=[self.rowan.pk])
        self.vote = self.carry(self.journey, opening["version"])
        child, = approvals(self.journey)
        self.assertEqual((child["result"], child["binding_id"], child["wording"]), (self.vote, self.vote, PAYMENT),
                         "The film needs the approved £84 payment bound to its own real joint result.")
        self.topic_url = reverse("discussion_topic", args=(self.org, board.circle_uuid, thread))
        self.vote_url = reverse("discussion_result", args=(self.org, board.circle_uuid, thread, self.vote))
        self.law_url = reverse("organisation_law_version", args=(self.org, self.vote, 2))

    def carry(self, journey, opening):
        """Use the production mandate, each available Clarity action and the last real answer."""
        cq.put_forward(**journey, request_uuid=uuid4(), version_uuid=opening, attachment=read_mandate(journey))
        cq.mark_prepared(**journey, request_uuid=uuid4())
        for trustee in self.trustees:
            reader = journey | {"credential": trustee.credential}
            version = cq.board_topic_vote(**reader).get("confirm_version")
            if version is not None:
                cq.confirm_clarity(**reader, version_uuid=version, request_uuid=uuid4())
        ballot = cq_reads.vote_status(**journey)["ballot"]
        result = ballots.settle(journey, ballot, self.trustees)
        self.assertEqual(result.get("disposition"), "APPLIED", "The film's vote must apply using the installed release.")
        return result["post_uuid"]

    def six_months_later(self):
        instant, = discussion._rows("""SELECT effective_at + interval '6 months' AS later
            FROM public.core_cqact WHERE act_uuid=%s""", [self.vote])
        clock.advance_to(instant["later"])
        access = dict(credential=self.rowan.credential, organism_uuid=self.org)
        care_assistance.set_assistance(**access, predecessor=None, enabled=False, request_uuid=uuid4())
        law, _ = library_laws.our_law_version(**access, binding=self.vote, version_number=2)
        later = policy_proposals.start_revision(**self.scope, title="Review the Treasurer's payment authority",
            origin_kind="POLICY", binding=self.vote, head=law["version"], text_basis=law["version"],
            wording=alpha.DUTIES_TEXT + " " + SUCCESSOR, author_ids=[self.rowan.pk], affirm=True, request_uuid=uuid4())
        opening, = discussion._rows("SELECT version_uuid FROM public.discp_posts WHERE thread_uuid=%s AND post_number=1", [later])
        replacement = self.carry(self.scope | {"thread_uuid": later}, opening["version_uuid"])
        current, status = library_laws.our_law_version(**access, binding=replacement, version_number=3)
        self.assertEqual((status, current["content"]), ("In force now", alpha.DUTIES_TEXT + " " + SUCCESSOR),
                         "Before Remy's visit the later vote should put the different third version in force.")
        member_board = discussion.board_categories(**(self.scope | {"credential": self.remy.credential}))
        self.assertTrue(member_board["reads_without_board_place"], "Remy's reading grant must come from ordinary membership.")
        setting = care_assistance.read_assistance(credential=self.remy.credential, organism_uuid=self.org,
                                                  office_definition_uuid=self.office)
        self.assertFalse(setting["enabled"], "When Remy opens the record the organisation must have CARE Off.")

    def check_card(self, response):
        """Open the settlement card and check its exact version path. A result reached from an office carries that origin onward and a direct read stays bare."""
        self.assertEqual(response.status_code, 200, f"Opening {response.request['PATH_INFO']} should admit this reader.")
        page = Markup(response.content.decode())
        cards = page.select("div", **{"data-settlement": "BUNDLED_BALLOT"})
        self.assertEqual(len(cards), 1, "Reading this Topic or result should release exactly one joint settlement card.")
        card, = cards
        paragraphs = [item["text"].strip() for item in page.select("p", within=card)]
        self.assertIn("In one vote, the Board adopted the Policy revision and approved this payment under it.",
                      paragraphs, "Reading the settlement should identify both outcomes of the one Board vote.")
        self.assertIn(PAYMENT, paragraphs, "The joint settlement card should show the exact approved £84 sentence.")
        link, = page.select("a", within=card)
        href = link["attrs"]["href"]
        self.assertEqual(bool(urlsplit(href).query), bool(response.context.get("office_return")))
        self.assertEqual([(link["text"].strip(), urlsplit(href).path)],
                         [("Treasurer office · Version 2", self.law_url)],
                         "The joint settlement card should link to the Policy version adopted by that vote.")
        return card["text"]

    def test_trustee_and_later_member_read_the_same_joint_decision(self):
        """The result alone carries the adopted clause, even for a later member after succession."""
        for role in ("trustee", "later member"):
            if role == "later member":
                self.six_months_later()
            client = signed_in(self.rowan if role == "trustee" else self.remy)
            with self.subTest(role=role):
                topic = client.get(self.topic_url)
                summary = self.check_card(topic)
                decision = self.check_card(client.get(self.vote_url))
                self.assertNotIn(VACANCY, summary, "The Topic summary must not gain the result's Policy body.")
                self.assertIn(VACANCY, decision, f"The {role} must read the clause adopted at this vote.")
                self.assertNotIn(SUCCESSOR, decision, "The later Policy cannot replace the words adopted at this vote.")
                page = Markup(topic.content.decode())
                card, = page.select("aside", id=f"post-{self.offer}")
                disclosures = [d for d in page.select("details", within=card)
                               if any(s["text"].strip() == "CARE · Observation" for s in page.select("summary", within=d))]
                self.assertEqual(len(disclosures), int(role == "later member"),
                                 f"Reading as {role} should use that visit's CARE presentation.")
                if disclosures:
                    self.assertNotIn("open", disclosures[0]["attrs"], "Remy's historic CARE reply should start collapsed.")

    def office_links(self, response):
        page = Markup(response.content.decode())
        routes = {}
        for section, tag in (("office-decisions", "article"), ("office-history", "li")):
            area, = page.select("section", **{"aria-labelledby": section})
            matches = []
            for row in page.select(tag, within=area):
                links = {a["text"].strip(): a["attrs"]["href"] for a in page.select("a", within=row)}
                vote = links.get("View vote result", "")
                if urlsplit(vote).path == self.vote_url:
                    # In the path, the sentence's own version words carry the law link (HG capture G of 2 Dec 2026).
                    law = links.get("View version 2") or next(
                        (href for text, href in links.items() if text.lower().startswith("version 2 of ")), "")
                    self.assertEqual(urlsplit(law).path, self.law_url,
                                     f"The original vote row in {section} must pair the £84 result with its own v2.")
                    matches.append((vote, law))
            self.assertTrue(matches, f"Opening {section} must expose the vote actually held for the £84 payment.")
            routes[section] = matches[0]
        return routes

    def check_destinations(self, client, routes):
        for section, (vote, law) in routes.items():
            with self.subTest(section=section):
                result = client.get(vote)
                self.check_card(result)
                self.assertEqual(urlsplit(result.context["office_return"]["url"]).fragment, section,
                                 "The vote's return link should take this reader back to the originating office section.")
                version = client.get(law)
                self.assertContains(version, VACANCY, msg_prefix="The office link should open the exact v2 vacancy clause.")
                self.assertNotContains(version, SUCCESSOR, msg_prefix="The historic law link must omit v3's clause.")
                self.assertEqual(urlsplit(version.context["office_return"]["url"]).fragment, section,
                                 "The return from the office's law link should remember its section.")

    def test_both_office_routes_keep_their_vote_and_law_after_succession(self):
        trustee = signed_in(self.rowan)
        original = self.office_links(trustee.get(self.office_url))
        self.check_destinations(trustee, original)
        self.six_months_later()
        # The saved office links outlive the first browser session.
        self.check_destinations(signed_in(self.rowan), original)
        member = signed_in(self.remy)
        self.check_destinations(member, self.office_links(member.get(self.office_url)))

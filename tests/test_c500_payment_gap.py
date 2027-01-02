"""EK's one payment observation and optional offer, driven by native human opening acts."""
from dataclasses import replace
from uuid import uuid4

from django.db import IntegrityError, transaction
from django.test import TransactionTestCase
from django.urls import reverse

from core.care_identity import CARE_ID
from core.management.commands.setup_alpha_trustee import DUTIES_TEXT
from src.intevia.services import bundled_ballots, care_assistance, care_discussion, cq
from src.intevia.services import discussion, discussion_posts, library_policy, office_record
from tests.glossary_read import main_words
from tests import cq_authority_support as seats
from tests import cq_settings_support as ballots
from tests.office_record_support import a1_adopt_policy, a1_definition
from tests.test_discussion_office_links import record_office
from tests.test_uc1_office_page import signed_in
from tests.test_uc2_pages import activate_trustees, path


WORDS = "Approve the £84 repair to the community room door."


class PaymentGapTests(TransactionTestCase):
    ISOLATION_FULL_CAPTURE = True

    def setUp(self):
        self.owner, scope, people, board = seats.ordinary(3, board=True)
        self.founder, trustee = people[:2]
        self.resource = "treasurer-duties-" + uuid4().hex
        self.version, self.binding, _ = a1_adopt_policy(self.owner, self.founder, self.resource, DUTIES_TEXT)
        definition = a1_definition(self.resource, self.version.version_number)
        self.office = record_office(self.owner, self.founder, definition)
        self.secretary = record_office(self.owner, self.founder, replace(definition, code="SECRETARY"))
        self.trustee, self.circle = trustee, board
        # The Chair is the Board's Coordinator (XC3). Without a Chair the founder would stand in, and this trustee's seat would not act.
        seats.appoint_board_chairs(self.owner, self.founder, trustee)
        activate_trustees(scope, board)
        seats.appoint_board_coordinator(self.owner, board, self.founder, trustee)
        self.scope = dict(scope, circle_uuid=board.circle_uuid, credential=trustee.credential)
        discussion.ensure_board(**self.scope, request_uuid=uuid4())
        self.board = discussion.board_categories(**self.scope)
        self.category = next(c["category_uuid"] for c in self.board["categories"] if c["functional_code"]=="DISCUSSION")
        self.observe()

    def observe(self):
        page = office_record.office_record(credential=self.founder.credential, organism_uuid=self.owner.organism_id,
                                           office_definition_uuid=self.office, present_care=True)
        self.observation = page["care"]["observation"]["event_ref"]

    def open(self, words=WORDS, *, kind="SUGGESTION", title="Community room door"):
        request = dict(self.scope, category_uuid=self.category, request_uuid=uuid4(), thread_uuid=uuid4(),
                       post_uuid=uuid4(), topic_type=kind, title=title, markdown=words)
        return request, discussion_posts.start_topic(**request)

    def edit(self, receipt, words):
        return discussion_posts.edit_post(**self.scope, category_uuid=self.category, thread_uuid=receipt["thread"],
            post_uuid=receipt["post"], predecessor=receipt["version"], request_uuid=uuid4(), markdown=words)

    def receipts(self, thread):
        return discussion._rows("""SELECT g.cause,g.receipt,g.office_observation,i.identity_id AS author
            FROM public.core_c500guidance g JOIN public.core_discpost p ON p.creation_act=g.receipt
            JOIN public.core_identity i ON i.id=p.author_id WHERE g.thread_uuid=%s""", [thread])

    def test_exact_observation_offer_and_ordinary_payment_survive_replay(self):
        request, opening = self.open()
        thread = opening["thread"]
        rows = self.receipts(thread)
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0]["cause"], rows[0]["office_observation"], rows[0]["author"]),
                         (opening["version"], self.observation, CARE_ID))
        self.assertEqual(discussion_posts.start_topic(**request), opening)
        response = signed_in(self.trustee).get(path(self.owner, self.circle, thread))
        self.assertEqual(response.status_code, 200)
        html = response.content.decode()
        self.assertIn("Revise the Policy and vote on both", html)
        self.assertIn("The cited policy says the Treasurer approves ordinary payments", html)
        self.assertIn('class="notice care office-observation"', html)
        self.assertIn(reverse("office_page", args=(self.owner.organism_id,self.office)), html)
        self.assertIn(reverse("organisation_law_version", args=(self.owner.organism_id,self.binding,1)), html)
        self.assertIn("Add a Policy change to this vote", html)
        self.assertEqual(self.receipts(thread), rows)
        latest = self.edit(opening, "APPROVE the €125 repair.")
        self.assertEqual(self.receipts(thread), rows)
        cq.put_forward(**self.scope, thread_uuid=thread, request_uuid=uuid4(), version_uuid=latest["version"])
        self.assertFalse(discussion._rows("SELECT 1 FROM public.core_c500bundle WHERE thread_uuid=%s", [thread]))

    def test_domain_frame_uses_the_readers_board_grant(self):
        """A trustee can follow Discussion from the organisation and the Topic. A foreign reader gets a plain unavailable span on the refused Topic."""
        from tests.test_f0_ui import Markup

        _, opening = self.open()
        org = self.owner.organism_id
        topic = path(self.owner, self.circle, opening["thread"])
        board = reverse("board_discussion", args=(org, self.circle.circle_uuid))
        discussions = reverse("discussion_index", args=(org,))
        trustee = signed_in(self.trustee)
        for address in (reverse("organisation_home", args=(org,)), topic):
            markup = Markup(trustee.get(address).content.decode())
            links = [a["attrs"]["href"] for a in markup.select("a", classes=["domain-item"])
                     if a["text"].strip() == "Discussion"]
            self.assertEqual(links, [discussions], f"Opening {address} as a trustee should link to the organisation's discussions. Got {links}.")
            followed = trustee.get(links[0], follow=True)
            self.assertEqual(followed.status_code, 200, "Following the trustee's Discussion link should open a page. It did not open.")
            # Reading Home can leave the members' discussion available as well. The index redirects
            # only for a sole readable Board; otherwise it must list the admitted discussions.
            _, readable = discussion_posts.organisation_discussions(credential=self.trustee.credential, organism_uuid=org)
            admitted = {row["circle_uuid"] for row in readable}
            self.assertIn(self.circle.circle_uuid, admitted)
            self.assertTrue(admitted <= {None, self.circle.circle_uuid}, "The fixture admits no other discussion.")
            if admitted == {self.circle.circle_uuid}:
                self.assertEqual(followed.request["PATH_INFO"], board, "The sole readable Board opens directly.")
            else:
                self.assertEqual(followed.request["PATH_INFO"], discussions)
                self.assertEqual(len(Markup(followed.content.decode()).select("a", href=board)), 1,
                                 "The index offers the admitted Board once.")
                self.assertEqual(trustee.get(board).status_code, 200)
        _, _, people, _ = seats.ordinary(1)
        refusal = Markup(signed_in(people[0]).get(topic).content.decode())
        domain, = refusal.select("nav", **{"aria-label": "Domains"})
        current = refusal.select("span", within=domain, classes=("domain-item",), **{"aria-current": "page"})
        self.assertTrue(all("aria-disabled" not in n["attrs"] and "unavailable" in n["text"] for n in current), f"Rendering an unavailable Discussion span should give the reason in words. Got {current}.")
        self.assertEqual(len(current), 1, f"The refused Topic should mark Discussion current without a destination. Got {len(current)} such tabs.")
        links = [a["attrs"]["href"] for a in refusal.select("a", within=domain)]
        for withheld in (board, discussions):
            self.assertNotIn(withheld, links, f"Opening a foreign Topic should withhold {withheld}. The frame offered {links}.")

    def test_frame_selects_board_among_readable_discussions(self):
        """The unfiltered reader sees organisation and Board discussions. The organisation's frame links to its own discussions, once, and that page leads to the Board's."""
        from tests.test_f0_ui import Markup

        org = self.owner.organism_id
        discussion.ensure_board(credential=self.founder.credential, organism_uuid=org, request_uuid=uuid4())
        rows = discussion_posts.visible_boards(credential=self.trustee.credential)
        circles = {row["circle_uuid"] for row in rows if row["organism_uuid"] == org}
        self.assertEqual(circles, {None, self.circle.circle_uuid}, f"Reading all discussions should admit both the organisation and Board in this fixture. Got {circles}.")
        trustee = signed_in(self.trustee)
        frame = Markup(trustee.get(reverse("organisation_home", args=(org,))).content.decode())
        links = [n["attrs"]["href"] for n in frame.select("a", classes=["domain-item"]) if n["text"].strip() == "Discussion"]
        board = reverse("board_discussion", args=(org, self.circle.circle_uuid))
        discussions = reverse("discussion_index", args=(org,))
        self.assertEqual(links, [discussions], f"Opening the organisation with two readable discussions should give only {discussions}. Got {links}.")
        followed = trustee.get(discussions, follow=True)
        self.assertEqual(followed.status_code, 200)
        self.assertTrue(followed.request["PATH_INFO"] == board or Markup(followed.content.decode()).select("a", href=board),
                        "The organisation's discussions should lead to its Board's.")

    def test_only_current_authentic_opening_or_meaningful_edit_can_supply_the_cause(self):
        _, opening = self.open("Discuss the estimate.", title=WORDS)
        thread = opening["thread"]
        discussion_posts.reply(**self.scope, category_uuid=self.category, thread_uuid=thread, post_uuid=uuid4(),
                               request_uuid=uuid4(), markdown=WORDS)
        self.assertEqual(self.receipts(thread), [])
        changed = self.edit(opening, "We APPROVE $84 for the repair.")
        self.assertEqual([r["cause"] for r in self.receipts(thread)], [changed["version"]])
        _, topic = self.open(kind="TOPIC")
        self.assertEqual(self.receipts(topic["thread"]), [])
        with self.assertRaises(IntegrityError), transaction.atomic():
            care_discussion.record_guidance(kind="PAYMENT_GAP", cause_uuid=changed["version"], thread_uuid=topic["thread"])

    def test_off_skips_event_and_cosmetic_edit_or_read_does_not_backfill(self):
        setting = dict(credential=self.founder.credential, organism_uuid=self.owner.organism_id)
        off = care_assistance.set_assistance(**setting, predecessor=None, enabled=False, request_uuid=uuid4())
        request, opening = self.open()
        self.assertEqual(self.receipts(opening["thread"]), [])
        with transaction.atomic():
            actor = discussion._actor(self.scope["credential"])
            board = discussion._audience(actor,self.owner.organism_id,self.scope["circle_uuid"])
            self.assertTrue(bundled_ballots.payment_preview(board,opening["thread"]))
        ballots.turn_care_on(self.scope, off["act_uuid"])
        discussion_posts.start_topic(**request)
        discussion_posts.read_thread(**self.scope, thread_uuid=opening["thread"])
        cosmetic = self.edit(opening, "  " + WORDS.upper() + "  ")
        self.assertEqual(self.receipts(opening["thread"]), [])
        changed = self.edit(cosmetic, "Approve £90 for the repair.")
        self.assertEqual([r["cause"] for r in self.receipts(opening["thread"])], [changed["version"]])

    def test_intervening_library_draft_keeps_the_payment_silent(self):
        library_policy.draft_policy(credential=self.founder.credential, organism_uuid=self.owner.organism_id,
            resource_reference=self.resource, predecessor_version_id=self.version.pk, content="Proposed replacement.",
            authors=[self.founder.identity_id], declare_own_authorship=True, request_uuid=uuid4())
        _, opening = self.open()
        self.assertEqual(self.receipts(opening["thread"]), [], "A vacancy on a stale Policy basis cannot supply an offer.")

    def test_another_office_citing_the_same_policy_and_a_title_alone_are_silent(self):
        other = office_record.office_record(credential=self.founder.credential, organism_uuid=self.owner.organism_id,
                                            office_definition_uuid=self.secretary, present_care=True)
        self.assertIsNone(other["care"].get("observation"))
        _, opening = self.open("Approve £84 under the Secretary's payment rule.")
        self.assertEqual(self.receipts(opening["thread"]), [])
        _, unclear = self.open("Which office should handle it?", title=WORDS)
        self.assertEqual(self.receipts(unclear["thread"]), [])
        _, ambiguous = self.open("Approve £84 under the Treasurer or Secretary rule.")
        self.assertEqual(self.receipts(ambiguous["thread"]), [])

    def test_word_boundary_and_currency_symbol(self):
        for words, expected in (("Approve £84",True), ("APPROVE ₹500",True), ("Reapprove £84",False),
                               ("Approved £84",False), ("Approve 84 pounds",False), ("Approve £ 84",False)):
            with self.subTest(words=words):
                self.assertEqual(discussion._rows("SELECT public.c500_payment_signal(%s) AS matched",[words])[0]["matched"],expected)

    def test_an_observation_in_another_organisation_cannot_supply_this_board(self):
        owner, scope, people, board = seats.ordinary(3, board=True)
        founder, trustee = people[:2]
        local_reference = "second-board-duties-" + uuid4().hex
        local, _, _ = a1_adopt_policy(owner, founder, local_reference, DUTIES_TEXT)
        record_office(owner, founder, a1_definition(local_reference, local.version_number))
        activate_trustees(scope, board)
        seats.appoint_board_coordinator(owner, board, founder, trustee)
        local_scope = dict(scope, credential=trustee.credential, circle_uuid=board.circle_uuid)
        discussion.ensure_board(**local_scope, request_uuid=uuid4())
        category = next(c["category_uuid"] for c in discussion.board_categories(**local_scope)["categories"]
                        if c["functional_code"] == "DISCUSSION")
        opening = discussion_posts.start_topic(**local_scope, category_uuid=category, topic_type="SUGGESTION",
            title="Pay for the repair", markdown=WORDS, thread_uuid=uuid4(), post_uuid=uuid4(), request_uuid=uuid4())
        self.assertEqual(self.receipts(opening["thread"]), [], "Even identical law text cannot import the other Board's observation.")

    def test_off_allows_manual_formation_without_a_care_receipt(self):
        care_assistance.set_assistance(credential=self.founder.credential, organism_uuid=self.owner.organism_id,
                                       predecessor=None, enabled=False, request_uuid=uuid4())
        _, opening = self.open()
        thread = opening["thread"]
        self.assertEqual(self.receipts(thread), [])
        self.assertEqual(bundled_ballots.form(**self.scope, binding=self.binding, head=self.version.pk,
            text_basis=self.version.pk, origin_kind="LIVE_PAYMENT", origin_thread=thread, request_uuid=uuid4(),
            wording="[#approval] The Board may approve a repair when the office is vacant.",
            author_ids=sorted([self.founder.pk, self.trustee.pk]), affirm=True, payment_opening=opening["version"]), thread)
        self.assertEqual(self.receipts(thread), [])

    def test_a_filled_office_invalidates_its_recorded_vacancy(self):
        """Keep the real observation through appointment and then open an otherwise matching payment."""
        from core import models
        from src.intevia.services import organism_role_service as roles
        from tests import election_support, test_law_acts, test_sr_office_actions
        from tests.s015_0021_support import database_now

        owner, scope, people, board = seats.ordinary(3, board=True)
        founder, trustee = people[:2]
        resource = "office-payments-" + uuid4().hex
        version, _, _ = a1_adopt_policy(owner, founder, resource, DUTIES_TEXT)
        office = record_office(owner, founder, a1_definition(resource, version.version_number))
        observed = office_record.office_record(**scope, office_definition_uuid=office, present_care=True)
        self.assertTrue(observed["care"]["observation"]["event_ref"])
        holder = test_law_acts.add_member(owner)
        role = models.OrganismRoleDefinition.objects.get(role_uuid=office)
        assignment = election_support.office_proposal(owner, founder, holder, role, self_proposed=False)
        command = test_sr_office_actions.SROfficeActionTests()._transition_command(assignment, "ASSIGN", actor=founder)
        service = roles.OrganismRoleService(authority=seats.authority(), clock=database_now)
        service.transition_assignment(command)
        activate_trustees(scope, board)
        seats.appoint_board_coordinator(owner, board, founder, trustee)
        writer_scope = dict(scope, credential=trustee.credential, circle_uuid=board.circle_uuid)
        discussion.ensure_board(**writer_scope, request_uuid=uuid4())
        category = next(c["category_uuid"] for c in discussion.board_categories(**writer_scope)["categories"]
                        if c["functional_code"] == "DISCUSSION")
        opening = discussion_posts.start_topic(**writer_scope, category_uuid=category, request_uuid=uuid4(),
            thread_uuid=uuid4(), post_uuid=uuid4(), topic_type="SUGGESTION", title="Door repair", markdown=WORDS)
        self.assertEqual(self.receipts(opening["thread"]), [])

    def test_source_links_and_offer_have_their_own_grants(self):
        _, opening = self.open()
        page_url = path(self.owner, self.circle, opening["thread"])
        client = signed_in(self.trustee)
        response = client.get(page_url)
        receipt, = self.receipts(opening["thread"])
        offer = reverse("bundle_policy", args=(self.owner.organism_id,self.circle.circle_uuid,opening["thread"]))
        self.assertContains(response, offer + "?policy=" + str(self.binding) + "&amp;offer=" + str(receipt["receipt"]))
        choice = dict(credential=self.founder.credential, organism_uuid=self.owner.organism_id)
        care_assistance.set_assistance(**choice, predecessor=None, enabled=False, request_uuid=uuid4())
        after = client.get(page_url)
        self.assertContains(after, "<details><summary>CARE · Observation</summary>")
        self.assertNotContains(after, "Revise the Policy and vote on both")
        self.assertContains(after, "Add a Policy change to this vote")
        self.assertEqual(self.receipts(opening["thread"]), [receipt])

    def offer_command(self, opening):
        original, = self.receipts(opening["thread"])
        return dict(**self.scope, binding=self.binding, head=self.version.pk, text_basis=self.version.pk,
                    origin_kind="LIVE_PAYMENT", origin_thread=opening["thread"], request_uuid=uuid4(),
                    wording="[#approval] The Board may approve repairs during a vacancy.",
                    author_ids=sorted([self.founder.pk, self.trustee.pk]), affirm=True,
                    payment_opening=opening["version"], offer=original["receipt"])

    def test_confirmed_offer_links_the_human_formation_to_one_care_edit(self):
        from tests.test_policy_revision_pages import hidden_fields

        _, opening = self.open()
        thread = opening["thread"]
        command = self.offer_command(opening)
        receipt = command["offer"]
        url = reverse("bundle_policy", args=(self.owner.organism_id, self.circle.circle_uuid, thread))
        url += f"?policy={self.binding}&offer={receipt}"
        client = signed_in(self.trustee)
        form = client.get(url)
        data = hidden_fields(form) | {"text_0": "The Board may approve repairs during a vacancy.",
                                      "action": "submit", "affirm": "yes"}
        before = discussion_posts.post_history(**self.scope, post_uuid=opening["post"])
        self.assertEqual(len(discussion_posts.post_history(**self.scope, post_uuid=receipt)), 1)
        response = client.post(url, data)
        self.assertEqual(response.status_code, 303, response.content.decode())
        rows = discussion._rows("""SELECT b.care_offer,b.policy_signature,h.author_id,edit.actor_id,
               i.identity_id AS editor,h.signed_at,edit.received_at,h.execution_xid=edit.execution_xid AS atomic,
               edit.payload->>'predecessor' AS predecessor,public.discp_event_matches(e) AS audit
               FROM public.core_c500bundle b JOIN public.core_heldpolicyproposal h ON h.request_uuid=b.policy_signature
               JOIN public.core_discpostact edit ON edit.act_uuid=b.care_edit JOIN public.core_identity i ON i.id=edit.actor_id
               JOIN public.core_livingorganismevent e ON e.event_uuid=b.care_edit WHERE b.thread_uuid=%s""", [thread])
        self.assertEqual(len(rows), 1, "The accepted human formation must have its linked CARE edit.")
        row, = rows
        self.assertEqual((row["care_offer"],row["predecessor"],row["author_id"],row["editor"]),
                         (receipt,str(receipt),self.trustee.pk,CARE_ID))
        self.assertTrue(row["atomic"] and row["audit"])
        self.assertEqual(row["received_at"], row["signed_at"])
        self.assertEqual(client.post(url, data).status_code, 303)
        history = discussion_posts.post_history(**self.scope, post_uuid=receipt)
        self.assertEqual([version["version_number"] for version in history], [1,2])
        self.assertEqual(history[1]["predecessor"], receipt)
        self.assertEqual(discussion_posts.post_history(**self.scope, post_uuid=opening["post"]), before)
        page = client.get(response.url)
        from datetime import datetime
        from tests.test_f0_ui import Markup

        markup = Markup(page.content.decode())
        card, = markup.select("aside", id=f"post-{receipt}")
        accepted, = (p for p in markup.select("p", within=card) if "Version 2 · Accepted by" in p["text"])
        person, = discussion._rows("SELECT display_name FROM public.core_identityresolution WHERE identity_id=%s",
                                   [self.trustee.pk])
        self.assertIn("Accepted by " + (person["display_name"].strip() or "Member"), accepted["text"])
        stamp, = markup.select("time", within=accepted)
        self.assertEqual(datetime.fromisoformat(stamp["attrs"]["datetime"]), row["signed_at"])
        original, = (d for d in markup.select("details", within=card) if "Version 1 · Original offer" in d["text"])
        self.assertIn(history[0]["markdown"], original["text"])
        self.assertEqual(markup.select("a", within=original), [])
        self.assertNotContains(page, "&amp;offer=")
        self.assertEqual(client.get(url).status_code, 409)

    def test_offer_and_manual_formation_in_both_lock_orders(self):
        from functools import partial
        from src.intevia.services import policy_proposals
        from tests.test_cq_clarity import CQClarityTests

        for accepted_first in (True, False):
            _, opening = self.open()
            command = self.offer_command(opening)
            manual = command | {"request_uuid": uuid4(), "offer": None}
            first, second = (command, manual) if accepted_first else (manual, command)
            _, loser = CQClarityTests.contended_commands(
                self, partial(bundled_ballots.form, **first), partial(bundled_ballots.form, **second))
            with self.assertRaises(policy_proposals.ProposalRefused):
                loser.result()
            row, = discussion._rows("""SELECT policy_signature,care_offer FROM public.core_c500bundle
                                      WHERE thread_uuid=%s""", [opening["thread"]])
            self.assertEqual(row, {"policy_signature": first["request_uuid"], "care_offer": first["offer"]})
            history = discussion_posts.post_history(**self.scope, post_uuid=command["offer"])
            self.assertEqual(len(history), 2 if accepted_first else 1)

    def test_offer_history_uses_the_topic_grant_and_hidden_state(self):
        """Only a permitted reader of the visible Topic can read its offer history."""
        from tests.s015_0021_support import register_test_learner
        from tests.test_law_acts import add_member

        _, opening = self.open()
        command = self.offer_command(opening)
        member = add_member(self.owner)
        outsider = register_test_learner(username="visitor-" + uuid4().hex)
        url = path(self.owner,self.circle,opening["thread"])
        first = signed_in(member).get(url)
        self.assertEqual(first.status_code, 200, "The admitted member must reach the Topic.")
        self.assertIn("CARE · Observation", main_words(first), "The original observation must be visible.")
        bundled_ballots.form(**command)
        reader = signed_in(member)
        visible = reader.get(url)
        self.assertContains(visible, "Version 1 · Original offer")
        self.assertContains(visible, "Version 2 · Accepted by")
        self.assertContains(visible, self.trustee.display_name)
        self.assertNotContains(visible, "&amp;offer=")
        # Losing the law's independent grant withholds the citation, while both post versions stay readable.
        from unittest.mock import patch
        from src.intevia.services import library_laws

        with patch.object(library_laws, "our_law_version", side_effect=library_laws.LawReadUnavailable):
            restricted = reader.get(url)
        self.assertContains(restricted, "Version 1 · Original offer")
        self.assertContains(restricted, "Version 2 · Accepted by")
        self.assertNotContains(restricted, "The cited policy says")
        self.assertFalse(care_discussion.payment_card(outsider.credential,self.owner.organism_id,
                                                       opening["thread"],command["offer"]))
        refused = signed_in(outsider).get(url)
        self.assertNotIn(b"Version 1", refused.content)
        discussion_posts.set_post_hidden(**self.scope, category_uuid=self.category, thread_uuid=opening["thread"],
            post_uuid=command["offer"], hidden=True, as_coordinator=True, request_uuid=uuid4())
        hidden = reader.get(url)
        self.assertNotContains(hidden, "Version 2")
        self.assertNotContains(hidden, "Original offer")

    def test_forged_or_stale_offer_rolls_back_the_human_signature(self):
        from src.intevia.services import policy_proposals

        _, opening = self.open()
        _, other = self.open()
        command = self.offer_command(opening)
        foreign = self.offer_command(other)["offer"]
        setting = dict(credential=self.founder.credential,organism_uuid=self.owner.organism_id)
        for offered in (foreign, command["offer"]):
            if offered == command["offer"]:
                care_assistance.set_assistance(**setting,predecessor=None,enabled=False,request_uuid=uuid4())
            with self.assertRaises(policy_proposals.ProposalRefused):
                bundled_ballots.form(**(command | {"offer": offered}))
            self.assertFalse(discussion._rows("SELECT 1 FROM public.core_heldpolicyproposal WHERE request_uuid=%s",
                                            [command["request_uuid"]]))
        self.assertFalse(discussion._rows("SELECT 1 FROM public.core_c500bundle WHERE thread_uuid=%s",[opening["thread"]]))

    def test_card_edit_failure_rolls_back_formation_and_can_be_retried(self):
        from django.db import connection

        _, opening = self.open()
        command = self.offer_command(opening)
        with connection.cursor() as cursor:
            cursor.execute("""CREATE FUNCTION pg_temp.refuse_card_edit() RETURNS trigger LANGUAGE plpgsql AS $$
                              BEGIN RAISE EXCEPTION 'TEST_CARD_EDIT' USING ERRCODE='23514'; END $$""")
            cursor.execute("""CREATE TRIGGER test_refuse_card_edit BEFORE INSERT ON public.core_discpostact
                              FOR EACH ROW WHEN (NEW.operation='EDIT' AND NEW.payload ? 'care_guidance')
                              EXECUTE FUNCTION pg_temp.refuse_card_edit()""")
        try:
            with self.assertRaisesMessage(IntegrityError, "TEST_CARD_EDIT"):
                bundled_ballots.form(**command)
        finally:
            with connection.cursor() as cursor:
                cursor.execute("DROP TRIGGER test_refuse_card_edit ON public.core_discpostact")
                cursor.execute("DROP FUNCTION pg_temp.refuse_card_edit()")
        self.assertFalse(discussion._rows("SELECT 1 FROM public.core_c500bundle WHERE thread_uuid=%s",[opening["thread"]]))
        self.assertFalse(discussion._rows("SELECT 1 FROM public.core_heldpolicyproposal WHERE request_uuid=%s",
                                        [command["request_uuid"]]))
        self.assertEqual(len(discussion_posts.post_history(**self.scope, post_uuid=command["offer"])), 1)
        bundled_ballots.form(**command)
        self.assertEqual(len(discussion_posts.post_history(**self.scope, post_uuid=command["offer"])), 2)

    def test_direct_versions_reapply_the_source_grants_and_keep_the_original_inert(self):
        from unittest.mock import patch
        from src.intevia.services import library_laws
        from tests.s015_0021_support import register_test_learner
        from tests.test_c500_care_guidance import footprint
        from tests.test_f0_ui import Markup

        _, opening = self.open()
        command = self.offer_command(opening)
        thread, receipt = opening["thread"], command["offer"]
        org, circle = self.owner.organism_id, self.circle.circle_uuid
        topic_url = path(self.owner, self.circle, thread)
        urls = [reverse("discussion_care_version", args=(org, circle, thread, receipt, n)) for n in (1, 2)]
        viewer = signed_in(self.trustee)
        self.assertContains(viewer.get(topic_url), "Revise the Policy and vote on both")
        bundled_ballots.form(**command)
        before = footprint()
        page = viewer.get(topic_url)
        self.assertContains(page, urls[0])
        for ordinal, url in enumerate(urls, 1):
            response = viewer.get(url)
            self.assertContains(response, f"Version {ordinal}")
            self.assertContains(response, reverse("office_page", args=(org, self.office)))
            markup = Markup(response.content.decode())
            card, = markup.select("aside", classes=("notice", "care"))
            self.assertFalse(markup.select("a", within=card, classes=("button",)))
            self.assertFalse(markup.select("form", within=card))
            self.assertEqual("Accepted by" in card["text"], ordinal == 2)
        law_url = reverse("organisation_law_version", args=(org, self.binding, 1))
        with patch.object(library_laws, "our_law_version", side_effect=library_laws.LawReadUnavailable):
            for url in [topic_url, *urls]:
                markup = Markup(viewer.get(url).content.decode())
                card, = markup.select("aside", classes=("notice", "care"))
                self.assertNotIn("The cited policy", card["text"])
                self.assertNotIn("Treasurer office", card["text"])
                self.assertFalse(markup.select("a", within=card, href=law_url))
        self.assertEqual(footprint(), before)
        stranger = signed_in(register_test_learner(username="stranger-" + uuid4().hex))
        for url in urls:
            self.assertNotContains(stranger.get(url), "Original offer", status_code=404)
        _, other = self.open(words="Other matter")
        crossed = reverse("discussion_care_version", args=(org, circle, other["thread"], receipt, 1))
        self.assertEqual(viewer.get(crossed).status_code, 404)
        discussion_posts.set_post_hidden(**self.scope, category_uuid=self.category, thread_uuid=thread,
            post_uuid=receipt, hidden=True, as_coordinator=True, request_uuid=uuid4())
        for url in urls:
            self.assertEqual(viewer.get(url).status_code, 404)

    def test_off_history_opens_the_record_inside_a_labelled_closed_disclosure(self):
        """F5. The Topic and office entry cite the same stored observation, and the Topic and both historical reply versions use the shared card and start closed when Off."""
        from tests.test_f0_ui import Markup

        _, opening = self.open()
        command = self.offer_command(opening)
        bundled_ballots.form(**command)
        org, circle, thread, receipt = self.owner.organism_id, self.circle.circle_uuid, opening["thread"], command["offer"]
        care_assistance.set_assistance(credential=self.founder.credential, organism_uuid=org,
                                       predecessor=None, enabled=False, request_uuid=uuid4())
        viewer = signed_in(self.trustee)
        source = care_discussion.payment_card(self.trustee.credential, org, thread, receipt)
        entry = viewer.get(reverse("ilc_office_entry", args=(org, self.office, "care_observation", self.observation)))
        self.assertEqual(entry.status_code, 200)
        self.assertEqual((entry.context["entry"]["words"], entry.context["entry"]["binding"]),
                         (source["sentence"], source["binding_uuid"]))
        for url in (path(self.owner, self.circle, thread),
                    *(reverse("discussion_care_version", args=(org, circle, thread, receipt, n)) for n in (1, 2))):
            response = viewer.get(url)
            self.assertTemplateUsed(response, "core/components/care_reply.html")
            expected = "core/discussion_topic.html" if url == path(self.owner, self.circle, thread) else "core/care_version.html"
            self.assertTemplateUsed(response, expected)
            self.assertEqual(response.status_code, 200)
            markup = Markup(response.content.decode())
            card, = markup.select("aside", id=f"post-{receipt}")
            summary, = [s for s in markup.select("summary", within=card) if s["text"].strip() == "CARE · Observation"]
            disclosure = summary["parents"][-1]
            self.assertNotIn("open", disclosure["attrs"], "CARE Off starts the admitted historical card closed.")
            self.assertIn("The cited policy", disclosure["text"])
            self.assertIn("CARE", disclosure["text"])

    def test_care_versions_are_absent_from_human_quote_choices_and_submissions(self):
        from tests.test_f0_ui import Markup

        _, opening = self.open()
        command = self.offer_command(opening)
        thread = opening["thread"]
        viewer = signed_in(self.trustee)
        page_url = path(self.owner, self.circle, thread)
        def choices():
            markup = Markup(viewer.get(page_url).content.decode())
            picker, = markup.select("select", name="quote")
            return [node["attrs"]["value"] for node in markup.select("option", within=picker)]
        self.assertIn(str(opening["version"]), choices())
        self.assertNotIn(str(command["offer"]), choices())
        bundled_ballots.form(**command)
        versions = discussion_posts.post_history(**self.scope, post_uuid=command["offer"])
        self.assertEqual(len(versions), 2)
        for row in versions:
            self.assertNotIn(str(row["version_uuid"]), choices())
            with self.assertRaises(discussion.DiscussionRefused) as caught:
                discussion_posts.reply(**self.scope, thread_uuid=thread, category_uuid=self.category,
                    post_uuid=uuid4(), request_uuid=uuid4(), markdown="A human reply.", quote_version=row["version_uuid"])
            self.assertEqual(caught.exception.code, "DISC_QUOTE")
        result = discussion_posts.reply(**self.scope, thread_uuid=thread, category_uuid=self.category,
            post_uuid=uuid4(), request_uuid=uuid4(), markdown="Yes.", quote_version=opening["version"])
        self.assertIn(str(result["version"]), choices())

    def test_probationary_welcome_reader_can_open_the_card_but_cannot_follow_private_sources(self):
        from core.models import OrganismMembership
        from tests.test_f0_ui import Markup
        from tests.test_law_acts import add_member
        from tests.test_office_record_services import fixture_membership_state

        member = add_member(self.owner)
        fixture_membership_state(self.owner, self.founder, member, OrganismMembership.State.PROBATIONARY)
        org, circle = self.owner.organism_id, self.circle.circle_uuid
        discussion.set_probation_access(credential=self.founder.credential, organism_uuid=org,
                                         enabled=True, request_uuid=uuid4())
        discussion.open_circle_welcome(**self.scope, request_uuid=uuid4())
        listing = discussion.board_categories(**self.scope)
        welcome, = [r for r in listing["categories"] if r["functional_code"] == "WELCOME"]
        # This narrow reader may identify only the office definition pinned by this other ordinary Topic.
        discussion_posts.start_topic(**self.scope, category_uuid=welcome["category_uuid"],
            request_uuid=uuid4(), thread_uuid=uuid4(), post_uuid=uuid4(), topic_type="TOPIC",
            title="Office discussion", markdown="The office.", office_definition_uuid=self.office)
        care_assistance.read_assistance(credential=member.credential, organism_uuid=org, office_definition_uuid=self.office)
        opening = discussion_posts.start_topic(**self.scope, category_uuid=welcome["category_uuid"],
            request_uuid=uuid4(), thread_uuid=uuid4(), post_uuid=uuid4(), topic_type="SUGGESTION",
            title="Repair of the door", markdown=WORDS)
        thread = opening["thread"]
        record, = self.receipts(thread)
        scope = (org, circle, thread)
        history = reverse("discussion_care_version", args=(*scope, record["receipt"], 1))
        viewer = signed_in(member)
        for url in (reverse("discussion_topic", args=scope), history):
            response = viewer.get(url)
            self.assertEqual(response.status_code, 200)
            markup = Markup(response.content.decode())
            card, = markup.select("aside", classes=("notice", "care"))
            self.assertIn("CARE recorded an observation", card["text"])
            self.assertNotIn("Treasurer", card["text"])
            self.assertNotIn("clause", card["text"])
            links = [a["attrs"]["href"] for a in markup.select("a", within=card)]
            self.assertTrue(all(link == history for link in links), "Topic access alone releases no source link.")
        discussion.set_probation_access(credential=self.founder.credential, organism_uuid=org,
                                         enabled=False, request_uuid=uuid4())
        self.assertEqual(viewer.get(history).status_code, 404)

    def test_film_opening_and_offer_through_the_two_signed_forms(self):
        from django.urls import resolve
        from tests.test_f0_ui import Markup
        from tests.test_policy_revision_pages import hidden_fields
        from tests.test_uc2_pages import command_form

        client = signed_in(self.trustee)
        args = (self.owner.organism_id, self.circle.circle_uuid)
        start = client.get(reverse("discussion_start_form", args=args), {"category": str(self.category)})
        submit_url, data = command_form(start)
        data.update(category=str(self.category), type="SUGGESTION", title="Community room door",
                    markdown="Approve the £84 repair to the community room door.")
        created = client.post(submit_url, data)
        self.assertEqual(created.status_code, 303, "Posting the film's payment Suggestion must return to its new Topic.")
        topic_url = created.url.split("#")[0]
        thread = resolve(topic_url).kwargs["thread"]
        records = self.receipts(thread)
        self.assertEqual(len(records), 1, f"The signed £84 opening must produce one CARE receipt immediately. Got {records}.")
        record, = records
        self.assertEqual((record["office_observation"], record["author"]), (self.observation, CARE_ID),
                         f"The £84 opening must receive the Treasurer's actual observation from CARE. Got {record}.")
        replay = client.post(submit_url, data)
        self.assertEqual((replay.status_code, replay.get("Location")), (303, created.url),
                         "Reposting the film opening should return to the same payment Topic.")
        self.assertEqual(self.receipts(thread), records, "Replaying the £84 opening must retain the original CARE post.")
        topic = Markup(client.get(topic_url).content.decode())
        card, = topic.select("aside", id=f"post-{record['receipt']}")
        self.assertIn("The cited policy says the Treasurer approves ordinary payments", card["text"],
                      "The live offer should repeat the Treasurer observation on the payment Topic.")
        offer, = topic.select("a", within=card, classes=("button",))
        self.assertEqual(offer["text"].strip(), "Revise the Policy and vote on both",
                         "The film's live CARE action should tell the trustee that the Board will vote on both parts.")
        offer_url = offer["attrs"]["href"]
        form = client.get(offer_url)
        self.assertContains(form, data["markdown"], msg_prefix="Following the live CARE offer must open the same payment.")
        acceptance = hidden_fields(form) | {"action": "submit", "affirm": "yes",
                                            "text_0": "The Board may approve repairs during a vacancy."}
        accepted = client.post(offer_url, acceptance)
        self.assertRedirects(accepted, topic_url, status_code=303, fetch_redirect_response=False)
        versions = discussion_posts.post_history(**self.scope, post_uuid=record["receipt"])
        self.assertEqual([v["version_number"] for v in versions], [1, 2],
                         f"Accepting the displayed offer should make version 2 on the same CARE post. Got {len(versions)} versions.")
        current = Markup(client.get(topic_url).content.decode())
        edited, = current.select("aside", id=f"post-{record['receipt']}")
        self.assertIn("Version 2 · Accepted by", edited["text"], "The accepted CARE card must identify version 2.")
        self.assertFalse(current.select("a", within=edited, classes=("button",)),
                         "After uptake the same CARE card must have no live offer button.")

    def test_policy_form_guidance_requires_the_current_offer_and_setting(self):
        """Only the live offer shows its sourced guidance in place; manual entry stays plain On and Off."""
        from tests.test_f0_ui import Markup

        _, opening = self.open()
        thread = opening["thread"]
        receipt, = self.receipts(thread)
        url = reverse("bundle_policy", args=(self.owner.organism_id, self.circle.circle_uuid, thread))
        manual = url + f"?policy={self.binding}"
        offered = manual + f"&offer={receipt['receipt']}"
        client = signed_in(self.trustee)
        plain = "A vote For agrees to both parts."
        def no_guidance(response, *, msg_prefix, status_code=200):
            self.assertNotContains(response, "CARE · Guidance", status_code=status_code, msg_prefix=msg_prefix)
            self.assertNotIn("CARE · Guidance", main_words(response), msg_prefix)
            self.assertFalse(Markup(response.content.decode()).select("aside", classes=("notice", "care")), msg_prefix)

        guidance = client.get(offered)
        page = Markup(guidance.content.decode())
        cards = page.select("aside", classes=["notice", "care"])
        self.assertEqual(len(cards), 1, f"Following the live offer should show one CARE card. Got {len(cards)}.")
        card, = cards
        observation = care_discussion.payment_card(self.trustee.credential, self.owner.organism_id, thread, receipt["receipt"])
        expected = [observation["sentence"],
                    "The clause as it stands is in the field below. CARE suggests adding who approves ordinary payments while the office is vacant. The wording is yours to decide.",
                    "The Board votes once on both parts: a vote For agrees to the payment and to this Policy change."]
        actual = [p["text"].strip() for p in page.select("p", within=card)]
        self.assertEqual(actual, expected, f"Reading CARE guidance should give its sourced observation, writing advice and joint vote. Got {actual!r}.")
        position = [n["tag"] for n in page.nodes if n in (*page.select("article"), card, *page.select("fieldset"))]
        self.assertEqual(position, ["article", "article", "aside", "fieldset"],
                         f"Opening the offer should place guidance between the Policy and the wording field. Got {position}.")
        self.assertNotContains(guidance, plain, msg_prefix="The live offer should explain the joint vote once inside CARE")
        for target in (url, manual):
            ordinary = client.get(target)
            self.assertContains(ordinary, plain, count=1, msg_prefix="Opening the manual form with CARE On should give one plain voting line")
            no_guidance(ordinary, msg_prefix="Opening the manual form with CARE On should withhold the CARE card")
        forged = client.get(manual + f"&offer={uuid4()}")
        no_guidance(forged, status_code=409, msg_prefix="An unknown offer should refuse the form without guidance")
        care_assistance.set_assistance(credential=self.founder.credential, organism_uuid=self.owner.organism_id,
                                      predecessor=None, enabled=False, request_uuid=uuid4())
        no_guidance(client.get(offered), status_code=409, msg_prefix="Reopening the former offer with CARE Off should refuse it")
        ordinary = client.get(manual)
        self.assertContains(ordinary, plain, count=1, msg_prefix="Entering manually after CARE turns Off should keep the plain voting line")
        no_guidance(ordinary, msg_prefix="Entering manually after CARE turns Off should omit CARE guidance")

    def test_chooser_edit_returns_to_plain_policy_chooser(self):
        """The chooser opens the author's payment editor. Cancel and save both return to the plain chooser with the current wording."""
        from tests.test_f0_ui import Markup
        from tests.test_uc2_pages import command_form

        _, opening = self.open()
        chooser = reverse("bundle_policy", args=(self.owner.organism_id, self.circle.circle_uuid, opening["thread"]))
        client = signed_in(self.trustee)
        page = Markup(client.get(chooser).content.decode())
        link, = [a for a in page.select("a") if a["text"].strip() == "Edit wording"]
        editor = client.get(link["attrs"]["href"])
        cancel, = [a for a in Markup(editor.content.decode()).select("a") if a["text"].strip() == "Cancel"]
        self.assertEqual(cancel["attrs"]["href"], chooser, f"Cancelling an edit from the plain chooser should return to {chooser}. Got {cancel['attrs']}.")
        target, fields = command_form(editor)
        words = "Approve the £84 repair after inspection."
        saved = client.post(target, fields | {"markdown": words})
        self.assertEqual((saved.status_code, saved.get("Location")), (303, chooser), f"Saving the opening from the plain chooser should return there. Got {saved.status_code}, {saved.get('Location')}.")
        returned = client.get(chooser)
        self.assertContains(returned, "Choose a Policy", msg_prefix="Returning from the editor should reopen the chooser")
        self.assertContains(returned, words, msg_prefix="Returning from the editor should display the saved payment wording")

    def test_payment_editor_returns_to_verified_policy_and_offer(self):
        """Only the author can edit the payment and return to the verified manual or CARE form."""
        from tests.test_policy_revision_pages import hidden_fields
        from tests.test_f0_ui import Markup
        from tests.test_uc2_pages import command_form

        _, opening = self.open()
        args = (self.owner.organism_id, self.circle.circle_uuid, opening["thread"])
        manual = reverse("bundle_policy", args=args) + f"?policy={self.binding}"
        receipt, = self.receipts(opening["thread"])
        client = signed_in(self.trustee)
        for index, url in enumerate((manual, manual + f"&offer={receipt['receipt']}"), 1):
            response = client.get(url)
            page = Markup(response.content.decode())
            card = page.select("article")[0]
            actual = [(n["tag"], n["text"].strip()) for n in page.nodes if n["parents"] and n["parents"][-1] is card]
            expected_words = WORDS if index == 1 else WORDS + " Visit 1."
            expected = [("h2", "Payment to be decided"), ("p", expected_words), ("div", "Edit wording")]
            self.assertEqual(actual, expected, f"Opening the payment card should show its heading, words and edit action only. Got {actual!r}.")
            edits = page.select("button", within=card, form="policy-form", value="edit_payment")
            self.assertEqual(len(edits), 1, "Edit wording must send the proposed Policy fields for a discard check.")
            fields = {n["attrs"]["name"]: n["text"].removeprefix("\n") for n in page.select("textarea")}
            edit = client.post(url, hidden_fields(response) | fields | {"action": "edit_payment"})
            self.assertEqual(edit.status_code, 303, "Unchanged Policy words must go straight to the payment editor.")
            form = client.get(edit.url)
            self.assertContains(form, f'href="{url.replace("&", "&amp;")}"', msg_prefix="Cancel should return to this same payment form")
            save_url, data = command_form(form)
            new_words = f"Approve the £84 repair to the community room door. Visit {index}."
            saved = client.post(save_url, data | {"markdown": new_words, "next": "https://example.invalid/"})
            self.assertEqual((saved.status_code, saved.get("Location")), (303, url),
                             f"Saving the opening should return to its verified Policy and offer. Got {saved.status_code}, {saved.get('Location')!r}.")
            self.assertContains(client.get(url), new_words, msg_prefix="Returning to the payment form should show the saved opening")
        other = Markup(signed_in(self.founder).get(manual).content.decode())
        other_card = other.select("article")[0]
        links = [n for tag in ("a", "button") for n in other.select(tag, within=other_card, classes=["button"])]
        self.assertFalse(links, f"Another trustee reading this payment should have no author edit command. Got {len(links)}.")
        altered = edit.url.partition("?")[0] + "?bundle=invalid"
        refused = client.get(altered)
        self.assertEqual(refused.status_code, 400, f"Opening a changed return token should refuse the edit form. Got {refused.status_code}.")
        self.assertNotContains(refused, 'name="markdown"', status_code=refused.status_code, msg_prefix="A refused return should expose no edit command")

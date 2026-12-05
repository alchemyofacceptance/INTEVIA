"""Cross the installed release with a live settings ballot and a saved result, and exercise the due page."""
from datetime import timedelta
from uuid import UUID, uuid4

from django.core import signing
from django.test import RequestFactory, TransactionTestCase, override_settings
from django.urls import resolve, reverse

from core.discussion_forms import FORM_SALT, issue_form
from core.models import LibraryResourceVersion
from intevia.test_postgresql_backend import clock
from src.intevia.services import cq, cq_reads, discussion, independent_suggestions, library_policy, policy_proposals
from tests import cq_settings_support as motions, test_c500_independent as divided, test_cq_settings_authority as settings_tests
from tests.s015_0021_support import migrate_to_target_with_restore
from tests.test_c500_care_guidance import footprint
from tests.test_c500_followups import case_at_result, receipts
from tests.test_c500_joint_settlement import approvals
from tests.test_c500_mandates import read_mandate
from tests.test_c500_policy_settlement import settle
from tests.test_c500_signature import board_before_release
from tests.test_policy_revision_pages import SECOND_TEXT, board_result
from tests.test_uc1_office_page import signed_in
from tests.test_uc2_pages import FIXTURE_HASHERS


@override_settings(ALLOWED_HOSTS=["testserver"], PASSWORD_HASHERS=FIXTURE_HASHERS, INTEVIA_TIMED_EVENTS_WAKE=True)
class ReleaseBoundaryTests(TransactionTestCase):
    def test_read_due_then_press_records_the_result_and_delivers_the_exact_update_once(self):
        scope, signature = case_at_result(self, board_size=4)
        thread = policy_proposals.start_revision(title="Vote on the repair Policy", **signature)
        journey = scope | {"thread_uuid": thread}
        opening, = discussion._rows("SELECT version_uuid FROM public.discp_posts WHERE thread_uuid=%s AND post_number=1",
                                    [thread])
        cq.put_forward(**journey, request_uuid=uuid4(), version_uuid=opening["version_uuid"], attachment=read_mandate(journey))
        voters = motions.voters(journey)
        ballot = motions.open_motion(journey, opening["version_uuid"], voters)
        for voter in voters[:3]:
            cq.answer(**(journey | {"credential": voter.credential}), ballot_uuid=ballot, choice="QUALIFIED", request_uuid=uuid4())
        status = cq_reads.vote_status(**journey)
        self.assertEqual((status["phase"], status["eligible"], status["participated"]), ("VOTING", 4, 3))
        clock.advance_to(status["deadline"] + timedelta(seconds=1))
        args = (scope["organism_uuid"], scope["circle_uuid"], thread)
        url = reverse("discussion_topic", args=args)
        client = signed_in(voters[0])
        before = footprint()
        suggested = [(row["kind"], row["cause"]) for row in receipts()]
        self.assertEqual(suggested, [("POLICY_SUGGESTED", signature["request_uuid"])])
        page = client.get(url)
        self.assertEqual(footprint(), before, "Opening the due Topic with the wake enabled should leave all vote and delivery counts unchanged.")
        self.assertContains(page, "Record the result")
        command = page.context["vote"]["due_command"]
        self.assertContains(page, command)
        endpoint = reverse("discussion_record_result", args=args)
        post = {"vote_command": command}
        self.assertRedirects(client.post(endpoint, post), url + "#vote", status_code=303, fetch_redirect_response=False)
        results = settle(journey)
        self.assertEqual(len(results), 1, f"The explicit press should settle this ballot once; found {results!r}.")
        result = results[0]
        self.assertEqual((result["facts"]["disposition"], result["facts"]["ballot"]), ("APPLIED", str(ballot)))
        delivered = [(row["kind"], row["cause"], row["thread_uuid"]) for row in receipts()]
        self.assertCountEqual(delivered, [("POLICY_SUGGESTED", signature["request_uuid"], signature["origin_thread"]),
                                          ("POLICY_IN_FORCE", result["act_uuid"], signature["origin_thread"])],
                              f"The signed press should leave the original suggestion and exactly its adoption notice. Got {delivered}.")
        once = footprint()
        self.assertRedirects(client.post(endpoint, post), url + "#vote", status_code=303, fetch_redirect_response=False)
        self.assertEqual(client.get(url).status_code, 200)
        self.assertEqual(footprint(), once, "Replaying the signed press and reading the settled Topic should leave counts unchanged.")

    def test_settings_vote_open_before_release_keeps_its_instrument(self):
        migrate_to_target_with_restore(self, ("core", "0141_vote_result_incident"))
        fixture = settings_tests.CQSettingsAuthorityTests()
        _, scope, people, original = fixture.setup_board(3)
        journey, wording = motions.propose(fixture, scope, {"clarity_days": 10}, original)
        ballot = motions.open_motion(journey, wording, people)
        before_versions = LibraryResourceVersion.objects.count()
        self.restore_received_migrations()
        result = motions.settle(journey, ballot, people)
        decision = result["post_uuid"]
        _, after = cq.settings_history(**scope)
        effect = cq_reads.implementation_record(**journey, result_uuid=decision)["effect"]
        actual = (result["disposition"], effect["domain"], effect.get("settings_version"), after["decision"],
                  after["facts"]["predecessor"], after["facts"]["settings"]["clarity_days"])
        self.assertEqual(actual, ("APPLIED", "SETTINGS", after["act_uuid"], decision, str(original), 10),
                         f"Settling the pre-release settings ballot should change its own settings on its original authority. Got {actual}.")
        self.assertEqual((approvals(journey), LibraryResourceVersion.objects.count()), ([], before_versions),
                         "A settings decision must leave the payment approvals and Library versions unchanged.")

    def test_historic_publication_receipt_reopens_on_its_original_result(self):
        prepared = board_before_release(self)
        owner, writer, _, _, _, url, result = board_result(self, publication=True, prepared_board=prepared)
        coords = resolve(url).kwargs
        scope = dict(credential=writer.credential, organism_uuid=owner.organism_id,
                     circle_uuid=coords["circle"], thread_uuid=coords["thread"])
        before = cq_reads.implementation_record(**scope, result_uuid=result)
        self.assertEqual(before["effect"]["domain"], "PUBLISH_POLICY")
        self.assertTrue(before["effect"]["publication"])
        client = signed_in(writer)
        old_page = client.get(url)
        self.assertContains(old_page, "Publish the other Policy.")
        self.restore_received_migrations()
        reopened = client.get(url)
        self.assertContains(reopened, "Publish the other Policy.", msg_prefix="Reopening the pre-release receipt must show its voted words.")
        self.assertContains(reopened, "Version 1 was published.", msg_prefix="The archived result must identify the publication it made.")
        self.assertNotContains(reopened, 'data-settlement="BUNDLED_BALLOT"')
        self.assertEqual(cq_reads.implementation_record(**scope, result_uuid=result), before,
                         "Reopening the saved publication should retain its original result, authority and publication evidence.")

    def old_revision_request(self):
        """Issue the authentic saved form on the predecessor while its cited Policy still governs."""
        prepared = board_before_release(self)
        owner, writer, first, binding, reference, payment_url, result = board_result(self, prepared_board=prepared)
        org = owner.organism_id
        client = signed_in(writer)
        url = reverse("policy_revise", args=(org, binding, 1))
        request = RequestFactory().get(url)
        request.user, request.session = writer.credential, client.session
        token = issue_form(request, "revise_policy", org, binding, thread=1, confirmation={
            "predecessor": first.pk, "authors": [str(writer.identity_id)], "reference": reference, "payment": payment_url})
        form = {"action": "save", "text_0": SECOND_TEXT, "review": token}
        return client, url, form, owner, writer, first, reference, result

    def test_unspent_pre_release_form_cannot_mint_a_draft(self):
        client, url, form, _, _, first, _, _ = self.old_revision_request()
        self.restore_received_migrations()
        versions = LibraryResourceVersion.objects.filter(resource=first.resource)
        initial = list(versions.values_list("pk", flat=True))
        self.assertEqual(initial, [first.pk], "The unspent form should still name the current head when posted.")
        for attempt in ("first submission", "retry"):
            with self.subTest(attempt=attempt):
                response = client.post(url, form)
                self.assertContains(response, "This revision form has been retired.", status_code=409)
                self.assertEqual(list(versions.values_list("pk", flat=True)), initial,
                                 f"The {attempt} of the old signed form should preserve its sole governing version.")

    def test_saved_pre_release_draft_receipt_resolves_only_its_exact_request(self):
        client, url, form, owner, writer, first, reference, result = self.old_revision_request()
        request_uuid = UUID(signing.loads(form["review"], salt=FORM_SALT)["request"])
        draft = library_policy.draft_policy(credential=writer.credential, organism_uuid=owner.organism_id,
            resource_reference=reference, content=f"[#approval] {SECOND_TEXT}\n[#payment-result] {result}",
            authors=[writer.identity_id], predecessor_version_id=first.pk, request_uuid=request_uuid)
        self.restore_received_migrations()
        receipt = reverse("policy_draft_receipt", args=(owner.organism_id, reference, draft.version_number))
        self.assertRedirects(client.post(url, form), receipt, status_code=303, fetch_redirect_response=False)
        self.assertContains(client.get(receipt), "Version 2 is a draft. Version 1 still governs.")
        changed = client.post(url, form | {"text_0": "Different proposed words."})
        self.assertContains(changed, "This revision form has been retired.", status_code=409)
        versions = LibraryResourceVersion.objects.filter(resource=first.resource).order_by("version_number")
        self.assertEqual(list(versions.values_list("pk", flat=True)), [first.pk, draft.pk],
                         "Opening a historic receipt or retrying with different words should preserve exactly the two saved versions.")

    def test_pre_release_personal_payment_keeps_its_own_voted_wording(self):
        prepared = board_before_release(self)
        writer, proposer, parent, split = divided.parts(self, put_parent_forward=False, prepared_board=prepared)
        source = parent | {"thread_uuid": split["payment_child"], "credential": proposer.credential}
        words = "Approve £79 for the community room door repair."
        child = independent_suggestions.suggest(**source, version=divided.detail(source)["version"],
                                                changed_words=words, request_uuid=uuid4())
        before = divided.IndependentPaymentResultTests.check_payment_result(
            self, parent, split, child, proposer, writer, changed=True)
        self.restore_received_migrations()
        addressed = source | {"thread_uuid": child, "result_uuid": before["post_uuid"]}
        after = cq_reads.result_post(**addressed, detail=True)
        self.assertEqual((after["post_uuid"], after["wording"], after["count"]), (before["post_uuid"], words, before["count"]),
                         "Reopening the pre-release payment should retain its own decided words, vote and count.")

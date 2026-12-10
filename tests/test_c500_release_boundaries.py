"""Cross the installed release with a live settings ballot and a saved result, and exercise the due page."""
from datetime import timedelta
from uuid import uuid4

from django.test import TransactionTestCase, override_settings
from django.urls import reverse

from intevia.test_postgresql_backend import clock
from src.intevia.services import cq, cq_reads, discussion, policy_proposals
from tests import cq_settings_support as motions
from tests.test_c500_care_guidance import footprint
from tests.test_c500_followups import case_at_result, receipts
from tests.test_c500_mandates import read_mandate
from tests.test_c500_policy_settlement import settle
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

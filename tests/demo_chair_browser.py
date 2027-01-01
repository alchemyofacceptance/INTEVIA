"""A founder stands for Chair. Only the disposable test clock reaches the scheduled deadline."""
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch
from uuid import uuid4
from django.conf import settings
from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.test import override_settings
from django.urls import reverse
from intevia.test_postgresql_backend import clock
from src.intevia.services import cq,cq_reads,circle_commands
from core import models
from tests import election_support as fx,cq_authority_support as board
from tests.demo_topic_browser import founding,join,launch,capture,sync_playwright,signed_in


@override_settings(ALLOWED_HOSTS=["localhost","testserver"],INTEVIA_TIMED_EVENTS_WAKE=False)
class Chair(StaticLiveServerTestCase):
    from tests.test_cq_clarity import CQClarityTests
    topic=CQClarityTests.topic

    def test_chair(self):
        rules={"Chair":{"type":"OFFICE","place":"CHAIR","body":"GOVERNANCE","second":True}}
        with founding():
            lo,founder,scope,circle,citation=fx.owner(seats=4,elected=(),rules=rules,voting=False)
        role=fx.define_office(lo, founder,"CHAIR","GOVERNANCE","Chair",citation,board_members=True)
        fx.enable_voting(scope)
        with patch.object(fx.law,"add_member",join):
            for i in range(1,4):
                board.seat_trustee(lo,founder,circle,i)
        circle_commands.activate(**scope,circle_uuid=circle.circle_uuid,request_uuid=uuid4())
        proposal=fx.office_proposal(lo,founder,founder,role,self_proposed=True)
        election=fx.call(self,scope | {"circle_uuid":circle.circle_uuid},citation,provision="Chair",place="CHAIR")
        fx.nominate(election,founder,assignment=proposal.assignment_uuid)
        self.url=self.live_server_url+reverse("discussion_topic",args=[lo.organism_id,circle.circle_uuid,election["thread_uuid"]])
        with ThreadPoolExecutor(1) as pool:
            self.cookie=signed_in(founder).cookies[settings.SESSION_COOKIE_NAME].value
            pool.submit(self.show,True).result()
            phase=cq.phase(**election)
            self.assertEqual(phase["phase"],"PREPARATION")
            clock.advance_to(phase["deadline"])
            cq.catch_up(credential=founder.credential)
            ballot=cq_reads.vote_status(**election)["ballot"]
            self.assertIsNotNone(ballot)
            fx.cast(election,ballot,founder)
            self.cookie=signed_in(founder).cookies[settings.SESSION_COOKIE_NAME].value
            pool.submit(self.show,False).result()
        self.assertTrue(models.ContextualRoleAssignmentStateEvent.objects.filter(
            assignment=proposal,action="ASSIGN",resulting_state="ACTIVE").exists())
        from core.demo_steps import steps_for
        from src.intevia.services.public_courses import demonstration_steps_pending_join
        days = steps_for(founder)
        self.assertIsNotNone(days["chair_elected"])
        self.assertIsNone(days["decision_carried"])
        self.assertIsNone(days["decision_lost"])
        self.assertEqual(demonstration_steps_pending_join(founder)["chair_elected"], days["chair_elected"])
        print("The deadline was reached by the disposable test clock. Four votes installed the Chair; the Course reads that same step, not a practice decision.")

    def show(self,early):
        with sync_playwright() as pw:
            b,p=launch(pw,self)
            p.goto(self.url)
            capture(p,"12_nominations" if early else "13_election")
            part=p.locator("#demonstration-answers")
            for i in range(1 if early else 3):
                with p.expect_navigation(timeout=30000):
                    part.locator("article").nth(i).locator("button").first.click(timeout=8000)
                assert "could not be confirmed" not in p.locator("body").inner_text()
            if not early:
                capture(p,"14_chair")
            b.close()

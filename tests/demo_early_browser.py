"""Two fresh choices and a native result on the day of the call."""
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch
from uuid import uuid4
from django.conf import settings
from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.test import override_settings
from django.urls import reverse
from django.db import connection
from src.intevia.services import cq,cq_reads,circle_commands
from core import models
from tests import election_support as fx,cq_authority_support as board
from tests.demo_topic_browser import founding,join,launch,capture,sync_playwright,signed_in


@override_settings(ALLOWED_HOSTS=["localhost","testserver"],INTEVIA_TIMED_EVENTS_WAKE=False)
class Early(StaticLiveServerTestCase):
    from tests.test_cq_clarity import CQClarityTests
    topic=CQClarityTests.topic

    def test_chair(self):
        self.exercise(True)

    def test_default(self):
        self.exercise(False)

    def exercise(self, notice):
        self.notice = notice
        rules={"Chair":{"type":"OFFICE","place":"CHAIR","body":"GOVERNANCE","second":True}}
        if notice: rules["Chair"]["notice_days"]=14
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
            with connection.cursor() as cur:
                cur.execute("SELECT count(*) FROM demo_wait WHERE thread=%s AND at<nominations AND (notice IS NULL OR at<notice)", [election["thread_uuid"]])
                self.assertEqual(cur.fetchone()[0], 1)
            ballot=cq_reads.vote_status(**election)["ballot"]
            self.assertIsNotNone(ballot)
            fx.cast(election,ballot,founder)
            self.cookie=signed_in(founder).cookies[settings.SESSION_COOKIE_NAME].value
            pool.submit(self.show,False).result()
        self.assertTrue(models.ContextualRoleAssignmentStateEvent.objects.filter(
            assignment=proposal,action="ASSIGN",resulting_state="ACTIVE").exists())
        from core.demo_steps import steps_for
        result = steps_for(founder)
        self.assertIsNotNone(result["chair_elected"])
        self.assertIsNone(result["decision_carried"])
        print("Elected Chair credited separately.")
        print("The chosen waits ended before their deadlines. Four votes installed the Chair without a clock change.")

    def show(self,early):
        def record(page, name):
            if self.notice or name in ("20_choices", "23_result_page"):
                capture(page, name if self.notice else name+"_default")

        with sync_playwright() as pw:
            b,p=launch(pw,self)
            p.goto(self.url)
            if not early: record(p,"21_open")
            part=p.locator("#demonstration-answers")
            for i in range(1 if early else 3):
                with p.expect_navigation(timeout=30000):
                    part.locator("article").nth(i).locator("button").first.click(timeout=8000)
                assert "could not be confirmed" not in p.locator("body").inner_text()
            if early:
                for mode in ("wait", "now"):
                    assert p.locator("#demo-wait input:checked").count()==0
                    if mode=="wait":
                        record(p,"20_choices")
                    assert p.locator("#demo-wait input[type=radio]").count()==2
                    assert p.locator("body").inner_text().count("Nothing recorded here is a real decision.")==1
                    assert "Close this demonstration organisation" not in p.locator("body").inner_text()
                    p.check(f'#demo-wait [name=choice][value={mode}]')
                    with p.expect_navigation(timeout=30000):
                        p.locator("#demo-wait button").click()
                    if mode=="wait":
                        assert "The dates stay" in p.locator("body").inner_text()
                        record(p,"20b_wait")
            else:
                record(p,"22_early_result")
            assert "The wait was ended early" in p.locator("body").inner_text()
            if not early:
                p.get_by_text("View vote result", exact=True).first.click()
                record(p, "23_result_page")
                text=p.locator("body").inner_text()
                assert "The wait was ended early" in text and "on behalf of Fern" in text
            b.close()

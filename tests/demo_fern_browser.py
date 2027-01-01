"""A represented nominee consents on the native office path and is elected."""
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
from tests.demo_topic_browser import founding,join,signed_in
from core import demonstration
from tests.demo_walk849 import launch,capture,sync_playwright


@override_settings(ALLOWED_HOSTS=["localhost","testserver"],INTEVIA_TIMED_EVENTS_WAKE=False)
class Fern(StaticLiveServerTestCase):
    from tests.test_cq_clarity import CQClarityTests
    topic=CQClarityTests.topic

    def test_fern(self):
        notice = True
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
        fern = demonstration.subjects(lo.pk)[0]
        election=fx.call(self,scope | {"circle_uuid":circle.circle_uuid},citation,provision="Chair",place="CHAIR")
        fx.nominate(election,fern,by=founder)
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
            assignment__membership__identity=fern,assignment__role_definition=role,action="ASSIGN",resulting_state="ACTIVE").exists())
        from core.demo_steps import steps_for
        result = steps_for(founder)
        self.assertIsNotNone(result["chair_elected"])
        self.assertIsNone(result["decision_carried"])
        print("Elected Chair credited separately.")
        print("The chosen waits ended before their deadlines. Four votes installed the Chair without a clock change.")

        with connection.cursor() as cur:
            cur.execute("""SELECT count(*) FROM demo_press p JOIN core_cqact a ON a.act_uuid=p.k
                WHERE p.principal=%s AND p.person=%s AND p.op='ELECT_CONSENT'
                AND a.actor_id=p.person AND p.tx=a.execution_xid AND a.operation=p.op""",[founder.pk,fern.pk])
            self.assertEqual(cur.fetchone(), (1,))
        print("One founder press, one native consent, Fern elected Chair.")

    def show(self,early):
        with sync_playwright() as pw:
            b,p=launch(pw,self)
            p.goto(self.url)
            part=p.locator("#demonstration-answers")
            def click(button):
                with p.expect_navigation(timeout=30000):
                    button.click(timeout=30000)
                assert "could not be confirmed" not in p.locator("body").inner_text()
            if early:
                self.assertEqual(part.locator(":scope > :first-child").inner_text(),
                                 "Answers from the made-up trustees")
                self.assertEqual(part.locator(":scope > p").all_inner_texts(), [
                    "Give each answer separately. Your own answer stays with you.",
                    "Only the Chair can do some things. To try those, stand for Chair yourself.",
                ])
                capture(p,"03_nominee")
                click(part.get_by_role("button",name="Accept the nomination for Fern"))
                capture(p,"04_accepted")
                click(part.locator("article").nth(1).locator("button").first)
                p.check('#demo-wait [name=choice][value=now]')
                click(p.locator("#demo-wait button"))
            else:
                for i in range(3):
                    click(part.locator("article").nth(i).locator("button").first)
                capture(p,"05_elected")
                p.get_by_text("View vote result", exact=True).first.click()
                capture(p,"06_record")
                assert "accepted the nomination on behalf of Fern" in p.locator("body").inner_text()
            b.close()

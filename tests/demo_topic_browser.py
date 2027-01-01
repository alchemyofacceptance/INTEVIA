"""Real Topic GETs and individual founder presses on disposable Boards."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from unittest.mock import patch
from uuid import uuid4

from django.conf import settings
from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.db import connection
from django.test import override_settings
from django.urls import reverse
from core import demonstration as demo, board_confirmation
from src.intevia.services import cq, cq_reads, discussion
from tests import test_board_discussion_count as fx
from tests.demo_browser import launch, capture, sync_playwright
from tests.test_uc1_office_page import signed_in


from contextlib import contextmanager


@contextmanager
def founding():
    service=fx.law.formation.OrganismFormationService
    native=service.found_living_organism
    register=fx.law.support.register_test_learner
    with patch.object(fx.law.support,"register_test_learner",
                      lambda **kwargs:register(**(kwargs | {"display_name":"Rowan Vale"}))), patch.object(service,"found_living_organism",lambda svc,cmd:native(
        svc,replace(cmd,demonstration=True,name="Fennimere Meadow Trust"))):
        yield


def join(owner):
    people=demo.create_people(owner, owner.founder_identity,3)
    person=people[fx.law.models.OrganismMembership.objects.filter(living_organism=owner).count()-1]
    demo.admit(owner,owner.founder_identity,person)
    return person


@override_settings(ALLOWED_HOSTS=["localhost","testserver"],INTEVIA_TIMED_EVENTS_WAKE=False)
class TopicWalk(StaticLiveServerTestCase):
    topic=fx.BoardDiscussionCountTests.topic

    def test_walk(self):
        with founding(), patch.object(fx.law,"add_member",join):
            owner,scope,people,circle=fx.board_with_clause([("majority",fx.MAJORITY)],seats=4)
        self.cookie=signed_in(people[0]).cookies[settings.SESSION_COOKIE_NAME].value
        scope=scope | {"circle_uuid":circle.circle_uuid}
        discussion.ensure_board(**scope,request_uuid=uuid4())
        category=next(c["category_uuid"] for c in discussion.board_categories(**scope)["categories"]
                      if c["functional_code"]=="DISCUSSION")
        first=board_confirmation.open_vote(scope["credential"],owner.organism_id,(circle.circle_uuid,category))
        self.decide(scope | {"thread_uuid":first},True)
        self.assertFalse(board_confirmation.waiting(owner.organism_id))
        journey,_,topic=self.topic(scope,title="Repair the meadow gate",markdown="Replace the broken gate beside the river.")
        cq.put_forward(**journey,request_uuid=uuid4(),version_uuid=topic["version"])
        self.decide(journey,False)
        from core.demo_steps import steps_for
        result = steps_for(people[0])
        self.assertIsNone(result["decision_lost"])
        self.assertIsNone(result["decision_carried"])
        print("No lost-decision credit for service-generated wording.")

    def decide(self, scope, confirm):
        if confirm:
            cq.mark_prepared(**scope,request_uuid=uuid4())
        self.url=self.live_server_url+reverse("discussion_topic",args=[scope["organism_uuid"],
                  scope["circle_uuid"],scope["thread_uuid"]])
        with ThreadPoolExecutor(1) as pool:
            pool.submit(self.steps,"clarity",confirm).result()
            ballot=cq_reads.vote_status(**scope)["ballot"]
            self.assertIsNotNone(ballot)
            cq.answer(**scope,request_uuid=uuid4(),ballot_uuid=ballot,choice="QUALIFIED" if confirm else "NOT_QUALIFIED")
            pool.submit(self.steps,"answer",confirm).result()
        with connection.cursor() as cur:
            cur.execute("SELECT facts->'count'->>'participated',facts->'count'->>'qualified' FROM core_cqact WHERE thread_uuid=%s AND operation='SETTLE'",[scope["thread_uuid"]])
            self.assertEqual(cur.fetchall(),[("4","4")] if confirm else [("3","2")])
            cur.execute("SELECT count(*) FROM demo_press WHERE thread=%s AND op='ANSWER'",[scope["thread_uuid"]])
            self.assertEqual(cur.fetchone(),(3 if confirm else 2,))
            if not confirm:
                cur.execute("""SELECT operation, ordinal, facts->>'due' IS NOT NULL, request#>>'{attachment,kind}'
                    FROM core_cqact WHERE thread_uuid=%s AND operation IN ('INITIATE','PREPARED')""",[scope["thread_uuid"]])
                print("Preparation facts",cur.fetchall())
        print("Verified settlement and represented receipts, confirmation",confirm,flush=True)

    def steps(self,stage,confirm):
        with sync_playwright() as pw:
            b,p=launch(pw,self)
            p.goto(self.url)
            if stage=="clarity" and not confirm:
                capture(p,"24_preparation")
                p.locator("#demo-preparation a").first.click()
                assert "Preparation stays open" in p.locator("body").inner_text()
                p.locator("#demo-preparation a").last.click()
                capture(p,"25_preview")
                with p.expect_navigation(timeout=30000):
                    p.get_by_text("Proceed to Clarity", exact=True).first.click()
            def act(label):
                part=p.locator("#demonstration-answers")
                print("Action",label,flush=True)
                with p.expect_navigation(timeout=25000):
                    part.get_by_role("button",name=label,exact=True).click()
                assert "could not be confirmed" not in p.locator("body").inner_text()
            if stage=="clarity":
                if not confirm:
                    capture(p,"09_clarity")
                    p.locator("textarea[name=markdown]").first.fill("Can the gate still open both ways?")
                    act("Ask a question for Fern")
                    p.locator("textarea[name=basis]").last.fill("My family makes gates.")
                    act("Declare a conflict for Lark")
                for who in ("Fern","Reed","Lark") if confirm else ("Fern","Reed"):
                    act("I am clear for "+who)
            else:
                if not confirm:
                    capture(p,"10_vote")
                for who in ("Fern","Reed","Lark") if confirm else ("Fern","Reed"):
                    act("For — answer for "+who)
                capture(p,"08_confirmed" if confirm else "11_result")
            b.close()

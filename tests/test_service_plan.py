"""Directions 835 and 841: calendar-day chart, compact plan and its writing boundary."""
from datetime import date, datetime, timezone
from types import SimpleNamespace
from uuid import uuid4
from zoneinfo import ZoneInfo

from django.db import IntegrityError, transaction
from django.template.loader import render_to_string
from django.test import SimpleTestCase, TransactionTestCase, override_settings
from django.urls import reverse

from core import models, paging, service_plan, service_projects
from tests import test_circle_vacancy_episode as vacancy
from tests.test_uc1_office_page import signed_in


def day(n):
    return date(2027, 1, n)


def stamp(n):
    return datetime(2027, 1, n, 23, 59, tzinfo=timezone.utc) if n else None


def row(start=None, finish=None, began=None, ended=None, status="NOT_STARTED"):
    return SimpleNamespace(planned_start=day(start) if start else None,
                           planned_finish=day(finish) if finish else None,
                           started_at=stamp(began), ended_at=stamp(ended), status=status)


class CalendarPlanTests(SimpleTestCase):
    def facts(self, activity, due=10, today=12, zone=timezone.utc):
        return service_plan._facts(activity, day(today), day(due) if due else None, zone)

    def colours(self, facts):
        return [(date.fromordinal(a).day, date.fromordinal(b-1).day, c, o)
                for a,b,c,o in facts["spans"]]

    def chart(self, activities, due=10, page=1, can=True, today=12, links=True):
        project = SimpleNamespace(due_at=stamp(due), stopped_at=None, status="IN_PROGRESS")
        listed = [dict(title=f"Activity {n}", holder="Fennimere member", line="Held by Fennimere member", url=f"/act/{n}/" if links else "")
                  for n in range(len(activities))]
        paged = paging.page_list(listed, {"page":str(page)}, page_key="page",size_key="show",
                                 anchor="activities",label="activities")
        return service_plan.make(project, activities, listed, paged, can_plan=can,
                                 zone=timezone.utc, today=day(today))

    def test_finish_on_its_day_is_green(self):
        f = self.facts(row(1,5,1,5,"COMPLETE"))
        self.assertEqual(self.colours(f), [(1,5,"green",False)])
        self.assertEqual(f["words"], "Done on time")

    def test_finished_late_cuts_after_own_day(self):
        self.assertEqual(self.colours(self.facts(row(1,5,1,7,"COMPLETE"))),
                         [(1,5,"green",False),(6,7,"amber",False)])

    def test_red_trumps_amber_after_project_day(self):
        f = self.facts(row(1,5,1,13,"COMPLETE"))
        self.assertEqual(self.colours(f), [(1,5,"green",False),(6,10,"amber",False),(11,13,"red",False)])
        self.assertEqual(f["ring"], "red")

    def test_project_due_before_own_due_still_turns_red(self):
        self.assertEqual(self.colours(self.facts(row(1,15,1,12,"COMPLETE"))),
                         [(1,10,"green",False),(11,12,"red",False)])

    def test_equal_red_pieces_join_at_activity_finish(self):
        self.assertEqual(self.colours(self.facts(row(1,11,1,13,"COMPLETE"),due=10)),
                         [(1,10,"green",False),(11,13,"red",False)])

    def test_outer_edges_only(self):
        p,_=self.chart([row(1,5,1,12,"COMPLETE")])
        bars=p["rows"][0]["bars"]
        self.assertEqual([(b["first"],b["last"]) for b in bars],[(True,False),(False,False),(False,True)])

    def test_new_rows_keeps_values_when_adding(self):
        data={"activity_rows":"1","a1_name":"Check | gate","a1_planned_start":"2027-01-01","a1_planned_finish":"2027-01-05"}
        rows=service_plan.new_rows(data,add=True)
        self.assertEqual(len(rows),2)
        self.assertEqual(service_plan.read_rows(rows),[("Check | gate",day(1),day(5))])

    def test_new_rows_refuses_reversed_days(self):
        rows=service_plan.new_rows({"activity_rows":"1","a1_name":"Check gate","a1_planned_start":"2027-01-05","a1_planned_finish":"2027-01-01"})
        self.assertIsNone(service_plan.read_rows(rows))
        self.assertEqual(rows[0]["error"],service_plan.ORDER)

    def test_running_purple_and_future_outline(self):
        self.assertEqual(self.colours(self.facts(row(1,15,1,status="IN_PROGRESS"),due=None)),
                         [(1,12,"purple",False),(13,15,"planned",True)])

    def test_running_late_cut(self):
        self.assertEqual(self.colours(self.facts(row(1,5,1,status="IN_PROGRESS"))),
                         [(1,5,"purple",False),(6,10,"amber",False),(11,12,"red",False)])

    def test_without_own_day_can_be_red_never_amber(self):
        self.assertEqual(self.colours(self.facts(row(began=1,ended=12,status="COMPLETE"))),
                         [(1,10,"green",False),(11,12,"red",False)])

    def test_without_project_day_never_red(self):
        self.assertEqual(self.colours(self.facts(row(1,5,1,12,"COMPLETE"),due=None)),
                         [(1,5,"green",False),(6,12,"amber",False)])

    def test_neither_due_day_is_green_but_not_called_on_time(self):
        f=self.facts(row(began=1,ended=12,status="COMPLETE"),due=None)
        self.assertEqual((f["ring"],f["words"]),("green","Done"))

    def test_future_plan_is_early_warning_and_never_red(self):
        self.assertEqual(self.colours(self.facts(row(8,15),today=3)),
                         [(8,10,"planned",True),(11,15,"amber",True)])

    def test_late_unstarted_is_wholly_amber(self):
        f=self.facts(row(8,15))
        self.assertEqual(self.colours(f),[(8,15,"amber",True)])
        self.assertTrue(f["words"].startswith("Late"))

    def test_one_planned_day_is_a_one_day_mark(self):
        self.assertEqual(self.colours(self.facts(row(finish=15),due=None)),[(15,15,"planned",True)])

    def test_no_days_no_bar(self):
        self.assertEqual(self.facts(row())["spans"],[])
        self.assertIn("No dates yet", self.facts(row())["words"])

    def test_no_chart_and_authorised_helper(self):
        p,_=self.chart([row()])
        self.assertFalse(p["show"])
        self.assertIn("Set the planned days",render_to_string("core/components/service_plan.html",{"plan":p}))

    def test_no_chart_and_no_unauthorised_helper(self):
        p,_=self.chart([row()],can=False)
        self.assertNotIn("Set the planned days",render_to_string("core/components/service_plan.html",{"plan":p}))

    def test_legend_with_project_due(self):
        p,_=self.chart([row(1,3)])
        html=render_to_string("core/components/service_plan.html",{"plan":p})
        for words in ("After the project was due","Planned past the project's due date","Project due,","Today,"):
            self.assertIn(words,html)

    def test_legend_without_project_due(self):
        p,_=self.chart([row(1,3)],due=None)
        html=render_to_string("core/components/service_plan.html",{"plan":p})
        self.assertNotIn("Project due,",html)
        self.assertNotIn("Planned past the project's due date",html)
        self.assertIn("Today,",html)

    def test_one_link_per_activity(self):
        p,_=self.chart([row(1,3)])
        self.assertEqual(render_to_string("core/components/service_plan.html",{"plan":p}).count('href="/act/0/"'),1)

    def test_no_link_when_list_has_none(self):
        p,_=self.chart([row(1,3)],links=False)
        self.assertNotIn("plan-link",render_to_string("core/components/service_plan.html",{"plan":p}))

    def test_ring_counts_finished_only(self):
        _,r=self.chart([row(1,5,1,5,"COMPLETE"),row(1,5,1,7,"COMPLETE"),
                        row(1,5,1,12,"COMPLETE"),row(1,5,1,status="IN_PROGRESS")])
        self.assertEqual([(p["colour"],p["arc"]) for p in r["plan_segments"]],
                         [("green",25),("amber",25),("red",25)])
        self.assertEqual(r["plan_words"],"1 on time · 1 late · 1 after the project was due")

    def test_ring_red_project_note(self):
        _,r=self.chart([row(1,5)])
        self.assertEqual(r["plan_note"],"This project is late")

    def test_ring_amber_activity_note(self):
        _,r=self.chart([row(1,5)],due=15)
        self.assertEqual(r["plan_note"],"1 activity is late")

    def test_today_uses_organisation_day(self):
        f=self.facts(row(1,5,1,5,"COMPLETE"),zone=ZoneInfo("Pacific/Auckland"))
        self.assertEqual(f["ring"],"amber")

    def test_markers_meet_end_of_inclusive_days(self):
        p,_=self.chart([row(1,15,1,status="IN_PROGRESS")],due=10,today=12)
        red=next(b for b in p["rows"][0]["bars"] if b["colour"]=="red")
        self.assertEqual(p["due"],red["left"])
        self.assertAlmostEqual(p["today"],red["left"]+red["width"],places=5)

    def test_scale_one_day(self):
        a=day(1).toordinal()
        self.assertEqual(len(service_plan.scale(a,a+1)),1)

    def test_scale_two_years(self):
        a=day(1).toordinal()
        self.assertLessEqual(len(service_plan.scale(a,a+731)),6)

    def test_page_two_keeps_scale(self):
        activities=[row(1,3)]*10+[row(20,25)]
        first,_=self.chart(activities)
        second,_=self.chart(activities,page=2)
        self.assertEqual(first["ticks"],second["ticks"])
        self.assertEqual(len(second["rows"]),1)
        self.assertEqual(second["rows"][0]["title"],"Activity 10")

    def test_plain_start_optional_input(self):
        self.assertEqual(service_plan.plain_activities("One | 2027-01-01 |\nTwo"),[("One | 2027-01-01 |",None,None),("Two",None,None)])


@override_settings(ALLOWED_HOSTS=["testserver"])
class PlanWritingTests(TransactionTestCase):
    def setUp(self):
        self.fx,self.circle=vacancy.form_with_members()
        self.lo,self.me=self.fx.lo,self.fx.fx.founder_member.identity
        self.project=service_projects.start_plain(self.circle,self.me,key=uuid4(),name="Meadow work",
            description="A project.",leader=self.me,due_at=stamp(15),activities=[("First",day(1),day(5))])
        self.client=signed_in(self.me)

    def address(self,name):
        return reverse(name,args=[self.lo.organism_id,self.circle.circle_uuid,self.project.project_uuid])

    def test_start_persists_two_dates(self):
        a=self.project.activities.get()
        self.assertEqual((a.planned_start,a.planned_finish),(day(1),day(5)))

    def test_add_page_writes_optional_days(self):
        self.client.post(self.address("service_project_add"),{"title":"Second","key":str(uuid4()),
                         "planned_start":"2027-01-06","planned_finish":"2027-01-07"})
        a=self.project.activities.get(title="Second")
        self.assertEqual((a.planned_start,a.planned_finish),(day(6),day(7)))

    def test_add_page_refuses_reversed_days(self):
        response=self.client.post(self.address("service_project_add"),{"title":"Second","key":str(uuid4()),
                         "planned_start":"2027-01-07","planned_finish":"2027-01-06"},follow=True)
        self.assertContains(response,service_plan.ORDER,status_code=400)
        self.assertContains(response,'value="Second"',status_code=400)
        self.assertContains(response,'value="2027-01-07"',status_code=400)
        self.assertContains(response,'value="2027-01-06"',status_code=400)
        self.assertEqual(self.project.activities.count(),1)

    def test_database_refuses_reversed_days(self):
        with self.assertRaises(IntegrityError),transaction.atomic():
            self.project.activities.update(planned_start=day(7),planned_finish=day(6))

    def test_one_finish_has_one_day_on_the_activitys_page(self):
        """In an organisation east of Greenwich the page gives the day that the plan counts by, and no second one."""
        models.OrganisationClock.objects.update_or_create(living_organism=self.lo, defaults={"zone": "Pacific/Kiritimati"})
        a = self.project.activities.get()
        service_projects.take(a, self.me)
        a.refresh_from_db()
        service_projects.complete(a, self.me, {})
        self.project.activities.update(started_at=datetime(2027, 1, 2, 12, tzinfo=timezone.utc), ended_at=datetime(2027, 1, 5, 12, tzinfo=timezone.utc))
        page = self.client.get(reverse("service_activity", args=[
            self.lo.organism_id, self.circle.circle_uuid, self.project.project_uuid, a.activity_uuid]))
        self.assertContains(page, "Finished</dt><dd>6 January 2027")
        self.assertContains(page, "on 6 January 2027.")
        self.assertNotContains(page, "on 5 January 2027.")
        self.assertContains(self.client.get(self.address("service_project")), "Done · 1 day late")

    def test_completed_activity_keeps_dates(self):
        a=self.project.activities.get()
        self.project.activities.update(status="COMPLETE")
        with self.assertRaises(service_projects.Refused):
            service_projects.correct(self.project,self.me,name=self.project.name,description=self.project.description,
                leader=service_projects.UNCHANGED,due_at=self.project.due_at,titles={},plans={a.pk:(day(2),day(3))})
        a.refresh_from_db()
        self.assertEqual((a.planned_start,a.planned_finish),(day(1),day(5)))

    def test_correct_page_updates_open_dates(self):
        a=self.project.activities.get()
        resp=self.client.post(self.address("service_project_correct"),{"name":self.project.name,
            "description":self.project.description,"leader":str(self.me.pk),"due":"2027-01-15",
            f"a{a.pk}_planned_start":"2027-01-02",f"a{a.pk}_planned_finish":"2027-01-04"})
        self.assertEqual(resp.status_code,302)
        a.refresh_from_db()
        self.assertEqual((a.planned_start,a.planned_finish),(day(2),day(4)))

    def test_project_page_shows_plan(self):
        page=self.client.get(self.address("service_project"))
        self.assertContains(page,"The plan")
        self.assertContains(page,'class="measures project-measures"')

    def test_chart_replaces_list_and_detail_keeps_days(self):
        page=self.client.get(self.address("service_project"))
        a=self.project.activities.get()
        url=reverse("service_activity",args=[self.lo.organism_id,self.circle.circle_uuid,self.project.project_uuid,a.activity_uuid])
        self.assertContains(page,url,count=1)
        self.assertNotContains(page,'id="activities-heading"')
        self.assertNotContains(page,"Planned finish 5 January")
        self.assertContains(page,"Add an activity")
        detail=self.client.get(url)
        self.assertContains(detail,"Planned start")
        self.assertContains(detail,"5 January 2027")
        self.project.activities.update(planned_start=None,planned_finish=None)
        page=self.client.get(self.address("service_project"))
        self.assertContains(page,'id="activities-heading"')
        self.assertContains(page,'class="measures project-measures"')

    def test_new_project_activity_rows_are_kept_and_saved(self):
        url=reverse("service_new",args=[self.lo.organism_id,self.circle.circle_uuid])
        data={"key":str(uuid4()),"name":"New plan","description":"A gate.","leader":str(self.me.pk),"due":"",
              "activity_rows":"1","a1_name":"Survey","a1_planned_start":"2027-01-01","a1_planned_finish":"2027-01-05"}
        page=self.client.post(url,data|{"do":"add_activity"})
        self.assertContains(page,'name="a2_name"')
        self.assertContains(page,'value="2027-01-05"')
        self.assertNotContains(page,"YYYY-MM-DD")
        data.update(activity_rows="2",a2_name="Plant")
        refused=self.client.post(url,data|{"a1_planned_finish":"2026-12-31"})
        self.assertContains(refused,service_plan.ORDER,status_code=400)
        self.assertContains(refused,'value="Plant"',status_code=400)
        self.assertFalse(models.ServiceProject.objects.filter(name="New plan").exists())
        self.assertEqual(self.client.post(url,data).status_code,302)
        project=models.ServiceProject.objects.get(name="New plan")
        self.assertEqual(list(project.activities.values_list("title","planned_start","planned_finish")),[("Survey",day(1),day(5)),("Plant",None,None)])

    def test_other_member_cannot_add_planned_activity(self):
        from tests.test_service_new import add_member
        outsider = add_member(self.lo)
        with self.assertRaises(service_projects.Refused):
            service_projects.add_activity(self.project,outsider,"Not mine",planned_start=day(1))
        self.assertEqual(self.project.activities.count(),1)


class PlanMigrationInventoryTests(SimpleTestCase):
    def test_plan_is_forward_of_0650_and_has_no_new_seed_or_trigger(self):
        from django.db.migrations.loader import MigrationLoader
        from verification.isolation import state
        from verification.route import Route
        graph=MigrationLoader(None).graph
        leaf=("core","0710_service_activity_plan")
        previous=("core","0690_cancelled_event_email")
        self.assertIn(("core","0650_the_boards_voting_policy_counts"),graph.forwards_plan(leaf))
        self.assertEqual(graph.node_map[leaf].parents, {graph.node_map[previous]})
        self.assertIn(previous,graph.forwards_plan(leaf))
        current, = graph.leaf_nodes("core")
        self.assertIn(leaf, graph.forwards_plan(current))
        self.assertEqual(Route.core_head(),current[1])
        self.assertEqual(state.REQUIRED_TRIGGER_COUNT[leaf[1]],state.REQUIRED_TRIGGER_COUNT[previous[1]])
        self.assertEqual(state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[leaf[1]],state.MIGRATION_SEED_ROW_COUNTS_BY_HEAD[previous[1]])


from tests.test_service_work import Voted, uc2


@override_settings(ALLOWED_HOSTS=["testserver"], PASSWORD_HASHERS=uc2.FIXTURE_HASHERS, INTEVIA_TIMED_EVENTS_WAKE=False)
class DecisionPlanTests(Voted, TransactionTestCase):
    def setUp(self):
        self.seat()
        self.vote()
        spending=self.law().proposal
        self.client=signed_in(self.trustee)
        self.said={"law":str(spending),"kind":"several","name":"Meadow work","about":"Care for the meadow.",
                   "leader":str(self.trustee.pk),"due":"2027-01-15","rows":"2",
                   "a1_name":"Survey","a1_text":"Survey the paths.","a1_planned_start":"2027-01-01",
                   "a1_planned_finish":"2027-01-05","a2_name":"Plant","a2_text":"Sow the seeds."}

    def test_decision_start_keeps_plan(self):
        from core import service_work
        response=self.client.post(self.form,self.said|{"do":"start"})
        self.assertEqual(response.status_code,302)
        work=service_work.current(self.result)
        page=self.client.get(reverse("service_project",args=[self.org,self.board.circle_uuid,work.project_uuid]))
        self.assertContains(page,'class="measures project-measures"')
        a=work.activities.get(position=1)
        self.assertEqual((a.planned_start,a.planned_finish),(day(1),day(5)))

    def test_decision_start_refuses_reversed_days(self):
        from core import service_work
        response=self.client.post(self.form,self.said|{"do":"start","a1_planned_finish":"2026-12-31"})
        self.assertContains(response,service_plan.ORDER,status_code=400)
        self.assertIsNone(service_work.current(self.result))

    def test_decision_add_and_correct_keep_dates(self):
        from core import service_work
        self.client.post(self.form,self.said|{"do":"start"})
        project=service_work.current(self.result)
        coords=[self.org,self.board.circle_uuid,project.project_uuid]
        add=reverse("service_work_add",args=coords)
        response=self.client.post(add,{"name":"Record","words":"Record the growth.",
            "planned_start":"2027-01-06","planned_finish":"2027-01-07"})
        self.assertEqual(response.status_code,302)
        a=project.activities.get(title="Record")
        self.assertEqual((a.planned_start,a.planned_finish),(day(6),day(7)))
        correct=reverse("service_project_correct",args=coords)
        form=self.client.get(correct)
        submitted={"name":project.name,"about":project.description,"due":"2027-01-15","shown":form.context["shown"]}
        for one in project.activities.all():
            submitted.update({f"a{one.pk}_name":one.title,f"a{one.pk}_text":one.description})
        submitted.update({f"a{a.pk}_planned_start":"2027-01-07",f"a{a.pk}_planned_finish":"2027-01-08"})
        response=self.client.post(correct,submitted)
        self.assertEqual(response.status_code,302)
        a.refresh_from_db()
        self.assertEqual((a.planned_start,a.planned_finish),(day(7),day(8)))

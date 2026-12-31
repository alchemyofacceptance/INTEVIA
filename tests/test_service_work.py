"""Work made from a decision (direction 588): who may start it, once, and whose it is."""
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest import mock
from dataclasses import replace
from uuid import uuid4

from django.db import IntegrityError, connections, transaction
from django.test import TransactionTestCase, override_settings
from django.urls import reverse

from core import home_notices, models, service_projects, service_work, service_work_law, service_work_pages
from src.intevia.services import circle_commands, cq, cq_reads, law_acts
from tests import test_uc2_pages as uc2
from tests import committee_support, test_election_mandates as mandates, test_law_acts as acts
from tests.test_f0_ui import Markup
from tests.test_law_acts import add_member
from tests.test_law_records import Document
from tests.test_meeting_open import Ballot
from tests.test_uc1_office_page import signed_in

Done = service_projects.ActivityStatus.COMPLETE


class Voted:
    """A Board of three with its Chair, and one vote. `founder`, `chair` and `trustee` sit on it; `member` does not."""

    def seat(self):
        self.lo, self.board, self.founder, self.chair, self.trustee = uc2.seated_board(chair_indices=(1,), coordinator_index=2)
        self.people = (self.founder, self.chair, self.trustee)
        self.org = self.lo.organism_id

    def vote(self, title="Mend the footbridge", choice="QUALIFIED", markdown="Mend it before Easter."):
        support = uc2.post_support.DiscussionPostTests()
        args = support.board(self.lo, self.trustee, self.board) | {"credential": self.trustee.credential}
        topic = support.start(args, topic_type="SUGGESTION", title=title, markdown=markdown)
        scope = support.read_args(args) | {"thread_uuid": topic["thread"]}
        cq.put_forward(**scope, version_uuid=topic["version"], request_uuid=uuid4())
        cq.mark_prepared(**scope, request_uuid=uuid4())
        ballot = cq_reads.vote_status(**scope)["ballot"]
        for person in self.people:
            cq.answer(**(scope | {"credential": person.credential}), ballot_uuid=ballot, choice=choice, request_uuid=uuid4())
        self.thread, self.result = topic["thread"], cq_reads.vote_status(**scope, ballot_uuid=ballot)["result_uuid"]
        places = [self.org, self.board.circle_uuid, self.thread, self.result]
        self.decision, self.form = reverse("discussion_result", args=places), reverse("service_work_start", args=places)

    def law(self, content="# Spending Procedure\n[#1] The Board agrees each repair.\n[#2] Two quotes come first."):
        self.document = Document(self.founder, content=content)
        spec = acts.adoption(self.lo, self.document, "PROCEDURE")
        self.assertEqual(law_acts.OrganismLawService().adopt_law(acts.command(self.founder, spec)).status, "ADOPT")
        return spec

    def change(self, was, content="# Spending Procedure\n[#1] The Board agrees each repair.\n[#2] Three quotes come first."):
        version = self.document.service.create_successor_version(
            identity=self.document.author, resource_id=self.document.name, content=content, evidence_reference="fixture:law:" + uuid4().hex)
        self.document.transition("publish_library_resource")
        now = replace(was, proposal=uuid4(), predecessor=was.proposal, version=version.version_number)
        self.assertEqual(law_acts.OrganismLawService().adopt_law(acts.command(self.founder, now)).status, "ADOPT")
        return now

    def second_coordinator(self, circle):
        """A member with no seat on the Board, whom the founder adds as another Coordinator of this Circle."""
        person, address = add_member(self.lo), reverse("circle_coordinator", args=[self.org, circle.circle_uuid])
        committee_support.join({"credential": self.founder.credential, "organism_uuid": self.org}, circle, person)
        holder, asked = signed_in(self.founder), signed_in(person)
        form = holder.get(address).context
        member, = [value for value, *_ in form["candidates"]]
        holder.post(address, {"command": form["ask"], "member": member})
        asked.post(address, {"command": asked.get(address).context["asked"][0]["consent"]})
        holder.post(address, {"command": holder.get(address).context["accepted"][0]["complete"]})
        self.assertIn(person.pk, service_projects.starters(circle))
        return person

    def circle(self, by, name):
        made = circle_commands.form(credential=by.credential, organism_uuid=self.org, circle_uuid=uuid4(), kind="GENERIC",
                                    purpose=name, name=name, short_label=name.replace(" ", "-")[:14], request_uuid=uuid4())
        return models.Circle.objects.get(circle_uuid=made.circle_uuid)

    def begin(self, by, leader=None, **said):
        return service_work.start(self.board, self.thread, self.result, by, **{
            "name": "Mend the footbridge", "about": "Find a carpenter.", "leader": leader or by, "due_at": None} | said)


@override_settings(ALLOWED_HOSTS=["testserver"], PASSWORD_HASHERS=uc2.FIXTURE_HASHERS, INTEVIA_TIMED_EVENTS_WAKE=False)
class StartWorkTests(Voted, TransactionTestCase):
    def setUp(self):
        self.seat()

    def test_any_trustee_starts_and_finishes_one_activity_from_the_votes_page(self):
        """A trustee with no office starts the work from a carried vote, holds it at once, and finishes it."""
        self.vote()
        client = signed_in(self.trustee)
        self.assertContains(client.get(self.decision), self.form)
        self.assertContains(client.get(self.form), 'value="Mend the footbridge"')
        sent = client.post(self.form, {"do": "start", "name": "Mend it", "about": "Find a **carpenter**.",
                                       "leader": str(self.trustee.pk), "due": ""})
        project = service_work.current(self.result)
        row = project.activities.get()
        self.assertRedirects(sent, service_work_pages.address(project, self.org), fetch_redirect_response=False)
        self.assertEqual((project.leader, row.holder, row.status), (self.trustee, self.trustee, "IN_PROGRESS"))
        page = client.get(sent["Location"])
        self.assertContains(page, "<strong>carpenter</strong>")
        self.assertContains(page, "Mend it before Easter.")
        self.assertEqual(client.post(sent["Location"], {"do": "complete", "shown": page.context["shown"], "did": "Mended."}).status_code, 302)
        project.refresh_from_db()
        self.assertEqual(project.status, "COMPLETE")
        with self.assertRaises(service_projects.Refused):
            service_projects.add_activity(project, self.trustee, "Not a second activity")
        self.assertContains(client.get(sent["Location"]), "Mended.")
        self.assertNotContains(client.get(self.decision), self.form)

    def test_the_road_is_shut_to_others_and_to_a_vote_that_did_not_carry(self):
        """A member with no seat, and a trustee after a vote that failed, get no form; and the database refuses both."""
        self.vote()
        member = add_member(self.lo)
        outsider = signed_in(member)
        self.assertContains(outsider.get(self.decision), "No work has started from this decision yet.")
        self.assertNotContains(outsider.get(self.decision), self.form)
        self.assertEqual((outsider.get(self.form).status_code, outsider.post(self.form, {"do": "start"}).status_code), (404, 404))
        with mock.patch.object(service_work, "may_begin", return_value=True), self.assertRaises(service_projects.Refused):
            self.begin(member, leader=self.trustee)
        self.vote(title="Sell the meadow", choice="NOT_QUALIFIED")
        self.assertEqual(signed_in(self.trustee).get(self.form).status_code, 404)
        with mock.patch.object(service_work, "may_begin", return_value=True), self.assertRaises(service_projects.Refused):
            self.begin(self.trustee)
        self.assertEqual(models.ServiceProject.objects.count(), 0)

    def test_two_presses_at_once_make_one_piece_of_work(self):
        """Two trustees who press at the same moment get the same work, with one activity."""
        self.vote()
        gate = Barrier(2)

        def press(person):
            try:
                gate.wait(timeout=15)
                return self.begin(person).pk
            finally:
                connections["default"].close()

        with ThreadPoolExecutor(max_workers=2) as pool:
            first, second = pool.map(press, [self.trustee, self.founder])
        self.assertEqual(first, second)
        self.assertEqual((models.ServiceWork.objects.count(), models.ServiceProjectActivity.objects.count()), (1, 1))

    def test_a_form_that_comes_back_keeps_every_word(self):
        """A form with a wrong day starts nothing and comes back with the name, the words, the person and the day."""
        self.vote()
        page = signed_in(self.trustee).post(self.form, {
            "do": "start", "name": "Bridge & path", "about": "Ask *two* carpenters.", "leader": str(self.chair.pk), "due": "2020-01-01"})
        self.assertContains(page, "This day has passed.", status_code=400)
        for kept in ('value="Bridge &amp; path"', "Ask *two* carpenters.", f'value="{self.chair.pk}" selected', 'value="2020-01-01"'):
            self.assertContains(page, kept, status_code=400)
        self.assertEqual(models.ServiceProject.objects.count(), 0)

    def test_work_given_to_a_trustee_waits_for_them_and_keeps_what_was_saved(self):
        """Opening clears Home while the single activity retains its state and saved work through handover."""
        self.vote()
        project = self.begin(self.trustee, leader=self.founder)
        row = project.activities.get()
        page, client = service_work_pages.address(project, self.org), signed_in(self.founder)
        home = lambda person: signed_in(person).get(reverse("shell"))
        opening = reverse("open_given", args=[project.steps.get(kind="GIVEN").pk])
        self.assertContains(home(self.founder), opening)
        self.assertEqual(client.get(opening).status_code, 405)
        self.assertRedirects(client.post(opening), page, fetch_redirect_response=False)
        self.assertNotContains(home(self.founder), opening)
        tab = client.get(reverse("f0-you") + "?tab=service")
        self.assertContains(tab, "Start it, or put it back.")
        self.assertEqual(tab.context["work"]["projects"]["total"], 0)
        self.assertEqual(tab.context["work"]["activities"]["total"], 1)
        row.refresh_from_db()
        self.assertEqual(row.status, "NOT_STARTED")
        self.assertContains(client.get(page), "You have been given this work")
        with self.assertRaises(service_projects.Refused):
            service_projects.take(row, self.chair)
        client.post(page, {"do": "begin"})
        client.post(page, {"do": "keep", "shown": client.get(page).context["shown"], "did": "Asked one carpenter."})
        self.assertNotContains(home(self.founder), opening)
        client.post(page, {"do": "back"})
        self.assertContains(home(self.chair), "Nobody holds this work now: Mend the footbridge")
        self.assertNotContains(home(self.trustee), "Nobody holds this work now")
        service_projects.take(models.ServiceProjectActivity.objects.get(pk=row.pk), self.chair)
        self.assertContains(signed_in(self.chair).get(page), "Asked one carpenter.")
        self.assertNotContains(home(self.chair), "Nobody holds this work now")
        project.refresh_from_db()
        self.assertEqual(project.leader, self.chair)
        self.assertEqual(list(project.steps.values_list("kind", flat=True)), ["STARTED", "GIVEN", "BEGUN", "PUT_BACK", "TAKEN"])
        notice, = home_notices.read(self.trustee)
        self.assertEqual(notice["url"], page)
        service_projects.stop(project, self.chair, "Start again.")
        self.begin(self.chair)
        self.assertFalse(home_notices.read(self.trustee))
        stale = reverse("open_notice", args=[notice["notice"]])
        self.assertRedirects(signed_in(self.trustee).post(stale), reverse("shell"), fetch_redirect_response=False)

    def test_two_corrections(self):
        """A stale deadline edit cannot erase another person's saved instructions."""
        self.vote()
        project = self.begin(self.trustee)
        url = reverse("service_project_correct", args=[self.org, self.board.circle_uuid, project.project_uuid])
        holder, chair = signed_in(self.trustee), signed_in(self.chair)

        def opened(client):
            page = client.get(url)
            self.assertEqual(page.status_code, 200)
            fields = Markup(page.content.decode()).select("input", name="shown")
            return {"name": project.name, "about": "Find a carpenter.", "due": "",
                    "shown": fields[0]["attrs"]["value"] if fields else ""}

        first, second = opened(holder), opened(chair)
        first["about"] = "Use oak and keep the rail."
        second["due"] = "2030-05-14"
        self.assertEqual(holder.post(url, first).status_code, 302)
        self.assertEqual(project.activities.get().description, first["about"])
        late = chair.post(url, second)
        self.assertEqual(project.activities.get().description, first["about"])
        self.assertContains(late, second["due"], status_code=400)
        self.assertContains(late, second["about"], status_code=400)

    def test_a_competing_start_preserves_the_other_trustees_words(self):
        """A second trustee's late submission is not silently treated as saved work."""
        self.vote()
        first = self.begin(self.trustee)
        client = signed_in(self.founder)
        page = client.post(self.form, {"do": "start", "name": "A second name", "about": "Keep these own words.",
                                       "leader": str(self.founder.pk), "due": ""})
        self.assertContains(page, "Keep these own words.", status_code=400)
        self.assertContains(page, "A second name", status_code=400)
        self.assertEqual(service_work.current(self.result), first)
        self.assertEqual(models.ServiceWork.objects.count(), 1)
        repeated = signed_in(self.trustee).post(self.form, {"do": "start", "name": first.name,
            "about": "Find a carpenter.", "leader": str(self.trustee.pk), "due": ""})
        self.assertRedirects(repeated, service_work_pages.address(first, self.org), fetch_redirect_response=False)

    def test_stopped_work_can_be_started_again_from_the_same_decision(self):
        """Work that its holder corrects and then stops keeps the reason, and another trustee starts it anew."""
        self.vote()
        first = self.begin(self.trustee)
        client, places = signed_in(self.trustee), [self.org, self.board.circle_uuid, first.project_uuid]
        edit = reverse("service_project_correct", args=places)
        client.post(edit, {"name": "Mend it well", "about": "Use oak.", "due": "", "shown": client.get(edit).context["shown"]})
        self.assertContains(client.get(service_work_pages.address(first, self.org)), "Use oak.")
        client.post(reverse("service_project_remove", args=places), {"why": "The wood is rotten."})
        self.assertContains(client.get(service_work_pages.address(first, self.org)), "The wood is rotten.")
        self.assertContains(signed_in(self.chair).get(self.decision), self.form)
        second = self.begin(self.chair)
        self.assertNotEqual(first.pk, second.pk)
        self.assertEqual(service_work.current(self.result), second)


@override_settings(ALLOWED_HOSTS=["testserver"], PASSWORD_HASHERS=uc2.FIXTURE_HASHERS, INTEVIA_TIMED_EVENTS_WAKE=False)
class ProjectFromADecisionTests(Voted, TransactionTestCase):
    def setUp(self):
        self.seat()
        self.vote()
        self.spending = self.law().proposal

    def project(self, by, leader=None):
        return self.begin(by, leader=leader, laws=[self.spending], activities=[("Get quotes", "Ask **two** suppliers."), ("Order the timber", "")])

    def test_rows_are_added_and_taken_out_without_losing_a_word(self):
        """Adding a row, taking one out and changing the choice each bring the whole form back; then it starts a project."""
        client = signed_in(self.trustee)
        said = {"kind": "several", "name": "Mend it", "about": "Before *Easter*.", "leader": str(self.trustee.pk), "due": "",
                "rows": "2", "a1_name": "Get quotes", "a1_text": "Ask **two**.", "a2_name": "A mistake", "a2_text": "Not this."}
        page = client.post(self.form, said | {"do": "add"})
        for kept in ("Before *Easter*.", 'value="Get quotes"', "Ask **two**.", 'value="A mistake"', "Not this.", 'name="a3_name"'):
            self.assertContains(page, kept)
        page = client.post(self.form, said | {"do": "drop:2"})
        self.assertContains(page, "Ask **two**.")
        self.assertNotContains(page, "A mistake")
        self.assertContains(client.post(self.form, said | {"do": "kind", "kind": "one"}), "Ask **two**.")
        self.assertEqual(models.ServiceProject.objects.count(), 0)
        sent = client.post(self.form, said | {"do": "start", "law": str(self.spending)})
        shown = client.get(sent["Location"])
        self.assertContains(shown, "0 of 2")
        self.assertContains(shown, "<em>Easter</em>")

    def test_the_lead_waits_for_an_answer_and_any_trustee_may_take_it_when_nobody_leads(self):
        """A leader who puts it back leaves the Chair asked on Home, and any trustee may take the lead."""
        project = self.project(self.trustee, leader=self.founder)
        page = service_work_pages.address(project, self.org)
        act = reverse("service_work_lead", args=[self.org, self.board.circle_uuid, project.project_uuid])
        self.assertContains(signed_in(self.founder).get(reverse("shell")), "You have been given this work to lead")
        signed_in(self.founder).post(act, {"do": "back"})
        self.assertContains(signed_in(self.chair).get(reverse("shell")), "Choose somebody to lead it.")
        self.assertNotContains(signed_in(self.trustee).get(reverse("shell")), "Choose somebody to lead it.")
        self.assertContains(signed_in(self.chair).get(page), "Nobody leads this work now")
        self.assertEqual([n["url"] for n in home_notices.read(self.trustee)], [page])
        signed_in(self.chair).post(act, {"do": "take"})
        project.refresh_from_db()
        self.assertEqual(project.leader, self.chair)
        self.assertNotContains(signed_in(self.chair).get(reverse("shell")), "Choose somebody to lead it.")
        signed_in(self.founder).post(act, {"do": "give", "to": str(self.founder.pk)})
        project.refresh_from_db()
        self.assertEqual(project.leader, self.chair)

    def test_an_activity_put_back_asks_the_chair_even_when_the_project_has_a_lead(self):
        """An individually returned activity asks the Chair until any trustee takes it."""
        project = self.project(self.trustee)
        row = project.activities.first()
        service_projects.take(row, self.trustee)
        service_projects.keep(row, self.trustee, {"did": "An earlier note."})
        service_projects.put_back(row, self.trustee)
        url = service_work._where(project, row)
        self.assertContains(signed_in(self.chair).get(reverse("shell")), url)
        self.assertNotContains(signed_in(self.founder).get(reverse("shell")), url)
        service_projects.take(row, self.founder)
        row.refresh_from_db()
        self.assertNotContains(signed_in(self.chair).get(reverse("shell")), url)
        self.assertEqual(row.answers["did"], "An earlier note.")
        service_projects.hand(row, self.chair, self.trustee)
        service_projects.put_back(row, self.chair)
        self.assertEqual([n["url"] for n in home_notices.read(self.trustee)], [url])

    def test_the_project_is_complete_when_its_last_activity_is_and_an_added_one_opens_it(self):
        """Two activities finished by two trustees complete the project; one more opens it again."""
        project = self.project(self.trustee)
        for row, person in zip(project.activities.all(), (self.trustee, self.founder)):
            service_projects.take(row, person)
            service_projects.complete(row, person, {"did": "Done."})
        project.refresh_from_db()
        self.assertEqual(project.status, "COMPLETE")
        completed = project.activities.first()
        correction = signed_in(self.trustee).post(reverse("service_project_correct", args=[self.org, self.board.circle_uuid, project.project_uuid]),
            {"name": project.name, "about": project.description, "due": "", f"a{completed.pk}_name": "Late typed name",
             f"a{completed.pk}_text": "Late typed activity words."})
        self.assertContains(correction, "Late typed activity words.", status_code=400)
        completed.refresh_from_db()
        self.assertNotEqual(completed.description, "Late typed activity words.")
        self.assertContains(signed_in(self.chair).get(service_work_pages.address(project, self.org)), "Secondary Learners")
        add = reverse("service_work_add", args=[self.org, self.board.circle_uuid, project.project_uuid])
        self.assertEqual(signed_in(self.founder).get(add).status_code, 404)
        signed_in(self.trustee).post(add, {"name": "Paint it", "words": "Green."})
        project.refresh_from_db()
        self.assertEqual((project.status, project.activities.count()), ("IN_PROGRESS", 3))


@override_settings(ALLOWED_HOSTS=["testserver"], PASSWORD_HASHERS=uc2.FIXTURE_HASHERS, INTEVIA_TIMED_EVENTS_WAKE=False)
class LawsBehindTheWorkTests(Voted, TransactionTestCase):
    def setUp(self):
        self.seat()
        self.vote()
        self.was = self.law()

    def test_a_project_names_a_law_that_the_form_finds_and_one_activity_may_name_none(self):
        """The form refuses a project with no law, finds one by its words, keeps every word, and keeps its version."""
        client = signed_in(self.trustee)
        said = {"do": "start", "kind": "several", "name": "Mend it", "about": "Before *Easter*.", "leader": str(self.trustee.pk),
                "due": "", "rows": "1", "a1_name": "Get quotes", "a1_text": "Ask **two**."}
        self.assertContains(client.post(self.form, said), "A project names at least one law.", status_code=400)
        self.assertEqual(models.ServiceProject.objects.count(), 0)
        page = client.post(self.form, said | {"do": "law_find", "law_words": "quotes"})
        self.assertContains(page, f'name="law_new" value="{self.was.proposal}"')
        self.assertContains(page, "Two quotes come first.")
        page = client.post(self.form, said | {"do": "law_in", "law_words": "quotes", "law_new": str(self.was.proposal)})
        self.assertContains(page, f'name="law" value="{self.was.proposal}" checked')
        self.assertContains(page, "Ask **two**.")
        now = self.change(self.was)
        self.assertContains(client.post(self.form, said | {"law": str(self.was.proposal)}), "INTEVIA took it out", status_code=400)
        sent = client.post(self.form, said | {"law": str(now.proposal)})
        self.assertContains(client.get(sent["Location"]), "Spending Procedure, version 2")
        self.vote(title="Paint the gate")
        self.assertEqual(self.begin(self.trustee).laws.count(), 0)

    def test_a_changed_law_is_asked_of_the_chair_once_and_stops_nothing(self):
        """The work can be finished while the Chair has not answered, and it is complete only with the Chair's answer."""
        project = self.begin(self.trustee, laws=[self.was.proposal], activities=[("Get quotes", ""), ("Mend it", "")])
        first, second = project.activities.all()
        service_projects.take(first, self.trustee)
        self.assertFalse(models.ServiceWorkQuestion.objects.exists())
        now = self.change(self.was)
        service_projects.complete(first, self.trustee, {"did": "Two came."})
        service_projects.take(second, self.founder)
        service_projects.complete(second, self.founder, {"did": "Mended."})
        question = models.ServiceWorkQuestion.objects.get()
        self.assertEqual((question.now_binding, question.activity, question.finishing), (now.proposal, first, True))
        project.refresh_from_db()
        self.assertEqual(project.status, "IN_PROGRESS")
        chair, trustee, home = signed_in(self.chair), signed_in(self.trustee), reverse("shell")
        page, ask = service_work_pages.address(project, self.org), service_work._question(project, question)
        self.assertContains(trustee.get(page), "A law behind this work has changed")
        self.assertNotContains(trustee.get(page), ask)
        self.assertEqual((trustee.get(ask).status_code, trustee.post(ask, {"matters": "no", "why": "x"}).status_code), (404, 404))
        self.assertContains(chair.get(home), ask)
        self.assertContains(chair.get(ask), "Three quotes come first.")
        self.assertNotContains(chair.get(ask), "The Board agrees each repair.")
        self.assertContains(chair.post(ask, {"matters": "no", "why": " "}), "Say why in a few words.", status_code=400)
        self.assertRedirects(chair.post(ask, {"matters": "no", "why": "We had three."}), page, fetch_redirect_response=False)
        project.refresh_from_db()
        self.assertEqual(project.status, "COMPLETE")
        self.assertContains(trustee.get(page), "The reason given: We had three.")
        self.assertEqual([n["url"] for n in home_notices.read(self.trustee)], [page])
        self.assertFalse(home_notices.read(self.chair))
        self.assertNotContains(chair.get(home), ask)

    def test_a_later_check_starts_from_the_version_that_was_answered(self):
        """An answered change is not asked about again; the next change is, and starting an activity finds it."""
        project = self.begin(self.trustee, laws=[self.was.proposal], activities=[("One", ""), ("Two", ""), ("Three", "")])
        one, two, three = project.activities.all()
        now = self.change(self.was)
        service_projects.take(one, self.trustee)
        service_work_law.answer(models.ServiceWorkQuestion.objects.get(), self.chair, True, "Ask one more.")
        service_projects.take(two, self.trustee)
        self.assertEqual(models.ServiceWorkQuestion.objects.count(), 1)
        intermediate = self.change(now, "# Spending Procedure\n[#1] The Chair agrees each repair.")
        newest = self.change(intermediate, "# Spending Procedure\n[#1] The Chair records each repair.")
        service_projects.take(three, self.trustee)
        self.assertEqual(list(models.ServiceWorkQuestion.objects.values_list("matters", flat=True)), [True, None])
        self.assertEqual(models.ServiceWorkQuestion.objects.last().now_binding, newest.proposal)
        with self.assertRaises(service_projects.Refused):
            service_work_law.answer(models.ServiceWorkQuestion.objects.last(), self.founder, False, "No.")


    def test_an_unreleased_law_change_leaves_no_question_on_home(self):
        """A law version the reader's release denies leaves no Home question, even for the Chair."""
        project = self.begin(self.trustee, laws=[self.was.proposal], activities=[("Repair", "")])
        now = self.change(self.was)
        service_projects.take(project.activities.get(), self.trustee)
        question = models.ServiceWorkQuestion.objects.get()
        ask = service_work._question(project, question)
        client = signed_in(self.chair)
        self.assertContains(client.get(reverse("shell")), ask)
        actual = service_work_law.Reader.law
        def released(reader, binding, number):
            return None if binding == now.proposal else actual(reader, binding, number)
        with mock.patch.object(service_work_law.Reader, "law", released):
            self.assertNotContains(client.get(reverse("shell")), ask)
            self.assertNotContains(client.get(service_work_pages.address(project, self.org)), "A law behind this work has changed")
            self.assertEqual(client.get(ask).status_code, 404)


@override_settings(ALLOWED_HOSTS=["testserver"], PASSWORD_HASHERS=uc2.FIXTURE_HASHERS, INTEVIA_TIMED_EVENTS_WAKE=False)
class AskedOfACircleTests(Voted, TransactionTestCase):
    def setUp(self):
        self.seat()
        self.vote()
        self.river = self.circle(self.founder, "River stewards")
        self.coordinator = self.second_coordinator(self.river)

    def act(self, person, project, do, **said):
        project.refresh_from_db()
        return signed_in(person).post(reverse("service_work_lead", args=[
            self.org, project.circle.circle_uuid, project.project_uuid]), {"do": do} | said)

    def test_a_yes_moves_the_work_to_the_circle_and_begins_it_with_its_coordinator(self):
        """The Coordinator is asked on Home, says yes, holds the work, and gives it on to somebody in the Circle."""
        trustee, coordinator, home = signed_in(self.trustee), signed_in(self.coordinator), reverse("shell")
        self.assertContains(trustee.get(self.form), "River stewards")
        page = trustee.post(self.form, {"do": "whose", "name": "Mend it", "about": "By **Easter**.", "whose": str(self.river.circle_uuid),
                                        "leader": str(self.trustee.pk), "due": ""})
        self.assertContains(page, "for this Circle: River stewards.")
        self.assertContains(page, "By **Easter**.")
        old = trustee.post(self.form, {"do": "start", "name": "Mend it", "about": "By **Easter**.",
                                       "whose": str(self.river.circle_uuid), "due": ""})["Location"]
        project = service_work.current(self.result)
        self.assertEqual((project.circle, project.leader, project.work.asked), (self.board, None, self.river))
        self.assertContains(coordinator.get(home), "Work that your Circle is asked to do: Mend it")
        self.assertContains(coordinator.get(old), "Yes, we will do it")
        self.assertNotContains(trustee.get(old), "Yes, we will do it")
        self.act(self.coordinator, project, "yes")
        project.refresh_from_db()
        row = project.activities.get()
        self.assertEqual((project.circle, project.leader, row.holder, row.status),
                         (self.river, self.coordinator, self.coordinator, "IN_PROGRESS"))
        self.assertNotContains(coordinator.get(home), "Work that your Circle is asked to do")
        self.assertRedirects(trustee.get(old), service_work_pages.address(project, self.org), fetch_redirect_response=False)
        other = add_member(self.lo)
        committee_support.join({"credential": self.founder.credential, "organism_uuid": self.org}, self.river, other)
        service_projects.hand(row, other, self.coordinator)
        self.assertContains(signed_in(other).get(home), "You have been given this work: Mend it")
        with self.assertRaises(service_projects.Refused):
            service_projects.take(row, self.trustee)

    def test_a_no_brings_the_work_back_to_whoever_asked(self):
        """Nobody takes the work while the Circle has not answered; after a no, the Chair and whoever asked can choose again."""
        project = service_work.start(self.board, self.thread, self.result, self.trustee, name="Mend it", about="",
                                     leader=None, due_at=None, circle=self.river)
        row = project.activities.get()
        for press in (lambda: service_projects.take(row, self.chair), lambda: service_projects.hand(row, self.founder, self.founder),
                      lambda: service_work.say(project, self.trustee, True)):
            with self.assertRaises(service_projects.Refused):
                press()
        self.act(self.coordinator, project, "no")
        home = reverse("shell")
        self.assertContains(signed_in(self.trustee).get(home), "The answer was no: Mend it")
        self.assertContains(signed_in(self.chair).get(home), "The answer was no: Mend it")
        self.assertNotContains(signed_in(self.founder).get(home), "Mend it")
        self.act(self.trustee, project, "ask", to=str(self.river.circle_uuid))
        self.assertEqual(service_work.on(project).asked, self.river)
        with self.assertNumQueries(1):
            note, = home_notices.read(self.trustee)
        self.assertEqual(note["kind"], "no")
        self.assertFalse(home_notices.read(self.chair))
        service_projects.hand(row, self.founder, self.trustee)
        self.assertIsNone(service_work.on(project).asked)
        self.assertContains(signed_in(self.founder).get(home), "You have been given this work: Mend it")

    def asked(self, **said):
        return service_work.start(self.board, self.thread, self.result, self.trustee, **{
            "name": "Mend it", "about": "", "leader": None, "due_at": None, "circle": self.river} | said)

    def test_work_put_back_in_a_circle_asks_whoever_coordinates_there(self):
        """The lead or one activity put back in a Circle asks its Coordinators on Home, and nobody on the Board who gave it."""
        project = self.asked(laws=[self.law().proposal], activities=[("Get quotes", ""), ("Buy timber", "")])
        self.act(self.coordinator, project, "yes")
        project.refresh_from_db()
        row, home = project.activities.first(), reverse("shell")
        service_projects.take(row, self.coordinator)
        service_projects.put_back(row, self.coordinator)
        self.assertContains(signed_in(self.founder).get(home), "Nobody holds this work now: Get quotes")
        self.act(self.coordinator, project, "back")
        self.assertContains(signed_in(self.founder).get(home), "Nobody holds this work now: Mend it")
        for person in (self.trustee, self.chair):
            self.assertNotContains(signed_in(person).get(home), "Nobody holds this work now")

    def test_a_circle_with_nobody_left_to_answer_leaves_the_chair_asked(self):
        """Work does not wait unseen for a Circle that lost everybody who could say yes: the Chair is asked to choose."""
        project, home = self.asked(), reverse("shell")
        self.assertNotContains(signed_in(self.chair).get(home), "Mend it")
        actual = service_projects.starters
        def nobody(circle, identity=None):
            return [] if circle.pk == self.river.pk else actual(circle, identity)
        with mock.patch.object(service_projects, "starters", nobody):
            self.assertContains(signed_in(self.chair).get(home), "Nobody can answer now for the Circle that was asked: Mend it")
            service_projects.hand(project.activities.get(), self.founder, self.chair)
        self.assertIsNone(service_work.on(project).asked)

    def test_a_start_for_a_circle_sent_twice_is_one_work_and_another_persons_words_come_back(self):
        """The same press leads to the same work before and after the Circle's yes; a rival's words are not taken as saved."""
        said = {"do": "start", "name": "Mend it", "about": "By Easter.", "whose": str(self.river.circle_uuid), "due": ""}
        client = signed_in(self.trustee)
        first = client.post(self.form, said)
        self.assertEqual(client.post(self.form, said)["Location"], first["Location"])
        project = service_work.current(self.result)
        self.act(self.coordinator, project, "yes")
        project.refresh_from_db()
        self.assertRedirects(client.post(self.form, said), service_work_pages.address(project, self.org), fetch_redirect_response=False)
        rival = signed_in(self.chair).post(self.form, said | {"about": "My own words."})
        self.assertContains(rival, "My own words.", status_code=400)
        self.assertEqual(models.ServiceWork.objects.count(), 1)

    def test_words_typed_before_the_work_moved_come_back(self):
        """A form left open while the work went to a Circle gives its words back, and says nothing about the work."""
        project = self.asked(laws=[self.law().proposal], activities=[("Get quotes", "")])
        at, chair = [self.org, self.board.circle_uuid, project.project_uuid], signed_in(self.chair)
        self.act(self.coordinator, project, "yes")
        for name, places, said in (
                ("service_work_add", at, {"name": "Paint it", "words": "Late words."}),
                ("service_project_correct", at, {"name": "Paint it", "about": "Late words.", "due": ""}),
                ("service_project_remove", at, {"work": "1", "why": "Late words."}),
                ("service_activity", [*at, project.activities.get().activity_uuid], {"do": "keep", "did": "Late words."})):
            page = chair.post(reverse(name, args=places), said)
            self.assertContains(page, "Late words.", status_code=404)
            self.assertNotContains(page, "Get quotes", status_code=404)

    def test_the_chair_answers_about_a_law_behind_work_that_a_circle_has(self):
        """The question reaches the Board's Chair and not the Circle, and neither Home nor its page names closed work."""
        was = self.law()
        project = self.asked(laws=[was.proposal], activities=[("Get quotes", "")])
        self.act(self.coordinator, project, "yes")
        project.refresh_from_db()
        self.change(was)
        service_projects.take(project.activities.get(), self.coordinator)
        ask, home, chair = service_work._question(project, models.ServiceWorkQuestion.objects.get()), reverse("shell"), signed_in(self.chair)
        self.assertNotContains(signed_in(self.coordinator).get(home), ask)
        self.assertContains(chair.get(home), ask)
        with mock.patch.object(service_work.FromDecision, "may_see", return_value=False):
            self.assertNotContains(chair.get(home), ask)
            self.assertNotContains(chair.get(ask), "Get quotes", status_code=404)
        self.assertEqual(chair.post(ask, {"matters": "no", "why": "We had three."}).status_code, 302)
        self.assertContains(signed_in(self.coordinator).get(service_work_pages.address(project, self.org)), "We had three.")

    def test_a_circle_that_the_reader_may_not_see_is_not_named(self):
        """Somebody who may not see the Circle reads the work with no name of it, on its state or on its path."""
        project = service_work.start(self.board, self.thread, self.result, self.trustee, name="Mend it", about="",
                                     leader=None, due_at=None, circle=self.river)
        page, client = service_work_pages.address(project, self.org), signed_in(self.chair)
        self.assertContains(client.get(page), "River stewards")
        with mock.patch.object(service_work_pages, "_circle_names", return_value={}):
            hidden = client.get(page)
        self.assertNotContains(hidden, "River stewards")
        self.assertNotContains(hidden, "A Circle was asked")

    def test_the_choice_changes_its_shape_with_the_number_of_circles(self):
        """Four Circles are choices, five are a list, and ten are found by name, with the chosen one always there."""
        client = signed_in(self.trustee)
        for number in range(3):
            self.circle(self.founder, f"Meadow {number}")
        self.assertContains(client.get(self.form), 'type="radio" name="whose"', count=5)
        self.circle(self.founder, "Schools")
        self.assertContains(client.get(self.form), '<select id="whose-list"')
        with mock.patch.object(circle_commands, "check_creation_allowance"):  # More than the Free allowance covers.
            for number in range(5):
                self.circle(self.founder, f"Orchard {number}")
        said = {"do": "whose_find", "name": "Mend it", "about": "", "leader": "", "due": "", "whose": str(self.river.circle_uuid)}
        page = client.post(self.form, said | {"whose_words": "meadow"})
        self.assertContains(page, "3 of 10 match")
        self.assertContains(page, f'value="{self.river.circle_uuid}" checked')
        self.assertNotContains(page, "Orchard 1")


@override_settings(ALLOWED_HOSTS=["testserver"], INTEVIA_TIMED_EVENTS_WAKE=False)
class AskedOfACommitteeTests(TransactionTestCase):
    topic = mandates.ElectionMandateTests.topic
    activate_board = mandates.ElectionMandateTests.activate_board

    def test_the_chair_of_a_committee_answers_for_it(self):
        """A live committee can be asked and its Chair alone answers."""
        owner, general, board, voters = committee_support.formation_board(self, offering="FREE")
        committee = mandates.ElectionMandateTests.committee(self, general)
        for person in voters[1:]:
            committee_support.join(general, committee, person)
        rule = {"committee_work": {"return_to": "CHAIR"}}
        forming, _ = committee_support.mandate(
            owner, voters[0], committee, "1", kind="AD_HOC", task="Prepare a reading list", completion_body="GOVERNANCE",
            terms=rule, policy_fields=rule, publisher=committee_support.first_version)
        committee_support.decide_instrument(self, board, forming, voters)
        self.assertEqual(service_work.bodies(owner)[committee], [voters[0].pk])
        self.assertEqual([service_projects.may_start(committee, person) for person in voters[:2]], [True, False])


@override_settings(INTEVIA_BOARD_MEETINGS=True, INTEVIA_TIMED_EVENTS_WAKE=False, ALLOWED_HOSTS=["testserver"])
class CommitmentsTests(Ballot, TransactionTestCase):
    def test_the_tab_holds_the_carried_votes_of_this_meeting_and_the_work_from_them(self):
        """A vote that carries at a meeting stands there with its road until somebody starts the work, and then as work."""
        self.opened()
        address = reverse("board_meeting", args=[self.lo.organism_id, self.m.meeting_uuid])
        client = signed_in(self.c)
        self.assertContains(client.get(address + "?tab=commitments"), "No work has come from the votes at this meeting yet.")
        for person in self.people:
            self.cast(person)
        page = client.get(address + "?tab=commitments")
        one, = page.context["unstarted"]
        self.assertContains(page, "Carried, with no work yet")
        sent = client.post(one["url"], {"do": "start", "name": "Open the gate", "about": "", "leader": str(self.c.pk), "due": ""})
        self.assertEqual(sent.status_code, 302)
        page = client.get(address + "?tab=commitments")
        self.assertContains(page, sent["Location"])
        self.assertNotContains(page, "Carried, with no work yet")
        with mock.patch.object(service_projects, "visible", return_value=[]):
            hidden = client.get(address + "?tab=commitments")
        self.assertNotContains(hidden, "Open the gate")
        with self.settings(INTEVIA_BOARD_MEETINGS=False):
            self.assertEqual(client.get(address + "?tab=commitments").status_code, 404)

"""Demonstration boundaries and native Board settlement on PostgreSQL."""
from dataclasses import replace
from core import demonstration as demo, models
from django.core.exceptions import PermissionDenied
import json
from unittest.mock import patch
from uuid import uuid4

from django.db import connection, transaction, IntegrityError
from django.test import TransactionTestCase, override_settings
from core import board_confirmation
from src.intevia.services import cq, cq_reads, discussion
from tests import test_board_discussion_count as fixture


@override_settings(ALLOWED_HOSTS=["testserver"], INTEVIA_TIMED_EVENTS_WAKE=False,
                   PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class DemoBoardTests(TransactionTestCase):
    topic = fixture.BoardDiscussionCountTests.topic
    results = fixture.BoardDiscussionCountTests.results

    def sql(self, query, values=()):
        with connection.cursor() as cursor:
            cursor.execute(query, values or None)
            if cursor.description:
                return cursor.fetchall()

    def press(self, person, op, args, key, *, org=None, by=None):
        with transaction.atomic():
            demo.attribute(by or self.owner, person, org or self.lo.pk, self.board, self.thread, key, op)
            self.sql("SELECT public.cq_execute(%s,%s,%s,%s,%s,%s::jsonb,%s,%s,public.intevia_clock_statement())",
                     [self.org,self.board,self.thread,op,key,json.dumps(args,default=str),person.pk,person.access_epoch])

    def refused(self, reason, command):
        with self.assertRaises(IntegrityError) as got, transaction.atomic():
            command()
        self.assertEqual(got.exception.__cause__.sqlstate, "23514")
        self.assertEqual(got.exception.__cause__.diag.message_primary, reason)
        print("PostgreSQL 23514 refused", reason)

    def vote(self, journey, choices, check=False, *, outcome="QUALIFIED"):
        self.thread = journey["thread_uuid"]
        version = cq.phase(**journey)["version"]
        cq.mark_prepared(**journey, request_uuid=uuid4())
        self.assertEqual(cq.phase(**journey)["phase"], "CLARITY")
        for peer in self.peers:
            self.press(peer, "CONFIRM", {"version": version}, uuid4())
        ballot = cq_reads.vote_status(**journey)["ballot"]
        self.assertIsNotNone(ballot)
        cq.answer(**journey, request_uuid=uuid4(), ballot_uuid=ballot, choice=choices[0])
        if check:
            key = uuid4()
            args = {"ballot": ballot, "choice": choices[1]}
            peer = self.peers[0]
            self.refused("ordinary organisation", lambda: self.press(peer, "ANSWER", args, key, org=self.other_org))
            self.refused("not this made-up trustee", lambda: self.press(self.owner, "ANSWER", args, key))
            self.refused("not founder", lambda: self.press(peer, "ANSWER", args, key, by=self.other))
            self.refused("not a sign-in principal", lambda: self.press(peer, "ANSWER", args, key, by=peer))
            self.refused("no login for a seat", lambda: self.sql(
                "UPDATE auth_user SET last_login=statement_timestamp() WHERE id=%s", [peer.credential_id]))
            self.refused("missing founder press", lambda: self.sql(
                "SELECT public.cq_execute(%s,%s,%s,'ANSWER',%s,%s::jsonb,%s,%s,public.intevia_clock_statement())",
                [self.org,self.board,self.thread,key,json.dumps(args,default=str),peer.pk,peer.access_epoch]))
            self.assertEqual(self.sql("SELECT count(*) FROM demo_press WHERE k=%s", [key]), [(0,)])
            self.assertEqual(self.sql("SELECT count(*) FROM core_cqact WHERE act_uuid=%s", [key]), [(0,)])
        for index, peer in enumerate(self.peers, 1):
            self.press(peer, "ANSWER", {"ballot": ballot, "choice": choices[index]},
                       key if check and index == 1 else uuid4())
        if check:
            self.refused("already recorded",lambda: self.press(self.peers[0],"ANSWER",args,key))
        cq.catch_up(credential=self.owner.credential)
        result, = self.results(journey)
        count = result["facts"]["count"]
        self.assertEqual((count["board_total"], count["eligible"], count["participated"], count["qualified"],
                          count["not_qualified"], count["kind"]), (4, 4, 4, choices.count("QUALIFIED"),
                          choices.count("NOT_QUALIFIED"), outcome))
        self.assertEqual(self.sql("""SELECT p.person FROM demo_press p JOIN core_cqact a ON a.act_uuid=p.k
            WHERE p.principal=%s AND p.thread=%s AND p.op='ANSWER' AND a.actor_id=p.person
              AND a.operation=p.op AND a.board_uuid=p.board AND a.thread_uuid=p.thread AND a.organism_id=p.org
            ORDER BY p.person""", [self.owner.pk, self.thread]), sorted((p.pk,) for p in self.peers))
        print("Native settlement without advancing time. Seated 4, participated 4, for",count["qualified"],
              "against",count["not_qualified"],count["kind"],". Three founder-to-trustee answer records.")

    def test_founder_press(self):
        """The founder's represented answers count once each and PostgreSQL refuses the four substitutions."""
        real, self.other = fixture.law.ordinary_birth(board_seats=4)
        self.other_org = real.pk
        service = fixture.law.formation.OrganismFormationService
        native = service.found_living_organism
        original = fixture.boards.seat_trustee
        def seat(lo, founder, circle, n):
            people = demo.create_people(lo, founder, 3)
            with patch.object(fixture.law.offices, "seed_identity", return_value=people[n-1].pk):
                return original(lo, founder, circle, n)
        from core import board_offices
        switch = fixture.switch_voting_on
        def define_chair(client, lo):
            board_offices.add_office(lo.founder_identity.credential, lo.organism_id, uuid4(), "CHAIR", "15", "1")
            return switch(client, lo)
        with patch.object(service, "found_living_organism",
                          lambda svc, cmd: native(svc, replace(cmd, demonstration=True))), patch.object(
                              fixture.boards, "seat_trustee", seat), patch.object(
                              fixture, "switch_voting_on", define_chair):
            lo, scope, people, board = fixture.board_with_clause([("majority", fixture.MAJORITY)], seats=4)
        self.lo = lo
        self.org = lo.organism_id
        self.owner, *self.peers = people
        self.board = discussion._board_id(self.org,board.circle_uuid)
        self.assertEqual(demo.room(lo.pk), (self.owner.pk, None))
        self.assertEqual([p.display_name for p in self.peers], list(demo.NAMES[:3]))
        self.assertTrue(models.LOFoundingContentVersion.objects.get(living_organism=lo).name.endswith(" [DEMO]"))
        self.assertTrue(all(not p.credential.email and not p.credential.has_usable_password() for p in self.peers))
        self.refused("demonstration record fixed", lambda: self.sql("DELETE FROM demo_room"))
        self.refused("only at founding", lambda: self.sql("INSERT INTO demo_room(org,founder) VALUES(%s,%s)",[real.pk,self.other.pk]))
        self.refused("wrong membership",lambda: self.sql(
            "UPDATE core_organismmembership SET living_organism_id=%s WHERE identity_id=%s", [real.pk,self.peers[0].pk]))
        self.refused("wrong membership",lambda: self.sql(
            "INSERT INTO core_organismmembership(living_organism_id,identity_id) VALUES(%s,%s)",[lo.pk,self.other.pk]))
        self.refused("ordinary organisation", lambda: demo.attribute(
            self.owner, self.peers[0], real.pk, uuid4(), uuid4(), uuid4(), "ELECT_CONSENT"))
        self.refused("no applications",lambda: self.sql("INSERT INTO core_application(living_organism_id) VALUES(%s)",[lo.pk]))
        self.refused("no invitations",lambda: self.sql("INSERT INTO core_applywelcome(living_organism_id,visible) VALUES(%s,true)",[lo.pk]))
        self.refused("no login for a seat", lambda: self.sql(
            "UPDATE auth_user SET email='fern@example.invalid' WHERE id=%s",[self.peers[0].credential_id]))
        self.refused("demonstration record fixed", lambda: self.sql("UPDATE demo_subject SET slot=4"))
        self.refused("no guests",lambda: self.sql("INSERT INTO core_eventguest(holder_id) VALUES(%s)",[self.peers[0].pk]))
        self.refused("wrong office",lambda: self.sql("""INSERT INTO core_contextualroleassignment(membership_id,role_definition_id)
          SELECT m.id,r.id FROM core_organismmembership m CROSS JOIN core_organismroledefinition r
          WHERE m.living_organism_id=%s AND r.living_organism_id=%s LIMIT 1""",[real.pk,lo.pk]))
        self.refused("no login for a seat", lambda: self.sql("INSERT INTO core_secondstep(identity_id) VALUES(%s)",[self.peers[0].pk]))
        self.refused("free only",lambda: self.sql("INSERT INTO core_organismentitlement(living_organism_id) VALUES(%s)",[lo.pk]))
        self.refused("demonstration name required",lambda: self.sql(
            "INSERT INTO core_lofoundingcontentversion(living_organism_id,name) VALUES(%s,'Plain')",[lo.pk]))
        self.refused("reserved name",lambda: self.sql(
            "INSERT INTO core_lofoundingcontentversion(living_organism_id,name) VALUES(%s,'Other [dEmO]')",[real.pk]))
        self.refused("reserved name",lambda: self.sql(
            "INSERT INTO core_circlebirthdescription(name,short_label) VALUES('Circle','[Demo]')"))
        with self.assertRaises(PermissionDenied):
            demo.create_people(lo,self.other,4)
        scope = scope | {"circle_uuid":board.circle_uuid}
        discussion.ensure_board(**scope,request_uuid=uuid4())
        category = next(c["category_uuid"] for c in discussion.board_categories(**scope)["categories"]
                        if c["functional_code"]=="DISCUSSION")
        first = board_confirmation.open_vote(scope["credential"],self.org,(board.circle_uuid,category))
        self.vote(scope | {"thread_uuid":first},["QUALIFIED"]*4,True)
        self.assertFalse(board_confirmation.waiting(self.org))
        from core.demo_steps import steps_for, STEPS
        from core import service_work
        from datetime import date
        before = steps_for(self.owner)
        self.assertEqual({k for k,v in before.items() if v}, set(STEPS[:4]))
        self.assertEqual(steps_for(self.other), dict.fromkeys(STEPS))
        self.assertEqual(steps_for(self.peers[0]), dict.fromkeys(STEPS))
        from src.intevia.services import public_courses
        self.assertEqual(public_courses.demonstration_steps_pending_join(self.owner),
                         {k: v for k, v in before.items() if v is not None})
        self.assertEqual(public_courses.demonstration_steps_pending_join(self.other), {})
        self.assertEqual(public_courses.demonstration_steps_pending_join(self.peers[0]), {})
        # A system-authored office rule is a decision of the Board, but not
        # the learner's practice decision. Its typed attachment survives settlement.
        from src.intevia.services import first_laws
        from tests import test_election_rule_form as rule_form
        from core import election_rule
        rule = next(election_rule.office_facts(row) for row in election_rule.offices(self.org)
                    if row["code"] == "CHAIR")
        data = rule_form.cleaned(clause=rule["cited"])
        content = election_rule.bylaw(data, rule)
        typed = first_laws.send(**scope, category_uuid=category, key=uuid4(), law_class="BYLAW",
            content=json.dumps(content), heading="Adopt: " + content["title"],
            markdown=election_rule.topic_words(election_rule.words(data, rule), []))
        self.vote(scope | {"thread_uuid": typed}, ["QUALIFIED"] * 4)
        result, = self.results(scope | {"thread_uuid": typed})
        self.assertEqual(result["facts"]["disposition"], "APPLIED")
        self.assertIsNone(steps_for(self.owner)["decision_carried"])
        self.assertIsNone(steps_for(self.owner)["decision_lost"])

        # The actual Policy proposal and adoption are also system-produced.
        from tests.test_voting_policy_sends import TheVotingPolicyIsSentTests
        from tests.test_uc1_office_page import signed_in
        policy = TheVotingPolicyIsSentTests()
        client = signed_in(self.owner)
        proposal = policy.sent(client, policy.draft(client, lo))
        policy_journey = policy.journey(scope, board, proposal)
        self.vote(policy_journey, ["QUALIFIED"] * 4)
        result, = self.results(policy_journey)
        self.assertEqual(result["facts"]["disposition"], "APPLIED")
        self.assertIsNone(steps_for(self.owner)["decision_carried"])
        self.assertIsNone(steps_for(self.owner)["decision_lost"])
        journey, _, topic = self.topic(scope)
        cq.put_forward(**journey,request_uuid=uuid4(),version_uuid=topic["version"])
        self.vote(journey,["NOT_QUALIFIED"]+["QUALIFIED"]*3)

        # The fixture generated the Topic through the service. No submitted founder wording.
        self.assertIsNone(steps_for(self.owner)["decision_carried"])
        result = cq_reads.vote_status(**journey)["result_uuid"]
        service_work.start(board, self.thread, result, self.owner, name="Replace the gate",
                           about="Choose a date", leader=self.owner, due_at=None)
        after = steps_for(self.owner)
        # One stand-alone activity is not the project in lesson 8.
        self.assertEqual({k for k,v in after.items() if v}, set(STEPS[:4]))
        self.assertTrue(all(type(v) is date for v in after.values() if v is not None))
        # Now use the founder's own signed form. The record follows the exact version voted on.
        from tests.test_discussion_editor import DiscussionEditorRoadTests
        from tests.test_uc1_office_page import signed_in
        editor = DiscussionEditorRoadTests()
        editor.client = signed_in(self.owner)
        editor.org_circle = (self.org, board.circle_uuid)
        editor.args = {"category_uuid": category}
        _, thread = editor.start("SUGGESTION", "Repair the footbridge by the meadow.")
        from django.urls import reverse
        post, = self.sql("SELECT post_uuid FROM core_discpost WHERE thread_uuid=%s AND post_number=1", [thread])[0]
        edit_args = (*editor.org_circle, thread, post)
        url = reverse("discussion_edit", args=edit_args)
        fields = editor.hidden(editor.client.get(reverse("discussion_edit_form", args=edit_args)), url)
        edited = editor.client.post(url, fields | {"markdown": "Repair the wooden footbridge by the meadow."})
        self.assertEqual(edited.status_code, 303)
        version, = self.sql("""SELECT w.version FROM demo_written w
            JOIN core_discpostversion v ON v.version_uuid=w.version
            JOIN core_discpost p ON p.post_uuid=v.post_uuid WHERE p.thread_uuid=%s AND v.version_number=2""", [thread])[0]
        own = scope | {"thread_uuid": thread}
        cq.put_forward(**own, request_uuid=uuid4(), version_uuid=version)
        self.vote(own, ["QUALIFIED"]*4)
        after = steps_for(self.owner)
        self.assertIsNotNone(after["decision_carried"])
        from src.intevia.services import law_records
        from datetime import timedelta
        binding = next(iter(law_records.laws_in_force(self.org)))["binding"]
        project = service_work.start(board, thread, cq_reads.vote_status(**own)["result_uuid"], self.owner,
            name="Repair the footbridge", about="Keep the footpath open", leader=self.owner, due_at=None,
            activities=[("Get prices", ""), ("Book repairs", "")], laws=[binding])
        started = project.steps.get(kind="STARTED").at
        self.assertEqual(steps_for(self.owner)["project_started"], started.date())
        # A later assignment must not move the day of the original start.
        models.ServiceWork.objects.filter(project=project).update(given_at=started + timedelta(days=1))
        self.assertEqual(steps_for(self.owner)["project_started"], started.date())
        self.assertIsNone(after["decision_lost"])
        _, loss_thread = editor.start("SUGGESTION", "Paint the footbridge bright orange.")
        loss_version, = self.sql("""SELECT w.version FROM demo_written w
            JOIN core_discpostversion v ON v.version_uuid=w.version
            JOIN core_discpost p ON p.post_uuid=v.post_uuid WHERE p.thread_uuid=%s AND v.version_number=1""", [loss_thread])[0]
        loss = scope | {"thread_uuid": loss_thread}
        cq.put_forward(**loss, request_uuid=uuid4(), version_uuid=loss_version)
        self.vote(loss, ["NOT_QUALIFIED"]*4, outcome="NOT_QUALIFIED_VOTE")
        after = steps_for(self.owner)
        self.assertIsNotNone(after["decision_lost"])
        self.assertEqual(public_courses.demonstration_steps_pending_join(self.owner),
                         {k: v for k, v in after.items() if v is not None})
        self.sql("UPDATE demo_room SET closed=intevia_clock_statement() WHERE org=%s", [lo.pk])
        self.assertEqual(steps_for(self.owner), after)
        print("Steps verified for started, imported, seated, confirmed and project. No credit for generated wording. Closed retained. Other people excluded.")

    def test_one_at_a_time(self):
        from tests.test_founding_conceive import founder_with_terms
        owner, terms = founder_with_terms()
        formation = fixture.law.formation
        def start(person):
            key = uuid4().hex
            made = formation.OrganismFormationService(clock=fixture.law.support.database_now).found_living_organism(
                formation.FoundLivingOrganismCommand(credential=person.credential, demonstration=True,
                    name="Fennimere Meadow Trust", purpose="Learning", request_reference="start:"+key,
                    idempotency_key=key, accepted_terms_version_uuid=terms.terms_version_uuid))
            return models.LivingOrganism.objects.get(organism_id=made.living_organism_uuid)
        first = start(owner)
        with self.assertRaises(IntegrityError) as duplicate:
            start(owner)
        self.assertEqual(duplicate.exception.__cause__.diag.constraint_name, "demo_one_open")
        other = fixture.law.support.register_test_learner(username="reader"+uuid4().hex)
        self.assertNotEqual(start(other),first)
        self.sql("UPDATE demo_room SET closed=now() WHERE org=%s",[first.pk])
        self.refused("demonstration record fixed",lambda: self.sql(
            "UPDATE demo_room SET closed=NULL WHERE org=%s",[first.pk]))
        self.assertNotEqual(start(owner),first)
        print("Two founders, one open demonstration each. Restart after permanent close.")

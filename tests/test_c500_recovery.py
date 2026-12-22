"""Count a paused ballot from the answers in, through a real office loss and restoration."""
from unittest.mock import patch
from uuid import uuid4

from django.db import IntegrityError
from django.test import TransactionTestCase
from src.intevia.services import bundled_ballots as bundles, discussion_posts
from tests.test_c500_bundle import payment
from tests.test_c500_mandates import read_mandate
from tests.test_uc2_pages import activate_trustees

from core import models
from src.intevia.services import cq, cq_reads, discussion, policy_proposals
from src.intevia.services.organism_role_service import OrganismRoleService
from tests.test_c500_policy_settlement import policy_trial, ready, settle
from tests import test_sr_office_actions as offices
from tests import cq_authority_support as boards, election_support, test_c1b_departure as departures, test_law_acts as law
from tests import s015_0021_support as fixtures
from src.intevia.services.organism_authority import S015Authority
from src.intevia.services.organism_application_authority import ProductionApplicationAuthorityProvider


def lose_coordinator(scope, successor):
    lo = models.LivingOrganism.objects.get(organism_id=scope["organism_uuid"])
    role = models.OrganismRoleDefinition.objects.get(living_organism=lo, scope="LIVING_ORGANISM", code="COORDINATOR", active=True)
    first = models.ContextualRoleAssignment.objects.get(role_definition=role, membership__identity=lo.founder_identity)
    service = OrganismRoleService(authority=boards.authority(), clock=fixtures.database_now)
    service.transition_assignment(offices.SROfficeActionTests()._transition_command(first,"END",lo.founder_identity))
    seat = models.ContextualRoleAssignment.objects.get(role_definition=role, membership__identity=successor, state="ACTIVE")
    leave = departures.memberships.OrganismMembershipService(
        authority=S015Authority(provider=ProductionApplicationAuthorityProvider()),clock=fixtures.database_now)
    leave.leave_organism(departures.DepartureTests().command(seat.membership))
    return lo, role


def restore(lo, role, member):
    service = OrganismRoleService(authority=S015Authority(provider=ProductionApplicationAuthorityProvider()), clock=fixtures.database_now)
    commands = offices.SROfficeActionTests()
    proposal = service.propose_assignment(commands._proposal_command(role,member,member.identity))
    assignment = models.ContextualRoleAssignment.objects.get(assignment_uuid=proposal.assignment_uuid)
    return service.transition_assignment(commands._transition_command(assignment, "ASSIGN", member.identity))


class RecoveryBallotTests(TransactionTestCase):
    def board_and_coordinator(self, *, dual_role=False, until=None):
        four = boards.ordinary(4, board=True)
        owner, _, trustees, _ = four
        founder = trustees[0]
        extra = trustees[-1] if dual_role else law.add_member(owner)
        role = models.OrganismRoleDefinition.objects.get(living_organism=owner,scope="LIVING_ORGANISM",code="COORDINATOR",active=True)
        proposed = election_support.office_proposal(owner,founder,extra,role,self_proposed=False)
        service = OrganismRoleService(authority=boards.authority(),clock=fixtures.database_now)
        appointment = offices.SROfficeActionTests()._transition_command(proposed, "ASSIGN", founder)
        if until is not None:
            from dataclasses import replace
            appointment = replace(appointment, effective_until_state="FIXED", effective_until=until)
        service.transition_assignment(appointment)
        return four, extra

    def paused_vote(self):
        four, extra = self.board_and_coordinator()
        with patch.object(boards, "ordinary", return_value=four):
            signed, scope, last = ready(self, leave_founder_out=True)
        member_signature = signed | {"credential":last["credential"],"request_uuid":uuid4(),
            "author_ids":sorted([*signed["author_ids"], last["credential"].intevia_identity.pk])}
        policy_proposals.sign_revision(**member_signature)
        scope = scope | {"credential": last["credential"]}
        lo, role = lose_coordinator(scope, extra)
        return signed, scope, last, member_signature, lo, role

    def test_pause_preserves_answers_refuses_writes_and_skips_the_timer(self):
        signed, scope, last, member_signature, lo, role = self.paused_vote()
        state, = discussion._rows("SELECT public.c500_recovery_state(%s) AS head", [lo.pk])
        self.assertEqual(state["head"], "PAUSED")
        with self.assertRaisesMessage(discussion.DiscussionRefused, "restoring its Coordinator"):
            cq.answer(**last)
        with self.assertRaisesMessage(policy_proposals.ProposalRefused, "restoring its Coordinator"):
            policy_proposals.sign_revision(**(member_signature | {"request_uuid": uuid4()}))
        self.assertEqual(policy_proposals.sign_revision(**member_signature), member_signature["request_uuid"])
        self.assertEqual(discussion._rows("""SELECT * FROM public.te_cq_due(%s,
            public.intevia_clock_statement()+interval '30 days','VOTING') WHERE source_ref=%s""",
            [lo.pk,str(scope["thread_uuid"])]), [])
        self.assertEqual(settle(scope), [])
        panel = cq.board_topic_vote(**scope)
        self.assertEqual(panel["ballot"]["answered"], 2)
        self.assertFalse(panel["ballot"]["may_answer"])
        self.assertEqual(panel["ballot"]["recovery"], "PAUSED")
        self.assertEqual(cq.catch_up(credential=last["credential"]), "Nothing is due.")

    def test_separate_offices_allow_a_volunteer_to_restore_the_coordinator(self):
        """With voting on, the active volunteer takes the office and restores the organisation."""
        _, scope, last, _, lo, role = self.paused_vote()
        vacancies = discussion._rows("SELECT act_uuid FROM public.core_cqact WHERE organism_id=%s AND operation='ELECT_VACANCY'", [lo.pk])
        self.assertEqual(vacancies, [])
        member = models.OrganismMembership.objects.get(living_organism=lo, identity__credential=last["credential"])
        result = restore(lo, role, member)
        assigned = models.ContextualRoleAssignment.objects.get(assignment_uuid=result.assignment_uuid)
        self.assertEqual((assigned.membership_id, assigned.role_definition_id, assigned.state),
                         (member.pk, role.pk, "ACTIVE"))
        self.assertEqual(models.LivingOrganismEvent.objects.filter(
            living_organism=lo, action="K2_RESTORED").count(), 1)
        state, = discussion._rows("SELECT public.c500_recovery_state(%s) AS head", [lo.pk])
        self.assertEqual(state["head"], "OPEN")
        self.assertEqual(settle(scope), [])
        self.assertEqual(cq.board_topic_vote(**scope)["ballot"]["answered"], 2)

    def test_dual_role_departure_rolls_back_on_election_vacancy(self):
        """Both trustees leave and their vacancies wait. After a volunteer restores the office each call opens once."""
        from django.test import override_settings
        from django.urls import reverse
        from tests.test_uc1_office_page import signed_in

        from src.intevia.services import elections

        lo, scope, people, board = boards.ordinary(3, board=True)
        activate_trustees(scope, board)
        url = reverse("organisation_leave", args=[lo.organism_id])
        for index, person in enumerate(people[:2]):
            member = models.OrganismMembership.objects.get(living_organism=lo, identity=person)
            place = models.CircleParticipation.objects.get(membership=member, circle=board)
            with override_settings(ALLOWED_HOSTS=["testserver"]):
                client = signed_in(person)
                shown = client.get(url)
                if index == 0:
                    self.assertContains(shown, "only Organisation Coordinator")
                    self.assertContains(shown, "Your place on the Board will be vacant.")
                    self.assertContains(shown, "has an Organisation Coordinator again.")
                    # A wording check only: with voting off no call can open, so none is promised.
                    from core import organisation_leave
                    with patch.object(organisation_leave, "_voting", return_value=False):
                        quiet = client.get(url)
                    self.assertContains(quiet, "Your place on the Board will be vacant.")
                    self.assertNotContains(quiet, "The call to fill it opens")
                else:
                    self.assertNotContains(shown, "Your place on the Board will be vacant.")
                result = client.post(url, {"command": shown.context["command"], "word": "LEAVE"})
                self.assertRedirects(result, reverse("shell"), fetch_redirect_response=False)
            member.refresh_from_db()
            lo.refresh_from_db()
            self.assertEqual(member.state, "ENDED")
            self.assertFalse(models.ContextualRoleAssignment.objects.filter(membership=member, state="ACTIVE").exists())
            self.assertTrue(models.CircleParticipationEnd.objects.filter(participation=place).exists())
            self.assertEqual(lo.head_event.action, "WITHOUT_COORDINATOR")
            self.assertEqual(models.LivingOrganismEvent.objects.filter(
                living_organism=lo, action="WITHOUT_COORDINATOR").count(), 1)
            self.assertTrue(discussion._rows("SELECT ending FROM public.elect_vacancy_sources "
                                             "WHERE organism_id=%s AND ending=%s", [lo.pk, place.participation_uuid]))
            self.assertFalse(elections.catch_up_vacancies(credential=people[-1].credential))
            self.assertEqual(discussion._rows("SELECT ending FROM public.core_electvacancy WHERE organism_id=%s",
                                              [lo.pk]), [])
            self.assertEqual(discussion._rows("SELECT * FROM public.te_elect_vacancy_due("
                                              "%s,public.intevia_clock_statement())", [lo.pk]), [])
        # Once a volunteer restores the office, each held Board call opens, and opens once.
        role = models.OrganismRoleDefinition.objects.get(
            living_organism=lo, scope="LIVING_ORGANISM", code="COORDINATOR", active=True)
        restore(lo, role, models.OrganismMembership.objects.get(living_organism=lo, identity=people[-1]))
        calls = "SELECT ending FROM public.core_electvacancy WHERE organism_id=%s"
        self.assertTrue(elections.catch_up_vacancies(credential=people[-1].credential))
        self.assertEqual(len(discussion._rows(calls, [lo.pk])), 2)
        self.assertFalse(elections.catch_up_vacancies(credential=people[-1].credential))
        self.assertEqual(len(discussion._rows(calls, [lo.pk])), 2)

    def test_restoration_before_deadline_counts_the_two_saved_answers(self):
        """Restoration closes answering and settles once with exactly the two saved answers."""
        signed, scope, last, member_signature, lo, role = self.paused_vote()
        member = models.OrganismMembership.objects.get(living_organism=lo,identity__credential=last["credential"])
        restore(lo, role, member)
        with self.assertRaises(cq.CQRefused):
            cq.answer(**last)
        due = discussion._rows("""SELECT * FROM public.te_cq_due(%s,public.intevia_clock_statement(),'VOTING')
            WHERE source_ref=%s""", [lo.pk,str(scope["thread_uuid"])])
        self.assertEqual(len(due), 1)
        with policy_trial():
            cq.catch_up(credential=last["credential"])
            cq.catch_up(credential=last["credential"])
        result, = settle(scope)
        self.assertEqual(result["facts"]["count"]["participated"], 2)
        self.assertEqual(result["facts"]["count"]["kind"], "NOT_QUALIFIED_INSUFFICIENT_PARTICIPATION")
        self.assertEqual(cq_reads.vote_status(**scope, ballot_uuid=last["ballot_uuid"])["phase"], "RESULT")

    def test_preparation_and_clarity_are_filtered_and_commands_remain_unspent(self):
        four, extra = self.board_and_coordinator()
        with patch.object(boards, "ordinary", return_value=four), patch(
            "tests.test_policy_revision_pages.activate_trustees",
            side_effect=lambda scope, circle: activate_trustees(scope, circle, clarity=True),
        ):
            signed, parent, opening = payment(self)
        bundles.form(payment_opening=opening, **signed)
        ordinary = signed | {"origin_kind":"POLICY","origin_thread":None}
        scopes = []
        for index in range(3):
            thread = policy_proposals.start_revision(title="Policy for discussion", **(ordinary | {"request_uuid":uuid4()}))
            scope = parent | {"thread_uuid":thread}
            row, = discussion._rows("SELECT version_uuid FROM public.discp_posts WHERE thread_uuid=%s AND post_number=1", [thread])
            act = dict(version_uuid=row["version_uuid"], attachment=read_mandate(scope), request_uuid=uuid4())
            scopes.append((scope,act))
            if index < 2:
                cq.put_forward(**scope, **act)
            if index == 1:
                cq.mark_prepared(**scope,request_uuid=uuid4())
        def due(phase):
            return discussion._rows("""SELECT source_ref FROM public.te_cq_due(%s,
                public.intevia_clock_statement()+interval '90 days',%s)""", [four[0].pk,phase])
        for (scope,_), phase in zip(scopes, ("PREPARATION","CLARITY")):
            self.assertIn({"source_ref":str(scope["thread_uuid"])},due(phase))
        lose_coordinator(parent, extra)
        self.assertEqual((due("PREPARATION"),due("CLARITY")), ([],[]))
        prep, clarity, unstarted = (entry[0] for entry in scopes)
        topic = clarity["thread_uuid"]
        category, = discussion._rows("SELECT category_uuid FROM public.core_discthread WHERE thread_uuid=%s", [topic])
        commands = (
            (cq.put_forward,unstarted | scopes[2][1]),
            (cq.mark_prepared,prep),
            (cq.withdraw,clarity),
            (discussion_posts.reply,clarity | {"category_uuid":category["category_uuid"],"post_uuid":uuid4(),"markdown":"Please clarify."}),
            (bundles.edit,parent | {"purpose":"POLICY","wording":"Revised words","affirm":True,"predecessor":signed["request_uuid"]}),
            (bundles.divide,parent | {"pair":signed["request_uuid"]}),
            (policy_proposals.withdraw_revision,unstarted),
        )
        for command, fields in commands:
            with self.subTest(command=command.__name__), self.assertRaisesRegex(
                (discussion.DiscussionRefused,policy_proposals.ProposalRefused),"restoring its Coordinator"
            ):
                command(**(fields | {"request_uuid":uuid4()}))
        self.assertEqual(bundles.division(parent["thread_uuid"]), None)
        self.assertEqual(settle(clarity), [])

    def test_dissolution_keeps_historical_answers_and_ends_scheduling(self):
        from datetime import timedelta
        from intevia.test_postgresql_backend import clock
        from src.intevia.services import timed_events

        _, scope, last, _, lo, _ = self.paused_vote()
        clock.advance_to(fixtures.database_now() + timedelta(days=61))
        carrier = last["credential"].intevia_identity
        wake = timed_events.Wake(str(lo.organism_id), carrier.pk, carrier.credential_id, carrier.access_epoch)
        phases = []
        for _ in range(64):
            step = timed_events.run(wake, alias="default")
            if (step.consumer, step.purpose, step.result) == ("C2", "PHASE", "OPENED"):
                head, = discussion._rows("SELECT public.c500_recovery_state(%s) AS head", [lo.pk])
                phases.append(head["head"])
                if head["head"] == "ENDED":
                    break
        self.assertEqual(phases, ["PAUSED", "ENDED"])
        state, = discussion._rows("SELECT public.c500_recovery_state(%s) AS state", [lo.pk])
        self.assertEqual(state["state"], "ENDED")
        self.assertEqual(settle(scope), [])
        answers, = discussion._rows("""SELECT count(*) AS n FROM public.core_cqact
            WHERE operation='ANSWER' AND thread_uuid=%s AND request->>'ballot'=%s""",
            [scope["thread_uuid"], str(last["ballot_uuid"])])
        self.assertEqual(answers["n"], 2)
        for phase in ("PREPARATION", "CLARITY", "VOTING"):
            self.assertEqual(discussion._rows("""SELECT * FROM public.te_cq_due(%s,
                public.intevia_clock_statement(),%s) WHERE source_ref=%s""",
                [lo.pk,phase,str(scope["thread_uuid"])]), [])

    def test_loss_races_the_last_answer_in_both_orders(self):
        from functools import partial

        for loss_first in (True, False):
            with self.subTest(loss_first=loss_first):
                four, coordinator = self.board_and_coordinator()
                with patch.object(boards, "ordinary", return_value=four):
                    signed, scope, last = ready(self, leave_founder_out=True)
                cq.answer(**(last | {"credential":signed["credential"], "request_uuid":uuid4()}))
                loss = partial(lose_coordinator, scope, coordinator)
                answer = partial(cq.answer, **last)
                with policy_trial():
                    first, second = (loss, answer) if loss_first else (answer, loss)
                    delayed = self.race_at_commit(first, second, four[0], scope, loss_first, "ANSWER")
                    if loss_first:
                        with self.assertRaisesMessage(discussion.DiscussionRefused, "restoring its Coordinator"):
                            delayed.result()
                    else:
                        delayed.result()
                self.assertEqual(len(settle(scope)), int(not loss_first))
                row, = discussion._rows("SELECT count(*) AS n FROM public.core_cqact WHERE act_uuid=%s", [last["request_uuid"]])
                self.assertEqual(row["n"], int(not loss_first))

    def test_loss_races_division_in_both_orders(self):
        from functools import partial

        for loss_first in (True, False):
            with self.subTest(loss_first=loss_first):
                four, coordinator = self.board_and_coordinator()
                with patch.object(boards, "ordinary", return_value=four):
                    signed, scope, opening = payment(self)
                bundles.form(payment_opening=opening, **signed)
                loss = partial(lose_coordinator, scope, coordinator)
                divide = partial(bundles.divide, **scope, pair=signed["request_uuid"], request_uuid=uuid4())
                first, second = (loss, divide) if loss_first else (divide, loss)
                delayed = self.race_at_commit(first, second, four[0], scope, loss_first, "DIVIDE")
                if loss_first:
                    with self.assertRaisesMessage(policy_proposals.ProposalRefused, "restoring its Coordinator"):
                        delayed.result()
                else:
                    delayed.result()
                self.assertEqual(bool(bundles.division(scope["thread_uuid"])), not loss_first)

    def race_at_commit(self, first, second, lo, scope, loss_first, operation):
        """Hold the first real top-level commit until PostgreSQL observes the second waiting."""
        from concurrent.futures import Future, ThreadPoolExecutor, wait
        from time import monotonic
        from django.db import connections

        db = connections["default"]
        commit = db.commit
        backend, start = Future(), Future()

        def contender():
            try:
                backend.set_result(discussion._rows("SELECT pg_backend_pid() AS pid", [])[0]["pid"])
                start.result(timeout=30)
                return second()
            finally:
                connections.close_all()

        def before_commit():
            if not start.done():
                if loss_first:
                    entered = models.LivingOrganismEvent.objects.filter(living_organism=lo, action="WITHOUT_COORDINATOR").exists()
                elif operation == "ANSWER":
                    entered = bool(settle(scope))
                else:
                    entered = bool(bundles.division(scope["thread_uuid"]))
                if entered:
                    start.set_result(True)
                    limit = monotonic() + 8
                    while monotonic() < limit:
                        blocked, = discussion._rows("SELECT pg_backend_pid() = ANY(pg_blocking_pids(%s)) AS waiting", [backend.result(timeout=5)])
                        if blocked["waiting"]:
                            break
                        if other.done():
                            other.result()
                            self.fail("The second command bypassed the first commit.")
                        wait([other], timeout=0.02)
                    else:
                        self.fail("PostgreSQL did not observe the competing connection waiting.")
            commit()

        with ThreadPoolExecutor(max_workers=1) as pool:
            other = pool.submit(contender)
            try:
                with patch.object(db, "commit", side_effect=before_commit):
                    first()
                self.assertTrue(start.done())
            finally:
                if not start.done():
                    start.set_exception(RuntimeError("First command did not reach the expected commit."))
        return other

    def test_expiry_noticed_after_opening_pauses_the_same_ballot(self):
        from datetime import timedelta
        from intevia.test_postgresql_backend import clock
        from src.intevia.services import organism_recovery

        expiry = fixtures.database_now() + timedelta(hours=2)
        four, coordinator = self.board_and_coordinator(until=expiry)
        lo, _, trustees, _ = four
        with patch.object(boards, "ordinary", return_value=four):
            from tests.test_c500_signature import reviewed
            signed = reviewed(self)
        topic = policy_proposals.start_revision(title="Consider the successor", **signed)
        scope = {k: signed[k] for k in ("credential", "organism_uuid", "circle_uuid")}
        scope["thread_uuid"] = topic
        opening, = discussion._rows("SELECT version_uuid FROM public.discp_posts WHERE thread_uuid=%s AND post_number=1", [topic])
        cq.put_forward(**scope, request_uuid=uuid4(), version_uuid=opening["version_uuid"], attachment=read_mandate(scope))
        role = models.ContextualRoleAssignment.objects.get(role_definition__scope="LIVING_ORGANISM",
            role_definition__code="COORDINATOR", membership__identity=lo.founder_identity, membership__living_organism=lo,
            state="ACTIVE")
        service = OrganismRoleService(authority=boards.authority(), clock=fixtures.database_now)
        service.transition_assignment(offices.SROfficeActionTests()._transition_command(role, "END", lo.founder_identity))
        clock.advance_to(expiry + timedelta(minutes=5))
        cq.mark_prepared(**scope, request_uuid=uuid4())
        ballot = cq_reads.vote_status(**scope)["ballot"]
        for person in trustees[:2]:
            cq.answer(**(scope | {"credential":person.credential}), ballot_uuid=ballot, choice="QUALIFIED", request_uuid=uuid4())
        organism_recovery.advance("default", lo.pk)
        pause = models.LivingOrganismEvent.objects.get(living_organism=lo, action="WITHOUT_COORDINATOR")
        self.assertEqual(pause.effective_at, expiry)
        opened = models.LivingOrganismEvent.objects.get(event_uuid=ballot)
        self.assertGreater(pause.sequence, opened.sequence)
        panel = cq.board_topic_vote(**scope)["ballot"]
        self.assertEqual((panel["ballot_uuid"], panel["recovery"], panel["answered"]), (ballot,"PAUSED",2))

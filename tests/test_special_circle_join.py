"""Exercise special Circle applications through the commands and the installed storage guards."""

from importlib import import_module
from uuid import uuid4

from django.db import IntegrityError, connection, transaction
from django.test import TransactionTestCase

from core import circle_join, models
from src.intevia.services import circle_commands as circles
from tests import s015_0021_support as support
from tests import test_special_circle_opening as birth
from tests.circle_reason_support import REASON
from tests.test_law_acts import add_member, ordinary_birth


def application(lo, circle, person):
    member = models.OrganismMembership.objects.get(living_organism=lo, identity=person)
    key = uuid4()
    return dict(credential=person.credential, organism_uuid=lo.organism_id, circle_uuid=circle.circle_uuid,
                membership_uuid=member.membership_uuid, request_uuid=key,
                consent="circle-application:" + str(key), join_message=REASON)


def answer(request, person, outcome):
    return circles.answer_application(credential=person.credential, organism_uuid=request["organism_uuid"],
                                      circle_uuid=request["circle_uuid"], request_uuid=request["request_uuid"],
                                      outcome=outcome)


def journey(kind="FINANCE"):
    lo, officer = ordinary_birth(offering_choice="FREE")
    circle = circles.form(**birth.opening(lo, officer, kind))
    person = add_member(lo)
    return lo, officer, circle, person, application(lo, circle, person)


class SpecialJoinTests(TransactionTestCase):
    def test_three_offices(self):
        """DC01: each special office can admit a second participant without giving them office."""
        lo, officer = ordinary_birth(offering_choice="FREE")
        person = add_member(lo)
        for kind in ("APPLICATION", "FINANCE", "OPERATIONS"):
            with self.subTest(kind=kind):
                opening = birth.opening(lo, officer, kind)
                circle = circles.form(**opening)
                args = application(lo, circle, person)
                request = circles.request_place(**args)
                place = answer(args, officer, "ACCEPT")
                decision = models.CircleAdmissionDecision.objects.get(request=request)
                with connection.cursor() as cur:
                    cur.execute("SELECT public.circle_office_decision(%s,%s,'ACCEPT',%s,%s)",
                                [opening["request_uuid"], request.request_uuid, officer.pk, person.pk])
                    reference, = cur.fetchone()
                self.assertEqual((decision.route, decision.constitutional_route, decision.settings_basis,
                                  decision.deciding_party, decision.deciding_identity_id, decision.enterer_identity_id,
                                  decision.actor_state, decision.authority_decision_reference, decision.outcome),
                                 ("APPLICATION_MODE", "APPLICATION", "mode:APPLICATION", "office:CIRCLE_COORDINATOR",
                                  officer.pk, officer.pk, "LIVING_ORGANISM", reference, "ACCEPT"),
                                 "Bind the institution's answer to this particular office, request and member.")
                self.assertEqual((place.decision_id, place.circle_id, place.membership_id),
                                 (decision.pk, circle.pk, request.membership_id), "Seat the person who applied.")
                self.assertFalse(models.ContextualRoleAssignment.objects.filter(
                    circle=circle, membership=request.membership).exists(), "Membership alone grants no office.")

    def test_reason_contract(self):
        """DC02: the form and special command count the same canonical 180 to 999 characters."""
        _, _, _, _, args = journey()
        for n in (179, 180, 999, 1000):
            raw = " \t" + "x" * (n - 2) + "\r\ny \n"
            form = circle_join.AskForm({"message": raw})
            self.assertEqual(form.is_valid(), n in (180, 999), "Apply the input limits after normalisation.")
            with transaction.atomic():
                if n in (180, 999):
                    row = circles.request_place(**dict(args, join_message=raw))
                    row.refresh_from_db()
                    self.assertEqual(row.join_message, "x" * (n - 2) + "\ny", "Keep exactly the counted text.")
                    self.assertEqual(form.cleaned_data["message"], row.join_message, "Keep the form and storage aligned.")
                else:
                    with self.assertRaises(circles.CircleAccessRefused, msg="The command must enforce its own limit."):
                        circles.request_place(**dict(args, join_message=raw))
                transaction.set_rollback(True)

    def direct(self, lo, circle, person, args, message):
        at = support.database_now()
        return models.CircleJoinRequest.objects.create(
            request_uuid=args["request_uuid"], circle=circle,
            membership=models.OrganismMembership.objects.get(living_organism=lo, identity=person),
            initiated_by="CIRCLE_MEMBER", consent_reference=args["consent"], join_message=message,
            enterer_identity=person, seat_rule_uuid=lo.founding_authority_basis.basis_uuid,
            seat_id=str(args["membership_uuid"]), occurred_at=at, effective_at=at, received_at=at)

    def refused_write(self, expected, operation):
        before = birth.facts()
        with self.assertRaises(IntegrityError, msg="The installed storage check must refuse.") as denied:
            with transaction.atomic():
                operation()
                transaction.set_rollback(True)
        cause = denied.exception.__cause__
        self.assertEqual((cause.sqlstate, cause.diag.message_primary), ("23514", expected),
                         "Require this guard and its own refusal.")
        self.assertEqual(birth.facts(), before, "A refused write must leave the chain intact.")

    def test_storage_reason(self):
        """DC03: direct special requests need canonical reasons of 180 through 9,999 characters."""
        lo, _, circle, person, args = journey("OPERATIONS")
        for message in (None, "x" * 179, "x" * 10000, " " + REASON, REASON + "\r\n" + REASON):
            self.refused_write("CIRCLE_MESSAGE_SCOPE", lambda: self.direct(lo, circle, person, args, message))
        row = self.direct(lo, circle, person, args, "x" * 9999)
        self.assertEqual(len(models.CircleJoinRequest.objects.get(pk=row.pk).join_message), 9999,
                         "Keep the separate storage ceiling.")

    def test_decline(self):
        """DC04: only the sitting Coordinator can decline and the refusal grants no place."""
        _, officer, circle, person, args = journey()
        request = circles.request_place(**args)
        with self.assertRaises(circles.CircleAccessRefused, msg="The applicant cannot decide."):
            answer(args, person, "DECLINE")
        decision = answer(args, officer, "DECLINE")
        self.assertEqual((decision.request_id, decision.outcome, decision.deciding_identity_id),
                         (request.pk, "DECLINE", officer.pk), "Record who refused the request.")
        self.assertEqual(answer(args, officer, "DECLINE").pk, decision.pk, "Recover the same decline.")
        with self.assertRaises(circles.CircleAccessRefused, msg="Do not reopen a declined request."):
            answer(args, officer, "ACCEPT")
        self.assertFalse(models.CircleParticipation.objects.filter(circle=circle, membership=request.membership).exists(),
                         "A refusal must not seat the applicant.")

    def test_withdrawal(self):
        """DC05: only the applicant can withdraw an unanswered application as a personal act."""
        _, officer, circle, person, args = journey("APPLICATION")
        req = circles.request_place(**args)
        with self.assertRaises(circles.CircleAccessRefused, msg="An officer cannot withdraw for the applicant."):
            answer(args, officer, "WITHDRAWN")
        result = answer(args, person, "WITHDRAWN")
        self.assertEqual((result.actor_id, result.enterer_identity_id, result.deciding_identity_id,
                          result.actor_state, result.actor_access_epoch, result.outcome),
                         (person.pk, person.pk, person.pk, "PARTY", person.access_epoch, "WITHDRAWN"),
                         "Bind this withdrawal to the applicant and the current access epoch.")
        self.assertEqual(answer(args, person, "WITHDRAWN").pk, result.pk, "Read the same personal receipt.")
        with self.assertRaises(circles.CircleAccessRefused, msg="Do not admit a withdrawn applicant."):
            answer(args, officer, "ACCEPT")
        self.assertFalse(models.CircleParticipation.objects.filter(circle=circle, membership=req.membership).exists(),
                         "Withdrawal must leave no place.")

    def test_one_request_and_place(self):
        """DC06: retries can recover one request and one accepted place only."""
        lo, officer, circle, person, args = journey()
        request = circles.request_place(**args)
        self.assertEqual(circles.request_place(**dict(args, join_message="\t" + REASON)).pk, request.pk,
                         "Recover the exact canonical request.")
        with self.assertRaises(circles.CircleAccessRefused, msg="Do not change an earlier reason."):
            circles.request_place(**dict(args, join_message=REASON + " More."))
        with self.assertRaises(circles.CircleAccessRefused, msg="Keep one open request for this member and period."):
            circles.request_place(**application(lo, circle, person))
        place = answer(args, officer, "ACCEPT")
        same = circles.admit(credential=officer.credential, organism_uuid=lo.organism_id,
                             circle_uuid=circle.circle_uuid, request_uuid=request.request_uuid)
        self.assertEqual(same.pk, place.pk, "Both commands must recover the same place.")
        with self.assertRaises(circles.CircleAccessRefused, msg="Do not admit an existing participant twice."):
            circles.request_place(**application(lo, circle, person))
        self.assertEqual(models.CircleParticipation.objects.filter(circle=circle, membership=request.membership).count(),
                         1, "Keep a single place.")

    def test_no_instrument(self):
        """DC07: a positive instrument cannot replace this Circle's deciding office."""
        from tests import test_circle_operations as operations

        fx = operations.CircleOperationsTests()
        fx.setUp()
        fx.fx._custom_entitlement()
        circle = circles.form(**birth.opening(fx.lo, fx.actor))
        applicant, other = fx.fx._member().identity, fx.fx._member().identity
        args = application(fx.lo, circle, applicant)
        req = circles.request_place(**args)
        fx.grant(circle.circle_uuid, "ADMIT:" + str(req.request_uuid), actor=other, beneficiary=applicant)
        before = birth.facts()
        with self.assertRaises(circles.CircleAccessRefused, msg="A finding is not an appointment."):
            circles.admit(credential=other.credential, organism_uuid=fx.lo.organism_id,
                          circle_uuid=circle.circle_uuid, request_uuid=req.request_uuid)
        self.assertEqual(birth.facts(), before, "Leave the application unanswered.")

    def test_adverse_request(self):
        """DC08: an adverse finding for this exact request blocks entry."""
        lo, _, circle, person, args = journey()
        scope = circles.case_scope(lo, circle.circle_uuid, "REQUEST:" + str(args["request_uuid"]), person, person)
        birth.SpecialOpeningTests().finding(scope, False)
        before = birth.facts()
        with self.assertRaises(circles.CircleAccessRefused, msg="Apply the adverse finding before writing."):
            circles.request_place(**args)
        self.refused_write("U4J_REQUEST", lambda: self.direct(lo, circle, person, args, REASON))
        self.assertEqual(birth.facts(), before, "No ruled-out request may survive.")

    def test_contested_admission(self):
        """DC09: a disputed admission cannot be used to seat an applicant."""
        lo, officer, circle, person, args = journey()
        request = circles.request_place(**args)
        scope = circles.case_scope(lo, circle.circle_uuid, "ADMIT:" + str(request.request_uuid), officer, person)
        birth.SpecialOpeningTests().finding(scope, True)
        before = birth.facts()
        with self.assertRaises(circles.CircleAccessRefused, msg="Check the contested grant even for a seated officer."):
            answer(args, officer, "ACCEPT")
        self.assertEqual(birth.facts(), before, "Leave the application undecided.")

    def test_office_lapse(self):
        """DC10: adverse standing after submission removes the holder's right to answer."""
        lo, officer, circle, person, args = journey()
        circles.request_place(**args)
        key = models.ContextualRoleAssignment.objects.get(circle=circle, membership__identity=officer).assignment_uuid
        birth.SpecialOpeningTests().finding(circles.case_scope(lo, key, "COUNT_OFFICE", officer, officer), False)
        before = birth.facts()
        with self.assertRaises(circles.CircleAccessRefused, msg="A lapsed office cannot decline an application."):
            answer(args, officer, "DECLINE")
        self.assertEqual(birth.facts(), before, "No answer or place may be recorded.")

    def test_reverse_reason(self):
        """DC11: a reason on a special request independently prevents reversal."""
        _, _, _, _, args = journey()
        req = circles.request_place(**args)
        migration = import_module("core.migrations.0146_special_circle_opening")
        with transaction.atomic(), connection.schema_editor(atomic=False) as editor:
            with self.assertRaisesMessage(RuntimeError, "A special Circle request carries a reason."):
                migration.prepare_reverse(None, editor)
        self.assertEqual(models.CircleJoinRequest.objects.get(pk=req.pk).join_message, REASON,
                         "Keep the recorded reason intact.")


    def test_mandate(self):
        """DC12: a live mandate leaves the special application with its Circle chair alone."""
        from tests import committee_support as committee
        from tests import test_circle_committee_dormancy as dormancy

        opened = []

        def before_board(owner, founder, article, version):
            opened.append(circles.form(**birth.opening(owner, founder)))

        case = dormancy.CircleCommitteeDormancyTests()
        lo, _, board, voters = committee.formation_board(
            case, offering="COMPLIMENTARY_BETA", after_article=before_board)
        circle, = opened
        founder, other, _ = voters
        proposal, _ = committee.mandate(lo, founder, circle, "2", publisher=committee.first_version,
                                         terms={"committee_work": {"return_to": "CHAIR"}})
        committee.decide_instrument(case, board, proposal, voters)
        cut = support.database_now()
        with connection.cursor() as cur:
            cur.execute("""SELECT public.cmt_live(m.binding,%s,%s),a.assignment_uuid
                             FROM public.cmt_current(%s,%s,%s) m
                             JOIN public.core_contextualroleassignment a
                               ON a.id=public.cmt_chair_at(m.binding,%s,%s)""", [cut, cut, circle.pk, cut, cut, cut, cut])
            self.assertEqual(cur.fetchone(), (True, models.CircleStateEvent.objects.get(
                circle=circle, sequence=1).event_uuid), "Establish the real mandate and its chair first.")
        person = add_member(lo)
        args = application(lo, circle, person)
        req = circles.request_place(**args)
        with self.assertRaises(circles.CircleAccessRefused, msg="The Board office cannot decide this application."):
            answer(args, other, "ACCEPT")
        before = models.CircleAdmissionDecision.objects.filter(request=req).count()
        place = answer(args, founder, "ACCEPT")
        self.assertEqual((before, place.decision.route, place.decision.deciding_identity_id, place.membership_id),
                         (0, "APPLICATION_MODE", founder.pk, req.membership_id), "The chair's answer alone seats the applicant.")

    def test_reserved_boundary(self):
        """DC13: neither GOVERNANCE nor a mandated generic Circle takes a special reason."""
        from tests import test_circle_committee_dormancy as dormancy

        case = dormancy.CircleCommitteeDormancyTests()
        case.setUp()
        ordinary, _ = case.form_mandate()
        board = models.Circle.objects.get(parent_organism=case.lo, kind="GOVERNANCE")
        person = add_member(case.lo)
        for circle in (ordinary, board):
            with self.subTest(kind=circle.kind), self.assertRaises(
                circles.CircleAccessRefused, msg="Do not open the special gate for this Circle."
            ):
                circles.request_place(**application(case.lo, circle, person))
        args = application(case.lo, ordinary, person)
        self.refused_write("CIRCLE_MESSAGE_SCOPE", lambda: self.direct(case.lo, ordinary, person, args, REASON))

    def test_storage_source(self):
        """DC14: storage rejects a decision reference copied from another request."""
        _, officer, circle, person, args = journey()
        req = circles.request_place(**args)
        key = models.CircleStateEvent.objects.get(circle=circle, sequence=1).event_uuid
        with connection.cursor() as cur:
            cur.execute("SELECT public.circle_office_decision(%s,%s,'DECLINE',%s,%s)",
                        [key, uuid4(), officer.pk, person.pk])
            wrong, = cur.fetchone()
        changed = []

        def substitute(execute, sql, params, many, context):
            if str(sql).startswith('INSERT INTO "core_circleadmissiondecision"'):
                columns = str(sql).split("(", 1)[1].split(")", 1)[0].replace('"', "").split(",")
                index = [name.strip() for name in columns].index("authority_decision_reference")
                values = list(params)
                changed.append(values[index])
                values[index] = wrong
                params = tuple(values)
            return execute(sql, params, many, context)

        with circles.command_context("default", officer.credential, args["organism_uuid"]) as (_, actor, at):
            with connection.execute_wrapper(substitute):
                self.refused_write("U4J_ANSWER", lambda: circles._application_answer(
                    "default", req, actor, "DECLINE", at))
        self.assertEqual(len(changed), 1, "Reach the actual decision insert once.")
        self.assertNotEqual(changed[0], wrong, "Substitute the request only.")
        self.assertFalse(models.CircleAdmissionDecision.objects.filter(request=req).exists(), "Keep it unanswered.")

    def test_direct_instrument(self):
        """DC15: even the old complete finding cannot authorise a fresh instrument decision."""
        from tests import test_circle_operations as operations

        fx = operations.CircleOperationsTests()
        fx.setUp()
        fx.fx._custom_entitlement()
        circle = circles.form(**birth.opening(fx.lo, fx.actor))
        member = fx.fx._member()
        req = fx.request(circle, member)
        act = "ADMIT:" + str(req.request_uuid)
        fx.grant(circle.circle_uuid, act, beneficiary=member.identity)

        def insert():
            at = support.database_now()
            finding, source = circles.evidence("default", fx.lo, circle.circle_uuid, act, fx.actor, member.identity, at)
            models.CircleAdmissionDecision.objects.create(
                request=req, route="ORDINARY", constitutional_route="INSTRUMENT",
                deciding_party="INSTRUMENT", deciding_identity=fx.actor, self_decision=False, outcome="ACCEPT",
                authority_decision_reference=source, settings_basis="finding:" + str(finding.determination_uuid),
                seat_id=req.seat_id, seat_rule_uuid=req.seat_rule_uuid, actor_state="LIVING_ORGANISM",
                actor_capacity="STANDING", entry_mode="TRANSPORT", enterer_identity=fx.actor,
                composing_rule_state="NA_TRANSPORT", composer_state="NA_TRANSPORT",
                occurred_at=at, effective_at=at, received_at=at)

        self.refused_write("U4J_INSTRUMENT", insert)

    def test_wrong_circle(self):
        """DC16: the correct request key cannot carry a decision into a different Circle."""
        lo, officer, _, _, args = journey()
        req = circles.request_place(**args)
        other = circles.form(**birth.opening(lo, officer, "OPERATIONS"))
        with self.assertRaises(circles.CircleAccessRefused, msg="Bind the application to the named Circle."):
            answer(dict(args, circle_uuid=other.circle_uuid), officer, "DECLINE")
        self.assertFalse(models.CircleAdmissionDecision.objects.filter(request=req).exists(),
                         "No decision may cross Circle boundaries.")

    def test_mismatched_agreement(self):
        """DC17: storage binds an applicant's consent to the supplied request key."""
        lo, _, circle, person, args = journey()
        altered = dict(args, consent="circle-application:" + str(uuid4()))
        self.refused_write("U4J_REQUEST", lambda: self.direct(lo, circle, person, altered, REASON))


    def test_root_membership(self):
        """DC18: both receipted root special Circles can admit a member without appointing them."""
        from src.intevia.services import root_circles, root_genesis
        from tests import root_genesis_support as root

        lo = root_genesis.execute(root.command())
        founder = models.RootGenesis.objects.get(organism_uuid=lo.organism_id).founder
        root.prepare_root_beta(lo, founder)
        receipt = root_circles.birth_inventory(credential=founder.credential, organism_uuid=lo.organism_id,
                                               request_uuid=uuid4())
        person = add_member(lo)
        for slot, kind in ((5, "OPERATIONS"), (7, "FINANCE")):
            circle = models.Circle.objects.get(parent_organism=lo, kind=kind,
                                               circle_uuid=receipt.circles[slot - 1]["circle_uuid"])
            args = application(lo, circle, person)
            request = circles.request_place(**args)
            place = answer(args, founder, "ACCEPT")
            self.assertEqual((place.decision.request_id, place.membership.identity_id), (request.pk, person.pk),
                             "Link the ordinary application to the member's own place.")
            self.assertFalse(models.ContextualRoleAssignment.objects.filter(
                circle=circle, membership=place.membership).exists(), "No appointment is released here.")

    def test_office_replay(self):
        """DC19: a former holder cannot recover an application decision as a current officer."""
        lo, officer, circle, _, args = journey()
        req = circles.request_place(**args)
        decision = answer(args, officer, "DECLINE")
        opened = models.CircleStateEvent.objects.get(circle=circle, sequence=1)
        circles.leave(credential=officer.credential, organism_uuid=lo.organism_id, circle_uuid=circle.circle_uuid,
                      participation_uuid=opened.event_uuid, request_uuid=uuid4(), confirmed=True)
        with self.assertRaises(circles.CircleAccessRefused, msg="Loss of office must close the replay route."):
            answer(args, officer, "DECLINE")
        self.assertEqual(models.CircleAdmissionDecision.objects.get(request=req).pk, decision.pk,
                         "The original decision stays on record.")

    def test_applicant_leaves(self):
        """DC20: leaving the organisation closes access to the earlier application."""
        from src.intevia.services import organism_membership_service
        from tests import test_circle_operations as operations
        from tests.test_c1b_departure import DepartureTests

        fx = operations.CircleOperationsTests()
        fx.setUp()
        fx.fx._custom_entitlement()
        circle = circles.form(**birth.opening(fx.lo, fx.actor))
        member = fx.fx._member()
        args = application(fx.lo, circle, member.identity)
        req = circles.request_place(**args)
        service = organism_membership_service.OrganismMembershipService(
            authority=fx.fx.authority, clock=support.database_now)
        service.leave_organism(DepartureTests().command(member))
        with self.assertRaises(circles.CircleAccessRefused, msg="The old request cannot restore access to its reason."):
            circles.request_place(**args)
        with self.assertRaises(circles.CircleAccessRefused, msg="Do not accept an ended membership."):
            answer(args, fx.actor, "ACCEPT")
        self.assertFalse(models.CircleAdmissionDecision.objects.filter(request=req).exists(),
                         "Leave the old request unanswered.")

    def test_join_keys(self):
        """DC21: malformed identifiers on all three entry points get the common refusal."""
        _, officer, _, _, args = journey()
        circles.request_place(**args)
        common = dict(credential=officer.credential, organism_uuid=args["organism_uuid"],
                      circle_uuid=args["circle_uuid"], request_uuid=args["request_uuid"])
        for route, valid in ((circles.request_place, args), (circles.admit, common),
                             (circles.answer_application, dict(common, outcome="DECLINE"))):
            for key in valid:
                if key.endswith("_uuid"):
                    with self.subTest(route=route.__name__, key=key):
                        with self.assertRaises(circles.CircleAccessRefused) as denied:
                            route(**dict(valid, **{key: "broken"}))
                        self.assertEqual(getattr(denied.exception, "code", None), "CIRCLE_UNAVAILABLE",
                                         "Refuse a malformed key without disclosing the target.")

    def test_join_storage_lapse(self):
        """DC22: a storage lapse on either special join write is quiet with its cause kept."""
        _, officer, _, _, args = journey()
        for table, reason in (("core_circlejoinrequest", "U4J_REQUEST"),
                              ("core_circleadmissiondecision", "U4J_ANSWER")):
            def lapse(execute, sql, params, many, context):
                if str(sql).startswith(f'INSERT INTO "{table}"'):
                    return execute("DO $$ BEGIN RAISE EXCEPTION '" + reason +
                                   "' USING ERRCODE='23514'; END $$", None, False, context)
                return execute(sql, params, many, context)

            with connection.execute_wrapper(lapse), self.assertRaises(circles.CircleAccessRefused) as denied:
                if reason == "U4J_REQUEST":
                    circles.request_place(**args)
                else:
                    answer(args, officer, "DECLINE")
            self.assertEqual(denied.exception.code, "CIRCLE_UNAVAILABLE", "Use the common refusal.")
            self.assertIsInstance(denied.exception.__cause__, IntegrityError, "Retain the storage cause.")
            self.assertEqual(denied.exception.__cause__.__cause__.diag.message_primary, reason,
                             "Translate the intended diagnostic.")
            if reason == "U4J_REQUEST":
                req = circles.request_place(**args)
        self.assertFalse(models.CircleAdmissionDecision.objects.filter(request=req).exists(),
                         "Leave the request unanswered.")


class AppointmentTests(TransactionTestCase):
    def setUp(self):
        from src.intevia.services.organism_application_authority import ProductionApplicationAuthorityProvider
        from src.intevia.services.organism_authority import S015Authority
        from src.intevia.services.organism_role_service import OrganismRoleService
        from src.intevia.services import organism_office_consent_service as consent

        auth = S015Authority(provider=ProductionApplicationAuthorityProvider())
        self.roles = OrganismRoleService(authority=auth, clock=support.database_now)
        self.writer = consent.OfficeAppointmentConsentService(authority=auth, clock=support.database_now)
        self.consent = consent

    def take_place(self, lo, actor, circle):
        person = add_member(lo)
        args = application(lo, circle, person)
        circles.request_place(**args)
        return answer(args, actor, "ACCEPT")

    def nominate(self, lo, actor, circle):
        place = self.take_place(lo, actor, circle)
        common = dict(credential=actor.credential, organism_uuid=lo.organism_id,
                      circle_uuid=circle.circle_uuid, assignment_uuid=uuid4())
        proposal = dict(common, participation_uuid=place.participation_uuid, request_uuid=uuid4())
        self.roles.nominate_circle_coordinator(**proposal)
        office = models.ContextualRoleAssignment.objects.get(assignment_uuid=common["assignment_uuid"])
        return office, proposal, dict(common, request_uuid=uuid4())

    def pending(self):
        lo, actor = ordinary_birth(offering_choice="FREE")
        circle = circles.form(**birth.opening(lo, actor))
        return self.nominate(lo, actor, circle)

    def respond(self, office, action="CONSENT"):
        at, key = support.database_now(), uuid4().hex
        command = self.consent.RecordOfficeConsentCommand(
            credential=office.membership.identity.credential, assignment_uuid=office.assignment_uuid,
            proposal_event_uuid=office.head_state_event.event_uuid, action=action,
            occurred_at=at, effective_at=at, request_reference="cw1:" + key, idempotency_key=key)
        return self.writer.record_office_consent(command)

    def pass_end(self, office):
        from datetime import timedelta
        from intevia.test_postgresql_backend import clock

        clock.advance_to(office.head_state_event.recorded_at + timedelta(hours=168, seconds=1))

    def refused(self, office, call):
        with self.assertRaises(circles.CircleAccessRefused, msg="The proposal must remain unconfirmed."):
            self.roles.appoint_circle_coordinator(**call)
        self.assertFalse(models.ContextualRoleAssignmentStateEvent.objects.filter(
            assignment=office, action="ASSIGN").exists(), "Do not add an appointment.")

    def holders(self, office):
        now = support.database_now()
        with connection.cursor() as cur:
            cur.execute("SELECT person FROM public.circle_holders(%s,%s,%s)", [office.circle_id, now, now])
            return {r[0] for r in cur.fetchall()}

    def test_window(self):
        """CW01: the last eligible instant is one microsecond before 168 elapsed hours."""
        with connection.cursor() as cur:
            cur.execute("""SELECT public.u4a_in_time(t, t+interval '168 hours'+delta*interval '1 microsecond')
                           FROM (VALUES (%s::timestamptz)) x(t)
                           CROSS JOIN generate_series(-1,1) delta ORDER BY delta""", [support.database_now()])
            self.assertEqual(cur.fetchall(), [(True,), (False,), (False,)], "Exclude equality and later.")

    def test_root_late_confirmation(self):
        """CW02: a timely agreement stands after seven days without a Board at the root."""
        from src.intevia.services import root_circles, root_genesis
        from tests import root_genesis_support as root

        lo = root_genesis.execute(root.command())
        founder = models.RootGenesis.objects.get(organism_uuid=lo.organism_id).founder
        root.prepare_root_beta(lo, founder)
        root_circles.birth_inventory(credential=founder.credential, organism_uuid=lo.organism_id,
                                     request_uuid=uuid4())
        nominations = []
        for kind in ("FINANCE", "OPERATIONS"):
            circle = models.Circle.objects.get(parent_organism=lo, kind=kind)
            office, _, call = self.nominate(lo, founder, circle)
            self.respond(office)
            nominations.append((office, call))
        self.pass_end(nominations[-1][0])
        for office, call in nominations:
            self.roles.appoint_circle_coordinator(**call)
            self.assertEqual(self.holders(office), {founder.pk, office.membership.identity_id},
                             "Seat the successor without displacing the founder.")

    def test_appointment_replay(self):
        """CW03: replaying the two non-root Coordinator acts adds no second office event."""
        office, proposal, call = self.pending()
        self.respond(office)
        event = self.roles.appoint_circle_coordinator(**call)
        self.assertEqual(self.roles.nominate_circle_coordinator(**proposal), office.assignment_uuid,
                         "Return the original nomination.")
        self.assertEqual(self.roles.appoint_circle_coordinator(**call), event, "Return the first appointment.")
        self.assertEqual(models.ContextualRoleAssignmentStateEvent.objects.filter(assignment=office).count(),
                         2, "There must be one proposal and one appointment.")
        self.assertIn(office.membership.identity_id, self.holders(office), "Read the new Coordinator.")

    def test_declined(self):
        """CW04: authority records and explains why consent cannot revive a declined nomination."""
        from src.intevia.services.organism_authority import S015AuthorityDenied

        office, _, call = self.pending()
        self.respond(office, "DECLINE")
        answers = models.OfficeAppointmentConsent.objects.filter(assignment=office)
        decline = answers.get(action="DECLINE")
        before = birth.facts()
        with self.assertRaises(S015AuthorityDenied, msg="Authority must refuse consent after decline.") as denied:
            self.respond(office)
        error = denied.exception
        code = "C_OFFICE_CONSENT_ABSENT_OR_WITHDRAWN"
        self.assertIsNotNone(error.authority_decision_reference, "Link the refusal to its recorded decision.")
        decision = models.AuthorityDecision.objects.get(decision_reference=error.authority_decision_reference)
        self.assertEqual((error.disclosed_refusal_code.value, decision.outcome, decision.refusal_code),
                         (code, "REFUSED", code), "Disclose the same reason that authority recorded.")
        self.assertEqual((decision.actor_id, decision.target["assignment_uuid"], decision.target["event_action"]),
                         (office.membership.identity_id, str(office.assignment_uuid), "CONSENT"),
                         "The refusal must belong to this nominee's attempted consent.")
        explanation = (
            "Giving consent to this office nomination was refused. The nomination's existing consent history "
            "does not permit that action. No consent, decline or withdrawal has been recorded by this request; "
            "your request and this refusal are on record. Open the nomination and check its consent history. "
            "For someone else's nomination, a first response can be consent or decline, and withdrawal requires "
            "prior consent. A self-nominee can withdraw without a separate consent."
        )
        self.assertEqual((error.support_class, error.support_message), ("A", explanation),
                         "Show the governed explanation for this answer history.")
        self.assertEqual(list(answers.values_list("pk", "action")), [(decline.pk, "DECLINE")],
                         "Keep the original decline as the only answer.")
        self.assertEqual(birth.facts(), before, "The refusal must add no Circle or office records.")
        self.refused(office, call)

    def test_withdrawn(self):
        """CW05: withdrawal after timely agreement still bars confirmation after day seven."""
        office, _, call = self.pending()
        self.respond(office)
        self.pass_end(office)
        self.respond(office, "WITHDRAW")
        self.refused(office, call)

    def test_late_assent(self):
        """CW06: a late first agreement cannot be recorded."""
        office, _, _ = self.pending()
        self.pass_end(office)
        with self.assertRaises(self.consent.S015OfficeConsentExpired, msg="The offer has expired.") as refusal:
            self.respond(office)
        self.assertIsNone(refusal.exception.__cause__, "Stop before the insert.")
        self.assertFalse(models.OfficeAppointmentConsent.objects.filter(assignment=office).exists(),
                         "No late consent row may remain.")

    def test_other_coordinator(self):
        """CW07: another current Coordinator cannot confirm the nominator's proposal."""
        lo, first = ordinary_birth(offering_choice="FREE")
        circle = circles.form(**birth.opening(lo, first))
        second, _, seat = self.nominate(lo, first, circle)
        self.respond(second)
        self.roles.appoint_circle_coordinator(**seat)
        other = second.membership.identity
        office, _, call = self.nominate(lo, first, circle)
        self.respond(office)
        self.assertIn(other.pk, self.holders(office), "The other person must hold this office too.")
        self.refused(office, dict(call, credential=other.credential))
        self.roles.appoint_circle_coordinator(**call)

    def test_substituted_consent(self):
        """CW08: a direct ASSIGN cannot substitute another agreement key."""
        from src.intevia.services.organism_role_service import _circle_mandate

        office, _, call = self.pending()
        self.respond(office)
        with self.assertRaises(IntegrityError, msg="The stored agreement must match.") as error:
            with circles.command_context("default", call["credential"], call["organism_uuid"]) as (lo, actor, at):
                source = _circle_mandate("default", lo, office.circle, f"APPOINT:{office.assignment_uuid}:NONE",
                                         actor, office.membership.identity, at, office.assignment_uuid)
                circles.write_event("default", office, actor, "ASSIGN", "ACTIVE", source,
                                    f"cw1:{uuid4()}:{office.head_state_event.event_uuid}", uuid4(), at)
                transaction.set_rollback(True)
        cause = error.exception.__cause__
        self.assertEqual((cause.sqlstate, cause.diag.message_primary), ("23514", "U4A_AGREEMENT"),
                         "Reach the agreement guard itself.")

    def test_board_limit(self):
        """CW09: an active Board closes the Coordinator route after the original window."""
        office, _, call = self.pending()
        self.respond(office)
        self.pass_end(office)
        conversion = import_module("core.migrations._clock_conversion")
        sig = "public.cq3_board(bigint,timestamptz,timestamptz)"
        original = birth.SpecialOpeningTests().body(sig)
        with transaction.atomic(), connection.cursor() as cur:
            start = office.head_state_event.recorded_at.isoformat()
            altered = (f" SELECT CASE WHEN $2>'{start}'::timestamptz THEN 1::bigint "
                       f"ELSE ({original.strip().rstrip(';')}) END")
            conversion.swap(cur, sig, original, altered)
            self.refused(office, call)
            transaction.set_rollback(True)
        self.roles.appoint_circle_coordinator(**call)

    test_board_limit.ISOLATION_FULL_CAPTURE = True

    def test_storage_expiry(self):
        """CW10: the consent guard itself rejects a recording beyond the deadline."""
        office, _, _ = self.pending()
        self.pass_end(office)
        hits = []

        def preflight_only(execute, sql, params, many, context):
            if str(sql).startswith("SELECT public.u4a_in_time("):
                hits.append(True)
                return execute("SELECT TRUE", None, False, context)
            return execute(sql, params, many, context)

        with connection.execute_wrapper(preflight_only):
            with self.assertRaises(self.consent.S015OfficeConsentExpired, msg="Translate storage expiry.") as error:
                self.respond(office)
        self.assertEqual(hits, [True], "Bypass only the service time check.")
        self.assertEqual((error.exception.support_class, error.exception.support_message),
                         ("A", "This nomination has expired."), "Use the same refusal after rollback.")
        self.assertFalse(models.OfficeAppointmentConsent.objects.filter(assignment=office).exists(),
                         "The storage refusal must leave no answer.")
        cause = error.exception.__cause__.__cause__
        self.assertEqual((cause.sqlstate, cause.diag.message_primary), ("23514", "U4A_EXPIRED"),
                         "A different storage error proves nothing.")

    def test_board_inside_window(self):
        """CW11: a new Board permits confirmation before the original deadline."""
        office, _, call = self.pending()
        self.respond(office)
        conversion = import_module("core.migrations._clock_conversion")
        sig = "public.cq3_board(bigint,timestamptz,timestamptz)"
        original = birth.SpecialOpeningTests().body(sig)
        start = office.head_state_event.recorded_at.isoformat()
        with transaction.atomic(), connection.cursor() as cur:
            altered = (f" SELECT CASE WHEN $2>'{start}'::timestamptz THEN 1::bigint "
                       f"ELSE ({original.strip().rstrip(';')}) END")
            conversion.swap(cur, sig, original, altered)
            cur.execute("SELECT public.cq3_board(%s, t, t) FROM public.intevia_clock_instant() t",
                        [office.membership.living_organism_id])
            self.assertEqual(cur.fetchone(), (1,), "The Board must now be present.")
            self.roles.appoint_circle_coordinator(**call)
            self.assertIn(office.membership.identity_id, self.holders(office), "Confirm inside the window.")
            transaction.set_rollback(True)

    test_board_inside_window.ISOLATION_FULL_CAPTURE = True

    def test_reverse_nomination(self):
        """CW12: a later nomination has its own first stop on reversal."""
        office, _, _ = self.pending()
        migration = import_module("core.migrations.0146_special_circle_opening")
        with transaction.atomic(), connection.schema_editor(atomic=False) as editor:
            with self.assertRaisesMessage(RuntimeError, "A later special nomination is recorded."):
                migration.prepare_reverse(None, editor)
        self.assertEqual(office.head_state_event.action, "PROPOSE", "Use a later proposal, before assent.")

    def test_exact_expiry(self):
        """CW13: equality at 168 hours is a governed refusal at the consent service."""
        office, _, _ = self.pending()
        hits = []

        def boundary(execute, sql, params, many, context):
            if str(sql).startswith("SELECT public.u4a_in_time("):
                hits.append(params[0])
                sql = sql.replace("public.intevia_clock_instant()", "%s::timestamptz + interval '168 hours'")
                params = [params[0], params[0]]
            return execute(sql, params, many, context)

        with connection.execute_wrapper(boundary):
            with self.assertRaises(self.consent.S015OfficeConsentExpired, msg="Exclude equality.") as error:
                self.respond(office)
        self.assertEqual(hits, [office.head_state_event.recorded_at], "Use the recorded start.")
        self.assertEqual((error.exception.support_class, error.exception.support_message),
                         ("A", "This nomination has expired."), "Explain the governed refusal.")
        self.assertFalse(models.OfficeAppointmentConsent.objects.filter(assignment=office).exists(),
                         "Do not record an answer at the end.")

    def test_no_fixed_term(self):
        """CW14: the confirming officer cannot choose an end date."""
        from datetime import timedelta

        office, _, call = self.pending()
        self.respond(office)
        self.refused(office, dict(call, effective_until_state="FIXED",
                                  effective_until=support.database_now() + timedelta(days=1)))
        self.roles.appoint_circle_coordinator(**call)

    def test_storage_term(self):
        """CW15: storage refuses a fixed term even after the service accepts an open appointment."""
        from datetime import timedelta
        from unittest.mock import patch

        office, _, call = self.pending()
        self.respond(office)
        write = circles.write_event

        def fixed(*args, **kwargs):
            if args[3] == "ASSIGN":
                kwargs["deadline"] = args[8] + timedelta(days=1)
            return write(*args, **kwargs)

        with patch.object(circles, "write_event", side_effect=fixed):
            with self.assertRaises(IntegrityError, msg="Reject a supplied end date.") as error:
                self.roles.appoint_circle_coordinator(**call)
        cause = error.exception.__cause__
        self.assertEqual((cause.sqlstate, cause.diag.message_primary), ("23514", "U4A_TERM"),
                         "The no-term rule must be the reason.")

    def test_one_office(self):
        """CW16: the same participant cannot be nominated again while seated."""
        office, proposal, call = self.pending()
        self.respond(office)
        self.roles.appoint_circle_coordinator(**call)
        before = birth.facts()
        with self.assertRaises(circles.CircleAccessRefused, msg="One seat is enough."):
            self.roles.nominate_circle_coordinator(**dict(proposal, assignment_uuid=uuid4(), request_uuid=uuid4()))
        self.assertEqual(birth.facts(), before, "Add no proposal for a sitting holder.")

    def test_consent_lock_order(self):
        """CW17: consent takes the registered lock before the owner row."""
        office, _, _ = self.pending()
        seen = []

        def trace(execute, sql, params, many, context):
            text = str(sql).lower()
            if "s015_lock_organisms(" in text:
                seen.append("registered")
            if 'from "core_livingorganism"' in text and "for update" in text:
                seen.append("row")
            return execute(sql, params, many, context)

        with connection.execute_wrapper(trace):
            self.respond(office)
        self.assertIn("row", seen, "Observe the owner row lock.")
        self.assertIn("registered", seen[:seen.index("row")], "Take the registered lock first.")

    def offer(self, lo, actor, place):
        return dict(credential=actor.credential, organism_uuid=lo.organism_id, circle_uuid=place.circle.circle_uuid,
                    participation_uuid=place.participation_uuid, assignment_uuid=uuid4(), request_uuid=uuid4())

    def leave_and_return(self, lo, first, office):
        successor, circle = office.membership.identity, office.circle
        old = models.CircleParticipation.objects.get(circle=circle, membership__identity=first)
        offices = models.ContextualRoleAssignment.objects.filter(membership=old.membership)
        others = offices.exclude(circle=circle).filter(state="ACTIVE").order_by("pk")
        saved = list(others.values_list("pk", "head_state_event_id"))
        self.assertTrue(saved, "Preserve at least one unrelated office.")
        previous = offices.filter(circle=circle)
        self.assertTrue(previous.filter(state="ACTIVE").exists(), "Start with a sitting first holder.")
        self.assertEqual(self.holders(office), {first.pk, successor.pk}, "Seat both before departure.")
        office.refresh_from_db()
        head = office.head_state_event_id
        key = uuid4()
        end = circles.leave(credential=first.credential, organism_uuid=lo.organism_id,
                            circle_uuid=circle.circle_uuid, participation_uuid=old.participation_uuid,
                            request_uuid=key, confirmed=True)
        self.assertEqual((end.participation_id, end.actor_id, end.composed_from_event_uuid),
                         (old.pk, first.pk, key), "The first holder leaves their own place.")
        self.assertEqual(self.holders(office), {successor.pk}, "The successor stays seated.")
        self.assertFalse(previous.exclude(state="ENDED", head_state_event__action="END",
                                          head_state_event__evidence_reference="circle-leave:" + str(key)).exists(),
                         "Link each former office end to this departure.")
        args = application(lo, circle, first)
        request = circles.request_place(**args)
        self.assertEqual(self.holders(office), {successor.pk}, "The request restores no office.")
        new = answer(args, successor, "ACCEPT")
        self.assertNotEqual(old.participation_uuid, new.participation_uuid, "Give the return a fresh place.")
        self.assertEqual((new.membership_id, new.decision.request_id, new.decision.route,
                          new.decision.deciding_identity_id, new.decision.enterer_identity_id),
                         (old.membership_id, request.pk, "APPLICATION_MODE", successor.pk, successor.pk),
                         "The successor must admit the same member by application.")
        old.membership.refresh_from_db()
        self.assertEqual(old.membership.state, "ACTIVE", "Keep organisation membership.")
        self.assertEqual(list(others.values_list("pk", "head_state_event_id")), saved, "Keep other offices intact.")
        office.refresh_from_db()
        self.assertEqual(office.head_state_event_id, head, "Never replace or interrupt the successor.")
        self.assertEqual(self.holders(office), {successor.pk}, "Only the successor can act.")
        self.assertFalse(previous.exclude(state="ENDED").exists(), "The old offices must stay ended.")
        now = support.database_now()
        with connection.cursor() as cur:
            cur.execute("""SELECT public.circle_place_at(%s,%s,%s,%s),
                                  EXISTS (SELECT FROM public.circle_episode(%s,%s,%s)),
                                  public.u4j_office(%s,%s,%s,%s),public.u4j_office(%s,%s,%s,%s)""",
                        [circle.pk, new.membership_id, now, now, circle.pk, now, now,
                         circle.pk, first.pk, now, now, circle.pk, successor.pk, now, now])
            self.assertEqual(cur.fetchone(), (True, False, None, office.assignment_uuid),
                             "Restore only the place. Keep the successor's office without a vacancy.")
        return new

    def handover(self, lo, first, circle):
        office, _, call = self.nominate(lo, first, circle)
        self.respond(office)
        self.roles.appoint_circle_coordinator(**call)
        self.leave_and_return(lo, first, office)
        successor = office.membership.identity
        target = self.take_place(lo, successor, circle)
        offer = self.offer(lo, first, target)
        before = birth.facts()
        with self.assertRaisesMessage(circles.CircleAccessRefused, circles._UNAVAILABLE):
            self.roles.nominate_circle_coordinator(**offer)
        self.assertEqual(birth.facts(), before, "The former office must not authorise a fresh nomination.")
        control = dict(offer, credential=successor.credential)
        self.assertEqual(self.roles.nominate_circle_coordinator(**control), offer["assignment_uuid"],
                         "Changing only the acting person must let the same nomination proceed.")

    def root_pair(self, kind):
        from src.intevia.services import root_circles, root_genesis
        from tests import root_genesis_support as root

        lo = root_genesis.execute(root.command())
        founder = models.RootGenesis.objects.get(organism_uuid=lo.organism_id).founder
        root.prepare_root_beta(lo, founder)
        receipt = root_circles.birth_inventory(credential=founder.credential, organism_uuid=lo.organism_id,
                                               request_uuid=uuid4())
        slot = {"FINANCE": 7, "OPERATIONS": 5}[kind]
        return lo, founder, models.Circle.objects.get(parent_organism=lo, kind=kind,
                                                       circle_uuid=receipt.circles[slot - 1]["circle_uuid"])

    def test_finance_handover(self):
        """EB01: INTEVIA Finance readmits the founder without returning their office."""
        self.handover(*self.root_pair("FINANCE"))

    def test_operations_handover(self):
        """EB02: INTEVIA Operations readmits the founder without returning their office."""
        self.handover(*self.root_pair("OPERATIONS"))

    def test_local_handover(self):
        """EB03: a non-root special Circle hands over without reviving the former office."""
        lo, first = ordinary_birth(offering_choice="FREE")
        self.handover(lo, first, circles.form(**birth.opening(lo, first)))

    def test_opening_purpose(self):
        """EB04: the admitted reader sees each special Circle's own recorded purpose."""
        from src.intevia.services.member_navigation import member_navigation

        from src.intevia.services import root_circles

        def read(owner, reader, circle):
            return member_navigation(credential=reader.credential, organism_uuid=owner.organism_id,
                                     circle_uuid=circle.circle_uuid, include_applications=True)

        def special(owner, reader, circle, purpose):
            page = read(owner, reader, circle)
            self.assertEqual(page["selected_circle"]["description"], {"source": "birth_purpose", "text": purpose},
                             "Keep the exact purpose, including its own colon.")
            self.assertNotIn("applications", page, "A special page must not offer the ordinary join panel.")

        lo, first = ordinary_birth(offering_choice="FREE")
        for kind in ("APPLICATION", "FINANCE", "OPERATIONS"):
            purpose = "Purpose: " + kind.title()
            circle = circles.form(**dict(birth.opening(lo, first, kind), purpose=purpose))
            special(lo, first, circle, purpose)

        root, founder, finance = self.root_pair("FINANCE")
        inventory = dict(root_circles.INVENTORY)
        special(root, founder, finance, inventory["INTEVIA Finance"])
        ordinary = models.CircleBirthDescription.objects.get(circle__parent_organism=root, name="INTEVIA Technology")
        generic = read(root, founder, ordinary.circle)["selected_circle"]
        self.assertEqual(generic["description"], {"source": "birth_purpose", "text": inventory["INTEVIA Technology"]},
                         "Keep the ordinary birth description.")

        owner, chair = ordinary_birth(board_seats=3)
        board = models.Circle.objects.get(parent_organism=owner, kind="GOVERNANCE")
        selected = read(owner, chair, board)["selected_circle"]
        self.assertEqual(selected["description"], {"source": "board_interface", "text": (
            f"The {selected['full_name']} is the organisation's Governance Circle. "
            "Here you can find its offices and the records you can read."
        )}, "Keep the Board introduction.")

    def test_office_replaced(self):
        """CW18: a new office for the same person cannot confirm their earlier proposal."""
        lo, first = ordinary_birth(offering_choice="FREE")
        circle = circles.form(**birth.opening(lo, first))
        successor, _, seat = self.nominate(lo, first, circle)
        self.respond(successor)
        self.roles.appoint_circle_coordinator(**seat)
        pending, _, confirm = self.nominate(lo, first, circle)
        self.respond(pending)
        new = self.leave_and_return(lo, first, successor)
        offer = self.offer(lo, successor.membership.identity, new)
        key = self.roles.nominate_circle_coordinator(**offer)
        fresh = models.ContextualRoleAssignment.objects.get(assignment_uuid=key)
        self.respond(fresh)
        self.roles.appoint_circle_coordinator(credential=offer["credential"], organism_uuid=lo.organism_id,
                                              circle_uuid=circle.circle_uuid, assignment_uuid=key, request_uuid=uuid4())
        self.assertIn(first.pk, self.holders(fresh), "The original person must hold a new office.")
        self.refused(pending, confirm)

    def test_replay_after_return(self):
        """CW19: a former officer cannot recover office receipts through a new ordinary place."""
        lo, first = ordinary_birth(offering_choice="FREE")
        circle = circles.form(**birth.opening(lo, first))
        office, proposal, call = self.nominate(lo, first, circle)
        self.respond(office)
        self.roles.appoint_circle_coordinator(**call)
        self.leave_and_return(lo, first, office)
        before = birth.facts()
        for method, args in ((self.roles.nominate_circle_coordinator, proposal),
                             (self.roles.appoint_circle_coordinator, call)):
            with self.assertRaises(circles.CircleAccessRefused, msg="Require current office even on replay."):
                method(**args)
        self.assertEqual(birth.facts(), before, "Replay cannot add an office event.")

    def test_owner_boundary(self):
        """EB05: holding office in another organisation cannot confer a nomination here."""
        lo, first = ordinary_birth(offering_choice="FREE")
        circle = circles.form(**birth.opening(lo, first))
        place = self.take_place(lo, first, circle)
        other, officer = ordinary_birth(offering_choice="FREE")
        circles.form(**birth.opening(other, officer))
        offer = self.offer(other, officer, place)
        before = birth.facts()
        steps = []

        def observe(execute, sql, params, many, context):
            if "public.u4a_issuer(" in str(sql):
                steps.append("issuer")
            return execute(sql, params, many, context)

        with connection.execute_wrapper(observe):
            with self.assertRaises(circles.CircleAccessRefused, msg="Require the named owner."):
                self.roles.nominate_circle_coordinator(**offer)
        self.assertEqual(steps, [], "Exclude a foreign place before reading its office.")
        self.assertEqual(birth.facts(), before, "Reject the foreign place before any write.")
        self.roles.nominate_circle_coordinator(**dict(offer, credential=first.credential, organism_uuid=lo.organism_id))

    def test_unqualified_issuer(self):
        """EB06: losing root qualification prevents a fresh Finance nomination."""
        lo, first, circle = self.root_pair("FINANCE")
        offer = self.offer(lo, first, self.take_place(lo, first, circle))
        sig = "public.r_circle_root_qualified(bigint,timestamptz,timestamptz)"
        original = birth.SpecialOpeningTests().body(sig)
        conversion = import_module("core.migrations._clock_conversion")
        with transaction.atomic(), connection.cursor() as cur:
            conversion.swap(cur, sig, original, " SELECT false")
            before = birth.facts()
            now = support.database_now()
            cur.execute("SELECT public.u4j_office(%s,%s,%s,%s)", [circle.pk, first.pk, now, now])
            self.assertIsNone(cur.fetchone()[0], "An unqualified root cannot supply an issuing office.")
            with self.assertRaises(circles.CircleAccessRefused, msg="Require a qualified root."):
                self.roles.nominate_circle_coordinator(**offer)
            self.assertEqual(birth.facts(), before, "Leave no proposal on an unqualified root.")
            transaction.set_rollback(True)
        self.roles.nominate_circle_coordinator(**offer)

    test_unqualified_issuer.ISOLATION_FULL_CAPTURE = True

    def test_confirmation_period(self):
        """CW20: a changed nominee period alone prevents confirmation without a write."""
        office, _, call = self.pending()
        self.respond(office)
        proposal = office.head_state_event
        signature = "public.c1b_period_at(bigint,timestamptz,timestamptz)"
        original = birth.SpecialOpeningTests().body(signature)
        conversion = import_module("core.migrations._clock_conversion")
        replacement = uuid4()
        changed = (f" SELECT CASE WHEN $1={office.membership_id} AND "
                   f"$3>'{proposal.recorded_at.isoformat()}'::timestamptz THEN '{replacement}'::uuid "
                   f"ELSE ({original.strip().rstrip(';')}) END")
        before = birth.facts(), models.OfficeAppointmentConsent.objects.count()
        with transaction.atomic(), connection.cursor() as cur:
            conversion.swap(cur, signature, original, changed)
            now = support.database_now()
            cur.execute("""SELECT public.c1b_period_at(%s,%s,%s), public.c1b_period_at(%s,%s,%s),
                                  public.circle_office_place(%s,%s,%s,%s,%s)""",
                        [office.membership_id, proposal.effective_at, proposal.recorded_at,
                         office.membership_id, now, now, office.circle_id, office.membership_id,
                         proposal.evidence_reference, now, now])
            prior, current, place = cur.fetchone()
            self.assertIsNotNone(prior, "Start with a real period.")
            self.assertNotEqual(prior, replacement, "Supply a different period.")
            self.assertEqual((current, place), (replacement, True), "Keep the nominated place live.")
            self.refused(office, call)
            self.assertEqual((birth.facts(), models.OfficeAppointmentConsent.objects.count()), before,
                             "Check for writes before rolling the substitution back.")
            transaction.set_rollback(True)
        self.roles.appoint_circle_coordinator(**call)
        self.assertIn(office.membership.identity_id, self.holders(office), "Restore only the period and confirm.")

    test_confirmation_period.ISOLATION_FULL_CAPTURE = True

    def test_competing_assignments(self):
        """CW21: storage rejects a second agreed proposal once the first seats that person."""
        from src.intevia.services.organism_role_service import _circle_mandate

        first, proposal, call = self.pending()
        other = dict(proposal, request_uuid=uuid4(), assignment_uuid=uuid4())
        key = self.roles.nominate_circle_coordinator(**other)
        second = models.ContextualRoleAssignment.objects.get(assignment_uuid=key)
        self.respond(first)
        self.respond(second)
        consent = models.OfficeAppointmentConsent.objects.get(assignment=second, action="CONSENT")
        reference = f"cw1:{consent.consent_uuid}:{second.head_state_event.event_uuid}"
        context = ("default", call["credential"], call["organism_uuid"])
        with circles.command_context(*context) as (lo, actor, at):
            source = _circle_mandate("default", lo, second.circle, f"APPOINT:{key}:NONE",
                                     actor, second.membership.identity, at, key)
        self.roles.appoint_circle_coordinator(**call)
        self.assertIn(first.membership.identity_id, self.holders(first), "Seat the first proposal.")
        before = birth.facts()
        with self.assertRaises(IntegrityError, msg="The second appointment must fail at storage.") as error:
            with circles.command_context(*context) as (_, actor, at):
                circles.write_event("default", second, actor, "ASSIGN", "ACTIVE", source,
                                    reference, uuid4(), at)
                transaction.set_rollback(True)
        cause = error.exception.__cause__
        self.assertEqual((cause.sqlstate, cause.diag.message_primary), ("23514", "U4A_OFFICE"),
                         "Reach the competing-office guard.")
        self.assertEqual(birth.facts(), before, "Keep the second chain unchanged.")
        second.refresh_from_db()
        self.assertEqual(second.head_state_event.action, "PROPOSE", "Leave the second proposal unseated.")

    def test_coordinator_keys(self):
        """CW22: both office commands quietly reject non-UUID keys before any term or row check."""
        lo, first = ordinary_birth(offering_choice="FREE")
        circle = circles.form(**birth.opening(lo, first))
        proposal = self.offer(lo, first, self.take_place(lo, first, circle))
        call = dict(proposal, request_uuid=uuid4())
        del call["participation_uuid"]
        for method, inputs in ((self.roles.nominate_circle_coordinator, proposal),
                               (self.roles.appoint_circle_coordinator, call)):
            for name, value in inputs.items():
                if name == "credential":
                    continue
                for bad in ("malformed", 17, None, str(value)):
                    with self.subTest(command=method.__name__, field=name, value=bad):
                        args = dict(inputs, **{name: bad})
                        if inputs is call:
                            args["effective_until_state"] = "FIXED"
                        with self.assertNumQueries(0):
                            with self.assertRaisesMessage(circles.CircleAccessRefused, circles._UNAVAILABLE):
                                method(**args)
        key = self.roles.nominate_circle_coordinator(**proposal)
        self.assertEqual(key, call["assignment_uuid"], "Accept the genuine UUID objects.")
        self.respond(models.ContextualRoleAssignment.objects.get(assignment_uuid=key))
        self.assertEqual(self.roles.appoint_circle_coordinator(**call), call["request_uuid"],
                         "The same canonical keys must allow the appointment.")

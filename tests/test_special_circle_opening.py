"""Prove the authority, first place, first office and activation of an organisation's voting-off special opening."""

from hashlib import sha256
from importlib import import_module
from unittest.mock import patch
from uuid import uuid4

from django.db import IntegrityError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase

from core import models
from src.intevia.services import circle_commands as circles, cq, root_circles
from src.intevia.services.circle_participation import CircleAccessRefused
from tests import s015_0021_support as support
from tests import test_circle_operations as operations
from tests.test_circle_short_labels import request
from tests.test_law_acts import add_member, ordinary_birth


MIGRATION = "0146_special_circle_opening"


def opening(lo, actor, kind="FINANCE"):
    return dict(credential=actor.credential, organism_uuid=lo.organism_id, circle_uuid=uuid4(),
                request_uuid=uuid4(), kind=kind, purpose="Keep the accounts in order.")


def facts():
    return tuple(table.objects.count() for table in (
        models.Circle, models.CircleStateEvent, models.CircleJoinRequest,
        models.CircleAdmissionDecision, models.CircleParticipation,
        models.ContextualRoleAssignment, models.ContextualRoleAssignmentStateEvent,
        models.OrganismRoleDefinition,
    ))


def eligible(circle, member, cut):
    with connection.cursor() as cur:
        cur.execute("SELECT public.circle_eligible(%s,%s,%s,%s)",
                    [circle.pk, member.pk, cut, cut])
        return cur.fetchone()[0]


class SpecialOpeningTests(TransactionTestCase):
    def denied_insert(self, args, table, field, replacement, reason):
        hits = []

        def substitute(execute, sql, params, many, context):
            if str(sql).startswith('INSERT INTO "core_' + table + '"'):
                columns = str(sql).split("(", 1)[1].split(")", 1)[0].replace('"', "").split(",")
                index = [name.strip() for name in columns].index(field)
                values = list(params)
                hits.append(values[index])
                values[index] = replacement
                params = tuple(values)
            return execute(sql, params, many, context)

        before = facts()
        with connection.execute_wrapper(substitute), self.assertRaises(
            IntegrityError, msg="The database accepted a substituted first-place record."
        ) as failure:
            circles.form(**args)
        self.assertEqual(len(hits), 1, "The intended insert must be reached once.")
        cause = failure.exception.__cause__
        self.assertEqual((cause.sqlstate, cause.diag.message_primary), ("23514", reason),
                         "Only the named guard proves this refusal.")
        self.assertEqual(facts(), before, "A refused place must roll back the whole opening.")

    def test_chain(self):
        """D01: Free opening binds each special kind to its own consenting Coordinator's one place."""
        lo, actor = ordinary_birth(offering_choice="FREE")
        member = models.OrganismMembership.objects.get(living_organism=lo, identity=actor)
        for kind in ("APPLICATION", "FINANCE", "OPERATIONS"):
            with self.subTest(kind=kind):
                args = opening(lo, actor, kind)
                circle = circles.form(**args)
                event = models.CircleStateEvent.objects.get(circle=circle, sequence=1)
                place = models.CircleParticipation.objects.select_related("decision__request").get(circle=circle)
                decision, asked = place.decision, place.decision.request
                self.assertEqual((asked.circle_id, asked.membership_id, asked.join_message, asked.initiated_by),
                                 (circle.pk, member.pk, None, "APPLICANT"), "Keep personal take-up separate from joining.")
                self.assertEqual((event.event_uuid, asked.request_uuid, decision.decision_uuid, place.participation_uuid),
                                 (args["request_uuid"],) * 4, "Read the same source key backwards from the place.")
                self.assertEqual((decision.route, decision.constitutional_route, decision.deciding_identity_id,
                                  decision.enterer_identity_id, decision.self_decision, decision.outcome),
                                 ("SPECIAL_TAKE_UP", "ORG_COORD_NO_VOTE", actor.pk, actor.pk, True, "ACCEPT"),
                                 "Identify the actual decision and the person entering it.")
                self.assertNotEqual(event.authority_decision_reference, decision.authority_decision_reference,
                                    "An admission must not reuse a formation reference.")
                self.assertEqual((event.evidence_reference, place.membership_id),
                                 ("circle-purpose:" + args["purpose"], member.pk), "Do not substitute purpose or member.")
                cut = support.database_now()
                with connection.cursor() as cur:
                    cur.execute("SELECT public.circle_place_at(%s,%s,%s,%s)", [circle.pk, member.pk, cut, cut])
                    self.assertTrue(cur.fetchone()[0], "The real place reader must find the first member.")
                    cur.execute("SELECT public.circle_effective_state(%s,%s,%s)", [circle.pk, cut, cut])
                    self.assertEqual(cur.fetchone(), ("ACTIVE",), "Each special kind must become active.")

    def test_replay(self):
        """D02: an exact repeat returns the first receipt without another place."""
        lo, actor = ordinary_birth(offering_choice="FREE")
        args = opening(lo, actor)
        first = circles.form(**args)
        before = facts()
        again = circles.form(**args)
        self.assertEqual((again.pk, facts()), (first.pk, before), "A retry must not spend the authority again.")

    def test_substitution(self):
        """D03: the same request cannot substitute another purpose."""
        lo, actor = ordinary_birth(offering_choice="FREE")
        args = opening(lo, actor)
        circles.form(**args)
        before = facts()
        with self.assertRaises(CircleAccessRefused, msg="A changed purpose needs a fresh decision.") as changed:
            circles.form(**(args | {"purpose": "A different purpose."}))
        self.assertEqual(getattr(changed.exception, "code", None), "CIRCLE_UNAVAILABLE",
                         "Special refusals must not expose an ordinary birth code.")
        self.assertEqual(facts(), before, "A changed request must leave the original records intact.")

    def test_owner(self):
        """D04: an office in another organisation cannot authorise this opening."""
        lo, _ = ordinary_birth(offering_choice="FREE")
        _, other = ordinary_birth(offering_choice="FREE")
        before = facts()
        args = opening(lo, other)
        with self.assertRaises(CircleAccessRefused, msg="The office must belong to this organisation."):
            circles.form(**args)
        with self.assertRaises(CircleAccessRefused, msg="The source must independently reject a foreign office."):
            circles._special_source("default", lo, other, args["circle_uuid"], args["kind"],
                                    args["request_uuid"], args["purpose"], support.database_now())
        self.assertEqual(facts(), before, "A foreign office must leave no opening.")

    def test_setting(self):
        """D05: voting on prevents a new lone decision even where no Board is active."""
        lo, actor = ordinary_birth()
        cq.change_settings(credential=actor.credential, organism_uuid=lo.organism_id,
                           request_uuid=uuid4(), predecessor=None, changes={"enabled": True})
        before = facts()
        with self.assertRaises(CircleAccessRefused, msg="Only the voted route can decide here."):
            circles.form(**opening(lo, actor))
        self.assertEqual(facts(), before, "An unavailable route must not reserve a Circle.")

    def test_history(self):
        """D06: changing the voting setting cannot erase a lawful opening from eligibility."""
        lo, actor = ordinary_birth()
        circle = circles.form(**opening(lo, actor))
        member = models.OrganismMembership.objects.get(living_organism=lo, identity=actor)
        cq.change_settings(credential=actor.credential, organism_uuid=lo.organism_id,
                           request_uuid=uuid4(), predecessor=None, changes={"enabled": True})
        self.assertTrue(eligible(circle, member, support.database_now()),
                        "Read the opening with its recorded authority, even after voting changes.")
        self.assertEqual(self.holders(circle, support.database_now()), [(member.membership_uuid, actor.pk)],
                         "Voting cannot undo an already seated Coordinator.")

    def test_request(self):
        """D07: storage rejects a first request with another seat."""
        lo, actor = ordinary_birth(offering_choice="FREE")
        self.denied_insert(opening(lo, actor), "circlejoinrequest", "seat_id", str(uuid4()), "U4D_REQUEST")

    def test_admission(self):
        """D08: storage rejects an admission that replaces the deciding basis."""
        lo, actor = ordinary_birth(offering_choice="FREE")
        self.denied_insert(opening(lo, actor), "circleadmissiondecision", "settings_basis",
                           "u4d1:" + str(uuid4()), "U4D_DECISION")

    def test_place(self):
        """D09: storage rejects a first place on a different key."""
        lo, actor = ordinary_birth(offering_choice="FREE")
        self.denied_insert(opening(lo, actor), "circleparticipation", "participation_uuid", uuid4(), "U4D_PLACE")

    def test_orphan(self):
        """D10: commit refuses an opening that has no first place."""
        lo, actor = ordinary_birth(offering_choice="FREE")
        args = opening(lo, actor)
        before = facts()
        with patch.object(circles, "_special_place", return_value=None) as withheld:
            with self.assertRaises(IntegrityError, msg="A bare opening must fail at commit.") as failure:
                circles.form(**args)
        withheld.assert_called_once()
        self.assertEqual(failure.exception.__cause__.diag.message_primary, "U4D_FIRST_PLACE_REQUIRED",
                         "The missing reverse link must be the cause.")
        self.assertEqual(facts(), before, "Do not leave a dormant anchor behind.")
        self.assertEqual(circles.form(**args).circle_uuid, args["circle_uuid"], "A clean retry must work.")

    def test_capacity(self):
        """D11: the database refuses the tenth Free Circle even if the service count is skipped."""
        lo, actor = ordinary_birth(offering_choice="FREE")
        for number in range(9):
            circles.form(**request(lo, actor, f"Team-{number}", f"Working team {number}"))
        before = facts()
        with patch.object(circles, "check_creation_allowance", return_value=None):
            with self.assertRaises(IntegrityError, msg="The storage allowance must still hold.") as failure:
                circles.form(**opening(lo, actor))
        self.assertEqual(failure.exception.__cause__.diag.message_primary, "U4D_CIRCLE_CAPACITY",
                         "Only the storage capacity check proves the boundary.")
        self.assertEqual(facts(), before, "The tenth Circle must leave no place behind.")

    def test_fixed_label(self):
        """D12: an ordinary short label blocks the special label at storage under the same owner."""
        lo, actor = ordinary_birth(offering_choice="FREE")
        circles.form(**request(lo, actor, "Finance", "Accounts group"))
        before = facts()
        with patch.object(circles.labels, "check_fixed", return_value=None):
            with self.assertRaises(CircleAccessRefused, msg="The fixed label cannot be spent twice.") as failure:
                circles.form(**opening(lo, actor))
        self.assertEqual(str(failure.exception), circles.FIXED_CLASH, "Report the fixed label clash.")
        self.assertEqual(facts(), before, "A fixed label collision must leave no second anchor.")

    def test_reverse(self):
        """D13: a recorded take-up prevents downgrade before an older guard can replace it."""
        lo, actor = ordinary_birth(offering_choice="FREE")
        circle = circles.form(**opening(lo, actor))
        migration = import_module("core.migrations." + MIGRATION)
        with transaction.atomic(), connection.schema_editor(atomic=False) as editor:
            with self.assertRaisesMessage(RuntimeError, "A special take-up is recorded."):
                migration.prepare_reverse(None, editor)
        self.assertTrue(models.CircleParticipation.objects.filter(circle=circle).exists(),
                        "Refusing downgrade must preserve the actual place.")

    def test_legacy(self):
        """D14: a previously proved instrument opening remains eligible after the upgrade."""
        fixture = operations.CircleOperationsTests()
        fixture.setUp()
        head = support.current_applied_core_head(connection)
        support.migrate_to_target_with_restore(self, ("core", "0145_circle_join_message"))
        target, key, purpose = uuid4(), uuid4(), "Preserve the original accounts."
        act = "FORM:FINANCE:" + sha256(purpose.encode()).hexdigest()
        fixture.fx._custom_entitlement()
        opener = fixture.fx._member().identity
        fixture.grant(target, act, actor=opener, beneficiary=opener)
        with circles.command_context("default", opener.credential, fixture.lo.organism_id) as (lo, actor, at):
            with connection.cursor() as cur:
                cur.execute("SELECT public.circle_lo_office(%s,%s,%s,%s)", [lo.pk, actor.pk, at, at])
                self.assertIsNone(cur.fetchone()[0], "The earlier instrument holder must have no office.")
            _, source = circles.evidence("default", lo, target, act, actor, actor, at)
            circles.check_creation_allowance("default", lo, at)
            circles.labels.check_fixed("default", lo, "FINANCE")
            circle = models.Circle.objects.create(
                circle_uuid=target, parent_organism=lo, kind="FINANCE", state="DORMANT",
                current_state_effective_at=at, state_known_at=at, founding_reference=source,
                state_source_event_set_fingerprint=circles._empty_anchor_fingerprint(
                    database_alias="default", anchor_token="core_circle", anchor_uuid=target),
            )
            circles.write_event("default", circle, actor, "CREATE_DORMANT", "DORMANT", source,
                                "circle-purpose:" + purpose, key, at)
        member = fixture.fx.founder_member
        self.assertTrue(eligible(circle, member, support.database_now()), "First prove the historical control.")
        MigrationExecutor(connection).migrate(head)
        self.assertTrue(eligible(circle, member, support.database_now()), "Do not rewrite or lose a legacy formation.")
        before = facts()
        receipt = circles.form(credential=opener.credential, organism_uuid=lo.organism_id, circle_uuid=target,
                               kind="FINANCE", purpose=purpose, request_uuid=key)
        self.assertEqual((receipt.pk, facts()), (circle.pk, before), "Read the old receipt without re-opening.")
        self.assertFalse(models.CircleAdmissionDecision.objects.filter(request__circle=circle).exists(),
                         "An upgrade cannot manufacture an admission.")

    test_legacy.ISOLATION_FULL_CAPTURE = True

    def test_padded_purpose(self):
        """D15: storage rejects non-canonical purpose even when its digest matches."""
        lo, actor = ordinary_birth(offering_choice="FREE")
        args = opening(lo, actor)
        args["purpose"] = " " + args["purpose"]
        before = facts()
        with patch.object(circles, "_canonical_key", side_effect=lambda value, *rest: value):
            with self.assertRaises(IntegrityError, msg="A padded purpose must fail at storage.") as failure:
                circles.form(**args)
        self.assertEqual(failure.exception.__cause__.diag.message_primary, "U4D_OPENING_SHAPE",
                         "The purpose test must reach the opening guard.")
        self.assertEqual(facts(), before, "Refuse the whole opening, including the place.")

    def test_one_kind(self):
        """D16: a second decision cannot reserve the same special kind under a fresh key."""
        lo, actor = ordinary_birth(offering_choice="FREE")
        circles.form(**opening(lo, actor))
        before = facts()
        with self.assertRaisesMessage(CircleAccessRefused, "already has the designated Circle"):
            circles.form(**opening(lo, actor))
        self.assertEqual(facts(), before, "Keep the one existing opening and its place.")

    def test_authority_at_commit(self):
        """D17: the deferred check refuses an opening if voting starts before commit."""
        lo, actor = ordinary_birth()
        before = facts()
        with self.assertRaises(IntegrityError, msg="Recheck the source when the write completes.") as failure:
            with transaction.atomic():
                circles.form(**opening(lo, actor))
                cq.change_settings(credential=actor.credential, organism_uuid=lo.organism_id,
                                   request_uuid=uuid4(), predecessor=None, changes={"enabled": True})
                with connection.cursor() as cur:
                    cut = support.database_now()
                    cur.execute("SELECT public.cq_settings_values_at(%s,%s,%s)->'enabled'='true'::jsonb",
                                [lo.pk, cut, cut])
                    self.assertIs(cur.fetchone()[0], True, "Voting must be on before the deferred check.")
        self.assertEqual(failure.exception.__cause__.diag.message_primary, "U4D_OPENING_AUTHORITY",
                         "The second authority cut must be the reason for rollback.")
        self.assertEqual(facts(), before, "The lost authority must leave no partial opening.")

    def test_hidden_key(self):
        """D18: an ordinary member cannot distinguish a used opening key from a fresh one."""
        lo, actor = ordinary_birth(offering_choice="FREE")
        member = add_member(lo)
        args = opening(lo, actor)
        circles.form(**args)
        before, replies, probes = facts(), [], []

        def observe(execute, sql, params, many, context):
            if 'FROM "core_circlestateevent"' in str(sql) and '"event_uuid" =' in str(sql):
                probes.append("global lookup")
            return execute(sql, params, many, context)

        with connection.execute_wrapper(observe):
            for key in (args["request_uuid"], uuid4()):
                with self.assertRaises(CircleAccessRefused, msg="Only the opener may read the receipt.") as refusal:
                    circles.form(**(args | {"credential": member.credential, "request_uuid": key}))
                error = refusal.exception
                replies.append((type(error), getattr(error, "code", None), str(error)))
        self.assertEqual(replies[0], replies[1], "The existence of the key must remain private.")
        self.assertEqual(replies[0][1], "CIRCLE_UNAVAILABLE", "Use the common Circle refusal code.")
        self.assertFalse(probes, "No global opening lookup may precede office authority.")
        self.assertEqual(facts(), before, "No record may change.")

    def test_two_cuts(self):
        """D19: the later sibling in one Free transaction does not occupy the earlier cut."""
        lo, actor = ordinary_birth(offering_choice="FREE")
        with transaction.atomic():
            first = circles.form(**opening(lo, actor, "FINANCE"))
            second = circles.form(**opening(lo, actor, "OPERATIONS"))
            times = [models.CircleStateEvent.objects.get(circle=c, sequence=1).effective_at
                     for c in (first, second)]
            self.assertLess(times[0], times[1], "The two actual opening cuts must be distinct.")
        self.assertEqual(models.CircleParticipation.objects.filter(circle__in=(first, second)).count(), 2,
                         "Both places must commit without creating a false capacity shortage.")

    def test_plain_member(self):
        """D20: active membership without an organisation office cannot supply a first decision."""
        lo, actor = ordinary_birth(offering_choice="FREE")
        person = add_member(lo)
        args = opening(lo, person)
        before = facts()
        with self.assertRaises(CircleAccessRefused, msg="A member has no opening authority.") as refusal:
            circles.form(**args)
        self.assertEqual(getattr(refusal.exception, "code", None), "CIRCLE_UNAVAILABLE",
                         "The refusal must come from the special authority check.")
        with self.assertRaises(CircleAccessRefused, msg="The reader must also require a qualified office."):
            circles._special_source("default", lo, person, args["circle_uuid"], args["kind"],
                                    args["request_uuid"], args["purpose"], support.database_now())
        self.assertEqual(facts(), before, "Membership alone must create nothing.")


    def holders(self, circle, cut):
        with connection.cursor() as cur:
            cur.execute("SELECT member, person FROM public.circle_holders(%s,%s,%s)", [circle.pk, cut, cut])
            return cur.fetchall()

    def root_owner(self):
        from src.intevia.services import root_genesis
        from tests import root_genesis_support as root

        lo = root_genesis.execute(root.command())
        actor = models.RootGenesis.objects.get(organism_uuid=lo.organism_id).founder
        root.prepare_root_beta(lo, actor)
        return lo, actor

    def test_self_seated(self):
        """E01: the named opener takes the first office on their own agreement without a fixture finding."""
        lo, actor = ordinary_birth(offering_choice="FREE")
        args = opening(lo, actor)
        circle = circles.form(**args)
        seat = models.ContextualRoleAssignment.objects.get(circle=circle, assignment_uuid=args["request_uuid"])
        place = models.CircleParticipation.objects.get(circle=circle)
        self.assertEqual(seat.membership_id, place.membership_id, "The office must belong to the actual first member.")
        with connection.cursor() as cur:
            cur.execute("""SELECT n.actor_id, n.evidence_reference, s.actor_state, s.enterer_identity_id,
                                  s.effective_until_state, s.effective_until,
                                  n.authority_decision_reference<>s.authority_decision_reference,
                                  public.circle_office_consent(n.assignment_id,s.effective_at,s.recorded_at)=n.event_uuid
                             FROM public.core_contextualroleassignmentstateevent n
                             JOIN public.core_contextualroleassignmentstateevent s ON s.predecessor_id=n.id
                            WHERE n.assignment_id=%s AND s.assignment_id=n.assignment_id
                              AND n.action='PROPOSE' AND s.action='ASSIGN'""", [seat.pk])
            self.assertEqual(cur.fetchall(), [(actor.pk, "place:" + str(place.participation_uuid),
                             "LIVING_ORGANISM", actor.pk, "NONE", None, True, True)],
                             "Prove personal agreement, the organisation's decision and the actual term.")
        scope = circles.case_scope(lo, seat.assignment_uuid, "COUNT_OFFICE", actor, actor)
        self.assertFalse(models.GovernedDetermination.objects.filter(scope_fingerprint=scope.fingerprint()).exists(),
                         "This seat must work without a manufactured positive finding.")
        self.assertEqual(self.holders(circle, support.database_now()), [(place.membership.membership_uuid, actor.pk)],
                         "The live holder reader must return the named person exactly once.")

    def test_qualified_root(self):
        """E02: qualified Genesis supplies distinct first offices for Finance and Operations."""
        lo, actor = self.root_owner()
        member = models.OrganismMembership.objects.get(living_organism=lo, identity=actor)
        batch = root_circles.birth_inventory(credential=actor.credential, organism_uuid=lo.organism_id,
                                              request_uuid=uuid4())
        owned = [models.Circle.objects.get(parent_organism=lo, kind=kind,
                                            circle_uuid=batch.circles[slot - 1]["circle_uuid"])
                 for slot, kind in ((5, "OPERATIONS"), (7, "FINANCE"))]
        cut = support.database_now()
        for circle in owned:
            self.assertEqual(self.holders(circle, cut), [(member.membership_uuid, actor.pk)],
                             "The qualified founder must hold each first office.")
            self.assertTrue(models.CircleStateEvent.objects.filter(
                circle=circle, sequence=2, action="ACTIVATE", resulting_state="ACTIVE").exists(),
                "Each qualified root component must reach activation.")
        self.assertEqual(models.ContextualRoleAssignment.objects.filter(circle__in=owned).count(), 2,
                         "One special appointment cannot be shared between the two Circles.")

    def test_no_root_application(self):
        """E03: even the qualified root founder cannot open an Application Circle."""
        lo, actor = self.root_owner()
        before = facts()
        args = opening(lo, actor, "APPLICATION")
        with transaction.atomic(), self.assertRaises(CircleAccessRefused, msg="The source itself must refuse."):
            circles._special_source("default", lo, actor, args["circle_uuid"], "APPLICATION",
                                    args["request_uuid"], args["purpose"], support.database_now())
        with self.assertRaises(CircleAccessRefused, msg="Application is outside the root set.") as refusal:
            circles.form(**opening(lo, actor, "APPLICATION"))
        self.assertEqual(getattr(refusal.exception, "code", None), "CIRCLE_UNAVAILABLE",
                         "Refuse the root kind at the source before attempting a seat.")
        self.assertEqual(facts(), before, "No part of an Application opening may remain.")

    def test_root_cut(self):
        """E04: the assignment guard itself still requires root qualification at seating."""
        lo, actor = self.root_owner()
        before = facts()
        clock = import_module("core.migrations._clock_conversion")
        sig = "public.r_circle_root_qualified(bigint,timestamptz,timestamptz)"
        with connection.cursor() as cur:
            cur.execute("SELECT prosrc FROM pg_proc WHERE oid=%s::regprocedure", [sig])
            body, = cur.fetchone()
        append = circles.write_event
        hits = []

        def lose_root(*args, **kwargs):
            if args[3] == "ASSIGN" and args[1].circle.kind == "OPERATIONS":
                with connection.cursor() as cur:
                    clock.swap(cur, sig, body, " SELECT false")
                    hits.append(args[3])
            return append(*args, **kwargs)

        with self.assertRaises(IntegrityError, msg="Unqualified root seating must be stopped.") as failure:
            with patch.object(circles, "write_event", side_effect=lose_root):
                root_circles.birth_inventory(credential=actor.credential, organism_uuid=lo.organism_id,
                                             request_uuid=uuid4())
                self.fail("The unqualified root was seated.")
        self.assertEqual(hits, ["ASSIGN"], "Withdraw qualification only at the real ASSIGN boundary.")
        self.assertEqual(failure.exception.__cause__.diag.message_primary, "CIRCLE_ROOT_APPOINTMENT_SOURCE_REQUIRED",
                         "A later place or commit refusal cannot prove this guard.")
        with connection.cursor() as cur:
            cur.execute("SELECT prosrc FROM pg_proc WHERE oid=%s::regprocedure", [sig])
            self.assertEqual(cur.fetchone(), (body,), "The qualification reader must roll back with the opening.")
        self.assertEqual(facts(), before, "The root must have no partial opening.")

        self.assertFalse(models.RootCircleBatch.objects.filter(living_organism=lo).exists(),
                         "No receipt can survive a failed root appointment.")

    test_root_cut.ISOLATION_FULL_CAPTURE = True

    def finding(self, scope, contested):
        from src.intevia.services import scoped_determinations
        from tests import root_genesis_support as root

        instrument = root.external_instrument(scope)
        row = instrument.record(result="QUALIFIED" if contested else "REFUSED")
        if contested:
            scoped_determinations.invalidate(
                alias="default", scope=scope, finding_id=row.determination_uuid,
                mandate_id=instrument.grant.determination_uuid,
                credential=models.Identity.objects.get(pk=instrument.verifier).credential,
                verifier_basis=instrument.basis.basis_uuid, evidence="fixture:disputed-review",
            )

    def denied_standing(self, contested):
        lo, actor = ordinary_birth(offering_choice="FREE")
        args = opening(lo, actor)
        key = args["request_uuid"]
        self.finding(circles.case_scope(lo, key, "COUNT_OFFICE", actor, actor), contested)
        cut = support.database_now()
        with connection.cursor() as cur:
            cur.execute("SELECT public.c2_office_standing(%s,%s,%s,%s,%s,%s)",
                        [lo.organism_id, key, actor.pk, lo.founding_authority_basis.basis_uuid, cut, cut])
            self.assertEqual(cur.fetchone(), ("UNKNOWN" if contested else "REFUSED",),
                             "The finding must affect this precise assignment.")
        before = facts()
        with self.assertRaises(CircleAccessRefused, msg="An adverse or disputed seat must refuse.") as refusal:
            circles.form(**args)
        self.assertEqual(getattr(refusal.exception, "code", None), "CIRCLE_UNAVAILABLE",
                         "Keep the refusal safe and specific to this route.")
        cause = refusal.exception.__cause__
        self.assertIsInstance(cause, IntegrityError, "A service-only refusal does not prove the database guard.")
        self.assertEqual(cause.__cause__.diag.message_primary, "U4E_FIRST_STANDING",
                         "The appointment guard must reject this standing.")
        self.assertEqual(facts(), before, "Roll back the place and all earlier effects.")

    def test_adverse_seat(self):
        """E05: an adverse office finding bars the initial assignment."""
        self.denied_standing(False)

    def test_disputed_seat(self):
        """E06: a contested positive finding cannot count as clear standing."""
        self.denied_standing(True)

    def test_no_seat(self):
        """E07: an opening and a place without a seated officer cannot commit."""
        lo, actor = ordinary_birth(offering_choice="FREE")
        before = facts()
        with patch.object(circles, "_take_first_special_office", return_value=None) as absent:
            with self.assertRaises(IntegrityError, msg="The opening must require its own first office.") as failure:
                circles.form(**opening(lo, actor))
        absent.assert_called_once()
        self.assertEqual(failure.exception.__cause__.diag.message_primary, "U4E_FIRST_OFFICE_REQUIRED",
                         "The missing reverse link must stop this opening.")
        self.assertEqual(facts(), before, "A place cannot stand in for an office.")

    def test_route(self):
        """E08: an ordinary decision cannot consume the first take-up request."""
        lo, actor = ordinary_birth(offering_choice="FREE")
        self.denied_insert(opening(lo, actor), "circleadmissiondecision", "route", "ORDINARY", "U4J_INSTRUMENT")

    def changed_seat(self, term):
        from datetime import timedelta

        lo, actor = ordinary_birth(offering_choice="FREE")
        before = facts()
        append = circles.write_event
        hits = []

        def change(*args, **kwargs):
            if args[3] == "ASSIGN":
                hits.append(args[3])
                if term:
                    kwargs["deadline"] = args[8] + timedelta(days=1)
                else:
                    altered = list(args)
                    altered[5] = args[1].head_state_event.authority_decision_reference
                    args = tuple(altered)
            return append(*args, **kwargs)

        with patch.object(circles, "write_event", side_effect=change):
            with self.assertRaises(IntegrityError, msg="The submitted decision does not authorise this seat.") as failure:
                circles.form(**opening(lo, actor))
        self.assertEqual(hits, ["ASSIGN"], "Reach the live appointment once.")
        self.assertEqual(failure.exception.__cause__.diag.message_primary, "U4E_FIRST_AGREEMENT",
                         "Only the exact first assignment guard proves this refusal.")
        self.assertEqual(facts(), before, "No altered appointment may survive.")

    def test_changed_term(self):
        """E09: the first appointment cannot substitute a fixed end for the agreed term."""
        self.changed_seat(True)

    def test_wrong_decision(self):
        """E10: clear standing alone cannot turn a nomination into an appointment decision."""
        self.changed_seat(False)

    def test_later_refusal(self):
        """E11: a later refusal removes current standing without rewriting the earlier receipt."""
        lo, actor = ordinary_birth(offering_choice="FREE")
        args = opening(lo, actor)
        circle = circles.form(**args)
        earlier = support.database_now()
        old = self.holders(circle, earlier)
        self.assertEqual(len(old), 1, "Start with one proved holder.")
        self.finding(circles.case_scope(lo, args["request_uuid"], "COUNT_OFFICE", actor, actor), False)
        self.assertEqual(self.holders(circle, support.database_now()), [], "The refused officer must no longer count.")
        self.assertEqual(self.holders(circle, earlier), old, "A later finding cannot rewrite the earlier cut.")
        before = facts()
        self.assertEqual((circles.form(**args).pk, facts()), (circle.pk, before),
                         "The receipt still identifies the original, lawful decision.")

    def test_disputed_appointment(self):
        """E12: contested authority for this appointment bars opening before any place is written."""
        lo, actor = ordinary_birth(offering_choice="FREE")
        args = opening(lo, actor)
        act = "APPOINT:" + str(args["request_uuid"]) + ":NONE"
        self.finding(circles.case_scope(lo, args["circle_uuid"], act, actor, actor), True)
        before = facts()
        with self.assertRaises(CircleAccessRefused, msg="An invalidated appointment cannot be used.") as refusal:
            circles.form(**args)
        self.assertIsNone(refusal.exception.__context__, "Refuse at the authority read, before storage.")
        self.assertEqual(getattr(refusal.exception, "code", None), "CIRCLE_UNAVAILABLE",
                         "Do not disclose the contested finding.")
        self.assertEqual(facts(), before, "No opening may survive a contested appointment.")

    def body(self, signature):
        with connection.cursor() as cur:
            cur.execute("SELECT prosrc FROM pg_proc WHERE oid=%s::regprocedure", [signature])
            return cur.fetchone()[0]

    def guard_error(self, failure, reason):
        error = failure.exception.__cause__
        self.assertEqual((error.sqlstate, error.diag.message_primary), ("23514", reason),
                         "The intended guard must speak before any later protection.")

    def test_inactive_definition(self):
        """E13: the first-office proof independently refuses an inactive definition."""
        lo, actor = ordinary_birth(offering_choice="FREE")
        clock = import_module("core.migrations._clock_conversion")
        sig = "public.circle_coordinator_event()"
        original = self.body(sig)
        join = "JOIN public.core_organismroledefinition r ON r.id=a.role_definition_id"
        self.assertEqual(original.count(join), 1, "Change only the first-office lookup.")
        altered = original.replace(join, join.replace("public.core_organismroledefinition", "pg_temp.u4_inactive"))
        before = facts()
        append, hits = circles.write_event, []

        def inactive(*args, **kwargs):
            if args[3] == "PROPOSE":
                # The catalogue is immutable. Leave the earlier context lookup intact.
                with connection.cursor() as cur:
                    cur.execute("""CREATE TEMP VIEW u4_inactive AS
                        SELECT id,living_organism_id,definition_version,scope,code,kind,
                               participation_required,false AS active FROM public.core_organismroledefinition""")
                    clock.swap(cur, sig, original, altered)
                hits.append(args[3])
            return append(*args, **kwargs)

        with self.assertRaises(IntegrityError, msg="An inactive definition must not seat anyone.") as failure:
            with transaction.atomic(), patch.object(circles, "write_event", side_effect=inactive):
                circles.form(**opening(lo, actor))
                self.fail("The inactive definition was accepted.")
        self.assertEqual(hits, ["PROPOSE"], "Reach the real nomination once.")
        self.guard_error(failure, "U4E_FIRST_SOURCE")
        self.assertEqual(self.body(sig), original, "Restore the original reader on rollback.")
        self.assertEqual(facts(), before, "Leave no office or partial opening.")

    test_inactive_definition.ISOLATION_FULL_CAPTURE = True

    def test_nomination_source(self):
        """E14: the formation decision cannot serve as the first nomination."""
        lo, actor = ordinary_birth(offering_choice="FREE")
        before, append = facts(), circles.write_event

        def formation(*args, **kwargs):
            if args[3] == "PROPOSE":
                event = models.CircleStateEvent.objects.get(circle_id=args[1].circle_id, sequence=1)
                args = (*args[:5], event.authority_decision_reference, *args[6:])
            return append(*args, **kwargs)

        with patch.object(circles, "write_event", side_effect=formation), self.assertRaises(
            IntegrityError, msg="A nomination must have its own decision."
        ) as failure:
            circles.form(**opening(lo, actor))
        self.guard_error(failure, "U4E_FIRST_NOMINATION")
        self.assertEqual(facts(), before, "The mistaken nomination must leave no opening.")

    def proposal_probe(self, actor_change):
        lo, actor = ordinary_birth(offering_choice="FREE")
        other = add_member(lo)
        circle = circles.form(**opening(lo, actor))
        office = models.ContextualRoleAssignment.objects.get(circle=circle)
        before = facts()
        # Replay the real row through the installed trigger alone. A live chain
        # would refuse a duplicate key before testing either substituted field.
        with transaction.atomic(), connection.cursor() as cur:
            cur.execute("""CREATE TEMP TABLE u4_probe ON COMMIT DROP AS
                SELECT * FROM public.core_contextualroleassignmentstateevent WHERE assignment_id=%s
                AND action='PROPOSE'""", [office.pk])
            cur.execute("SELECT actor_id,effective_until_state FROM u4_probe")
            self.assertEqual(cur.fetchall(), [(actor.pk, "NOT_ESTABLISHED")], "Start from one real proposal.")
            cur.execute("""CREATE TRIGGER u4_probe_guard AFTER INSERT ON u4_probe
                           FOR EACH ROW EXECUTE FUNCTION public.circle_coordinator_event()""")
            cur.execute("INSERT INTO u4_probe SELECT * FROM u4_probe")
            self.assertEqual(cur.rowcount, 1, "First accept the unaltered row.")
            if actor_change:
                cur.execute("UPDATE u4_probe SET actor_id=%s", [other.pk])
            else:
                cur.execute("UPDATE u4_probe SET effective_until_state='NONE'")
            with self.assertRaises(IntegrityError, msg="Refuse the changed proposal immediately.") as failure:
                with transaction.atomic():
                    cur.execute("INSERT INTO u4_probe SELECT * FROM u4_probe LIMIT 1")
            self.guard_error(failure, "U4E_FIRST_NOMINATION")
        self.assertEqual(facts(), before, "The probe cannot append to the actual chain.")

    def test_proposer(self):
        """E15: PROPOSE itself refuses a different personal actor."""
        self.proposal_probe(True)

    def test_proposal_term(self):
        """E16: PROPOSE refuses a settled term before the assignment exists on that edge."""
        self.proposal_probe(False)

    def test_parent_handover(self):
        """E17: ending the opening authority does not end the separate Circle office."""
        fixture = operations.CircleOperationsTests()
        fixture.setUp()
        fx = fixture.fx
        fx._custom_entitlement()
        args = opening(fixture.lo, fixture.actor)
        circle = circles.form(**args)
        parent = models.ContextualRoleAssignment.objects.get(
            membership=fx.founder_member, circle__isnull=True, role_definition__code="COORDINATOR")
        fx._appoint(parent.role_definition, fx._member())
        fx.roles.transition_assignment(fx._transition_command(parent, "END", fx.actor))
        cut = support.database_now()
        with connection.cursor() as cur:
            cur.execute("SELECT public.circle_lo_office(%s,%s,%s,%s)", [fixture.lo.pk, fx.actor.pk, cut, cut])
            self.assertIsNone(cur.fetchone()[0], "The founder must have lost the parent office.")
        self.assertEqual(self.holders(circle, cut), [(fx.founder_member.membership_uuid, fx.actor.pk)],
                         "Keep the separate Circle appointment after the handover.")
        before = facts()
        with self.assertRaises(CircleAccessRefused, msg="The former officer cannot look up the key.") as refusal:
            circles.form(**args)
        self.assertEqual(getattr(refusal.exception, "code", None), "CIRCLE_UNAVAILABLE",
                         "Keep the plain refusal for an unauthorised repeat.")
        self.assertEqual(facts(), before, "The refused repeat must not write.")


    def test_activation(self):
        """F01: only the exact first place and appointment back the organisation's activation."""
        lo, actor = ordinary_birth(offering_choice="FREE")
        args = opening(lo, actor)
        circle = circles.form(**args)
        key = args["request_uuid"]
        cut = support.database_now()
        with connection.cursor() as cur:
            cur.execute("""SELECT e.event_uuid, a.assignment_uuid, p.participation_uuid,
                     l.event_uuid=substr(public.c2_target('u4f1:activate:'||e.event_uuid),1,32)::uuid,
                     l.action,l.prior_state,l.resulting_state,l.actor_state,l.actor_id,l.enterer_identity_id,
                     l.request_reference='circle:'||l.event_uuid AND l.idempotency_key=l.request_reference,
                     l.evidence_reference='u4f1|'||e.event_uuid||'|'||split_part(d.settings_basis,':',3)
                                          ||'|'||n.event_uuid||'|'||s.event_uuid,
                     l.authority_decision_reference=public.circle_office_decision(
                       split_part(d.settings_basis,':',3)::uuid,c.circle_uuid,'ACTIVATE:'||
                       jsonb_build_array('u4f1',e.authority_decision_reference,d.authority_decision_reference,
                         s.authority_decision_reference,l.evidence_reference,l.event_uuid)::text,
                       s.enterer_identity_id,s.enterer_identity_id),
                     public.circle_effective_state(c.id,%s,%s)
                FROM public.core_circle c JOIN public.core_circlestateevent e ON e.circle_id=c.id AND e.sequence=1
                JOIN public.core_circlestateevent l ON l.predecessor_id=e.id AND l.circle_id=c.id AND l.sequence=2
                JOIN public.core_circleparticipation p ON p.circle_id=c.id
                JOIN public.core_circleadmissiondecision d ON p.decision_id=d.id
                JOIN public.core_contextualroleassignment a ON a.circle_id=c.id AND a.membership_id=p.membership_id
                JOIN public.core_contextualroleassignmentstateevent n ON n.assignment_id=a.id AND n.action='PROPOSE'
                JOIN public.core_contextualroleassignmentstateevent s
                  ON s.assignment_id=a.id AND s.predecessor_id=n.id AND s.action='ASSIGN'
                WHERE c.id=%s AND s.recorded_at<=l.recorded_at""", [cut, cut, circle.pk])
            self.assertEqual(cur.fetchall(), [(key, key, key, True, "ACTIVATE", "DORMANT", "ACTIVE",
                             "LIVING_ORGANISM", None, actor.pk, True, True, True, "ACTIVE")],
                             "Follow one institutional successor back to this place and seating.")
        self.assertEqual(models.CircleStateEvent.objects.filter(circle=circle).count(), 2,
                         "The complete opening needs exactly two Circle events.")

    def test_activation_receipt(self):
        """F02: the original activation key reads the receipt and a fresh key cannot activate again."""
        lo, actor = ordinary_birth(offering_choice="FREE")
        circle = circles.form(**opening(lo, actor))
        key = models.CircleStateEvent.objects.get(circle=circle, action="ACTIVATE").event_uuid
        args = dict(credential=actor.credential, organism_uuid=lo.organism_id, circle_uuid=circle.circle_uuid)
        before = facts()
        self.assertEqual(circles.activate(**args, request_uuid=key), key, "Read the actual activation receipt.")
        with self.assertRaises(CircleAccessRefused, msg="A fresh key cannot buy another activation.") as refusal:
            circles.activate(**args, request_uuid=uuid4())
        self.assertEqual(getattr(refusal.exception, "code", None), "CIRCLE_UNAVAILABLE",
                         "Do not disclose the receipt for another key.")
        self.assertEqual(facts(), before, "Neither request may append any record.")

    def test_activation_required(self):
        """F03: omitting activation rolls the chain back and leaves the original request reusable."""
        lo, actor = ordinary_birth(offering_choice="FREE")
        args = opening(lo, actor)
        before = facts()
        with patch.object(circles, "_activate_special", return_value=None) as missing:
            with self.assertRaises(IntegrityError, msg="Refuse the incomplete chain at commit.") as failure:
                circles.form(**args)
        missing.assert_called_once()
        self.guard_error(failure, "U4F_ACTIVATION_REQUIRED")
        self.assertEqual(facts(), before, "Undo the whole opening including the first office.")
        circle = circles.form(**args)
        self.assertEqual(models.CircleStateEvent.objects.get(circle=circle, sequence=2).action, "ACTIVATE",
                         "Reusing the original request after rollback must complete the opening.")

    def direct_activation(self, defect):
        if defect == "enterer":
            lo, actor, other = self.second_coordinator()
        else:
            lo, actor = ordinary_birth(offering_choice="FREE")
        before, append, hits = facts(), circles.write_event, []

        def direct(*args, **kwargs):
            if args[3] != "ACTIVATE":
                return append(*args, **kwargs)
            _, circle, person, _, _, decision, ref, key, at = args
            hits.append(circle.pk)
            if defect == "enterer":
                person = other
            if defect == "seat":
                ref = ref[:-36] + str(uuid4())
            if defect == "decision":
                decision = models.CircleStateEvent.objects.get(circle=circle, sequence=1).authority_decision_reference
            if defect == "key":
                key = uuid4()
            request_key = "circle:" + str(key)
            with connection.cursor() as cur:
                support.append_event(cur, "core_circlestateevent", circle.pk, 2, "ACTIVATE", "DORMANT", "ACTIVE",
                    person.pk, lo.founding_authority_basis_id, uuid4().hex, pred_id=circle.head_event_id,
                    eff=at, occ=at, rec=at, event_uuid=key, overrides={
                        "actor_state": "LIVING_ORGANISM", "actor_id": None, "actor_access_epoch": None,
                        "authority_decision_reference": decision, "evidence_reference": ref,
                        "request_reference": request_key,
                        "idempotency_key": "circle:" + str(uuid4()) if defect == "retry" else request_key,
                    })
            return key

        with patch.object(circles, "write_event", side_effect=direct), self.assertRaises(
            IntegrityError, msg="The database must refuse the substituted activation."
        ) as failure:
            circles.form(**opening(lo, actor))
        self.assertEqual(len(hits), 1, "Reach the direct activation once.")
        self.guard_error(failure, "U4F_ACTIVATION_EDGE" if defect in {"retry", "enterer"} else "U4F_ACTIVATION_SOURCE")
        self.assertEqual(facts(), before, "Leave no place, office or opening after the direct write fails.")

    def test_activation_seating(self):
        """F04: a direct activation cannot cite a different seating event."""
        self.direct_activation("seat")

    def test_activation_decision(self):
        """F05: a direct activation cannot reuse the formation decision."""
        self.direct_activation("decision")

    def test_active_board(self):
        """F06: an active Board blocks lone authority even if the setting reads off."""
        from tests import test_board_discussion_opening as boards

        lo, scope, people, board = boards.seated()
        boards.activate(scope, board)
        clock = import_module("core.migrations._clock_conversion")
        sig = "public.cq_settings_values_at(bigint,timestamptz,timestamptz)"
        original = self.body(sig)
        before = facts()
        with transaction.atomic(), connection.cursor() as cur:
            # Isolate the Board veto. Never alter the recorded voting facts.
            clock.swap(cur, sig, original, """ BEGIN RETURN '{"enabled":false}'::jsonb; END;""")
            cut = support.database_now()
            cur.execute("""SELECT public.cq3_board(%s,%s,%s),
                                  public.cq_settings_values_at(%s,%s,%s)->>'enabled',
                                  public.circle_lo_office(%s,%s,%s,%s) IS NOT NULL""",
                        [lo.pk, cut, cut, lo.pk, cut, cut, lo.pk, people[0].pk, cut, cut])
            self.assertEqual(cur.fetchone(), (board.pk, "false", True), "Isolate an active Board with voting off.")
            with self.assertRaises(CircleAccessRefused, msg="A Board bars a lone decision.") as refusal:
                circles.form(**opening(lo, people[0]))
            self.assertEqual(getattr(refusal.exception, "code", None), "CIRCLE_UNAVAILABLE",
                             "The Board must bar the decision without disclosing details.")
            self.assertEqual(facts(), before, "The refusal must not write even before restoring the reader.")
            transaction.set_rollback(True)
        self.assertEqual(self.body(sig), original, "Restore the ordinary setting reader.")

    test_active_board.ISOLATION_FULL_CAPTURE = True

    def test_voting_at_activation(self):
        """F07: starting voting after the activation cut bars the actual insert at execution."""
        lo, actor = ordinary_birth()
        before, append, hits = facts(), circles.write_event, []

        def change(*args, **kwargs):
            if args[3] == "ACTIVATE":
                cq.change_settings(credential=actor.credential, organism_uuid=lo.organism_id,
                                   request_uuid=uuid4(), predecessor=None, changes={"enabled": True})
                cut, now = args[8], support.database_now()
                with connection.cursor() as cur:
                    cur.execute("""SELECT public.cq_settings_values_at(%s,%s,%s)->>'enabled',
                                          public.cq_settings_values_at(%s,%s,%s)->>'enabled'""",
                                [lo.pk, cut, now, lo.pk, now, now])
                    hits.append(cur.fetchone())
            return append(*args, **kwargs)

        with patch.object(circles, "write_event", side_effect=change), self.assertRaises(
            CircleAccessRefused, msg="Voting started before the activation was recorded."
        ) as failure:
            circles.form(**opening(lo, actor))
        self.assertEqual(hits, [("false", "true")], "The two authority cuts must differ.")
        self.lost_authority(failure, "U4F_ACTIVATION_AUTHORITY")
        self.assertEqual(facts(), before, "The intervening decision must leave no partial opening.")


    def test_special_vacancy(self):
        """F08: a vacant special office does not put a populated Circle to sleep after 720 hours."""
        from datetime import timedelta

        fixture = operations.CircleOperationsTests()
        fixture.setUp()
        fixture.fx._custom_entitlement()
        args = opening(fixture.lo, fixture.actor)
        circle = circles.form(**args)
        member = fixture.fx._member()
        application = fixture.request(circle, member)
        second = circles.admit(**fixture.args, circle_uuid=circle.circle_uuid, request_uuid=application.request_uuid)
        self.assertEqual((second.decision.route, second.decision.request_id, second.membership_id),
                         ("APPLICATION_MODE", application.pk, member.pk), "Use the member's own application.")
        ending = circles.leave(**fixture.args, circle_uuid=circle.circle_uuid,
                               participation_uuid=args["request_uuid"], request_uuid=uuid4(), confirmed=True)
        known = support.database_now()
        future = ending.effective_at + timedelta(hours=721)
        self.assertEqual(self.holders(circle, known), [], "A vacant office must have no current holder.")
        with connection.cursor() as cur:
            cur.execute("""SELECT public.circle_place_at(%s,%s,%s,%s),
                                  EXISTS (SELECT FROM public.circle_episode(%s,%s,%s)),
                                  public.circle_effective_state(%s,%s,%s)""",
                        [circle.pk, member.pk, future, known, circle.pk, future, known, circle.pk, future, known])
            self.assertEqual(cur.fetchone(), (True, False, "ACTIVE"),
                             "The remaining participant keeps an active Circle without a vacancy timer.")

    def test_activation_expiry(self):
        """F09: the activation guard loses authority exactly when the first officer's standing expires."""
        from datetime import timedelta
        from tests import root_genesis_support as root

        lo, actor = ordinary_birth(offering_choice="FREE")
        args = opening(lo, actor)
        scope = circles.case_scope(lo, args["request_uuid"], "COUNT_OFFICE", actor, actor)
        instrument = root.external_instrument(scope)
        instrument.record()
        append, checks = circles.write_event, []

        def boundary(*values, **kwargs):
            if values[3] == "ACTIVATE":
                _, circle, person, _, _, decision, ref, key, at = values
                with connection.cursor() as cur:
                    for instant in (instrument.end - timedelta(microseconds=1), instrument.end):
                        cur.execute("""SELECT public.c2_office_standing(%s,%s,%s,%s,%s,%s),
                                       public.circle_activation_problem(%s,%s,%s,%s,%s,%s,%s,%s)""",
                                    [lo.organism_id, args["request_uuid"], person.pk,
                                     lo.founding_authority_basis.basis_uuid, instant, instant,
                                     circle.pk, person.pk, key, decision, ref, at, at, instant])
                        checks.append(cur.fetchone())
            return append(*values, **kwargs)

        with patch.object(circles, "write_event", side_effect=boundary):
            circles.form(**args)
        self.assertEqual(checks, [("QUALIFIED", None), ("UNKNOWN", "U4F_ACTIVATION_AUTHORITY")],
                         "The same evidence must fail at the exclusive end, without changing the clock.")

    def test_activation_key(self):
        """F10: a direct writer cannot choose a fresh event key for the same opening."""
        self.direct_activation("key")

    def test_activation_retry_key(self):
        """F11: the activation retry key must identify the same institutional event."""
        self.direct_activation("retry")

    def second_coordinator(self):
        fixture = operations.CircleOperationsTests()
        fixture.setUp()
        fx = fixture.fx
        fx._custom_entitlement()
        parent = models.ContextualRoleAssignment.objects.get(
            membership=fx.founder_member, circle__isnull=True, role_definition__code="COORDINATOR")
        other = fx._member()
        fx._appoint(parent.role_definition, other)
        cut = support.database_now()
        with connection.cursor() as cur:
            for person in (fx.actor, other.identity):
                cur.execute("SELECT public.circle_lo_office(%s,%s,%s,%s)", [fixture.lo.pk, person.pk, cut, cut])
                self.assertIsNotNone(cur.fetchone()[0], "Both people must hold the organisation office.")
        return fixture.lo, fx.actor, other.identity

    def quiet_activation(self, lo, person, target, key):
        with self.assertRaises(CircleAccessRefused, msg="This caller must not read the receipt.") as refusal:
            circles.activate(credential=person.credential, organism_uuid=lo.organism_id,
                             circle_uuid=target, request_uuid=key)
        self.assertEqual((getattr(refusal.exception, "code", None), str(refusal.exception)),
                         ("CIRCLE_UNAVAILABLE", circles._UNAVAILABLE),
                         "Neither message nor code may identify the target.")

    def lost_authority(self, refusal, reason):
        self.assertEqual((getattr(refusal.exception, "code", None), str(refusal.exception)),
                         ("CIRCLE_UNAVAILABLE", circles._UNAVAILABLE), "Give the plain refusal.")
        cause = refusal.exception.__cause__
        self.assertIsInstance(cause, IntegrityError, "Reach the database check before translating it.")
        self.assertEqual((cause.__cause__.sqlstate, cause.__cause__.diag.message_primary),
                         ("23514", reason), "Keep the precise original cause.")

    def test_adverse_activation(self):
        """F12: a refusal against activation alone prevents the entire special opening."""
        lo, actor = ordinary_birth(offering_choice="FREE")
        args = opening(lo, actor)
        with connection.cursor() as cur:
            cur.execute("SELECT substr(public.c2_target('u4f1:activate:'||%s::text),1,32)::uuid",
                        [args["request_uuid"]])
            key, = cur.fetchone()
        act = f"ACTIVATE:{args['request_uuid']}:{key}"
        self.finding(circles.case_scope(lo, args["circle_uuid"], act, actor, actor), False)
        before = facts()
        with self.assertRaises(CircleAccessRefused, msg="Respect this activation refusal.") as refusal:
            circles.form(**args)
        self.assertEqual(getattr(refusal.exception, "code", None), "CIRCLE_UNAVAILABLE",
                         "Do not disclose the finding.")
        self.assertIsNone(refusal.exception.__cause__, "The source reader must refuse before writing.")
        self.assertEqual(facts(), before, "No partial opening may remain.")

    def test_other_enterer(self):
        """F13: a second authorised officer cannot enter the opener's institutional activation."""
        self.direct_activation("enterer")

    def test_no_office_receipt(self):
        """F14: a member without office gets one refusal before any Circle lookup."""
        lo, actor = ordinary_birth(offering_choice="FREE")
        person = add_member(lo)
        special = circles.form(**opening(lo, actor))
        generic = circles.form(**request(lo, actor))
        key = models.CircleStateEvent.objects.get(circle=special, action="ACTIVATE").event_uuid
        before = facts()
        with patch.object(circles, "target_circle", wraps=circles.target_circle) as lookup:
            for target in (special.circle_uuid, generic.circle_uuid, uuid4()):
                self.quiet_activation(lo, person, target, key)
        lookup.assert_not_called()
        self.assertEqual(facts(), before, "No target probe may write.")

    def test_other_officer_receipt(self):
        """F15: a different Organisation Coordinator cannot read the opener's activation key."""
        lo, actor, other = self.second_coordinator()
        circle = circles.form(**opening(lo, actor))
        key = models.CircleStateEvent.objects.get(circle=circle, action="ACTIVATE").event_uuid
        before = facts()
        self.quiet_activation(lo, other, circle.circle_uuid, key)
        self.assertEqual(facts(), before, "A different officer has no right to replay this act.")

    def test_malformed_activation(self):
        """F16: a malformed request key gives the same safe refusal as an unknown one."""
        lo, actor = ordinary_birth(offering_choice="FREE")
        circle = circles.form(**opening(lo, actor))
        before = facts()
        for key in (None, "bad-key", uuid4()):
            self.quiet_activation(lo, actor, circle.circle_uuid, key)
        self.assertEqual(facts(), before, "An invalid key must leave the receipt untouched.")

    def test_board_at_activation(self):
        """F17: a Board becoming active after signing vetoes the activation at execution."""
        from tests import test_board_discussion_opening as boards

        lo, scope, people, board = boards.seated()
        clock = import_module("core.migrations._clock_conversion")
        sig = "public.cq_settings_values_at(bigint,timestamptz,timestamptz)"
        original = self.body(sig)
        off = """ BEGIN RETURN '{"enabled":false}'::jsonb; END;"""
        before, append, observations = facts(), circles.write_event, []

        def intervene(*args, **kwargs):
            if args[3] == "ACTIVATE" and args[1].kind == "FINANCE":
                with connection.cursor() as cur:
                    # Use the actual voting setting for the Board's own lawful activation.
                    clock.swap(cur, sig, off, original)
                    boards.activate(scope, board)
                    clock.swap(cur, sig, original, off)
                    earlier, now = args[8], support.database_now()
                    cur.execute("""SELECT public.cq3_board(%s,%s,%s),public.cq3_board(%s,%s,%s),
                                          public.cq_settings_values_at(%s,%s,%s)->>'enabled'""",
                                [lo.pk, earlier, now, lo.pk, now, now, lo.pk, now, now])
                    observations.append(cur.fetchone())
            return append(*args, **kwargs)

        with self.assertRaises(CircleAccessRefused, msg="An intervening Board must veto the act.") as refusal:
            with transaction.atomic(), connection.cursor() as cur:
                clock.swap(cur, sig, original, off)
                with patch.object(circles, "write_event", side_effect=intervene):
                    circles.form(**opening(lo, people[0]))
                    self.fail("The new Board did not block activation at the insert.")
        self.assertEqual(observations, [(None, board.pk, "false")], "Isolate the change of Board.")
        self.lost_authority(refusal, "U4F_ACTIVATION_AUTHORITY")
        self.assertEqual(self.body(sig), original, "Restore the real setting reader.")
        self.assertEqual(facts(), before, "The whole test transaction must roll back.")

    test_board_at_activation.ISOLATION_FULL_CAPTURE = True

    def test_last_leaves(self):
        """F18: when the last participant leaves, a special Circle stays active and empty."""
        lo, actor = ordinary_birth(offering_choice="FREE")
        args = opening(lo, actor)
        circle = circles.form(**args)
        circles.leave(credential=actor.credential, organism_uuid=lo.organism_id, circle_uuid=circle.circle_uuid,
                      participation_uuid=args["request_uuid"], request_uuid=uuid4(), confirmed=True)
        cut = support.database_now()
        with connection.cursor() as cur:
            cur.execute("""SELECT public.circle_effective_state(%s,%s,%s),
                                 EXISTS (SELECT FROM public.core_circleparticipation p WHERE p.circle_id=%s
                                         AND public.circle_place_at(%s,p.membership_id,%s,%s)),
                                 EXISTS (SELECT FROM public.circle_holders(%s,%s,%s)),
                                 EXISTS (SELECT FROM public.circle_episode(%s,%s,%s))""",
                        [circle.pk, cut, cut, circle.pk, circle.pk, cut, cut,
                         circle.pk, cut, cut, circle.pk, cut, cut])
            self.assertEqual(cur.fetchone(), ("ACTIVE", False, False, False),
                             "Leave the special Circle active without people, officers or a timer.")

    def commit_loss(self, office):
        lo, actor = ordinary_birth()
        args = opening(lo, actor)
        before, activate, hits = facts(), circles._activate_special, []

        def after(*values):
            activate(*values)
            hits.append(values[1].pk)
            if office:
                self.finding(circles.case_scope(lo, args["request_uuid"], "COUNT_OFFICE", actor, actor), False)
            else:
                cq.change_settings(credential=actor.credential, organism_uuid=lo.organism_id,
                                   request_uuid=uuid4(), predecessor=None, changes={"enabled": True})

        with patch.object(circles, "_activate_special", side_effect=after), self.assertRaises(
            CircleAccessRefused, msg="Authority lost at commit must have a quiet refusal."
        ) as refusal:
            circles.form(**args)
        self.assertEqual(len(hits), 1, "Change authority only after the activation.")
        self.lost_authority(refusal, "U4F_OFFICE_LAPSED" if office else "U4D_OPENING_AUTHORITY")
        self.assertEqual(facts(), before, "Commit-time refusal must roll back the opening.")

    def test_commit_voting(self):
        """F19: the command translates loss of voting-off authority at its own commit."""
        self.commit_loss(False)

    def test_commit_office(self):
        """F20: loss of a previously valid seat at commit is a quiet, chained refusal."""
        self.commit_loss(True)


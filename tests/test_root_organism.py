"""R-01 to R-07: governed GENESIS, Circles, publication boundary and root continuity.

Seven proposed product labels cumulatively. R-04 covers the declaration and publication refusals. No standing grant, disabled guardian,
pre-existing root scaffold or independent-qualification claim is used to found
this root. The one late invalid envelope is an input refusal, not a new recurring
mutation control. PostgreSQL execution belongs to the VC.
"""
from dataclasses import replace
from hashlib import sha256
from unittest.mock import patch
from uuid import uuid4, uuid5

from django.db import DatabaseError, IntegrityError, connection, transaction
from django.test import TransactionTestCase

from core import models, root_genesis_contract as contract
from src.intevia.services import root_genesis as genesis
from src.intevia.services import root_circles, circle_commands as circles
from src.intevia.services import organism_role_definition_service as definitions
from src.intevia.services import organism_role_service as roles
from tests import root_genesis_support as support
from tests import s015_0021_support as fixtures
from tests.test_c1_rejoin import _attempt
from tests.test_sr_office_guards import _add_member, _anchor, _propose


class RootOrganismTests(TransactionTestCase):
    def guards(self):
        with connection.cursor() as cursor:
            state=fixtures.root_scaffold_state(cursor)
            self.assertFalse(state['unset'],'GENESIS must use the replacement safeguards, not the old prohibition.')
            self.assertEqual(len(state['guards']),3,'All replacement root insertion guards must be installed.')
            self.assertTrue(all(mode=='O' for _,_,mode in state['guards']), 'No root guard may be disabled for this witness.')

    def fold(self, token, pk):
        at=fixtures.database_now()
        with connection.cursor() as cursor:
            cursor.execute('SELECT public.s015_fold_effective_state(%s,%s,%s,%s)',[token,pk,at,at])
            return cursor.fetchone()[0]

    def successful(self, command):
        error,lo=_attempt(lambda:genesis.execute(command))
        self.assertIsNone(error,'The issued GENESIS must commit through the real route; actual failure type: '+type(error).__name__)
        return lo

    def test_genesis_root_offices_and_accounts(self):
        """R-01 / FW-11 positive: real founding with no supplied standing grant."""
        command=support.command(); before=support.counts(); self.guards()
        lo=self.successful(command)
        g=models.RootGenesis.objects.get(organism_uuid=lo.organism_id)
        from core.organism_contract import ORIGINATING_INTEVIA_LO_REFERENCE
        self.assertEqual(g.canonical_reference, 'intevia-root-lo')
        self.assertEqual(g.canonical_reference, ORIGINATING_INTEVIA_LO_REFERENCE)
        self.assertEqual((lo.platform_root,lo.state),(True,'ACTIVE'))
        self.assertEqual(self.fold('core_livingorganism',lo.pk),'ACTIVE')
        self.assertEqual(sha256(bytes(g.principal_invocation)).hexdigest(),contract.PRINCIPAL_SHA256)
        self.assertEqual(sha256(bytes(g.designation_invocation)).hexdigest(),contract.DESIGNATION_SHA256)
        self.assertEqual(sha256(bytes(g.adoption_capture)).hexdigest(),contract.ADOPTION_SHA256)
        self.assertEqual(lo.founder_identity_id,g.founder_id)
        self.assertEqual(g.founder.display_name,'Carmian Owen')
        self.assertEqual(g.nominee.display_name,'Debra Reyes')
        after=support.counts()
        self.assertEqual(after['credentials']-before['credentials'],2,'GENESIS must create exactly its two supplied accounts.')
        self.assertEqual(after['LearnerRegistration']-before['LearnerRegistration'],2)
        inventory=set(models.OrganismRoleDefinition.objects.filter(living_organism=lo,active=True).values_list('code',flat=True))
        self.assertEqual(inventory,set(contract.RESERVED)|{'COORDINATOR'})
        member=models.OrganismMembership.objects.get(living_organism=lo,identity=g.founder)
        self.assertEqual(self.fold('core_organismmembership',member.pk),'ACTIVE')
        offices=models.ContextualRoleAssignment.objects.filter(membership=member)
        self.assertEqual(set(offices.values_list('role_definition__code',flat=True)),set(contract.FOUNDER_OFFICES))
        for office in offices:
            self.assertEqual(self.fold('core_contextualroleassignment',office.pk),'ACTIVE',f'{office.role_definition.code} must be effective.')
            self.assertEqual(models.ContextualRoleAssignmentStateEvent.objects.filter(assignment=office).count(),1)
        self.assertEqual(set(g.nominations.values_list('definition__code',flat=True)),set(contract.SUCCESSOR_OFFICES))
        self.assertTrue(all(n.nominee_id==g.nominee_id for n in g.nominations.all()))
        self.assertFalse(models.ContextualRoleAssignment.objects.filter(membership__identity=g.nominee).exists(),
                         'A nominated successor must hold no active office merely because GENESIS names them.')
        self.assertEqual(models.GovernedDetermination.objects.count(),0,'The positive route must not depend on a pre-supplied qualification grant.')
        self.assertEqual(models.Circle.objects.filter(parent_organism=lo).count(),0,'P1 must not silently perform P2 Circle birth.')
        self.guards()

    def test_genesis_and_reserved_route_boundaries(self):
        """R-02: late failure rollback, singleton, ordinary routes and holder protection."""
        command=support.command(); self.guards(); before=support.counts()
        original=genesis._append; reached=[]
        def invalid_assessment(anchor,*args,**kwargs):
            if isinstance(anchor,models.EssentialCoverageCase):
                reached.append(True)
                args=list(args); args[7]='DEFICIT'  # outcome after action; rejected by the real writer
                return original(anchor,*args,**kwargs)
            return original(anchor,*args,**kwargs)
        with patch.object(genesis,'_append',side_effect=invalid_assessment):
            error,_=_attempt(lambda:genesis.execute(command))
        self.assertTrue(reached,'The rollback witness must reach the late coverage write after accounts and offices exist.')
        self.assertIsInstance(error,DatabaseError,'Invalid GENESIS coverage must be refused by the database.')
        self.assertIn('R_GENESIS_WRITER_SOURCE',str(error))
        self.assertEqual(support.counts(),before,'A late refused GENESIS must leave no account, designation, office or root behind.')
        undeclared_uuid=uuid4(); at=fixtures.database_now()
        with self.assertRaisesRegex(IntegrityError,'R_GENESIS_DESIGNATION_REQUIRED'):
            with transaction.atomic():
                models.LivingOrganism.objects.create(organism_id=undeclared_uuid,slug='undeclared-root',platform_root=True,
                    state='FOUNDING_PENDING',constitutional_spine_reference='unissued-root-designation',
                    **genesis._cache('core_livingorganism',undeclared_uuid,at))
        self.assertEqual(support.counts(),before,'A root without its designation must leave nothing behind.')
        lo=self.successful(command); g=models.RootGenesis.objects.get(organism_uuid=lo.organism_id)
        after=support.counts()
        for candidate in (command,replace(command,organism_uuid=uuid4(),idempotency_key=uuid4().hex)):
            with self.assertRaisesRegex(genesis.GenesisRefused,'already exists'):
                genesis.execute(candidate)
        self.assertEqual(support.counts(),after,'No repeat may create a second root or account batch.')
        with self.assertRaisesRegex(genesis.GenesisRefused,'invocation bytes'):
            genesis.execute(replace(command,principal_invocation=command.principal_invocation+b' '))
        member=models.OrganismMembership.objects.get(living_organism=lo,identity=g.founder)
        role=models.OrganismRoleDefinition.objects.get(living_organism=lo,code='INTEVIA_STEWARD')
        at=fixtures.database_now(); ids={'lo':lo.pk,'basis':lo.founding_authority_basis_id,'identity':g.founder_id,'membership':member.pk}
        with transaction.atomic(),connection.cursor() as cursor:
            another,_,another_uuid=_add_member(cursor,ids,'r-holder-'+uuid4().hex,at)
        # The provider checks the reserved office before the assignment service's local rule.
        from src.intevia.services.organism_authority import S015Authority, S015AuthorityDenied, S015AuthorityRefusalCode
        from src.intevia.services.organism_application_authority import ProductionApplicationAuthorityProvider
        service=roles.OrganismRoleService(authority=S015Authority(provider=ProductionApplicationAuthorityProvider()),clock=fixtures.database_now)
        proposed=roles.ProposeAssignmentCommand(credential=g.founder.credential,request_reference='r-propose',idempotency_key=uuid4().hex,
            occurred_at=at,effective_at=at,membership_uuid=another_uuid,role_definition_uuid=role.role_uuid,
            effective_until_state='NONE',effective_until=None)
        error,_=_attempt(lambda:service.propose_assignment(proposed))
        self.assertIsNotNone(error,'An ordinary nomination must not fill a reserved office.')
        self.assertIsInstance(error, S015AuthorityDenied)
        self.assertEqual(error.refusal_code, S015AuthorityRefusalCode.C_RESERVED_ROOT_OFFICE)
        founder_office=models.ContextualRoleAssignment.objects.get(membership=member,role_definition__code='INTEVIA_FOUNDER_STEWARD')
        for action,outcome in (('ASSIGN','ACTIVE'),('END','ENDED'),('REASSIGN','ENDED')):
            cmd=roles.TransitionAssignmentCommand(credential=g.founder.credential,
                request_reference='r-ordinary-'+action,idempotency_key=uuid4().hex,occurred_at=at,effective_at=at,
                assignment_uuid=founder_office.assignment_uuid,action=action,resulting_state=outcome,
                effective_until_state='NONE' if action=='ASSIGN' else None)
            error,_=_attempt(lambda:service.transition_assignment(cmd))
            self.assertIsNotNone(error,action+' must not change a reserved founder office.')
            self.assertIsInstance(error, S015AuthorityDenied, action)
            self.assertEqual(error.refusal_code, S015AuthorityRefusalCode.C_RESERVED_ROOT_OFFICE, action)
        definition_service=definitions.OrganismRoleDefinitionService(
            authority=S015Authority(provider=ProductionApplicationAuthorityProvider()),clock=fixtures.database_now)
        content=definitions.DefinitionContent(code='INTEVIA_STEWARD')
        for action in ('DEFINE','AMEND','RETIRE'):
            cmd=definitions.RecordRoleDefinitionCommand(credential=g.founder.credential,living_organism_uuid=lo.organism_id,
                event_action=action,request_reference='r-definition-'+action,idempotency_key=uuid4().hex,
                occurred_at=at,effective_at=at,content=content if action!='RETIRE' else None,
                role_definition_uuid=role.role_uuid if action!='DEFINE' else None,
                retirement_reason='Reserved route must refuse' if action=='RETIRE' else None)
            error,_=_attempt(lambda:definition_service.record_role_definition(cmd))
            self.assertIsInstance(error,definitions.S015RoleDefinitionRefused)
            self.assertEqual(error.code,'SR_ROOT_OFFICE_RESERVED',action+' must preserve the reserved definition boundary.')
        self.assertEqual(self.fold('core_contextualroleassignment',founder_office.pk),'ACTIVE')
        with self.assertRaises(DatabaseError):
            with transaction.atomic():
                models.LivingOrganism.objects.filter(pk=lo.pk).update(platform_root=False)
        with self.assertRaises(DatabaseError):
            with transaction.atomic():
                models.LivingOrganism.objects.filter(pk=lo.pk).update(founder_identity=g.nominee)
        # Direct nomination still reaches the unchanged database guard, not merely the service gate.
        with self.assertRaisesRegex(IntegrityError,'reserved root office'):
            with transaction.atomic(),connection.cursor() as cursor:
                _propose(cursor,ids,proposer_id=g.founder_id,proposer_membership_id=member.pk,
                    nominee_membership_id=another,nominee_membership_uuid=another_uuid,definition_id=role.pk,
                    definition_uuid=role.role_uuid,at=at,tag='r-direct-'+uuid4().hex)
        founder_role=models.OrganismRoleDefinition.objects.get(living_organism=lo,code='INTEVIA_FOUNDER_STEWARD')
        with self.assertRaisesRegex(IntegrityError,'founder identity'):
            with transaction.atomic(),connection.cursor() as cursor:
                _anchor(cursor,another,founder_role.pk,at)
                cursor.execute('SET CONSTRAINTS ALL IMMEDIATE')
        with self.assertRaisesRegex(IntegrityError,'reserved root office'):
            with transaction.atomic():
                models.OrganismRoleDefinition.objects.filter(pk=role.pk).update(active=False)
        # Ordinary LO placement must refuse even a copy of a genuine GENESIS definition.
        # The ordinary founding follows GENESIS under the fixture terms in force at that time.
        ordinary_at = fixtures.database_now()
        with transaction.atomic(), connection.cursor() as cursor:
            ordinary = fixtures.found_nonroot(cursor, tag="r-ordinary-" + uuid4().hex, fixture_at=ordinary_at)
        ordinary_lo = models.LivingOrganism.objects.get(pk=ordinary["lo"])
        self.assertTrue(models.PlatformTermsAcceptance.objects.filter(
            acceptance_kind="FOUNDING", subject_reference=f"living-organism:{ordinary_lo.organism_id}",
            accepted_by_identity_id=ordinary["identity"], accepted_at=ordinary_at,
            terms_version__effective_from__lte=ordinary_at,
        ).exists(), "The ordinary LO must commit with its founder’s acceptance of terms effective at founding.")
        with self.assertRaises(DatabaseError):
            with transaction.atomic(),connection.cursor() as cursor:
                cursor.execute('''INSERT INTO public.core_organismroledefinition
                    (role_uuid,living_organism_id,code,scope,definition_version,active,created_at,kind,appointing_authority,
                     appointing_body_reference,nomination_basis,nomination_policy,nomination_dependency,participation_required,
                     enterer_id,enterer_access_epoch,authority_decision_reference,occurred_at,effective_at,received_at)
                    SELECT %s,%s,code,scope,1,true,statement_timestamp(),kind,appointing_authority,appointing_body_reference,
                     nomination_basis,nomination_policy,nomination_dependency,participation_required,enterer_id,enterer_access_epoch,
                     authority_decision_reference,occurred_at,effective_at,received_at FROM public.core_organismroledefinition WHERE id=%s''',
                    [uuid4(),ordinary['lo'],role.pk])
                cursor.execute('SET CONSTRAINTS ALL IMMEDIATE')
        self.assertFalse(models.OrganismRoleDefinition.objects.filter(living_organism_id=ordinary['lo'],code__startswith='INTEVIA_').exists())
        self.assertEqual(lo.founder_identity_id,g.founder_id)
        self.guards()

    def inventory_args(self, offering="COMPLIMENTARY_BETA"):
        lo = self.successful(support.command())
        actor = models.RootGenesis.objects.get(organism_uuid=lo.organism_id).founder
        if offering is not None:
            support.prepare_root_beta(lo, actor, offering_choice=offering)
        return lo, actor, dict(credential=actor.credential, organism_uuid=lo.organism_id, request_uuid=uuid4())

    def inventory_counts(self):
        return tuple(table.objects.count() for table in (
            models.Circle, models.CircleStateEvent, models.CircleBirthDescription,
            models.CircleJoinRequest, models.CircleAdmissionDecision, models.CircleParticipation,
            models.OrganismRoleDefinition, models.ContextualRoleAssignment,
            models.ContextualRoleAssignmentStateEvent, models.RootCircleBatch,
        ))

    def test_mixed_root_inventory(self):
        """R-03: the founder receives the exact ten active Circles as one recorded batch."""
        lo, actor, args = self.inventory_args()
        self.assertIsNone(root_circles.inventory_receipt(**args), "No batch is recorded yet.")
        receipt = root_circles.birth_inventory(**args)
        self.assertFalse(connection.in_atomic_block, "Return the receipt after the batch commits.")
        self.assertEqual((receipt.living_organism_id, receipt.enterer_id, receipt.batch_uuid),
                         (lo.pk, actor.pk, args["request_uuid"]), "Bind the owner, Enterer and retry key.")
        expected = [{"name": name, "circle_uuid": str(uuid5(lo.organism_id, "R:initial:" + name))}
                    for name, _ in root_circles.INVENTORY]
        self.assertEqual(receipt.circles, expected, "Keep the ten names and keys in their founding order.")
        self.assertEqual(models.Circle.objects.filter(parent_organism=lo).count(), 10,
                         "Exactly ten Circles must be present.")
        descriptions = models.CircleBirthDescription.objects.filter(circle__parent_organism=lo)
        self.assertEqual(set(descriptions.values_list("name", "short_label", "purpose")),
                         {(name, label, dict(root_circles.INVENTORY)[name])
                          for name, label in root_circles.SHORT_LABELS.items()},
                         "Only the eight ordinary births have descriptions.")
        cut = fixtures.database_now()
        for slot, entry in enumerate(expected, 1):
            kind = {5: "OPERATIONS", 7: "FINANCE"}.get(slot, "GENERIC")
            circle = models.Circle.objects.get(parent_organism=lo, circle_uuid=entry["circle_uuid"])
            self.assertEqual(circle.kind, kind, "The slot must have its intended kind.")
            self.assertEqual(self.fold("core_circle", circle.pk), "ACTIVE", "Each Circle must be active.")
            place = models.CircleParticipation.objects.get(circle=circle, membership__identity=actor)
            with connection.cursor() as cur:
                cur.execute("""SELECT public.circle_place_at(%s,%s,%s,%s),
                                      ARRAY(SELECT person FROM public.circle_holders(%s,%s,%s))""",
                            [circle.pk, place.membership_id, cut, cut, circle.pk, cut, cut])
                self.assertEqual(cur.fetchone(), (True, [actor.pk]), "One live founder place and first office.")
        self.guards()

    def test_missing_birthing(self):
        """I01: stop before capacity or any opening when Birthing has not been recorded."""
        lo, _, args = self.inventory_args(None)
        before = self.inventory_counts()
        with patch.object(root_circles, "check_allowance", wraps=root_circles.check_allowance) as room:
            with self.assertRaises(circles.CircleAccessRefused, msg="GENESIS alone cannot start the inventory."):
                root_circles.birth_inventory(**args)
            self.assertFalse(room.called, "Birthing must be established before even measuring room.")
        self.assertEqual(self.inventory_counts(), before, "Missing Birthing leaves no inventory evidence.")

    def test_ten_places_before_first(self):
        """I02: insufficient room for ten prevents even the first birth."""
        lo, _, args = self.inventory_args("FREE")
        before = self.inventory_counts()
        at = fixtures.database_now()
        self.assertEqual(root_circles.check_allowance(lo.organism_id, "circles", 1, at).status,
                         "within", "One Circle must fit, otherwise this proves too little.")
        self.assertEqual(root_circles.check_allowance(lo.organism_id, "circles", 10, at).status,
                         "exceeds", "The real election must leave less room than the batch needs.")
        with patch.object(root_circles, "_open_inventory", wraps=root_circles._open_inventory) as open_slots:
            with self.assertRaises(circles.CircleAccessRefused, msg="Refuse the full request up front."):
                root_circles.birth_inventory(**args)
            self.assertFalse(open_slots.called, "A later individual refusal cannot prove the ten-place check.")
        self.assertEqual(self.inventory_counts(), before, "Capacity refusal must leave no rows.")

    def test_final_slot_fault(self):
        """I03: failure after the tenth description rolls back every slot and allows a clean restart."""
        lo, _, args = self.inventory_args()
        before, open_one, reached = self.inventory_counts(), circles._root_ordinary, []

        def fail_last(*values):
            circle = open_one(*values)
            if values[-1] == "INTEVIA Marketing and Communications":
                reached.append((models.Circle.objects.filter(parent_organism=lo).count(),
                                models.CircleBirthDescription.objects.filter(circle__parent_organism=lo).count(),
                                models.RootCircleBatch.objects.filter(living_organism=lo).count()))
                raise RuntimeError("last description fault")
            return circle

        with patch.object(circles, "_root_ordinary", side_effect=fail_last):
            with self.assertRaisesMessage(RuntimeError, "last description fault"):
                root_circles.birth_inventory(**args)
        self.assertEqual(reached, [(10, 8, 0)], "Fail after all descriptions and before the receipt.")
        self.assertEqual(self.inventory_counts(), before, "Roll back every birth, office and place.")
        self.assertIsNone(root_circles.inventory_receipt(**args), "No receipt may survive the fault.")
        observer = connection.copy()
        try:
            with observer.cursor() as cur:
                cur.execute("""SELECT EXISTS (SELECT FROM public.core_circle WHERE parent_organism_id=%s),
                                      EXISTS (SELECT FROM public.core_rootcirclebatch WHERE living_organism_id=%s)""",
                            [lo.pk, lo.pk])
                self.assertEqual(cur.fetchone(), (False, False), "No partial batch may be visible to a new reader.")
        finally:
            observer.close()
        retried = root_circles.birth_inventory(**args)
        self.assertEqual(root_circles.inventory_receipt(**args).pk, retried.pk,
                         "A deliberate same-key restart must leave one readable receipt.")

    def test_root_special_needs_batch(self):
        """I04: neither root special opening can commit on its own even past the public gate."""
        lo, actor, args = self.inventory_args()
        before = self.inventory_counts()
        for slot, kind in ((5, "OPERATIONS"), (7, "FINANCE")):
            key = uuid4()
            name, purpose = root_circles.INVENTORY[slot - 1]
            reached = False
            with self.subTest(kind=kind):
                with self.assertRaises(IntegrityError, msg="The matching receipt is compulsory.") as denied:
                    with circles.command_context("default", actor.credential, lo.organism_id,
                                                 require_member=True) as (owner, founder, at):
                        circle = circles._form_locked(
                            "default", founder.credential, owner, founder, at,
                            uuid5(lo.organism_id, "R:initial:" + name), kind, purpose,
                            uuid5(key, name), None, None, False, root_batch=key,
                        )
                        reached = models.CircleStateEvent.objects.filter(
                            circle=circle, action="ACTIVATE", resulting_state="ACTIVE").exists()
                self.assertTrue(reached, "Reach the outer commit with an otherwise complete opening.")
                cause = denied.exception.__cause__
                self.assertEqual((cause.sqlstate, cause.diag.message_primary),
                                 ("23514", "U4I_ROOT_BATCH_REQUIRED"), "Require the reverse receipt check.")
                self.assertEqual(self.inventory_counts(), before, "The lone opening must roll back.")

    def test_no_public_root_special(self):
        """I05: the founder cannot use the public single-opening route for a root special slot."""
        lo, actor, _ = self.inventory_args()
        before = self.inventory_counts()
        for kind in ("FINANCE", "OPERATIONS"):
            with self.assertRaises(circles.CircleAccessRefused, msg="Use the founding batch.") as denied:
                circles.form(credential=actor.credential, organism_uuid=lo.organism_id, circle_uuid=uuid4(),
                             kind=kind, purpose="Support the root.", request_uuid=uuid4())
            self.assertEqual((denied.exception.code, str(denied.exception)),
                             ("CIRCLE_UNAVAILABLE", circles._UNAVAILABLE), "Refuse quietly before commit.")
        self.assertEqual(self.inventory_counts(), before, "No individual root opening may survive.")

    def test_root_batch_commit_loss(self):
        """I06: losing the Operations office at batch commit rolls back quietly with the cause intact."""
        from tests.test_special_circle_opening import SpecialOpeningTests

        lo, actor, args = self.inventory_args()
        before, seen = self.inventory_counts(), []
        key = uuid5(args["request_uuid"], "INTEVIA Operations")

        def withdraw(execute, sql, params, many, context):
            if not seen and str(sql).strip() == "SET CONSTRAINTS ALL IMMEDIATE" and (
                models.RootCircleBatch.objects.filter(living_organism=lo).exists()
            ):
                seen.append(True)
                scope = circles.case_scope(lo, key, "COUNT_OFFICE", actor, actor)
                SpecialOpeningTests().finding(scope, False)
            return execute(sql, params, many, context)

        with connection.execute_wrapper(withdraw), self.assertRaises(
            circles.CircleAccessRefused, msg="Translate a lapse at the batch's own constraint flush."
        ) as denied:
            root_circles.birth_inventory(**args)
        self.assertEqual(seen, [True], "Lose the office after a valid receipt has been inserted.")
        self.assertEqual((denied.exception.code, str(denied.exception)),
                         ("CIRCLE_UNAVAILABLE", circles._UNAVAILABLE), "Do not disclose the lost office.")
        error = denied.exception.__cause__
        self.assertIsInstance(error, IntegrityError, "Keep the database cause for diagnosis.")
        self.assertEqual((error.__cause__.sqlstate, error.__cause__.diag.message_primary),
                         ("23514", "U4F_OFFICE_LAPSED"), "Require the lost office, not a different error.")
        self.assertEqual(self.inventory_counts(), before, "Undo the receipt and all ten openings.")

    def test_inventory_restart(self):
        """I07: a lost response is recovered by reading or replaying the same committed receipt."""
        lo, _, args = self.inventory_args()
        first = root_circles.birth_inventory(**args)
        stored = models.RootCircleBatch.objects.values().get(living_organism=lo)
        before = self.inventory_counts()
        with patch.object(root_circles, "_preflight", side_effect=AssertionError("Do not reopen the batch.")):
            for command in (root_circles.inventory_receipt, root_circles.birth_inventory):
                self.assertEqual(command(**args).pk, first.pk, "Recover the same receipt without a fresh check.")
                with self.assertRaises(circles.CircleAccessRefused, msg="A different key must fail."):
                    command(**dict(args, request_uuid=uuid4()))
        self.assertEqual(models.RootCircleBatch.objects.values().get(living_organism=lo), stored,
                         "Retry preserves every field.")
        self.assertEqual(self.inventory_counts(), before, "Replay cannot repeat an opening.")


    def test_fresh_root_inventory_is_held(self):
        """I08: keep the fresh command closed outside the admitted rehearsal route."""
        from django.test import override_settings
        from src.intevia.services import root_circles, circle_commands
        from src.intevia.services.organism_entitlement_service import check_allowance

        lo = self.successful(support.command())
        founder = models.RootGenesis.objects.get(organism_uuid=lo.organism_id).founder
        args = dict(credential=founder.credential, organism_uuid=lo.organism_id, request_uuid=uuid4())
        with transaction.atomic(), self.assertRaisesRegex(
            circle_commands.CircleAccessRefused, "outside an existing transaction",
            msg="The inventory must still own its transaction.",
        ):
            root_circles.birth_inventory(**args)
        expected = (
            "INTEVIA's own Circles can't be set up yet. Two of them, Finance and Operations, "
            "need the special Circle route, which is still being built. Nothing was recorded. "
            "Set up INTEVIA's Circles once that route is in place."
        )
        tables = (models.Circle, models.CircleStateEvent, models.CircleBirthDescription,
                  models.CircleParticipation, models.ContextualRoleAssignment, models.RootCircleBatch)
        attempts = []

        def observe(execute, sql, params, many, context):
            action = str(sql).lstrip().split(None, 1)[0].upper()
            if action in {"INSERT", "UPDATE", "DELETE", "MERGE", "TRUNCATE"}:
                attempts.append(action)
            return execute(sql, params, many, context)

        for address, mismatch in (
            ("", {"S015_TEST_ROUTE": ""}),
            ("root-help@example.invalid", {"NAME": "test_intevia_living_organism_" + uuid4().hex}),
            ("", {"NAME": "kept"}),
        ):
            if address:
                support.prepare_root_beta(lo, founder)
                self.assertEqual(check_allowance(lo.organism_id, "circles", 10, fixtures.database_now()).status,
                                 "within", "The second refusal must be independent of capacity.")
            before = tuple(table.objects.count() for table in tables)
            with (override_settings(INTEVIA_SUPPORT_ADDRESS=address), connection.execute_wrapper(observe),
                  patch.dict(connection.settings_dict, mismatch)):
                with self.assertRaises(circle_commands.CircleAccessRefused,
                                       msg="A fresh root inventory must wait.") as denied:
                    root_circles.birth_inventory(**args)
            help_line = " If you need help, contact INTEVIA Support at root-help@example.invalid." if address else ""
            self.assertEqual(str(denied.exception), expected + help_line,
                             "Explain the hold and offer only the configured support route.")
            self.assertEqual(attempts, [], "Even a subsequently rolled-back write is too early.")
            self.assertEqual(tuple(table.objects.count() for table in tables), before,
                             "No birth, office, place, description or receipt may be added.")
        self.guards()

    def test_historical_root_inventory_replays_without_new_birth(self):
        """R-03H: only the authorised founder with the original key recovers the unchanged old receipt."""
        from src.intevia.services import root_circles, circle_commands

        lo = self.successful(support.command())
        founder = models.RootGenesis.objects.get(organism_uuid=lo.organism_id).founder
        support.prepare_root_beta(lo, founder)
        from tests.test_law_acts import add_member

        snapshot = support.prior_inventory(self, lo, founder)
        other = add_member(lo)
        args = dict(credential=founder.credential, organism_uuid=lo.organism_id)
        tables = (models.Circle, models.CircleStateEvent, models.CircleBirthDescription,
                  models.CircleParticipation, models.ContextualRoleAssignment, models.RootCircleBatch)
        before = tuple(table.objects.count() for table in tables)
        batch = root_circles.birth_inventory(**args, request_uuid=snapshot["batch_uuid"])
        self.assertEqual((batch.pk, batch.circles), (snapshot[batch._meta.pk.attname], snapshot["circles"]),
                         "The founder must recover the same receipt and ordered inventory.")
        with self.assertRaisesRegex(circle_commands.CircleAccessRefused, "already recorded",
                                    msg="A different key must not recover this receipt."):
            root_circles.birth_inventory(**args, request_uuid=uuid4())
        receipt_reads = []

        def observe(execute, sql, params, many, context):
            if "core_rootcirclebatch" in str(sql).lower():
                receipt_reads.append(True)
            return execute(sql, params, many, context)

        for command in (root_circles.birth_inventory, root_circles.inventory_receipt):
            with connection.execute_wrapper(observe), self.assertRaises(
                circle_commands.CircleAccessRefused, msg="The correct key alone cannot admit another root member."
            ) as denied:
                command(credential=other.credential, organism_uuid=lo.organism_id, request_uuid=snapshot["batch_uuid"])
            self.assertEqual(str(denied.exception), circle_commands._UNAVAILABLE,
                             "The refusal must not reveal whether a receipt exists.")
        self.assertEqual(receipt_reads, [], "Admit the founder before looking up a receipt.")
        self.assertEqual(models.RootCircleBatch.objects.values().get(living_organism=lo), snapshot,
                         "Reading and replay must preserve every recorded field.")
        self.assertEqual(tuple(table.objects.count() for table in tables), before,
                         "Replay must not repeat any part of the birth.")
        descriptions = models.CircleBirthDescription.objects.filter(circle__parent_organism=lo)
        self.assertEqual(set(descriptions.values_list("name", "purpose")), set(root_circles.INVENTORY),
                         "Preserve the historical names and purposes.")
        self.assertFalse(descriptions.filter(short_label__isnull=False).exists(),
                         "Replay must never confirm a short label on someone's behalf.")
        self.guards()

    test_historical_root_inventory_replays_without_new_birth.ISOLATION_FULL_CAPTURE = True

    def quiet_inventory(self, args, route=root_circles.birth_inventory):
        before = self.inventory_counts()
        with self.assertRaises(circles.CircleAccessRefused, msg="Refuse the whole inventory.") as denied:
            route(**args)
        self.assertEqual((getattr(denied.exception, "code", None), str(denied.exception)),
                         ("CIRCLE_UNAVAILABLE", circles._UNAVAILABLE), "Use the common refusal.")
        self.assertEqual(self.inventory_counts(), before, "Leave no partial inventory.")
        return denied.exception.__cause__

    def test_loss_before_receipt(self):
        """I13: a loss after the tenth slot but before the receipt refuses quietly."""
        from tests.test_special_circle_opening import SpecialOpeningTests

        lo, actor, args = self.inventory_args()
        record = root_circles._record_inventory

        def lapse(alias, owner, founder, key, entries):
            self.assertEqual(len(entries), 10, "Complete the ten descriptions before refusing.")
            office = uuid5(key, "INTEVIA Operations")
            SpecialOpeningTests().finding(circles.case_scope(lo, office, "COUNT_OFFICE", actor, actor), False)
            return record(alias, owner, founder, key, entries)

        with patch.object(root_circles, "_record_inventory", side_effect=lapse):
            error = self.quiet_inventory(args)
        self.assertIsInstance(error, IntegrityError, "Keep the original storage refusal.")
        self.assertEqual((error.__cause__.sqlstate, error.__cause__.diag.message_primary),
                         ("23514", "U4I_BATCH_LAPSE"), "Require the receipt proof to fail.")

    def test_slot_refusal(self):
        """I14: a field refusal from an ordinary slot does not escape the batch."""
        _, _, args = self.inventory_args()
        problem = circles.BirthRefused("R61")
        with patch.object(circles, "_root_ordinary", side_effect=problem) as slot:
            self.assertIs(self.quiet_inventory(args), problem, "Keep the field refusal as the cause.")
        slot.assert_called_once()

    def test_allowance_failure(self):
        """I15: an unreadable allowance has the same safe refusal as a lost office."""
        _, _, args = self.inventory_args()
        problem = circles.S015EntitlementTechnicalFailure("No allowance result.")
        with patch.object(root_circles, "check_allowance", side_effect=problem):
            self.assertIs(self.quiet_inventory(args), problem, "Keep the failed read as the cause.")

    def test_bad_inventory_owner(self):
        """I16: malformed owner keys have one refusal on both root inventory routes."""
        _, _, args = self.inventory_args()
        for owner in ("broken", None):
            for route in (root_circles.birth_inventory, root_circles.inventory_receipt):
                with self.subTest(owner=owner, route=route.__name__):
                    self.quiet_inventory(dict(args, organism_uuid=owner), route)

    def preflight_veto(self, signature, altered):
        from importlib import import_module

        _, _, args = self.inventory_args()
        clock = import_module("core.migrations._clock_conversion")
        preflight = root_circles._preflight

        def at_check(alias, owner, at):
            with connection.cursor() as cur:
                cur.execute("SELECT prosrc FROM pg_proc WHERE oid=%s::regprocedure", [signature])
                body, = cur.fetchone()
                clock.swap(cur, signature, body, altered)
            preflight(alias, owner, at)

        with patch.object(root_circles, "_preflight", side_effect=at_check) as check, patch.object(
            root_circles, "_open_inventory", side_effect=AssertionError("The first slot was attempted.")
        ) as opening:
            self.quiet_inventory(args)
        check.assert_called_once()
        opening.assert_not_called()

    def test_board_stops_preflight(self):
        """I17: a Board appearing at preflight prevents even the first slot."""
        self.preflight_veto("public.cq3_board(bigint,timestamptz,timestamptz)", " SELECT 1::bigint")

    test_board_stops_preflight.ISOLATION_FULL_CAPTURE = True

    def test_voting_stops_preflight(self):
        """I18: voting on at preflight prevents even the first slot."""
        self.preflight_veto("public.cq_settings_values_at(bigint,timestamptz,timestamptz)",
                            """ BEGIN RETURN '{"enabled":true}'::jsonb; END;""")

    test_voting_stops_preflight.ISOLATION_FULL_CAPTURE = True

    def test_unreadable_governance(self):
        """I20: a recorded GOVERNANCE Circle with unreadable state blocks an unvoted opening."""
        from importlib import import_module
        from tests.test_law_acts import ordinary_birth

        lo, _ = ordinary_birth(board_seats=3)
        gov = models.Circle.objects.get(parent_organism=lo, kind="GOVERNANCE")
        at = fixtures.database_now()
        self.assertTrue(models.CircleStateEvent.objects.filter(circle=gov, recorded_at__lte=at).exists(),
                        "The Circle needs an event already on record at this cut.")
        clock = import_module("core.migrations._clock_conversion")
        sig = "public.s015_fold_effective_state(text,bigint,timestamptz,timestamptz)"
        with transaction.atomic(), connection.cursor() as cur:
            cur.execute("SELECT prosrc FROM pg_proc WHERE oid=%s::regprocedure", [sig])
            original, = cur.fetchone()
            previous = original
            for state, allowed in (("'DORMANT'", True), ("NULL", False)):
                # Change the one Circle's state read only. Keep both cuts fixed.
                body = (f" SELECT CASE WHEN $1='core_circle' AND $2={gov.pk} THEN {state}::text "
                        f"ELSE ({original.strip().rstrip(';')}) END")
                clock.swap(cur, sig, previous, body)
                previous = body
                cur.execute("""SELECT public.cq3_board(o,t,t),
                                      public.cq_settings_values_at(o,t,t)->>'enabled',
                                      public.u4i_unvoted(o,t,t)
                               FROM (VALUES (%s::bigint,%s::timestamptz)) cut(o,t)""", [lo.pk, at])
                board, voting, unvoted = cur.fetchone()
                self.assertEqual((board, voting), (None, "false"), "Keep both other arms clear.")
                self.assertIs(unvoted, allowed, "Only a readable dormant Circle may pass this pair.")
            transaction.set_rollback(True)

    test_unreadable_governance.ISOLATION_FULL_CAPTURE = True

    def test_future_governance(self):
        """I22: a recorded GOVERNANCE Circle does not veto a cut before its first event."""
        from datetime import timedelta
        from tests.test_law_acts import ordinary_birth

        lo, _ = ordinary_birth(board_seats=3)
        first = models.CircleStateEvent.objects.get(circle__parent_organism=lo,
                                                   circle__kind="GOVERNANCE", sequence=1)
        cut = first.effective_at - timedelta(microseconds=1)
        known = fixtures.database_now()
        self.assertLessEqual(first.recorded_at, known, "Include the future event in known history.")
        with connection.cursor() as cur:
            cur.execute("""SELECT public.s015_fold_effective_state('core_circle',%s,%s,%s),
                                  public.cq_settings_values_at(%s,%s,%s)->>'enabled',
                                  public.u4i_unvoted(%s,%s,%s)""",
                        [first.circle_id, cut, known, lo.pk, cut, known, lo.pk, cut, known])
            self.assertEqual(cur.fetchone(), (None, "false", True), "There was no Board to read at this cut.")

    def test_batch_construction_log(self):
        """I21: a wrongly built slot is logged as a construction fault."""
        from tests.test_circle_short_label_guards import RootLabelGuard

        _, _, args = self.inventory_args()
        before = self.inventory_counts()

        def wrong_purpose(alias, owner, founder, key):
            return RootLabelGuard().inventory(owner, founder, key, fault="purpose")

        with patch.object(root_circles, "_open_inventory", side_effect=wrong_purpose):
            with self.assertLogs(root_circles.__name__, level="ERROR") as log:
                with self.assertRaises(IntegrityError, msg="Keep the construction error.") as caught:
                    root_circles.birth_inventory(**args)
        cause = caught.exception.__cause__
        self.assertEqual((cause.sqlstate, cause.diag.message_primary),
                         ("23514", "R_ROOT_CIRCLE_BATCH_INCOMPLETE"), "Reject the wrong purpose.")
        self.assertEqual([r.getMessage() for r in log.records],
                         ["U4I_BATCH_CONSTRUCTION (R_ROOT_CIRCLE_BATCH_INCOMPLETE)"],
                         "Log only the construction code and its fixed reason.")
        self.assertEqual(self.inventory_counts(), before, "Roll back the incomplete inventory.")

    def test_inventory_competition(self):
        """I19: a competing founder retry waits and reads the one committed receipt."""
        from concurrent.futures import Future
        from threading import Thread
        from time import monotonic, sleep

        from django.db import connections

        lo, _, args = self.inventory_args()
        record = root_circles._record_inventory
        ready, result = Future(), Future()

        def retry():
            try:
                with connection.cursor() as cur:
                    cur.execute("SET statement_timeout = '12s'")
                    cur.execute("SET lock_timeout = '9s'")
                    cur.execute("SET idle_in_transaction_session_timeout = '15s'")
                    cur.execute("SELECT pg_backend_pid()")
                    ready.set_result(cur.fetchone()[0])
                result.set_result(root_circles.birth_inventory(**args).pk)
            except BaseException as error:
                if not ready.done():
                    ready.set_exception(error)
                result.set_exception(error)
            finally:
                connections.close_all()

        thread = Thread(target=retry, daemon=True)

        def compete(*values):
            receipt = record(*values)
            with connection.cursor() as cur:
                cur.execute("SET LOCAL statement_timeout = '10s'")
                cur.execute("SET LOCAL idle_in_transaction_session_timeout = '15s'")
                thread.start()
                peer = ready.result(timeout=5)
                deadline = monotonic() + 5
                while monotonic() < deadline:
                    cur.execute("SELECT pg_backend_pid() = ANY(pg_catalog.pg_blocking_pids(%s))", [peer])
                    if cur.fetchone()[0]:
                        return receipt
                    if result.done():
                        result.result()
                        self.fail("The retry finished before the first transaction committed.")
                    sleep(0.01)
                self.fail("The database did not show the retry waiting for the writer.")

        try:
            with patch.object(root_circles, "_record_inventory", side_effect=compete):
                first = root_circles.birth_inventory(**args)
        finally:
            if thread.ident is not None:
                thread.join(timeout=16)
                self.assertFalse(thread.is_alive(), "Release the competing connection after the command.")
        self.assertEqual(result.result(timeout=1), first.pk, "Read back the same committed batch.")
        self.assertEqual(models.RootCircleBatch.objects.filter(living_organism=lo).count(), 1,
                         "Commit only one receipt.")
        self.assertEqual(models.Circle.objects.filter(parent_organism=lo).exclude(kind="GOVERNANCE").count(), 10,
                         "The retry cannot create another slot.")

    def test_publication_requires_declaration_and_exact_authorship(self):
        """R-04 PARTIAL: explicit declaration and closed missing-interface boundary, not a publication pass."""
        from src.intevia.services import root_publication as publication
        from core.root_publication_contract import DECLARATION_TEXT,SOURCE_HASHES
        lo=self.successful(support.command());g=models.RootGenesis.objects.get(organism_uuid=lo.organism_id)
        args=dict(credential=g.founder.credential,organism_uuid=lo.organism_id)
        self.assertFalse(models.RootPublicationDeclaration.objects.exists(),'GENESIS must not silently declare the exception.')
        error,_=_attempt(lambda:publication.publish_own(**args,domain='LIBRARY',version_id=-1))
        self.assertIsInstance(error,publication.PublicationRefused)
        self.assertEqual(error.code,'R_DECLARATION_REQUIRED')
        key=uuid4()
        with self.assertRaises(publication.PublicationRefused):
            publication.declare(**args,request_uuid=key,accept_declaration=False,access_posture='PRIVATE_DECLARING_ACTOR')
        error,decision=_attempt(lambda:publication.declare(**args,request_uuid=key,accept_declaration=True,access_posture='PRIVATE_DECLARING_ACTOR'))
        self.assertIsNone(error,'The deliberate Founder declaration must be recordable; failure type: '+type(error).__name__)
        self.assertEqual((decision.text,decision.source_hashes),(DECLARATION_TEXT,SOURCE_HASHES))
        self.assertEqual(decision.decision_kind,'PUBLICATION_EXCEPTION')
        self.assertEqual(decision.record_class,'DECISION')
        self.assertEqual(decision.access_posture,'PRIVATE_DECLARING_ACTOR')
        self.assertEqual(decision.prior_root_event.living_organism_id,lo.pk)
        self.assertEqual(publication.declare(**args,request_uuid=key,accept_declaration=True,access_posture='PRIVATE_DECLARING_ACTOR').pk,decision.pk)
        error,_=_attempt(lambda:publication.publish_own(**args,domain='LIBRARY',version_id=-1))
        self.assertIsInstance(error,publication.PublicationRefused)
        self.assertEqual(error.code,'R_EXACT_VERSION_REQUIRED')
        error,_=_attempt(lambda:publication.publish_own(**args,domain='EDUCATION',version_id=-1))
        self.assertIsInstance(error,publication.PublicationRefused)
        self.assertEqual(error.code,'R_COURSE_RELEASE_INTERFACE_MISSING','A CourseVersion must never stand in for the missing exact release.')
        # An invalid direct-write declaration must reach the database guard, not model uniqueness validation.
        row={f.attname:getattr(decision,f.attname) for f in decision._meta.concrete_fields if not f.primary_key}
        row.update(declaration_uuid=uuid4(),request_uuid=uuid4(),actor_id=g.nominee_id,
                   actor_access_epoch=g.nominee.access_epoch,recorded_at=None)
        with self.assertRaisesRegex(IntegrityError,'R_DECLARATION_SOURCE'):
            with transaction.atomic():
                models.RootPublicationDeclaration.objects.bulk_create([models.RootPublicationDeclaration(**row)])
        with self.assertRaises(publication.PublicationRefused):
            publication.publish_own(**args,domain='DISCUSSION',version_id=-1)
        with self.assertRaises(DatabaseError):
            with transaction.atomic():models.RootPublicationDeclaration.objects.filter(pk=decision.pk).update(text='changed')
        self.assertEqual(models.RootPublicationDeclaration.objects.count(),1)
        self.guards()

    def test_nomination_and_death_succession_authority(self):
        """R-05. A nominated successor needs a confirmed death and an independently qualified grant."""
        from src.intevia.services import root_continuity as r, root_publication as publication
        lo = self.successful(support.command())
        genesis = models.RootGenesis.objects.get(organism_uuid=lo.organism_id)
        def capacity(person):
            at = fixtures.database_now()
            return r.query("default", "SELECT public.r_publication_capacity(%s,%s,%s,%s,%s)",
                           lo.pk, person.pk, "LIBRARY", at, at)
        self.assertIsNone(capacity(genesis.nominee), "A nomination alone must confer no publication authority.")
        publication.declare(credential=genesis.founder.credential, organism_uuid=lo.organism_id,
                            request_uuid=uuid4(), accept_declaration=True, access_posture="PRIVATE_DECLARING_ACTOR")
        confirmation = support.root_confirmation(lo, genesis, "DEATH", support.continuity_person())
        self.assertIsNone(capacity(genesis.nominee), "Independent confirmation alone must grant no successor authority.")
        args = support.external_continuity_inputs(lo, confirmation, "LIBRARY", "Library publication only", None)
        with self.assertRaisesRegex(r.ContinuityRefused, "independent qualified issuer"):
            r.issue_grant(credential=genesis.nominee.credential, organism_uuid=lo.organism_id,
                          confirmation_uuid=confirmation.request_uuid, grant_uuid=uuid4(),
                          basis_uuid=args["basis_uuid"], domains="LIBRARY", bounds=args["bounds"], hard_expiry=None)
        activation = r.activate(**args)
        self.assertEqual(capacity(genesis.nominee), "ACTIVATION:" + str(activation.request_uuid))
        self.assertEqual(r.activate(**args).pk, activation.pk, "An exact retry must return the existing grant exercise.")
        with self.assertRaises(publication.PublicationRefused) as unavailable:
            publication.publish_own(credential=genesis.nominee.credential, organism_uuid=lo.organism_id,
                                    domain="LIBRARY", version_id=-1)
        self.assertEqual(unavailable.exception.code, "R_EXACT_VERSION_REQUIRED",
                         "A qualified successor must reach the same exact-version boundary as the Founder.")
        self.assertIsNone(capacity(genesis.founder), "The deceased Founder cannot exercise the function.")
        lo.refresh_from_db()
        self.assertEqual(lo.founder_identity_id, genesis.founder_id)
        self.assertFalse(models.ContextualRoleAssignment.objects.filter(
            membership__identity=genesis.nominee, role_definition__code="INTEVIA_FOUNDER_STEWARD").exists())
        self.assertEqual(activation.office_definition.code, "INTEVIA_GUIDING_STEWARD")
        self.assertIsNone(activation.envelope_id)

        # A new positive finding for the very same scope must not extend an older activation.
        scope = r.holder_scope(lo, confirmation, args["domains"], args["bounds"], args["hard_expiry"])
        replacement = support.external_finding(scope)
        cut = fixtures.database_now()
        current = r.query("default", "SELECT public.r_holder_finding(%s,%s,%s,%s,%s,%s)",
                          confirmation.pk, args["domains"], args["bounds"], args["hard_expiry"], cut, cut)
        self.assertEqual(current, replacement.pk, "The replacement must itself be the current qualified finding.")
        self.assertNotEqual(current, activation.holder_finding_id)
        with self.assertRaises(publication.PublicationRefused) as lapsed:
            publication.publish_own(credential=genesis.nominee.credential, organism_uuid=lo.organism_id,
                                    domain="LIBRARY", version_id=-1)
        self.assertEqual(lapsed.exception.code, "R_EFFECTIVE_AUTHORITY_REQUIRED",
                         "Publication must refuse once the finding bound to this activation is replaced.")
        self.guards()

    def test_emergency_confirmation_expiry_and_restoration(self):
        """R-06. Test RC-2, the bounded emergency grant and independently confirmed restoration."""
        from datetime import timedelta
        from src.intevia.services import root_continuity as r
        lo = self.successful(support.command())
        genesis = models.RootGenesis.objects.get(organism_uuid=lo.organism_id)
        acting = dict(credential=genesis.nominee.credential, organism_uuid=lo.organism_id)
        with self.assertRaisesRegex(r.ContinuityRefused, "non-beneficiary"):
            r.confirm_loss(**acting, event_kind="INCAPACITY", finding_uuid=uuid4(), request_uuid=uuid4())
        with self.assertRaisesRegex(r.ContinuityRefused, "distinct"):
            r.set_value(credential=genesis.founder.credential, organism_uuid=lo.organism_id, setting="CONFIRMER",
                        person_uuid=genesis.nominee.identity_id, request_uuid=uuid4())
        confirmer = support.continuity_person()
        confirmation = support.root_confirmation(lo, genesis, "INCAPACITY", confirmer)
        end = fixtures.database_now() + timedelta(hours=2)  # A case input on the disposable database.
        args = support.external_continuity_inputs(lo, confirmation, "EDUCATION", "Publish own course material", end)
        with self.assertRaisesRegex(r.ContinuityRefused, "grant"):
            r.activate(**(args | {"domains": "BOTH"}))
        self.assertFalse(models.EmergencyAuthorityEnvelope.objects.exists())
        activation = r.activate(**args)
        self.assertEqual(activation.office_definition.code, "INTEVIA_EMERGENCY_STEWARD")
        self.assertEqual(activation.envelope.hard_expiry, end)
        self.assertEqual(activation.envelope.qualifying_constitutional_grant_id, activation.grant_id)
        def capacity(person, domain, cut):
            return r.query("default", "SELECT public.r_publication_capacity(%s,%s,%s,%s,%s)",
                           lo.pk, person.pk, domain, cut, cut)
        now = fixtures.database_now()
        self.assertEqual(capacity(genesis.nominee, "EDUCATION", now), "ACTIVATION:" + str(activation.request_uuid))
        self.assertIsNone(capacity(genesis.nominee, "LIBRARY", now), "A grant cannot spill into another domain.")
        self.assertIsNone(capacity(genesis.nominee, "EDUCATION", end), "Hard expiry must refuse at the exact boundary.")
        self.assertIsNone(capacity(genesis.founder, "EDUCATION", end),
                          "Expiry alone cannot restore the Founder. A fresh governed restoration is required.")
        with self.assertRaisesRegex(r.ContinuityRefused, "Founder Steward"):
            r.set_value(credential=genesis.founder.credential, organism_uuid=lo.organism_id, setting="CONFIRMER",
                        person_uuid=genesis.nominee.identity_id, request_uuid=uuid4())
        from src.intevia.services import scoped_determinations as determinations
        scope = r.recovery_scope(lo, confirmation)
        instrument = support.external_instrument(scope, confirmer)
        confirm = dict(organism_uuid=lo.organism_id, loss_uuid=confirmation.request_uuid,
                       mandate_uuid=instrument.grant.determination_uuid, verifier_basis=instrument.basis.basis_uuid,
                       evidence="fixture:fresh-independent-capacity-assessment", until=instrument.end)
        restore = dict(organism_uuid=lo.organism_id, loss_uuid=confirmation.request_uuid,
                       credential=genesis.founder.credential, request_uuid=uuid4())
        with self.assertRaisesRegex(r.ContinuityRefused, "regained capacity"):
            r.restore_founder(**restore, finding_uuid=confirmation.finding.determination_uuid)
        for beneficiary in (genesis.founder, genesis.nominee):
            with self.assertRaisesRegex(r.ContinuityRefused, "non-beneficiary"):
                r.confirm_regained_capacity(**confirm, credential=beneficiary.credential)
        with self.assertRaisesRegex(r.ContinuityRefused, "Fresh evidence"):
            r.confirm_regained_capacity(**(confirm | {"evidence": confirmation.finding.evidence_reference}),
                                        credential=confirmer.credential)
        fact = r.confirm_regained_capacity(**confirm, credential=confirmer.credential)
        self.assertEqual(fact.determiner_id, confirmer.pk)
        self.assertIsNone(capacity(genesis.founder, "EDUCATION", fixtures.database_now()),
                          "The factual confirmation alone cannot restore the Founder.")
        with self.assertRaisesRegex(r.ContinuityRefused, "Only the Founder"):
            r.restore_founder(**(restore | {"credential": genesis.nominee.credential}), finding_uuid=fact.determination_uuid)
        with self.assertRaisesRegex(IntegrityError, "R_RESTORATION_AUTHORITY_OR_EVIDENCE"), transaction.atomic():
            models.RootCapacityRestoration.objects.create(
                request_uuid=uuid4(), loss=confirmation, finding=fact, actor=genesis.nominee,
                actor_epoch=genesis.nominee.access_epoch,
                founder_office=models.ContextualRoleAssignment.objects.get(
                    membership__living_organism=lo, role_definition__code="INTEVIA_FOUNDER_STEWARD"))
        # Exercise the real S contest in an isolated branch of this one witness.
        with transaction.atomic():
            determinations.invalidate(alias="default", scope=scope, finding_id=fact.determination_uuid,
                                      mandate_id=instrument.grant.determination_uuid, credential=confirmer.credential,
                                      verifier_basis=instrument.basis.basis_uuid, evidence="fixture:assessment-disputed")
            with self.assertRaisesRegex(r.ContinuityRefused, "undisputed"):
                r.restore_founder(**restore, finding_uuid=fact.determination_uuid)
            self.assertFalse(models.RootCapacityRestoration.objects.filter(loss=confirmation).exists())
            self.assertIsNone(capacity(genesis.founder, "EDUCATION", fixtures.database_now()))
            transaction.set_rollback(True)
        before = fixtures.database_now()
        receipt = r.restore_founder(**restore, finding_uuid=fact.determination_uuid)
        self.assertEqual((receipt.actor_id, receipt.finding_id, receipt.loss_id),
                         (genesis.founder_id, fact.pk, confirmation.pk))
        self.assertEqual(r.restore_founder(**restore, finding_uuid=fact.determination_uuid).pk, receipt.pk)
        self.assertEqual(capacity(genesis.nominee, "EDUCATION", before), "ACTIVATION:" + str(activation.request_uuid))
        self.assertIsNone(capacity(genesis.nominee, "EDUCATION", receipt.recorded_at))
        self.assertEqual(capacity(genesis.founder, "EDUCATION", receipt.recorded_at),
                         "FOUNDER:" + str(receipt.founder_office_id))
        self.assertTrue(models.RootContinuityActivation.objects.filter(pk=activation.pk, envelope=activation.envelope).exists())
        self.guards()

    def test_founder_only_root_values_and_accountability(self):
        """R-07. Both replaceable values preserve predecessors and reject a beneficiary as confirmer."""
        from src.intevia.services import root_continuity as r
        lo = self.successful(support.command())
        genesis = models.RootGenesis.objects.get(organism_uuid=lo.organism_id)
        def change(setting, person, **extra):
            args = dict(credential=genesis.founder.credential, organism_uuid=lo.organism_id,
                        request_uuid=uuid4(), setting=setting, person_uuid=person.identity_id)
            return r.set_value(**(args | extra))
        first, second, new_successor = (support.continuity_person() for _ in range(3))
        at = fixtures.database_now()
        for event in ("DEATH", "INCAPACITY"):
            self.assertEqual(r.query("default", "SELECT public.r_successor(%s,%s,%s,%s)", lo.pk, event, at, at),
                             genesis.nominee_id, "The independently registered confirmer must be compared with the named successor.")
        a = change("CONFIRMER", first)
        b = change("CONFIRMER", second)
        self.assertEqual(b.predecessor_id, a.pk, "The replaced confirmer must remain in the history.")
        self.assertEqual(change("CONFIRMER", second, request_uuid=b.request_uuid).pk, b.pk)
        with self.assertRaisesRegex(r.ContinuityRefused, "different act"):
            change("CONFIRMER", first, request_uuid=b.request_uuid)
        with self.assertRaisesRegex(r.ContinuityRefused, "distinct"):
            change("EMERGENCY_STEWARD", second)
        replacement = change("EMERGENCY_STEWARD", new_successor)
        original_nomination = genesis.nominations.get(definition__code="INTEVIA_EMERGENCY_STEWARD")
        self.assertEqual(original_nomination.nominee_id, genesis.nominee_id)
        self.assertEqual(replacement.person, new_successor)
        at = fixtures.database_now()
        self.assertEqual(r.query("default", "SELECT public.r_successor(%s,'INCAPACITY',%s,%s)", lo.pk, at, at), new_successor.pk)
        self.assertEqual(r.query("default", "SELECT public.r_successor(%s,'DEATH',%s,%s)", lo.pk, at, at), genesis.nominee_id)
        with self.assertRaisesRegex(r.ContinuityRefused, "Founder Steward"):
            change("CONFIRMER", first, credential=genesis.nominee.credential)
        with self.assertRaises(DatabaseError), transaction.atomic():
            models.RootValueDecision.objects.filter(pk=b.pk).update(person=first)
        with self.assertRaisesRegex(IntegrityError, "R_VALUE_AUTHORITY_OR_PREDECESSOR"), transaction.atomic():
            models.RootValueDecision.objects.bulk_create([models.RootValueDecision(
                organism=lo, setting="CONFIRMER", person=first, actor=genesis.nominee,
                actor_epoch=genesis.nominee.access_epoch, founder_office=b.founder_office, predecessor=b,
                effective_at=fixtures.database_now(), request_uuid=uuid4())])
        with self.assertRaisesRegex(IntegrityError, "R_FOUNDER_CENSURE_ONLY"), transaction.atomic(), connection.cursor() as cursor:
            at = fixtures.database_now()
            fixtures.append_event(cursor, "core_authorityinvalidationevent", lo.founding_authority_basis_id,
                                  1, "SUSPEND", None, "SUSPENDED", genesis.founder_id,
                                  lo.founding_authority_basis_id, uuid4().hex, eff=at, occ=at, rec=at,
                                  extra={"kind": "SUSPENSION"})
        self.assertEqual(models.RootValueDecision.objects.count(), 3)
        self.assertEqual(self.fold("core_contextualroleassignment", b.founder_office_id), "ACTIVE")
        self.guards()

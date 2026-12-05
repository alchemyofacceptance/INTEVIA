"""Witness identity, authority, namespace and replay on the actual Circle birth route."""

from hashlib import sha256
from uuid import uuid4

from django.db import transaction
from django.test import TransactionTestCase

from core import models
from src.intevia.services import circle_commands as circles, organism_governance_service as governance
from src.intevia.services import root_genesis
from src.intevia.services._record_names import full_name_and_short_label
from src.intevia.services.circle_birth_messages import BirthRefused, FIXED_CLASH
from tests import root_genesis_support, test_circle_operations, test_sr_office_actions
from tests.s015_0021_support import database_now
from tests.test_law_acts import ordinary_birth


def request(lo, actor, label="River", name="River stewards"):
    return dict(credential=actor.credential, organism_uuid=lo.organism_id, circle_uuid=uuid4(),
                kind="GENERIC", name=name, short_label=label, purpose="Look after the river.",
                request_uuid=uuid4())


def counts():
    return tuple(m.objects.count() for m in (
        models.Circle, models.CircleStateEvent, models.CircleBirthDescription,
        models.CircleParticipation, models.ContextualRoleAssignment,
        models.ContextualRoleAssignmentStateEvent,
    ))


class LabelTests(TransactionTestCase):
    def refused(self, payload, code):
        before = counts()
        with self.assertRaises(BirthRefused, msg="The birth must refuse this submission.") as caught:
            circles.form(**payload)
        self.assertEqual(caught.exception.code, code, "The refusal must explain this specific boundary.")
        self.assertEqual(counts(), before, "A refusal must leave all birth and office counts unchanged.")
        return caught.exception

    def test_birth_record(self):
        """L01: the opening, first place and short label belong to one recorded birth."""
        lo, actor = ordinary_birth()
        args = request(lo, actor, "Cafe\u0301")
        circle = circles.form(**args)
        row = models.CircleBirthDescription.objects.get(circle=circle)
        place = models.CircleParticipation.objects.get(circle=circle)
        self.assertEqual((row.short_label, row.name, row.purpose, row.enterer_id,
                          row.birth_event.event_uuid, place.birth_event_id, circle.state),
                         ("Café", args["name"], args["purpose"], actor.pk,
                          args["request_uuid"], row.birth_event_id, "ACTIVE"),
                         "The submitted birth must be complete, attributed and normalised.")
        with transaction.atomic():
            pair = full_name_and_short_label(owner_id=lo.pk, cut=database_now(), circle=circle)
        self.assertEqual(pair, (args["name"], "Café"), "The admitted reader must get the recorded pair.")

    def test_replay(self):
        """L02: only the exact normalised short label replays the original birth."""
        args = request(*ordinary_birth(), label="Cafe\u0301")
        original = circles.form(**args)
        before = counts()
        replay = circles.form(**(args | {"short_label": "Café"}))
        self.assertEqual(replay.pk, original.pk, "Replay must return the original Circle.")
        self.assertEqual(counts(), before, "Replay must not create another act or place.")
        self.refused(args | {"name": None, "short_label": None}, "R62")
        for other in ("CAFÉ", "Cafe", None):
            with self.subTest(other=other):
                self.refused(args | {"short_label": other}, "R62")

    def test_case_and_accent(self):
        """L03: capitals collide but accented short labels remain distinct."""
        lo, actor = ordinary_birth()
        circles.form(**request(lo, actor, "Cafe"))
        self.refused(request(lo, actor, "CAFE"), "R53")
        other = circles.form(**request(lo, actor, "Café"))
        self.assertEqual(other.birth_description.short_label, "Café",
                         "An accent distinguishes the second short label.")

    def test_separate_organisations(self):
        """L04: an existing short label cannot block another organisation."""
        first = circles.form(**request(*ordinary_birth()))
        second = circles.form(**request(*ordinary_birth()))
        self.assertNotEqual(first.parent_organism_id, second.parent_organism_id,
                            "Each organisation must own its own River short label.")

    def test_protected_fields(self):
        """L05: an ordinary organisation cannot impersonate either official service."""
        lo, actor = ordinary_birth()
        for name, label, code in (
            ("cArE Team", "Team", "R46"), ("CARE", "Help", "R46"),
            ("The CARE Team", "Team", "R46"), ("a CaRe group", "Group", "R46"),
            ("AN care", "Friends", "R46"), ("River", "CARE-Help", "R45"),
            ("River", "caRe-2", "R45"), ("An Care Group", "Care-Group", "R49"),
            ("River", "cArE", "R45"), ("OurinTeViAteam", "Our", "R46"),
            ("Team", "OurINTEVIA", "R45"), ("Care Team", "CARE", "R49"),
        ):
            with self.subTest(name=name, label=label):
                problem = self.refused(request(lo, actor, label, name), code)
                self.assertNotIn("care", str(problem).casefold(), "Do not list protected names.")
                self.assertNotIn("intevia", str(problem).casefold(), "Do not identify protected text.")
        for name, label in (("Community Care", "Community"), ("Careers Group", "Careers"),
                            ("Pastoral Care Circle", "Pastoral")):
            with self.subTest(allowed=name):
                circle = circles.form(**request(lo, actor, label, name))
                self.assertEqual(circle.birth_description.name, name,
                                 "An ordinary name outside the exclusion must remain usable.")

    def test_qualified_root(self):
        """L06: only governed root identity lifts the two exclusions, never shape or uniqueness."""
        lo = root_genesis.execute(root_genesis_support.command())
        actor = models.RootGenesis.objects.get(organism_uuid=lo.organism_id).founder
        root_genesis_support.prepare_root_beta(lo, actor)
        for name, label in (("Care Team", "INTEVIA"), ("INTEVIA Help", "CARE"),
                            ("The CARE Team", "CaRe-Help")):
            circle = circles.form(**request(lo, actor, label, name))
            self.assertEqual(circle.birth_description.short_label, label,
                             "The governed platform root may use its own names.")
        self.refused(request(lo, actor, "care"), "R53")
        self.refused(request(lo, actor, "Bad--Label"), "R43")

    def test_no_disclosure_after_office_loss(self):
        """L07: a former Coordinator cannot replay or resolve a held short label."""
        fx = test_sr_office_actions.SROfficeActionTests()
        fx.setUp()
        args = request(fx.organism, fx.actor)
        circles.form(**args)
        office = models.ContextualRoleAssignment.objects.get(
            membership=fx.founder_member, role_definition__code="COORDINATOR", circle__isnull=True)
        fx._appoint(office.role_definition, fx._member())
        fx.roles.transition_assignment(fx._transition_command(office, "END", fx.actor))
        for payload in (args, request(fx.organism, fx.actor)):
            denial = self.refused(payload, "R59")
            self.assertIsNone(denial.suggestion, "An ended office cannot receive a correction.")
            self.assertNotIn("River", str(denial), "Do not disclose the existing Circle.")

    def test_no_cross_owner_disclosure(self):
        """L08: a foreign credential receives neither match details nor a suggestion."""
        lo, actor = ordinary_birth()
        circles.form(**request(lo, actor))
        _, outsider = ordinary_birth()
        denial = self.refused(request(lo, outsider), "R63")
        self.assertNotIn("River", str(denial), "No scoped name may leave the private refusal.")
        self.assertIsNone(denial.suggestion, "No alternative may reveal a hidden collision.")

    def test_clash_needs_another_submission(self):
        """L09: a free alternative is never recorded until explicitly resubmitted."""
        lo, actor = ordinary_birth()
        circles.form(**request(lo, actor, "Finance", "Finance Committee"))
        args = request(lo, actor, "finance", "The Finance Grants")
        first = self.refused(args, "R53")
        self.assertEqual(first.suggestion, "Finance-Grants", "Return the free next part of the name.")
        self.assertIn("‘Finance Committee’", str(first), "Resolve the admitted Circle’s full name.")
        circles.form(**(args | {"short_label": first.suggestion}))
        other = request(lo, actor, "Finance", "Finance Grants")
        self.assertEqual(self.refused(other, "R53").suggestion, "Finance-2",
                         "An occupied alternative must be passed over.")
        circles.form(**request(lo, actor, "Finance-2"))
        self.assertEqual(self.refused(other, "R53").suggestion, "Finance-3",
                         "A taken numeric suffix must never be suggested.")

    def test_fixed_first(self):
        """L10: a dormant designation already holds its fixed short label."""
        fx = test_sr_office_actions.SROfficeActionTests()
        fx.setUp()
        create_board(fx)
        refusal = self.refused(request(fx.organism, fx.actor, "board"), "R55")
        self.assertIn("Board of Trustees", str(refusal), "Resolve the admitted fixed name.")

    def test_board_second(self):
        """L11: a later Governance Circle cannot take an existing Board short label."""
        fx = test_sr_office_actions.SROfficeActionTests()
        fx.setUp()
        circles.form(**request(fx.organism, fx.actor, "Board"))
        with self.assertRaises(governance.SBGGovernanceUnavailable,
                               msg="The later Board must stop for resolution.") as refusal:
            create_board(fx)
        self.assertEqual(str(refusal.exception), FIXED_CLASH, "The conflict must be safe to relay.")
        self.assertFalse(models.Circle.objects.filter(parent_organism=fx.organism, kind="GOVERNANCE").exists(),
                         "A failed designation must leave no Board anchor.")

    def test_functional_second(self):
        """L12: a qualified functional designation cannot displace an ordinary short label."""
        fx = test_circle_operations.CircleOperationsTests()
        fx.setUp()
        fx.fx._custom_entitlement()
        circles.form(**request(fx.lo, fx.actor, "Finance"))
        target, purpose = uuid4(), "Maintain the LO accounts"
        fx.grant(target, "FORM:FINANCE:" + sha256(purpose.encode()).hexdigest())
        with self.assertRaises(circles.CircleAccessRefused,
                               msg="A later Finance designation must refuse.") as refusal:
            circles.form(**fx.args, circle_uuid=target, kind="FINANCE", purpose=purpose, request_uuid=uuid4())
        self.assertEqual(str(refusal.exception), FIXED_CLASH, "Only a fixed-label clash proves this claim.")
        self.assertFalse(models.Circle.objects.filter(circle_uuid=target).exists(),
                         "The refused designation must leave no anchor.")


def create_board(fx):
    service = governance.OrganismGovernanceService(clock=database_now, authority=fx.authority)
    key = uuid4().hex
    return service.create_governance_circle(governance.CreateGovernanceCircleCommand(
        credential=fx.actor.credential, living_organism_uuid=fx.organism.organism_id,
        request_reference="circle-create:" + key, idempotency_key=key, purpose="Oversee trustee handovers",
    ))

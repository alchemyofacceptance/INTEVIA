"""The founder can complete Birth with no Board, with or without a local Article."""

from hashlib import sha256
import json
from uuid import uuid4

from django.db import connection, transaction
from django.db.models import Max
from django.test import TransactionTestCase

from core import models
from core.organism_contract import OrganismAction as Action
from src.intevia.services import care_assistance, cq, law_acts, library_laws
from src.intevia.services import organism_application_service as gateway
from src.intevia.services import organism_formation_service as formation
from src.intevia.services.organism_application_authority import ProductionApplicationAuthorityProvider
from src.intevia.services.organism_authority import S015Authority
from tests import s015_0021_support as support
from tests.test_law_records import Document


QUESTION = "Why would you like to join?"


def request():
    key = uuid4().hex
    return dict(request_reference="birth:" + key, idempotency_key=key)


class BirthWithoutBoardTests(TransactionTestCase):
    def setUp(self):
        tag = uuid4().hex
        self.founder = support.register_test_learner(username="founder-" + tag)
        with transaction.atomic(), connection.cursor() as cursor:
            support.seed_fixture_substitute_authority(cursor, "principal-" + tag)
        now = support.database_now()
        terms = support.registration_terms_version_in_force(effective_at=now, received_at=now)
        self.user = self.founder.credential
        result = formation.OrganismFormationService(clock=support.database_now).found_living_organism(
            formation.FoundLivingOrganismCommand(
                credential=self.user, name="Teaching " + tag, purpose="Study together.", vision="Open study.",
                accepted_terms_version_uuid=terms.terms_version_uuid, **request()))
        self.lo = models.LivingOrganism.objects.get(organism_id=result.living_organism_uuid)
        self.scope = dict(credential=self.user, organism_uuid=self.lo.organism_id)
        self.gateway = gateway.OrganismApplicationService(
            authority=S015Authority(provider=ProductionApplicationAuthorityProvider()), clock=support.database_now)
        self.advance("CONCEIVING", "GERMINATING")
        self.governance = self.effect(Action.EFFECT_GOVERNANCE_CONFIGURATION, dict(
            cq_active=False, governance_enabled=False, inherit_portal_cq_settings=False,
            require_cq_to_change_lo_settings=False, require_cq_to_change_application_question=False))

    def advance(self, source, target):
        formation.OrganismPhaseAdvanceService(clock=support.database_now).advance_phase(
            formation.PhaseAdvanceCommand(credential=self.user, living_organism_uuid=self.lo.organism_id,
                                          from_phase=source, to_phase=target, **request()))

    def effect(self, action, fields, choices=None):
        def args():
            at = support.database_now()
            return dict(credential=self.user, living_organism_id=self.lo.organism_id,
                        action=action, occurred_at=at, effective_at=at, **request())
        draft = self.gateway.save_gateway_draft(gateway.GatewayDraftCommand(**args(), fields=fields))
        self.gateway.effect_gateway_version(gateway.EffectGatewayVersionCommand(
            **args(), version_uuid=draft.version_uuid, settings_choices=choices))
        return draft.version_uuid

    def choices(self):
        self.settings_id = self.effect(Action.EFFECT_APPLICATION_SETTINGS, dict(
            applications_open=False, directory_listed=False, expected_settings_uuid=None), (False, False))
        self.question_id = self.effect(Action.EFFECT_APPLICATION_QUESTION, dict(
            question_text=QUESTION, answer_format="LONG_ANSWER"))
        receipt = care_assistance.set_assistance(**self.scope, enabled=True, predecessor=None, request_uuid=uuid4())
        self.assertEqual((receipt["status"], receipt["enabled"]), ("recorded", True))

    def birth(self):
        text = "Disposable entitlement terms for the free plan."
        digest = sha256(text.encode()).hexdigest()
        policies = models.OrganismEntitlementPolicyText.objects
        version = (policies.aggregate(number=Max("policy_version"))["number"] or 0) + 1
        policies.create(policy_version=version, accepted_text=text, text_sha256=digest)
        result = formation.OrganismBirthingService(clock=support.database_now).birth_living_organism(
            formation.BirthingCommand(credential=self.user, living_organism_uuid=self.lo.organism_id,
                                      offering_choice="FREE", policy_version=version, policy_text_sha256=digest,
                                      **request()))
        body = models.LOBirthingSnapshot.objects.get(living_organism=self.lo, snapshot_uuid=result.snapshot_uuid).body
        self.assertIsNone(body["governance_constitution"])
        self.assertEqual(body["settings"], {
            "governance_configuration": f"governance-configuration-version:{self.governance}",
            "application_settings": f"application-settings-version:{self.settings_id}",
            "application_question": f"application-question-version:{self.question_id}",
        })
        self.assertFalse(models.Circle.objects.filter(parent_organism=self.lo, kind="GOVERNANCE").exists())
        self.assertFalse(cq.settings(**self.scope)["settings"]["enabled"])
        care = care_assistance.read_organisation_assistance(**self.scope)
        self.assertEqual((care["enabled"], care["choice_source"]), (True, "chosen"))

    def test_one_person_birth(self):
        """The sole Coordinator births with voting and governance off after recording the joining choices and CARE."""
        self.choices()
        self.advance("GERMINATING", "BIRTHING")
        self.birth()
        self.assertEqual(list(models.OrganismMembership.objects.filter(living_organism=self.lo)
                              .values_list("identity_id", "state")), [(self.founder.pk, "ACTIVE")])
        self.assertTrue(models.ContextualRoleAssignment.objects.filter(
            membership__living_organism=self.lo, membership__identity=self.founder, state="ACTIVE",
            role_definition__code="COORDINATOR", circle=None).exists())
        config = models.LOGovernanceConfigurationVersion.objects.get(version_uuid=self.governance)
        self.assertEqual((config.governance_enabled, config.cq_active), (False, False))
        settings = models.LOApplicationSettingsVersion.objects.get(version_uuid=self.settings_id)
        self.assertEqual((settings.applications_open, settings.directory_listed), (False, False))
        question = models.LOApplicationQuestionVersion.objects.get(living_organism=self.lo)
        self.assertEqual((question.version_uuid, question.question_text), (self.question_id, QUESTION))
        self.assertFalse([r for r in library_laws.our_laws(**self.scope)["laws"] if not r["inherited"]])
        events = models.LivingOrganismEvent.objects.filter(living_organism=self.lo).order_by("sequence")
        actions = {"PHASE_ADVANCE", "EFFECT_GOVERNANCE_CONFIGURATION", "EFFECT_APPLICATION_SETTINGS",
                   "EFFECT_APPLICATION_QUESTION", "SET_CARE_ASSISTANCE", "BIRTHING"}
        self.assertEqual(list(events.filter(action__in=actions).values_list("action", flat=True)), [
            "PHASE_ADVANCE", "EFFECT_GOVERNANCE_CONFIGURATION", "EFFECT_APPLICATION_SETTINGS",
            "EFFECT_APPLICATION_QUESTION", "SET_CARE_ASSISTANCE", "PHASE_ADVANCE", "BIRTHING"])

    def test_article_without_board(self):
        """Given a published resource, the founder can adopt title and date alone and read that Article after Birth."""
        details = {"title": "Teaching practice constitution", "adopted_or_last_changed": "2026-01-15"}
        # The standard LAW fixture supplies publication only. It is not a founder publication route.
        document = Document(self.founder, content=json.dumps(details))
        proposal = law_acts.LawProposal(organism=self.lo.organism_id, resource=document.name, proposal=uuid4(),
                                        operation="ADOPT", intent="ADOPT", law_class="ARTICLE",
                                        version=document.first.version_number)
        receipt = law_acts.OrganismLawService().adopt_law(law_acts.AdoptLawCommand(
            credential=self.user, proposal=proposal, **request()))
        self.assertEqual((receipt.status, receipt.route), ("ADOPT", "FOUNDER_CONSTITUTIVE"), receipt.message)
        self.choices()
        self.advance("GERMINATING", "BIRTHING")
        self.birth()
        article, = [r for r in library_laws.our_laws(**self.scope)["laws"] if not r["inherited"]]
        self.assertEqual((article["class_name"], article["binding"], article["decision_route"]),
                         ("ARTICLE", proposal.proposal, "FOUNDER_CONSTITUTIVE"))
        self.assertEqual(json.loads(article["content"]), details)

    def test_first_choices_in_birthing(self):
        """The founder can still record the initial joining choices and CARE after advancing to Birthing."""
        self.advance("GERMINATING", "BIRTHING")
        self.choices()
        self.birth()

"""December T1 evidence at the committed founding boundary."""
import json
from uuid import uuid4

from django.db import DatabaseError, connection, transaction
from django.test import TransactionTestCase

from core import models
from core.organism_contract import OrganismAction
from src.intevia.services import organism_formation_service as formation
from src.intevia.services.organism_authority import S015AuthorityDenied
from tests import s015_0021_support as support


class DecemberFoundingTests(TransactionTestCase):
    def test_one_founder_without_bypass(self):
        """T1: One member founds by ordinary authority with no bypass record."""
        key = uuid4().hex
        founder = support.register_test_learner(username="dec-t1-" + key)
        with transaction.atomic(), connection.cursor() as cursor:
            support.seed_fixture_substitute_authority(cursor, "dec-t1-" + key)
        at = support.database_now()
        terms = support.registration_terms_version_in_force(effective_at=at, received_at=at)
        self.assertIsNotNone(terms, "The founder needs current terms before founding.")
        request = "december:found:" + key
        try:
            result = formation.OrganismFormationService(clock=support.database_now).found_living_organism(
                formation.FoundLivingOrganismCommand(
                    credential=founder.credential, name="December school " + key,
                    purpose="Study together.", request_reference=request, idempotency_key=key,
                    accepted_terms_version_uuid=terms.terms_version_uuid,
                )
            )
        except S015AuthorityDenied as refusal:
            self.fail(f"T1: One registered founder must be able to found. INTEVIA refused the act. {refusal}")
        except DatabaseError as error:
            raise self.failureException(
                f"T1: One registered founder must be able to found. The database blocked the act "
                f"({type(error).__name__}). Check the founding guards."
            ) from None

        # Read the committed chains before any phase advance or admission.
        school = models.LivingOrganism.objects.get(organism_id=result.living_organism_uuid)
        self.assertEqual(
            (school.platform_root, school.founder_identity_id, school.state),
            (False, founder.pk, "ACTIVE"),
            "The ordinary organisation must be founded by this person.",
        )
        self.assertEqual(
            list(models.OrganismMembership.objects.filter(living_organism=school)
                 .values_list("identity_id", "state")),
            [(founder.pk, "ACTIVE")],
            "Only the founder may be a member at the founding cut.",
        )
        ref = result.authority_decision_reference
        action = OrganismAction.FOUND_LIVING_ORGANISM.value
        self.assertEqual(
            list(models.LivingOrganismEvent.objects.filter(living_organism=school)
                 .order_by("sequence").values_list(
                     "sequence", "event_uuid", "action", "actor_id", "resulting_state",
                     "authority_decision_reference", "authority_basis_id", "evidence_reference",
                 )),
            [(1, result.event_uuid, "FOUND", founder.pk, "ACTIVE", ref,
              school.founding_authority_basis_id, school.constitutional_spine_reference)],
            "The entire organisation chain must be the ordinary founding act alone.",
        )
        self.assertEqual(
            list(models.OrganismMembershipTransition.objects.filter(membership__living_organism=school)
                 .order_by("sequence").values_list(
                     "action", "resulting_state", "reason_class", "authority_decision_reference",
                 )),
            [("OPEN", "PROPOSED", "FOUNDING", ref), ("ACTIVATE", "ACTIVE", "FOUNDING", ref)],
            "The founder must enter through the two ordinary founding transitions.",
        )
        self.assertEqual(
            list(models.AuthorityDecision.objects.filter(actor=founder)
                 .values_list("decision_reference", "action", "outcome", "request_reference")),
            [(ref, action, "QUALIFIED", request)],
            "The fresh founder must have one qualified decision and no override decision.",
        )
        self.assertEqual(
            (
                list(models.EssentialCoverageRequirement.objects.filter(
                    living_organism=school, responsibility_domain_code="GOVERNANCE",
                ).values_list("roster_version", "qualifying_role_code", "minimum_active_occupants")),
                list(models.CoverageAssessment.objects.filter(case__living_organism=school)
                     .values_list("roster_version", "result", "authority_decision_reference")),
            ),
            ([(1, "COORDINATOR", 1)], [(1, "SATISFIED", ref)]),
            "T1: One Coordinator must satisfy the school's sole governance requirement under the "
            "founding decision. A higher minimum with a waiver would hide a bypass.",
        )
        decision = models.AuthorityDecision.objects.get(decision_reference=ref)
        self.assertEqual(
            list(models.OrganismCommandReceipt.objects.filter(actor=founder)
                 .values_list("action", "idempotency_key", "authority_decision_reference", "lineage_reference")),
            [(action, key, ref, result.lineage_reference)],
            "There must be one founding receipt and no second receipt for a bypass.",
        )
        registration = models.LearnerRegistration.objects.get(identity=founder)
        acceptances = list(models.PlatformTermsAcceptance.objects.filter(
            subject_reference=f"living-organism:{school.organism_id}",
            acceptance_kind="FOUNDING", accepted_by_identity=founder, terms_version=terms,
        ))
        self.assertEqual(
            len(acceptances), 1,
            "T1: The founder must have exactly one acceptance of the founding terms for this school.",
        )
        accepted = acceptances[0]
        rule = f"platform-terms-version:{terms.terms_version_uuid}#founding"
        evidence = f"platform-terms-acceptance:{accepted.acceptance_uuid}"
        basis = school.founding_authority_basis
        self.assertEqual(
            (basis.authority_class, basis.issuer_id, basis.instrument_reference, basis.evidence_reference),
            ("FOUNDING", founder.pk, rule, evidence),
            "The founding basis must cite this founder’s acceptance of the current terms.",
        )
        self.assertEqual(
            decision.target,
            {"action": action, "founder_identity_uuid": str(founder.identity_id),
             "proposed_organism_uuid": str(school.organism_id),
             "founding_rule_reference": rule, "instrument_references": []},
            "The request must contain only the ordinary founding target, without an exception.",
        )
        self.assertTrue(
            (decision.authority_reference or "").startswith("s015a1:"),
            "The decision must carry the recorded founding authority.",
        )
        self.assertEqual(
            json.loads(decision.authority_reference.removeprefix("s015a1:")),
            {"kind": "FOUNDING", "registration": f"learner-registration:{registration.registration_uuid}",
             "rule": rule, "terms": evidence},
            "Only registration and the accepted founding rule may justify this decision.",
        )
        receipt = models.OrganismCommandReceipt.objects.get(actor=founder)
        self.assertEqual(
            receipt.result_payload,
            {"living_organism_uuid": str(school.organism_id), "event_uuid": str(result.event_uuid),
             "lineage_reference": result.lineage_reference,
             "authority_reference": decision.authority_reference, "authority_decision_reference": ref},
            "The saved receipt must contain exactly the ordinary founding result, without a bypass.",
        )

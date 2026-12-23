"""Founding settings that are saved first and put in force second, so a stop between the two is resumed, not repeated."""

from core import models
from core.organism_contract import OrganismAction as Action
from src.intevia.services import organism_application_service as applications
from src.intevia.services.clock import database_now
from src.intevia.services.organism_application_authority import ProductionApplicationAuthorityProvider
from src.intevia.services.organism_authority import S015Authority

# The record names a version put in force by this reference on the organisation's own event.
KINDS = {
    Action.EFFECT_GOVERNANCE_CONFIGURATION: (models.LOGovernanceConfigurationVersion, "governance-configuration-version:"),
    Action.EFFECT_APPLICATION_SETTINGS: (models.LOApplicationSettingsVersion, "application-settings-version:"),
    Action.EFFECT_APPLICATION_QUESTION: (models.LOApplicationQuestionVersion, "application-question-version:"),
}


# The plan's own row shares the joining table. It is the agreement to a plan, not a joining choice.
_NOT_A_CHOICE = {Action.EFFECT_APPLICATION_SETTINGS: {"entitlement_choice__isnull": False}}


def _references(organisation, action):
    return set(models.LivingOrganismEvent.objects.filter(
        living_organism=organisation, action=action.value).values_list("evidence_reference", flat=True))


def in_force(organisation, action):
    """The newest version of this setting that the record shows in force, or None."""
    model, prefix = KINDS[action]
    newest = models.LivingOrganismEvent.objects.filter(
        living_organism=organisation, action=action.value, evidence_reference__startswith=prefix,
    ).order_by("-sequence").values_list("evidence_reference", flat=True).first()
    if newest is None:
        return None
    return model.objects.filter(living_organism=organisation, version_uuid=newest[len(prefix):]).first()


def pending(organisation, action):
    """The newest saved version that no event has put in force: what a stopped step left behind, or None."""
    model, prefix = KINDS[action]
    used = _references(organisation, action)
    saved = model.objects.filter(living_organism=organisation)
    if action in _NOT_A_CHOICE:
        saved = saved.exclude(**_NOT_A_CHOICE[action])
    for version in saved.order_by("-pk"):
        if prefix + str(version.version_uuid) not in used:
            return version
    return None


def put_in_force(request, organisation, action, key, step, fields, *, label="", confirm=None):
    """Put this setting in force once. A version saved by a stopped step is finished; no second one is saved.

    Returns the version in force. ``confirm`` gives the joining setting's pair of choices from the version itself.
    """
    current = in_force(organisation, action)
    if current is not None:
        return current
    gateway = applications.OrganismApplicationService(
        authority=S015Authority(provider=ProductionApplicationAuthorityProvider()), clock=database_now)
    tail = ":" + label if label else ""

    def command(part):
        at = database_now()
        return dict(credential=request.user, living_organism_id=organisation.organism_id, action=action,
                    occurred_at=at, effective_at=at, request_reference=f"birth:{key}:{step}-{part}{tail}",
                    idempotency_key=f"{key}:{step}-{part}")

    version = pending(organisation, action)
    if version is None:
        saved = gateway.save_gateway_draft(applications.GatewayDraftCommand(**command("DRAFT"), fields=fields))
        version = KINDS[action][0].objects.get(living_organism=organisation, version_uuid=saved.version_uuid)
    gateway.effect_gateway_version(applications.EffectGatewayVersionCommand(
        **command("EFFECT"), version_uuid=version.version_uuid,
        settings_choices=confirm(version) if confirm else None))
    return version

"""Prepare Birthing, rehearse the mixed root inventory and recover authorised receipts."""
from contextlib import contextmanager
from dataclasses import dataclass
import logging
import re
from uuid import UUID, uuid4, uuid5
from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import IntegrityError, connections
from src.intevia.services.organism_command_support import _canonical_uuid
from src.intevia.services.organism_entitlement_service import check_allowance
from core import models
from core.organism_contract import OrganismAction
from src.intevia.services import circle_commands as circles
from src.intevia.services import organism_application_service as applications
from src.intevia.services.organism_authority import S015Authority
from src.intevia.services.organism_application_authority import ProductionApplicationAuthorityProvider
from src.intevia.services.organism_formation_service import (
    OrganismPhaseAdvanceService,PhaseAdvanceCommand,OrganismBirthingService,BirthingCommand)

INVENTORY=(
 ('INTEVIA Education','Accept other organisations’ courses for public availability, release by release, without implying accreditation.'),
 ('INTEVIA Library','Accept library resources for public availability; translation activities sit here.'),
 ('INTEVIA Support','Handle support requests, escalated moderation, help requests, and questions and suggestions about INTEVIA, particularly during testing.'),
 ('INTEVIA Relationships','Handle subscription questions, trial extensions and external sales enquiries; share fundraising with Finance and community work with Marketing and Communications.'),
 ('INTEVIA Operations','Carry out operational work, including procurement and facilities.'),
 ('INTEVIA People','Human resources for INTEVIA.'),
 ('INTEVIA Finance','Accounts, budgets, payments, subscription income, grants and funding records; share fundraising with Relationships.'),
 ('INTEVIA Legal and Compliance','Contracts, terms, privacy and data protection, trademarks, regulatory filings and risk; the Privacy Coordinator works here.'),
 ('INTEVIA Technology','Build and run the platform: product, releases, IT and security.'),
 ('INTEVIA Marketing and Communications','Brand, public communication, newsletters and launches; share community work with Relationships.'),
)

# C1-756 reserves Finance and Operations for the special Circle route.
SHORT_LABELS = {
    "INTEVIA Education": "Education",
    "INTEVIA Library": "Library",
    "INTEVIA Support": "Support",
    "INTEVIA Relationships": "Relationships",
    "INTEVIA People": "People",
    "INTEVIA Legal and Compliance": "Legal",
    "INTEVIA Technology": "Technology",
    "INTEVIA Marketing and Communications": "Marketing",
}


def now(alias='default'):
    """Return the database statement clock on alias.

    Reads public.intevia_clock_statement() once.
    """
    with connections[alias].cursor() as cursor:
        cursor.execute('SELECT public.intevia_clock_statement()')
        return cursor.fetchone()[0]


def _founder(alias,lo,actor,at):
    """Check the platform root's founder, then call lo_source.

    Refuse via circles.unavailable if lo is not the platform
    root or fails qualified_root at the cut. Then refuse the
    same way unless any RootGenesis row on alias names actor as
    founder of this organisation; that test has no time cut.
    After both, call lo_source with alias, lo, its UUID,
    R:ROOT_CIRCLES, actor and the cut. Return None when that
    call succeeds.
    """
    if not lo.platform_root or not circles.qualified_root(alias,lo,at):
        circles.unavailable()
    if not models.RootGenesis.objects.using(alias).filter(organism_uuid=lo.organism_id,founder=actor).exists():
        circles.unavailable()
    circles.lo_source(alias,lo,lo.organism_id,'R:ROOT_CIRCLES',actor,at)


@dataclass(frozen=True)
class RootBirthingInputs:
    """Explicit ordinary settings/election inputs; no product defaults or fabricated acceptance."""
    governance: dict
    application_settings: dict
    application_question: dict
    offering_choice: str
    policy_version: int
    policy_text_sha256: str


def prepare_birthing(*,credential,organism_uuid,inputs:RootBirthingInputs,alias='default'):
    """Compose existing commands for a fresh alpha foundation, each with its own receipt.

    These are separate committed governed acts. On failure their recorded progress
    remains; resume through the ordinary commands using their receipts. This helper
    does not claim all GENESIS phases are one database transaction. No package grant
    or fictional terms record is written here. The caller supplies accepted policy.
    """
    if type(inputs) is not RootBirthingInputs:raise TypeError('RootBirthingInputs required')
    with circles.command_context(alias,credential,organism_uuid,require_member=True) as (lo,actor,at):
        _founder(alias,lo,actor,at)
        if models.LivingOrganismEvent.objects.using(alias).filter(living_organism=lo,action__in=('PHASE_ADVANCE','BIRTHING')).exists():
            raise circles.CircleAccessRefused('This preparation already has recorded progress. Resume its ordinary governed commands; do not repeat fresh preparation.')
    clock=lambda:now(alias)
    phases=OrganismPhaseAdvanceService(clock=clock,database_alias=alias)
    def phase(source,target):
        """Submit a GENESIS phase advance and return its result.

        Pass source and target with this credential and
        organisation. Use a fresh UUID4 hex string as the
        idempotency key and append it to 'r-phase:' for the
        request reference. Each call supplies a new key.
        """
        key=uuid4().hex
        return phases.advance_phase(PhaseAdvanceCommand(credential=credential,living_organism_uuid=organism_uuid,
            from_phase=source,to_phase=target,request_reference='r-phase:'+key,idempotency_key=key))
    phase('CONCEIVING','GERMINATING')
    authority=S015Authority(provider=ProductionApplicationAuthorityProvider(database_alias=alias),database_alias=alias)
    gateway=applications.OrganismApplicationService(authority=authority,clock=clock,database_alias=alias)
    for action,fields in ((OrganismAction.EFFECT_GOVERNANCE_CONFIGURATION,inputs.governance),
                         (OrganismAction.EFFECT_APPLICATION_SETTINGS,inputs.application_settings),
                         (OrganismAction.EFFECT_APPLICATION_QUESTION,inputs.application_question)):
        at=clock();key=uuid4().hex
        draft=gateway.save_gateway_draft(applications.GatewayDraftCommand(credential=credential,living_organism_id=organism_uuid,
            action=action,fields=fields,request_reference='r-draft:'+key,idempotency_key=key,occurred_at=at,effective_at=at))
        at=clock();key=uuid4().hex
        gateway.effect_gateway_version(applications.EffectGatewayVersionCommand(credential=credential,living_organism_id=organism_uuid,
            action=action,version_uuid=draft.version_uuid,request_reference='r-effect:'+key,idempotency_key=key,occurred_at=at,effective_at=at))
    phase('GERMINATING','BIRTHING')
    key=uuid4().hex
    return OrganismBirthingService(clock=clock,database_alias=alias).birth_living_organism(BirthingCommand(
        credential=credential,living_organism_uuid=organism_uuid,request_reference='r-birthing:'+key,idempotency_key=key,
        offering_choice=inputs.offering_choice,policy_version=inputs.policy_version,policy_text_sha256=inputs.policy_text_sha256))


_SPECIAL_SLOTS = {"INTEVIA Operations": "OPERATIONS", "INTEVIA Finance": "FINANCE"}


def _receipt(alias, lo, actor, at, key):
    _founder(alias, lo, actor, at)
    prior = models.RootCircleBatch.objects.using(alias).filter(living_organism=lo).first()
    if prior is not None:
        if prior.enterer_id != actor.pk:
            circles.unavailable()
        if prior.batch_uuid != key:
            raise circles.CircleAccessRefused("The initial Circle inventory is already recorded.")
    return prior


def _binding(organism_uuid, request_uuid):
    try:
        owner = models.LivingOrganism._meta.get_field("organism_id").to_python(organism_uuid)
        if owner is None:
            circles._circle_unavailable()
        return owner, _canonical_uuid(request_uuid, "request_uuid")
    except (ValidationError, ValueError, TypeError, AttributeError):
        circles._circle_unavailable()


@contextmanager
def _inventory(alias, credential, organism_uuid, request_uuid):
    owner, key = _binding(organism_uuid, request_uuid)
    try:
        with circles.command_context(alias, credential, owner, require_member=True) as (lo, actor, at):
            prior = _receipt(alias, lo, actor, at, key)
            yield lo, actor, at, key, prior
    except (circles.BirthRefused, circles.S015EntitlementTechnicalFailure) as error:
        circles._circle_unavailable(error)
    except circles.CircleAccessRefused as error:
        if str(error) == circles._UNAVAILABLE and not getattr(error, "code", None):
            circles._circle_unavailable(error)
        raise
    except IntegrityError as error:
        if circles._authority_lost(error, batch=True):
            circles._circle_unavailable(error)
        cause = error.__cause__
        reason = getattr(getattr(cause, "diag", None), "message_primary", None)
        if getattr(cause, "sqlstate", None) == "23514" and reason in {
            "R_ROOT_CIRCLE_BATCH_INCOMPLETE", "R_ROOT_CIRCLE_BATCH_INVENTORY", "U4_LABEL_INVENTORY",
        }:
            logging.getLogger(__name__).error("U4I_BATCH_CONSTRUCTION (%s)", reason)
        raise


def inventory_receipt(*, credential, organism_uuid, request_uuid: UUID, alias="default"):
    with _inventory(alias, credential, organism_uuid, request_uuid) as (_, _, _, _, prior):
        return prior


def _rehearsal(alias):
    # BR remains held, including on the kept Alpha. Do not take a caller's
    # flag as permission. Match the test backend and the actual connection.
    db = connections[alias]
    name = db.settings_dict.get("NAME")
    if db.settings_dict.get("S015_TEST_ROUTE") != "LIVING_ORGANISM_TEST_LIFECYCLE":
        return False
    if type(name) is not str or not re.fullmatch(r"test_intevia_living_organism_[a-z0-9_]+", name):
        return False
    with db.cursor() as cur:
        cur.execute("SELECT current_database()")
        return cur.fetchone() == (name,)


def _preflight(alias, lo, at):
    if not _rehearsal(alias):
        message = (
            "INTEVIA's own Circles can't be set up yet. "
            "Two of them, Finance and Operations, need the special Circle route, "
            "which is still being built. Nothing was recorded. "
            "Set up INTEVIA's Circles once that route is in place."
        )
        address = (getattr(settings, "INTEVIA_SUPPORT_ADDRESS", "") or "").strip()
        if address:
            message += f" If you need help, contact INTEVIA Support at {address}."
        raise circles.CircleAccessRefused(message)
    if not models.LivingOrganismEvent.objects.using(alias).filter(
        living_organism=lo, action="BIRTHING", effective_at__lte=at, recorded_at__lte=at,
    ).exists():
        circles.unavailable()
    if check_allowance(lo.organism_id, "circles", 10, at, database_alias=alias).status != "within":
        circles.unavailable()
    with connections[alias].cursor() as cur:
        cur.execute("SELECT public.u4i_unvoted(%s,%s,%s)", [lo.pk, at, at])
        if cur.fetchone() != (True,):
            circles.unavailable()


def _open_inventory(alias, lo, actor, key):
    entries = []
    for name, purpose in INVENTORY:
        if name in _SPECIAL_SLOTS:
            circle = circles._form_locked(
                alias, actor.credential, lo, actor, circles.database_now(alias),
                uuid5(lo.organism_id, "R:initial:" + name), _SPECIAL_SLOTS[name], purpose,
                uuid5(key, name), None, None, False, root_batch=key,
            )
        else:
            circle = circles._root_ordinary(alias, lo, actor, key, name)
        entries.append({"name": name, "circle_uuid": str(circle.circle_uuid)})
    return entries


def _record_inventory(alias, lo, actor, key, entries):
    receipt = models.RootCircleBatch.objects.using(alias).create(
        batch_uuid=key, living_organism=lo, enterer=actor, circles=entries, effective_at=circles.database_now(alias),
    )
    # Both special openings require this receipt. Flush only after its two
    # checks have passed. This command owns the outer transaction.
    with connections[alias].cursor() as cur:
        cur.execute("SET CONSTRAINTS ALL IMMEDIATE")
    receipt.refresh_from_db(using=alias)
    return receipt


def birth_inventory(*, credential, organism_uuid, request_uuid: UUID, alias="default"):
    db = connections[alias]
    if db.in_atomic_block or not db.get_autocommit():
        raise circles.CircleAccessRefused("Call birth_inventory outside an existing transaction so it can commit the batch.")
    with _inventory(alias, credential, organism_uuid, request_uuid) as (lo, actor, at, key, prior):
        if prior is not None:
            return prior
        _preflight(alias, lo, at)
        entries = _open_inventory(alias, lo, actor, key)
        return _record_inventory(alias, lo, actor, key, entries)

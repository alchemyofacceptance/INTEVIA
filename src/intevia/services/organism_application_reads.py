"""Read an LO application and its history for its permitted audience.

OrganismApplicationReader returns an ApplicationView and lineage
HistoryRows only to a reader whose Identity is active and who is
the applicant or a current Coordinator of the application's LO.
Each read uses the database's present time for the audience check.
_present_application_audiences decides that audience; the command
support module's replay viewer also uses it. Nothing here writes.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from django.db import connections
from django.db.models import Exists, OuterRef

from core.models import (
    Application,
    ContextualRoleAssignment,
    Identity,
    IdentityTransition,
)
from src.intevia.services.organism_application_service import (
    S015ApplicationNotFound,
    S015ApplicationRefused,
)
from src.intevia.services.organism_role_service import OrganismRoleService


_MY_APPLICATION_STATUS = """CASE
                         WHEN d.id IS NOT NULL AND w.id IS NOT NULL THEN 'INVALID'
                         WHEN w.effective_at <= p.moment AND w.recorded_at <= p.moment THEN 'WITHDRAWN'
                         WHEN d.effective_at <= p.moment AND d.recorded_at <= p.moment THEN d.outcome
                         WHEN e.route IS NULL THEN 'WAITING'
                         WHEN e.route = 'LO_AUTOMATIC' THEN 'PENDING'
                         WHEN e.route <> 'LO_CSA' THEN 'UNAVAILABLE'
                         WHEN c.id IS NULL OR ending.id IS NOT NULL
                           OR public.s015_fold_effective_state(
                               'core_livingorganism', lo.id, p.moment, p.moment) = 'CLOSED'
                           OR public.c3_pin_valid(p.id, e.settings_basis, e.deciding_party_id) IS NOT TRUE
                           OR public.c3_act_problem(c, p.moment, p.moment) IS NOT NULL THEN 'HELD'
                         ELSE 'CLAIMED'
                       END"""

_MY_APPLICATION_JOINS = """JOIN public.core_livingorganism lo ON lo.id = p.living_organism_id
                LEFT JOIN public.core_lofoundingcontentversion label
                    ON label.living_organism_id = lo.id AND label.version = 1
                LEFT JOIN public.core_applicationdecision d ON d.application_id = p.id
                LEFT JOIN public.core_applicationwithdrawal w ON w.application_id = p.id
                LEFT JOIN LATERAL (
                    SELECT eng.route, eng.engagement_reference, eng.settings_basis, eng.deciding_party_id,
                           eng.recorded_at, eng.effective_at
                    FROM public.core_applicationengagement eng
                    WHERE eng.application_id = p.id AND eng.effective_at <= p.moment
                      AND eng.recorded_at <= p.moment
                    ORDER BY eng.engagement_ordinal DESC LIMIT 1
                ) e ON TRUE
                LEFT JOIN public.core_csaassignment c
                    ON c.application_id = p.id AND c.assignment_uuid::text = e.engagement_reference
                   AND c.effective_at <= p.moment AND c.recorded_at <= p.moment
                LEFT JOIN public.core_csaassignmentend ending
                    ON ending.assignment_id = c.id AND ending.effective_at <= p.moment
                   AND ending.recorded_at <= p.moment"""


@dataclass(frozen=True)
class ActorRef:
    """A person named in a read, as the reader is shown them.

    identity_id is the Identity's primary key, or None where the record
    names no person. resolution is RESOLVED (display_name is the
    person's present resolved name), SEVERED (the resolution was removed
    and the identity recorded as severed; no name), NO_RESOLUTION (no
    resolution row; no name) or NOT_A_PERSON (no identity; no name).
    """
    identity_id: int | None
    resolution: str
    display_name: str | None


@dataclass(frozen=True)
class ApplicationView:
    """An application as it can be shown at the time of reading.

    Includes the application UUID, the organisation's primary key,
    the predecessor UUID if present, the settings and question
    version UUIDs, the question text and answer format, and the
    effective and recorded times.

    The applicant's ActorRef reflects current name resolution,
    including severance. The answer is None if the final query sees
    any withdrawal for this application. Otherwise it is the stored
    answer. The view carries no status. Use read_application_history
    for lineage events.
    """
    application_uuid: UUID
    living_organism_id: int
    applicant: ActorRef
    predecessor_application_uuid: UUID | None
    settings_version_uuid: UUID
    question_version_uuid: UUID
    question_text: str
    answer_format: str
    answer: str | None
    effective_at: datetime
    recorded_at: datetime


@dataclass(frozen=True)
class HistoryRow:
    """One event of the application's lineage, as recorded.

    sequence, action, prior_state, resulting_state, actor_state,
    actor_capacity, entry_mode, authority_decision_reference,
    evidence_reference, effective_at and recorded_at are stored values.
    actor, enterer and composer are ActorRefs resolved from the event's
    identity columns; a null column gives NOT_A_PERSON. actor_id names
    a person only for PARTY; a LIVING_ORGANISM actor has no person id.
    References are returned as text and are not followed.
    """
    sequence: int
    action: str
    prior_state: str | None
    resulting_state: str
    actor_state: str
    actor: ActorRef
    actor_capacity: str
    entry_mode: str
    enterer: ActorRef
    composer: ActorRef
    authority_decision_reference: str | None
    evidence_reference: str | None
    effective_at: datetime
    recorded_at: datetime


def _identity_states(alias, identity_pk, at):
    return (IdentityTransition.objects.using(alias)
            .filter(identity_id=identity_pk, occurred_at__lte=at)
            .order_by("-occurred_at", "-pk").values_list("resulting_state", flat=True))


def _present_application_audiences(
    *, application: Application | None, reader: Identity, organism_pk: int,
    at: datetime, database_alias: str,
) -> tuple[bool, bool, bool]:
    """Return (identity_active, applicant, processing) for reader at at.

    Expects reader to be the caller's established Identity. Activity
    uses reader.pk; audience matches use reader.identity_id. This
    helper does not authenticate the caller or revalidate that pair.

    identity_active: the latest IdentityTransition for reader.pk with
    occurred_at no later than at, ordered by occurred_at then primary
    key, has resulting_state Identity.AccessState.ACTIVE. If absent
    or not ACTIVE, return (False, False, False) without further reads.
    There is no recorded-time cut.

    applicant: application is given and its applicant Identity's UUID
    equals reader.identity_id. Return (True, True, False) immediately:
    an applicant is never also processing, even when a Coordinator.

    processing: an ACTIVE membership in the LO named by organism_pk
    has an LO-scope COORDINATOR assignment in effect at the supplied
    effective and knowledge cut.

    With application None, applicant is False. Reads only; database
    and term-evaluation errors propagate. Used by _authorise_read and
    the command support module's _viewer_has_audience.
    """
    latest_state = _identity_states(database_alias, reader.pk, at).first()
    if latest_state != Identity.AccessState.ACTIVE:
        return False, False, False
    if application is not None:
        applicant_identity_id = Identity.objects.using(database_alias).filter(
            pk=application.applicant_id,
        ).values_list("identity_id", flat=True).first()
        if applicant_identity_id == reader.identity_id:
            return True, True, False

    offices = ContextualRoleAssignment.objects.using(database_alias).filter(
        membership__identity__identity_id=reader.identity_id,
        membership__living_organism_id=organism_pk,
        membership__state="ACTIVE",
        role_definition__code="COORDINATOR",
        role_definition__scope="LIVING_ORGANISM",
    )
    from src.intevia.services.organism_role_service import assignment_in_effect

    for office in offices:
        if assignment_in_effect(office, at, known_at=at, database_alias=database_alias):
            return True, False, True
    return True, False, False


class OrganismApplicationReader:
    """Read applications and routes for an established identity.

    The caller supplies the reader's identity. This class does not
    authenticate the caller. It reads on the configured database
    alias, uses the database clock and writes nothing to the
    database.

    Application detail, history and the individual authority hold
    check the ordinary audience after finding the application.
    Detail repeats that check before reading the answer. The
    personal reads check the account and restrict the search to the
    reader's own applications. The account check matches the
    identity key and UUID, credential and access epoch. It requires
    an active credential, active access state and an active latest
    identity transition.

    The queue checks processing access before and after reading.
    Directory and target reads check the account and registration.
    Candidate offices check the account and registration, then
    keep only offices with processing access now.
    Availability and link issuance also require processing access.
    The checks repeated before return depend on the method and
    whether it returns early.

    read_my_application checks the account once, then hands over
    to read_application for the audience checks, the isolation
    check and the final answer read.

    read_application and the reads that start with
    _discovery_account (directory, apply target, availability,
    link issuance and candidate offices) require read committed or
    read uncommitted isolation. read_my_applications and the queue
    do not check the isolation level.
    """
    def __init__(self, *, authority, clock, database_alias: str = "default"):
        """Keep the authority, the clock and the database alias.

        Neither the authority nor the clock is used by the reads:
        _present_application_audiences decides the audience, and the time
        is the database's.
        """
        self._authority = authority
        self._clock = clock
        self._alias = database_alias

    def read_application(self, application_uuid: UUID, reader: Identity) -> ApplicationView:
        """Return the application with its answer read last.

        Look up the UUID without the answer. An unknown application
        raises S015ApplicationNotFound before the audience check. At the
        database time the reader must be active and either the applicant
        or a current Organisation Coordinator there.

        Read only the predecessor's UUID, without checking its audience.
        Read the settings and question versions and resolve the
        applicant. Require read committed or read uncommitted isolation.
        Check the audience again at a fresh database time.

        The last query matches the application and the reader's identity
        primary key and UUID. It returns None for the answer if it sees
        any withdrawal, regardless of effective time. Otherwise it
        returns the stored answer. It does not check office or account
        state again. Failed audience or isolation checks and a missing
        final row raise S015ApplicationRefused.
        """
        application = self._application(application_uuid)
        at = self._database_time()
        self._authorise_read(application, reader, at)

        predecessor_uuid = None
        if application.predecessor_reference_id is not None:
            predecessor_uuid = (
                Application.objects.using(self._alias)
                .filter(pk=application.predecessor_reference_id)
                .values_list("application_uuid", flat=True)
                .first()
            )
        question = application.question_version
        settings = application.settings_version
        applicant = self._actor_ref(application.applicant_id)
        self._require_current_snapshot()
        self._authorise_read(application, reader, self._database_time())
        # Keep this read last so a withdrawal during preparation hides the reason.
        answer = self._visible_answer(application, reader)
        return ApplicationView(
            application_uuid=application.application_uuid,
            living_organism_id=application.living_organism_id,
            applicant=applicant,
            predecessor_application_uuid=predecessor_uuid,
            settings_version_uuid=settings.version_uuid,
            question_version_uuid=question.version_uuid,
            question_text=question.question_text,
            answer_format=question.answer_format,
            answer=answer,
            effective_at=application.effective_at,
            recorded_at=application.recorded_at,
        )

    def _require_current_snapshot(self) -> None:
        with connections[self._alias].cursor() as cursor:
            cursor.execute("SHOW transaction_isolation")
            level = cursor.fetchone()[0]
        if level not in ("read committed", "read uncommitted"):
            raise S015ApplicationRefused("This read needs current records. Run it outside a fixed-snapshot transaction.")

    def _visible_answer(self, application: Application, reader: Identity) -> str | None:
        with connections[self._alias].cursor() as cursor:
            cursor.execute(
                """
                SELECT CASE WHEN EXISTS (
                    SELECT 1 FROM public.core_applicationwithdrawal w
                    WHERE w.application_id = a.id
                ) THEN NULL ELSE a.answer END
                FROM public.core_application a
                JOIN public.core_identity person ON person.id = %s AND person.identity_id = %s
                WHERE a.id = %s
                """,
                [reader.pk, reader.identity_id, application.pk],
            )
            row = cursor.fetchone()
        if row is None:
            raise S015ApplicationRefused("S3FU read refused: current access could not be established")
        return row[0]

    def read_authority_hold(self, application_uuid: UUID, reader: Identity):
        """Read the current case hold at the ordinary application audience. Never disclose conflict evidence."""
        from src.intevia.services import authority_lifecycle as lifecycle

        application = self._application(application_uuid)
        now = self._database_time()
        self._authorise_read(application, reader, now)
        return lifecycle.held_at(self._alias, application, now)

    def governance_holds(self, organism_pk: int, reader: Identity):
        """The existing processing audience can pick up this LO's preserved work. No new recipient or grant."""
        from src.intevia.services import authority_lifecycle as lifecycle
        from src.intevia.services.organism_application_service import S015ApplicationRefused

        now = self._database_time()
        _, _, processing = _present_application_audiences(
            application=None, reader=reader, organism_pk=organism_pk, at=now, database_alias=self._alias)
        if not processing:
            raise S015ApplicationRefused("Access to this organisation's application processing is required.")
        applications = Application.objects.using(self._alias).filter(
            living_organism_id=organism_pk, decision__isnull=True, withdrawal__isnull=True,
            engagements__engagement_ordinal=1, engagements__route="LO_CSA").order_by("pk")
        holds = []
        for application in applications:
            can_process = lifecycle.scalar(self._alias, """
                SELECT EXISTS(SELECT FROM public.core_contextualroleassignment a
                JOIN public.core_organismmembership m ON m.id=a.membership_id
                WHERE m.identity_id=%s AND m.living_organism_id=%s
                AND public.c3_seat(%s,a.id,m.identity_id,%s,%s))
            """, [reader.pk, organism_pk, application.pk, now, now])
            if can_process:
                hold = lifecycle.held_at(self._alias, application, now)
                if hold is not None:
                    holds.append(hold)
        return tuple(holds)

    def read_application_history(
        self, application_uuid: UUID, reader: Identity,
    ) -> tuple[HistoryRow, ...]:
        """Return the application's lineage events for reader, in sequence
        order.

        Finds the application and authorises the reader as read_application
        does (the unknown-UUID refusal comes first). Then reads every event
        of the application's lineage by raw SQL, ordered by sequence, with
        no time or state filter, and returns one HistoryRow per event; the
        actor, enterer and composer are resolved by _actor_ref. Nothing is
        written.
        """
        application = self._application(application_uuid)
        at = self._database_time()
        self._authorise_read(application, reader, at)
        with connections[self._alias].cursor() as cursor:
            cursor.execute(
                "SELECT e.sequence, e.action, e.prior_state, e.resulting_state, e.actor_id, e.actor_state, e.actor_capacity, "
                "e.entry_mode, e.enterer_identity_id, e.composer_identity_id, e.authority_decision_reference, "
                "e.evidence_reference, e.effective_at, e.recorded_at "
                "FROM public.core_applicationlineageevent e "
                "JOIN public.core_applicationlineage l ON l.id = e.application_lineage_id "
                "WHERE l.application_id = %s "
                "ORDER BY e.sequence",
                [application.pk],
            )
            events = cursor.fetchall()
        return tuple(
            HistoryRow(
                sequence=row[0],
                action=row[1],
                prior_state=row[2],
                resulting_state=row[3],
                actor_state=row[5],
                actor=self._actor_ref(row[4]),
                actor_capacity=row[6],
                entry_mode=row[7],
                enterer=self._actor_ref(row[8]),
                composer=self._actor_ref(row[9]),
                authority_decision_reference=row[10],
                evidence_reference=row[11],
                effective_at=row[12],
                recorded_at=row[13],
            )
            for row in events
        )

    def _authorise_read(self, application: Application, reader: Identity, at: datetime) -> None:
        """Return if reader may read application at at; otherwise raise
        S015ApplicationRefused.

        Uses _present_application_audiences for the application's LO.
        Refuses with "S3FU read refused: reader not active" when the
        reader's identity is not ACTIVE at at. An active reader who is
        neither the applicant nor a current Coordinator of that LO is
        refused with "S3FU read refused: not in the application's
        audience".
        """
        identity_active, applicant, processing = _present_application_audiences(
            application=application,
            reader=reader,
            organism_pk=application.living_organism_id,
            at=at,
            database_alias=self._alias,
        )
        if not identity_active:
            raise S015ApplicationRefused("S3FU read refused: reader not active")
        if applicant or processing:
            return
        raise S015ApplicationRefused("S3FU read refused: not in the application's audience")

    def _application(self, application_uuid: UUID) -> Application:
        """Return the Application with application_uuid, or raise
        S015ApplicationNotFound "application not found".
        """
        application = (
            Application.objects.using(self._alias)
            .defer("answer")
            .filter(application_uuid=application_uuid)
            .first()
        )
        if application is None:
            raise S015ApplicationNotFound("application not found")
        return application

    def _database_time(self) -> datetime:
        """Read and return public.intevia_clock_instant() from this reader's database alias.

        Executes a new clock query on each call. Does not use the injected
        clock or enforce increasing values between calls. Writes nothing.
        """
        with connections[self._alias].cursor() as cursor:
            cursor.execute("SELECT public.intevia_clock_instant()")
            return cursor.fetchone()[0]

    def _actor_ref(self, identity_id: int | None) -> ActorRef:
        """Resolve an Identity primary key to an ActorRef.

        None gives NOT_A_PERSON with no name, without a query. Otherwise
        check core_identityresolutionsevered first: a row gives SEVERED
        with no name. If not severed, a core_identityresolution row gives
        RESOLVED with its display_name; no row gives NO_RESOLUTION.
        All non-null cases retain the supplied Identity primary key.

        The name is the current resolution, not the name at the event's
        time. This helper performs no audience check. It reads on this
        reader's database alias, writes nothing and lets read errors
        propagate.
        """
        if identity_id is None:
            return ActorRef(None, "NOT_A_PERSON", None)
        with connections[self._alias].cursor() as cursor:
            cursor.execute(
                "SELECT 1 FROM public.core_identityresolutionsevered WHERE identity_id = %s",
                [identity_id],
            )
            if cursor.fetchone() is not None:
                return ActorRef(identity_id, "SEVERED", None)
            cursor.execute(
                "SELECT display_name FROM public.core_identityresolution WHERE identity_id = %s",
                [identity_id],
            )
            resolution = cursor.fetchone()
        if resolution is None:
            return ActorRef(identity_id, "NO_RESOLUTION", None)
        return ActorRef(identity_id, "RESOLVED", resolution[0])

    def _require_applicant(self, reader: Identity) -> None:
        from django.db.models import Subquery

        if not isinstance(reader, Identity) or reader.pk is None:
            raise S015ApplicationRefused("An active applicant account is required.")
        latest = _identity_states(self._alias, reader.pk, self._database_time())[:1]
        current = Identity.objects.using(self._alias).filter(
            pk=reader.pk, identity_id=reader.identity_id,
            credential_id=reader.credential_id, credential__is_active=True,
            access_state=Identity.AccessState.ACTIVE, access_epoch=reader.access_epoch,
        ).annotate(last_state=Subquery(latest))
        if not current.filter(last_state=Identity.AccessState.ACTIVE).exists():
            raise S015ApplicationRefused("Your account must still be active to read your applications.")

    def _discovery_account(self, reader):
        from src.intevia.services.organism_application_authority import ProductionGovernedRegistrationFactSource

        self._require_current_snapshot()
        self._require_applicant(reader)
        now = self._database_time()
        source = ProductionGovernedRegistrationFactSource(database_alias=self._alias)
        if not source.reference_at(reader.identity_id, now, now):
            import logging

            logging.getLogger(__name__).warning("Directory refused. No current registration.")
            raise S015ApplicationRefused("A current registration is required to find an organisation.")

    def _coordinator_settings(self, organism_id, reader):
        from core.models import LivingOrganism
        from core.organism_contract import OrganismAction
        from src.intevia.services.organism_application_authority import _effective_version

        self._discovery_account(reader)
        lo = LivingOrganism.objects.using(self._alias).filter(organism_id=organism_id).first()
        at = self._database_time()
        self._require_queue(lo.pk if lo else None, reader, at)
        settings = _effective_version(self._alias, lo, OrganismAction.EFFECT_APPLICATION_SETTINGS, at, at)
        return lo, settings, at

    def read_application_availability(self, organism_id: UUID, reader: Identity) -> str:
        """Report the manual route's status to a Coordinator.

        Require read committed or read uncommitted isolation, an active
        account, current registration and processing access for this
        organisation. An unknown organisation fails the access check.
        Repeat these checks before returning. A failed check raises
        S015ApplicationRefused.

        Return CLOSED for missing or unopened settings, then NOT_MANUAL
        for automatic acceptance or processing outside the
        organisation's own manual route. A missing organisation row in
        the capacity query also gives CLOSED.

        READY requires a usable Coordinator seat and known voting
        settings. With voting on, exactly one qualifying seat may exist.
        Otherwise report the first applicable cause in order:
        VOTING_UNKNOWN, NO_COORDINATOR, NO_COORDINATOR_SIGN_IN or
        VOTE_REQUIRED. The count includes seats whose holders cannot
        sign in. If the route is READY but the directory's eligibility
        check, run without the listing requirement, finds the
        organisation ineligible, report INCOMPLETE instead. READY does
        not establish directory listing or any one applicant's
        eligibility.
        """
        from src.intevia.services.organism_application_authority import _manual_application_status

        lo, settings, at = self._coordinator_settings(organism_id, reader)
        if getattr(settings, "applications_open", None) is not True:
            status = "CLOSED"
        elif settings.automatic_acceptance is not False or settings.processing_responsibility != "LO":
            status = "NOT_MANUAL"
        else:
            status = _manual_application_status(self._alias, lo, at, at)
            if status == "READY" and not self._discover(reader, None, organism_id, False, 1, at=at):
                status = "INCOMPLETE"
        self._discovery_account(reader)
        self._require_queue(lo.pk, reader, self._database_time())
        return status

    def application_link(self, organism_id: UUID, reader: Identity) -> str | None:
        """Issue a shared Apply token for an open organisation.

        Use the same initial account, registration, isolation and
        Coordinator checks as read_application_availability, and repeat
        them. Failed checks raise S015ApplicationRefused. Then, if
        settings are missing or applications are not open, log a
        warning and return None.

        Sign the organisation UUID using APPLICATION_LINK_SIGNING_KEY
        with no fallback keys. The salt is intevia.application.shared.
        followed by that UUID. A missing, blank or non-string key logs a
        warning and raises S015ApplicationRefused.

        The token has no timestamp or reader binding. Issuance does not
        check listing, route type or decision capacity. At use,
        read_apply_target waives only the listing requirement for a
        verified shared token.
        """
        import logging

        lo, settings, _ = self._coordinator_settings(organism_id, reader)
        self._discovery_account(reader)
        self._require_queue(lo.pk, reader, self._database_time())
        if settings is None or settings.applications_open is not True:
            logging.getLogger(__name__).warning("Apply link refused. CLOSED")
            return None
        signer = _shared_link_signer(lo.organism_id)
        if signer is None:
            raise S015ApplicationRefused("APPLICATION_LINK_SIGNING_KEY is not configured.")
        return signer.sign(_shared_link_text(lo.organism_id, self._apply_link_serial(lo.pk)))

    def _apply_link_serial_of(self, organism_id):
        from core.models import LivingOrganism

        owner = LivingOrganism.objects.using(self._alias).filter(organism_id=organism_id).values_list("pk", flat=True).first()
        return None if owner is None else self._apply_link_serial(owner)

    def _apply_link_serial(self, owner):
        # The organisation's current Apply link: its latest replacement, or 0 where it has never replaced one.
        from django.db.models import Max

        from core.models import ApplyLinkReplacement

        return ApplyLinkReplacement.objects.using(self._alias).filter(
            living_organism_id=owner).aggregate(latest=Max("serial"))["latest"] or 0

    def replace_application_link(self, organism_id: UUID, reader: Identity, *, expected: int | None = None) -> str | None:
        # Replace the organisation's Apply link at once (capture TU5): the Organisation Coordinator
        # alone, whether or not the organisation decides by vote, and whether applications are open
        # or closed. The same admission as application_link, repeated. One row is added, saying who
        # and when; every link shared before it stops working. Answers the new link, or None while
        # applications are closed, when no link is offered. Applications already sent hold no link.
        # Given the serial a page was drawn for, a second press of that page is refused: one page, one replacement.
        import logging

        from django.db import transaction

        from core.models import ApplyLinkReplacement, LivingOrganism

        log = logging.getLogger(__name__)
        lo, settings, _ = self._coordinator_settings(organism_id, reader)
        self._discovery_account(reader)
        self._require_queue(lo.pk, reader, self._database_time())
        signer = _shared_link_signer(lo.organism_id)
        if signer is None:
            log.warning("Apply link not replaced. APPLICATION_LINK_SIGNING_KEY is not configured.")
            raise S015ApplicationRefused("APPLICATION_LINK_SIGNING_KEY is not configured.")
        with transaction.atomic(using=self._alias):
            # The organisation's row is the lock: two presses at once take two serials, in turn.
            LivingOrganism.objects.using(self._alias).select_for_update().get(pk=lo.pk)
            current = self._apply_link_serial(lo.pk)
            if expected is not None and expected != current:
                log.warning("Apply link not replaced. It has been replaced since this page was opened.")
                raise S015ApplicationRefused(APPLY_LINK_ALREADY_REPLACED)
            serial = current + 1
            ApplyLinkReplacement.objects.using(self._alias).create(
                living_organism_id=lo.pk, serial=serial, replaced_at=self._database_time(), replaced_by=reader)
        log.warning("Apply link replaced. Replacement %s for this organisation.", serial)
        if settings is None or settings.applications_open is not True:
            return None
        return signer.sign(_shared_link_text(lo.organism_id, serial))

    def read_application_directory(self, reader: Identity, *, after: str | None = None,
                                   limit: int = 10) -> ApplicationDirectory:
        """List eligible organisations in ascending UUID order.

        Require an integer limit from 1 to 20. Require read committed or
        read uncommitted isolation, an active account and current
        registration before the query and again before returning. A
        failed check or invalid continuation raises
        S015ApplicationRefused.

        Use the verified after token as an exclusive UUID boundary.
        Django's default signer signs organisation UUIDs for page and
        selection tokens. Their salts start with intevia.application.
        followed by page or selection, the reader's identity UUID and
        access epoch, separated by dots. If more rows exist, next_page
        signs the UUID of the last entry returned. Otherwise it is None.

        At one database time require an active organisation, a gateway,
        a birthing event, a nonblank version-one name and matching
        settings, question and governance versions from the latest
        eligible events. No older version substitutes for a broken
        reference.

        Require open, listed, manual LO settings with neither election
        field set, all four required governance flags present, a
        nonblank LONG_ANSWER question with null or empty options, one
        LIMIT for reason length within the allowed bounds and ready
        manual capacity. Filter before limiting.

        Read the reader's membership at the same database time. For an
        active or probationary member, selection carries the
        organisation's UUID instead of a token, and DirectoryEntry.home
        returns it. Every other reader, applicants included, gets the
        founding name and selection token; only read_apply_target
        returns their state.
        """
        _require_page_size(limit)
        self._discovery_account(reader)
        page = _apply_signer("page", reader)
        boundary = None if after is None else _decode_organisation(page, after)
        if after is not None and boundary is None:
            import logging

            logging.getLogger(__name__).warning("Directory refused. Invalid continuation.")
            raise S015ApplicationRefused("Invalid organisation directory continuation.")
        rows = self._discover(reader, boundary, None, True, limit + 1)
        select = _apply_signer("selection", reader)
        items = tuple(
            DirectoryEntry(name, key if state in ("ACTIVE", "PROBATIONARY") else select.sign(str(key)))
            for key, name, _, _, _, state in rows[:limit]
        )
        more = page.sign(str(rows[limit - 1][0])) if len(rows) > limit else None
        self._discovery_account(reader)
        return ApplicationDirectory(items, more)

    def read_apply_target(self, token: str, reader: Identity) -> ApplyTarget | None:
        """Resolve a directory selection or a shared Apply token.

        First require read committed or read uncommitted isolation, an
        active account and current registration. Try the reader's
        selection signature, then the shared signature for the
        organisation UUID. If neither verifies, return None without a
        second account check.

        Look up the verified UUID using the directory's eligibility
        rules. Only a shared token can bypass listing. Repeat the
        initial checks even if the query found nothing. Failed checks
        raise S015ApplicationRefused. No match returns None.

        APPLIED takes priority if any application by the reader there
        has neither a decision nor a withdrawal row. This test has no
        time filter. Otherwise ACTIVE, PROBATIONARY, SUSPENDED or
        RESTRICTED membership gives MEMBER. Both states return just the
        founding name and state.

        Otherwise return READY with the name, organisation UUID,
        question version UUID, question text and reason length limit.
        This read grants no permission to submit.
        """
        self._discovery_account(reader)
        key = _decode_organisation(_apply_signer("selection", reader), token)
        listed = key is not None
        if not listed:
            shared = _decode_shared_link_serial(token)
            if shared is None:
                return None
            key, serial = shared
            current = self._apply_link_serial_of(key)
            if current is not None and serial != current:
                # A replaced link is answered exactly as one that never verified.
                import logging

                logging.getLogger(__name__).warning("Apply link refused. The link has been replaced.")
                self._discovery_account(reader)
                return None
        rows = self._discover(reader, None, key, listed, 1)
        self._discovery_account(reader)
        if not rows:
            return None
        owner, name, version, question, maximum, state = rows[0]
        if state != "READY":
            return ApplyTarget(name, state, None, None, None, None)
        return ApplyTarget(name, state, owner, version, question, maximum)

    def public_application(self, token):
        """Verify the shared link before looking up an open, ready organisation."""
        shared = _decode_shared_link_serial(token)
        if shared is None:
            return None
        key, serial = shared
        rows = self._discover(None, None, key, False, 1)
        if not rows or self._apply_link_serial_of(key) != serial:
            return None
        name, why = rows[0]
        return {"welcome_name": name, "welcome_why": why}

    def _discover(self, reader, boundary, target, listed, take, *, at=None):
        from src.intevia.services.organism_application_authority import _APPLICATION_CAPACITY
        from src.intevia.services.organism_application_service import _REASON_MINIMUM, _REASON_CEILING

        # Filter before limiting. Each latest event wins even if its evidence is
        # malformed. Never fall back to a superseded, more permissive version.
        with connections[self._alias].cursor() as cursor:
            cursor.execute("""
                WITH instant AS MATERIALIZED (SELECT coalesce(%s::timestamptz, public.intevia_clock_instant()) AS t),
                cut AS (SELECT t AS moment, t AS known FROM instant)
                SELECT """ + ("""
                       CASE WHEN coalesce(card.visible,s.directory_listed) THEN label.name END,
                       CASE WHEN coalesce(card.visible,s.directory_listed) THEN card.why END
                       """ if reader is None else """
                       lo.organism_id, label.name, q.version_uuid, q.question_text, price.maximum,
                       CASE WHEN %s THEN public.disc_member_state(lo.id, %s, cut.moment)
                       WHEN EXISTS (
                          SELECT FROM public.core_application a
                          WHERE a.living_organism_id = lo.id AND a.applicant_id = %s
                            AND NOT EXISTS (SELECT FROM public.core_applicationdecision d WHERE d.application_id = a.id)
                            AND NOT EXISTS (SELECT FROM public.core_applicationwithdrawal withdrawn WHERE withdrawn.application_id = a.id)
                       ) THEN 'APPLIED'
                       WHEN public.disc_member_state(lo.id, %s, cut.moment)
                            IN ('ACTIVE', 'PROBATIONARY', 'SUSPENDED', 'RESTRICTED') THEN 'MEMBER'
                       ELSE 'READY' END""") + """
                FROM public.core_livingorganism lo
                """ + ("LEFT JOIN public.core_applywelcome card ON card.living_organism_id=lo.id"
                       if reader is None else "") + """
                CROSS JOIN cut
                JOIN public.core_loapplicationgateway g ON g.living_organism_id = lo.id
                JOIN public.core_lofoundingcontentversion label
                  ON label.living_organism_id = lo.id AND label.version = 1
                CROSS JOIN LATERAL (
                    SELECT jsonb_object_agg(latest.action, latest.evidence_reference) AS refs
                    FROM (
                        SELECT DISTINCT ON (e.action) e.action, e.evidence_reference
                        FROM public.core_livingorganismevent e
                        WHERE e.living_organism_id = lo.id AND e.effective_at <= cut.moment
                          AND e.received_at <= cut.known AND e.recorded_at <= cut.known
                          AND e.action IN ('BIRTHING', 'EFFECT_APPLICATION_SETTINGS',
                                           'EFFECT_APPLICATION_QUESTION', 'EFFECT_GOVERNANCE_CONFIGURATION')
                        ORDER BY e.action, e.effective_at DESC, e.occurred_at DESC, e.received_at DESC,
                                 e.recorded_at DESC, e.sequence DESC, e.event_uuid DESC
                    ) latest
                ) events
                JOIN public.core_loapplicationsettingsversion s ON s.living_organism_id = lo.id
                  AND events.refs->>'EFFECT_APPLICATION_SETTINGS' = 'application-settings-version:' || s.version_uuid::text
                JOIN public.core_loapplicationquestionversion q ON q.living_organism_id = lo.id
                  AND events.refs->>'EFFECT_APPLICATION_QUESTION' = 'application-question-version:' || q.version_uuid::text
                JOIN public.core_logovernanceconfigurationversion c ON c.living_organism_id = lo.id
                  AND events.refs->>'EFFECT_GOVERNANCE_CONFIGURATION' = 'governance-configuration-version:' || c.version_uuid::text
                CROSS JOIN LATERAL (""" + _APPLICATION_CAPACITY + """) capacity
                CROSS JOIN LATERAL (
                    SELECT min(lim.value) AS maximum
                    FROM public.s015_entitlement_limit(lo.organism_id, 'application_reason_length', cut.moment) lim
                    HAVING count(*) = 1 AND min(lim.kind) = 'LIMIT'
                ) price
                WHERE NOT EXISTS (SELECT FROM demo_room d WHERE d.org=lo.id)
                  AND (%s::uuid IS NULL OR lo.organism_id > %s::uuid)
                  AND (%s::uuid IS NULL OR lo.organism_id = %s::uuid)
                  AND events.refs ? 'BIRTHING'
                  AND public.s015_fold_effective_state('core_livingorganism', lo.id, cut.moment, cut.known) = 'ACTIVE'
                  AND btrim(label.name, %s) <> ''
                  AND s.entitlement_choice IS NULL AND s.entitlement_election_route IS NULL
                  AND s.applications_open IS TRUE AND (NOT %s OR s.directory_listed IS TRUE)
                  AND s.automatic_acceptance IS FALSE AND s.processing_responsibility = 'LO'
                  AND c.cq_active IS NOT NULL AND c.inherit_portal_cq_settings IS NOT NULL
                  AND c.require_cq_to_change_lo_settings IS NOT NULL
                  AND c.require_cq_to_change_application_question IS NOT NULL
                  AND btrim(q.question_text, %s) <> '' AND q.answer_format = 'LONG_ANSWER'
                  AND (q.options IS NULL OR q.options = '[]'::jsonb)
                  AND price.maximum BETWEEN %s AND %s AND capacity.ready IS TRUE
                ORDER BY lo.organism_id LIMIT %s
            """, [at, *([] if reader is None else [target is None, reader.pk, reader.pk, reader.pk]),
                  boundary, boundary, target, target,
                  _BLANKS, listed, _BLANKS, _REASON_MINIMUM, _REASON_CEILING, take])
            return cursor.fetchall()

    def _own_attempt(self, reader: Identity, key: UUID, at: datetime) -> tuple[datetime, int]:
        anchor = None
        if isinstance(key, UUID):
            anchor = Application.objects.using(self._alias).filter(
                applicant_id=reader.pk, application_uuid=key,
                effective_at__lte=at, recorded_at__lte=at,
            ).values_list("recorded_at", "pk").first()
        if anchor is None:
            raise S015ApplicationNotFound("application not found")
        return anchor

    def read_my_application(self, application_uuid: UUID, reader: Identity) -> ApplicationView:
        """Read one application belonging to the current account.

        First check the active account, including the credential and
        access epoch. Failure raises S015ApplicationRefused. Require a
        UUID for the reader's own application, effective and recorded by
        the database time. An invalid, absent, foreign or later attempt
        raises S015ApplicationNotFound.

        Delegate to read_application for the audience checks, isolation
        check and final answer read. These checks do not repeat the full
        account check.
        """
        self._require_applicant(reader)
        self._own_attempt(reader, application_uuid, self._database_time())
        # Let the common reader make the final withdrawal-sensitive read.
        return self.read_application(application_uuid, reader)

    def read_my_applications(
        self, reader: Identity, *, before: UUID | None = None, limit: int = 10,
    ) -> MyApplicationsPage:
        """List the reader's applications, newest recorded first.

        Require an integer limit from 1 to 20. Check the active account
        before reading and before returning. Use applications effective
        and recorded by the database time. Order by recorded time then
        primary key, both descending. A supplied before must be the UUID
        of such an attempt by this reader or raise
        S015ApplicationNotFound. Exclude the boundary.

        For each displayed row, a decision and a withdrawal together are
        invalid regardless of their dates. This, a bad limit or a failed
        account check raises S015ApplicationRefused.

        First use WITHDRAWN or the decision outcome if effective and
        recorded by the cut. If neither applies, use the highest
        engagement ordinal effective and recorded by then. A missing
        route gives WAITING, LO_AUTOMATIC gives PENDING and any other
        route except LO_CSA gives UNAVAILABLE.

        For LO_CSA return HELD if the assignment is missing or ended,
        the organisation is closed, the latest engagement's pin is not
        valid or the claim has a problem acting. Otherwise return
        CLAIMED. Only CLAIMED exposes due_at. overdue is true only for a
        deadline at or before the cut.

        can_open_organisation requires ACCEPT and its effect by the cut,
        an ACTIVE transition for this applicant and organisation, and
        current ACTIVE, PROBATIONARY, SUSPENDED or RESTRICTED
        membership. Return the last displayed UUID as next_before only
        if more rows remain.
        """
        _require_page_size(limit)
        self._require_applicant(reader)
        at = self._database_time()
        boundary = self._own_attempt(reader, before, at) if before is not None else (None, None)
        with connections[self._alias].cursor() as cursor:
            cursor.execute(
                f"""
                WITH cut AS (SELECT %s::timestamptz AS moment),
                page AS (
                    SELECT a.id, a.application_uuid, a.applicant_id, a.living_organism_id,
                           a.recorded_at, cut.moment
                    FROM public.core_application a CROSS JOIN cut
                    WHERE a.applicant_id = %s
                      AND a.effective_at <= cut.moment AND a.recorded_at <= cut.moment
                      AND (%s::timestamptz IS NULL OR
                           (a.recorded_at, a.id) < (%s::timestamptz, %s::bigint))
                    ORDER BY a.recorded_at DESC, a.id DESC
                    LIMIT %s
                )
                SELECT p.application_uuid, lo.organism_id, label.name, p.recorded_at,
                       {_MY_APPLICATION_STATUS},
                       c.completion_due_at,
                       CASE WHEN d.outcome = 'ACCEPT' AND d.effective_at <= p.moment
                                  AND d.recorded_at <= p.moment THEN EXISTS (
                           SELECT 1 FROM public.core_applicationdecisioneffect effect
                           JOIN public.core_organismmembershiptransition tr ON tr.id = effect.transition_id
                           JOIN public.core_organismmembership m ON m.id = tr.membership_id
                           WHERE effect.decision_id = d.id AND effect.recorded_at <= p.moment
                             AND effect.effective_at <= p.moment AND tr.resulting_state = 'ACTIVE'
                             AND m.identity_id = p.applicant_id AND m.living_organism_id = lo.id
                             AND public.disc_member_state(lo.id, p.applicant_id, p.moment)
                                 IN ('ACTIVE', 'PROBATIONARY', 'SUSPENDED', 'RESTRICTED')
                       ) ELSE FALSE END
                FROM page p
                {_MY_APPLICATION_JOINS}
                ORDER BY p.recorded_at DESC, p.id DESC
                """,
                [at, reader.pk, boundary[0], *boundary, limit + 1],
            )
            records = cursor.fetchall()
        rows = []
        for key, owner, name, submitted, status, due, access in records[:limit]:
            if status == "INVALID":
                raise S015ApplicationRefused("application terminal integrity failure")
            deadline = due if status == "CLAIMED" else None
            rows.append(MyApplication(
                application_uuid=key, organisation_uuid=owner, organisation_name=name,
                submitted_at=submitted, status=status, due_at=deadline,
                overdue=deadline is not None and deadline <= at, can_open_organisation=access,
            ))
        self._require_applicant(reader)
        return MyApplicationsPage(tuple(rows), rows[-1].application_uuid if len(records) > limit else None)

    def read_home_applications(self, reader: Identity) -> tuple[HomeApplication, ...]:
        if not isinstance(reader, Identity) or reader.pk is None:
            raise S015ApplicationRefused("An active applicant account is required.")
        # The cut, active account check and personal summary share one statement.
        # Match the existing _require_applicant checks, including the latest transition.
        with connections[self._alias].cursor() as cursor:
            cursor.execute(
                f"""
                WITH cut AS (SELECT public.intevia_clock_instant() AS moment),
                admitted AS (
                    SELECT i.id FROM public.core_identity i
                    JOIN public.auth_user u ON u.id = i.credential_id
                    CROSS JOIN cut
                    WHERE i.id = %s AND i.identity_id = %s
                      AND i.credential_id = %s AND u.is_active
                      AND i.access_state = 'active' AND i.access_epoch = %s
                      AND (SELECT t.resulting_state FROM public.core_identitytransition t
                           WHERE t.identity_id = i.id AND t.occurred_at <= cut.moment
                           ORDER BY t.occurred_at DESC, t.id DESC LIMIT 1) = 'active'
                ),
                page AS (
                    SELECT a.id, a.application_uuid, a.applicant_id,
                           a.living_organism_id, a.recorded_at, cut.moment
                    FROM public.core_application a JOIN admitted ON admitted.id = a.applicant_id
                    CROSS JOIN cut
                    WHERE a.effective_at <= cut.moment AND a.recorded_at <= cut.moment
                ),
                classified AS (
                    SELECT p.id, p.application_uuid, label.name, p.recorded_at, p.moment,
                           {_MY_APPLICATION_STATUS} AS status,
                           GREATEST(d.effective_at, d.recorded_at) AS answered_at,
                           GREATEST(e.effective_at, e.recorded_at) AS engaged_at,
                           GREATEST(c.effective_at, c.recorded_at) AS claimed_at
                    FROM page p
                    {_MY_APPLICATION_JOINS}
                ),
                shown AS (
                    SELECT * FROM classified
                    WHERE status IN ('WAITING', 'PENDING', 'CLAIMED', 'HELD', 'INVALID')
                       OR (status IN ('ACCEPT', 'DECLINE')
                           AND answered_at >= moment - interval '336 hours')
                )
                SELECT admitted.id, shown.application_uuid, shown.name, shown.recorded_at,
                       shown.status, CASE
                           WHEN shown.status IN ('ACCEPT', 'DECLINE') THEN shown.answered_at
                           WHEN shown.status = 'CLAIMED' THEN shown.claimed_at
                           WHEN shown.status = 'PENDING' THEN shown.engaged_at
                           ELSE NULL END
                FROM cut LEFT JOIN admitted ON TRUE LEFT JOIN shown ON TRUE
                ORDER BY shown.recorded_at DESC, shown.id DESC
                """,
                [reader.pk, reader.identity_id, reader.credential_id, reader.access_epoch],
            )
            records = cursor.fetchall()
        if not records or records[0][0] is None:
            raise S015ApplicationRefused("Your account must still be active to read your applications.")
        rows = []
        for _, key, name, submitted, status, status_at in records:
            if key is None:
                continue
            if status == "INVALID":
                raise S015ApplicationRefused("application terminal integrity failure")
            rows.append(HomeApplication(key, name, submitted, status, status_at))
        return tuple(rows)

    def _require_queue(self, owner, reader, at):
        if owner is not None and isinstance(reader, Identity) and reader.pk is not None:
            _, _, processing = _present_application_audiences(
                application=None, reader=reader, organism_pk=owner,
                at=at, database_alias=self._alias,
            )
            if processing:
                return
        import logging

        logging.getLogger(__name__).warning("Application processing refused. Processing access is required.")
        raise S015ApplicationRefused("Access to this organisation's application processing is required.")

    def read_candidate_offices(self, reader: Identity, *, with_open_work: bool = False) -> tuple[UUID, ...]:
        """Return candidate organisation UUIDs for the reader's queues.

        Check transaction isolation, the account and current
        registration first. A failed check raises
        S015ApplicationRefused. Find active memberships with an
        Organisation Coordinator assignment. At one database time,
        check that the identity is active and an assignment is
        in effect for each organisation.

        Return a tuple of distinct qualifying organisation UUIDs
        in no guaranteed order. An empty tuple means none qualified.
        This read writes nothing and grants no access. The queue
        checks processing access again before and after its read.

        with_open_work leaves out each organisation where nobody
        else's manual application is open, before any office is
        checked. Its queue would be empty.
        """
        self._discovery_account(reader)
        at = self._database_time()
        work = [Exists(Application.objects.using(self._alias).filter(
            living_organism_id=OuterRef("membership__living_organism_id"),
            settings_version__processing_responsibility="LO", settings_version__automatic_acceptance=False,
            decision__isnull=True, withdrawal__isnull=True,
        ).exclude(applicant__identity_id=reader.identity_id))] if with_open_work else []
        candidates = ContextualRoleAssignment.objects.using(self._alias).filter(
            *work,
            membership__identity__identity_id=reader.identity_id,
            membership__state="ACTIVE",
            role_definition__code="COORDINATOR",
            role_definition__scope="LIVING_ORGANISM",
        ).order_by().values_list(
            "membership__living_organism_id", "membership__living_organism__organism_id",
        ).distinct()
        return tuple(org for owner, org in candidates if _present_application_audiences(
            application=None, reader=reader, organism_pk=owner, at=at, database_alias=self._alias,
        )[2])

    def read_application_queue(
        self, organisation_uuid: UUID, reader: Identity, *, after: UUID | None = None, limit: int = 10,
    ) -> ApplicationQueuePage:
        """List other people's open manual applications, oldest first.

        Require an integer limit from 1 to 20. At the database time and
        again before returning, require an active identity, ACTIVE
        membership and an effective Organisation Coordinator assignment
        there. Bad size, unknown organisation or failed access raises
        S015ApplicationRefused. This does not check credential, access
        epoch or registration.

        Use applications effective and recorded by the cut under manual
        LO settings, excluding the reader's own. A supplied after must
        be the UUID of such an application, even if now closed, or raise
        S015ApplicationNotFound. Return rows strictly after it by
        recorded time then primary key.

        Exclude any decision or withdrawal regardless of dates. Use the
        latest engagement by ordinal effective and recorded by the cut.
        A missing route gives WAITING. Exclude all other routes except
        LO_CSA.

        For LO_CSA use the latest engagement's assignment but the first
        engagement's pin. Return HELD for a missing or ended assignment,
        missing first engagement, closed organisation, invalid pin or
        problem acting. Otherwise return CLAIMED.

        Resolve names with the queue rows. Severance hides the name. A
        live assignment can still supply the holder and deadline on a
        HELD row. overdue includes equality with the cut. Return the
        last displayed UUID as next_after only if more rows remain.
        """
        from core.models import LivingOrganism

        _require_page_size(limit)
        owner = None
        if isinstance(organisation_uuid, UUID):
            owner = LivingOrganism.objects.using(self._alias).filter(
                organism_id=organisation_uuid,
            ).values_list("pk", flat=True).first()
        at = self._database_time()
        self._require_queue(owner, reader, at)
        boundary = (None, None)
        if after is not None:
            # The last item may have closed since the previous page.
            anchor = None
            if isinstance(after, UUID):
                anchor = Application.objects.using(self._alias).filter(
                    living_organism_id=owner, application_uuid=after,
                    settings_version__processing_responsibility="LO", settings_version__automatic_acceptance=False,
                    effective_at__lte=at, recorded_at__lte=at,
                ).exclude(applicant__identity_id=reader.identity_id).values_list("recorded_at", "pk").first()
            if anchor is None:
                raise S015ApplicationNotFound("application not found")
            boundary = anchor
        records = self._queue_records(owner, reader.identity_id, at, boundary, limit + 1)
        rows = []
        for key, submitted, status, removed, name, assigned, mine, severed, holder_name, due in records[:limit]:
            holder = _queue_name(severed, holder_name) if assigned else None
            rows.append(QueuedApplication(
                application_uuid=key, submitted_at=submitted, status=status,
                applicant=_queue_name(removed, name), holder=holder, held_by_me=bool(mine),
                due_at=due, overdue=due is not None and due <= at,
            ))
        self._require_queue(owner, reader, self._database_time())
        return ApplicationQueuePage(tuple(rows), rows[-1].application_uuid if len(records) > limit else None)

    def _queue_records(self, owner, viewer, at, boundary, take):
        # Resolve names and severance in the same statement as the work.
        # A live assignment can be held. Its evidence is never permission to act.
        with connections[self._alias].cursor() as cursor:
            cursor.execute(
                """
                WITH queue_cut AS (
                    SELECT %s::timestamptz AS moment, %s::uuid AS viewer
                ), work AS (
                    SELECT a.id, a.application_uuid, a.applicant_id, a.living_organism_id,
                           a.recorded_at, q.moment, q.viewer, head.route, head.engagement_reference
                    FROM public.core_application a CROSS JOIN queue_cut q
                    JOIN public.core_loapplicationsettingsversion basis ON basis.id = a.settings_version_id
                        AND basis.processing_responsibility = 'LO' AND basis.automatic_acceptance IS FALSE
                    JOIN public.core_identity who_applied ON who_applied.id = a.applicant_id
                    LEFT JOIN LATERAL (
                        SELECT eng.route, eng.engagement_reference
                        FROM public.core_applicationengagement eng
                        WHERE eng.application_id = a.id AND eng.effective_at <= q.moment
                          AND eng.recorded_at <= q.moment
                        ORDER BY eng.engagement_ordinal DESC LIMIT 1
                    ) head ON TRUE
                    WHERE a.living_organism_id = %s
                      AND who_applied.identity_id <> q.viewer
                      AND a.effective_at <= q.moment AND a.recorded_at <= q.moment
                      AND (head.route IS NULL OR head.route = 'LO_CSA')
                      AND NOT EXISTS (SELECT 1 FROM public.core_applicationdecision done WHERE done.application_id = a.id)
                      AND NOT EXISTS (SELECT 1 FROM public.core_applicationwithdrawal gone WHERE gone.application_id = a.id)
                      AND (%s::timestamptz IS NULL OR
                           (a.recorded_at, a.id) > (%s::timestamptz, %s::bigint))
                    ORDER BY a.recorded_at, a.id LIMIT %s
                )
                SELECT w.application_uuid, w.recorded_at,
                       CASE WHEN w.route IS NULL THEN 'WAITING'
                            WHEN claim.id IS NULL OR pin.id IS NULL
                              OR public.s015_fold_effective_state(
                                  'core_livingorganism', w.living_organism_id, w.moment, w.moment) = 'CLOSED'
                              OR public.c3_pin_valid(w.id, pin.settings_basis, pin.deciding_party_id) IS NOT TRUE
                              OR public.c3_act_problem(claim, w.moment, w.moment) IS NOT NULL THEN 'HELD'
                            ELSE 'CLAIMED' END,
                       ax.identity_id IS NOT NULL,
                       CASE WHEN ax.identity_id IS NULL THEN applicant_name.display_name END,
                       claim.id IS NOT NULL, officer.identity_id = w.viewer,
                       hx.identity_id IS NOT NULL,
                       CASE WHEN hx.identity_id IS NULL THEN officer_name.display_name END,
                       claim.completion_due_at
                FROM work w
                LEFT JOIN public.core_applicationengagement pin
                    ON pin.application_id = w.id AND pin.engagement_ordinal = 1
                LEFT JOIN public.core_csaassignment claim
                    ON claim.application_id = w.id AND claim.assignment_uuid::text = w.engagement_reference
                   AND claim.effective_at <= w.moment AND claim.recorded_at <= w.moment
                   AND NOT EXISTS (
                       SELECT 1 FROM public.core_csaassignmentend ceased
                       WHERE ceased.assignment_id = claim.id AND ceased.effective_at <= w.moment
                         AND ceased.recorded_at <= w.moment)
                LEFT JOIN public.core_organismmembership seated ON seated.id = claim.assignee_membership_id
                LEFT JOIN public.core_identity officer ON officer.id = seated.identity_id
                LEFT JOIN public.core_identityresolutionsevered ax ON ax.identity_id = w.applicant_id
                LEFT JOIN public.core_identityresolution applicant_name ON applicant_name.identity_id = w.applicant_id
                LEFT JOIN public.core_identityresolutionsevered hx ON hx.identity_id = officer.id
                LEFT JOIN public.core_identityresolution officer_name ON officer_name.identity_id = officer.id
                ORDER BY w.recorded_at, w.id
                """,
                [at, viewer, owner, boundary[0], *boundary, take],
            )
            return cursor.fetchall()


@dataclass(frozen=True)
class MyApplication:
    """One application in the reader's personal list.

    Carries the application and organisation UUIDs, the founding
    name if available, the recorded submission time, the status and
    can_open_organisation from read_my_applications.

    Only CLAIMED can have a due_at value. overdue is always a
    Boolean. It is false without a deadline and true when the
    deadline has been reached or passed.
    """
    application_uuid: UUID
    organisation_uuid: UUID
    organisation_name: str | None
    submitted_at: datetime
    status: str
    due_at: datetime | None
    overdue: bool
    can_open_organisation: bool


@dataclass(frozen=True)
class HomeApplication:
    application_uuid: UUID
    organisation_name: str | None
    submitted_at: datetime
    status: str
    status_at: datetime | None


@dataclass(frozen=True)
class MyApplicationsPage:
    """A page of the reader's own applications.

    attempts holds up to limit MyApplications, newest first.
    next_before is the last item's UUID when more remain, for
    the next call's before; otherwise None.
    """
    attempts: tuple[MyApplication, ...]
    next_before: UUID | None


@dataclass(frozen=True)
class QueueName:
    """How a person is named in the application queue.

    resolution is RESOLVED (display_name is the present
    resolved name), SEVERED or NO_RESOLUTION (both with no
    name).
    """
    resolution: str
    display_name: str | None


def _queue_name(severed, name):
    if severed:
        return QueueName("SEVERED", None)
    return QueueName("RESOLVED" if name is not None else "NO_RESOLUTION", name)


@dataclass(frozen=True)
class QueuedApplication:
    """One open application in an organisation's queue.

    Carries the application UUID, recorded submission time,
    applicant's QueueName and status WAITING, HELD or CLAIMED.

    A live assignment supplies the holder's QueueName and any
    deadline even when the status is HELD. held_by_me says whether
    the assignee is the reader. Without a live assignment, holder
    and due_at are None and held_by_me is false. overdue is true
    only when a deadline exists and has been reached or passed.
    """
    application_uuid: UUID
    submitted_at: datetime
    status: str
    applicant: QueueName
    holder: QueueName | None
    held_by_me: bool
    due_at: datetime | None
    overdue: bool


@dataclass(frozen=True)
class ApplicationQueuePage:
    """A page of an organisation's application queue.

    items holds up to limit QueuedApplications, oldest first.
    next_after is the last item's UUID when more remain, for
    the next call's after; otherwise None.
    """
    items: tuple[QueuedApplication, ...]
    next_after: UUID | None


def _require_page_size(limit):
    if type(limit) is not int or not 1 <= limit <= 20:
        raise S015ApplicationRefused("Choose a page size from 1 to 20.")


@dataclass(frozen=True, slots=True)
class DirectoryEntry:
    """An organisation listed on one directory page.

    name is the founding name. selection signs the organisation UUID
    for the reader's identity and access epoch. Passing it to
    read_apply_target checks listing and eligibility again and can
    return an ApplyTarget or None. For an active or probationary
    member, selection is the organisation UUID instead, and home
    returns it; for everyone else home is None.
    """
    name: str
    selection: str | UUID

    @property
    def home(self):
        return self.selection if isinstance(self.selection, UUID) else None


@dataclass(frozen=True, slots=True)
class ApplicationDirectory:
    """A page of the applicant directory.

    items holds up to limit DirectoryEntry values in
    organisation UUID order. next_page is a signed token for
    the next call's after when more remain; otherwise None.
    """
    items: tuple[DirectoryEntry, ...]
    next_page: str | None


@dataclass(frozen=True, slots=True)
class ApplyTarget:
    """The organisation an apply token names, for one reader.

    state is READY, APPLIED or MEMBER. For READY it carries the
    organisation UUID, the question version's UUID, the
    question text and the maximum reason length. Otherwise
    only name and state are set; the rest are None.
    """
    name: str
    state: str
    organism_id: UUID | None
    question_version_uuid: UUID | None
    question: str | None
    maximum: int | None


def _shared_link_signer(organisation):
    import logging

    from django.conf import settings
    from django.core.signing import Signer

    key = getattr(settings, "APPLICATION_LINK_SIGNING_KEY", None)
    if not isinstance(key, str) or not key.strip():
        logging.getLogger(__name__).warning("Apply link refused. APPLICATION_LINK_SIGNING_KEY is not configured.")
        return None
    return Signer(key=key, fallback_keys=(), salt="intevia.application.shared." + str(organisation))


APPLY_LINK_ALREADY_REPLACED = "The Apply link has been replaced since this page was opened."


def _shared_link_text(organisation, serial):
    # What an Apply link signs. A link from before any replacement signs the organisation alone.
    return str(organisation) if serial == 0 else f"{organisation}:g{serial}"


def _decode_shared_link_serial(token):
    # The organisation and the replacement serial a verified shared link carries, or None.
    from django.core.signing import BadSignature

    if type(token) is not str or len(token) > 256 or not token.isascii():
        return None
    # An unverified prefix chooses the salt only. No lookup precedes verification.
    try:
        organisation = UUID(token.partition(":")[0])
    except ValueError:
        return None
    signer = _shared_link_signer(organisation)
    if signer is None:
        return None
    try:
        text = signer.unsign(token)
    except BadSignature:
        return None
    name, mark, serial = text.partition(":g")
    try:
        if UUID(name) != organisation:
            return None
    except ValueError:
        return None
    if not mark:
        return (organisation, 0) if not serial else None
    # One spelling for each serial: plain digits, from 1, no leading zero.
    if not (serial.isdigit() and serial.isascii() and serial[0] != "0" and len(serial) <= 9):
        return None
    return organisation, int(serial)


def _decode_shared_link(token):
    shared = _decode_shared_link_serial(token)
    return None if shared is None else shared[0]


def _apply_signer(purpose, reader=None):
    from django.core.signing import Signer

    scope = "" if reader is None else f".{reader.identity_id}.{reader.access_epoch}"
    return Signer(salt="intevia.application." + purpose + scope)


def _decode_organisation(signer, token):
    from django.core.signing import BadSignature

    if type(token) is not str or len(token) > 256 or not token.isascii():
        return None
    try:
        return UUID(signer.unsign(token))
    except (BadSignature, ValueError):
        return None


# Match Python strip and the prospective written-question guard in 0147.
_BLANKS = "".join(chr(point) for point in (
    *range(9, 14), *range(28, 33), 133, 160, 5760, *range(8192, 8203),
    8232, 8233, 8239, 8287, 12288,
))

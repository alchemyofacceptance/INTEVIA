"""Deliver committed application notices and read only the viewer's live receipts."""

import logging
from datetime import datetime
from typing import NamedTuple
from uuid import UUID

from django.contrib.auth.models import User
from django.db import connections, transaction


class ApplicationNotice(NamedTuple):
    event_uuid: UUID
    organism_id: UUID
    application_uuid: UUID
    kind: str
    resulting_state: str
    delivered_at: datetime


class ApplicationDeliveryInterrupted(RuntimeError):
    pass


def _interruption(exc):
    diagnostic = getattr(exc.__cause__, "diag", None)
    cause = getattr(diagnostic, "message_primary", None)
    if cause not in {
        "APPLICATION_DISPATCH_IMMUTABLE", "APPLICATION_DISPATCH_RESULT_SUPPLIED",
        "APPLICATION_DISPATCH_REQUIRES_READ_COMMITTED", "APPLICATION_DISPATCH_UNKNOWN_CANDIDATE",
        "APPLICATION_DISPATCH_BEFORE_COMMIT", "APPLICATION_DISPATCH_MARKER_CONFLICT",
        "APPLICATION_NOTICE_IMMUTABLE",
    }:
        cause = getattr(diagnostic, "sqlstate", None) or type(exc).__name__
    return ApplicationDeliveryInterrupted(f"Application notice delivery interrupted. Retry pending work. {cause}")


def _dispatch(recipient_id, *, using):
    with connections[using].cursor() as cursor:
        cursor.execute("""
            INSERT INTO public.core_applicationnoticedispatch (recipient_id) VALUES (%s)
            ON CONFLICT (recipient_id) DO NOTHING RETURNING disposition
        """, [recipient_id])
        row = cursor.fetchone()
    return row[0] if row else None


def deliver_pending(application_uuid, *, using="default"):
    try:
        if not transaction.get_autocommit(using=using):
            raise ApplicationDeliveryInterrupted("Application notice delivery requires autocommit.")
        _drain(application_uuid, using)
    except ApplicationDeliveryInterrupted as exc:
        logging.getLogger(__name__).error("%s", exc)
        raise
    except Exception as exc:  # noqa: BLE001 - Never pass arbitrary exception text to the callback logger.
        failure = _interruption(exc)
        logging.getLogger(__name__).error("%s", failure)
        raise failure from None


def _drain(application_uuid, using):
    # Each committed insert advances the durable queue by exactly one recipient.
    with connections[using].cursor() as cursor:
        cursor.execute("""
            SELECT r.id FROM public.core_applicationnoticerecipient r
            JOIN public.core_applicationlineageevent ev ON ev.id = r.event_id
            JOIN public.core_applicationlineage chain ON chain.id = ev.application_lineage_id
            JOIN public.core_application app ON app.id = chain.application_id
            WHERE app.application_uuid = %s
              AND NOT EXISTS (SELECT FROM public.core_applicationnoticedispatch receipt
                               WHERE receipt.recipient_id = r.id)
            ORDER BY r.id
        """, [application_uuid])
        pending = cursor.fetchall()
    for recipient_id, in pending:
        _dispatch(recipient_id, using=using)


def after_commit(application_uuid, *, using):
    def send():
        try:
            deliver_pending(application_uuid, using=using)
        except ApplicationDeliveryInterrupted:
            # The diagnostic is already on the console. The command has committed.
            return

    transaction.on_commit(send, using=using, robust=True)


def read_notices(credential, *, using="default"):
    if (not isinstance(credential, User) or not credential.is_authenticated or not credential.is_active
            or credential.pk is None or credential._state.db != using):
        logging.getLogger(__name__).warning("Application notices require an active signed-in account on this database.")
        return ()
    with connections[using].cursor() as cursor:
        cursor.execute("""
            SELECT ev.event_uuid, lo.organism_id, app.application_uuid, r.kind, ev.resulting_state, r.delivered_at
            FROM public.core_applicationnoticedispatch receipt
            JOIN public.core_applicationnoticerecipient r ON r.id = receipt.recipient_id
            JOIN public.core_identity person ON person.id = r.identity_id
            JOIN public.core_applicationlineageevent ev ON ev.id = r.event_id
            JOIN public.core_applicationlineage chain ON chain.id = ev.application_lineage_id
            JOIN public.core_application app ON app.id = chain.application_id
            JOIN public.core_livingorganism lo ON lo.id = app.living_organism_id
            WHERE person.credential_id = %s AND receipt.disposition = 'DELIVERED'
              AND r.delivered_at = receipt.recorded_at
              AND public.application_notice_visible(r.id, public.intevia_clock_statement())
              AND NOT EXISTS (
                  SELECT FROM public.core_applicationnoticepresentation shown
                  JOIN public.core_applicationnoticerecipient seen ON seen.id = shown.recipient_id
                  WHERE seen.event_id = r.event_id AND seen.identity_id = r.identity_id
              )
              AND (r.kind <> 'NEW_APPLICATION' OR NOT EXISTS (
                  SELECT FROM public.core_csaassignment claim WHERE claim.application_id = app.id
                    AND claim.effective_at <= public.intevia_clock_statement()
                    AND claim.recorded_at <= public.intevia_clock_statement()
              ))
            ORDER BY r.delivered_at DESC, r.id DESC
        """, [credential.pk])
        return tuple(ApplicationNotice(*row) for row in cursor.fetchall())


class PresentedNotice(NamedTuple):
    application_uuid: UUID
    organism_id: UUID
    resulting_state: str
    submitted_at: datetime
    organisation_name: str | None


def reserve_notice(credential, reader, *, office=None, using="default"):
    from core.models import Identity

    if (not isinstance(reader, Identity) or not isinstance(credential, User)
            or not credential.is_active or credential.pk is None
            or credential._state.db != using or reader.credential_id != credential.pk
            or reader._state.db != using or not connections[using].in_atomic_block):
        return None
    with connections[using].cursor() as cursor:
        cursor.execute("""
            WITH chosen AS MATERIALIZED (
                SELECT r.id, app.application_uuid, lo.organism_id, ev.resulting_state,
                       app.recorded_at AS submitted_at, label.name
                FROM public.core_applicationnoticerecipient r
                JOIN public.core_identity person ON person.id = r.identity_id
                JOIN public.core_applicationlineageevent ev ON ev.id = r.event_id
                JOIN public.core_applicationlineage chain ON chain.id = ev.application_lineage_id
                JOIN public.core_application app ON app.id = chain.application_id
                JOIN public.core_livingorganism lo ON lo.id = app.living_organism_id
                LEFT JOIN public.core_lofoundingcontentversion label
                    ON label.living_organism_id = lo.id AND label.version = 1
                WHERE person.credential_id = %s AND person.id = %s AND person.access_epoch = %s
                  AND r.kind = %s AND (%s::uuid IS NULL OR lo.organism_id = %s)
                  AND NOT EXISTS (SELECT FROM public.core_applicationnoticepresentation shown
                                  WHERE shown.recipient_id = r.id)
                  AND public.application_notice_presentable(r.id, public.intevia_clock_statement())
                ORDER BY ev.recorded_at DESC, ev.id DESC LIMIT 1
            ), reserved AS (
                INSERT INTO public.core_applicationnoticepresentation (recipient_id)
                SELECT id FROM chosen WHERE TRUE
                ON CONFLICT (recipient_id) DO NOTHING RETURNING recipient_id
            )
            SELECT c.application_uuid, c.organism_id, c.resulting_state, c.submitted_at, c.name
            FROM chosen c JOIN reserved ON reserved.recipient_id = c.id
        """, [credential.pk, reader.pk, reader.access_epoch,
              "OUTCOME" if office is None else "WITHDRAWAL", office, office])
        row = cursor.fetchone()
    return PresentedNotice(*row) if row else None

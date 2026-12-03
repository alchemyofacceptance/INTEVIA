"""Voting authority at an effective instant and an independent knowledge cut."""

from django.db import connections


def voting_enabled(alias, organism_id, effective_at, known_at):
    """Return whether CQ voting is enabled at an effective time.

    Read cq_settings_values_at for organism_id on alias, with
    effective_at and known_at as the two cuts, and return its
    enabled value. Either time missing raises CQRefused with the
    code CQ_SETTINGS_TIME, before any read. A NULL value raises
    RuntimeError: the settings do not establish whether voting
    is enabled.
    """
    if effective_at is None or known_at is None:
        from src.intevia.services.cq import CQRefused

        raise CQRefused("CQ_SETTINGS_TIME")
    with connections[alias].cursor() as cursor:
        cursor.execute(
            "SELECT (public.cq_settings_values_at(%s,%s,%s)->>'enabled')::boolean",
            [organism_id, effective_at, known_at],
        )
        enabled, = cursor.fetchone()
    if enabled is None:
        raise RuntimeError("The effective CQ settings do not establish whether voting is enabled.")
    return enabled

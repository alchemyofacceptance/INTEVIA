"""The Course's internal reader. No room identifiers, text, votes or certification."""
from django.db import connection
from core import models

STEPS = ("started", "constitution_imported", "board_seated", "rules_confirmed", "chair_elected",
         "decision_carried", "decision_lost", "project_started")


def remember_words(request, receipt):
    """Only the founder's submitted opening words, in the native write transaction."""
    org = getattr(request, "demonstration_key", None)
    if not org:
        return
    with connection.cursor() as cur:
        cur.execute("""
            INSERT INTO demo_written(version)
            SELECT v.version_uuid FROM core_discpostversion v
            JOIN core_discpost p ON p.post_uuid=v.post_uuid AND p.post_number=1
            JOIN core_discthread t ON t.thread_uuid=p.thread_uuid AND t.topic_type='SUGGESTION'
            JOIN core_discpostact a ON a.act_uuid=v.act_uuid AND a.actor_id=p.author_id
            JOIN core_discboard b ON b.board_uuid=a.board_uuid
            JOIN demo_room d ON d.org=b.organism_id AND d.closed IS NULL AND d.founder=p.author_id
            JOIN core_livingorganism l ON l.id=d.org
            WHERE v.version_uuid=%s AND a.execution_xid=pg_current_xact_id()
              AND d.founder=%s AND l.organism_id=%s
              AND (v.version_number=1 OR EXISTS(
                    SELECT FROM demo_written earlier WHERE earlier.version=v.predecessor))
            ON CONFLICT DO NOTHING
        """, [receipt["version"], request.intevia_identity.pk, org])


def steps_for(person):
    """First UTC day for each step in any of this person's demonstrations, or None.

    Call only with the current learner from the authenticated server context.
    Closed rooms retain credit. This is not an HTTP lookup or a reseller decision.
    """
    if not isinstance(person, models.Identity) or person.pk is None:
        raise TypeError("A saved learner is required")
    with connection.cursor() as cursor:
        cursor.execute("""SELECT w.step, w.done_on
            FROM public.core_identity i
            CROSS JOIN LATERAL public.pubcourse_demo_steps_pending_join(i.id) w
            WHERE i.id=%s AND i.identity_id=%s AND i.credential_id=%s""",
            [person.pk, person.identity_id, person.credential_id])
        days = dict(cursor.fetchall())
    return {key: days.get(key) for key in STEPS}

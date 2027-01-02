"""Open the discussion of every active Circle that has none. One-off, safe to repeat.

A Circle's discussion opens when the Circle is activated: a Board's since HG capture CX
(23 Nov 2026), every other Circle's since capture TE3 (22 Dec 2026). Circles activated
before that have none. The command first prints every Circle it would open, then, for
each, asks the discussion service to open it as the person who activated that Circle,
with the request key the activation itself would have used. The service applies its
usual checks to that person. For a Circle that is not a Board, if the service refuses
that person, the command asks again as each person who holds a current place in the
Circle, in the order they took their places. If the service refuses everyone it is
asked about, nothing is written for that Circle and it is reported as skipped.
The command uses no owner or superuser power and bypasses no check; it loads a
person's sign-in record only to name them to the service.
"""
from uuid import UUID, uuid5

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand
from django.db import connections

from src.intevia.services import discussion

# Active Circles with no discussion, each with its latest activation, that activation's
# human enterer, and the people who hold a current place. The discussion service works
# on "default" only.
PENDING = """
    SELECT lo.organism_id, c.circle_uuid, c.kind, a.event_uuid, i.credential_id,
           ARRAY(SELECT pi.credential_id FROM public.core_circleparticipation p
                 JOIN public.core_organismmembership m ON m.id=p.membership_id
                 JOIN public.core_identity pi ON pi.id=m.identity_id
                 WHERE p.circle_id=c.id AND c.kind<>'GOVERNANCE'
                   AND NOT EXISTS (SELECT FROM public.core_circleparticipationend x WHERE x.participation_id=p.id)
                 ORDER BY p.effective_at, p.id) AS members
    FROM public.core_circle c
    JOIN public.core_livingorganism lo ON lo.id=c.parent_organism_id
    JOIN LATERAL (
        SELECT e.event_uuid, e.enterer_identity_id FROM public.core_circlestateevent e
        WHERE e.circle_id=c.id AND e.action='ACTIVATE' AND e.resulting_state='ACTIVE'
        ORDER BY e.sequence DESC LIMIT 1) a ON true
    LEFT JOIN public.core_identity i ON i.id=a.enterer_identity_id
    WHERE public.s015_fold_effective_state('core_circle',c.id,
            public.intevia_clock_statement(),public.intevia_clock_statement())='ACTIVE'
      AND NOT EXISTS (SELECT FROM demo_room d WHERE d.org=lo.id)
      AND NOT EXISTS (SELECT FROM public.core_discboard b WHERE b.circle_id=c.id)
    ORDER BY lo.organism_id, c.circle_uuid"""

SKIP_REASON = ("the discussion could not be opened as the person who activated this Board. "
               "Nothing was written. Ask the Organisation Coordinator to check that person's "
               "sign-in and Board seat before running this again")
CIRCLE_SKIP_REASON = ("the discussion could not be opened as the person who activated this Circle, "
                      "or as anyone who holds a place in it. Nothing was written. Ask the Organisation "
                      "Coordinator to check that the Circle has a member whose sign-in and membership "
                      "are active before running this again")


def label(kind):
    return "Board" if kind == "GOVERNANCE" else "Circle"


class Command(BaseCommand):
    help = "Open the discussion of every active Circle that has none, as the person who activated it."

    def handle(self, *args, **options):
        with connections["default"].cursor() as cursor:
            cursor.execute(PENDING)
            pending = cursor.fetchall()
        for organism, circle, kind, _, _, _ in pending:
            self.stdout.write(f"WOULD OPEN organisation {organism} {label(kind)} {circle}.")
        users = get_user_model().objects
        opened = skipped = 0
        for organism, circle, kind, activation, credential_id, members in pending:
            organism, circle, activation = (UUID(str(value)) for value in (organism, circle, activation))
            # The activator first. Each name is asked once.
            asked = list(dict.fromkeys(key for key in (credential_id, *members) if key is not None))
            done = False
            for key in asked:
                user = users.filter(pk=key).first()
                if user is None:
                    continue
                try:
                    discussion.ensure_board(credential=user, organism_uuid=organism, circle_uuid=circle,
                                            request_uuid=uuid5(activation, "board"))
                except (discussion.DiscussionRefused, discussion.DiscussionUnavailable):
                    continue
                done = True
                break
            if done:
                opened += 1
                self.stdout.write(f"OPENED organisation {organism} {label(kind)} {circle}.")
            else:
                skipped += 1
                reason = SKIP_REASON if kind == "GOVERNANCE" else CIRCLE_SKIP_REASON
                self.stdout.write(f"SKIPPED organisation {organism} {label(kind)} {circle}: {reason}.")
        self.stdout.write(f"Active Circles without a discussion: {len(pending)}. "
                          f"Opened: {opened}. Skipped: {skipped}.")

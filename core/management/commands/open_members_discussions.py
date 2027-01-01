from uuid import UUID, uuid5

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError

from src.intevia.services import discussion


PENDING = """
    SELECT lo.organism_id, ARRAY(
        SELECT i.credential_id FROM public.core_organismmembership m
        JOIN public.core_identity i ON i.id=m.identity_id
        WHERE m.living_organism_id=lo.id AND i.access_state='active'
          AND public.disc_member_state(lo.id,i.id,cut.at_time)='ACTIVE'
        ORDER BY (i.id=lo.founder_identity_id) DESC, m.id
    ) AS candidates
    FROM public.core_livingorganism lo
    CROSS JOIN (SELECT public.intevia_clock_statement() AS at_time) cut
    WHERE public.s015_fold_effective_state('core_livingorganism',lo.id,cut.at_time,cut.at_time)='ACTIVE'
      AND NOT EXISTS (SELECT FROM demo_room d WHERE d.org=lo.id)
      AND NOT EXISTS (SELECT FROM public.core_discboard b WHERE b.organism_id=lo.id AND b.circle_id IS NULL)
    ORDER BY lo.id
"""


class Command(BaseCommand):
    help = "Open each missing members’ discussion once. Existing discussions are left alone."

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true")

    def handle(self, *args, **options):
        pending = discussion._rows(PENDING)
        users = get_user_model().objects
        skipped = 0
        for row in pending:
            org = UUID(str(row["organism_id"]))
            if options["dry_run"]:
                self.stdout.write(f"Missing members’ discussion for {org}")
                continue
            for key in row["candidates"]:
                user = users.filter(pk=key, is_active=True).first()
                if user is None:
                    continue
                try:
                    discussion.ensure_board(credential=user, organism_uuid=org,
                                            request_uuid=uuid5(org, "members-discussion"))
                except (discussion.DiscussionRefused, discussion.DiscussionUnavailable):
                    continue
                self.stdout.write(f"Opened members’ discussion for {org}")
                break
            else:
                self.stderr.write(f"No active member could open the discussion for {org}")
                skipped += 1
        self.stdout.write(f"Missing at start: {len(pending)}")
        if skipped:
            raise CommandError(f"Check active membership and retry for {skipped} organisation(s).")

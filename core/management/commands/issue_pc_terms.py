"""Check or issue real terms on the Alpha on one PC, so that the founding can be rehearsed there by the live road.

The words are approved ones and nothing here is new wording. The account terms are the approved ALPHA-TEST-1 text,
recorded under the PC's own label; the plan terms are Text B (capture WV, ruling WV6). The command opens only the
Alpha on one PC and refuses a website."""

import dataclasses

from django.core.management.base import BaseCommand, CommandError
from django.db import connection, transaction

from core.management.commands import found_intevia as founding, issue_platform_terms as site

USAGE = "Invalid options. Use exactly one of --check or --issue, and --kind account or --kind plan."
REVIEW = "Check the code and its migrations on this PC."
LABEL = "PC-ALPHA-1"


class _PcRelease(site.Release):
    """The account terms release for the Alpha on one PC. Its refusals tell the person to check the code and
    migrations on this PC, not to ask an operator."""
    review = REVIEW


# The same file, size and pin as the test site's approved words, and the pin of the same approval. Only the
# label and the site's name are the PC's own.
ACCOUNT = _PcRelease(**(dataclasses.asdict(site.STAGES["test"]) | dict(stage=founding.PC, app=founding.PC_SITE,
                                                                       label=LABEL)))
# Text B, version 1 on a fresh PC database. Its approval is capture WV, named by its SHA-256.
PLAN = site.Slot(name="1", text="plan_terms_text_b.md", size=2479,
                 pin="9024e4d808335a3dd2cbd8d8300707de2cf9f27aa39556da1bab99a0157cfd17",
                 approval="", approval_size=0,
                 approval_pin="64c0dbf39ea5697dedd5f37d6eb17c83cefe83279f9940761580afcfd208310d")


class Command(BaseCommand):
    """The issue_pc_terms command: checks or records the approved account terms or plan terms on the Alpha on one
    PC, so that the founding can be rehearsed there. It refuses a website."""
    help = "Check or issue real account terms and plan terms on the Alpha on this PC."
    requires_system_checks = []

    def create_parser(self, prog_name, subcommand, **kwargs):
        """Builds the command's parser with abbreviated options turned off. Any invalid option gets one fixed
        refusal that gives the right usage."""
        parser = super().create_parser(prog_name, subcommand, allow_abbrev=False, **kwargs)
        report = parser.error
        parser.error = lambda message: report("REFUSED. Nothing was read or written. " + USAGE)
        return parser

    def add_arguments(self, parser):
        """Takes exactly one of --check or --issue, and --kind account (the default) or plan."""
        action = parser.add_mutually_exclusive_group(required=True)
        action.add_argument("--check", action="store_true", help="Read what is recorded. Writes nothing.")
        action.add_argument("--issue", action="store_true", help="Record the terms.")
        parser.add_argument("--kind", choices=["account", "plan"], default="account")

    def handle(self, *args, **options):
        """Tells the person whether the chosen terms are ready or current, or records them with --issue; --check
        writes nothing. It refuses anywhere but the Alpha on this PC, a terms file that differs from its pinned size
        or digest, and an already open transaction."""
        issue, plan = options["issue"], options["kind"] == "plan"
        done = []
        try:
            founding._this_pc()
            body = (site._read(PLAN.text, "terms", PLAN.size, PLAN.pin, REVIEW) if plan
                    else site._read(ACCOUNT.text, "terms", ACCOUNT.size, ACCOUNT.text_pin, REVIEW))
            site._require(not connection.in_atomic_block and connection.get_autocommit(),
                          "An outer transaction is already open.", "Start a fresh management command.")
            with transaction.atomic(durable=True):
                with connection.cursor() as cursor:
                    cursor.execute("SET TRANSACTION ISOLATION LEVEL READ COMMITTED" + ("" if issue else ", READ ONLY"))
                    cursor.execute("SET LOCAL search_path TO pg_catalog, public, pg_temp")
                    founding._pc_session(cursor)
                    site._schema()
                    if issue:
                        site._plan_lock(cursor) if plan else site._lock(cursor)
                row = site._plan_history(issue, body, PLAN) if plan else site._history(ACCOUNT, issue, body)
                status = "CURRENT" if row else "READY"
                if issue:
                    row = site._plan_insert(body, PLAN) if plan else site._insert(ACCOUNT, body)
                    status = "ISSUED"
                transaction.on_commit(lambda: done.append(True))
            site._require(bool(done), "The database did not confirm completion.", "Run --check.")
            if plan:
                return (f"{status}  site={founding.PC_SITE}  kind=plan  version={PLAN.name}  bytes={PLAN.size}\n"
                        f"Terms SHA-256 (64) {PLAN.pin}\nIn force now: {site._in_force()}")
            return (f"{status}  site={founding.PC_SITE}  label={LABEL}  bytes={ACCOUNT.size}\n"
                    f"Terms SHA-256 (64) {ACCOUNT.text_pin}"
                    + (f"\nVersion {row.terms_version_uuid}" if row is not None else ""))
        except (Exception, KeyboardInterrupt) as error:
            cause = str(error).strip() if isinstance(error, site.Refusal) else f"The command failed while working. {REVIEW}"
            raise CommandError(f"REFUSED. {cause} " + ("Run --check to see what was recorded." if issue
                                                         else "Nothing was written.")) from None

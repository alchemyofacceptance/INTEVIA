"""Check or issue the approved first platform terms on the Alpha test website."""

import hashlib
import os
import stat
import unicodedata
from datetime import timezone
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import connection, transaction
from django.db.migrations.executor import MigrationExecutor

from core.models import PlatformTermsVersion
from intevia import fly_database
from src.intevia.services.clock import STATEMENT, database_now
from src.intevia.services.identity_service import LearnerRegistrationService


APP = "intevia-alpha-test"
TEST = fly_database.target("test")
LABEL = "ALPHA-TEST-1"
TEXT_PIN = "52da5a961539e0ab4933d9f96a731d10c537afe38a67afc2da9b9661f14afac9"
DECISION_PIN = "c352d46b780ac80324ee3e963da3454c46b94015b63faaec6d44497fcf33f3d8"
FILES = Path(__file__).parents[2] / "platform_terms"
LOCK = int(hashlib.sha256(b"INTEVIA:PLATFORM_TERMS:ISSUE:1").hexdigest()[:15], 16)
REVIEW = "Ask the operator to check the reviewed test release."
RECHECK = "Reconnect and run --check before any further action."
USAGE = "Invalid options. Use --stage test and exactly one of --check or --issue."


class Refusal(Exception):
    pass


def _require(ok, cause, remedy=REVIEW):
    if not ok:
        raise Refusal(f"{cause} {remedy}")


def _read(name, kind, size, pin):
    path = FILES / name
    try:
        before = path.lstat()
        _require(not FILES.is_symlink() and not FILES.is_junction()
                 and stat.S_ISREG(before.st_mode) and before.st_nlink == 1,
                 f"The {kind} file is linked or is not a regular file.")
        with open(path, "rb", opener=_open_regular) as stream:
            opened = os.fstat(stream.fileno())
            _require(os.path.samestat(before, opened) and opened.st_nlink == 1,
                     f"The {kind} file changed while opening.")
            data = stream.read(size + 1)
    except OSError:
        raise Refusal(f"The {kind} file is missing or unreadable. {REVIEW}") from None
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        raise Refusal(f"The {kind} file is not valid UTF-8. {REVIEW}") from None
    _require(text.strip() and all(c == "\n" or unicodedata.category(c) not in ("Cc", "Cf")
                                  for c in text),
             f"The {kind} file is blank or contains unsafe characters.")
    _require(len(data) == size and hashlib.sha256(data).hexdigest() == pin,
             f"The {kind} bytes do not match the approved digest.")
    return text


def _open_regular(path, flags):
    return os.open(path, flags | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))


def _approved_body():
    body = _read("alpha_test_1.txt", "terms", 808, TEXT_PIN)
    decision = _read("alpha_test_1_approval.txt", "approval", 376, DECISION_PIN)
    binding = [
        f"Terms SHA-256 {TEXT_PIN}",
        "Size 808 bytes",
        f"Label {LABEL}",
        f"App {APP}",
        "First issue only.",
        "Not for production.",
    ]
    _require(decision.splitlines()[1:-1] == binding,
             "The approval does not cover this text, target, label and first issue.")
    return body


def _configuration():
    return settings.SETTINGS_MODULE, os.environ, connection.settings_dict


def _target(stage):
    module, env, db = _configuration()
    _require(stage == "test" and module == "intevia.fly_settings"
             and env.get("INTEVIA_FLY_STAGE") == "test" and env.get("FLY_APP_NAME") == APP
             and env.get("INTEVIA_MODE") == "live",
             "This is not the live Alpha test website.",
             "Use the serving intevia-alpha-test Machine with intevia.fly_settings.")
    try:
        target = fly_database.checked(env)
    except ValueError as error:
        raise Refusal(f"{error} {REVIEW}") from None
    expected = TEST.connection
    _require(target == TEST and db["ENGINE"] == "django.db.backends.postgresql"
             and (db["HOST"], db["PORT"], db["NAME"], db["USER"]) ==
             (TEST.host, expected["INTEVIA_POSTGRES_PORT"], expected["INTEVIA_POSTGRES_DB"], "intevia_web")
             and db["OPTIONS"] == {"sslmode": expected["INTEVIA_POSTGRES_SSLMODE"],
                                   "gssencmode": "disable", "connect_timeout": 5},
             "The direct test endpoint, transport, database or web login is wrong.")


def _connection_facts(cursor):
    info = connection.connection.info
    endpoint = info.host, info.port, info.dbname, info.user
    cursor.execute("""
        SELECT current_database(), current_user, session_user, inet_server_port(),
               current_setting('server_version_num')::int / 10000,
               (SELECT ssl FROM pg_stat_ssl WHERE pid=pg_backend_pid()),
               (SELECT encrypted FROM pg_stat_gssapi WHERE pid=pg_backend_pid()),
               NOT r.rolsuper AND NOT r.rolcreaterole AND NOT r.rolcreatedb
               AND NOT r.rolbypassrls AND NOT r.rolreplication
               AND NOT pg_has_role(current_user, d.datdba, 'MEMBER')
               AND NOT EXISTS (
                   SELECT FROM pg_class c WHERE c.relnamespace='public'::regnamespace
                   AND c.relkind IN ('r','p','S') AND pg_has_role(current_user,c.relowner,'MEMBER'))
        FROM pg_roles r, pg_database d
        WHERE r.rolname=current_user AND d.datname=current_database()
    """)
    return endpoint, cursor.fetchone()


def _session(cursor):
    endpoint, actual = _connection_facts(cursor)
    name = TEST.connection["INTEVIA_POSTGRES_DB"]
    port = int(TEST.connection["INTEVIA_POSTGRES_PORT"])
    _require(endpoint == (TEST.host, port, name, "intevia_web"),
             "The connected endpoint is not the approved test endpoint.")
    _require(actual is not None, "The database role could not be identified.")
    expected = (name, "intevia_web", "intevia_web", port, 17, False, False, True)
    fields = ("database", "current role", "session login", "port", "server version",
              "SSL transport", "GSS transport", "role limits")
    for field, value, required in zip(fields, actual, expected, strict=True):
        _require(value == required, f"The {field} failed the website checks.",
                 "Verify the private PostgreSQL 17 route and ordinary web role. Never use an administrator.")


def _schema():
    executor = MigrationExecutor(connection)
    loader = executor.loader
    loader.check_consistent_history(connection)
    _require(not executor.migration_plan(loader.graph.leaf_nodes())
             and not (loader.applied_migrations.keys() - loader.disk_migrations.keys()),
             "The schema does not match this image.", "Have the operator check the deployment and migrations.")


def _guards(cursor):
    expected = {
        ("learnerregistration", "p1_learnerregistration_terms", 7, "p1_guard_learnerregistration_terms"),
        ("learnerregistration", "p1_learnerregistration_commitment", 7, "p1_assign_registration_commitment"),
        ("registrationreceipt", "p1_registrationreceipt_assign", 7, "p1_assign_registrationreceipt"),
        ("identity", "s015_0022_guard_identity_resolution", 5, "s015_0022_guard_identity_resolution"),
        ("identity", "p1_identity_username_equal", 21, "p1_guard_identity_username_equal"),
    }
    for table in ("platformtermsversion", "platformtermsacceptance", "registrationreceipt", "learnerregistration"):
        prefix = "sb_" if table.startswith("platform") else "p1_"
        if table != "registrationreceipt":
            expected.add((table, prefix + table + "_record_time", 7, "s3_assign_record_time"))
        expected.add((table, prefix + table + "_immutable", 27, "s015_refuse_row_mutation"))
        expected.add((table, "s015_" + table + "_truncate_immutable", 34, "s015_refuse_row_mutation"))
    cursor.execute("""
        SELECT substr(c.relname,6), t.tgname, t.tgtype, f.proname
        FROM pg_trigger t JOIN pg_class c ON c.oid=t.tgrelid JOIN pg_proc f ON f.oid=t.tgfoid
        WHERE c.relnamespace='public'::regnamespace AND f.pronamespace='public'::regnamespace
          AND t.tgname=ANY(%s) AND t.tgenabled IN ('O','A') AND t.tgqual IS NULL
          AND (c.relname <> 'core_identity' OR (t.tgdeferrable AND t.tginitdeferred))
          AND current_setting('session_replication_role')='origin'
    """, [[row[1] for row in expected]])
    _require(set(cursor.fetchall()) == expected, "A required terms or registration guard is missing or inactive.")
    cursor.execute("""
        SELECT has_table_privilege('public.core_platformtermsversion','SELECT')
               AND has_table_privilege('public.core_platformtermsversion','INSERT')
               AND NOT row_security_active('public.core_platformtermsversion'),
               has_sequence_privilege(pg_get_serial_sequence('public.core_platformtermsversion','id'),
                                      'USAGE, UPDATE'),
               has_function_privilege('public.intevia_clock_instant()', 'EXECUTE')
               AND has_function_privilege('public.intevia_clock_statement()', 'EXECUTE'),
               has_function_privilege('pg_catalog.pg_try_advisory_xact_lock(bigint)', 'EXECUTE')
    """)
    for allowed, need in zip(cursor.fetchone(), ("terms table", "terms sequence", "INTEVIA Clock", "issue lock")):
        _require(allowed, f"The web role lacks the required access to the {need}.",
                 "Ask the operator to check permissions. Never retry as administrator.")


def _lock(cursor):
    cursor.execute("SELECT pg_try_advisory_xact_lock(%s)", [LOCK])
    _require(cursor.fetchone() == (True,), "Another issue is running.", "Wait for it to finish and run --check.")


def _current(now):
    return LearnerRegistrationService._latest_terms_version(effective_at=now, received_at=now)


def _values(body):
    authority = "human-governor:sha256:" + DECISION_PIN
    return dict(version_label=LABEL, text_body=body, text_commitment="s015r1:" + TEXT_PIN,
                cited_rulings=[authority], published_by_authority_reference=authority,
                is_fixture=False, effective_until=None, supersedes_id=None)


def _verify(row, body, now):
    _require(all(getattr(row, k) == v for k, v in _values(body).items())
             and hashlib.sha256(row.text_body.encode("utf-8")).hexdigest() == TEXT_PIN
             and row.recorded_at is not None and row.effective_from <= row.recorded_at <= now,
             "The stored terms, approval or times differ from the approved issue.",
             "Stop and have the issue history reviewed.")
    selected = _current(now)
    _require(selected is not None and selected.terms_version_uuid == row.terms_version_uuid,
             "Registration does not select the stored version.", "Stop and have the selection checked.")


def _history(issue, body):
    rows = list(PlatformTermsVersion.objects.all())
    if not rows:
        return None
    if not issue and len(rows) == 1 and rows[0].version_label == LABEL:
        _verify(rows[0], body, database_now())
        return rows[0]
    _require(all(row.version_label != LABEL for row in rows), "The label has already been used.",
             "Run --check and continue only on a sole CURRENT match." if issue else
             "Multiple entries exist. Stop and have the history reviewed.")
    _require(_current(database_now()) is None, "Different terms are in force.",
             "Stop and ask for a decision on existing terms.")
    raise Refusal("Other terms history exists. Stop and have the history reviewed.")


def _insert(body):
    when = database_now()
    row = PlatformTermsVersion(effective_from=when, **_values(body))
    identity = row.terms_version_uuid
    try:
        row.save(force_insert=True)
    except Exception:
        raise Refusal("The database did not confirm the first insert. Check the table, sequence and guards.") from None
    row.refresh_from_db()
    _require(row.terms_version_uuid == identity and row.effective_from == when
             and PlatformTermsVersion.objects.count() == 1,
             "The issue identity, start or number of versions changed during storage.")
    _verify(row, body, database_now())
    return row


def _receipt(status, row):
    lines = [
        f"{status}  stage=test  app={APP}  label={LABEL}  bytes=808",
        f"Terms SHA-256 (64) {TEXT_PIN}",
        f"Approval SHA-256 (64) {DECISION_PIN}",
    ]
    if row is not None:
        lines.extend([
            f"Version {row.terms_version_uuid}",
            f"Effective UTC {row.effective_from.astimezone(timezone.utc).isoformat()}",
            f"Recorded UTC {row.recorded_at.astimezone(timezone.utc).isoformat()}",
        ])
    return "\n".join(lines)


class Command(BaseCommand):
    help = "Check the approved Alpha test terms or issue them once on the live test website."
    requires_system_checks = []

    def create_parser(self, prog_name, subcommand, **kwargs):
        parser = super().create_parser(prog_name, subcommand, allow_abbrev=False, **kwargs)
        parse = parser.parse_args

        def parse_once(args=None, namespace=None):
            if args is not None:
                names = [arg.partition("=")[0] for arg in args]
                if any(names.count(name) > 1 for name in ("--stage", "--issue", "--check")):
                    parser.error(USAGE)
            return parse(args, namespace)

        parser.parse_args = parse_once
        report = parser.error
        parser.error = lambda message: report("REFUSED. No write attempted. " + USAGE)
        return parser

    def add_arguments(self, parser):
        parser.add_argument("--stage", required=True, choices=["test"])
        action = parser.add_mutually_exclusive_group(required=True)
        action.add_argument("--check", action="store_true", help="Read the issue state without writing.")
        action.add_argument("--issue", action="store_true", help="Issue only on an empty terms history.")

    def handle(self, *args, **options):
        step = "Checking the action and website"
        writing = committing = False
        confirmed = False

        def committed():
            nonlocal confirmed
            confirmed = True

        try:
            issue = options["issue"]
            _require(type(issue) is bool and type(options["check"]) is bool and issue != options["check"],
                     "The action is unclear.", USAGE)
            _target(options["stage"])
            step = "Checking the release files"
            body = _approved_body()
            step = "Opening the direct test database connection"
            _require(not connection.in_atomic_block and connection.get_autocommit(),
                     "An outer transaction is already open.", "Start a fresh management command.")
            with transaction.atomic(durable=True):
                with connection.cursor() as cursor:
                    step = "Starting a separate database transaction"
                    if issue:
                        cursor.execute("SET TRANSACTION ISOLATION LEVEL READ COMMITTED")
                    else:
                        cursor.execute("SET TRANSACTION ISOLATION LEVEL READ COMMITTED, READ ONLY")
                    cursor.execute("SET LOCAL search_path TO pg_catalog, public, pg_temp")
                    step = "Verifying the connected database and web role"
                    cursor.execute("SELECT pg_is_in_recovery(), current_setting('default_transaction_read_only')")
                    _require(cursor.fetchone() == (False, "off"), "The database is in recovery or read-only.",
                             "Have the operator verify the direct writer endpoint.")
                    _session(cursor)
                    step = "Checking the migration plan"
                    _schema()
                    step = "Checking the installed guards and permissions"
                    _guards(cursor)
                    step = "Reading the INTEVIA Clock"
                    database_now()
                    database_now(cut=STATEMENT)
                    if issue:
                        step = "Taking the platform terms lock"
                        _lock(cursor)
                step = "Reading platform terms history"
                row = _history(issue, body)
                status = "CURRENT" if row else "READY"
                if issue:
                    writing = True
                    step = "Writing and reading back the first issue"
                    row = _insert(body)
                    status = "ISSUED"
                receipt = _receipt(status, row)
                transaction.on_commit(committed)
                committing = True
            if not confirmed:
                raise Refusal("The database did not confirm completion.")
            return receipt
        except (Exception, KeyboardInterrupt) as error:
            cause = str(error) if isinstance(error, Refusal) else f"{step} failed. {REVIEW}"
            if writing and committing:
                message = f"Commit acknowledgement was lost. Outcome unknown. {RECHECK}"
            elif writing:
                if (connection.connection is None or connection.closed_in_transaction
                        or connection.connection.closed or connection.in_atomic_block):
                    message = f"{cause} Rollback unconfirmed. Outcome unknown. {RECHECK}"
                else:
                    message = f"{cause} Transaction rolled back. Run --check."
            else:
                message = f"{cause} No write attempted."
            raise CommandError("REFUSED. " + message) from None

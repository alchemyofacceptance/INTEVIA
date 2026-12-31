"""Check or issue the approved first platform terms on one stage's live website: test, or Production.

With --kind plan, check or record the plan terms an organisation accepts, on the same website."""

import hashlib
import os
import stat
import unicodedata
from dataclasses import dataclass
from datetime import timezone
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import connection, transaction
from django.db.migrations.executor import MigrationExecutor

from core.models import OrganismEntitlementPolicyText, PlatformTermsVersion
from intevia import fly_database
from src.intevia.services.clock import STATEMENT, database_now
from src.intevia.services.identity_service import LearnerRegistrationService


@dataclass(frozen=True)
class Release:
    # Everything one stage may record, held together: its app, its database, its label, its two files
    # and their pins. No part is read from anywhere else, so one stage's words cannot be recorded at another.
    stage: str
    app: str
    cluster: str
    label: str
    text: str
    size: int
    text_pin: str
    approval: str
    approval_size: int
    approval_pin: str

    @property
    def target(self):
        # Test uses its private volume. Production names one cluster, and no other is accepted.
        return fly_database.target(self.stage, "production:" + self.cluster if self.cluster else None)

    @property
    def site(self):
        return "Alpha " + self.stage

    @property
    def review(self):
        return _review(self.stage)

    @property
    def binding(self):
        # The lines the approval must carry between its first and last. The scope line comes from the
        # stage itself, so an approval given for one stage never reads as an approval for the other.
        # The cluster is pinned in this record alone: the approved words do not change with the database.
        return [f"Terms SHA-256 {self.text_pin}", f"Size {self.size} bytes", f"Label {self.label}",
                f"App {self.app}", "First issue only.",
                "Not for production." if self.stage == "test" else "For production."]


FILES = Path(__file__).parents[2] / "platform_terms"
# Each site has its own approved account terms and approval.
STAGES = {
    "test": Release(
        stage="test", app="intevia-alpha-test", cluster="", label="ALPHA-TEST-1",
        text="alpha_test_1.txt", size=808,
        text_pin="52da5a961539e0ab4933d9f96a731d10c537afe38a67afc2da9b9661f14afac9",
        approval="alpha_test_1_approval.txt", approval_size=376,
        approval_pin="c352d46b780ac80324ee3e963da3454c46b94015b63faaec6d44497fcf33f3d8"),
    "production": Release(
        stage="production", app="intevia-alpha-production", cluster="3x9jv028vzp06qp7", label="ALPHA-PRODUCTION-1",
        text="alpha_production_1.txt", size=929,
        text_pin="003e4e960e4b717f2b6d6341733339e5052157e9c45231e743590383240057c3",
        approval="alpha_production_1_approval.txt", approval_size=383,
        approval_pin="d8ebdfc66efc6f2cc9a66460376cf10e539031575ccec388957a8d2132dbfef6"),
}
LOCK = int(hashlib.sha256(b"INTEVIA:PLATFORM_TERMS:ISSUE:1").hexdigest()[:15], 16)
RECHECK = "Reconnect and run --check before any further action."
USAGE = ("Invalid options. Use --stage test or --stage production, exactly one of --check or --issue, "
         "and --kind account or --kind plan.")
SHUT = ("No approved terms are on file for {stage}. This stage stays shut until an approved text and its "
        "approval are on file with their pins.")
PLAN_LOCK = int(hashlib.sha256(b"INTEVIA:PLAN_TERMS:RECORD:1").hexdigest()[:15], 16)


@dataclass(frozen=True)
class Slot:
    # What the Human Governor approved as plan terms for one site. name is the version number.
    # Both files are under core/platform_terms.
    name: str
    text: str
    size: int
    pin: str
    approval: str
    approval_size: int
    approval_pin: str


# One slot for the plan terms of each site. A slot is filled only with a text, its size and SHA-256, its version
# number and his approval's file, size and SHA-256. Both sites hold Text B with separate approvals.
# The account terms of each site are in STAGES above.
SLOTS = {
    ("plan", "test"): Slot(
        name="1", text="plan_terms_text_b.md", size=2479,
        pin="9024e4d808335a3dd2cbd8d8300707de2cf9f27aa39556da1bab99a0157cfd17",
        approval="plan_terms_text_b_test_approval.txt", approval_size=436,
        approval_pin="edd8c57994bba7eeab441b51c7fbe857e7794f8327eb1c4717ee3eb605b5edbd"),
    ("plan", "production"): Slot(
        name="1", text="plan_terms_text_b.md", size=2479,
        pin="9024e4d808335a3dd2cbd8d8300707de2cf9f27aa39556da1bab99a0157cfd17",
        approval="plan_terms_text_b_production_approval.txt", approval_size=387,
        approval_pin="ad26d142d3f5de8ad3df6e57b90e9ba1721de5cfbe6fa5e94c7510262676d260"),
}


def _review(stage):
    return f"Ask the operator to check the reviewed {stage} release."


class Refusal(Exception):
    pass


def _require(ok, cause, remedy):
    if not ok:
        raise Refusal(f"{cause} {remedy}")


def _read(name, kind, size, pin, review):
    path = FILES / name
    try:
        before = path.lstat()
        _require(not FILES.is_symlink() and not FILES.is_junction()
                 and stat.S_ISREG(before.st_mode) and before.st_nlink == 1,
                 f"The {kind} file is linked or is not a regular file.", review)
        with open(path, "rb", opener=_open_regular) as stream:
            opened = os.fstat(stream.fileno())
            _require(os.path.samestat(before, opened) and opened.st_nlink == 1,
                     f"The {kind} file changed while opening.", review)
            data = stream.read(size + 1)
    except OSError:
        raise Refusal(f"The {kind} file is missing or unreadable. {review}") from None
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        raise Refusal(f"The {kind} file is not valid UTF-8. {review}") from None
    _require(text.strip() and all(c == "\n" or unicodedata.category(c) not in ("Cc", "Cf")
                                  for c in text),
             f"The {kind} file is blank or contains unsafe characters.", review)
    _require(len(data) == size and hashlib.sha256(data).hexdigest() == pin,
             f"The {kind} bytes do not match the approved digest.", review)
    return text


def _open_regular(path, flags):
    return os.open(path, flags | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))


def _approved_body(release):
    body = _read(release.text, "terms", release.size, release.text_pin, release.review)
    decision = _read(release.approval, "approval", release.approval_size, release.approval_pin, release.review)
    _require(decision.splitlines()[1:-1] == release.binding,
             "The approval does not cover this text, target, label and first issue.", release.review)
    return body


def _configuration():
    return settings.SETTINGS_MODULE, os.environ, connection.settings_dict


def _target(stage, release):
    module, env, db = _configuration()
    _require(stage == release.stage and module == "intevia.fly_settings"
             and env.get("INTEVIA_FLY_STAGE") == release.stage and env.get("FLY_APP_NAME") == release.app
             and env.get("INTEVIA_MODE") == "live",
             f"This is not the live {release.site} website.",
             f"Use the serving {release.app} Machine with intevia.fly_settings.")
    try:
        target = fly_database.checked(env)
    except ValueError as error:
        raise Refusal(f"{error} {release.review}") from None
    approved = release.target
    expected = approved.connection
    options = {"sslmode": expected["INTEVIA_POSTGRES_SSLMODE"], "gssencmode": "disable", "connect_timeout": 5}
    if approved.cluster:
        # The certificate is checked against the system bundle, and the host name with it.
        options["sslrootcert"] = expected["INTEVIA_POSTGRES_SSLROOTCERT"]
    _require(target == approved and db["ENGINE"] == "django.db.backends.postgresql"
             and (db["HOST"], db["PORT"], db["NAME"], db["USER"]) ==
             (approved.host, expected["INTEVIA_POSTGRES_PORT"], expected["INTEVIA_POSTGRES_DB"], "intevia_web")
             and db["OPTIONS"] == options,
             f"The direct {release.stage} endpoint, transport, database or web login is wrong.", release.review)


def _connection_facts(cursor):
    # Whether the connection is encrypted is asked at this end, where the certificate is checked. Production's host ends
    # the encryption in front of its database, whose own answer is then always no.
    info, encrypted = connection.connection.info, bool(connection.connection.pgconn.ssl_in_use)
    endpoint = info.host, info.port, info.dbname, info.user
    cursor.execute("""
        SELECT current_database(), current_user, session_user, inet_server_port(),
               current_setting('server_version_num')::int / 10000,
               %s,
               (SELECT encrypted FROM pg_stat_gssapi WHERE pid=pg_backend_pid()),
               NOT r.rolsuper AND NOT r.rolcreaterole AND NOT r.rolcreatedb
               AND NOT r.rolbypassrls AND NOT r.rolreplication
               AND NOT pg_has_role(current_user, d.datdba, 'MEMBER')
               AND NOT EXISTS (
                   SELECT FROM pg_class c WHERE c.relnamespace='public'::regnamespace
                   AND c.relkind IN ('r','p','S') AND pg_has_role(current_user,c.relowner,'MEMBER'))
        FROM pg_roles r, pg_database d
        WHERE r.rolname=current_user AND d.datname=current_database()
    """, [encrypted])
    return endpoint, cursor.fetchone()


def _session(cursor, release):
    endpoint, actual = _connection_facts(cursor)
    approved = release.target
    name = approved.connection["INTEVIA_POSTGRES_DB"]
    port = int(approved.connection["INTEVIA_POSTGRES_PORT"])
    _require(endpoint == (approved.host, port, name, "intevia_web"),
             f"The connected endpoint is not the approved {release.stage} endpoint.", release.review)
    _require(actual is not None, "The database role could not be identified.", release.review)
    # A cluster is reached over a checked certificate, so this end must report SSL.
    expected = (name, "intevia_web", "intevia_web", port, 17, bool(approved.cluster), False, True)
    route = "direct" if approved.cluster else "private"
    fields = ("database", "current role", "session login", "port", "server version",
              "SSL transport", "GSS transport", "role limits")
    for field, value, required in zip(fields, actual, expected, strict=True):
        _require(value == required, f"The {field} failed the website checks.",
                 f"Verify the {route} PostgreSQL 17 route and ordinary web role. Never use an administrator.")


def _schema():
    executor = MigrationExecutor(connection)
    loader = executor.loader
    loader.check_consistent_history(connection)
    _require(not executor.migration_plan(loader.graph.leaf_nodes())
             and not (loader.applied_migrations.keys() - loader.disk_migrations.keys()),
             "The schema does not match this image.", "Have the operator check the deployment and migrations.")


def _guard_rows(cursor, names):
    # Each row names the trigger's own table in full and, by name, the columns it was made for: empty
    # when it was made for every column. Both are compared with what the migrations install.
    cursor.execute("""
        SELECT c.relname, t.tgname, t.tgtype, f.proname,
               (SELECT coalesce(string_agg(a.attname::text, ',' ORDER BY a.attname), '')
                FROM pg_attribute a WHERE a.attrelid=t.tgrelid AND a.attnum=ANY(t.tgattr))
        FROM pg_trigger t JOIN pg_class c ON c.oid=t.tgrelid JOIN pg_proc f ON f.oid=t.tgfoid
        WHERE c.relnamespace='public'::regnamespace AND f.pronamespace='public'::regnamespace
          AND t.tgname=ANY(%s) AND t.tgenabled IN ('O','A') AND t.tgqual IS NULL
          AND (c.relname <> 'core_identity' OR (t.tgdeferrable AND t.tginitdeferred))
          AND current_setting('session_replication_role')='origin'
    """, [names])
    return cursor.fetchall()


def _guards(cursor, review):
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
    tables = {name: "core_" + table for table, name, _, _ in expected}
    # The one guard installed for a single column (migration 0043). Every other guard is installed for all.
    columns = {"p1_identity_username_equal": "canonical_username"}
    expected = {(tables[name], name, kind, function, columns.get(name, ""))
                for _, name, kind, function in expected}
    found = _guard_rows(cursor, sorted(tables))
    # C1-1679. Each fault is refused by its own sentence before the whole set is compared.
    _require(all(row[0] == tables.get(row[1]) for row in found),
             "A terms or registration guard is on another table.", review)
    _require(all(row[4] == columns.get(row[1], "") for row in found),
             "A terms or registration guard does not cover the columns it was installed for.", review)
    _require(set(found) == expected, "A required terms or registration guard is missing or inactive.", review)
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


def _values(release, body):
    authority = "human-governor:sha256:" + release.approval_pin
    return dict(version_label=release.label, text_body=body, text_commitment="s015r1:" + release.text_pin,
                cited_rulings=[authority], published_by_authority_reference=authority,
                is_fixture=False, effective_until=None, supersedes_id=None)


def _verify(release, row, body, now):
    _require(all(getattr(row, k) == v for k, v in _values(release, body).items())
             and hashlib.sha256(row.text_body.encode("utf-8")).hexdigest() == release.text_pin
             and row.recorded_at is not None and row.effective_from <= row.recorded_at <= now,
             "The stored terms, approval or times differ from the approved issue.",
             "Stop and have the issue history reviewed.")
    selected = _current(now)
    _require(selected is not None and selected.terms_version_uuid == row.terms_version_uuid,
             "Registration does not select the stored version.", "Stop and have the selection checked.")


def _history(release, issue, body):
    rows = list(PlatformTermsVersion.objects.all())
    if not rows:
        return None
    if not issue and len(rows) == 1 and rows[0].version_label == release.label:
        _verify(release, rows[0], body, database_now())
        return rows[0]
    _require(all(row.version_label != release.label for row in rows), "The label has already been used.",
             "Run --check and continue only on a sole CURRENT match." if issue else
             "Multiple entries exist. Stop and have the history reviewed.")
    _require(_current(database_now()) is None, "Different terms are in force.",
             "Stop and ask for a decision on existing terms.")
    raise Refusal("Other terms history exists. Stop and have the history reviewed.")


def _insert(release, body):
    when = database_now()
    row = PlatformTermsVersion(effective_from=when, **_values(release, body))
    identity = row.terms_version_uuid
    try:
        row.save(force_insert=True)
    except Exception:
        raise Refusal("The database did not confirm the first insert. Check the table, sequence and guards.") from None
    row.refresh_from_db()
    _require(row.terms_version_uuid == identity and row.effective_from == when
             and PlatformTermsVersion.objects.count() == 1,
             "The issue identity, start or number of versions changed during storage.", release.review)
    _verify(release, row, body, database_now())
    return row


def _receipt(release, status, row):
    lines = [
        f"{status}  stage={release.stage}  app={release.app}  label={release.label}  bytes={release.size}",
        f"Terms SHA-256 (64) {release.text_pin}",
        f"Approval SHA-256 (64) {release.approval_pin}",
    ]
    if row is not None:
        lines.extend([
            f"Version {row.terms_version_uuid}",
            f"Effective UTC {row.effective_from.astimezone(timezone.utc).isoformat()}",
            f"Recorded UTC {row.recorded_at.astimezone(timezone.utc).isoformat()}",
        ])
    return "\n".join(lines)


def _slot_body(slot, release):
    body = _read(slot.text, "terms", slot.size, slot.pin, release.review)
    decision = _read(slot.approval, "approval", slot.approval_size, slot.approval_pin, release.review)
    binding = [
        f"Terms SHA-256 {slot.pin}",
        f"Size {slot.size} bytes",
        f"Version {slot.name}",
        f"App {release.app}",
        "Kind plan",
        "A new version. Nothing is rewritten.",
        "For production." if release.stage == "production" else "Not for production.",
    ]
    _require(decision.splitlines()[1:-1] == binding,
             "The approval does not cover this text, kind, target and label or version.", release.review)
    return body


def _in_force():
    row = OrganismEntitlementPolicyText.objects.order_by("-policy_version").first()
    return f"version {row.policy_version}, SHA-256 (64) {row.text_sha256}" if row else "none"


def _empty(stage):
    raise Refusal(f"No plan terms are approved for the {stage} site. Missing: the approved text's file, "
                  "its size and SHA-256, its version number, and the Human Governor's approval file with its size "
                  f"and SHA-256. In force now: {_in_force()}.")


def _plan_guards(cursor, review):
    table = "organismentitlementpolicytext"
    expected = {
        (table, "s015_" + table + "_record_time", 7, "s3_assign_record_time"),
        (table, "s015_" + table + "_validate", 7, "s015_guard_organismentitlementpolicytext"),
        (table, "s015_" + table + "_immutable", 27, "s015_refuse_row_mutation"),
        (table, "s015_" + table + "_truncate_immutable", 34, "s015_refuse_row_mutation"),
    }
    cursor.execute("""
        SELECT substr(c.relname,6), t.tgname, t.tgtype, f.proname
        FROM pg_trigger t JOIN pg_class c ON c.oid=t.tgrelid JOIN pg_proc f ON f.oid=t.tgfoid
        WHERE c.relnamespace='public'::regnamespace AND f.pronamespace='public'::regnamespace
          AND t.tgname=ANY(%s) AND t.tgenabled IN ('O','A') AND t.tgqual IS NULL
          AND current_setting('session_replication_role')='origin'
    """, [[row[1] for row in expected]])
    _require(set(cursor.fetchall()) == expected, "A required plan terms guard is missing or inactive.", review)
    cursor.execute("""
        SELECT has_table_privilege('public.core_organismentitlementpolicytext','SELECT')
               AND has_table_privilege('public.core_organismentitlementpolicytext','INSERT')
               AND NOT row_security_active('public.core_organismentitlementpolicytext'),
               has_sequence_privilege(pg_get_serial_sequence('public.core_organismentitlementpolicytext','id'),
                                      'USAGE, UPDATE'),
               has_function_privilege('pg_catalog.pg_try_advisory_xact_lock(bigint)', 'EXECUTE')
    """)
    for allowed, need in zip(cursor.fetchone(), ("plan terms table", "plan terms sequence", "record lock")):
        _require(allowed, f"The web role lacks the required access to the {need}.",
                 "Ask the operator to check permissions. Never retry as administrator.")


def _plan_lock(cursor):
    cursor.execute("SELECT pg_try_advisory_xact_lock(%s)", [PLAN_LOCK])
    _require(cursor.fetchone() == (True,), "Another record of plan terms is running.",
             "Wait for it to finish and run --check.")


def _plan_matches(row, body, slot):
    return (row.policy_version == int(slot.name) and row.accepted_text == body and row.text_sha256 == slot.pin
            and hashlib.sha256(row.accepted_text.encode("utf-8")).hexdigest() == slot.pin)


def _plan_history(issue, body, slot):
    version = int(slot.name)
    rows = {row.policy_version: row for row in OrganismEntitlementPolicyText.objects.all()}
    latest = max(rows, default=0)
    same = rows.get(version)
    if same is not None:
        _require(_plan_matches(same, body, slot), f"Version {version} is recorded with a different text.",
                 "Nothing is rewritten. Stop and have the plan terms history reviewed.")
        _require(not issue, f"Version {version} is already recorded.",
                 "Run --check. A change to the plan terms is a new version with its own approval.")
        _require(version == latest, f"Version {version} is recorded, but version {latest} is in force.",
                 "Stop and have the plan terms history reviewed.")
        return same
    _require(all(row.text_sha256 != slot.pin for row in rows.values()),
             "This text is already recorded under another version.",
             "Stop and have the plan terms history reviewed.")
    _require(version == latest + 1, f"The next plan terms version is {latest + 1}, not {version}.",
             "A later version takes the next number. Check the approval.")
    return None


def _plan_insert(body, slot):
    row = OrganismEntitlementPolicyText(policy_version=int(slot.name), accepted_text=body, text_sha256=slot.pin)
    try:
        row.save(force_insert=True)
    except Exception:
        raise Refusal("The database did not confirm the new version. Check the table, sequence and guards.") from None
    row.refresh_from_db()
    latest = OrganismEntitlementPolicyText.objects.order_by("-policy_version").first()
    _require(_plan_matches(row, body, slot) and row.recorded_at is not None and latest.pk == row.pk,
             "The stored plan terms differ from the approved text, or are not the version in force.",
             "Stop and have the plan terms history reviewed.")
    return row


def _plan_receipt(release, status, row, slot):
    lines = [
        f"{status}  stage={release.stage}  app={release.app}  kind=plan  version={slot.name}  bytes={slot.size}",
        f"Terms SHA-256 (64) {slot.pin}",
        f"Approval SHA-256 (64) {slot.approval_pin}",
    ]
    if row is not None:
        lines.append(f"Recorded UTC {row.recorded_at.astimezone(timezone.utc).isoformat()}")
    lines.append(f"In force now: {_in_force()}")
    return "\n".join(lines)


class Command(BaseCommand):
    help = ("Check one stage's approved platform terms or issue them once on that stage's live website. "
            "With --kind plan, check or record that website's plan terms.")
    requires_system_checks = []

    def create_parser(self, prog_name, subcommand, **kwargs):
        parser = super().create_parser(prog_name, subcommand, allow_abbrev=False, **kwargs)
        parse = parser.parse_args

        def parse_once(args=None, namespace=None):
            if args is not None:
                names = [arg.partition("=")[0] for arg in args]
                if any(names.count(name) > 1 for name in ("--stage", "--issue", "--check", "--kind")):
                    parser.error(USAGE)
            return parse(args, namespace)

        parser.parse_args = parse_once
        report = parser.error
        parser.error = lambda message: report("REFUSED. No write attempted. " + USAGE)
        return parser

    def add_arguments(self, parser):
        parser.add_argument("--stage", required=True, choices=sorted(STAGES))
        parser.add_argument("--kind", default="account", choices=["account", "plan"])
        action = parser.add_mutually_exclusive_group(required=True)
        action.add_argument("--check", action="store_true", help="Read the issue state without writing.")
        action.add_argument("--issue", action="store_true", help="Issue only on an empty terms history.")

    def handle(self, *args, **options):
        step = "Checking the action and website"
        writing = committing = False
        confirmed = False
        review = _review(options["stage"])

        def committed():
            nonlocal confirmed
            confirmed = True

        try:
            issue = options["issue"]
            _require(type(issue) is bool and type(options["check"]) is bool and issue != options["check"],
                     "The action is unclear.", USAGE)
            release = STAGES.get(options["stage"])
            # A stage with no approved terms on file is refused before anything is read or opened.
            _require(release is not None, SHUT.format(stage=options["stage"]), "Nothing can be checked or issued.")
            _target(options["stage"], release)
            plan = options["kind"] == "plan"
            slot = SLOTS[("plan", release.stage)] if plan else None
            step = "Checking the release files"
            if plan:
                body = None if slot is None else _slot_body(slot, release)
                # An empty slot can only be read: it has nothing to record.
                issue = issue and slot is not None
            else:
                body = _approved_body(release)
            step = f"Opening the direct {release.stage} database connection"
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
                    _session(cursor, release)
                    step = "Checking the migration plan"
                    _schema()
                    step = "Checking the installed guards and permissions"
                    _plan_guards(cursor, review) if plan else _guards(cursor, review)
                    step = "Reading the INTEVIA Clock"
                    database_now()
                    database_now(cut=STATEMENT)
                    if issue:
                        step = "Taking the platform terms lock"
                        _plan_lock(cursor) if plan else _lock(cursor)
                step = "Reading platform terms history"
                if plan and slot is None:
                    _empty(release.stage)
                row = _plan_history(issue, body, slot) if plan else _history(release, issue, body)
                status = "CURRENT" if row else "READY"
                if issue:
                    writing = True
                    step = "Writing and reading back the first issue"
                    row = _plan_insert(body, slot) if plan else _insert(release, body)
                    status = "ISSUED"
                receipt = _plan_receipt(release, status, row, slot) if plan else _receipt(release, status, row)
                transaction.on_commit(committed)
                committing = True
            if not confirmed:
                raise Refusal("The database did not confirm completion.")
            return receipt
        except (Exception, KeyboardInterrupt) as error:
            cause = str(error) if isinstance(error, Refusal) else f"{step} failed. {review}"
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

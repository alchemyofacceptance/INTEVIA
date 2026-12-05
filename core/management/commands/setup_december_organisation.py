"""Found and resume the Free December school on the disposable Alpha database."""
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError, InterfaceError, connection, transaction

from core import models
from src.intevia.services.identity_service import (
    LearnerRegistrationService, RegistrationServiceRefused, uuid_for_child,
)

from . import setup_alpha_trustee as alpha


SCHOOL = "December School of Esoteric Education"
PURPOSE = "We study spiritual traditions together, put what we learn into practice and serve our community."
CAST = {
    "dec-founder": "Tamsin",
    "dec-trustee-two": "Joss",
    "dec-trustee-three": "Nadia",
    "dec-educator-one": "Sorrel",
    "dec-educator-two": "Dorian",
    "dec-observer-one": "Iona",
    "dec-observer-two": "Ezra",
    "dec-learner": "Livia",
    "dec-learner-two": "Oren",
    "dec-learner-three": "Anya",
    "dec-no-organisation": "Perrin",
}
EXECUTOR = "management:provision_learner"


def scenario_id(operation):
    return uuid5(NAMESPACE_URL, "intevia:alpha:december-school:v1:" + operation)


def account_name(label):
    return label


class RehearsalIssue(CommandError):
    def __init__(self, reason, remedy, *, cause=None):
        self.reason = reason
        self.remedy = remedy
        self.kind = type(cause).__name__ if cause is not None else type(self).__name__
        super().__init__(reason)


class StageStop(CommandError):
    def __init__(self, stage, operation, error):
        # Only locally authored checks can supply message text. Never format error.
        kind = type(error).__name__
        reason = "The last step may have saved."
        remedy = "Inspect the last receipt and the original private journal before resuming this stage."
        if isinstance(error, RehearsalIssue):
            kind, reason, remedy = error.kind, error.reason, error.remedy
        elif isinstance(error, ValidationError):
            remedy = "Check the issued inputs before resuming this stage."
        elif isinstance(error, (DatabaseError, InterfaceError, OSError)):
            remedy = "Check the connection, local files and last receipt before resuming this stage."
        elif stage == "people":
            remedy = "Check the registration receipts and local inputs before resuming people."
        self.report = (
            f"{stage} stopped at {operation} ({kind}). {reason} Earlier committed receipts still apply. "
            f"{remedy} The Vision Chamber can help with this rehearsal."
        )
        super().__init__(self.report)


def mismatch(label):
    return RehearsalIssue(
        f"The account or registration record for {label} does not match this rehearsal.",
        "Check its original registration and activation. Do not replace the account.",
    )


def registered_person(label, terms):
    # A matching name alone never authorises reuse. Verify both child correlations.
    parent = scenario_id("register:" + label)
    first, last = (uuid_for_child(parent, step) for step in ("provision", "activate"))
    rows = {row.correlation_id: row for row in models.IdentityTransition.objects.filter(
        correlation_id__in=(first, last)
    )}
    name = account_name(label)
    if not rows:
        if (models.Identity.objects.filter(canonical_username=name).exists()
                or get_user_model().objects.filter(username__iexact=name).exists()):
            raise RehearsalIssue(
                f"The sign-in name for {label} is already in use (REG_USERNAME_UNAVAILABLE).",
                "Check the original registration. Do not replace the account.",
            )
        return None
    if first not in rows or last not in rows:
        raise mismatch(label)
    provision, activation = rows[first], rows[last]
    receipt = models.LearnerRegistration.objects.select_related(
        "identity__credential", "registration_receipt"
    ).filter(identity_id=activation.identity_id).first()
    if receipt is None:
        raise mismatch(label)
    person = receipt.identity
    user = person.credential
    if (person.canonical_username != name or person.display_name != CAST[label]
            or person.access_state != models.Identity.AccessState.ACTIVE
            or user is None or not user.is_active or user.username != name
            or receipt.entry_mode != models.LearnerRegistration.EntryMode.SUPPORTED
            or receipt.enterer_executor != EXECUTOR
            or receipt.authority_reference != f"platform-terms-version:{terms.terms_version_uuid}#registration"
            or receipt.registration_receipt.received_at != receipt.received_at
            or receipt.effective_at != receipt.received_at):
        raise mismatch(label)
    origin = f"learner-registration:{receipt.registration_uuid}"
    acceptance = models.PlatformTermsAcceptance.objects.filter(
        subject_reference=origin, terms_version=terms,
        acceptance_kind=models.PlatformTermsAcceptance.Kind.REGISTRATION,
        accepted_by_identity=person, accepted_by_access_epoch=receipt.actor_access_epoch,
        accepted_at=receipt.effective_at, received_at=receipt.received_at,
    ).first()
    if (acceptance is None
            or receipt.evidence_reference != f"platform-terms-acceptance:{acceptance.acceptance_uuid}"):
        raise mismatch(label)
    states = models.Identity.AccessState
    actions = models.IdentityTransition.Action
    for row, action, before, after, previous in (
        (provision, actions.PROVISION, None, states.PENDING, None),
        (activation, actions.ACTIVATE, states.PENDING, states.ACTIVE, provision.pk),
    ):
        if (row.identity_id != person.pk or row.requesting_actor_id != person.pk
                or row.action != action or row.prior_state != before or row.resulting_state != after
                or row.previous_transition_id != previous or row.authority_reference != origin
                or row.evidence_reference != receipt.evidence_reference
                or row.received_at != receipt.received_at or row.effective_at != receipt.effective_at):
            raise mismatch(label)
    return receipt


def register_cast(terms, path, write, status):
    existing = {}
    for label in CAST:
        status.operation = "check registration for " + label
        existing[label] = registered_person(label, terms)
    missing = [label for label, receipt in existing.items() if receipt is None]
    status.operation = "read registration inputs"
    inputs = alpha.inputs_from(path) if missing else None
    for label in missing:
        status.operation = "check inputs for " + label
        alpha.account_data(inputs, label, accept=True)

    for label, display in CAST.items():
        status.operation = "register " + label
        receipt = existing[label]
        if receipt is None:
            # Commit one complete registration at a time. Interrupted stages resume
            # from these database records, even if the last output line was lost.
            try:
                with transaction.atomic():
                    created = LearnerRegistrationService.register(
                        username=account_name(label),
                        password=alpha.account_data(inputs, label, accept=True),
                        display_name=display, terms_version_uuid=terms.terms_version_uuid,
                        terms_accepted=True, correlation_id=scenario_id("register:" + label),
                        entry_mode=models.LearnerRegistration.EntryMode.SUPPORTED,
                        enterer_executor=EXECUTOR,
                    )
                    status.operation = "confirm registration for " + label
                    receipt = registered_person(label, terms)
                    if receipt is None or receipt.pk != created.pk:
                        raise mismatch(label)
            except RegistrationServiceRefused as exc:
                # The service code identifies the refusal. Validator text can contain private input.
                raise RehearsalIssue(
                    f"Registration for {label} was refused ({exc.code}).",
                    "Check this account’s local entry and terms before resuming the people stage.",
                    cause=exc,
                ) from None
            except ValidationError as exc:
                raise RehearsalIssue(
                    f"The registration details for {label} failed validation.",
                    "Check this account’s local entry before resuming the people stage.",
                    cause=exc,
                ) from None
        status.operation = "report registration for " + label
        state = "already registered" if existing[label] is not None else "registered"
        write(f"{label} {state}. Registration receipt {receipt.registration_uuid}.")
    status.operation = "report registration total"
    write(f"December registrations confirmed: {len(CAST)}. No organisation or Circle was created by this stage.")


class Command(BaseCommand):
    help = "Register the December cast, build the school or check its starting state."

    def add_arguments(self, parser):
        parser.add_argument("stage", choices=("people", "school", "check"))
        parser.add_argument("--pause-after-claim", action="store_true",
                            help="Stop school after the first trustee claim for the restart rehearsal.")
        parser.add_argument("--owned-database", required=True, help="Exact owned disposable database name.")
        parser.add_argument("--records", type=Path,
                            default=Path(__file__).resolve().parents[3] / "docs/governance/root_genesis")
        parser.add_argument("--inputs", type=Path, help="Private account inputs outside source control.")

    def handle(self, *args, **options):
        stage = options["stage"]
        self.operation = "check the owned database"
        try:
            with alpha.owned_database(options["owned_database"]):
                if not connection.get_autocommit():
                    raise RehearsalIssue("A manual transaction is open.", "Use a fresh database session.")
                self.operation = "read Alpha terms and offering"
                terms, offering = alpha.texts()
                self.operation = "verify the issued Alpha sources"
                sources = alpha.source_bytes(options["records"])
                self.operation = "check the shared Alpha root"
                root = alpha.root_record(terms, sources)
                if root is None:
                    raise RehearsalIssue("The issued Alpha root is missing.",
                                         "Complete the shared Alpha root stage first.")
                self.operation = "check the pause option"
                if options["pause_after_claim"] and stage != "school":
                    raise RehearsalIssue("Only school can pause after a claim.", "Remove the pause option.")
                if stage == "people":
                    register_cast(terms, options.get("inputs"), self.stdout.write, self)
                else:
                    self.operation = "load the school stages"
                    from ._december_stages import School
                    self.operation = "check the school inputs and accounts"
                    school = School(terms, offering, root, options.get("inputs"), self.stdout.write,
                                    check=stage == "check", pause=options["pause_after_claim"])
                    school.run()
                self.operation = "release the setup lock"
        except StageStop:
            raise
        except Exception as error:
            raise StageStop(stage, self.operation, error) from None

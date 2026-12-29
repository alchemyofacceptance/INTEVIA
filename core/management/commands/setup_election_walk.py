"""A small charity for walking an election in a browser: three trustees, a Bylaw that carries the
Treasurer's election rule, and the Treasurer's office vacant. For an empty development database only.

It uses the disposable trustee demonstration's own people, texts and stages up to Birth, and leaves
that command untouched. A database made by this command is for the walk; do not run the other on it."""
import json
import os
from pathlib import Path
from uuid import UUID

from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError

from core import models
from src.intevia.services import circle_commands, cq, law_acts, library_laws, library_policy
from src.intevia.services import organism_governance_service as governance
from src.intevia.services import organism_role_definition_service as definitions
from src.intevia.services import root_genesis
from src.intevia.services.circle_participation import CircleAccessRefused
from src.intevia.services.identity_service import RegistrationServiceRefused

from . import setup_alpha_trustee as setup
from ._alpha_trustee_stages import TRUSTEES, Journey, fold, keys, require

# BEGIN CANDIDATE INPUTS: amend the walk's rule and periods here.
BYLAW_REF = "walk-election-bylaw"
CLAUSE = "Bylaw 7.2"
TERM_END = "2028-12-31T23:59:59+00:00"
RULE = {"elections": {CLAUSE: {"type": "OFFICE", "place": setup.TREASURER_CODE, "body": "GOVERNANCE",
                               "term": {"end": TERM_END}}}}
BYLAW_TEXT = json.dumps(RULE)
# One day is the shortest period the voting settings accept.
VOTING = {"enabled": True, "clarity_stage": False, "preparation_days": 1, "vote_days": 1}
# END CANDIDATE INPUTS
HOSTED = ("FLY_APP_NAME", "INTEVIA_FLY_STAGE")


class Walk(Journey):
    def before_voting(self):
        # On a second run the walk itself has switched voting on. Every act then finds its own receipt.
        if cq.settings(**self.scope)["version"] != setup.scenario_id("walk-voting-on"):
            super().before_voting()

    def members(self):
        # For the walk that starts at Birth: the founder is the one trustee; the others have joined and hold no seat.
        self.minimum(self.law(setup.MINIMUM_REF, setup.MINIMUM_TEXT, create=True))
        for label in (*TRUSTEES[1:], "later-reader"):
            self.admit(label)
        self.write("Members admitted, none seated but the founder. Voting is off and the Board is not open.")

    def bylaw(self):
        proposal = setup.scenario_id("walk-adopt-bylaw")

        def read():
            return next((law for law in library_laws.our_laws(**self.scope)["laws"]
                         if not law["inherited"] and law["binding"] == proposal), None)

        record = read()
        if record is None:
            # A Bylaw needs a collective vote only from three eligible members. The founder is alone here.
            self.before_voting()
            self.operation = "draft the Bylaw"
            version = library_policy.draft_policy(
                **self.scope, resource_reference=BYLAW_REF, content=BYLAW_TEXT,
                authors=[self.person("founder").identity_id], declare_own_authorship=True,
                request_uuid=setup.scenario_id("walk-draft-bylaw"), route="COORDINATOR_ROUTE")
            self.operation = "publish the Bylaw"
            library_policy.publish_policy(**self.scope, version_id=version.pk, route="COORDINATOR_ROUTE",
                                          request_uuid=setup.scenario_id("walk-publish-bylaw"))
            self.operation = "adopt the Bylaw"
            adopted = law_acts.OrganismLawService().adopt_law(law_acts.AdoptLawCommand(
                credential=self.user("founder"), **keys("walk-adopt-bylaw"),
                proposal=law_acts.LawProposal(organism=self.uuid, resource=BYLAW_REF, proposal=proposal,
                                              law_class="BYLAW", operation="ADOPT", intent="ADOPT",
                                              version=version.version_number)))
            require(adopted.status == "ADOPT", "The Bylaw was not adopted.", "Inspect the local law register.")
            record = read()
        require(record and record["class_name"] == "BYLAW" and record["content"] == BYLAW_TEXT,
                "The walk's Bylaw is missing or differs.", "Start again on an empty disposable database.")
        self.write(f"{CLAUSE} in force: {BYLAW_REF} version {record['version']} "
                   f"(v{record['version_number']}), binding {record['binding']}.")
        return record

    def office(self, bylaw):
        # The Board elects this office, and its definition cites the clause and version the election reads.
        version = str(bylaw["version"])
        defined = self.command(
            "walk-define", self.definitions.record_role_definition, definitions.RecordRoleDefinitionCommand,
            living_organism_uuid=self.uuid, event_action="DEFINE",
            content=definitions.DefinitionContent(
                code=setup.TREASURER_CODE, kind="BOARD_OFFICE", appointing_authority="NAMED_BODY",
                appointing_body_reference="body:GOVERNANCE", participation_required=True,
                provisions=tuple(definitions.DefinitionProvision(kind, CLAUSE, version) for kind in (
                    "OFFICE_BASIS", "APPOINTING_AUTHORITY", "PARTICIPATION_REQUIRED"))))
        role = UUID(defined["role_definition_uuid"])
        vacancy = next((v for v in definitions.board_office_vacancies(self.uuid) if v.role_identity == role), None)
        require(vacancy and not vacancy.filled, "The Treasurer's office is not vacant.",
                "Start again on an empty disposable database.")
        self.write(f"Treasurer's office {role} defined, elected by the Board under {CLAUSE}, vacant.")

    def board(self):
        circle = self.circle
        for n, label in enumerate(TRUSTEES[1:], 1):
            if not self.receipt("seat-" + label):
                self.before_voting()
            self.admit(label)
            request = self.command("request-" + label, self.governance.request_governance_seat,
                                   governance.RequestGovernanceSeatCommand, label=label, times="effective",
                                   living_organism_uuid=self.uuid, circle_uuid=circle.circle_uuid,
                                   seat_rule_uuid=self.rule, seat_id=f"trustee-{n}")
            self.command("seat-" + label, self.governance.decide_governance_seat,
                         governance.DecideGovernanceSeatCommand, times="effective", living_organism_uuid=self.uuid,
                         request_uuid=UUID(request["request_uuid"]), outcome="ACCEPT")
        self.roster()
        self.admit("later-reader")

    def open(self):
        circle = self.circle
        settings = cq.settings(**self.scope)
        key = setup.scenario_id("walk-voting-on")
        if settings["version"] != key:
            self.before_voting()
            self.operation = "switch voting on"
            # This disposable scenario specifies a constitution silent on written decisions.
            models.VotingRuleCheck.objects.get_or_create(
                living_organism=self.lo, body="BOARD", line="outside",
                defaults={"checked_by_id": self.lo.founder_identity_id, "rule": {"answer": "SILENT"}})
            cq.change_settings(**self.scope, predecessor=settings["version"], request_uuid=key, changes=VOTING)
            settings = cq.settings(**self.scope)
        require(settings["version"] == key and all(settings["settings"].get(k) == v for k, v in VOTING.items()),
                "The walk's voting settings are not current.", "Inspect the voting settings history.")
        self.operation = "activate the Board"
        circle_commands.activate(**self.scope, circle_uuid=circle.circle_uuid,
                                 request_uuid=setup.scenario_id("walk-activate"), committee_chair_board_member=False)
        require(fold(circle) == "ACTIVE" and fold(self.lo) == "ACTIVE",
                "The Board or the organisation is not active.", "Inspect the activation receipts.")
        self.write("Voting on: nominations stay open one day, voting one day, no Clarity stage. Board active.")


class Command(BaseCommand):
    help = ("Make the small charity for the election walk on an empty disposable development database: "
            "three trustees, a Bylaw with the Treasurer's election rule, the Treasurer's office vacant.")

    def add_arguments(self, parser):
        parser.add_argument("--owned-database", required=True, help="Exact name of the disposable database you own.")
        parser.add_argument("--inputs", type=Path, required=True,
                            help="The local disposable inputs JSON of the trustee demonstration.")
        parser.add_argument("--until", choices=("people", "birth", "election"), default="election",
                            help="people: accounts only, to found and birth on the web. birth: born, members joined, "
                                 "one trustee seated. election: the Board seated and open, the Treasurer vacant.")
        parser.add_argument("--records", type=Path, default=Path(__file__).resolve().parents[3] / "docs/governance/root_genesis")

    def handle(self, *args, **options):
        if any(os.environ.get(name) for name in HOSTED):
            raise CommandError("Refused. This command never runs on the test site or on Production. Nothing has changed.")
        with setup.owned_database(options["owned_database"]):
            terms, offering = setup.texts(provision=True)
            raw = setup.source_bytes(options["records"])
            root = setup.root_record(terms, raw)
            inputs = setup.inputs_from(options["inputs"])
            if root is None:
                try:
                    setup.create_root(terms, raw, inputs)
                except (RegistrationServiceRefused, root_genesis.GenesisRefused, ValidationError):
                    raise setup.refuse("The governed GENESIS or registration check refused the request.",
                                       "Check the issued inputs and disposable account acceptances.") from None
                root = setup.root_record(terms, raw)
            alpha = setup.Command(stdout=self.stdout, stderr=self.stderr)
            alpha.register_people(terms, options["inputs"])
            if options["until"] == "people":
                self.stdout.write(f"Ready. Accounts only. Sign in as {setup.PEOPLE['founder'][0]} and found an organisation.")
                return
            founder = setup.registered_person("founder", terms)
            if not models.OrganismCommandReceipt.objects.filter(actor=founder.identity, **keys("germinate")).exists():
                alpha.found(terms, inputs)
            walk = Walk(terms, offering, root, options["inputs"], self.stdout.write)
            try:
                for stage in ("formation", "birth"):
                    walk.operation = stage
                    getattr(walk, stage)()
                if options["until"] == "birth":
                    walk.members()
                else:
                    # The opening journey adopts the Board's minimum and its Board opens; this road did not, and main
                    # opens no Board whose minimum no local law states.
                    walk.minimum(walk.law(setup.MINIMUM_REF, setup.MINIMUM_TEXT, create=True))
                    walk.office(walk.bylaw())
                    walk.board()
                    walk.open()
            except CommandError:
                raise
            except (CircleAccessRefused, cq.CQRefused) as refused:
                # Main wrote this sentence for the person it refused. It names no private value.
                raise setup.refuse(f"The walk's set-up stopped at {walk.operation}. Main said: {refused}",
                                   "Read main's sentence, then run this command again.") from None
            except Exception as error:
                # Never echo a product exception's arguments or dump its request.
                kind = type(error).__name__.replace("CQ", "Vote")
                raise setup.refuse(f"The walk's set-up stopped at {walk.operation} ({kind}).",
                                   "Inspect the last printed line, then run this command again.") from None
        if options["until"] == "birth":
            self.stdout.write(f"Ready. {setup.DEMO_LO} is born with one trustee. Sign in as "
                              f"{setup.PEOPLE['founder'][0]} and follow WALK_TRUSTEES.md.")
            return
        people = ", ".join(f"{name} ({user})" for user, name in list(setup.PEOPLE.values())[:3])
        self.stdout.write(f"Ready. {setup.DEMO_LO}: trustees {people}. The Treasurer's office is vacant and the "
                          f"Board elects it under {CLAUSE}. Sign in as {setup.PEOPLE['founder'][0]} and follow WALK.md.")

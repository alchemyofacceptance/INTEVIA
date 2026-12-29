"""Build and check the December school through the governed Alpha routes."""
from datetime import datetime
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from uuid import UUID

from django.contrib.auth import authenticate
from django.db import connection

from core import models
from core.organism_contract import OrganismAction
from src.intevia.services import circle_commands, cq, law_acts, library_laws, library_policy
from src.intevia.services import organism_application_service as gateway
from src.intevia.services import organism_formation_service as formation
from src.intevia.services import organism_governance_service as governance

from src.intevia.services.organism_application_authority import ProductionApplicationAuthorityProvider
from src.intevia.services.organism_authority import S015Authority

from . import setup_alpha_trustee as alpha
from . import setup_december_organisation as setup
from ._alpha_trustee_stages import fold, rows


def require(condition, reason, remedy):
    if not condition:
        raise setup.RehearsalIssue(reason, remedy)



FOUNDER = "dec-founder"
OUTSIDE = "dec-no-organisation"
TRUSTEES = (FOUNDER, "dec-trustee-two", "dec-trustee-three")
MINIMUM_REF = "december-board-minimum"
MINIMUM_TEXT = '{"board_makeup":{"minimum":3}}'
# School purposes recorded by applicants. These do not confer a product permission.
PLACES = {
    "dec-trustee-two": "serve as a trustee",
    "dec-trustee-three": "serve as a trustee",
    "dec-educator-one": "teach as an Educator",
    "dec-educator-two": "teach as an Educator",
    "dec-observer-one": "take part as an Observer",
    "dec-observer-two": "take part as an Observer",
    "dec-learner": "study as a learner",
    "dec-learner-two": "study as a learner",
    "dec-learner-three": "study as a learner",
}


def keys(operation):
    return {"request_reference": "dec-school:" + operation,
            "idempotency_key": str(setup.scenario_id(operation))}


class School:
    def __init__(self, terms, offering, root, path, write, *, check, pause):
        self.stage = "check" if check else "school"
        self.check, self.pause = check, pause
        self.operation = "read the school inputs"
        try:
            self._prepare(terms, offering, root, path, write)
        except Exception as error:
            raise setup.StageStop(self.stage, self.operation, error) from None

    def _prepare(self, terms, offering, root, path, write):
        self.inputs = alpha.inputs_from(path)
        self.terms, self.offering, self.write = terms, offering, write
        self.people, self.actors = {}, {}
        self.operation = "check founding terms and cast"
        require(self.inputs.get("accept_founding_terms") is True,
                "The founder's terms choice is missing.", "Use the founder's explicit Alpha choice.")
        require(set(setup.CAST) == {FOUNDER, OUTSIDE, *PLACES},
                "The December cast differs.", "Check the issued command.")
        for label in setup.CAST:
            self.operation = "check account " + label
            self.user(label)
        self.operation = "check Perrin’s position"
        self.outside()
        self.operation = "prepare school services"
        self.root, self.path = root, path
        services = {"authority": S015Authority(provider=ProductionApplicationAuthorityProvider()),
                    "clock": alpha.database_now}
        self.gateway = gateway.OrganismApplicationService(**services)
        self.governance = governance.OrganismGovernanceService(**services)

    def outside(self):
        person = self.person(OUTSIDE)
        require(not models.OrganismMembership.objects.filter(identity=person).exists()
                and not models.Application.objects.filter(applicant=person).exists(),
                "Perrin already has a membership or application.",
                "Use the original no-organisation rehearsal account on a clean disposable database.")

    def writable(self, op):
        require(not self.check, f"The {op} step is incomplete.", "Inspect the original school receipts.")

    def found(self):
        found = self.command("found", formation.OrganismFormationService(
            clock=alpha.database_now).found_living_organism, formation.FoundLivingOrganismCommand,
            times=None, name=setup.SCHOOL, purpose=setup.PURPOSE,
            accepted_terms_version_uuid=self.terms.terms_version_uuid)
        founder = self.person(FOUNDER)
        self.lo = models.LivingOrganism.objects.get(
            organism_id=found["living_organism_uuid"], founder_identity=founder, platform_root=False)
        self.uuid = self.lo.organism_id
        self.scope = {"credential": self.user(FOUNDER), "organism_uuid": self.uuid}
        self.rule = setup.scenario_id("board-rule")
        content = models.LOFoundingContentVersion.objects.get(
            living_organism=self.lo, version=1, actor_identity=founder,
            name=setup.SCHOOL, purpose=setup.PURPOSE)
        event = models.LivingOrganismEvent.objects.get(
            living_organism=self.lo, event_uuid=found["event_uuid"], sequence=1, action="FOUND",
            actor=founder, authority_basis=self.lo.founding_authority_basis,
            authority_decision_reference=found["authority_decision_reference"])
        accepted = models.PlatformTermsAcceptance.objects.get(
            subject_reference=f"living-organism:{self.uuid}", acceptance_kind="FOUNDING",
            accepted_by_identity=founder, terms_version=self.terms)
        require(event.evidence_reference == self.lo.constitutional_spine_reference
                == f"founding-content:{content.content_uuid}"
                and event.authority_basis.evidence_reference == f"platform-terms-acceptance:{accepted.acceptance_uuid}",
                "The founding evidence differs.", "Check the original terms and founding record.")
        self.member(FOUNDER)
        if not self.receipt("birth"):
            require(models.OrganismMembership.objects.filter(living_organism=self.lo).count() == 1,
                    "Another membership precedes Birthing.", "Inspect the founding transitions.")
        if models.CircleStateEvent.objects.filter(event_uuid=setup.scenario_id("activate")).exists():
            self.check = True
        self.command("germinate", formation.OrganismPhaseAdvanceService(clock=alpha.database_now).advance_phase,
                     formation.PhaseAdvanceCommand, times=None, living_organism_uuid=self.uuid,
                     from_phase="CONCEIVING", to_phase="GERMINATING")

    def journal_open(self):
        self.operation = "open the school journal"
        self.journal = Path(self.path).parent / f".dec-school-{self.root.organism_uuid}-{self.uuid}.json"
        self.signature = alpha.digest(json.dumps([
            setup.SCHOOL, setup.PURPOSE, setup.CAST, PLACES, MINIMUM_REF, MINIMUM_TEXT,
            str(self.terms.terms_version_uuid), self.offering.policy_version, self.offering.text_sha256,
            str(self.uuid), str(self.root.organism_uuid), str(connection.settings_dict["NAME"]),
        ], sort_keys=True))
        self.times = {}
        if self.journal.exists():
            saved = json.loads(self.journal.read_bytes())
            require(saved.get("inputs") == self.signature and isinstance(saved.get("times"), dict),
                    "The school journal does not match.", "Locate the original private directory.")
            self.times = saved["times"]
        else:
            require(not models.CommandIntake.objects.filter(
                actor=self.person(FOUNDER), **keys("draft-governance")).exists(),
                    "The original school journal is missing.", "Restore it before continuing.")

    def person(self, label):
        if label not in self.people:
            registered = setup.registered_person(label, self.terms)
            require(registered, f"The registration for {label} is missing.", "Run people.")
            self.people[label] = registered.identity
        return self.people[label]

    def user(self, label):
        if label not in self.actors:
            person = self.person(label)
            user = authenticate(username=setup.account_name(label),
                                password=alpha.account_data(self.inputs, label))
            require(user and user.pk == person.credential_id, f"Authentication failed for {label}.",
                    "Check the local inputs.")
            self.actors[label] = user
        return self.actors[label]

    def time(self, op):
        if op not in self.times:
            self.writable(op)
            require(not models.CommandIntake.objects.filter(**keys(op)).exists(),
                    "An admitted step has no saved request time.", "Restore the original school journal.")
            self.times[op] = alpha.database_now().isoformat()
            with NamedTemporaryFile("w", dir=self.journal.parent, delete=False) as temp:
                json.dump({"inputs": self.signature, "times": self.times}, temp)
                temp.flush()
                os.fsync(temp.fileno())
            os.replace(temp.name, self.journal)
        return datetime.fromisoformat(self.times[op])

    def receipt(self, op, label=FOUNDER):
        try:
            return models.OrganismCommandReceipt.objects.get(actor=self.person(label), **keys(op)).result_payload
        except models.OrganismCommandReceipt.DoesNotExist:
            return None

    def need(self, op, label=FOUNDER):
        result = self.receipt(op, label)
        require(result, f"The {op} receipt is missing.", "Inspect the school stage.")
        return result

    def command(self, op, method, command_type, *, label=FOUNDER, times="both", **fields):
        self.operation = op
        credential = self.user(label)
        result = self.receipt(op, label)
        if result is None:
            self.writable(op)
            args = dict(keys(op), credential=credential, **fields)
            if times in ("both", "effective"):
                args["effective_at"] = self.time(op)
            if times == "both":
                args["occurred_at"] = args["effective_at"]
            method(command_type(**args))
            result = self.need(op, label)
        identifiers = [f"{k}={v}" for k, v in result.items() if k.endswith("_uuid") or k in (
            "version", "definition_version", "lineage_reference", "resulting_state", "offering_choice")]
        self.write(f"{op} " + " ".join(identifiers))
        return result

    @property
    def circle(self):
        created = self.need("circle")
        return models.Circle.objects.get(parent_organism=self.lo, kind="GOVERNANCE",
                                         circle_uuid=created["record_uuid"])

    def formation(self):
        self.need("germinate")
        configurations = [
            ("governance", OrganismAction.EFFECT_GOVERNANCE_CONFIGURATION,
             dict(cq_active=False, governance_enabled=True, inherit_portal_cq_settings=False,
                  require_cq_to_change_lo_settings=False, require_cq_to_change_application_question=False)),
            ("applications", OrganismAction.EFFECT_APPLICATION_SETTINGS,
             dict(applications_open=True, automatic_acceptance=False, processing_responsibility="LO")),
            ("question", OrganismAction.EFFECT_APPLICATION_QUESTION,
             dict(question_text="Why would you like to join?", answer_format="LONG_ANSWER")),
        ]
        versions = {"governance": models.LOGovernanceConfigurationVersion,
                    "applications": models.LOApplicationSettingsVersion,
                    "question": models.LOApplicationQuestionVersion}
        for name, action, fields in configurations:
            op = "effect-" + name
            self.operation = op
            ready = self.receipt(op)
            if ready:
                version = UUID(ready["version_uuid"])
            else:
                draft_op = "draft-" + name
                self.writable(draft_op)
                self.operation = draft_op
                at = self.time(draft_op)
                draft = self.gateway.save_gateway_draft(gateway.GatewayDraftCommand(
                    credential=self.user(FOUNDER), living_organism_id=self.uuid, action=action,
                    fields=fields, occurred_at=at, effective_at=at, **keys(draft_op)))
                require(isinstance(draft.version_uuid, UUID), "The governed draft has no visible version UUID.",
                        "Inspect the original gateway draft as its Coordinator.")
                version = draft.version_uuid
            self.command(op, self.gateway.effect_gateway_version, gateway.EffectGatewayVersionCommand,
                         living_organism_id=self.uuid, action=action, version_uuid=version)

            require(versions[name].objects.filter(
                living_organism=self.lo, version_uuid=version, actor=self.person(FOUNDER), **fields).exists(),
                "The original school settings differ.", "Inspect the version named in the receipt.")

        self.operation = "arrangement"
        at = self.time("arrangement")
        seats = [dict(seat_id=f"trustee-{n}", eligibility="LO_MEMBER", admission_route="APPOINTMENT",
                      deciding_body="office:LO_COORDINATOR", term=None, vacancy_rule="BY_SEAT_ROUTE",
                      effective_from=at.isoformat()) for n in range(len(TRUSTEES))]
        self.command("arrangement", self.governance.adopt_governing_instrument,
                     governance.AdoptGoverningInstrumentCommand, times="effective", living_organism_uuid=self.uuid,
                     rule_uuid=self.rule, version=1, effective_from=at,
                     body={"seats": seats, "officer_roles": [], "election_schedule": None})
        rule = models.GovernedRule.objects.get(
            scope_organism=self.lo, rule_uuid=self.rule, version=1, code="GOVERNANCE_CONSTITUTION",
            enterer_identity=self.person(FOUNDER), effective_from=at)
        require([(seat["seat_id"], seat["admission_route"], seat["deciding_body"])
                 for seat in rule.body["seats"]] ==
                [(seat["seat_id"], "APPOINTMENT", "office:LO_COORDINATOR") for seat in seats],
                "The trustee appointment rule differs.", "Inspect the original governing instrument.")
        self.command("circle", self.governance.create_governance_circle, governance.CreateGovernanceCircleCommand,
                     times="effective", living_organism_uuid=self.uuid)

    def birth(self):
        self.operation = "founder seat"
        circle = self.circle
        place = models.CircleParticipation.objects.filter(circle=circle, seat_rule_uuid=self.rule,
            seat_id="trustee-0", membership__identity=self.person(FOUNDER)).first()
        if place is None:
            self.writable("founder seat")
            self.governance.seat_governance_circle(governance.SeatFoundingGovernanceCircleCommand(
                credential=self.user(FOUNDER), living_organism_uuid=self.uuid, circle_uuid=circle.circle_uuid,
                seat_id="trustee-0", seat_rule_uuid=self.rule, effective_at=self.time("founder-seat"),
                **keys("founder-seat")))
            place = models.CircleParticipation.objects.get(circle=circle, seat_rule_uuid=self.rule,
                seat_id="trustee-0", membership__identity=self.person(FOUNDER))
        self.write(f"Founder seat request {place.decision.request.request_uuid}, decision "
                   f"{place.decision.decision_uuid}, participation {place.participation_uuid}.")
        self.command("birth-phase", formation.OrganismPhaseAdvanceService(clock=alpha.database_now).advance_phase,
                     formation.PhaseAdvanceCommand, times=None, living_organism_uuid=self.uuid,
                     from_phase="GERMINATING", to_phase="BIRTHING")
        birth = self.command("birth", formation.OrganismBirthingService(clock=alpha.database_now).birth_living_organism,
                             formation.BirthingCommand, times=None, living_organism_uuid=self.uuid,
                             offering_choice="FREE", policy_version=self.offering.policy_version,
                             policy_text_sha256=self.offering.text_sha256, committee_chair_board_member=False)
        snapshot = models.LOBirthingSnapshot.objects.get(
            snapshot_uuid=birth["snapshot_uuid"], living_organism=self.lo)
        self.write(f"Birthing snapshot {snapshot.snapshot_uuid}.")
        expected = self.need("effect-governance")["version_uuid"]
        require(snapshot.body["settings"]["governance_configuration"] == "governance-configuration-version:" + expected
                and snapshot.body.get("governance_constitution") == f"rule:{self.rule}@1"
                and snapshot.body["settings"].get("committee_chair_board_member") is False,
                "The Birthing snapshot names a different configuration.", "Inspect the original Birthing receipt.")
        self.operation = "check the Organisation Coordinator office"
        self.office = rows("SELECT public.circle_lo_office(%s,%s,public.intevia_clock_statement(),"
                           "public.intevia_clock_statement())", [self.lo.pk, self.person(FOUNDER).pk])[0][0]
        require(self.office is not None, "The founder has no current Organisation Coordinator office.",
                "Inspect the office lineage.")
        self.write(f"Organisation Coordinator office {self.office}.")
        self.free(birth)

    def free(self, birth):
        self.operation = "confirm the Free offering"
        version = models.LOApplicationSettingsVersion.objects.get(
            living_organism=self.lo, actor=self.person(FOUNDER), entitlement_choice="FREE",
            entitlement_election_route="BIRTHING", entitlement_policy_version=self.offering.policy_version,
            entitlement_policy_text_sha256=self.offering.text_sha256)
        election = models.LivingOrganismEvent.objects.get(
            living_organism=self.lo, action=OrganismAction.EFFECT_ENTITLEMENT_ELECTION.value)
        require(birth["living_organism_uuid"] == str(self.uuid) and birth["offering_choice"] == "FREE"
                and birth["policy_version"] == self.offering.policy_version
                and birth["policy_text_sha256"] == self.offering.text_sha256
                and birth["entitlement_uuid"] is None
                and birth["entitlement_event_uuid"] == str(election.event_uuid)
                and election.actor_id is None
                and election.authority_decision_reference == birth["entitlement_authority_decision_reference"]
                and rows("SELECT actor_state, enterer_identity_id FROM public.core_livingorganismevent "
                         "WHERE id=%s", [election.pk]) == [("LIVING_ORGANISM", self.person(FOUNDER).pk)]
                and election.evidence_reference == f"application-settings-version:{version.version_uuid}"
                and not models.OrganismEntitlement.objects.filter(living_organism=self.lo).exists(),
                "The school does not have just its original Free election.",
                "Check the Birthing receipt and offering text.")
        self.write(f"Free at Birthing, policy version {self.offering.policy_version}, "
                   f"settings {version.version_uuid}, election {election.event_uuid}.")

    def before_voting(self):
        require(fold(self.circle) in ("DORMANT", "ELIGIBLE")
                and cq.settings(**self.scope)["settings"]["enabled"] is False,
                "These acts need a dormant Board and voting Off.", "Inspect the Board and voting receipts.")

    def law(self, reference, content, *, create=False):
        proposal_id = setup.scenario_id("adopt-" + reference)
        laws = library_laws.our_laws(**self.scope)["laws"]
        record = next((law for law in laws if law["binding"] == proposal_id), None)
        if record is None and create:
            self.writable("Board minimum")
            self.before_voting()
            self.operation = "draft-" + reference
            version = library_policy.draft_policy(
                **self.scope, resource_reference=reference, content=content,
                authors=[self.person(FOUNDER).identity_id], declare_own_authorship=True,
                request_uuid=setup.scenario_id("draft-" + reference), route="COORDINATOR_ROUTE")
            self.operation = "publish-" + reference
            library_policy.publish_policy(**self.scope, version_id=version.pk, route="COORDINATOR_ROUTE",
                                         request_uuid=setup.scenario_id("publish-" + reference))
            self.operation = "adopt-" + reference
            adopted = law_acts.OrganismLawService().adopt_law(law_acts.AdoptLawCommand(
                credential=self.user(FOUNDER), **keys("adopt-" + reference),
                proposal=law_acts.LawProposal(organism=self.uuid, resource=reference, proposal=proposal_id,
                    law_class="POLICY", operation="ADOPT", intent="ADOPT", version=version.version_number)))
            require((adopted.status, adopted.route) == ("ADOPT", "COORDINATOR_ROUTE"),
                    "The Policy has no Coordinator adoption receipt.", "Inspect the local law register.")
            return self.law(reference, content)
        require(record and record["library_reference"] == reference and record["content"] == content
                and record["decision_route"] == "COORDINATOR_ROUTE" and record["class_name"] == "POLICY"
                and record["version_number"] == 1 and not record["inherited"],
                f"The exact local Policy {reference} is missing or differs.", "Check the school stage.")
        publications = rows("SELECT fact_uuid FROM public.core_libpublicationfact WHERE operation_uuid=%s "
                            "AND organism_id=%s AND version_id=%s AND actor_id=%s AND kind='PUBLICATION' "
                            "AND authority_source->>'route'='COORDINATOR_ROUTE'",
                            [setup.scenario_id("publish-" + reference), self.lo.pk, record["version"],
                             self.person(FOUNDER).pk])
        require(len(publications) == 1, "The Policy publication receipt is missing.", "Inspect publication.")
        self.write(f"{reference} version {record['version']} (v{record['version_number']}), "
                   f"publication {publications[0][0]}, binding {record['binding']}, adoption {record['act']}, "
                   f"in force from {record['in_force_from']}, {record['decision_route']}.")
        return record

    def minimum(self, law):
        minimum, problem = rows("SELECT p->>'minimum', p->>'problem' FROM public.c108_board_makeup("
                                "%s,public.intevia_clock_statement(),public.intevia_clock_statement()) p",
                                [self.lo.pk])[0]
        require(minimum == "3" and problem is None, "The operative Board minimum differs.",
                "Inspect the local makeup law.")
        self.write(f"Effective Board minimum {minimum}; local Policy {law['binding']}.")

    def admit(self, label):
        self.operation = "check admission for " + label
        if not self.receipt("accept-" + label):
            self.before_voting()
        previous = self.receipt("apply-" + label, label)
        original = f"I would like to join the school to {PLACES[label]}."
        answer = (original + " I would like to work with the school community, listen to the people "
                  "who use the school and help the team keep a clear record of what we decide and "
                  "the support we have agreed to provide.")
        question = UUID(self.need("effect-question")["version_uuid"])
        submitted = self.command("apply-" + label, self.gateway.submit_application,
                                 gateway.SubmitApplicationCommand, label=label,
                                 living_organism_id=self.uuid, answer=answer, question_version_uuid=question)
        person, founder = self.person(label), self.person(FOUNDER)
        application = models.Application.objects.get(
            application_uuid=submitted["application_uuid"], living_organism=self.lo,
            applicant=person, actor=person, answer__in=(original, answer) if previous is not None else (answer,),
            settings_version__version_uuid=self.need("effect-applications")["version_uuid"],
            question_version__version_uuid=question)
        claim = self.command("claim-" + label, self.gateway.claim_application, gateway.ClaimApplicationCommand,
                             application_uuid=application.application_uuid)
        assignment = models.CSAAssignment.objects.get(
            application=application, assignment_uuid=claim["record_uuid"], actor=founder,
            assignee_membership=self.member(FOUNDER), assignee_office__assignment_uuid=self.office)
        if self.pause and label == TRUSTEES[1] and not self.receipt("accept-" + label):
            self.write(f"Paused before deciding {label}. Resume school without the pause option.")
            return False
        accepted = self.command("accept-" + label, self.gateway.decide_application,
                                gateway.DecideApplicationCommand, application_uuid=application.application_uuid,
                                outcome="ACCEPT")
        member = self.member(label)
        effect = models.ApplicationDecisionEffect.objects.get(
            decision__decision_uuid=accepted["record_uuid"], decision__application=application,
            decision__route="LO_CSA", decision__deciding_party=self.lo, decision__outcome="ACCEPT",
            decision__assignment_reference=assignment, decision__responsible_coordinator=founder,
            decision__responsible_capacity="COORDINATOR", decision__qualifying_office=assignment.assignee_office,
            transition__membership=member, transition__resulting_state="ACTIVE")
        self.write(f"{label} ACTIVE membership {member.membership_uuid}, opening {effect.transition.event_uuid}, "
                   f"decision {effect.decision.decision_uuid}, Coordinator office {self.office}.")
        return True

    def member(self, label):
        member = models.OrganismMembership.objects.get(living_organism=self.lo, identity=self.person(label))
        require(fold(member) == "ACTIVE", f"The membership for {label} is not active.", "Inspect its transitions.")
        return member

    def roster(self):
        self.operation = "verify the Board roster"
        circle = self.circle
        actual = rows("""
            SELECT p.seat_id, m.identity_id, p.seat_rule_uuid, p.participation_uuid
            FROM public.core_circleparticipation p JOIN public.core_organismmembership m ON m.id=p.membership_id
            CROSS JOIN (SELECT public.intevia_clock_statement() AS cut) t
            WHERE p.circle_id=%s AND p.effective_at<=t.cut AND p.recorded_at<=t.cut
              AND NOT EXISTS (SELECT FROM public.core_circleparticipationend e WHERE e.participation_id=p.id
                              AND e.effective_at<=t.cut AND e.recorded_at<=t.cut)
              AND public.circle_place_at(p.circle_id,m.id,t.cut,t.cut)
              AND public.disc_member_state(m.living_organism_id,m.identity_id,t.cut)='ACTIVE'
            ORDER BY p.seat_id
            """, [circle.pk])
        expected = [(f"trustee-{n}", self.person(label).pk, self.rule) for n, label in enumerate(TRUSTEES)]
        require([row[:3] for row in actual] == expected,
                "The effective Board differs.", "Check the rule and the three participation records.")
        for n, (seat, _, _, participation) in enumerate(actual):
            label = TRUSTEES[n]
            member = self.member(label)
            place = models.CircleParticipation.objects.get(
                participation_uuid=participation, circle=circle, membership=member,
                decision__request__circle=circle, decision__request__membership=member,
                decision__seat_id=seat, decision__seat_rule_uuid=self.rule,
                decision__outcome="ACCEPT", decision__deciding_identity=self.person(FOUNDER),
                decision__route="GOVERNANCE_CONSTITUTIONAL" if n else "CIRCLE_FOUNDING",
                decision__deciding_party="office:LO_COORDINATOR" if n else "FOUNDING_BODY",
                decision__settings_basis=f"rule:{self.rule}@1#{seat}")
            decision = place.decision
            if n:
                result = self.need("seat-" + label)
                require(result["participation_uuid"] == str(participation)
                        and result["decision_uuid"] == str(decision.decision_uuid)
                        and result["request_uuid"] == str(decision.request.request_uuid)
                        == self.need("request-" + label, label)["request_uuid"],
                        "A trustee seat does not match its request.", "Inspect the Board decisions.")
            self.write(f"{label} {seat}, participation {participation}, decision {decision.decision_uuid}, "
                       f"basis {decision.settings_basis}, {decision.deciding_party}.")

    def admissions(self):
        self.operation = "read the Board for admissions"
        circle = self.circle
        for n, label in enumerate(TRUSTEES[1:], 1):
            self.operation = "check the trustee seat for " + label
            if not self.receipt("seat-" + label):
                self.before_voting()
            if not self.admit(label):
                return False
            request = self.command("request-" + label, self.governance.request_governance_seat,
                                   governance.RequestGovernanceSeatCommand, label=label, times="effective",
                                   living_organism_uuid=self.uuid, circle_uuid=circle.circle_uuid,
                                   seat_rule_uuid=self.rule, seat_id=f"trustee-{n}")
            self.command("seat-" + label, self.governance.decide_governance_seat,
                         governance.DecideGovernanceSeatCommand, times="effective", living_organism_uuid=self.uuid,
                         request_uuid=UUID(request["request_uuid"]), outcome="ACCEPT")
        self.roster()
        for label in PLACES:
            if label not in TRUSTEES:
                self.admit(label)
        return True

    def activate(self):
        self.operation = "read voting settings"
        circle = self.circle
        settings = cq.settings(**self.scope)
        key = setup.scenario_id("voting-on")
        if settings["version"] != key:
            self.writable("voting")
            self.before_voting()
            self.operation = "enable voting"
            # This disposable scenario specifies a constitution silent on written decisions.
            models.VotingRuleCheck.objects.get_or_create(
                living_organism=self.lo, body="BOARD", line="outside",
                defaults={"checked_by_id": self.lo.founder_identity_id, "rule": {"answer": "SILENT"}})
            act = cq.change_settings(**self.scope, predecessor=settings["version"], request_uuid=key,
                                     changes={"enabled": True, "clarity_stage": True})
            require(act == key, "The voting settings act differs.", "Inspect the settings history.")
            settings = cq.settings(**self.scope)
        require(settings["version"] == key and settings["settings"]["enabled"] is True
                and settings["settings"]["clarity_stage"] is True,
                "The enabled voting version is not current.", "Inspect the voting settings history.")
        self.write(f"Voting and Clarity on, settings act {key}.")
        self.operation = "activate Board"
        event = setup.scenario_id("activate")
        if not self.check:
            require(circle_commands.activate(
                **self.scope, circle_uuid=circle.circle_uuid, request_uuid=event,
                committee_chair_board_member=False) == event,
                "The activation reference differs.", "Check the Board history.")
        activation = models.CircleStateEvent.objects.get(
            event_uuid=event, circle=circle, action="ACTIVATE", resulting_state="ACTIVE")
        require(fold(circle) == "ACTIVE" and fold(self.lo) == "ACTIVE",
                "The Board or school is not active.", "Check activation and Birthing.")
        self.write(f"ACTIVE Board {circle.circle_uuid}, activation {activation.event_uuid}, "
                   f"basis {activation.evidence_reference}.")

    def run(self):
        try:
            self.operation = "found"
            self.found()
            self.journal_open()
            self.operation = "formation"
            self.formation()
            self.operation = "check the starting Circles"
            require(list(models.Circle.objects.filter(parent_organism=self.lo).values_list("pk", flat=True))
                    == [self.circle.pk], "The school has other Circles.",
                    "Use the pre-walk database. Do not remove later work.")
            self.birth()
            self.operation = "Board minimum"
            self.minimum(self.law(MINIMUM_REF, MINIMUM_TEXT, create=True))
            if not self.admissions():
                return
            self.operation = "check Perrin’s position"
            self.outside()
            self.operation = "check the school roster"
            require(models.OrganismMembership.objects.filter(living_organism=self.lo).count() == 10
                    and models.Application.objects.filter(living_organism=self.lo).count() == 9,
                    "The school roster has changed.", "Check the original applications and memberships.")
            self.activate()
            self.operation = "report the school evidence"
            self.write("School ready. Ten active members, three trustees, one Board, zero ordinary Circles. "
                       "Perrin has no organisation. Stop before the screen walk.")
        except Exception as error:
            raise setup.StageStop(self.stage, self.operation, error) from None

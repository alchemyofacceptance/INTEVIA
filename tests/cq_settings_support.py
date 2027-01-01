"""Real setting changes used by DISC2–4 witnesses after collective authority starts."""

from uuid import uuid4

from core import essential_answers, models, voting_rules
from src.intevia.services import cq, cq_reads
from src.intevia.services import discussion as disc


def record_outside_answer(organism_uuid):
    """Fixtures that enable voting on a Board explicitly record the founder's answer first."""
    lo = models.LivingOrganism.objects.get(organism_id=organism_uuid)
    if models.Circle.objects.filter(parent_organism=lo, kind="GOVERNANCE").exists():
        models.VotingRuleCheck.objects.get_or_create(
            living_organism=lo, body="BOARD", line="outside",
            defaults={"checked_by_id": lo.founder_identity_id, "rule": {"answer": "SILENT"}})


def record_essential_answers(organism_uuid, *, members):
    """What a founder answers before voting is switched on over an approved constitution (migrations 0421 to 0453).

    ``members`` says whether the fixture's constitution gives votes to members besides the trustees. The fixtures that
    use this have a constitution that says nothing of abstaining and gives no casting vote: the founder offers no
    Abstain, and the document does not say whether an abstention takes part. Each rule that the fixture has not said
    already is then confirmed as INTEVIA suggests it; a rule that INTEVIA asks about is for the fixture to say.
    """
    lo = models.LivingOrganism.objects.select_related("founder_identity").get(organism_id=organism_uuid)
    panel = essential_answers.panel(lo)
    essential_answers.save(lo, lo.founder_identity, panel, {
        "mark": panel["mark"], "members": members, "abstain": "NO", "participates": "SILENT"})
    suggested = voting_rules.suggested(lo)
    for body, line in voting_rules.to_check(lo):
        made = suggested[body, line]
        assert made["rule"] is not None, (body, line, made["ask"])
        voting_rules.say(lo, lo.founder_identity, body, line, made["rule"], next(iter(made["clauses"]), None))


def voters(scope):
    rows = disc._rows(
        """SELECT m.identity_id FROM public.core_organismmembership m
        JOIN public.core_livingorganism lo ON lo.id=m.living_organism_id
        WHERE lo.organism_id=%s
          AND public.disc_member_state(lo.id,m.identity_id,public.intevia_clock_statement())='ACTIVE'
          AND public.disc_audience(lo.id,NULL,m.identity_id,'MEMBERS',public.intevia_clock_statement())""",
        [scope["organism_uuid"]],
    )
    return list(
        models.Identity.objects.select_related("credential")
        .filter(pk__in=[row["identity_id"] for row in rows])
        .order_by("-pk")
    )


def propose(case, scope, changes, predecessor, *, reporting_effective_from=None):
    proposal = cq.settings_attachment(
        organism_uuid=scope["organism_uuid"],
        predecessor=predecessor,
        changes=changes,
        reporting_effective_from=reporting_effective_from,
    )
    journey, _, topic = case.topic(
        scope, title="Change voting settings", markdown=proposal["text"]
    )
    cq.put_forward(
        **journey,
        request_uuid=uuid4(),
        version_uuid=topic["version"],
        attachment=proposal,
    )
    return journey, topic["version"]


def response_members(thread, people):
    """Only eligible peers respond explicitly; the preparer may differ from the author."""
    author, = disc._rows("SELECT author_id FROM public.discp_posts WHERE thread_uuid=%s AND post_number=1",
                         [thread])
    return [person for person in people if person.pk != author["author_id"]]


def open_motion(scope, wording, people):
    cq.mark_prepared(**scope, request_uuid=uuid4())
    if cq.phase(**scope)["phase"] == "CLARITY":
        for person in response_members(scope["thread_uuid"], people):
            cq.confirm_clarity(
                **(scope | {"credential": person.credential}),
                request_uuid=uuid4(),
                version_uuid=wording,
            )
    return cq_reads.vote_status(**scope)["ballot"]


def confirm_last(scope, person):
    """Make the final Clarity response at the caller's cut and return the rule's ballot."""
    wording = cq.phase(**scope)["version"]
    cq.confirm_clarity(**(scope | {"credential": person.credential}),
                       version_uuid=wording, request_uuid=uuid4())
    return cq_reads.vote_status(**scope)["ballot"]


def prepared_ballot(case, scope):
    """Start an ordinary motion under an explicitly disabled Clarity stage."""
    journey, _, topic = case.topic(scope)
    cq.put_forward(**journey, request_uuid=uuid4(), version_uuid=topic["version"])
    cq.mark_prepared(**journey, request_uuid=uuid4())
    ballot = cq_reads.vote_status(**journey)["ballot"]
    case.assertIsNotNone(ballot, "Preparation must open a real ballot when Clarity is off.")
    return journey, ballot


def settle(scope, ballot, people, choices=None):
    choices = ["QUALIFIED"] * len(people) if choices is None else choices
    for person, choice in zip(people, choices, strict=True):
        cq.answer(
            **(scope | {"credential": person.credential}),
            ballot_uuid=ballot,
            request_uuid=uuid4(),
            choice=choice,
        )
    return cq_reads.vote_status(**scope, ballot_uuid=ballot)["result"]


def turn_care_on(scope, predecessor):
    """Where the Board votes, only its vote turns CARE on again (direction 797). Ask it, and let everybody agree."""
    from uuid import uuid5

    from src.intevia.services import care_assistance

    key = uuid4()
    care_assistance.ask_the_board(credential=scope["credential"], organism_uuid=scope["organism_uuid"], choice="ON",
                                  predecessor=predecessor, request_uuid=key)
    route = {name: scope[name] for name in ("credential", "organism_uuid", "circle_uuid")} | {"thread_uuid": uuid5(key, "topic")}
    people = voters(route)
    settle(route, open_motion(route, cq.phase(**route)["version"], people), people)
    assert care_assistance.read_organisation_assistance(credential=scope["credential"], organism_uuid=scope["organism_uuid"])["enabled"]


def configure(case, scope, changes, previous=None, *, reporting_effective_from=None):
    if previous is not None and cq.settings(**scope)["settings"]["enabled"]:
        people = voters(scope)
        if len(people) >= 3:
            journey, wording = propose(
                case,
                scope,
                changes,
                previous,
                reporting_effective_from=reporting_effective_from,
            )
            ballot = open_motion(journey, wording, people)
            result = settle(journey, ballot, people)
            case.assertEqual(result["disposition"], "APPLIED", result)
            return cq_reads.implementation_record(
                **journey, result_uuid=result["post_uuid"]
            )["effect"]["settings_version"]
    if changes.get("enabled"):
        record_outside_answer(scope["organism_uuid"])
    return cq.change_settings(
        **scope,
        changes=changes,
        predecessor=previous,
        request_uuid=uuid4(),
        reporting_effective_from=reporting_effective_from,
    )

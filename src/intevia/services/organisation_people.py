"""Who is in an organisation, and each person's path there, read from the record (direction 249).

Nothing is written here. Every read starts with the reader's own admission to this organisation, under its lock and at one
moment. An active member reads the names and the offices of the others. An Organisation Coordinator also reads each
person's standing, the people who left, and the path of each. A person reads their own path whole.

A Circle is named to a reader only where their own tab "Circles" shows it: member_navigation.visible_circles is the one
answer for both. Somebody who is not active reads one office of others, that of Organisation Coordinator.

A path holds what concerns this one organisation: no email address, no sign-in, no Study Note and no answer in a vote.
"""
from django.db import transaction

from core import models
from src.intevia.services import _record_names, discussion
from src.intevia.services import member_navigation as navigation
from src.intevia.services.person_names import shown_name_sql

PRESENT = ("ACTIVE", "PROBATIONARY", "RESTRICTED", "SUSPENDED")
STANDING = {"ACTIVE": "Active", "PROBATIONARY": "On probation", "RESTRICTED": "Restricted", "SUSPENDED": "Suspended"}
_WHEN_LEAVING = {"ACTIVE": "an active member", "PROBATIONARY": "on probation", "RESTRICTED": "restricted", "SUSPENDED": "suspended"}


class PeopleUnavailable(Exception):
    """This reader may not read this list or this path."""


def _admit(credential, org):
    actor, owner, cut, state = navigation._admitted_scope(credential, org)
    coordinator = state == "ACTIVE" and discussion._rows(
        "SELECT public.disc_office(%s,NULL,%s,%s) IS NOT NULL AS held", [owner, actor.pk, cut])[0]["held"]
    return actor, owner, cut, state, coordinator


def _members(owner, cut, membership=None):
    """Each person who is or was a member, with the state the record gives now, and the name that is shown for them."""
    return discussion._rows(f"""
        SELECT m.id, m.membership_uuid, m.identity_id, {shown_name_sql('m.identity_id')} AS name,
               public.disc_member_apart(m.id) AS apart,
               public.s015_fold_effective_state('core_organismmembership',m.id,%(cut)s,%(cut)s) AS state
          FROM public.core_organismmembership m
         WHERE m.living_organism_id=%(owner)s AND (%(one)s::uuid IS NULL OR m.membership_uuid=%(one)s::uuid)
           AND NOT EXISTS (SELECT FROM public.core_identityresolutionsevered gone WHERE gone.identity_id=m.identity_id)
           AND public.s015_fold_effective_state('core_organismmembership',m.id,%(cut)s,%(cut)s) IS DISTINCT FROM 'PRIVACY_TRANSFORMED'
    """, {"owner": owner, "cut": cut, "one": membership})


# An office rests while the membership is not active: the database's own reader (c2_seat_facts) then gives none.
_ON_HOLD = ("PROBATIONARY", "RESTRICTED", "SUSPENDED")


class _Places:
    """The name each Circle has now, read once, and whether this reader may read it. "seen" is None for a person's own path."""

    def __init__(self, owner, cut, seen=None):
        self.owner, self.cut, self.seen, self.names = owner, cut, seen, {}

    def shows(self, circle_id):
        return circle_id is None or self.seen is None or circle_id in self.seen

    def __call__(self, circle_id):
        if circle_id not in self.names:
            circle = models.Circle.objects.select_related("parent_organism").get(pk=circle_id)
            full, short = _record_names.full_name_and_short_label(owner_id=self.owner, cut=self.cut, circle=circle)
            self.names[circle_id] = (short if circle.kind == "GOVERNANCE" else full, circle.kind == "GOVERNANCE")
        return self.names[circle_id]


def _office(code, circle_id, places):
    from core.organisation_leave import office_name

    label = office_name(code, circle_id is not None)
    return f"{label}, {places(circle_id)[0]}" if circle_id is not None else label


def _holdings(owner, cut, places, membership=None):
    """For each member: the offices they hold, a seat on the Board among them, and the other Circles they are in."""
    offices, circles = {}, {}
    for row in discussion._rows("""
            SELECT f.membership_id, f.role_code, a.circle_id FROM public.c2_seat_facts(%(owner)s,%(cut)s,%(cut)s) f
              JOIN public.core_contextualroleassignment a ON a.id=f.assignment_id
             WHERE f.standing<>'REFUSED' AND (%(one)s::bigint IS NULL OR f.membership_id=%(one)s)
             ORDER BY (a.circle_id IS NOT NULL), (f.role_code<>'COORDINATOR'), a.id
            """, {"owner": owner, "cut": cut, "one": membership}):
        if not places.shows(row["circle_id"]):
            continue
        offices.setdefault(row["membership_id"], []).append(_office(row["role_code"], row["circle_id"], places))
    for row in discussion._rows("""
            SELECT DISTINCT p.membership_id, p.circle_id FROM public.core_circleparticipation p
              JOIN public.core_circle c ON c.id=p.circle_id
             WHERE c.parent_organism_id=%(owner)s AND (%(one)s::bigint IS NULL OR p.membership_id=%(one)s)
               AND p.effective_at<=%(cut)s AND p.recorded_at<=%(cut)s
               AND NOT EXISTS (SELECT FROM public.core_circleparticipationend e
                                WHERE e.participation_id=p.id AND e.effective_at<=%(cut)s AND e.recorded_at<=%(cut)s)
               AND public.s015_fold_effective_state('core_circle',c.id,%(cut)s,%(cut)s) IS DISTINCT FROM 'CLOSED'
             ORDER BY p.circle_id""", {"owner": owner, "cut": cut, "one": membership}):
        if not places.shows(row["circle_id"]):
            continue
        name, board = places(row["circle_id"])
        if board:
            offices.setdefault(row["membership_id"], []).append(f"Trustee, {name}")
        else:
            circles.setdefault(row["membership_id"], []).append(name)
    return {key: list(dict.fromkeys(held)) for key, held in offices.items()}, circles


def _resting(owner, cut, places, membership=None, *, at=None, resting_only=True):
    """For each member who is not active: the offices that the record still gives them and that they cannot use meanwhile.
    The same test as c2_seat_facts makes, but for the membership. A Coordinator and the person themself read these."""
    at = cut if at is None else at
    resting = {}
    for row in discussion._rows("""
            SELECT m.id AS membership_id, r.code, a.circle_id FROM public.core_organismmembership m
              JOIN public.core_contextualroleassignment a ON a.membership_id=m.id
              JOIN public.core_organismroledefinition r ON r.id=a.role_definition_id
              JOIN public.core_livingorganism lo ON lo.id=m.living_organism_id
             CROSS JOIN LATERAL (SELECT e.effective_until, e.effective_until_state, e.authority_basis_id FROM public.core_contextualroleassignmentstateevent e
                  WHERE e.assignment_id=a.id AND e.action='ASSIGN' AND e.effective_at<=%(at)s AND e.received_at<=%(cut)s AND e.recorded_at<=%(cut)s
                  ORDER BY e.effective_at DESC, e.occurred_at DESC, e.received_at DESC, e.recorded_at DESC, e.sequence DESC LIMIT 1) term
              JOIN public.core_authoritybasis b ON b.id=term.authority_basis_id
             WHERE m.living_organism_id=%(owner)s AND (%(one)s::bigint IS NULL OR m.id=%(one)s)
               AND (r.code<>'COORDINATOR' OR r.active) AND (term.effective_until_state<>'FIXED' OR term.effective_until>%(at)s)
               AND (NOT %(resting_only)s OR public.s015_fold_effective_state('core_organismmembership',m.id,%(at)s,%(cut)s) IN ('PROBATIONARY','RESTRICTED','SUSPENDED'))
               AND public.s015_fold_effective_state('core_contextualroleassignment',a.id,%(at)s,%(cut)s)='ACTIVE'
               AND public.c2_office_standing(lo.organism_id,a.assignment_uuid,m.identity_id,b.basis_uuid,%(at)s,%(cut)s)<>'REFUSED'
             ORDER BY (a.circle_id IS NOT NULL), (r.code<>'COORDINATOR'), a.id
            """, {"owner": owner, "cut": cut, "one": membership, "at": at, "resting_only": resting_only}):
        if places.shows(row["circle_id"]):
            resting.setdefault(row["membership_id"], []).append(_office(row["code"], row["circle_id"], places))
    return {key: list(dict.fromkeys(held)) for key, held in resting.items()}


@transaction.atomic
def people(*, credential, organism_uuid):
    """The Organisation Coordinators, for anybody admitted here. The other members, for an active member. The people who left,
    for an Organisation Coordinator."""
    actor, owner, cut, state, coordinator = _admit(credential, organism_uuid)
    rows, places = _members(owner, cut), _Places(owner, cut, navigation.visible_circles(owner, actor.pk, cut, state))
    holding = {row["membership_id"] for row in discussion._rows("""
        SELECT f.membership_id FROM public.c2_seat_facts(%s,%s,%s) f JOIN public.core_contextualroleassignment a ON a.id=f.assignment_id
         WHERE f.role_scope='LIVING_ORGANISM' AND f.role_code='COORDINATOR' AND a.circle_id IS NULL AND f.standing='QUALIFIED'
        """, [owner, cut, cut])}
    # Who is not active reads the Organisation Coordinators and that one office, and no other name or place.
    offices = _holdings(owner, cut, places)[0] if state == "ACTIVE" else {key: [_office("COORDINATOR", None, places)] for key in holding}
    for key, held in (_resting(owner, cut, places) if coordinator else {}).items():
        offices.setdefault(key, []).extend(f"{label}, on hold" for label in held)
    present = [{"name": row["name"], "apart": row["apart"], "holds": row["id"] in holding, "offices": offices.get(row["id"], []), "own": row["identity_id"] == actor.pk,
                # Only a Coordinator reads another person's standing, or has a way to their path.
                "standing": STANDING[row["state"]] if coordinator and row["state"] != "ACTIVE" else "",
                "membership": row["membership_uuid"] if coordinator else None}
               for row in rows if row["state"] in PRESENT]
    present.sort(key=lambda row: (row["name"].casefold(), row["apart"] or "", str(row["membership"])))
    past = []
    if coordinator:
        ended = {row["membership_id"]: row for row in discussion._rows("""
            SELECT DISTINCT ON (t.membership_id) t.membership_id, t.effective_at, t.prior_state
              FROM public.core_organismmembershiptransition t JOIN public.core_organismmembership m ON m.id=t.membership_id
             WHERE m.living_organism_id=%s AND t.resulting_state='ENDED' AND t.effective_at<=%s AND t.recorded_at<=%s
             ORDER BY t.membership_id, t.sequence DESC""", [owner, cut, cut])}
        past = [{"name": row["name"], "apart": row["apart"], "left_at": ended[row["id"]]["effective_at"], "membership": row["membership_uuid"],
                 "standing": _WHEN_LEAVING.get(ended[row["id"]]["prior_state"], "")}
                for row in rows if row["state"] not in PRESENT and row["id"] in ended]
        past.sort(key=lambda row: row["left_at"], reverse=True)
    return {"organisation": navigation._organisation_name(organism_uuid, owner, cut), "coordinator": coordinator,
            "count": len(present), "opens": state == "ACTIVE", "coordinators": [row for row in present if row["holds"]],
            "present": [row for row in present if not row["holds"]] if state == "ACTIVE" else [], "past": past}


def _entry(at, order, title, *details, recorded=None):
    late = recorded is not None and (recorded - at).total_seconds() >= 86400
    return {"at": at, "order": order, "title": title, "details": [line for line in details if line],
            "recorded": recorded if late else None}


def _names(people_ids):
    keys = sorted({key for key in people_ids if key})
    return {row["id"]: row["name"] for row in discussion._rows(
        f"SELECT i.id, {shown_name_sql('i.id')} AS name FROM public.core_identity i WHERE i.id=ANY(%s)", [keys])} if keys else {}


def _decided(decision, names):
    if decision["route"] == "LO_AUTOMATIC":
        return "INTEVIA answered it automatically, by this organisation's own setting."
    if decision["route"].endswith("_CQ"):
        return "The members decided it by a vote."
    who = names.get(decision["responsible_coordinator_id"] or decision["executor_id"])
    return f"Decided by {who}." if who else ""


def _path(member, identity, owner, cut, places):
    """Everything the record holds of one person in this organisation, newest first. A person has one membership here for
    good: leaving ends a period of it, and coming back begins another, so both are one path."""
    known = {"effective_at__lte": cut, "recorded_at__lte": cut}
    asked = list(models.Application.objects.filter(applicant_id=identity, living_organism_id=owner, **known).order_by("effective_at", "pk")
                 .values("pk", "effective_at", "recorded_at"))
    keys = [row["pk"] for row in asked]
    decisions = list(models.ApplicationDecision.objects.filter(application_id__in=keys, **known).values(
        "pk", "route", "outcome", "effective_at", "recorded_at", "responsible_coordinator_id", "executor_id"))
    accepted = dict(models.ApplicationDecisionEffect.objects.filter(decision_id__in=[row["pk"] for row in decisions])
                    .values_list("transition_id", "decision_id"))
    changes = list(models.OrganismMembershipTransition.objects.filter(membership_id=member, **known).order_by("sequence").values(
        "pk", "prior_state", "resulting_state", "reason_class", "actor_id", "effective_at", "recorded_at"))
    offices = discussion._rows("""
        SELECT e.action, e.prior_state, e.resulting_state, e.effective_at, e.recorded_at, r.code, a.circle_id,
               CASE WHEN e.effective_until_state='FIXED' THEN e.effective_until END AS until, a.id AS assignment
          FROM public.core_contextualroleassignmentstateevent e
          JOIN public.core_contextualroleassignment a ON a.id=e.assignment_id
          JOIN public.core_organismroledefinition r ON r.id=a.role_definition_id
         WHERE a.membership_id=%(member)s AND e.effective_at<=%(cut)s AND e.recorded_at<=%(cut)s
         ORDER BY a.id, e.sequence""", {"member": member, "cut": cut})
    joined = list(models.CircleParticipation.objects.filter(membership_id=member, **known).values(
        "pk", "circle_id", "birth_event_id", "effective_at", "recorded_at"))
    ended = list(models.CircleParticipationEnd.objects.filter(participation__membership_id=member, **known).values(
        "participation__circle_id", "actor_id", "effective_at", "recorded_at"))
    # A Circle that this reader may not see is not named in somebody else's path.
    offices = [row for row in offices if places.shows(row["circle_id"])]
    joined = [row for row in joined if places.shows(row["circle_id"])]
    ended = [row for row in ended if places.shows(row["participation__circle_id"])]
    names = _names([row[key] for row in decisions if places.seen is not None or row["outcome"] != "DECLINE"
                    for key in ("responsible_coordinator_id", "executor_id")] + [row["actor_id"] for row in changes])
    entries, left = [], [row["effective_at"] for row in changes if row["resulting_state"] == "ENDED"]

    for row in asked:
        again = any(at <= row["effective_at"] for at in left)
        entries.append(_entry(row["effective_at"], 0, "Applied to join again" if again else "Applied to join", recorded=row["recorded_at"]))
    for row in models.ApplicationWithdrawal.objects.filter(application_id__in=keys, **known).values("effective_at", "recorded_at"):
        entries.append(_entry(row["effective_at"], 1, "Withdrew the application", recorded=row["recorded_at"]))
    for row in decisions:
        if row["outcome"] == "DECLINE":
            entries.append(_entry(row["effective_at"], 1, "The application was declined", _decided(row, names) if places.seen is not None or row["route"] == "LO_AUTOMATIC" or row["route"].endswith("_CQ") else "",
                                  recorded=row["recorded_at"]))
    by_decision = {row["pk"]: row for row in decisions}

    def held(at):
        """The offices this person held at that moment, and whether they had a seat on the Board."""
        found = _resting(owner, cut, places, member, at=at, resting_only=False).get(member, [])
        boards = [row["circle_id"] for row in joined if row["effective_at"] <= at and places(row["circle_id"])[1]]
        boards += [None for row in ended if row["effective_at"] <= at and places(row["participation__circle_id"])[1]]
        return "; ".join(dict.fromkeys(found)), sum(1 if key else -1 for key in boards) > 0

    leavings = {}
    for place, row in enumerate(changes):
        before, now = row["prior_state"], row["resulting_state"]
        new = before in (None, "PROPOSED", "ENDED")
        came_back = any(one["resulting_state"] == "ENDED" for one in changes[:place])
        by = "" if new or row["actor_id"] in (None, identity) else f"By {names.get(row['actor_id'], 'Member')}."
        title, detail = "", ""
        if now == "ACTIVE" and new:
            title = "Came back as a member" if came_back else "Founded the organisation" if row["reason_class"] == "FOUNDING" else "Became a member"
            decision = by_decision.get(accepted.get(row["pk"]))
            if decision:
                title, detail = "Accepted, and came back as a member" if came_back else "Accepted as a member", _decided(decision, names)
        elif now == "PROBATIONARY":
            title = ("Came back, on probation" if came_back else "Became a member, on probation") if new else "Put on probation"
        elif now == "ACTIVE":
            title = {"PROBATIONARY": "Probation ended", "RESTRICTED": "The restriction was lifted",
                     "SUSPENDED": "The suspension was lifted"}.get(before, "Membership is active")
        elif now == "RESTRICTED":
            title = "Membership was restricted"
        elif now == "SUSPENDED":
            title = "Membership was suspended"
        elif now == "ENDED" and before != "PROPOSED":
            title = "Left the organisation" if row["actor_id"] == identity else "Membership ended"
            detail = f"Standing at that moment: {_WHEN_LEAVING[before]}." if before in _WHEN_LEAVING else ""
        elif now == "PRIVACY_TRANSFORMED":
            title = "Personal data was removed"
        rests = ""
        if before == "ACTIVE" and now in _ON_HOLD:
            resting, seat = held(row["effective_at"])
            rests = " ".join(filter(None, (resting and f"On hold from then: {resting}.", seat and "The seat on the Board stays.")))
        elif now == "ACTIVE" and before in _ON_HOLD:
            resting, _ = held(row["effective_at"])
            rests = resting and f"No longer on hold: {resting}."
        if title:
            entry = _entry(row["effective_at"], 9 if now == "ENDED" else 2, title, detail, rests, by, recorded=row["recorded_at"])
            entries.append(entry)
            if now == "ENDED":
                leavings[row["effective_at"]] = (entry, [])

    def close(at, order, what, title, recorded):
        # What ended because the person left is told once, with the leaving.
        if at in leavings:
            leavings[at][1].append(what)
        else:
            entries.append(_entry(at, order, title, recorded=recorded))

    for place, row in enumerate(offices):
        label, last = _office(row["code"], row["circle_id"], places), place + 1 == len(offices) or offices[place + 1]["assignment"] != row["assignment"]
        before, now = row["prior_state"], row["resulting_state"]
        if now == "ACTIVE":
            title = (f"A new term as {label}" if before == "ACTIVE" else f"Again in office as {label}" if before == "SUSPENDED" else f"Became {label}")
            entries.append(_entry(row["effective_at"], 3, title, recorded=row["recorded_at"]))
            if last and row["until"] and row["until"] <= cut:
                close(row["until"], 5, label, f"The term as {label} ended", None)
        elif now == "SUSPENDED":
            entries.append(_entry(row["effective_at"], 5, f"Suspended from office as {label}", recorded=row["recorded_at"]))
        elif now == "ENDED" and before in ("ACTIVE", "SUSPENDED", "PROBATIONARY"):
            close(row["effective_at"], 5, label, f"No longer {label}", row["recorded_at"])
    for row in joined:
        name, board = places(row["circle_id"])
        entries.append(_entry(row["effective_at"], 4, f"Took a seat on the {name}" if board else f"Joined {name}",
                              "When the Circle began." if row["birth_event_id"] and not board else "", recorded=row["recorded_at"]))
    for row in ended:
        name, board = places(row["participation__circle_id"])
        own = row["actor_id"] == identity
        close(row["effective_at"], 6, f"a seat on the {name}" if board else name,
              f"Left the {name}" if board else f"Left {name}" if own else f"No longer in {name}", row["recorded_at"])
    for entry, what in leavings.values():
        if what:
            entry["details"].append("Ended with it: " + "; ".join(dict.fromkeys(what)) + ".")
    entries.sort(key=lambda row: (row["at"], row["order"]), reverse=True)
    for number, entry in zip(range(len(entries), 0, -1), entries):
        entry["number"] = number
    return entries


def _whole(row, owner, cut, org, seen=None):
    places = _Places(owner, cut, seen)
    offices, circles = _holdings(owner, cut, places, row["id"])
    present = row["state"] in PRESENT
    return {"organisation": navigation._organisation_name(org, owner, cut), "name": row["name"], "apart": row["apart"], "present": present,
            "membership": row["membership_uuid"], "standing": STANDING.get(row["state"], "Not a member now"),
            "offices": offices.get(row["id"], []) + [f"{label}. On hold while this membership is {STANDING[row['state']].lower()}."
                                                     for label in _resting(owner, cut, places, row["id"]).get(row["id"], [])],
            "circles": circles.get(row["id"], []) if present else [],
            "path": _path(row["id"], row["identity_id"], owner, cut, places)}


@transaction.atomic
def member(*, credential, organism_uuid, membership):
    """One person's path here, for an Organisation Coordinator. For the person themself, "own" is true and nothing else is read."""
    actor, owner, cut, state, coordinator = _admit(credential, organism_uuid)
    row = next(iter(_members(owner, cut, membership)), None)
    if row and row["identity_id"] == actor.pk:
        return {"own": True}
    if not row or not coordinator or row["state"] == "PROPOSED":
        raise PeopleUnavailable
    return _whole(row, owner, cut, organism_uuid, navigation.visible_circles(owner, actor.pk, cut, state))


@transaction.atomic
def own(*, credential, organism_uuid):
    """The reader's own membership here, whole. Any standing opens it, a suspended one too."""
    actor, owner, cut, _, _ = _admit(credential, organism_uuid)
    row = next((row for row in _members(owner, cut) if row["identity_id"] == actor.pk), None)
    if row is None:
        raise PeopleUnavailable
    return _whole(row, owner, cut, organism_uuid)


@transaction.atomic
def earlier(*, credential, organism_uuid, application):
    """For the Coordinator who reads an application: when this person left before, and the standing they had. None for anybody new."""
    _, owner, cut, _, coordinator = _admit(credential, organism_uuid)
    if not coordinator:
        raise PeopleUnavailable
    rows = discussion._rows("""
        SELECT m.membership_uuid, t.effective_at, t.prior_state, t.actor_id=m.identity_id AS own
          FROM public.core_application a
          JOIN public.core_organismmembership m ON m.identity_id=a.applicant_id AND m.living_organism_id=a.living_organism_id
          JOIN public.core_organismmembershiptransition t ON t.membership_id=m.id
         WHERE a.application_uuid=%s AND a.living_organism_id=%s AND t.resulting_state='ENDED' AND t.prior_state<>'PROPOSED'
           AND NOT EXISTS (SELECT FROM public.core_identityresolutionsevered gone WHERE gone.identity_id=m.identity_id)
           AND public.s015_fold_effective_state('core_organismmembership',m.id,%s,%s) IS DISTINCT FROM 'PRIVACY_TRANSFORMED'
           AND t.effective_at<=%s AND t.recorded_at<=%s ORDER BY t.sequence DESC LIMIT 1""", [application, owner, cut, cut, cut, cut])
    if not rows:
        return None
    row = rows[0]
    return {"membership": row["membership_uuid"], "left_at": row["effective_at"], "left": bool(row["own"]),
            "standing": _WHEN_LEAVING.get(row["prior_state"], ""), "amber": row["prior_state"] in ("SUSPENDED", "RESTRICTED")}

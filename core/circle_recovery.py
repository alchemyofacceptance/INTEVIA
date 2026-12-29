"""The Circle Coordinator's office: how an empty one is filled, and how a second person is added.

The rules are the engine's (circle_commands.recover_circle and the two Circle Coordinator commands of
OrganismRoleService). This module reads who may do what, offers only that, and passes one press on.
"""
import logging
from datetime import timedelta
from uuid import UUID, uuid4, uuid5

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core import signing
from django.db import connection, transaction
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.http import require_http_methods

from core import models, one_press
from core.cache import personal_response
from core.organisation_leave import _scope
from src.intevia.services import _record_names, circle_commands
from src.intevia.services import member_navigation as navigation
from src.intevia.services import organism_office_consent_service as consent
from src.intevia.services.circle_participation import LIVE_PLACES, CircleAccessRefused
from src.intevia.services.clock import database_now
from src.intevia.services.organism_application_authority import ProductionApplicationAuthorityProvider
from src.intevia.services.organism_authority import S015Authority
from src.intevia.services.organism_role_service import OrganismRoleService, may_appoint

log = logging.getLogger(__name__)
_SALT = "circle.coordinator.office"
# These have the same page. Their own two rules stay: a member has seven days to answer, and beside an active Board no
# Coordinator fills the office alone.
_TASKS = circle_commands._SPECIAL_JOIN
_KINDS = ("GENERIC", *_TASKS)
_ACTIONS = ("TAKE", "ASK", "CONSENT", "DECLINE", "WITHDRAW", "COMPLETE", "PUT_AWAY")
_CHANGED = "Something this page showed changed while it was open. Nothing was recorded. Read the page again."
_REFUSED = "We could not record this. Nothing has changed. Read the page again."
_BUSY = "Someone is filling this office at this moment. Look at the Circle's page in a minute."
_ASKED = {False: "{name} has already been asked, and has not answered yet. Nothing has changed.",
          True: "{name} has already been asked, and accepted. Nothing has changed."}
_CHOOSE = "Choose a member of this Circle. Nothing has changed."
# A member whose acceptance was not taken up reads so on Home for as long as an answer to an offer to teach is told.
TOLD_FOR = timedelta(days=14)
_TOLD = ("ASKER_GONE", "PUT_AWAY")
_OPEN = "We could not open this page. Please try again."
_UNKNOWN = "We could not confirm the result. Check the Circle's page before trying again."

# An office can be empty with no recovery period: the engine opens none where the organisation itself lost its
# Coordinator at the same moment, so there is then no date after which the Circle becomes dormant.
# One person, one Circle, one moment. Each column is the engine's own function, never a second rule.
_STANDING = """
    SELECT ep.cause, coalesce(ep.loss, ended.at), ep.deadline, ep.status, public.cmt_empty(c.id,%(at)s,%(at)s),
           EXISTS (SELECT FROM public.cmt_mandates h WHERE h.organism_id=c.parent_organism_id AND h.circle_id=c.id),
           public.s015_fold_effective_state('core_livingorganism',c.parent_organism_id,%(at)s,%(at)s)='ACTIVE',
           public.circle_effective_state(c.id,%(at)s,%(at)s),
           public.circle_lo_office(c.parent_organism_id,%(person)s,%(at)s,%(at)s),
           CASE WHEN c.kind='GENERIC' THEN public.circle_current_office(c.id,%(person)s,%(at)s,%(at)s)
                ELSE public.u4j_office(c.id,%(person)s,%(at)s,%(at)s) END,
           c.kind='GENERIC' AND public.circle_direct_volunteer(c.parent_organism_id,%(at)s,%(at)s),
           (SELECT p.participation_uuid FROM public.core_circleparticipation p
             JOIN public.core_organismmembership m ON m.id=p.membership_id AND m.identity_id=%(person)s
             WHERE p.circle_id=c.id
               AND public.circle_office_place(c.id,m.id,'place:'||p.participation_uuid,%(at)s,%(at)s) LIMIT 1),
           ended.held IS FALSE AND ended.at IS NOT NULL
             AND public.circle_effective_state(c.id,%(at)s,%(at)s) IN ('ACTIVE','DORMANT'),
           c.kind<>'GENERIC' AND (public.cq3_board(c.parent_organism_id,%(at)s,%(at)s) IS NOT NULL
             OR public.u4a_unreadable(c.parent_organism_id,%(at)s,%(at)s))
      FROM public.core_circle c LEFT JOIN LATERAL public.circle_episode(c.id,%(at)s,%(at)s) ep ON true
      CROSS JOIN LATERAL (
        SELECT bool_or(public.s015_fold_effective_state('core_contextualroleassignment',a.id,%(at)s,%(at)s)='ACTIVE') AS held,
               max(e.effective_at) AS at
          FROM public.core_contextualroleassignment a
          JOIN public.core_organismroledefinition d ON d.id=a.role_definition_id AND d.scope='CIRCLE' AND d.code='COORDINATOR'
          LEFT JOIN public.core_contextualroleassignmentstateevent e ON e.assignment_id=a.id AND e.action='END'
           AND e.prior_state='ACTIVE' AND e.effective_at<=%(at)s AND e.recorded_at<=%(at)s
         WHERE a.circle_id=c.id) ended
     WHERE c.id=%(circle)s
"""

# When a nomination stopped waiting, and why, is the engine's own reading: public.circle_nomination_ended (0310). The rules
# that let somebody complete an appointment refuse by it, and the pages tell by it, so neither can say what the other
# does not.
_ENDED = "LEFT JOIN LATERAL public.circle_nomination_ended(a.id,%(at)s,%(at)s) over ON true"

# Nominations: proposed, the nominee's place still the same, and not declined or withdrawn. The answered ones stay in the
# record for ever, so they are left out before the engine is asked anything about a nomination.
# rests: in a Circle with a task only the person who asked can complete it, and at this moment they cannot act from the
# office they asked from, or cannot sign in. That is no end. An end is circle_nomination_ended's alone.
_NOMINATIONS = f"""
    WITH open AS MATERIALIZED (
        SELECT a.*, c.kind, c.circle_uuid, c.parent_organism_id FROM public.core_contextualroleassignment a
          JOIN public.core_organismroledefinition d ON d.id=a.role_definition_id AND d.scope='CIRCLE'
           AND d.code='COORDINATOR' AND d.active
          JOIN public.core_circle c ON c.id=a.circle_id
         WHERE a.circle_id=%(circle)s
           AND coalesce((SELECT k.action FROM public.core_officeappointmentconsent k WHERE k.assignment_id=a.id
                          ORDER BY k.ordinal DESC LIMIT 1),'CONSENT')='CONSENT'),
    a AS MATERIALIZED (
        SELECT open.* FROM open
         WHERE public.s015_fold_effective_state('core_contextualroleassignment',open.id,%(at)s,%(at)s)='PROPOSED')
    SELECT a.assignment_uuid, p.event_uuid, m.identity_id, p.actor_id,
           public.circle_office_consent(a.id,%(at)s,%(at)s) IS NOT NULL AS accepted,
           shown.display_name, asker.display_name, p.evidence_reference, over.ended_at, over.reason,
           public.u4a_in_time(p.recorded_at,%(at)s),
           over.ended_at IS NULL AND a.kind<>'GENERIC' AND NOT EXISTS (
             SELECT FROM (VALUES (public.u4j_office(a.circle_id,p.actor_id,%(at)s,%(at)s)),
                                 (public.circle_lo_office(a.parent_organism_id,p.actor_id,%(at)s,%(at)s))) now(office)
              WHERE EXISTS (SELECT FROM public.core_identity i
                JOIN public.auth_user u ON u.id=i.credential_id
                WHERE i.id=p.actor_id AND i.access_state='active' AND u.is_active)
                AND p.authority_decision_reference=public.circle_office_decision(now.office,a.circle_uuid,
                    'NOMINATE:'||a.assignment_uuid||':'||p.evidence_reference,p.actor_id,m.identity_id)) AS rests
      FROM a
      JOIN public.core_organismmembership m ON m.id=a.membership_id
      JOIN public.core_contextualroleassignmentstateevent p ON p.assignment_id=a.id AND p.sequence=1
      LEFT JOIN LATERAL (SELECT r.display_name FROM public.core_identityresolution r WHERE r.identity_id=m.identity_id
        AND NOT EXISTS (SELECT FROM public.core_identityresolutionsevered z WHERE z.identity_id=r.identity_id)) shown ON true
      LEFT JOIN LATERAL (SELECT r.display_name FROM public.core_identityresolution r WHERE r.identity_id=p.actor_id
        AND NOT EXISTS (SELECT FROM public.core_identityresolutionsevered z WHERE z.identity_id=r.identity_id)) asker ON true
      {_ENDED}
     WHERE p.action='PROPOSE' AND p.recorded_at<=%(at)s
       AND public.circle_office_place(a.circle_id,m.id,p.evidence_reference,%(at)s,%(at)s)
       AND public.c1b_period_at(m.id,p.effective_at,p.recorded_at) IS NOT DISTINCT FROM
           public.c1b_period_at(m.id,%(at)s,%(at)s)
     ORDER BY p.recorded_at, a.id
"""

_CANDIDATES = f"""
    WITH places AS ({LIVE_PLACES})
    SELECT p.participation_uuid, r.display_name FROM places p
      LEFT JOIN public.core_identityresolution r ON r.identity_id=p.identity_id
       AND NOT EXISTS (SELECT FROM public.core_identityresolutionsevered z WHERE z.identity_id=p.identity_id)
     WHERE p.circle_id=%(circle)s AND p.identity_id<>ALL(%(out)s)
       AND public.circle_office_place(p.circle_id,p.membership_id,'place:'||p.participation_uuid,%(at)s,%(at)s)
       AND NOT EXISTS (SELECT FROM public.circle_holders(p.circle_id,%(at)s,%(at)s) h WHERE h.person=p.identity_id)
     ORDER BY p.membership_id
"""


def can_be_filled(circle, at):
    # Whether this Circle's page has a way to fill its office: beside an active Board, one with a task has none yet.
    if circle.kind not in _TASKS:
        return True
    with connection.cursor() as cursor:
        cursor.execute("SELECT public.cq3_board(%(lo)s,%(at)s,%(at)s) IS NULL AND NOT public.u4a_unreadable(%(lo)s,%(at)s,%(at)s)",
                       {"lo": circle.parent_organism_id, "at": at})
        return cursor.fetchone()[0]


def _name(text):
    return (text or "").strip() or "A member"


def facts(actor, owner, at, state, circle, organisation):
    # What one admitted person may know and do about this Circle Coordinator's office at this moment.
    #
    # The caller holds the person's and the organisation's locks. Nominations are named only to the person asked
    # and to the holder of the office that may appoint. can names the acts to offer; the engine decides again.
    args = {"at": at, "person": actor.pk, "circle": circle.pk, "lo": organisation, "known": at}
    with connection.cursor() as cursor:
        cursor.execute(_STANDING, args)
        (cause, since, deadline, status, reserved, committee, ready, effective, parent, own_office, direct,
         place, vacant, board) = cursor.fetchone()
        cursor.execute(_NOMINATIONS, args)
        rows = [dict(zip(("assignment", "proposal", "person", "asker_id", "accepted", "name", "asker", "place", "ended",
                          "reason", "in_time", "rests"), row)) for row in cursor.fetchall()]
        for row in rows:
            row["name"], row["asker"] = _name(row["name"]), _name(row["asker"])
        ended = [row for row in rows if row["ended"]]
        rows = [row for row in rows if not row["ended"]]
        active = state == "ACTIVE" and ready
        # While the office is empty only an Organisation Coordinator appoints. Otherwise a Circle Coordinator does.
        office = parent if vacant else own_office if effective == "ACTIVE" and not committee else None
        office = office if active and not reserved else None
        asked = [row for row in rows if active and not reserved and row["person"] == actor.pk and not row["accepted"]]
        accepted = [row for row in rows if office and row["accepted"] and row["person"] != actor.pk]
        waiting = [row for row in rows if office and not row["accepted"]]
        # Nobody has answered, and nobody could complete it now: whoever may ask can put it away and need not wait.
        resting = [row for row in waiting if row["rests"] and row["person"] != actor.pk]
        mine = [row for row in rows if active and row["person"] == actor.pk and row["accepted"]]
        # In a Circle with a task nobody completes but the person who asked, so the member reads that name.
        for row in asked + mine:
            row["who"] = (row["asker"] if circle.kind != "GENERIC" else
                          "an Organisation Coordinator" if vacant else "a Circle Coordinator")
            row["who_first"] = row["who"] if circle.kind != "GENERIC" else "A" + row["who"][1:]  # A name stays as written.
            row["stuck"] = (circle.kind != "GENERIC" and row["accepted"]
                            and (row["rests"] or not may_appoint(circle, row["asker_id"], actor.pk, row["assignment"], at)))
        # Said once, of the newest, and never to somebody who has been asked again or holds the office now. Where the
        # person who asked no longer holds that office, or it was put away, a member who has not answered is told too.
        told = [row for row in ended if (row["accepted"] or row["reason"] in _TOLD) and row["person"] == actor.pk
                and at - row["ended"] < TOLD_FOR][-1:]
        if own_office or any(row["person"] == actor.pk for row in rows):
            told = []
        # The button and the press ask the engine one question, in one place (organism_role_service.may_appoint).
        for row in accepted:
            row["completes"] = may_appoint(circle, actor.pk, row["person"], row["assignment"], at)
            if row["rests"]:
                row["stop"] = (f'In this Circle only {row["asker"]}, who asked, can complete it, and cannot at the moment. '
                               "It waits. You can put it away and ask again.")
            elif circle.kind != "GENERIC" and row["asker_id"] != actor.pk:
                row["stop"] = f'In this Circle only {row["asker"]}, who asked, can complete it. You can put it away and ask again.'
            elif board and not row["in_time"]:
                row["stop"] = ("The seven days are over, and this organisation now has a Board, so one Coordinator can no "
                               "longer complete it.")
            else:
                row["stop"] = "It cannot be completed now. You can put it away and ask again."
        candidates = []
        if office and not board:
            cursor.execute(_CANDIDATES, dict(args, out=[actor.pk, *(row["person"] for row in rows)]))
            candidates = [(str(key), _name(name)) for key, name in cursor.fetchall()]
        # Whoever may ask reads which requests ended because the person who asked no longer holds that office.
        free = {"place:" + key for key, _ in candidates}
        lapsed = list({row["person"]: dict(row, own=row["asker_id"] == actor.pk) for row in ended
                       if row["reason"] == "ASKER_GONE" and row["place"] in free and at - row["ended"] < TOLD_FOR}.values())
    dormant = status == "EXPIRED"
    volunteer = bool(circle.kind == "GENERIC" and active and vacant and not dormant and not reserved and not parent and place)
    can = set()
    if office and vacant and not board or volunteer and direct:
        can.add("TAKE")
    if candidates:
        can.add("ASK")
    if accepted:
        can.update(("COMPLETE", "PUT_AWAY"))
        if not any(row["completes"] for row in accepted):
            can.discard("COMPLETE")
    if resting:
        can.add("PUT_AWAY")
    if mine:
        can.add("WITHDRAW")
    if asked:
        can.update(("CONSENT", "DECLINE"))
    full = _record_names.full_name_and_short_label(owner_id=owner, cut=at, circle=circle)[0]
    return {
        "name": full, "circle_uuid": circle.circle_uuid, "vacant": vacant, "since": since, "deadline": deadline,
        "dormant": dormant, "reserved": reserved, "organisation_ready": ready, "office": office, "place": place,
        "needs_vote": volunteer and not direct, "asked": asked, "accepted": accepted, "waiting": waiting,
        "resting": resting, "names": state == "ACTIVE",
        "mine": mine, "told": told, "lapsed": lapsed, "board": board, "task": circle.kind != "GENERIC",
        "read_circle": circle, "read_at": at,
        "candidates": candidates, "can": can, "direct": direct,
        "reviewed": [str(cause), str(since), str(status), str(office), str(place), bool(direct),
                     [str(row["assignment"]) for row in asked], [str(row["assignment"]) for row in accepted],
                     [str(row["assignment"]) for row in mine], [str(row["assignment"]) for row in resting], bool(vacant)],
    }


def _label(shown):
    # The one button for the person who looks. None when this person can do nothing here.
    if shown["asked"]:
        return "Answer the request"
    if shown["accepted"]:
        return "Complete the appointment" if "COMPLETE" in shown["can"] else "See the acceptance"
    if shown["mine"]:
        return "See your answer"
    if shown["office"] and shown["vacant"] and not shown["board"]:
        return "Fill this office"
    if "TAKE" in shown["can"]:
        return "Volunteer as Circle Coordinator"
    if "ASK" in shown["can"]:
        return "Add another Circle Coordinator"
    return None


def _admit(user, org):
    admitted = navigation._admitted_scope(user, org)
    if admitted[3] == "PROBATIONARY":
        raise navigation.NavigationUnavailable()
    return admitted


@transaction.atomic
def _read(user, org, circle):
    return _facts(_admit(user, org), org, circle)


def _facts(admitted, org, circle):
    actor, owner, at, state = admitted
    row = models.Circle.objects.filter(parent_organism_id=owner, circle_uuid=circle, kind__in=_KINDS).first()
    if row is None:
        raise navigation.NavigationUnavailable()
    return dict(facts(actor, owner, at, state, row, org), organisation=navigation._organisation_name(org, owner, at))


def card(request, org, circle):
    # The Circle page's card, or None where the office is held and this person has nothing to do about it.
    try:
        shown = _read(request.user, org, circle)
    except navigation.NavigationUnavailable:
        return None
    label = _label(shown)
    if not shown["vacant"] and not label:
        return None
    return dict(shown, label=label, url=reverse("circle_coordinator", args=[org, circle]))


# Every Circle whose office asks something of this person, in one reading and with no lock. It only chooses: each Circle
# found is read afresh under its own admission. Whoever can do nothing about an office takes no lock for it. The engine is
# asked whether a nomination ended only where the answer counts here: never of one declined or taken back.
_HOME = f"""
    WITH own AS MATERIALIZED (
        SELECT lo.id, lo.organism_id, public.circle_lo_office(lo.id,%(person)s,%(at)s,%(at)s) AS office,
               public.circle_direct_volunteer(lo.id,%(at)s,%(at)s) AS direct
          FROM public.core_livingorganism lo WHERE lo.organism_id=ANY(%(own)s)),
    offices AS MATERIALIZED (
        SELECT a.id, a.circle_id, a.membership_id, a.state FROM public.core_contextualroleassignment a
          JOIN public.core_organismroledefinition d ON d.id=a.role_definition_id AND d.scope='CIRCLE' AND d.code='COORDINATOR'
          JOIN public.core_circle c ON c.id=a.circle_id JOIN own ON own.id=c.parent_organism_id
         WHERE a.state IN ('ACTIVE','PROPOSED')),
    open AS MATERIALIZED (
        SELECT a.id, a.circle_id, m.identity_id AS person, answer.action
          FROM offices a JOIN public.core_organismmembership m ON m.id=a.membership_id
          LEFT JOIN LATERAL (SELECT k.action FROM public.core_officeappointmentconsent k WHERE k.assignment_id=a.id
                              ORDER BY k.ordinal DESC LIMIT 1) answer ON true
         WHERE a.state='PROPOSED' AND (answer.action='CONSENT' OR answer.action IS NULL AND m.identity_id=%(person)s)),
    asked AS MATERIALIZED (
        SELECT a.circle_id, a.person, a.action, over.ended_at AS ended, over.reason FROM open a {_ENDED})
    SELECT own.organism_id, c.circle_uuid
      FROM public.core_circle c JOIN own ON own.id=c.parent_organism_id
      CROSS JOIN LATERAL (SELECT NOT EXISTS (SELECT FROM offices h WHERE h.circle_id=c.id AND h.state='ACTIVE')
                                 AND c.state IN ('ACTIVE','DORMANT') AS empty) now
     WHERE c.kind IN ('GENERIC','APPLICATION','FINANCE','OPERATIONS') AND (
           EXISTS (SELECT FROM asked q WHERE q.circle_id=c.id AND q.person=%(person)s
                    AND (q.ended IS NULL AND q.action IS NULL OR (q.action='CONSENT' OR q.reason IN ('ASKER_GONE','PUT_AWAY'))
                         AND q.ended>%(told)s))
        OR now.empty AND own.office IS NOT NULL
        OR c.kind='GENERIC' AND now.empty AND own.direct AND c.state='ACTIVE' AND EXISTS (
               SELECT FROM public.core_circleparticipation t JOIN public.core_organismmembership m
                   ON m.id=t.membership_id AND m.identity_id=%(person)s
                WHERE t.circle_id=c.id AND public.circle_place_at(c.id,m.id,%(at)s,%(at)s))
        OR NOT now.empty AND EXISTS (SELECT FROM asked q WHERE q.circle_id=c.id AND q.action='CONSENT' AND q.ended IS NULL)
           AND CASE WHEN c.kind='GENERIC' THEN public.circle_current_office(c.id,%(person)s,%(at)s,%(at)s)
                    ELSE public.u4j_office(c.id,%(person)s,%(at)s,%(at)s) END IS NOT NULL)
     ORDER BY own.organism_id, c.id
"""


def _home_items(shown):
    # One Circle's lines on Home: what waits for this person, and what became of an acceptance of theirs.
    name = shown["name"]
    if shown["told"] and shown["told"][0]["reason"] == "ASKER_GONE":
        yield (f"The request that you become a Circle Coordinator of {name} has ended.",
               f'{shown["told"][0]["asker"]} asked you, and no longer holds the office they asked from. You need do '
               "nothing. Your place in the Circle stays as it is, and you can be asked again.")
    elif shown["told"] and not shown["told"][0]["accepted"]:
        yield (f"The request that you become a Circle Coordinator of {name} has ended.",
               "You need do nothing. Your place in the Circle stays as it is, and you can be asked again.")
    elif shown["told"]:
        yield (f"Thank you for offering to be a Circle Coordinator of {name}.",
               "Your offer was not taken up this time. Your place in the Circle stays as it is.")
    if shown["asked"]:
        yield f'{shown["asked"][0]["asker"]} asked you to be a Circle Coordinator of {name}.', "You can accept or decline."
    elif shown["accepted"]:
        yield (f'{shown["accepted"][0]["name"]} accepted the office of Circle Coordinator of {name}.',
               "Complete the appointment, or put the acceptance away." if "COMPLETE" in shown["can"]
               else shown["accepted"][0]["stop"])
    elif shown["vacant"] and "TAKE" in shown["can"] and not shown["mine"]:
        yield (f"{name} has no Circle Coordinator.", "You can take the office, or ask a member of the Circle."
               if shown["office"] else "You can volunteer.")


def home_offices(request):
    # Circle offices this person can do something about, for Home's Waiting for you, and whether a read failed.
    #
    # One reading without a lock chooses the Circles. Each organisation that has one is then locked once, and its Circles
    # are read under that admission. A Circle Coordinator is not told on Home that another could be added.
    from src.intevia.services.organism_membership_service import OrganismMembershipReader

    person = getattr(request, "intevia_identity", None)
    if not getattr(person, "pk", None):
        return [], False
    items, failed, found = [], False, {}
    try:
        with transaction.atomic():
            own = [row.organism_id for row in OrganismMembershipReader().list_own_memberships(person)]
            if own:
                at = database_now()
                with connection.cursor() as cursor:
                    cursor.execute(_HOME, {"at": at, "person": person.pk, "own": own, "told": at - TOLD_FOR})
                    for org, circle in cursor.fetchall():
                        found.setdefault(org, []).append(circle)
    except Exception as exc:
        log.error("Home could not check Circle Coordinator vacancies. %s", type(exc).__name__)
        return [], True
    for org, circles in found.items():
        try:
            with transaction.atomic():
                admitted = _admit(request.user, org)
                for circle in circles:
                    try:
                        with transaction.atomic():
                            shown = _facts(admitted, org, circle)
                    except navigation.NavigationUnavailable:
                        continue
                    except Exception as exc:
                        log.error("Home could not read a Circle Coordinator vacancy. %s", type(exc).__name__)
                        failed = True
                        continue
                    items += [{"title": title, "line": line, "organisation": shown["organisation"]["full_name"],
                               "url": reverse("circle_coordinator", args=[org, circle])}
                              for title, line in _home_items(shown)]
        except navigation.NavigationUnavailable:
            continue
        except Exception as exc:
            log.error("Home could not read Circle Coordinator vacancies. %s", type(exc).__name__)
            failed = True
    return sorted(items, key=lambda item: item["title"].casefold()), failed


class AskForm(forms.Form):
    member = forms.ChoiceField(label="Which member of this Circle?")

    def __init__(self, *args, candidates=(), **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["member"].choices = [("", "Choose a member"), *candidates]


def _page(request, org, circle, shown, error=None, status=200):
    context = {"circle_url": reverse("circle_page", args=[org, circle]), "error": error, "library_org": org}
    if shown:
        def token(action, target=""):
            return signing.dumps([_scope(request, org), str(circle), action, str(target), shown["reviewed"], uuid4().hex],
                                 salt=_SALT)

        context.update(shown, circle_office=shown, title=f'{shown["name"]} needs a Circle Coordinator' if shown["vacant"]
                       else f'Circle Coordinators of {shown["name"]}')
        if "TAKE" in shown["can"]:
            context["take"] = token("TAKE")
        if "ASK" in shown["can"]:
            context.update(ask=token("ASK"), form=AskForm(candidates=shown["candidates"]))
        for row in shown["asked"]:
            row.update(consent=token("CONSENT", row["assignment"]), decline=token("DECLINE", row["assignment"]))
        for row in shown["accepted"]:
            row.update(complete=token("COMPLETE", row["assignment"]), put_away=token("PUT_AWAY", row["assignment"]))
        for row in shown["resting"]:
            row["put_away"] = token("PUT_AWAY", row["assignment"])
        for row in shown["mine"]:
            row["take_back"] = token("WITHDRAW", row["assignment"])
    else:
        context["title"] = "Circle Coordinator"
    return render(request, "core/circle_coordinator.html", context, status=status)


def _roles():
    authority = S015Authority(provider=ProductionApplicationAuthorityProvider())
    return OrganismRoleService(authority=authority, clock=database_now)


def _done(action, key, target):
    # Whether this very press is on the record.
    if action in ("TAKE", "ASK"):
        made = uuid5(key, "recover-circle-coordinator" if action == "TAKE" else "assignment")
        return models.ContextualRoleAssignment.objects.filter(assignment_uuid=made).exists()
    if action == "COMPLETE":
        return models.ContextualRoleAssignmentStateEvent.objects.filter(event_uuid=uuid5(key, "assign")).exists()
    if action == "PUT_AWAY":
        return models.CircleOfficeSetAside.objects.filter(pk=key).exists()
    return models.OfficeAppointmentConsent.objects.filter(
        assignment__assignment_uuid=target, request_reference="circle-office:" + key.hex, action=action).exists()


def _act(request, org, circle, shown, action, target, key):
    scope = dict(credential=request.user, organism_uuid=org, circle_uuid=circle)
    if action == "TAKE":
        circle_commands.recover_circle(**scope, request_uuid=key)
    elif action == "ASK":
        _roles().nominate_circle_coordinator(**scope, participation_uuid=UUID(target),
                                             assignment_uuid=uuid5(key, "assignment"), request_uuid=uuid5(key, "propose"))
    elif action == "COMPLETE":
        _roles().appoint_circle_coordinator(**scope, assignment_uuid=UUID(target), request_uuid=uuid5(key, "assign"))
    elif action == "PUT_AWAY":
        # Plain data: the engine has no act for this. The proposal and the acceptance stay in the record as they were.
        with transaction.atomic():
            fresh = _read(request.user, org, circle)
            if target not in [str(row["assignment"]) for row in fresh["accepted"] + fresh["resting"]]:
                raise CircleAccessRefused("This is no longer waiting.")
            models.CircleOfficeSetAside.objects.create(
                pk=key, assignment=models.ContextualRoleAssignment.objects.get(assignment_uuid=target),
                person=request.intevia_identity, set_aside_at=database_now())
    else:
        row = next(row for row in shown["mine" if action == "WITHDRAW" else "asked"] if str(row["assignment"]) == target)
        at = database_now()
        service = consent.OfficeAppointmentConsentService(
            authority=S015Authority(provider=ProductionApplicationAuthorityProvider()), clock=database_now)
        service.record_office_consent(consent.RecordOfficeConsentCommand(
            credential=request.user, request_reference="circle-office:" + key.hex, idempotency_key=key.hex,
            occurred_at=at, effective_at=at, assignment_uuid=row["assignment"], proposal_event_uuid=row["proposal"],
            action=action))


def _said(shown, action, target):
    name = shown["name"]
    if action == "TAKE":
        return f"You are now Circle Coordinator of {name}."
    if action == "ASK":
        return f'You asked {dict(shown["candidates"])[target]}. The request is waiting on their Home page.'
    if action == "CONSENT":
        row = next(row for row in shown["asked"] if str(row["assignment"]) == target)
        return (f'You accepted. It waits until {row["who"]} can complete the appointment.' if row["rests"]
                else f'You accepted. {row["who_first"]} now completes the appointment.')
    if action == "DECLINE":
        return "You declined. Your place in the Circle is unchanged."
    if action == "WITHDRAW":
        return "You took your acceptance back. Your place in the Circle is unchanged."
    row = next(row for row in shown["accepted"] + shown["resting"] if str(row["assignment"]) == target)
    chosen = row["name"]
    if action == "PUT_AWAY":
        return f"The {'acceptance' if row['accepted'] else 'request'} is put away. {chosen} is told on their Home page. You can ask them again."
    return f"{chosen} is now a Circle Coordinator of {name}."


def _taken(shown, person):
    # For the one who comes second: that the office is taken, and by whom where the Circle's page names them to this reader.
    holders = circle_commands.office_holders("default", shown["read_circle"], shown["read_at"])
    if person.pk in [key for key, _, _ in holders]:
        return f'You are already a Circle Coordinator of {shown["name"]}. Nothing more was recorded.'
    return circle_commands.taken_words(holders, shown["read_at"], named=shown["names"])


def _submit(request, org, circle, action, target, reviewed, key):
    if _done(action, key, target):
        return redirect("circle_page", org=org, circle=circle)
    shown = _read(request.user, org, circle)
    if action == "ASK":
        # Two Coordinators may ask the same member. The second reads why, not that "something" changed.
        chosen = "place:" + request.POST.get("member", "")
        already = next((row for row in shown["waiting"] + shown["accepted"] if row["place"] == chosen), None)
        if already:
            return _page(request, org, circle, shown, _ASKED[already["accepted"]].format(name=already["name"]), 409)
    if reviewed != shown["reviewed"] or action not in shown["can"]:
        log.warning("Circle office press refused. The office, the person's standing or a nomination changed.")
        taken = reviewed[-1] is True and not shown["vacant"]
        return _page(request, org, circle, shown, _taken(shown, request.intevia_identity) if taken else _CHANGED, 409)
    if action == "ASK":
        target = request.POST.get("member", "")
        if target not in dict(shown["candidates"]):
            return _page(request, org, circle, shown, _CHOOSE, 400)
    try:
        _act(request, org, circle, shown, action, target, key)
    except Exception as exc:
        refusal = getattr(getattr(exc, "refusal_code", None), "value", "")
        log.warning("Circle office press failed. %s %s", type(exc).__name__, refusal)
        if not _done(action, key, target):
            if not isinstance(exc, (CircleAccessRefused, ValueError, PermissionError)):
                log.error("Circle office press was refused outside its ordinary rules. %s", type(exc).__name__)
            fresh = _read(request.user, org, circle)
            taken = shown["vacant"] and not fresh["vacant"]
            return _page(request, org, circle, fresh, _taken(fresh, request.intevia_identity) if taken else _REFUSED, 409)
    messages.success(request, _said(shown, action, target))
    return redirect("circle_page", org=org, circle=circle)


@transaction.non_atomic_requests
@personal_response
@login_required(login_url="login")
@require_http_methods(["GET", "HEAD", "POST"])
def coordinator(request, org, circle):
    post = request.method == "POST"
    try:
        if not post:
            return _page(request, org, circle, _read(request.user, org, circle))
        if (request.FILES or set(request.POST) - {"command", "member", "csrfmiddlewaretoken"}
                or len(request.POST.getlist("command")) != 1 or len(request.POST.getlist("member")) > 1):
            raise navigation.NavigationUnavailable()
        try:
            binding, place, action, target, reviewed, key = signing.loads(request.POST["command"], salt=_SALT)
            key = UUID(key)
        except (signing.BadSignature, ValueError, TypeError):
            raise navigation.NavigationUnavailable() from None
        if binding != _scope(request, org) or place != str(circle) or action not in _ACTIONS:
            raise navigation.NavigationUnavailable()
        try:
            with one_press.hold("circle-coordinator:" + str(circle)):
                return _submit(request, org, circle, action, target, reviewed, key)
        except one_press.Taken:
            return _page(request, org, circle, _read(request.user, org, circle), _BUSY, 409)
    except navigation.NavigationUnavailable:
        log.warning("Circle Coordinator page refused. Scope, signed form or membership unavailable.")
        return render(request, "core/organisation_unavailable.html", {"refused_submission": post}, status=404)
    except Exception as exc:
        log.error("Circle Coordinator page failed. %s", type(exc).__name__)
        return _page(request, org, circle, None, _UNKNOWN if post else _OPEN, 503)

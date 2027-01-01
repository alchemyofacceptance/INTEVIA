from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.db.models import F, Q
from django.urls import reverse

from core import board_meetings as meetings, meeting_page_records, meeting_vote, models
from src.intevia.services import discussion
from src.intevia.services.clock import database_now
from src.intevia.services._record_names import organisation_labels

Agenda = models.MeetingAgenda
Item = models.MeetingAgendaItem
Request = models.MeetingAgendaRequest
CHANGED = "The business list changed. Check it before saving your words again."


def may_prepare(meeting, person, at):
    if meetings._caller(meeting.board, person):
        return True
    return meetings._one("""public.meeting_trustee(%s,%s,%s) AND EXISTS(
        SELECT FROM public.core_organismroledefinition d
        JOIN public.core_contextualroleassignment a ON a.role_definition_id=d.id
        JOIN public.core_organismmembership u ON u.id=a.membership_id
        WHERE d.living_organism_id=%s AND d.kind='BOARD_OFFICE' AND d.scope='LIVING_ORGANISM'
        AND d.code='SECRETARY' AND u.living_organism_id=d.living_organism_id
        AND u.identity_id=%s AND public.elect_office_effective(a.id,%s,%s))""",
        meeting.board_id, person.pk, at, meeting.board.parent_organism_id, person.pk, at, at)


def initialise(meeting, actor):
    agenda = Agenda.objects.create(meeting=meeting)
    Item.objects.create(agenda=agenda, position=0, kind="DECLARATIONS",
                        title="Declarations of interest", changed_by=actor)
    return agenda


def _locked(meeting, person):
    if not getattr(settings, "INTEVIA_BOARD_MEETINGS", False):
        raise meetings.Refused("Board meetings are not available.")
    actor = discussion._actor(person.credential)
    row = meetings._locked(meeting)
    agenda = Agenda.objects.select_for_update().filter(meeting=row).first()
    if not agenda:
        raise meetings.Refused("This meeting has no prepared business list.")
    return row, actor, agenda, database_now()


def _preparing(meeting, actor, at):
    if not may_prepare(meeting, actor, at):
        raise meetings.Refused("Only the Chair or Secretary can prepare business before the meeting opens.")
    if meetings._phase(meeting, at) not in ("WAITING", "GATHERING"):
        raise meetings.Refused("The preparation of this meeting has ended." if at < meeting.starts_at else "The meeting has opened. Your words were not saved.")


def _trustee(meeting, actor, at):
    return meetings._one("public.meeting_trustee(%s,%s,%s)", meeting.board_id, actor.pk, at)


def _check(agenda, revision):
    if agenda.revision != revision:
        raise meetings.Refused(CHANGED)


def _bump(agenda):
    agenda.revision += 1
    agenda.save(update_fields=["revision"])


def _items(agenda):
    return agenda.items.exclude(state="REMOVED").order_by("position", "pk")


def _next_position(agenda):
    return (agenda.items.order_by("-position").values_list("position", flat=True).first() or 0) + 1


def _words(title, words):
    title, words = title.strip(), words.strip()
    if not title or len(title) > 200 or len(words) > 2000:
        raise meetings.Refused("Check the title and words.")
    return title, words


def _suggestions(meeting, actor, at):
    # A non-seated caller may prepare ordinary items, not read private Suggestions.
    if not _trustee(meeting, actor, at):
        return []
    organisation = meeting.board.parent_organism
    topics = meeting_page_records._topics(organisation, meeting, actor)
    return meeting_page_records._eligible(organisation, meeting, actor, at, topics)


def _fields(meeting, actor, at, title, words, kind, suggestion):
    title, words = _words(title, words)
    if kind not in ("DISCUSSION", "NOTE", "DECISION"):
        raise meetings.Refused("Choose the kind of business.")
    if kind == "DECISION":
        if suggestion not in {row["thread"] for row in _suggestions(meeting, actor, at)}:
            raise meetings.Refused("Choose an available Board Suggestion.")
    elif suggestion is not None:
        raise meetings.Refused("Only a decision holds a Suggestion.")
    return dict(title=title, words=words, kind=kind, suggestion=suggestion)


@transaction.atomic
def prepare(meeting, person, revision, action, *, item_id=None, title="", words="", kind="", suggestion=None):
    m, actor, agenda, at = _locked(meeting, person)
    _preparing(m, actor, at)
    _check(agenda, revision)
    if kind == "DECISION" and suggestion is not None and action in ("add", "edit") and _items(agenda).exclude(pk=item_id).filter(suggestion=suggestion).exists():
        raise meetings.Refused("That Suggestion is already on this list.")
    if action == "add":
        fields = _fields(m, actor, at, title, words, kind, suggestion)
        Item.objects.create(agenda=agenda, position=_next_position(agenda), changed_by=actor, **fields)
    else:
        item = _items(agenda).filter(pk=item_id, state="WAITING").exclude(kind="DECLARATIONS").first()
        if not item:
            raise meetings.Refused(CHANGED)
        if action == "edit":
            for name, value in _fields(m, actor, at, title, words, kind, suggestion).items():
                setattr(item, name, value)
        elif action == "remove":
            item.state = "REMOVED"
            item.source = None  # A carried item taken off the list is offered again.
            item.source_request = None
        elif action in ("up", "down"):
            rows = list(_items(agenda))
            i = next(i for i, row in enumerate(rows) if row.pk == item.pk)
            j = i + (-1 if action == "up" else 1)
            if j < 1 or j >= len(rows):
                raise meetings.Refused("Declarations stay first.")
            other = rows[j]
            item.position, other.position = other.position, item.position
            other.changed_by = actor
            other.save(update_fields=["position", "changed_by"])
        else:
            raise meetings.Refused(CHANGED)
        item.changed_by = actor
        item.save()
    _bump(agenda)


@transaction.atomic
def ask(meeting, person, key, title, words):
    m, actor, agenda, at = _locked(meeting, person)
    if not _trustee(m, actor, at) or meetings._phase(m, at) not in ("WAITING", "GATHERING"):
        raise meetings.Refused("Trustees can ask for business before the meeting opens.")
    title, words = _words(title, words)
    prior = Request.objects.filter(request_uuid=key).first()
    if prior:
        if (prior.agenda_id, prior.requester_id, prior.title, prior.words) != (agenda.pk, actor.pk, title, words):
            raise meetings.Refused(CHANGED)
        return
    Request.objects.create(agenda=agenda, requester=actor, request_uuid=key, title=title, words=words, asked_at=at)


@transaction.atomic
def answer(meeting, person, request_id, accepted, words):
    m, actor, agenda, at = _locked(meeting, person)
    _preparing(m, actor, at)
    row = agenda.requests.filter(pk=request_id, answered_at=None).first()
    if not row or len(words) > 2000:
        raise meetings.Refused(CHANGED)
    if accepted:
        row.item = Item.objects.create(agenda=agenda, position=_next_position(agenda), title=row.title,
                                      words=row.words, kind="DISCUSSION", changed_by=actor)
        _bump(agenda)
    row.accepted, row.answer, row.answered_at, row.answered_by = accepted, words.strip(), at, actor
    row.save()


@transaction.atomic
def acknowledge(meeting, person, request_id):
    m, actor, agenda, at = _locked(meeting, person)
    if not agenda.requests.filter(pk=request_id, requester=actor, answered_at__isnull=False, seen_at=None).update(seen_at=at):
        raise meetings.Refused(CHANGED)


def _carried(agenda):
    m = agenda.meeting
    return Item.objects.filter(agenda__meeting__board_id=m.board_id, agenda__meeting__starts_at__lt=m.starts_at,
                               state="CARRIED", next_item__isnull=True).filter(
                                   Q(agenda__meeting__boardmeetingclose__isnull=False) |
                                   Q(agenda__meeting__starts_at__lte=database_now()-timedelta(hours=12))).select_related("agenda__meeting").order_by("agenda__meeting__starts_at", "position", "pk")


@transaction.atomic
def import_item(meeting, person, revision, source):
    m, actor, agenda, at = _locked(meeting, person)
    _preparing(m, actor, at)
    if not _trustee(m, actor, at):
        # What earlier meetings carried over is the Board's record, which only a trustee reads.
        raise meetings.Refused("Only a trustee can bring an item from an earlier meeting.")
    _check(agenda, revision)
    old = _carried(agenda).filter(pk=source).first()
    if not old:
        raise meetings.Refused(CHANGED)
    withdrawn = _withdrawn(old)
    suggestion = None if withdrawn else old.suggestion
    if suggestion and _items(agenda).filter(suggestion=suggestion).exists():
        raise meetings.Refused("That Suggestion is already on this list.")
    Item.objects.create(agenda=agenda, position=_next_position(agenda), title=old.title, words=old.words,
                        kind="DISCUSSION" if withdrawn else old.kind, suggestion=suggestion, source=old, changed_by=actor)
    _bump(agenda)


def _unanswered(agenda, at):
    m = agenda.meeting
    return Request.objects.filter(agenda__meeting__board_id=m.board_id,
                                  agenda__meeting__starts_at__lt=m.starts_at,
                                  agenda__meeting__starts_at__lte=at,
                                  answered_at__isnull=True, next_item__isnull=True
                                  ).filter(Q(agenda__meeting__boardmeetingclose__isnull=True) |
                                           Q(agenda__meeting__boardmeetingclose__closed_at__gte=F("agenda__meeting__starts_at"))
                                  ).select_related("agenda__meeting").order_by("agenda__meeting__starts_at", "pk")


@transaction.atomic
def import_request(meeting, person, revision, source):
    m, actor, agenda, at = _locked(meeting, person)
    _preparing(m, actor, at)
    if not _trustee(m, actor, at):
        raise meetings.Refused("Only a trustee can bring a request from an earlier meeting.")
    _check(agenda, revision)
    old = _unanswered(agenda, at).filter(pk=source).first()
    if not old:
        raise meetings.Refused(CHANGED)
    Item.objects.create(agenda=agenda, position=_next_position(agenda), title=old.title,
                        words=old.words, kind="DISCUSSION", source_request=old, changed_by=actor)
    _bump(agenda)


def _lead(m, actor, at):
    if not _trustee(m, actor, at):
        raise meetings.Refused("Only the meeting leader can serve business.")
    view = meetings.snapshot(m, actor)
    if view["phase"] != "OPEN" or (view["leader"] or {}).get("person") != actor.pk or actor.pk not in view["present"]:
        raise meetings.Refused("Only the meeting leader can serve business.")
    return view


def _current(agenda):
    return agenda.items.filter(state="TABLE").first()


def _returned(item):
    return bool(item.motion_id and meetings._one("EXISTS(SELECT FROM public.meeting_returns WHERE motion_id=%s)", item.motion_id))


def _withdrawn(item):
    return bool(item.motion_id and meetings._one("""EXISTS(
        SELECT FROM public.core_cqact a JOIN public.core_meetingmotion x ON x.id=%s
        WHERE a.thread_uuid=x.thread_uuid AND a.operation='WITHDRAW'
          AND a.facts->>'motion'=x.request_uuid::text AND a.facts->>'reason'='LEADER')""", item.motion_id))


def _live_motion(m):
    return meetings._one("""EXISTS(SELECT FROM public.meeting_current x LEFT JOIN public.cq_phases h USING(thread_uuid)
        WHERE x.meeting_id=%s AND (h.phase IS NULL OR h.phase NOT IN ('RESULT','CLOSED','WITHDRAWN')))""", m.pk)


@transaction.atomic
def serve(meeting, person, revision, action, item_id, account=""):
    m, actor, agenda, at = _locked(meeting, person)
    _lead(m, actor, at)
    _check(agenda, revision)
    current = _current(agenda)
    declarations = agenda.items.get(kind="DECLARATIONS")
    item = agenda.items.filter(pk=item_id).first()
    if not item or len(account) > 2000:
        raise meetings.Refused(CHANGED)
    if declarations.state != "DONE" and item.pk != declarations.pk:
        raise meetings.Refused("Deal with declarations of interest first.")
    if action == "serve":
        if current or item.state != "WAITING" or _live_motion(m):
            raise meetings.Refused(CHANGED)
        item.state = "TABLE"
    elif action in ("finish", "carry"):
        if not current or current.pk != item.pk or _live_motion(m):
            raise meetings.Refused("Finish the item on the table first.")
        if action == "carry" and (item.kind == "DECLARATIONS" or (item.motion_id and not (_returned(item) or _withdrawn(item)))):
            raise meetings.Refused("This item cannot be left for the next meeting.")
        if action == "finish" and item.kind == "DECISION" and not item.motion_id:
            raise meetings.Refused("Take the Suggestion to the existing vote first, or leave it for the next meeting.")
        item.state = "DONE" if action == "finish" else "CARRIED"
        item.account = account.strip()
    else:
        raise meetings.Refused(CHANGED)
    item.changed_by = actor
    item.save()
    _bump(agenda)


def take_motion(meeting, person, thread, version, key):
    with meeting_vote.taking():
        return _take_motion(meeting, meeting_vote.admit(meeting, person, key), thread, version, key)


def _take_motion(meeting, actor, thread, version, key):
    m, actor, agenda, at = _locked(meeting, actor)
    _lead(m, actor, at)
    item = _current(agenda)
    if item is None:
        if agenda.items.filter(kind="DECLARATIONS", state="DONE").exists() and not _live_motion(m):
            if _items(agenda).filter(suggestion=thread).exists():
                raise meetings.Refused("Choose the prepared decision first.")
            candidate = next((c for c in _suggestions(m, actor, at) if c["thread"] == thread and c["version"] == version), None)
            if candidate:
                item = Item.objects.create(agenda=agenda, position=_next_position(agenda), title=candidate["title"],
                                           kind="DECISION", suggestion=thread, state="TABLE", changed_by=actor)
    if item and item.motion_id and item.motion.request_uuid == key and item.motion.thread_uuid == thread and item.motion.version_uuid == version and item.motion.leader_id == actor.pk:
        return meeting_vote.bind(m, actor, thread, version, key)
    if not item or item.kind != "DECISION" or item.suggestion != thread or item.motion_id:
        raise meetings.Refused("Choose the decision on the table first.")
    motion = meeting_vote.bind(m, actor, thread, version, key)
    item.motion = motion
    item.changed_by = actor
    item.save(update_fields=["motion", "changed_by"])
    _bump(agenda)
    return motion


def read(meeting, person, at, phase, *, leader=False):
    agenda = Agenda.objects.filter(meeting=meeting).first()
    if not agenda:
        return None
    trustee = _trustee(meeting, person, database_now())
    preparing = phase in ("WAITING", "GATHERING")
    preparer = preparing and may_prepare(meeting, person, at)
    if not trustee and not preparer:
        raise meetings.Refused("Only the Board may read this business.")
    rows = list(_items(agenda).select_related("source"))
    requests = list(agenda.requests.order_by("pk") if preparer else agenda.requests.filter(requester=person).order_by("pk"))
    requests.sort(key=lambda row: row.answered_at is not None)
    choices = _suggestions(meeting, person, at) if preparer else []
    current = next((item for item in rows if item.state == "TABLE"), None)
    waiting = [item for item in rows if item.state == "WAITING"]
    for item in rows:
        item.withdrawn = _withdrawn(item)
        item.needs_new_suggestion = bool(trustee and item.kind == "DISCUSSION" and item.source_id
                                         and _withdrawn(item.source))
    current_can_carry = bool(current and current.kind != "DECLARATIONS" and (not current.motion_id or current.withdrawn or _returned(current)))
    if waiting and waiting[0].kind == "DECLARATIONS":
        offered = waiting[:1]
    else:
        offered = waiting
    for item in rows:
        if item.suggestion and trustee:
            item.topic_url = reverse("discussion_topic", args=[meeting.board.parent_organism.organism_id,
                                    meeting.board.circle_uuid, item.suggestion])
        elif item.suggestion:
            # Somebody without a seat may put the list in order, and may not read what the Board will decide.
            item.title, item.words = "A decision for the Board", ""
    carried = list(_carried(agenda)) if preparer and trustee else []
    for item in carried:
        item.withdrawn = _withdrawn(item)
    return dict(agenda=agenda, items=rows, current=current, waiting=waiting, offered=offered, requests=requests,
                choices=choices, preparing=preparing, preparer=preparer, may_ask=preparing and trustee and not preparer,
                done=[i for i in rows if i.state == "DONE" and not i.withdrawn],
                withdrawn_items=[i for i in rows if i.state == "DONE" and i.withdrawn], carried_items=[i for i in rows if i.state == "CARRIED"],
                leader=leader and phase == "OPEN", current_can_carry=current_can_carry, carried=carried,
                unanswered=list(_unanswered(agenda, at)) if preparer and trustee else [],
                live_motion=_live_motion(meeting) if phase == "OPEN" else False)


def home_rows(person, at):
    if not getattr(settings, "INTEVIA_BOARD_MEETINGS", False):
        return []
    rows = []
    # Unanswered work belongs to the current preparers; answered work belongs only to its requester.
    mine = models.OrganismMembership.objects.filter(identity=person).values("living_organism_id")
    pending = Request.objects.filter(answered_at=None, agenda__meeting__board__parent_organism_id__in=mine,
                                     agenda__meeting__starts_at__gt=at)
    own = Request.objects.filter(requester=person, answered_at__isnull=False, seen_at=None)
    from core.demonstration import private_ids
    for row in (pending | own).exclude(agenda__meeting__board__parent_organism_id__in=private_ids()).select_related("agenda__meeting__board__parent_organism", "agenda__meeting__boardmeetingclose"):
        meeting = row.agenda.meeting
        if row.answered_at:
            if not _trustee(meeting, person, at):
                continue
            closure = getattr(meeting, "boardmeetingclose", None)
            cancelled = closure and closure.closed_at < meeting.starts_at
            if cancelled and not row.answer.strip():
                continue
            title = ("Your request was answered before the meeting was cancelled" if cancelled
                     else "Your request for an item of business was answered")
            stamp = row.answered_at
        else:
            if meetings._phase(meeting, at) not in ("WAITING", "GATHERING") or not may_prepare(meeting, person, at):
                continue
            title = "A trustee has asked for an item of business"
            stamp = row.asked_at
        rows.append(dict(title=title, line=row.title, at=stamp,
                         organisation=organisation_labels(owner_ids=[meeting.board.parent_organism_id], cut=at)[meeting.board.parent_organism_id][0],
                         url=reverse("board_meeting_agenda", args=[meeting.board.parent_organism.organism_id,
                                     meeting.meeting_uuid]) + "#request-" + str(row.pk)))
    return rows

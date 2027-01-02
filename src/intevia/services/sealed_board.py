from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID, uuid4

from django.conf import settings
from django.contrib.auth.models import User
from django.db import Error, connection, transaction

from core import board_meetings, models
from src.intevia.services.organism_command_support import _lock_actor, _lock_registered_organism


WARNING = 1
NOTICE = ("Every current trustee of this Board can read the whole history, even if it is about them. "
          "Future trustees can read it too. People who run INTEVIA’s servers or manage its backups "
          "could read the words. Members can see the seal and votes. Only a court order can unseal it.")


class Unavailable(Exception):
    pass


@dataclass(frozen=True)
class Proposal:
    organisation: UUID
    board: UUID
    meeting: UUID | None
    kind: str
    number: int
    warning: int
    actor: int
    capacity: str
    office: UUID | None
    nomination: int | None


@dataclass(frozen=True)
class Receipt:
    seal: UUID
    proposal: Proposal
    sealed_at: datetime


def _require(ok):
    if not ok:
        raise Unavailable()


def _one(sql, *args):
    with connection.cursor() as cursor:
        cursor.execute(sql, args)
        return cursor.fetchone()


def _check(ids):
    _require(getattr(settings, 'INTEVIA_SEALED_BOARD', False) is True)
    _require(_one('SELECT public.sealed_reader(%s,%s,%s,public.intevia_clock_instant())', *ids)[0])


@contextmanager
def _access(credential, organisation, board, *, commit=False):
    _require(getattr(settings, 'INTEVIA_SEALED_BOARD', False) is True)
    _require(isinstance(credential, User) and credential.pk and credential.is_active
             and credential._state.db == 'default' and type(organisation) is UUID and type(board) is UUID)
    try:
        with transaction.atomic(durable=commit):
            actor = _lock_actor(database_alias='default', credential=credential, unavailable=Unavailable)
            _lock_registered_organism('default', organisation)
            circle = models.Circle.objects.get(circle_uuid=board, parent_organism__organism_id=organisation,
                                               kind='GOVERNANCE')
            ids = (circle.parent_organism_id, circle.pk, actor.pk)
            _check(ids)
            _one("SELECT set_config('intevia.sealed_board',pg_current_xact_id()::text||':'||%s::text||':'||%s::text,true)",
                 circle.pk, actor.pk)
            yield ids
            _check(ids)
            _one("SELECT set_config('intevia.sealed_board','',true)")
    except (Error, models.Circle.DoesNotExist, models.BoardMeeting.DoesNotExist, board_meetings.Refused):
        raise Unavailable() from None


def may_read(credential, organisation, board):
    try:
        with _access(credential, organisation, board):
            return True
    except Unavailable:
        return False


def _proposal(ids, organisation, board, kind, meeting):
    _require(kind in ('DISCUSSION', 'DOCUMENT'))
    mid = None
    if meeting is not None:
        _require(type(meeting) is UUID)
        row = models.BoardMeeting.objects.get(meeting_uuid=meeting, board_id=ids[1])
        mid = board_meetings._locked(row).pk
    capacity, office, choice, number = _one("""
        SELECT lead->>'capacity',(lead->>'office')::uuid,(lead->>'choice')::bigint,
               (SELECT coalesce(max(number),0)+1 FROM public.core_boardseal WHERE board_id=%s AND kind=%s)
          FROM public.sealing_office(%s,%s,%s,%s,public.intevia_clock_instant()) lead
    """, ids[1], kind, *ids, mid)
    _require(capacity)
    return Proposal(organisation, board, meeting, kind, number, WARNING, ids[2], capacity, office, choice), mid


def preview(credential, organisation, board, kind, *, meeting=None):
    with _access(credential, organisation, board) as ids:
        return _proposal(ids, organisation, board, kind, meeting)[0]


def seal(credential, proposal, request, *, accepted):
    _require(accepted is True and type(request) is UUID and type(proposal) is Proposal)
    p = proposal
    with _access(credential, p.organisation, p.board, commit=True) as ids:
        current, mid = _proposal(ids, p.organisation, p.board, p.kind, p.meeting)
        row = _one("""SELECT seal_uuid,sealed_at,organism_id,board_id,actor_id,kind,number,meeting_id,
                             capacity,office,nomination_id,warning FROM public.core_boardseal WHERE request_uuid=%s""",
                   request)
        if row:
            _require(row[2:] == (*ids, p.kind, p.number, mid, p.capacity, p.office, p.nomination, p.warning)
                     and p.actor == ids[2] and p.warning == WARNING)
            return Receipt(row[0], p, row[1])
        _require(p == current)
        key, at, capacity, office, choice = _one("""
            INSERT INTO public.core_boardseal(seal_uuid,request_uuid,organism_id,board_id,actor_id,
                                              kind,number,meeting_id,warning)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)
            RETURNING seal_uuid,sealed_at,capacity,office,nomination_id
        """, uuid4(), request, *ids, p.kind, p.number, mid, WARNING)
        _require((capacity, office, choice) == (p.capacity, p.office, p.nomination))
        return Receipt(key, p, at)

from dataclasses import asdict
from uuid import UUID, uuid4

from django.conf import settings
from django.core import signing
from django.db import Error, connection, transaction
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.http import require_http_methods, require_safe

from core import models
from core.cache import personal_response
from src.intevia.services import member_navigation as nav, person_names, sealed_board as seals

OFFICES = {'CHAIR': 'Chair', 'VICE_CHAIR': 'Vice-Chair', 'TREASURER': 'Treasurer',
           'SECRETARY': 'Secretary', 'CHOSEN': 'chosen meeting chair'}
SALT = 'board.seal.confirm'


def enabled():
    return getattr(settings, 'INTEVIA_SEALED_BOARD', False) is True


def _member(request, org):
    if not enabled():
        raise Http404
    try:
        with transaction.atomic():
            actor, owner, cut, state = nav._admitted_scope(request.user, org)
            board = models.Circle.objects.get(parent_organism_id=owner, kind='GOVERNANCE')
            return dict(organisation=nav._organisation_name(org, owner, cut), library_org=org,
                        board=board, person=actor.pk, back=reverse('circle_page', args=[org, board.circle_uuid]))
    except (nav.NavigationUnavailable, models.Circle.DoesNotExist, models.Circle.MultipleObjectsReturned, Error):
        raise Http404 from None


def _records(board, key=None):
    # This projection never touches the table of private versions.
    with connection.cursor() as c:
        c.execute("""SELECT seal_uuid, kind, number, actor_id, capacity, sealed_at
                     FROM public.core_boardseal WHERE board_id=%s AND organism_id=%s
                     AND (%s::uuid IS NULL OR seal_uuid=%s) ORDER BY sealed_at DESC, seal_uuid DESC""",
                  (board.pk, board.parent_organism_id, key, key))
        rows = c.fetchall()
    names = person_names.board_names([row[3] for row in rows], organisation=board.parent_organism_id)
    return [dict(key=k, kind=kind.lower(), number=n, sealer=names[actor], actor=actor,
                 office=OFFICES[office], at=at) for k, kind, n, actor, office, at in rows]


def _record(context, key):
    rows = _records(context['board'], key)
    if not rows:
        raise Http404
    return rows[0]


def _decision(request, org, circle, key):
    from core.ui import count_ring, result_ring, vote_status_line
    from src.intevia.services import cq_reads, discussion, sealed_motion
    motion = sealed_motion.find(seal=key)
    if not motion:
        return None
    answer = dict(question=motion.question)
    scope = dict(credential=request.user, organism_uuid=org, circle_uuid=circle, thread_uuid=motion.thread)
    try:
        state = cq_reads.vote_status(**scope)
        if state.get('result_uuid'):
            record = cq_reads.result_post(**scope, result_uuid=state['result_uuid'], governance_only=True, tally=True)
            answer.update(result=record['markdown'], at=record['recorded_at'])
            if record.get('tally'):
                answer['ring'] = result_ring(record['tally'], 'trustees who could vote')
        else:
            answer.update(open=state['phase'] == 'VOTING', deadline=state['deadline'],
                          status=vote_status_line(state['participated'], state['eligible']),
                          ring=count_ring(state['participated'], state['eligible'], 'trustees who can vote'))
    except discussion.DiscussionUnavailable:
        # The result reader also refuses before there is a ballot or a recorded closure.
        answer['unavailable'] = True
    return answer


@personal_response
@require_safe
def records(request, org, key=None, meeting=None):
    context = _member(request, org)
    board = context['board']
    if key:
        context['record'] = _record(context, key)
        context['can_open'] = seals.may_read(request.user, org, board.circle_uuid)
        context['decision'] = _decision(request, org, board.circle_uuid, key)
        return render(request, 'core/sealed_record.html', context)
    if meeting:
        if getattr(settings, "INTEVIA_BOARD_MEETINGS", False) is not True:
            raise Http404
        context["meeting"] = meeting
        if not seals.may_read(request.user, org, board.circle_uuid) or not models.BoardMeeting.objects.filter(
                board=board, meeting_uuid=meeting).exists():
            raise Http404
        context['back'] = reverse('board_meeting', args=[org, meeting])
    try:
        seals.preview(request.user, org, board.circle_uuid, 'DISCUSSION', meeting=meeting)
    except seals.Unavailable:
        pass
    else:
        context['starts'] = [(kind, reverse('seal_in_meeting' if meeting else 'seal_new',
                              args=[org, meeting, kind] if meeting else [org, kind]))
                             for kind in ('discussion', 'document')]
    context['records'] = _records(board)
    return render(request, 'core/sealed_list.html', context)


@personal_response
@require_http_methods(['GET', 'POST'])
@csrf_protect
def confirm(request, org, kind, meeting=None):
    context = _member(request, org)
    if kind not in ('discussion', 'document'):
        raise Http404
    if meeting:
        if getattr(settings, "INTEVIA_BOARD_MEETINGS", False) is not True:
            raise Http404
        context["meeting"] = meeting
        context['back'] = reverse('board_meeting', args=[org, meeting])
    try:
        if request.method == 'POST':
            if request.POST.getlist('action') != ['seal']:
                return redirect(context['back'])
            data, nonce = signing.loads(request.POST.get('confirmation', ''), salt=SALT)
            for field in ('organisation', 'board', 'meeting', 'office'):
                if data[field]:
                    data[field] = UUID(data[field])
            p = seals.Proposal(**data)
            if (p.organisation, p.board, p.meeting, p.kind) != (
                    org, context['board'].circle_uuid, meeting, kind.upper()):
                raise Http404
            receipt = seals.seal(request.user, p, UUID(nonce), accepted=True)
            return redirect('sealed_record', org, receipt.seal)
        p = seals.preview(request.user, org, context['board'].circle_uuid, kind.upper(), meeting=meeting)
    except (signing.BadSignature, seals.Unavailable):
        raise Http404 from None
    data = {k: str(v) if isinstance(v, UUID) else v for k, v in asdict(p).items()}
    context.update(kind=kind, number=p.number, office=OFFICES[p.capacity],
                   confirmation=signing.dumps([data, str(uuid4())], salt=SALT))
    return render(request, 'core/sealed_confirm.html', context)

from uuid import UUID, uuid4

from django.core import signing
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.debug import sensitive_post_parameters, sensitive_variables
from django.views.decorators.http import require_http_methods

from core import sealed_editors, sealed_pages
from core.cache import personal_response
from src.intevia.services import discussion, person_names, sealed_board as seals, sealed_motion as motions


def slot(thread):
    return 'board-open-' + str(thread)


@sensitive_post_parameters()
@personal_response
@require_http_methods(['GET', 'POST'])
@csrf_protect
@sensitive_variables()
def page(request, org, key):
    context = sealed_pages._member(request, org)
    board = context['board'].circle_uuid
    record = sealed_pages._record(context, key)
    binding = sealed_editors._binding(context, key)
    try:
        if request.method == 'POST' and 'freeze' in request.POST:
            who, nonce, digest = signing.loads(request.POST['freeze'], salt='sealed.freeze')
            seals._require(who == binding)
            motions.refer(request.user, org, board, key, UUID(nonce), digest)
            return redirect('sealed_referral', org, key)
        with seals._access(request.user, org, board) as ids:
            motion = motions.find(seal=key)
            seals._require(motion or motions.authority(ids))
            entries, _, digest = motions.cut(ids, key, motion)
            names = person_names.board_names([v.actor for v in entries], organisation=ids[0])
            rows = [dict(author=names[v.actor], entry=v) for v in entries]
            context.update(rows=rows, record=record, kind=record['kind'], motion=motion,
                           reader=signing.dumps(binding, salt='seal.reader'))
            if motion:
                topic = reverse('discussion_topic', args=[org, board, motion.thread])
                ballot = motions.ballot_for(motion)
                data = motions.binding(ids, motion, ballot)
                if request.method == 'POST':
                    receipt = request.POST.get('opening', '')
                    seals._require(ballot and signing.loads(receipt, salt='sealed.open') == data)
                    request.session[slot(motion.thread)] = receipt
                    return redirect(topic + "?ballot=answer#ballot-form")
                context.update(topic=topic, opening=signing.dumps(data, salt='sealed.open') if ballot else '')
            else:
                seals._require(request.method == 'GET')
                context['freeze'] = signing.dumps([binding, str(uuid4()), digest.hex()], salt='sealed.freeze')
            response = render(request, 'core/sealed_referral.html', context)
            response['Referrer-Policy'] = 'same-origin'
            response['X-Robots-Tag'] = 'noindex, noarchive, nosnippet'
            return response
    except (seals.Unavailable, signing.BadSignature, discussion.DiscussionRefused, discussion.DiscussionUnavailable):
        if request.method == 'POST':
            return redirect('sealed_referral', org, key)
        raise Http404 from None


@sensitive_post_parameters()
@personal_response
@require_http_methods(['GET', 'POST'])
@csrf_protect
@sensitive_variables()
def notes(request, org, key):
    from src.intevia.services import sealed_notes
    context = sealed_pages._member(request, org)
    board = context['board'].circle_uuid
    record = sealed_pages._record(context, key)
    binding = sealed_editors._binding(context, key)
    motion = motions.find(seal=key)
    if not motion:
        raise Http404
    try:
        if request.method == 'POST':
            who, nonce = signing.loads(request.POST.get('note', ''), salt='sealed.note')
            seals._require(who == binding)
            sealed_notes.append(request.user, org, board, key, UUID(nonce),
                                request.POST.get('purpose'), request.POST.get('words', ''))
            return redirect('sealed_notes', org, key)
        with seals._access(request.user, org, board) as ids:
            rows = sealed_notes.notes(ids, key)
            names = person_names.board_names([r['actor'] for r in rows], organisation=ids[0])
            for row in rows:
                row['author'] = names[row['actor']]
            context.update(record=record, rows=rows, reader=signing.dumps(binding, salt='seal.reader'),
                           kind=record['kind'], purposes=sealed_notes.TYPES.items(), thread=motion.thread,
                           topic=reverse('discussion_topic', args=[org, board, motion.thread]),
                           note=signing.dumps([binding, str(uuid4())], salt='sealed.note'))
            response = render(request, 'core/sealed_notes.html', context)
            response['Referrer-Policy'] = 'same-origin'
            response['X-Robots-Tag'] = 'noindex, noarchive, nosnippet'
            return response
    except (seals.Unavailable, signing.BadSignature):
        raise Http404 from None


def check_opening(request, org, circle, thread, ballot, *, answering=False):
    if not sealed_pages.enabled():
        return
    motion = motions.find(thread=thread)
    if motion:
        try:
            with seals._access(request.user, org, circle) as ids:
                check = motions.permit if answering else motions.verify_opening
                check(ids, motion, ballot, request.session.get(slot(thread)))
        except seals.Unavailable:
            raise discussion.DiscussionUnavailable() from None

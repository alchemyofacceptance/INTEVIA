"""Member and Circle Suggestion pages, using the existing typed decision commands."""
from uuid import UUID, uuid4, uuid5

from django.contrib.auth.decorators import login_required
from django.core import signing
from django.db import transaction
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.http import require_http_methods

from core import objective_pages as read
from core.cache import personal_response
from core.ui import ballot_choice_labels
from src.intevia.services import cq, cq_reads, discussion as disc, discussion_posts as posts, library_laws
from src.intevia.services.clock import database_now


def may_propose(request, data, place):
    row, = disc._rows("""
        SELECT public.disc_member_state(o.id,%s,%s)='ACTIVE' AND
        public.disc_audience(o.id,c.id,%s,'MEMBERS',%s) AS admitted,
        b.board_uuid FROM public.core_livingorganism o
        LEFT JOIN public.core_circle c ON c.parent_organism_id=o.id AND c.circle_uuid=%s
        LEFT JOIN public.core_discboard b ON b.organism_id=o.id AND b.circle_id IS NOT DISTINCT FROM c.id
        WHERE o.id=%s
    """, [request.intevia_identity.pk, data['evaluated_at']]*2 + [place or None, data['owner'].pk])
    if not row['admitted'] or not row['board_uuid']:
        return row['admitted']
    try:
        return bool(category(dict(credential=request.user, organism_uuid=data['library_org'],
                                  circle_uuid=UUID(place) if place else None)))
    except disc.DiscussionUnavailable:
        return False


def category(scope):
    return next((c['category_uuid'] for c in disc.board_categories(**scope)['categories']
                 if c['functional_code'] == 'DISCUSSION' and c['can_start_topic']), None)


def address(org, circle, thread):
    if circle:
        return reverse('circle_objective_vote', args=[org, circle, thread])
    return reverse('objective_vote', args=[org, thread])


def propose(request, ctx, args, act):
    org, circle, key = args['organism_uuid'], args['circle_uuid'], args['request_uuid']
    spec = dict(organism=str(org), gi=str(args['gi_uuid']), circle=str(circle) if circle else None,
                operation=ctx['op'].upper(), title=args.get('title'),
                predecessor=str(args['predecessor']) if 'predecessor' in args else None,
                citations=[dict(binding=str(r['binding']), version=r['version']) for r in args.get('citations', [])])
    attachment = dict(kind='GI', spec=spec, text=args.get('content') or act['content'])
    fields = [ctx['stamp'], attachment]
    if 'preview' not in request.POST:
        ctx.update(preview=signing.dumps(fields, salt='proposal'), text=attachment['text'],
                   title=spec['title'] or act['title'])
        return render(request, 'core/objective_preview.html', ctx)
    try:
        if signing.loads(request.POST['preview'], salt='proposal') != fields:
            return read.missing(request)
    except signing.BadSignature:
        return read.missing(request)
    scope = dict(credential=request.user, organism_uuid=org, circle_uuid=circle)
    thread = uuid5(key, 'thread')
    try:
        with transaction.atomic():
            disc.ensure_board(**scope, request_uuid=uuid5(key, 'board'))
            selected = category(scope)
            if not selected:
                raise disc.DiscussionUnavailable()
            title = dict(create='Make', revise='Revise', retire='Retire')[ctx['op']] + ' · ' + (
                spec['title'] or act['title'])
            opened = posts.start_topic(**scope, category_uuid=selected, thread_uuid=thread,
                request_uuid=uuid5(key, 'start'), post_uuid=uuid5(key, 'post'), topic_type='SUGGESTION',
                title=title[:90], markdown=attachment['text'])
            cq.put_forward(**scope, thread_uuid=thread, request_uuid=key,
                           version_uuid=opened['version'], attachment=attachment)
    except (disc.DiscussionRefused, disc.DiscussionUnavailable):
        ctx['error'] = 'The Suggestion was not put forward. Check the wording, laws and who may propose here.'
        return render(request, 'core/objective_edit.html', ctx)
    return redirect(address(org, circle, thread))


def entries(person, org=None, live=False):
    rows = disc._rows("""
        SELECT lo.organism_id AS org,c.circle_uuid AS circle,h.thread_uuid AS thread,
               h.phase,a.effective_at AS at,i.request#>>'{attachment,spec,title}' AS title,
               f.author_id, h.deadline, a.facts->>'ballot' AS ballot, f.version_uuid AS version
        FROM public.cq_round_acts i JOIN public.cq_round_phases h USING(board_uuid,thread_uuid)
        JOIN public.core_cqact a ON a.act_uuid=h.act_uuid
        JOIN public.core_discboard b ON b.board_uuid=i.board_uuid
        JOIN public.core_livingorganism lo ON lo.id=b.organism_id
        LEFT JOIN public.core_circle c ON c.id=b.circle_id
        JOIN public.discp_posts f ON f.thread_uuid=h.thread_uuid AND f.post_number=1
        WHERE i.operation='INITIATE' AND i.request#>>'{attachment,kind}'='GI'
          AND (%s::uuid IS NULL OR lo.organism_id=%s)
          AND (NOT %s OR h.phase IN ('PREPARATION','CLARITY','VOTING'))
        ORDER BY a.effective_at DESC,h.thread_uuid
    """, [org, org, live])
    for r in rows:
        if not org and not read.enabled(r['org']):
            continue
        access = disc._rows(*cq_reads.result_scope_query(person, r['org'], r['circle'], r['thread']))
        if access and access[0]['thread_audience']:
            r.update(board=access[0], url=address(r['org'], r['circle'], r['thread']),
                     title=r['title'] or 'Retire a Guiding Intention')
            yield r


def waiting(person, at):
    rows = []
    for r in entries(person, live=True):
        if r['deadline'] and r['deadline'] <= at:
            continue
        board, thread = r['board'], r['thread']
        if r['phase'] == 'VOTING':
            if not r['ballot']:
                continue
            ballot = cq._open_ballot(board, thread, person, dict(read_at=at, ballot_uuid=UUID(r['ballot']),
                                     clarity_reader=True, ballot_deadline=r['deadline']))
            if not ballot or not ballot.get('may_answer') or ballot.get('own_answer'):
                continue
            line = 'Vote on this Guiding Intention.'
        elif r['phase'] == 'PREPARATION':
            if not cq._vote_command_allowed(board, thread, person, 'PREPARED', {}, at):
                continue
            line = 'Check whether this Suggestion is ready.'
        else:
            if r['author_id'] == person.pk or not cq._vote_command_allowed(
                    board, thread, person, 'CONFIRM', {'version': str(r['version'])}, at):
                continue
            line = 'Say whether this Suggestion is clear.'
        rows.append(dict(kind='objective-vote', at=r['at'], title=r['title'], line=line,
                         organisation='Our objectives', url=r['url']))
    return rows


def options(board, thread, person, state, at, author):
    phase = state['phase']
    if phase == 'PREPARATION':
        return {'prepare': cq._vote_command_allowed(board, thread, person, 'PREPARED', {}, at)}
    if phase == 'CLARITY':
        return cq._clarity_responses(board, thread, person, dict(state, read_at=at, is_author=author,
                                      clarity_window=True))
    return {}


def respond(scope, form, ctx):
    action = form.get('action')
    key = uuid4()
    args = dict(scope, request_uuid=key)
    if action == 'reply' and form.get('reply', '').strip():
        posts.reply(**args, category_uuid=ctx['topic']['category_uuid'], post_uuid=uuid4(), markdown=form['reply'])
    elif action == 'prepare' and ctx.get('prepare'):
        cq.mark_prepared(**args)
    elif action in ('confirm', 'question') and ctx.get(action + '_version'):
        method = cq.confirm_clarity if action == 'confirm' else cq.raise_clarity_question
        method(**args, version_uuid=ctx[action + '_version'])
    elif action in ctx.get('clarity_actions', []):
        if action == 'CONFLICT':
            cq.declare_conflict(**args, basis=form.get('basis', ''))
        else:
            {'EXTEND': cq.extend_clarity, 'PROCEED': cq.finish_clarity,
             'CLOSE': cq.close_without_vote, 'WITHDRAW': cq.withdraw}[action](**args)
    elif action == 'answer' and form.get('choice') in ctx.get('choices', {}):
        cq.answer(**args, ballot_uuid=ctx['ballot']['ballot_uuid'], choice=form['choice'])
    else:
        raise disc.DiscussionUnavailable()


@personal_response
@login_required
@require_http_methods(['GET', 'POST'])
@transaction.atomic
def vote(request, org, thread, circle=None):
    scope = dict(credential=request.user, organism_uuid=org, circle_uuid=circle, thread_uuid=thread)
    try:
        data = read.catalogue(request.user, org)
        person = request.intevia_identity
        board = cq_reads._scope(person, org, circle, thread)
        state = cq.phase(**scope)
        attachment = state.get('attachment') or {}
        if attachment.get('kind') != 'GI' or not board['thread_audience']:
            return read.missing(request)
        record = posts.read_thread(**scope)
        if not record['topic']['title']:
            return read.missing(request)
        spec = attachment['spec']
        item = next((i for i in data['objectives'] if str(i['gi']) == spec['gi']), None)
        predecessor = next((a for a in item['history'] if str(a['version_uuid']) == spec['predecessor']), None) if item else None
        at = database_now()
        ctx = dict(library_org=org, phase=state['phase'], state=state, wording=attachment['text'],
                   subject=spec['title'] or (predecessor or {}).get('title'),
                   operation={'CREATE': 'Make', 'REVISE': 'Revise', 'RETIRE': 'Retire'}[spec['operation']],
                   owner=data['choices'].get(str(circle), data['title']), item=item, previous=predecessor,
                   topic=record['topic'], notes=read.page([p for p in record['posts'][1:] if not p.get('hidden')
                       and not p.get('event_kind') and p.get('markdown')], request.GET, 'responses'))
        ctx.update(options(board, thread, person, state, at, record['posts'][0].get('author_id') == person.pk))
        if state['phase'] in ('VOTING', 'RESULT', 'CLOSED'):
            status = cq_reads.vote_status(**scope)
            if 'result' in status:
                result = status['result']
                effect = cq_reads.implementation_record(**scope, result_uuid=result['post_uuid'])['effect']
                applied = next((a for a in item['history'] if effect and a['act_uuid'] == effect.get('gi_act')), None) if item else None
                ctx.update(outcome=cq_reads.result_label(result['count']['kind'], result['count']) or 'Vote closed',
                           result=result, applied=applied)
            elif status['phase'] == 'VOTING':
                ballot = cq._open_ballot(board, thread, person, dict(read_at=at, ballot_uuid=status['ballot'],
                                         clarity_reader=True, ballot_deadline=status['deadline']))
                labels = ballot_choice_labels()
                if ballot:
                    ctx.update(ballot=ballot, own=labels.get(ballot.get('own_answer')),
                               choices={k: labels[k] for k in ballot['options']} if ballot.get('may_answer') else {})
        stamp = [str(thread), str(state['version']), state['phase'], str(ctx.get('ballot', {}).get('ballot_uuid'))]
        if request.method == 'POST':
            try:
                if signing.loads(request.POST.get('stamp', ''), salt='response') != stamp:
                    raise disc.DiscussionUnavailable()
                with transaction.atomic():
                    respond(scope, request.POST, ctx)
                return redirect(request.path)
            except (signing.BadSignature, disc.DiscussionUnavailable, disc.DiscussionRefused):
                ctx['error'] = 'This response was not recorded. Check the current stage and try again.'
        ctx['stamp'] = signing.dumps(stamp, salt='response')
        keys = {(c['binding'], c['version']) for c in spec['citations']}
        release = library_laws.our_laws(credential=request.user, organism_uuid=org)
        rows = [r for r in release['laws'] if (str(r['binding']), r['version']) in keys]
        ended = keys - {(str(r['binding']), r['version']) for r in rows}
        for binding, version in sorted(ended):
            # Never substitute the current version of a superseded law.
            coords = library_laws._version_coordinates(org, UUID(binding), release['known_at'], 'default')
            if coords:
                try:
                    law, _ = library_laws.our_law_version(credential=request.user, organism_uuid=org,
                                binding=UUID(binding), version_number=coords['version_number'])
                except library_laws.LawReadUnavailable:
                    continue
                if law['version'] == version:
                    rows.append(law)
        ctx.update(ended=bool(ended), laws=library_laws.law_display_rows(org, rows) if rows else [])
        return render(request, 'core/objective_vote.html', ctx)
    except (disc.DiscussionUnavailable, library_laws.LawReadUnavailable):
        return read.missing(request)

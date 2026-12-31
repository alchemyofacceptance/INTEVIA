"""Direct acts and the common editor. Never infer a replacement for a ticked law."""
from uuid import UUID, uuid4

from django.contrib.auth.decorators import login_required
from django.core import signing
from django.db import IntegrityError, transaction
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.http import require_http_methods

from core import law_find, objective_pages as read, objective_vote
from core.cache import personal_response
from src.intevia.services import discussion, guiding_intentions as gi, library_laws

FIRST = ('ARTICLE', 'BYLAW', 'MEMBERS_RESOLUTION')
MORE = ('POLICY', 'PROCEDURE', 'TERMS_OF_REFERENCE')
ACTIONS = {'create': 'Make', 'revise': 'Revise', 'retire': 'Retire'}


def route(request, data, place, op):
    owner = data['owner']
    if place and place not in data['choices']:
        return None
    at = data['evaluated_at']
    row, = discussion._rows("""
        SELECT public.cq_settings_at(%s,%s)->>'enabled' AS voting,
               public.gi_source(%s,(SELECT id FROM public.core_circle WHERE circle_uuid=%s),
                    %s,%s,%s,%s,%s) IS NOT NULL AS direct
    """, [owner.pk, at, owner.pk, place or None, request.intevia_identity.pk, op.upper(),
          'CIRCLE_COORDINATOR' if place else 'COORDINATOR_ROUTE', at, at])
    if row['voting'] == 'true':
        return 'vote' if objective_vote.may_propose(request, data, place) else None
    return 'direct' if row['direct'] else None


def offers(request, data, place, item=None):
    if place == 'all' or item and item['retired']:
        return []
    choices = []
    for op in (('revise', 'retire') if item else ('create',)):
        way = route(request, data, place, op)
        if way:
            org = data['library_org']
            url = (reverse('objective_change', args=[org, item['gi'], op]) if item
                   else reverse('objective_make', args=[org]) + '?place=' + place)
            choices.append(dict(url=url, words=('Propose to ' + ACTIONS[op].lower() if way == 'vote' else ACTIONS[op]) + (' a Guiding Intention' if not item else '')))
    return choices


def token(row):
    return f"{row['binding']}.{row['version']}"


def choose(request, org, place, act, ctx):
    sent = request.method == 'POST'
    post = request.POST
    release = library_laws.our_laws(credential=request.user, organism_uuid=org)
    live = {token(r): r for r in release['laws'] if r['class_name'] in FIRST + MORE and (
        r['scope_kind'] in ('PLATFORM', 'LIVING_ORGANISM') or
        r['scope_kind'] == 'CIRCLE' and str(r['scope_circle']) == place)}
    ticks = list(dict.fromkeys(post.getlist('law') if sent else [token(r) for r in act.get('citations', [])]))
    extra = 'extra' in post or post.get('do') == 'more'
    selected = [live[k] for k in ticks if k in live]
    marks = library_laws.law_display_rows(org, selected) if selected else []
    chosen = [dict(m, key=token(r)) for m, r in zip(marks, selected, strict=True)]
    missing = [k for k in ticks if k not in live]
    available = [r for r in live.values() if extra or r['class_name'] in FIRST]
    wanted = law_find.asked(post, 'law_') | dict(show='now', any=True)
    found = law_find.find(request.user, org, wanted, release=release | dict(laws=available), once=set())
    found['fields'] = [f for f in found['fields'] if f['name'] != 'show']
    keys = {r['binding']: token(r) for r in available}
    rows = [dict(r, key=keys[r['binding']]) for r in found['found'] or [] if keys[r['binding']] not in ticks]
    ranks = {r['binding']: (FIRST + MORE).index(r['class_name']) for r in available}
    rows.sort(key=lambda r: ranks[r['binding']])
    listing = read.page(rows, {'choices_page': post.get('turn', '1')}, 'choices')
    ctx.update(extra=extra, chosen=chosen, missing=missing, find=found, listing=listing,
               local=any(r['scope_kind'] != 'PLATFORM' for r in live.values()))
    if missing:
        ctx['error'] = 'A selected law is no longer available here. Untick it and choose a law in force.'
    elif not any(r['scope_kind'] != 'PLATFORM' for r in selected):
        return []
    return [dict(binding=r['binding'], version=r['version']) for r in selected]


@personal_response
@login_required
@require_http_methods(['GET', 'POST'])
def edit(request, org, key=None, op='create'):
    try:
        with transaction.atomic():
            return editor(request, org, key, op)
    except library_laws.LawReadUnavailable:
        return read.missing(request)
    except IntegrityError as exc:
        if getattr(getattr(exc.__cause__, 'diag', None), 'message_primary', '') not in gi.MESSAGES:
            raise
        with transaction.atomic():
            return editor(request, org, key, op, refused=True)


def editor(request, org, key, op, refused=False):
    data = read.catalogue(request.user, org)
    item = next((i for i in data['objectives'] if i['gi'] == key), None)
    if op not in ACTIONS or (key is not None and (not item or op == 'create')):
        return read.missing(request)
    place = item['place'] if item else request.GET.get('place', '')
    way = route(request, data, place, op)
    sent = request.method == 'POST'
    if (not way or item and item['retired']) and not sent:
        return read.missing(request)
    act = item['history'][-1] if item else {}
    previous = str(act.get('version_uuid', ''))
    scope = [request.user.pk, str(org), place, str(key), op]
    stamp = signing.dumps([scope, way, previous, str(key or uuid4()), str(uuid4())], salt='objectives')
    post = request.POST
    back = item['url'] if item else reverse('objectives', args=[org]) + '?place=' + place
    ctx = dict(voting=way == 'vote', library_org=org, item=item, back=back, label=data['choices'].get(place, data['title']),
               op=op, heading=ACTIONS[op] + (' a Guiding Intention' if not item else ' this Guiding Intention'),
               title=post.get('title', act.get('title', '')), text=post.get('text', act.get('content', '')),
               stamp=post.get('stamp', '') if sent else stamp)
    chosen = choose(request, org, place, act, ctx) if op != 'retire' else []
    if sent:
        try:
            expected, original, old, target, nonce = signing.loads(ctx['stamp'], salt='objectives')
        except signing.BadSignature:
            return read.missing(request)
        if expected != scope:
            return read.missing(request)
        if refused or not way or original != way or old != previous or item and item['retired']:
            ctx['error'] = 'The record or your authority has changed. Keep your words and reopen the current record.'
            ctx['blocked'] = True
        elif post.get('do') == 'save' and not ctx.get('error'):
            args = dict(credential=request.user, organism_uuid=org, gi_uuid=UUID(target),
                        request_uuid=UUID(nonce), circle_uuid=UUID(place) if place else None)
            if old:
                args['predecessor'] = UUID(old)
            if op != 'retire':
                args.update(title=ctx['title'], content=ctx['text'], citations=chosen)
            if op == 'retire' and not post.get('confirm'):
                ctx['error'] = 'Confirm that you want to retire this intention.'
            elif op != 'retire' and not chosen:
                ctx['error'] = 'Choose at least one law of our own.'
            elif op != 'retire' and not all(s.strip() and '\0' not in s for s in (ctx['title'], ctx['text'])):
                ctx['error'] = 'Write a title and what we want to achieve.'
            else:
                try:
                    if way == 'vote':
                        return objective_vote.propose(request, ctx, args, act)
                    {'create': gi.create_intention, 'revise': gi.revise_intention,
                     'retire': gi.retire_intention}[op](**args)
                except gi.GIRefused:
                    ctx['error'] = 'This could not be recorded. Check the current version, your office and the laws.'
                else:
                    return redirect('objective', org, target)
    return render(request, 'core/objective_edit.html', ctx)

from uuid import UUID, uuid4

from django.core import signing
from django.db import connection
from django.http import Http404, HttpResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.debug import sensitive_post_parameters, sensitive_variables
from django.views.decorators.http import require_http_methods, require_safe

from core import sealed_pages as pages
from core.cache import personal_response
from src.intevia.services import person_names, sealed_board as seals, sealed_versions as words


def _binding(context, key):
    return [str(context['library_org']), str(key), context['person']]


@personal_response
@require_safe
def check(request, org, key):
    context = pages._member(request, org)
    try:
        reader = signing.loads(request.headers.get('X-Board-Reader', ''), salt='seal.reader')
    except signing.BadSignature:
        raise Http404 from None
    if reader != _binding(context, key) or not seals.may_read(request.user, org, context['board'].circle_uuid):
        raise Http404
    return HttpResponse(status=204)


@sensitive_variables()
def _thread(context, history, version):
    record = context['record']
    actor = context['person']
    names = person_names.board_names([v.actor for v in history], organisation=context['board'].parent_organism_id)
    items = {}
    for entry in history:
        items.setdefault(entry.item, []).append(entry)
    posts = [dict(entry=chain[-1], author=names[chain[-1].actor], older=chain[:-1],
                  mine=actor == chain[-1].actor) for chain in items.values()]
    current = None
    if version:
        current = next((p['entry'] for p in posts if p['mine'] and p['entry'].version == version), None)
        if current is None:
            raise Http404
    reply = current.item != record['key'] if current else bool(posts)
    context.update(posts=[] if version else posts, current=current, reply=reply,
                   writing=bool(posts) or actor == record['actor'])
    return reply


@sensitive_variables()
def _editions(context, ids, history, version):
    record = context['record']
    context.update(document=True, edition=len(history) + 1)
    if not history:
        if version:
            raise Http404
        context.update(writing=record['actor'] == ids[2], capacity=record['office'])
        return
    lead = seals._one("""
        SELECT public.standing_seal_office(%s,%s,%s,public.intevia_clock_instant())->>'capacity'
    """, *ids)[0]
    if version:
        if not lead or version != history[-1].version:
            raise Http404
        context.update(current=history[-1], capacity=pages.OFFICES[lead], writing=True)
        return
    with connection.cursor() as cursor:
        cursor.execute("""
            SELECT version_uuid,writer_capacity FROM public.sealed_versions(%s,%s)
        """, [record['key'], ids[2]])
        capacities = dict(cursor.fetchall())
    names = person_names.board_names([v.actor for v in history], organisation=ids[0])
    editions = []
    for v in reversed(history):
        seals._require(v.version in capacities)
        # Before 0404 only the seated Chair could issue a later edition.
        office = pages.OFFICES.get(capacities[v.version]) or (record['office'] if v.ordinal == 1 else 'Chair')
        editions.append(dict(entry=v, author=names[v.actor], office=office))
    context.update(latest=editions[0], older=editions[1:], may_issue=bool(lead))


@sensitive_variables()
def _write(request, context, key, version):
    org = context['library_org']
    binding, target, reply, nonce = signing.loads(request.POST.get('edit', ''), salt='seal.write')
    if binding != _binding(context, key) or target != str(version):
        raise Http404
    words.save(request.user, org, context['board'].circle_uuid, key, UUID(nonce),
               title=request.POST.get('heading', ''), body=request.POST.get('words', ''),
               reply=reply, previous=version)
    return redirect('sealed_words', org, key)


@sensitive_post_parameters()
@personal_response
@require_http_methods(['GET', 'POST'])
@csrf_protect
@sensitive_variables()
def page(request, org, key, version=None):
    context = pages._member(request, org)
    record = pages._record(context, key)
    try:
        if request.method == 'POST':
            return _write(request, context, key, version)
        # Keep the seat check around rendering too. A seat can end while the page is drawn.
        with seals._access(request.user, org, context['board'].circle_uuid) as ids:
            history = words._history(ids, key, words._keys())
            context.update(record=record, kind=record['kind'])
            if record['kind'] == 'document':
                _editions(context, ids, history, version)
                reply = False
            else:
                reply = _thread(context, history, version)
            binding = _binding(context, key)
            context.update(reader=signing.dumps(binding, salt='seal.reader'),
                           edit=signing.dumps([binding, str(version), reply, str(uuid4())], salt='seal.write'),
                           back=reverse('sealed_words' if version else 'sealed_record', args=[org, key]))
            if history and not version:
                from src.intevia.services import sealed_motion as motions
                context["frozen"] = bool(motions.find(seal=key))
                context["can_refer"] = not context["frozen"] and bool(motions.authority(ids))
            result = render(request, 'core/sealed_editor.html', context)
            # A stricter policy makes a browser send the form from no origin at all, and Django refuses every save.
            result['Referrer-Policy'] = 'same-origin'
            result['X-Robots-Tag'] = 'noindex, noarchive, nosnippet'
            return result
    except (seals.Unavailable, signing.BadSignature):
        raise Http404 from None

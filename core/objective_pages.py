import logging
from uuid import UUID
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.http import require_safe

from core import models, paging
from core.cache import personal_response
from core.circle_settings import either
from src.intevia.services import circle_requests, discussion, guiding_intentions as gi, library_laws
from src.intevia.services._record_names import circle_labels, organisation_labels

log = logging.getLogger(__name__)


def enabled(org):
    # Every organisation that has been born, and INTEVIA's own.
    return discussion._rows("""
        SELECT EXISTS(SELECT FROM public.core_livingorganism lo WHERE lo.organism_id=%s AND (lo.platform_root OR EXISTS(
            SELECT FROM public.core_livingorganismevent e WHERE e.living_organism_id=lo.id AND e.action='BIRTHING'
               AND greatest(e.effective_at,e.received_at,e.recorded_at)<=public.intevia_clock_statement()))) AS yes
    """, [org])[0]['yes']


def offered(org):
    # None tells the page to explain a missing link. False is a normal absence.
    try:
        with transaction.atomic():
            return enabled(org)
    except Exception as exc:
        log.error("Objectives link unavailable. %s", type(exc).__name__)
        return None


def missing(request):
    return render(request, 'core/organisation_unavailable.html', status=404)


def catalogue(user, org):
    if not enabled(org):
        raise library_laws.LawReadUnavailable()
    data = gi.our_objectives(credential=user, organism_uuid=org, include_history=True)
    owner = models.LivingOrganism.objects.get(organism_id=org)
    at = data['evaluated_at']
    circles = list(models.Circle.objects.filter(parent_organism=owner))
    labels = circle_labels(owner_id=owner.pk, cut=at, circles=circles, platform_root=owner.platform_root)
    choices = {str(c.circle_uuid): labels[c.pk][0] for c in circles}
    title = organisation_labels(owner_ids=[owner.pk], cut=at)[owner.pk][0]
    for item in data['objectives']:
        last = item['history'][-1]
        circle = item['owner']['circle']
        item.update(title=last['title'], text=last['content'], number=last['version_number'],
                    place=str(circle) if circle else '', label=choices[str(circle)] if circle else title,
                    url=reverse('objective', args=[org, item['gi']]))
    data.update(library_org=org, owner=owner, title=title, choices=choices)
    return data


def board(data):
    # The Board that can vote now, by the one rule for it, or None. Then the Organisation Coordinator decides.
    if 'board' not in data:
        rows = discussion._rows("""SELECT c.circle_uuid FROM public.core_circle c WHERE public.circle_requests_board(%s,%s)
                                   AND c.id=public.cq3_board(%s,%s,%s)""",
                                [data['owner'].pk, data['evaluated_at']] + [data['owner'].pk] + [data['evaluated_at']] * 2)
        data['board'] = rows[0]['circle_uuid'] if rows else None
    return data['board']


def decider(data):
    if board(data):
        return 'The Board decides the organisation’s own Guiding Intentions, by its vote.'
    names = circle_requests.organisation_coordinators(data['owner'].pk, data['evaluated_at'])
    if not names:
        return 'An Organisation Coordinator decides the organisation’s own Guiding Intentions.'
    office = 'an Organisation Coordinator' if len(names) > 1 else 'the Organisation Coordinator'
    return f'{either(names)}, {office}, decides the organisation’s own Guiding Intentions.'


def may_suggest(data, person):
    # An active member of a Circle with a Discussion of its own, where any Topic can carry a suggestion.
    at = data['evaluated_at']
    return discussion._rows("""SELECT public.disc_member_state(%s,%s,%s)='ACTIVE' AND EXISTS(SELECT FROM public.core_circle c
        WHERE c.parent_organism_id=%s AND c.kind='GENERIC' AND public.circle_effective_state(c.id,%s,%s)='ACTIVE'
          AND public.disc_audience(%s,c.id,%s,'MEMBERS',%s)) AS yes""",
        [data['owner'].pk, person.pk, at, data['owner'].pk, at, at, data['owner'].pk, person.pk, at])[0]['yes']


def page(rows, query, key):
    return paging.page_list(rows, query, page_key=key + '_page', size_key=key + '_size',
                            anchor=key, label=key)


@personal_response
@login_required
@require_safe
@transaction.atomic
def objectives(request, org, circle=None):
    try:
        data = catalogue(request.user, org)
    except library_laws.LawReadUnavailable:
        return missing(request)
    place = str(circle) if circle else request.GET.get('place', '')
    if place and place != 'all' and place not in data['choices']:
        return missing(request)
    mode = request.GET.get('show', 'current')
    words = request.GET.get('words', '')[:200].strip()
    rows = [r for r in data['objectives'] if (place == 'all' or r['place'] == place)
            and r['retired'] == (mode == 'retired') and (mode != 'review' or r['needs_review'])
            and words.casefold() in (r['title'] + ' ' + r['text']).casefold()]
    rows.sort(key=lambda r: (r['title'].casefold(), r['gi']))
    data['modes'] = [('current', 'Current'), ('review', 'Needs review'), ('retired', 'Retired')]
    data.update(listing=page(rows, request.GET, 'objectives'), place=place, mode=mode,
                circle=circle, words=words, heading=data['choices'].get(place, data['title']),
                home=reverse('organisation_home', args=[org]))
    from core.objective_forms import first_law, offers
    data["first_law"] = first_law(request, data, place) if mode == 'current' else None
    able = offers(request, data, place)
    data["offers"] = [] if data["first_law"] else able
    if not able and place in ('', 'all'):
        data.update(decider=decider(data), suggest=may_suggest(data, request.intevia_identity))
    from core.objective_vote import entries
    data["votes"] = page([r for r in entries(request.intevia_identity, org) if place == "all" or
                          (r["place"] or "") == place], request.GET, "votes")
    return render(request, 'core/objectives.html', data)


@personal_response
@login_required
@require_safe
@transaction.atomic
def objective(request, org, key):
    from core.service_projects import names
    try:
        data = catalogue(request.user, org)
    except library_laws.LawReadUnavailable:
        return missing(request)
    item = next((i for i in data['objectives'] if i['gi'] == key), None)
    if not item:
        return missing(request)
    acts = item['history']
    selected = request.GET.get('version', str(item['number']))
    act = next((a for a in acts if str(a['version_number']) == selected), None)
    if not act:
        return missing(request)
    people = names([a['enterer'] for a in acts], organisation=data['owner'].pk)
    path = []
    for a in reversed(acts):
        verb = {'CREATE': 'Made', 'REVISE': 'Revised', 'RETIRE': 'Retired'}[a['operation']]
        number = a['version_number']
        who = voted_by(a) or people.get(a['enterer']) or 'A member'
        path.append(dict(at=a['effective_at'], strong=f'{verb} by {who}',
                         sentences=[authority(a, item)],
                         link=dict(words=f'Version {number}', url=f"{item['url']}?version={number}")))
    from core.objective_vote import address
    # A released Board result can be read without admission to the Board's discussion.
    topics = {}
    for row, event in zip(path, reversed(acts), strict=True):
        source = event["authority_source"]
        if source.get("result_post"):
            circle = source.get("circle")
            if source.get("route") == "CQ_GOVERNANCE_CIRCLE":
                if circle not in topics:
                    topics[circle] = discussion._rows("""
                        SELECT public.disc_audience(parent_organism_id,id,%s,'MEMBERS',%s) AS admitted
                        FROM public.core_circle WHERE circle_uuid=%s
                    """, [request.intevia_identity.pk, data['evaluated_at'], circle])[0]['admitted']
                if not topics[circle]:
                    row["vote_url"] = reverse("discussion_result", args=[org, circle, source["thread"], source["result_post"]])
                    continue
            row["vote_url"] = address(org, circle, source["thread"])
    data.update(item=item, act=act, authority=authority(act, item),
                back=reverse('objectives', args=[org]) + '?place=' + item['place']
                + ('&show=retired' if item['retired'] else ''),
                path=page(path, request.GET, 'history'),
                laws=page(citations(org, act), request.GET, 'laws'))
    from core.objective_forms import offers
    if act["version_number"] == item["number"]:
        data["offers"] = offers(request, data, item["place"], item)
        if not data["offers"] and not item["place"] and not item["retired"]:
            data.update(decider=decider(data), suggest=may_suggest(data, request.intevia_identity))
    from core.objective_work import work
    work(request, data, item, act)
    return render(request, 'core/objective.html', data)


def voted_by(act):
    # Never the name of the person whose answer closed the vote.
    source = act['authority_source']
    if source.get('kind') == 'CQ_RESULT':
        return {'CQ_GOVERNANCE_CIRCLE': 'the Board', 'CQ_MEMBERSHIP': 'the members'}.get(source.get('route'))
    return None


def authority(act, item):
    source = act['authority_source']
    if source.get('route') == 'CQ_GOVERNANCE_CIRCLE':
        return 'The Board voted on this.'
    if source.get('kind') == 'CQ_RESULT':
        return 'The members voted on this.'
    if 'INTERIM' in str(source.get('route')):
        return 'The Board acted under interim authority.'
    return 'The Circle Coordinator decided.' if item['place'] else 'The Organisation Coordinator decided.'


def citations(org, act):
    facts = act['citations']
    rows = library_laws.law_display_rows(org, [dict(c['law'], binding=UUID(c['binding'])) for c in facts])
    for mark, fact in zip(rows, facts, strict=True):
        mark.update(ended=not fact['in_force'], url=reverse('organisation_law_version',
                    args=[org, mark['binding'], mark['version_number']]))
    return rows


def from_law(request, org, binding, version):
    # A law with no version on its row is cited by nothing, and nothing is asked.
    if version is None:
        return []
    available = offered(org)
    if not available:
        return None if available is None else []
    try:
        with transaction.atomic():
            return _from_law(request, org, binding, version)
    except Exception as exc:
        log.error("Objectives for this law unavailable. %s", type(exc).__name__)
        return None


def _from_law(request, org, binding, version):
    current, past = [], []
    for i in catalogue(request.user, org)['objectives']:
        for act in reversed(i['history']):
            if act['operation'] != 'RETIRE' and any(
                    c['binding'] == str(binding) and c['version'] == version for c in act['citations']):
                n = act['version_number']
                group = current if act is i['current'] else past
                group.append(dict(title=act['title'], label=i['label'], number=n,
                                  url=f"{i['url']}?version={n}"))
    return [page(group, request.GET, key) for key, group in [('current', current), ('earlier', past)] if group]


def waiting(person, at):
    rows = discussion._rows("""
        SELECT org.id AS owner, org.organism_id, g.gi_uuid, v.title, min(e.effective_at) AS since
        FROM public.core_livingorganism org JOIN public.core_guidingintention g ON g.organism_id=org.id
        CROSS JOIN LATERAL (SELECT * FROM public.core_giact a WHERE a.gi_uuid=g.gi_uuid
            AND greatest(a.recorded_at,a.effective_at)<=%s
            ORDER BY a.effective_at DESC,a.recorded_at DESC LIMIT 1) a
        JOIN public.core_giversion v ON v.version_uuid=a.version_uuid
        JOIN public.core_gicitation x ON x.version_uuid=v.version_uuid
        JOIN public.core_organismlawending f ON f.binding_id=x.binding_uuid
        JOIN public.core_livingorganismevent e ON e.id=f.end_event_id
        WHERE a.operation<>'RETIRE' AND greatest(e.recorded_at,e.effective_at)<=%s
          AND NOT EXISTS(SELECT FROM demo_room d WHERE d.org=org.id AND d.closed IS NOT NULL)
          AND org.id IN (SELECT m.living_organism_id FROM public.core_organismmembership m WHERE m.identity_id=%s)
          AND CASE WHEN g.circle_id IS NULL THEN CASE WHEN public.circle_requests_board(org.id,%s)
                        THEN public.disc_audience(org.id,public.cq3_board(org.id,%s,%s),%s,'MEMBERS',%s)
                        ELSE public.circle_lo_office(org.id,%s,%s,%s) IS NOT NULL END
                   ELSE EXISTS (SELECT FROM public.circle_holders(g.circle_id,%s,%s) WHERE person=%s) END
        GROUP BY org.id,org.organism_id,g.gi_uuid,v.title
    """, [at, at, person.pk, at, at, at, person.pk, at, person.pk, at, at, at, at, person.pk])
    names = organisation_labels(owner_ids=[r['owner'] for r in rows], cut=at) if rows else {}
    return [dict(kind='objective', at=r['since'], title='Review ' + r['title'],
                 line='A law behind this Guiding Intention has ended.', organisation=names[r['owner']][0],
                 url=reverse('objective', args=[r['organism_id'], r['gi_uuid']]))
            for r in rows]

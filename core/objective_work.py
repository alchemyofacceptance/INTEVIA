"""The intention chosen when work starts never follows a later version."""
from django.contrib.auth.decorators import login_required
from django.db import connection, transaction
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.http import require_http_methods

from core import models, objective_pages as read, service_projects as projects
from core.cache import personal_response
from src.intevia.services import discussion, library_laws, member_navigation


def decisions(owner):
    return discussion._rows("""
        SELECT id, required, actor_id, changed_at FROM public.core_objectiverequirement
        WHERE organism_id=%s ORDER BY id DESC
    """, [owner.pk])


@personal_response
@login_required
@require_http_methods(['GET', 'HEAD', 'POST'])
@transaction.atomic
def requirement(request, org):
    try:
        data = read.catalogue(request.user, org)
    except library_laws.LawReadUnavailable:
        return read.missing(request)
    owner, person = data['owner'], request.intevia_identity
    at = data['evaluated_at']
    row, = discussion._rows("SELECT public.circle_lo_office(%s,%s,%s,%s) IS NOT NULL AS allowed",
                            [owner.pk, person.pk, at, at])
    rows = decisions(owner)
    previous = str(rows[0]['id']) if rows else '0'
    required = bool(rows and rows[0]['required'])
    if request.method == 'POST':
        if not row['allowed']:
            return read.missing(request)
        choice = request.POST.get('required')
        if request.POST.get('previous') != previous or choice not in ('yes', 'no'):
            data['error'] = 'Check the current setting and choose again.'
        else:
            if (choice == 'yes') != required:
                with connection.cursor() as cur:
                    cur.execute("""INSERT INTO public.core_objectiverequirement(organism_id,actor_id,required)
                                   VALUES (%s,%s,%s)""", [owner.pk, person.pk, choice == 'yes'])
            return redirect(request.path)
    names = projects.names([r['actor_id'] for r in rows], organisation=owner.pk)
    path = [dict(at=r['changed_at'], strong=('Yes' if r['required'] else 'No') + ' · ' +
                 (names.get(r['actor_id']) or 'A member')) for r in rows]
    data.update(required=required, previous=previous, allowed=row['allowed'],
                path=read.page(path, request.GET, 'changes'))
    return render(request, 'core/objective_requirement.html', data)


def eligible(data, circle):
    return {str(i['current']['version_uuid']): i for i in data['objectives']
            if i['current'] and not i['needs_review'] and i['place'] in ('', str(circle.circle_uuid))}


def choices(request, org, circle):
    if not read.enabled(org):
        return None
    data = read.catalogue(request.user, org)
    setting = decisions(data['owner'])
    available = eligible(data, circle)
    fields = request.POST if request.method == 'POST' else request.GET
    selected = fields.get('objective', '')
    words = fields.get('objective_words', '')[:200].strip()
    found = [dict(item, key=k) for k, item in available.items() if k != selected and
             words.casefold() in (item['title'] + ' ' + item['text']).casefold()]
    found.sort(key=lambda i: (i['title'].casefold(), i['key']))
    return dict(required=bool(available and setting and setting[0]['required']), words=words,
                selected=selected, chosen=available.get(selected), empty=not available,
                results=read.page(found, {'matches_page': fields.get('turn', '1')}, 'matches'))


def pin(project, circle, person, version):
    """Both hand-start routes call inside the same transaction as the new project."""
    org = project.living_organism.organism_id
    if not read.enabled(org):
        if version:
            raise projects.Refused('This choice is unavailable.')
        return
    if not version:
        setting = decisions(project.living_organism)
        if not setting or not setting[0]['required']:
            return
    try:
        data = read.catalogue(person.credential, org)
    except library_laws.LawReadUnavailable:
        raise projects.Refused('This project could not be started here.') from None
    if not version:
        # With no intention in force here, nobody is stopped from starting work.
        if eligible(data, circle):
            raise projects.Refused('Choose a Guiding Intention before starting this project.')
        return
    if circle.parent_organism_id != data['owner'].pk or str(version) not in eligible(data, circle):
        raise projects.Refused('That intention is no longer available for this project. Choose again.')
    with connection.cursor() as cur:
        cur.execute("""INSERT INTO public.core_projectobjective(project_id,version_uuid,actor_id)
                       VALUES (%s,%s,%s)""", [project.pk, version, person.pk])


def reason(request, org, project):
    if not read.enabled(org):
        return None
    rows = discussion._rows("SELECT version_uuid FROM public.core_projectobjective WHERE project_id=%s", [project.pk])
    if not rows:
        return None
    try:
        data = read.catalogue(request.user, org)
    except library_laws.LawReadUnavailable:
        return None
    for item in data['objectives']:
        for act in item['history']:
            if act['version_uuid'] == rows[0]['version_uuid']:
                return dict(item=item, act=act, laws=read.page(read.citations(org, act), request.GET, 'laws'))


def work(request, data, item, act):
    from core.service_pages import _circles
    org = data['library_org']
    try:
        nav = member_navigation.member_navigation(credential=request.user, organism_uuid=org, include_offices=False)
    except member_navigation.NavigationUnavailable:
        return
    circles = [c for _, c in _circles(nav)]
    me = request.intevia_identity
    if act is item['current'] and not item['needs_review']:
        candidates = [c for c in circles if item['place'] in ('', str(c.circle_uuid))]
        if projects.may_start_any(candidates, me):
            data['start'] = reverse('service_new_where', args=[org]) + '?objective=' + str(act['version_uuid'])
    pins = discussion._rows("""
        SELECT p.project_id, v.version_number FROM public.core_projectobjective p
        JOIN public.core_giversion v USING(version_uuid) WHERE v.gi_uuid=%s
    """, [item['gi']])
    versions = {p['project_id']: p['version_number'] for p in pins
                if act['version_number'] == item['number'] or act['version_number'] == p['version_number']}
    found = models.ServiceProject.objects.filter(pk__in=versions, circle__in=circles,
                living_organism=data['owner']).select_related('circle').order_by('name', 'pk')
    admitted = projects.visible(found, me)
    rows = [dict(title=p.name, version=versions[p.pk], label=data['choices'][str(p.circle.circle_uuid)],
                 url=reverse('service_project', args=[org, p.circle.circle_uuid, p.project_uuid])) for p in admitted]
    data['projects'] = read.page(rows, request.GET, 'projects')

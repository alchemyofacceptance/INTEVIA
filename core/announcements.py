from datetime import timedelta, timezone
from uuid import UUID, uuid5

from django import forms
from django.contrib.auth.decorators import login_required
from django.core import signing
from django.core.paginator import Paginator
from django.db import DatabaseError, connection, transaction
from django.db.models import OuterRef, Subquery
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_http_methods, require_safe, require_POST

from core import models
from core.cache import personal_response
from core.models import AnnouncementDraft as Draft, PlatformAnnouncement as Original, AnnouncementVersion as Version
from src.intevia.services import discussion, member_navigation
from src.intevia.services.clock import database_now
from src.intevia.services.organism_command_support import _lock_actor, _lock_registered_organism

TEAM = "INTEVIA Marketing and Communications"
PURPOSE = "announcements.preview"


def day(at):
    return at.astimezone(timezone.utc).date()


def office(person, org, circle, at):
    if circle != uuid5(org, 'R:initial:' + TEAM):
        return None
    rows = discussion._rows("""
        SELECT c.id, EXISTS(SELECT FROM public.circle_holders(c.id,%s,%s) WHERE person=m.identity_id) AS coordinator
        FROM public.core_livingorganism o JOIN public.core_circle c ON c.parent_organism_id=o.id
        JOIN public.core_organismmembership m ON m.living_organism_id=o.id
        WHERE o.platform_root AND o.organism_id=%s AND c.circle_uuid=%s AND c.kind='GENERIC'
          AND m.identity_id=%s AND public.disc_member_state(o.id,m.identity_id,%s)='ACTIVE'
          AND public.s015_fold_effective_state('core_livingorganism',o.id,%s,%s)='ACTIVE'
          AND public.s015_fold_effective_state('core_circle',c.id,%s,%s)='ACTIVE'
          AND public.circle_place_at(c.id,m.id,%s,%s)
    """, [at, at, org, circle, person.pk, at, at, at, at, at, at, at])
    return rows[0] if rows else None


def admitted(request, org, circle):
    if circle != uuid5(org, 'R:initial:' + TEAM) or not models.LivingOrganism.objects.filter(
            platform_root=True, organism_id=org).exists():
        raise Http404
    person = _lock_actor(database_alias="default", credential=request.user, unavailable=Http404)
    _lock_registered_organism("default", org)
    at = database_now()
    seat = office(person, org, circle, at)
    if not seat:
        raise Http404
    return dict(org=org, circle=circle, person=person, seat=seat, at=at)


def originals(at):
    words = Version.objects.filter(original_id=OuterRef('pk')).order_by('-revision')
    return Original.objects.filter(published_at__lte=at).annotate(
        title=Subquery(words.values('title')[:1]), latest=Subquery(words.values('revision')[:1])
    ).order_by('-published_at', '-reference')


class Words(forms.Form):
    title = forms.CharField(max_length=90, required=False)
    body = forms.CharField(label='Text', widget=forms.Textarea(attrs={'rows': 7}), max_length=8000, required=False)
    show_until = forms.DateField(label='Show until', required=False,
                                 widget=forms.DateInput(format='%Y-%m-%d', attrs={'type': 'date'}))
    generation = forms.IntegerField(min_value=0, widget=forms.HiddenInput)
    # Names a draft before it is first saved, so that a second press finds the first one's draft.
    first = forms.UUIDField(required=False, widget=forms.HiddenInput)


class Correction(Words):
    show_until = None
    first = None
    reason = forms.CharField(label="Reason for correction", max_length=500)
    base = forms.IntegerField(min_value=1, widget=forms.HiddenInput)


def reviewable(draft, at):
    if draft.original_id:
        return draft.title.strip() and draft.body.strip() and draft.reason.strip()
    return draft.title.strip() and draft.body.strip() and draft.show_until and draft.show_until >= day(at)


def refused(request, ctx, draft=None):
    return render(request, 'core/news/refused.html', dict(ctx, draft=draft), status=409)


@personal_response
@login_required(login_url="login")
@require_safe
@transaction.atomic
def manage(request, org, circle):
    ctx = admitted(request, org, circle)
    ctx['drafts'] = Draft.objects.filter(original=None).order_by('-saved_at', '-pk')
    ctx['published'] = Paginator(originals(ctx['at']), 10).get_page(request.GET.get('page'))
    ctx['today'] = day(ctx['at'])
    return render(request, 'core/news/manage.html', ctx)


@personal_response
@login_required(login_url="login")
@require_http_methods(['GET', 'HEAD', 'POST'])
@transaction.atomic
def edit(request, org, circle, key=None, reference=None):
    ctx = admitted(request, org, circle)
    draft = get_object_or_404(Draft.objects.select_for_update(), key=key) if key else Draft(generation=0)
    if reference or draft.original_id:
        if not ctx['seat']['coordinator']:
            raise Http404
        if reference:
            parent = get_object_or_404(originals(ctx['at']).select_for_update(), reference=reference)
            existing = Draft.objects.filter(original=parent).first()
            if existing:
                if request.method == 'POST':
                    return refused(request, ctx, existing)
                return redirect('news_edit', org, circle, existing.key)
            previous = parent.versions.get(revision=parent.latest)
            draft = Draft(original=parent, base=parent.latest, title=previous.title, body=previous.body,
                          show_until=parent.show_until, generation=0)
        form = Correction(request.POST if request.method == 'POST' else None, initial=dict(
            title=draft.title, body=draft.body, generation=draft.generation, base=draft.base, reason=draft.reason))
    else:
        form = Words(request.POST if request.method == 'POST' else None, initial=dict(
            title=draft.title, body=draft.body, generation=draft.generation, first=None if key else draft.key,
            show_until=draft.show_until if key else day(ctx['at']) + timedelta(days=29)))
    if form.is_valid():
        data = form.cleaned_data
        named = None if key or reference else data['first']
        if named:
            # One press at a time for this name. The second finds what the first one saved.
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", [f"announcement-draft:{named}"])
            if Version.objects.filter(draft_key=named).exists():
                return refused(request, ctx)
            draft = Draft.objects.select_for_update().filter(key=named).first() or Draft(key=named, generation=0)
            if draft.pk and draft.generation == 1 and data['generation'] == 0:
                if (draft.title, draft.body, draft.show_until) == (data['title'], data['body'], data['show_until']):
                    if request.POST.get('action') == 'save':
                        return redirect('news_manage', org, circle)
                    if request.POST.get('action') == 'preview' and reviewable(draft, ctx['at']):
                        return redirect('news_preview', org, circle, draft.key)
                data['generation'] = 1  # The same person went back and changed the words of the draft just saved.
        if data['generation'] != draft.generation or data.get('base', 0) != draft.base:
            return refused(request, ctx, draft if draft.pk else None)
        draft.title, draft.body = data['title'], data['body']
        if draft.original_id:
            draft.reason = data['reason']
        else:
            draft.show_until = data['show_until']
        action = request.POST.get('action')
        if action not in ('save', 'preview'):
            return refused(request, ctx)
        if action == 'preview' and not reviewable(draft, ctx['at']):
            form.add_error(None, 'Give a title and text for the correction.' if draft.original_id else
                           'Give a title, text and a date no earlier than today in UTC.')
        elif draft.original_id and draft.original.versions.filter(
                revision=draft.base, title=draft.title, body=draft.body).exists():
            form.add_error(None, 'Change the title or the text before correcting the announcement.')
        else:
            draft.generation += 1
            draft.saved_at = ctx['at']
            draft.save()
            if action == 'save':
                return redirect('news_manage', org, circle)
            return redirect('news_preview', org, circle, draft.key)
    return render(request, 'core/news/edit.html', dict(ctx, form=form, draft=draft))


def binding(ctx, draft):
    return [ctx['person'].pk, ctx['seat']['id'], str(draft.key), draft.generation]


@personal_response
@login_required(login_url="login")
@require_safe
@transaction.atomic
def preview(request, org, circle, key):
    ctx = admitted(request, org, circle)
    draft = get_object_or_404(Draft, key=key)
    if draft.original_id and not ctx['seat']['coordinator']:
        raise Http404
    if not reviewable(draft, ctx['at']):
        return refused(request, ctx, draft)
    token = signing.dumps(binding(ctx, draft), salt=PURPOSE) if ctx['seat']['coordinator'] else None
    return render(request, 'core/news/preview.html', dict(ctx, words=draft, token=token))


@personal_response
@login_required(login_url="login")
@require_POST
@transaction.atomic
def publish(request, org, circle, key):
    ctx = admitted(request, org, circle)
    if not ctx['seat']['coordinator']:
        raise Http404
    draft = Draft.objects.select_for_update().filter(key=key).first()
    try:
        proof = signing.loads(request.POST.get('preview', ''), salt=PURPOSE, max_age=1800)
    except signing.BadSignature:
        return refused(request, ctx, draft)
    if draft is None:
        prior = Version.objects.select_related('original').filter(draft_key=key).first()
        if prior and proof == [ctx['person'].pk, ctx['seat']['id'], str(key), prior.generation] and prior.publisher_id == ctx['person'].pk:
            return redirect('news_done', org, circle, key)
        return refused(request, ctx)
    if proof != binding(ctx, draft) or not reviewable(draft, ctx['at']):
        return refused(request, ctx, draft)
    if draft.original_id:
        original = get_object_or_404(originals(ctx['at']).select_for_update(), pk=draft.original_id)
        if original.latest != draft.base or original.show_until != draft.show_until:
            return refused(request, ctx)
    else:
        original = Original.objects.create(circle_id=ctx['seat']['id'], published_at=ctx['at'], show_until=draft.show_until)
    Version.objects.create(original=original, revision=draft.base + 1, title=draft.title, body=draft.body, reason=draft.reason,
                           published_at=ctx['at'], publisher=ctx['person'], draft_key=draft.key,
                           generation=draft.generation)
    draft.delete()
    return redirect('news_done', org, circle, key)


@personal_response
@login_required(login_url="login")
@require_safe
@transaction.atomic
def done(request, org, circle, key):
    ctx = admitted(request, org, circle)
    words = get_object_or_404(Version.objects.select_related('original'), draft_key=key)
    return render(request, 'core/news/done.html', dict(ctx, words=words))


def section(request, org):
    try:
        with transaction.atomic():
            at = database_now()
            items = originals(at)
            past = items.filter(show_until__lt=day(at))
            current = Paginator(items.filter(show_until__gte=day(at)), 10).get_page(request.GET.get('news'))
            list(current)
            earlier = None
            if 'earlier' in request.GET:
                earlier = Paginator(past, 10).get_page(request.GET['earlier'])
                list(earlier)
            return dict(org=org, current=current, earlier=earlier)
    except DatabaseError:
        return dict(unavailable=True)


@personal_response
@login_required(login_url='login')
@require_http_methods(['GET', 'HEAD', 'POST'])
def detail(request, reference):
    try:
        with transaction.atomic():
            person = _lock_actor(database_alias='default', credential=request.user, unavailable=Http404)
            org = None
            if 'org' in request.GET:
                org = UUID(request.GET['org'])
                member_navigation.member_organisation_name(credential=request.user, organism_uuid=org)
            at = database_now()
            item = get_object_or_404(originals(at), reference=reference)
            earlier = item.show_until < day(at)
            opened = models.AnnouncementOpen.objects.filter(original=item, recipient=person)
            if request.method == 'POST':
                if not earlier:
                    opened.get_or_create(original=item, recipient=person, defaults={'opened_at': at})
                return redirect(request.path + (f'?org={org}' if org else ''))
            ctx = dict(item=item, org=org, library_org=org, earlier=earlier)
            if earlier or opened.exists():
                ctx.update(words=item.versions.get(revision=item.latest), until=item.show_until,
                           stopped=item.show_until + timedelta(days=1) if earlier else None)
                if item.latest > 1:
                    ctx['history'] = item.versions.filter(revision__lt=item.latest).order_by('-revision')
                try:
                    with transaction.atomic():
                        ctx.update(directions(request, person, item, org))
                except (DatabaseError, member_navigation.NavigationUnavailable):
                    ctx["actions_failed"] = True
            return render(request, 'core/news/detail.html', ctx)
    except (ValueError, member_navigation.NavigationUnavailable):
        raise Http404
    except DatabaseError:
        return render(request, 'core/news/detail.html', dict(unavailable=True), status=503)


def directions(request, person, item, org):
    from core import discussion_forms, organisation_pages
    from core.templatetags.support_ui import ask_url
    if not org and request.GET.get('about') != 'intevia':
        ids = organisation_pages._memberships(request)
        choices = member_navigation.own_organisations(identity=person, organisms=ids) if ids else []
        if len(choices) > 1:
            return dict(choices=choices)
        if choices:
            org = choices[0]['organism_uuid']
    result = dict(support_url=ask_url('announcement', item.reference, org or 'intevia'))
    if not org:
        return result
    result['owner'] = member_navigation.member_organisation_name(credential=request.user, organism_uuid=org)
    board = models.Circle.objects.filter(parent_organism__organism_id=org, kind='GOVERNANCE').first()
    if not board:
        return dict(result, no_board=True)
    try:
        listing = discussion_forms._board_listing(request.user, org, board.circle_uuid, governance_only=True)
    except discussion.DiscussionUnavailable:
        return result
    result['board_url'] = reverse('board_discussion', args=[org, board.circle_uuid])
    category = next((row for row in listing['categories']
                     if row['functional_code'] == 'DISCUSSION' and row['can_start_topic']), None)
    if category:
        url = reverse('discussion_start_form', args=[org, board.circle_uuid])
        result['start_url'] = f"{url}?category={category['category_uuid']}&announcement={item.reference}"
    return result


def source(reference):
    try:
        key = UUID(reference)
    except (ValueError, TypeError, AttributeError):
        raise Http404
    return get_object_or_404(originals(database_now()), reference=key)

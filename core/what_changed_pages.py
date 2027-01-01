from django.conf import settings
from django.http import Http404
from django.shortcuts import render
from django.views.decorators.http import require_safe

from core import release_days, what_changed
from core.cache import personal_response

WHOLE = 10


def _entries():
    days, entries = release_days.days(), []
    for release in what_changed.releases():
        trial = release_days.on_trial(release)
        entries.append({
            "release": release,
            # The test site has no version number, and its days are not the days on which INTEVIA got a release.
            "title": "On trial" if trial and release.number else release.name,
            "trial": trial,
            "since": days.get(release.slug) if trial or not settings.INTEVIA_TEST_SITE else None,
            "code": f"{settings.INTEVIA_SOURCE_URL}/tree/{release.number}" if release.number and not trial else ""})
    return entries


def _show(request, template, **context):
    return render(request, template, context | {"hide_membership_navigation": True, "test_site": settings.INTEVIA_TEST_SITE})


@personal_response
@require_safe
def all_releases(request):
    entries = _entries()
    return _show(request, "core/what_changed.html", newest=entries[0], folded=entries[1:WHOLE], older=entries[WHOLE:])


@personal_response
@require_safe
def one_release(request, release):
    found = _entries()
    place = next((n for n, entry in enumerate(found) if entry["release"].slug == release), None)
    if place is None:
        raise Http404
    return _show(request, "core/what_changed_release.html", entry=found[place],
                 later=found[place - 1] if place else None, earlier=found[place + 1] if place + 1 < len(found) else None)

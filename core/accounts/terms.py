"""The terms in force, for anybody to read (direction 778)."""

from django.http import Http404
from django.shortcuts import render
from django.views.decorators.http import require_safe

from core.cache import personal_response

from .join import _terms


@personal_response
@require_safe
def terms(request):
    version = _terms()
    if not version:
        raise Http404
    return render(request, "core/accounts/terms.html", {"terms": version, "hide_membership_navigation": True})

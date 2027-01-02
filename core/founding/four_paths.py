"""The page before step 1: the four answers to "Do you have a constitution?", and what each one opens."""

from django.contrib.auth.decorators import login_required
from django.shortcuts import render
from django.views.decorators.http import require_safe

from core import voting_rules
from core.cache import personal_response
from core.founding import progress

SITE = "https://www.openintevia.org"


@personal_response
@login_required(login_url="login")
@require_safe
def four_paths(request):
    return render(request, "core/founding/four_paths.html", {"import_open": progress.import_open(), "site": SITE,
                  "meeting_votes": voting_rules.meeting_vote_words() if voting_rules.meetings_open() else ""})

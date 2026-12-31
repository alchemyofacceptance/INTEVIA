"""Serve the signed-in Glossary and its approved definitions."""

from collections import namedtuple

from django.contrib.auth.decorators import login_required
from django.shortcuts import render
from django.views.decorators.http import require_safe

from core.cache import personal_response


Entry = namedtuple("Entry", "term anchor expansion text")
ENTRIES = (
    Entry(
        "CARE", "care", "Circular Automated Response Engine",
        "CARE can draw attention to a rule or a gap in a proposal. People decide what to do. "
        "When assistance is off, earlier observations stay on the record for people who can "
        "read them.",
    ),
    Entry(
        "ILC", "ilc", "INTEVIA Lineage Chain",
        "The ILC connects a decision to the records behind it. You can follow those links to "
        "see what happened and why, where you have permission to read the records.",
    ),
    Entry(
        "Fingerprint", "fingerprint", "",
        "A fingerprint is a value calculated from a record that helps INTEVIA check whether the record has changed. "
        "Where there is a public list holding that fingerprint, INTEVIA can also compare with the earlier list. "
        "A match does not tell you whether the words were true when they were recorded.",
    ),
)


@personal_response
@login_required(login_url="login")
@require_safe
def glossary_page(request):
    return render(request, "core/glossary.html", {"entries": ENTRIES})

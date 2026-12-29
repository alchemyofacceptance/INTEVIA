"""Trustee-facing outcome of a doubtful save, without the failed request's wording."""
from urllib.parse import urlencode

from django.http import HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse

from src.intevia.services import vote_result_recovery as recovery


def response(request, org, circle, thread, *, ballot, key, operation, error):
    """Answer a vote whose saving ended in an error. Where the result or this person's answer turns out to be
    recorded, it leads there with 303. Otherwise the page says with 503 that it was not recorded, or that this
    is not known, and gives a reference."""
    outcome = recovery.resolve(credential=request.user, org=org, circle=circle, thread=thread,
                               ballot=ballot, key=key, operation=operation, error=error)
    args = (org, circle, thread)
    topic = reverse("discussion_topic", args=args)
    if outcome["state"] in ("saved", "answer"):
        target = (reverse("discussion_result", args=(*args, outcome["result"]))
                  if outcome["state"] == "saved" else topic + "#vote")
        redirect = HttpResponseRedirect(target)
        redirect.status_code = 303
        return redirect
    unknown = outcome["state"] == "unknown"
    return render(request, "core/vote_result_problem.html", {
        "unknown": unknown, "acknowledged": outcome.get("acknowledged", False),
        "contact_url": recovery.contact(outcome["reference"], unknown=unknown),
        "ask_url": reverse("support_ask") + "?" + urlencode(
            {"from": "vote_confirm" if unknown else "vote", "about": outcome["reference"]}),
        "reference": outcome["reference"], "topic_url": topic,
    }, status=503)

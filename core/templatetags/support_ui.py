"""One tag for the Circle's page: the link to its Support requests, for a person on that team alone."""
from django import template
from django.urls import reverse

from core import models, support

register = template.Library()


@register.simple_tag(takes_context=True)
def support_team_url(context, organisation_uuid, circle_uuid):
    """Give back the address of the Circle's list of requests for somebody on its team, else ""."""
    request = context.get("request")
    identity = getattr(request, "intevia_identity", None)
    circle = models.Circle.objects.filter(circle_uuid=circle_uuid, parent_organism__organism_id=organisation_uuid).first()
    if circle is None or not support.on_team(identity, circle):
        return ""
    return reverse("support_team", args=[organisation_uuid, circle_uuid])


# The button in place of "contact support" (box S8, direction 168). A sentence that says "ask INTEVIA Support"
# gets those words as the link to the form. Text stays plain where it is written; the link is made where it is shown.

import re

from django.utils.html import conditional_escape
from django.utils.safestring import mark_safe

_ASK = re.compile(r"ask INTEVIA Support", re.IGNORECASE)


def ask_url(came_from="", about="", organisation=None):
    """The form's address, knowing the page the person came from and, for an announcement, which one."""
    from urllib.parse import urlencode
    known = {"from": came_from} if came_from in support.PLACES else {}
    if known and about:
        known["about"] = str(about)[:64]
    if came_from == "announcement" and organisation:
        known["org"] = str(organisation)
    return reverse("support_ask") + ("?" + urlencode(known) if known else "")


@register.simple_tag
def support_ask_url(came_from="", about=""):
    """Give back what ``ask_url`` gives, for a template."""
    return ask_url(came_from, about)


@register.filter
def ask_support(value, came_from=""):
    """Make the words "ask INTEVIA Support" in a sentence the link to the form. Everything else is escaped as usual."""
    text = str(conditional_escape(value))
    # "voting:<reference>": the place, then the reference of the very refusal the person met (direction 188).
    place, _, about = str(came_from).partition(":")
    link = str(conditional_escape(ask_url(place, about)))
    return mark_safe(_ASK.sub(lambda found: '<a href="' + link + '">' + found.group(0) + "</a>", text, count=1))


@register.simple_tag
def support_has_nobody():
    """Whether nobody is on the INTEVIA Support team yet, so that no page promises work nobody can do (direction 221)."""
    return support.nobody_yet()


@register.simple_tag
def support_address():
    """The address a person writes to when they cannot sign in, and so cannot use the form (ruling WN7, C1-1827)."""
    from django.conf import settings
    return (getattr(settings, "INTEVIA_SUPPORT_ADDRESS", "") or "").strip()

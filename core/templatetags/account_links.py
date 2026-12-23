"""Links use the same decisions as the views. Carry only the session's own Apply handle."""

from urllib.parse import urlencode

from django import template
from django.db import DatabaseError
from django.urls import reverse

from core import application_entry
from core.accounts.address import confirmed_record
from src.intevia.services.clock import database_now
from core.accounts.common import joining_open, pages_open, refused

register = template.Library()


@register.simple_tag(takes_context=True)
def account_links(context):
    if not pages_open():
        return {}
    request = context["request"]
    current = request.resolver_match.url_name if request.resolver_match else ""
    links = {"pages": True}
    if current == "login" and joining_open():
        url = reverse("account-join")
        if application_entry.has_return(request):
            url += "?" + urlencode({"application": request.GET["application"]})
        links["join"] = url
    person = getattr(request, "intevia_identity", None)
    if (person and request.user.is_authenticated and current != "restricted"
            and not current.startswith("account-")):
        try:
            inbox = confirmed_record(person)
            links["remind"] = inbox is None
            if current == "f0-you":
                from core.accounts.second_step import setup, sign_in

                links["two_factor"] = "On" if sign_in.is_on(person) else "Off"
                links["two_factor_help"] = setup.help_url()
            if current == "f0-you" and inbox:
                links["email"] = inbox.verified_address
                if inbox.expires_at and inbox.expires_at <= database_now():
                    links["expired"] = True
                elif inbox.pending_address and inbox.challenge_id:
                    links["pending"] = inbox.pending_address
        except DatabaseError as error:
            refused("reminder_" + type(error).__name__)
    return links

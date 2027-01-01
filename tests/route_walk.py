"""Every route of the site, read from the URL files themselves, and who may open it (direction 715).

A route added later is walked without anybody adding it here. One short list is kept by hand: PUBLIC, the
pages that a visitor who is not signed in may read.
"""
import re
from urllib.parse import urlsplit
from uuid import UUID

from django.urls import Resolver404, URLResolver, get_resolver, resolve, reverse

# Add a route's name here only when its page is meant for everybody.
PUBLIC = {
    "login", "account-join", "account-forgotten", "account-reset",
    "f0-explore", "f0-organisation", "f0-history", "organisation_directory", "my_applications", "education_home",
    "library_public_list", "library_public_document", "library_public_report",
    "guest_page", "removal_decision", "waiting_email_stop", "waiting_email_unsubscribe",
    "cancelled_event_email_stop", "cancelled_event_email_unsubscribe",
    "what_has_changed", "what_has_changed_release", "terms",
    "public_courses", "public_course_offer", "public_course_lesson",
}

MADE_UP = UUID("0f0f0f0f-715a-4715-8715-0f0f0f0f0f0f")
PART = re.compile(r"<(?:(\w+):)?(\w+)>")
SAMPLES = {"uuid": str(MADE_UP), "int": "715715715"}


class Route:
    def __init__(self, text, pattern):
        self.text, self.name, self.regex = text, pattern.name or "", not hasattr(pattern.pattern, "_route")
        # The members converter is a literal organisation discussion address,
        # not a replaceable Circle key.
        self.parts = [name for converter, name in PART.findall(text) if converter != "members"] if not self.regex else []
        self.label = f"{self.name or 'a route with no name'} ({text})"

    def address(self, keys=None):
        keys = keys or {}
        if self.regex:
            text = re.sub(r"\(\?P<\w+>([^)|]*)[^)]*\)", lambda m: m.group(1) or "none", self.text)
            text = re.sub(r"\(\?:([^)|]*)[^)]*\)\??", lambda m: m.group(1).replace(".*", "none/"), text)
            text = text.replace(".*", "none/").replace("^", "").replace("\\Z", "").replace("$", "")
        else:
            text = PART.sub(lambda m: "members" if m.group(1) == "members" else
                            str(keys.get(m.group(2)) or SAMPLES.get(m.group(1), "none")), self.text)
        address = "/" + text
        try:
            resolve(address)
        except Resolver404:
            raise AssertionError(f"The walk of every route cannot make an address for {self.label}. "
                                 "Teach Route.address in tests/route_walk.py to make one.") from None
        return address


def routes():
    found = []

    def walk(patterns, before):
        for pattern in patterns:
            if isinstance(pattern, URLResolver):
                walk(pattern.url_patterns, before + str(pattern.pattern))
            else:
                found.append(Route(before + str(pattern.pattern), pattern))
    walk(get_resolver().url_patterns, "")
    return found


def of_an_organisation():
    return [route for route in routes() if "org" in route.parts]


def what_a_visitor_meets(client, route):
    address = route.address()
    for _ in range(4):
        try:
            response = client.get(address)
        except Exception as error:
            return f"{route.label} fails for a visitor who is not signed in ({type(error).__name__})."
        status = response.status_code
        if status in (403, 404, 405):
            return ""
        if status == 200:
            if resolve(address).url_name in PUBLIC:
                return ""
            return (f"{route.label} shows a page at {address} to a visitor who is not signed in. Either guard the view so "
                    "that it sends them to the sign-in page, or, if the page is meant for everybody, add the route's "
                    "name to PUBLIC in tests/route_walk.py.")
        if status not in (301, 302, 303):
            return f"{route.label} answers a visitor who is not signed in with status {status}."
        target = urlsplit(response["Location"])
        try:
            if target.netloc:
                raise Resolver404()
            resolve(target.path)
        except Resolver404:
            return (f"{route.label} sends a visitor who is not signed in to {response['Location']}, which is no page of "
                    "INTEVIA. Send them to the sign-in page: login_required(login_url=\"login\").")
        if target.path in (reverse("login"), reverse("admin:login")):
            return ""
        address = target.path
    return f"{route.label} sends a visitor who is not signed in round and round."


def walked_as_a_visitor(client):
    return [said for said in (what_a_visitor_meets(client, route) for route in routes()) if said]


def answer(response, *keys):
    text = response.content.decode()
    place = urlsplit(response.get("Location", "")).path
    for key in keys:
        text, place = text.replace(str(key), "KEY"), place.replace(str(key), "KEY")
    return response.status_code, place, re.sub(r'name="csrfmiddlewaretoken" value="[^"]*"', "", text)


def same_for_both(first, second, real, made_up=None, those=None):
    """Each client keeps to its own keys, so that both have pressed and read the same things before each request."""
    made_up, differing = made_up or {}, []
    for route in those or of_an_organisation():
        here, there = route.address(real), route.address(made_up)
        for press in (False, True):
            ask = (lambda client, address: client.post(address)) if press else (lambda client, address: client.get(address))
            one, other = ask(first, here), ask(second, there)
            if answer(one, MADE_UP, *real.values()) != answer(other, MADE_UP, *made_up.values()):
                differing.append(f"{route.label}: {one.status_code} for the real key and {other.status_code} for a made-up one"
                                 + (" (pressed)" if press else ""))
            if one.status_code != 405:
                break
    return differing

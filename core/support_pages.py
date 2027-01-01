"""A person's own requests to INTEVIA Support, under You: the list, the form, and one request (unit 22, box S1).

Every page here is read by one rule: the request is this person's own. A request that is not theirs is not
there. Every write is `core/support.py`'s.
"""
import logging
from uuid import uuid4

from django import forms
from django.core import signing
from django.db import transaction
from django.contrib.auth.decorators import login_required
from django.http import HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.http import require_http_methods

from core import models, support
from core.cache import personal_response

TAGS = {"NOT_TAKEN": "neutral", "TAKEN": "neutral", "CLOSED": "ok", "KEPT": "ok"}
KINDS = [(kind.value, kind.label) for kind in support.ASKED]


def _missing(request):
    """Answer 404 with the page for what is unavailable."""
    return render(request, "core/organisation_unavailable.html", status=404)


def _crumbs(*more):
    """Give back the page's trail: You, then the (words, address) pairs that are given."""
    return [("You", reverse("f0-you")), *more]


def _when(at, now):
    """A time as the pages show it: how long ago, and the exact time beside it (ruling WQ5)."""
    return {"ago": support.ago(at, now), "exact": support.exact(at), "at": at} if at else None


def _ended(one):
    """How a closed request to remove personal data ended: in the word its own page uses, not "Closed" alone."""
    from core import removal
    how = removal.state(one)
    return removal.NAMES[how] if how in (removal.WITHDRAWN, removal.REFUSED, removal.CARRIED_OUT) else support.STANDS[one.status]


def _row(one, now=None):
    """Give back one of the person's own requests as their list and its page show it. A request to remove data
    that is not closed yet is said to be with the Privacy Coordinator, or to wait for one, whether or not it is
    still in its days to think again or is already granted."""
    now = now or support._now()
    return {"uuid": one.request_uuid, "number": one.number, "about": one.about, "kind": one.get_kind_display(),
            "sent": one.created_at, "when": _when(one.created_at, now),
            "stands": ("Waiting for a Privacy Coordinator" if one.kind == "REMOVAL" and one.status == "NOT_TAKEN" and support.nobody_yet(one.kind)
                       else "With the Privacy Coordinator" if one.kind == "REMOVAL" and one.status in ("NOT_TAKEN", "TAKEN")
                       else _ended(one) if one.kind == "REMOVAL" and one.status == "CLOSED"
                       else support.STANDS[one.status]),
            "tag": TAGS[one.status], "url": reverse("support_request", args=[one.request_uuid]),
            "removal": one.kind == "REMOVAL", "last_day": support.last_day(one)}


def _timed(lines, now):
    """Give back the lines, each with its time in words under "when"."""
    return [line | {"when": _when(line["at"], now)} for line in lines]


SLOW_DOWN = "You have sent many requests in a short time. Nothing was sent. Please try again in 15 minutes."


def within_limit(request, me, key):
    """The sign-in page's own limit, on requests to INTEVIA: 8 a person and 30 a network address in 15 minutes. A
    second press of one form is the same request and is not counted."""
    from core.accounts.common import limited
    if not support.models.SupportRequest.objects.filter(request_uuid=key, sender=me).exists() \
            and limited(request, "support_ask", account=str(me.pk)):
        raise support.Refused(SLOW_DOWN)


class AskForm(forms.Form):
    kind = forms.ChoiceField(label="What is it?", choices=KINDS, widget=forms.RadioSelect, initial=KINDS[0][0])
    about = forms.CharField(label="In a few words, what is it about?", max_length=support.ABOUT_LENGTH)
    words = forms.CharField(label="Tell us more", max_length=support.WORDS_LENGTH, widget=forms.Textarea(attrs={"rows": 5}),
                            help_text="Do not put a password or a sign-in code here. INTEVIA Support never asks for one.")
    organisation = forms.ChoiceField(required=False, label="Which organisation is it about?")
    came_from = forms.CharField(required=False, widget=forms.HiddenInput)
    about_record = forms.CharField(required=False, max_length=64, widget=forms.HiddenInput)
    key = forms.UUIDField(widget=forms.HiddenInput)

    def __init__(self, data, owners, *, organisation="", came_from="", about_record=""):
        """Set the form up for the organisations in ``owners``. The choice of an organisation is there only where
        there are two or more. ``data`` is None for a form that nobody has sent."""
        super().__init__(data, label_suffix="", initial={"key": uuid4(), "came_from": came_from,
                                                         "about_record": about_record, "organisation": organisation})
        self.owners = {str(owner.organism_id): owner for owner, _ in owners}
        if len(owners) > 1:
            self.fields["organisation"].choices = [("", "None of them, or INTEVIA itself"),
                                                   *((str(owner.organism_id), name) for owner, name in owners)]
        else:
            # With one organisation, or none, there is nothing to choose: the request carries the one, or none.
            del self.fields["organisation"]


@personal_response
@login_required(login_url="login")
@require_http_methods(["GET", "HEAD"])
def index(request):
    """Your requests to Support, newest first."""
    from core import privacy_office_pages
    rows = [_row(one) for one in support.mine(request.intevia_identity)]
    office = privacy_office_pages.standing(request.intevia_identity)
    return render(request, "core/support_requests.html", {
        "rows": rows, "ask_url": reverse("support_ask"), "removal_url": reverse("support_removal"), "up_url": reverse("f0-you"), "crumbs": _crumbs(), **office})


@personal_response
@login_required(login_url="login")
@require_http_methods(["GET", "HEAD", "POST"])
def ask(request):
    """The form: a problem, a question or a suggestion, sent to INTEVIA Support."""
    me = request.intevia_identity
    owners = support.organisations(me)
    named = {str(owner.organism_id): name for owner, name in owners}
    posting = request.method == "POST"
    source = request.POST if posting else request.GET
    came_from = source.get("came_from" if posting else "from", "")
    came_from = came_from if support.PLACES.get(came_from) else ""
    # An announcement's own reference, or the reference of the very time a voting rule was refused (support.fault_for).
    about_record = source.get("about_record" if posting else "about", "")[:64] if came_from in ("announcement", "voting", "vote", "vote_confirm") else ""
    about_org = source.get("organisation" if posting else "org", "")
    announcement, refusal, proof = None, "", ""
    if came_from == "announcement":
        from core.announcements import source as announcement_source
        announcement = announcement_source(about_record)
        about_record = str(announcement.reference)
        if posting:
            try:
                origin = signing.loads(source.get("origin", ""), salt="support.announcement")
            except signing.BadSignature:
                return _missing(request)
            if origin[:3] != [me.pk, about_record, source.get("key")]:
                return _missing(request)
            about_org = origin[3]
            proof = source["origin"]
        elif about_org == "intevia":
            about_org = ""
        elif not about_org and len(named) == 1:
            about_org = next(iter(named))
        if about_org and about_org not in named:
            refusal = "Your organisation has changed. Nothing was sent. Choose an organisation again."
    else:
        if posting and source.get("origin"):
            return _missing(request)
        about_org = about_org if about_org in named else (next(iter(named)) if len(named) == 1 else "")
    form = AskForm(request.POST if posting else None, owners, organisation=about_org, came_from=came_from,
                   about_record=about_record)
    if announcement:
        form.fields.pop("organisation", None)
        form.initial.update(kind="QUESTION", about=announcement.title[:support.ABOUT_LENGTH])
        if not posting:
            proof = signing.dumps([me.pk, about_record, str(form.initial["key"]), about_org],
                                  salt="support.announcement")
    elif not posting and request.GET.get("kind") in dict(KINDS):
        form.initial["kind"] = request.GET["kind"]
    if refusal:
        return render(request, "core/news/changed.html", dict(item=announcement), status=409)
    if posting and form.is_valid():
        said = form.cleaned_data
        chosen = said.get("organisation", about_org) if "organisation" in form.fields else about_org
        try:
            within_limit(request, me, said["key"])
            made = support.ask(me, key=said["key"], kind=said["kind"], about=said["about"], words=said["words"],
                               organisation=form.owners.get(chosen), came_from=came_from, about_record=about_record)
            return HttpResponseRedirect(reverse("support_request", args=[made.request_uuid]) + "?sent=1")
        except support.Refused as said_no:
            refusal = str(said_no)
    elif posting and "key" in form.errors:
        # The form's own hidden key is spoiled, which no field on the page can show.
        refusal = "This could not be sent. Nothing was sent. Open the page again and try once more."
    place = support.PLACES.get(came_from, "")
    return render(request, "core/support_ask.html", {
        "form": form, "refusal": refusal, "action": reverse("support_ask"), "nobody": support.NOBODY if support.nobody_yet() else (),
        "told": support.fault_for(came_from, form.owners.get(about_org), about_record) is not None,
        "came_from": ", ".join(part for part in (place, named.get(about_org, "")) if part) if place else "",
        "vote_reference": support.vote_reference(about_record) if came_from in ("vote", "vote_confirm") else "",
        "origin": proof, "one_organisation": named.get(about_org, "") if announcement or len(named) == 1 else "",
        "up_url": reverse("support_requests"), "crumbs": _crumbs(("Your requests to Support", reverse("support_requests")))},
        status=400 if posting else 200)  # A POST that reaches here was not accepted.


@personal_response
@login_required(login_url="login")
@require_http_methods(["GET", "HEAD", "POST"])
def request_page(request, request_uuid):
    """One request of the person's own: where it stands, what has been said, and a box to add to it."""
    me = request.intevia_identity
    one = support.one_of_mine(me, request_uuid)
    if one is None:
        return _missing(request)
    if one.kind == "REMOVAL":
        # A request to remove personal data has its own page (F7), at this same address.
        from core import removal_pages
        return removal_pages.person(request, one, _timed, _crumbs(("Your requests to Support", reverse("support_requests"))))
    refusal, words = "", ""
    if request.method == "POST":
        words = request.POST.get("words", "")
        try:
            if request.POST.get("act") == "close":
                support.close(me, one)
                return HttpResponseRedirect(reverse("support_request", args=[one.request_uuid]) + "?closed=1")
            if request.POST.get("act") in ("let-look", "stop-look"):
                _look_act(me, one, request.POST)
                return HttpResponseRedirect(reverse("support_request", args=[one.request_uuid]) + "?look=1")
            support.add(me, one, key=forms.UUIDField().clean(request.POST.get("key", "")), words=words)
            return HttpResponseRedirect(reverse("support_request", args=[one.request_uuid]) + "?added=1#said")
        except forms.ValidationError:
            refusal = "This could not be sent. Nothing was sent. Open the page again and try once more."
        except support.Refused as said_no:
            refusal = str(said_no)
    owner = one.living_organism
    name = dict((found.pk, label) for found, label in support.organisations(me)).get(owner.pk, "") if owner else ""
    open_now = one.status in (support.Status.NOT_TAKEN, support.Status.TAKEN)
    notice = ""
    if request.method != "POST":
        notice = ("Your request has been sent, and is kept." if request.GET.get("sent") and support.nobody_yet(one.kind)
                  else "Your request has been sent to the INTEVIA Privacy Coordinator." if request.GET.get("sent") and one.kind == "REMOVAL"
                  else "Your flag and this law's words are kept, for the INTEVIA Support team to read." if request.GET.get("flagged") and support.nobody_yet(one.kind)
                  else "Your flag and this law's words have been sent to INTEVIA Support." if request.GET.get("flagged")
                  else "Your request has been sent to INTEVIA Support." if request.GET.get("sent")
                  else "Your words have been added." if request.GET.get("added")
                  else "You have closed this request." if request.GET.get("closed") else "")
    now = support._now()
    one.refresh_from_db()
    return render(request, "core/support_request.html", {
        "look_card": _look_card(me, one, reverse("support_request", args=[one.request_uuid]), now, request),
        "request_row": _row(one, now), "organisation_name": name, "stands": support.stands(one),
        "said": _timed(support.said(one, me), now), "open": open_now, "refusal": refusal, "notice": notice, "words": words,
        "key": uuid4(), "action": reverse("support_request", args=[one.request_uuid]), "ask_url": reverse("support_ask"),
        "up_url": reverse("support_requests"), "crumbs": _crumbs(("Your requests to Support", reverse("support_requests")))},
        status=400 if refusal else 200)


def pages_url(look, page, record=""):
    """The address of one of Support's pages of a look. It sits under the team's own request."""
    circle = next((found for name, found in support.team_circles().items()
                   if found is not None and support.in_list(found, look.request)), None)
    if circle is None:
        return ""
    return reverse("support_look_page", args=[circle.parent_organism.organism_id, circle.circle_uuid,
                                              look.request.request_uuid, page]) + (f"?record={record}" if record else "")


@personal_response
@login_required(login_url="login")
@require_http_methods(["GET", "HEAD"])
def look_page(request, org, circle, request_uuid, page):
    """One of Support's pages of an organisation, read alone. The check and the page's line are one act with the
    drawing (support_look.read). Anybody without an open look for this request is told the page is not there."""
    from core import support_look, support_look_pages
    me = request.intevia_identity
    found = _team(request, org, circle)
    one = support.one_for_team(me, found, request_uuid) if found is not None else None
    look = support_look.current(one) if one is not None else None
    record = request.GET.get("record", "")[:64]
    if look is None or page not in support_look_pages.PAGES:
        return _missing(request)
    try:
        look, shown = support_look.read(me, look.look_uuid, page,
                                        lambda held: support_look_pages.draw(page, held, record), record=record)
    except (support_look.Unavailable, LookupError):
        return _missing(request)
    here = lambda other, more="": reverse("support_look_page", args=[org, circle, request_uuid, other]) + more
    if page == "laws":
        for row in shown["laws"]:
            row["url"] = here("law", f"?record={row['binding']}")
    start = here("organisation")
    request_url = reverse("support_team_request", args=[org, circle, request_uuid])
    name = support_look.organisation_name(look.living_organism)
    first = page == "organisation"
    return render(request, "core/support_look_page.html", {
        "library_org": org, "page": page, "shown": shown, "look": support_look.notice(look),
        "heading": name if first else support_look_pages.PAGES[page],
        "pages": [(label, here(key)) for key, label in support_look_pages.PAGES.items() if key not in ("organisation", "law")],
        "crumbs": [("INTEVIA Support", reverse("support_team", args=[org, circle])), (one.about, request_url),
                   *([] if first else [(name, start)])],
        "parent": one.about if first else name, "parent_url": request_url if first else start,
        "back_url": request_url if first else (here("laws") if page == "law" else start),
        "back_label": "Back to the request" if first else ("Back to its laws" if page == "law" else "Back to " + name)})


@personal_response
@login_required(login_url="login")
@require_http_methods(["GET", "HEAD"])
def organisation_looks(request, org):
    """"What INTEVIA has read here": the organisation's own record, as the path here. Every member can read it."""
    from django.db import transaction

    from core import support_look
    from core.paging import page_list
    from src.intevia.services import member_navigation as navigation
    try:
        with transaction.atomic():
            directory = navigation.member_navigation(credential=request.user, organism_uuid=org, include_settings_link=True)
    except navigation.NavigationUnavailable:
        return _missing(request)
    owner = models.LivingOrganism.objects.get(organism_id=org)
    home = reverse("organisation_home", args=[org])
    board = next((row["circle_uuid"] for row in directory["circles"] if row["kind"] == "GOVERNANCE"), None)
    # A link is given only to a page of the organisation's own that this member is offered elsewhere.
    links = {"organisation": home, "laws": reverse("organisation_laws", args=[org]),
             "law": lambda binding, version: reverse("organisation_law_version", args=[org, binding, version])}
    if board is not None:
        links["board"] = reverse("circle_page", args=[org, board])
    if directory.get("show_settings"):
        links["voting"] = reverse("voting_rules", args=[org])
    paging = page_list(support_look.opened_path(owner, links), request.GET, page_key="page", size_key="size",
                       anchor="support-looks", label="entries")
    name = support_look.organisation_name(owner)
    return render(request, "core/organisation_support_looks.html", {
        "organisation": directory["organisation"], "library_org": org, "organisation_name": name, "home_url": home,
        "crumbs": [(directory["organisation"]["short_label"], home)], "paging": paging,
        "first": paging["start"] + 1, "last": paging["start"] + len(paging["rows"])})


def _unnamed(one, said):
    """On a flag about a law, the person who flagged is not named to Support."""
    if one.kind != "LAW_FLAG":
        return said
    return [line if line["mine"] else line | {"who": "The member who flagged"} for line in said]


def _team_look(one, now, request):
    """What the team is told about looking at the organisation this request is about. None where it names none."""
    from core import support_look
    if one.living_organism_id is None or one.kind not in support.ASKED:
        return None
    try:
        look = support_look.current(one, now)
        name = support_look.organisation_name(one.living_organism)
    except Exception as unread:
        logging.getLogger("intevia.support").error("Let Support look could not be read (%s).", type(unread).__name__)
        return None
    give = request.build_absolute_uri(reverse("support_look_let", args=[one.request_uuid]))
    if look is None:
        return {"open": False, "organisation": name, "give_url": give,
                "can_ask": one.status in support_look.OPEN_STATES}
    return {"open": True, "organisation": name} | support_look.notice(look) | {"pages_url": pages_url(look, "organisation")}


def _look_act(me, one, posted):
    """The two presses of "Let Support look": an Organisation Coordinator lets Support in, or stops it."""
    from core import support_look
    if posted.get("act") == "let-look":
        support_look.let_in(me, one, key=forms.UUIDField().clean(posted.get("look", "")))
        return
    look = support_look.current(one)
    if look is None:
        raise support.Refused(support_look.NOT_LOOKING)
    support_look.stop(me, look)


def _look_card(me, one, action, now, request=None):
    """The card of "Let Support look" for this person on this request, with its addresses. The page stands without it."""
    from core import support_look
    try:
        card = support_look.card(me, one, now)
    except Exception as unread:
        logging.getLogger("intevia.support").error("Let Support look could not be read (%s).", type(unread).__name__)
        return None
    if card is not None:
        card["action"] = action
        give = reverse("support_look_let", args=[one.request_uuid])
        card["give_url"] = request.build_absolute_uri(give) if request is not None else give
        if card["state"] == "open":
            card["pages_url"] = reverse("organisation_support_looks", args=[one.living_organism.organism_id])
    return card


@personal_response
@login_required(login_url="login")
@require_http_methods(["GET", "HEAD", "POST"])
def look_let(request, request_uuid):
    """An Organisation Coordinator lets Support look, or stops it, for a request about their organisation that
    somebody else sent. Anybody else is told the page is not there."""
    from core import support_look
    me = request.intevia_identity
    one = support_look.for_coordinator(me, request_uuid)
    if one is None:
        return _missing(request)
    here = reverse("support_look_let", args=[one.request_uuid])
    refusal = ""
    if request.method == "POST":
        try:
            _look_act(me, one, request.POST)
            return HttpResponseRedirect(here + ("?let=1" if request.POST.get("act") == "let-look" else "?stopped=1"))
        except forms.ValidationError:
            refusal = "This could not be done. Nothing was changed. Open the page again and try once more."
        except support.Refused as said_no:
            refusal = str(said_no)
    one.refresh_from_db()
    name = support_look.organisation_name(one.living_organism)
    home = reverse("organisation_home", args=[one.living_organism.organism_id])
    return render(request, "core/support_look_let.html", {
        "organisation_name": name, "number": one.number, "home_url": home, "back_label": "Back to " + name,
        "crumbs": [(name, home)], "refusal": refusal, "card": _look_card(me, one, here, support._now(), request),
        "notice": "" if request.method == "POST" else "Support can now look." if request.GET.get("let")
        else "Support can no longer look." if request.GET.get("stopped") else ""}, status=400 if refusal else 200)


# The team's pages (box S2, direction 163). They sit in INTEVIA's own organisation, on the Circle that answers.
# A person who is not on that team is told the page is not there.

TEAM_TAGS = {"NOT_TAKEN": "neutral", "TAKEN": "neutral", "CLOSED": "ok", "KEPT": "ok"}


def _team(request, org, circle):
    """Give back the Circle where it is in this organisation and the reader is on its team, else None."""
    found = models.Circle.objects.filter(circle_uuid=circle, parent_organism__organism_id=org).select_related(
        "parent_organism").first()
    if found is not None and support.team_name(found) == support.PRIVACY_HOME:
        from core import privacy_office
        privacy_office.lock_root()
    return found if found is not None and support.on_team(request.intevia_identity, found) else None


def _owners(rows):
    """Give back the name of each organisation that these requests are about, by its key."""
    from src.intevia.services import _record_names
    from django.db import transaction
    wanted = {one.living_organism_id for one in rows if one.living_organism_id}
    with transaction.atomic():
        at = support._now()
        return {owner: _record_names.full_name_and_short_label(owner_id=owner, cut=at)[0] for owner in wanted}


def _team_row(one, org, circle, names, owners, now):
    """Give back one request as the team's list shows it. The person who flagged a law reads "A member".
    ``late`` goes by the last day and the status alone, so a request to remove data that was granted and not yet
    carried out can be late too."""
    # The person who flagged a law is not named to Support (question 54).
    by = "INTEVIA itself" if one.sender_id is None else "A member" if one.kind == "LAW_FLAG" else names.get(one.sender_id, "A member")
    return {"about": one.about, "kind": one.get_kind_display(), "number": one.number, "tier": one.get_tier_display(),
            "by": ", ".join(part for part in (by, owners.get(one.living_organism_id, "")) if part),
            "when": _when(one.created_at, now), "status": one.get_status_display(), "state": one.status,
            "tag": TEAM_TAGS[one.status], "taken_by": names.get(one.taken_by_id, ""),
            "last_day": support.last_day(one), "late": bool(support.last_day(one)) and one.status in ("NOT_TAKEN", "TAKEN")
            and now.date() > support.last_day(one),
            "came_from": " ".join(part for part in (support.PLACES.get(one.came_from, ""), one.about_record) if part),
            "fault": (support.fault_shown(one.fault, now) or {}).get("line", "") if one.kind == "FAULT" and one.fault else "",
            "url": reverse("support_team_request", args=[org, circle, one.request_uuid])}


def _fault(one, org, circle, now, team):
    """The fault's own panel: on the fault's request, its count and facts; on a person's request joined to one, a link to it."""
    if one.fault is None:
        return None
    shown = support.fault_shown(one.fault, now)
    if shown is None:
        return None
    # A request's subject and its link are shown to a team whose own list holds that request, and to no other, in
    # both directions (direction 183): `team` is the team's own Circle, and the view has checked the reader is on it.
    own = models.SupportRequest.objects.filter(fault=one.fault, kind="FAULT").first()
    shown["own"] = one.kind == "FAULT"
    if not shown["own"] and (own is None or not support.in_list(team, own)):
        return {"own": False, "elsewhere": True}
    shown["url"] = reverse("support_team_request", args=[org, circle, own.request_uuid]) if own else ""
    shown["title"] = one.fault.title
    held = [other for other in shown["joined"] if support.in_list(team, other)]
    shown["joined_elsewhere"] = len(shown["joined"]) - len(held)
    shown["joined"] = [{"about": other.about, "url": reverse("support_team_request", args=[org, circle, other.request_uuid])}
                       for other in held]
    return shown


@personal_response
@login_required(login_url="login")
@require_http_methods(["GET", "HEAD"])
@transaction.atomic
def team(request, org, circle):
    """The Circle's list of requests: nobody has taken these, being looked at, closed."""
    from core import service_projects
    found = _team(request, org, circle)
    if found is None:
        return _missing(request)
    rows, now = support.for_team(found), support._now()
    if support.team_name(found) == support.PRIVACY_HOME:
        rows = [row for row in rows if row.sender_id != request.intevia_identity.pk]
    names = service_projects.names([person for one in rows for person in (one.sender_id, one.taken_by_id)])
    owners = _owners(rows)
    shown = [_team_row(one, org, circle, names, owners, now) for one in rows]
    closed = [row for row in shown if row["state"] in ("CLOSED", "KEPT")]
    name = support.team_name(found)
    return render(request, "core/support_team.html", {
        "library_org": org, "team": name, "heading": support.HEADINGS[name], "intro": support.INTROS[name],
        "figures": support.figures(now) if name == support.SUPPORT_CIRCLE else None, "untaken": [row for row in shown if row["state"] == "NOT_TAKEN"],
        "taken": [row for row in shown if row["state"] == "TAKEN"], "closed": closed if request.GET.get("closed") else [],
        "closed_count": len(closed), "closed_url": reverse("support_team", args=[org, circle]) + "?closed=1#closed",
        "up_url": reverse("circle_page", args=[org, circle]),
        "crumbs": [("INTEVIA", reverse("organisation_home", args=[org])), (name, reverse("circle_page", args=[org, circle]))]})


@personal_response
@login_required(login_url="login")
@require_http_methods(["GET", "HEAD", "POST"])
def team_request(request, org, circle, request_uuid):
    """One request as the team sees it: everything said, and the presses that take, answer, close and reopen it."""
    from core import service_projects
    me, found = request.intevia_identity, _team(request, org, circle)
    one = support.one_for_team(me, found, request_uuid) if found is not None else None
    if one is None:
        return _missing(request)
    here = reverse("support_team_request", args=[org, circle, request_uuid])
    if one.kind == "REMOVAL":
        if not support.is_privacy_coordinator(me):
            return _missing(request)
        # A request to remove personal data has the Privacy Coordinator's own page (F6), at this same address.
        from core import removal_pages
        team_name = support.team_name(found)
        return removal_pages.coordinator(request, one, here, reverse("support_team", args=[org, circle]), [
            ("INTEVIA", reverse("organisation_home", args=[org])), (team_name, reverse("circle_page", args=[org, circle]))], _timed)
    refusal, words = "", ""
    if request.method == "POST":
        act, words = request.POST.get("act", ""), request.POST.get("words", "")
        try:
            if act == "take":
                support.take(me, one)
            elif act in ("work", "rest"):
                support.work(me, one, start=act == "work")
            elif act == "close":
                support.close(me, one, why=request.POST.get("why", ""))
            elif act == "reopen":
                support.reopen(me, one, why=request.POST.get("why", ""))
            elif act in support.MOVES:
                support.move(me, one, to=support.MOVES[act], why=request.POST.get("why", ""))
            else:
                support.reply(me, one, key=forms.UUIDField().clean(request.POST.get("key", "")), words=words,
                              shown=request.POST.get("note") != "1")
            return HttpResponseRedirect(here + "#said")
        except forms.ValidationError:
            refusal = "This could not be sent. Nothing was sent. Open the page again and try once more."
        except support.Refused as said_no:
            refusal = str(said_no)
        one = support.one_for_team(me, found, request_uuid)
        if one is None:  # It has moved to a tier this Circle's list does not show.
            return HttpResponseRedirect(reverse("support_team", args=[org, circle]))
    now = support._now()
    names = service_projects.names([one.sender_id, one.taken_by_id])
    name = support.team_name(found)
    return render(request, "core/support_team_request.html", {
        "library_org": org, "team": name, "heading": support.HEADINGS[name], "row": _team_row(one, org, circle, names, _owners([one]), now),
        "fault": _fault(one, org, circle, now, found), "look": _team_look(one, now, request),
        "flag_url": reverse("law_flag_team", args=[org, circle, request_uuid]) if one.kind == "LAW_FLAG" and one.status in ("NOT_TAKEN", "TAKEN") else "",
        "said": _timed(_unnamed(one, support.team_said(one)), now),
        # A flag's opening names no person: Support reads "A member", not "INTEVIA".
        "moves": [row | {"who": "A member"} if one.kind == "LAW_FLAG" and row["words"].startswith("Opened at") else row
                  for row in support.moves_shown(one, now)],
        "open": one.status in ("NOT_TAKEN", "TAKEN"), "untaken": one.status == "NOT_TAKEN",
        "mine": one.taken_by_id == me.pk, "working": support.working(one, me),
        "ways": support.ways(one) if one.status == "TAKEN" else [],
        "refusal": refusal, "words": words, "key": uuid4(), "action": here,
        "up_url": reverse("support_team", args=[org, circle]),
        "crumbs": [("INTEVIA", reverse("organisation_home", args=[org])), (name, reverse("circle_page", args=[org, circle])),
                   (support.HEADINGS[name], reverse("support_team", args=[org, circle]))]},
        status=400 if refusal else 200)


@personal_response
@login_required(login_url="login")
@require_http_methods(["GET", "HEAD", "POST"])
def removal(request):
    """Ask for your personal data to be removed. The request goes to the INTEVIA Privacy Coordinator and to nobody else."""
    me = request.intevia_identity
    waiting = support.open_removal(me)
    if waiting is not None:
        return HttpResponseRedirect(reverse("support_request", args=[waiting.request_uuid]))
    refusal, words = "", ""
    if request.method == "POST":
        words = request.POST.get("words", "")
        try:
            made = support.ask_removal(me, key=forms.UUIDField().clean(request.POST.get("key", "")), words=words)
            return HttpResponseRedirect(reverse("support_request", args=[made.request_uuid]) + "?sent=1")
        except forms.ValidationError:
            refusal = "This could not be sent. Nothing was sent. Open the page again and try once more."
        except support.Refused as said_no:
            refusal = str(said_no)
    would = models.SupportRequest(kind="REMOVAL", created_at=support._now())
    from core import removal as removals
    return render(request, "core/support_removal.html", {
        "refusal": refusal, "words": words, "key": uuid4(), "action": reverse("support_removal"),
        "closes": removals.closes(request.intevia_identity), "has_address": support.has_address(request.intevia_identity),
        "no_email": support.no_email(request.intevia_identity),
        "was_trustee": (was_trustee := removals.was_trustee(request.intevia_identity)),
        "stays_unread": removals.STAYS_UNREAD if was_trustee is None else [],
        "last_day": support.last_day(would), "nobody": support.NOBODY_PRIVACY[0] if support.nobody_yet("REMOVAL") else "",
        "up_url": reverse("support_requests"),
        "crumbs": _crumbs(("Your requests to Support", reverse("support_requests")))}, status=400 if refusal else 200)

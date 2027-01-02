"""Add a Policy the organisation already has, before its Board is open.

The Organisation Coordinator records it with the three acts main already has: draft,
publish, adopt (as core/founding/governing_document.py does for the Article). No vote is
asked, because the organisation agreed the Policy before it came to INTEVIA. The family
and the date it was agreed are kept beside the Policy, never in its words (migration 0191).
"""
import logging
import re
from uuid import uuid4, uuid5

from django import forms as django_forms
from django.contrib.auth.decorators import login_required
from django.db import DatabaseError, IntegrityError, transaction
from django.http import HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.http import require_http_methods

from core import discussion_forms as forms
from core.cache import personal_response
from src.intevia.services import discussion, first_laws, law_acts, library_policy, member_navigation, voting_policy
from src.intevia.services.clock import database_now
from src.intevia.services.person_names import shown_name

log = logging.getLogger(__name__)

FAMILIES = {
    "CORE": ("Core", "What are we here to do, and for whom?",
             ("mission", "purpose", "vision", "values", "beneficiar", "outcome", "serve", "aims", "objects")),
    "GOVERNANCE": ("Governance", "Who may decide, and how do we hold ourselves accountable?",
                   ("board", "trustee", "committee", "chair", "conflict", "election", "delegat", "meeting",
                    "quorum", "accountab", "member", "decision")),
    "MANAGEMENT": ("Management", "What direction have we given the people doing the work?",
                   ("reserves", "financ", "safeguard", "volunteer", "staff", "expenses", "data", "complaint",
                    "health and safety", "communicat", "procure", "risk", "spending", "fundrais")),
}
TWO_JOBS = "If it truly does two jobs, two Policies may be clearer."
NOT_OPEN = "Your Board is not open yet, so you record the Policies your organisation has already agreed."
NO_BOARD = "Your organisation has no Board, so its Organisation Coordinator decides its Policies and records them here."
FAILURE = "We could not record this Policy. Nothing was recorded. Please try again."
MEMBERS = "Voting is on. Put this Policy to the members."
MEMBERS_DECIDE = "Your Board is closed and voting is on, so your members decide a new Policy."
HELD = "The active GOVERNANCE Circle holds Policy. Put this act to the Board."
OPEN = ("Your Board is open, so a new Policy is written here and sent to the Board. "
        "It comes into force only if the Board adopts it.")
NOT_SENT = "We could not send this Policy to the Board. Nothing was recorded. Please try again."
# The road the check page showed (direction 201, box 2): recorded as already agreed, or sent to the Board.
ALREADY_AGREED, TO_THE_BOARD = "ALREADY_AGREED", "TO_THE_BOARD"
BOARD_OPENED = "Your Board opened while you were on this page."
BOARD_CLOSED = "Your Board closed while you were on this page."
KEPT_NOT_IN_FORCE = ("We could not finish recording this Policy. Its first words are kept, and it is not yet in force. "
                     "Press Record this Policy again to finish.")
NOT_FINISHED = "We could not finish this just now. What was kept before is still kept. Please press again."


def suggest(title, wording):
    """The family the words point to, and a second one when the two are close."""
    def count(word, text):
        return len(re.findall(r"\b" + re.escape(word), text.lower()))

    scores = {key: sum(3 * count(word, title) + count(word, wording) for word in words)
              for key, (_, _, words) in FAMILIES.items()}
    first, second = sorted(scores, key=lambda key: -scores[key])[:2]
    if not scores[first]:
        return []
    return [first, second] if scores[second] and scores[first] - scores[second] <= 1 else [first]


def standing(credential, org):
    """None unless this reader may record a Policy now; otherwise whether the organisation has a Board."""
    rows = discussion._rows("""
        SELECT EXISTS(SELECT FROM public.core_circle c WHERE c.parent_organism_id=lo.id AND c.kind='GOVERNANCE') AS board,
               public.cq3_policy_problem(lo.id,NULL,'COORDINATOR_ROUTE',public.intevia_clock_statement(),
                                         public.intevia_clock_statement()) AS problem,
               public.lib_policy_source(lo.id,i.id,'COORDINATOR_ROUTE',public.intevia_clock_statement(),
                                        public.intevia_clock_statement()) IS NOT NULL AS coordinator
          FROM public.core_livingorganism lo, public.core_identity i
         WHERE lo.organism_id=%s AND i.credential_id=%s AND NOT lo.platform_root""", [org, credential.pk])
    if not rows or not rows[0]["coordinator"] or rows[0]["problem"] not in (None, HELD):
        return None
    return {"board": rows[0]["board"], "open": rows[0]["problem"] == HELD}


def _members_decide(credential, org):
    """Whether the members have stood their Board down with voting on, for a holder of the Organisation Coordinator's office."""
    return discussion._rows("""
        SELECT EXISTS(SELECT FROM public.core_livingorganism lo, public.core_identity i
                       WHERE lo.organism_id=%s AND i.credential_id=%s AND NOT lo.platform_root
                         AND public.cq3_policy_problem(lo.id,NULL,'COORDINATOR_ROUTE',public.intevia_clock_statement(),
                                                       public.intevia_clock_statement())=%s
                         AND public.circle_lo_office(lo.id,i.id,public.intevia_clock_statement(),
                                                     public.intevia_clock_statement()) IS NOT NULL) AS yes""",
                            [org, credential.pk, MEMBERS])[0]["yes"]


def board_place(credential, org):
    """The Board's Circle and the category a Topic may be started in, or None for this reader."""
    try:
        directory = member_navigation.member_navigation(credential=credential, organism_uuid=org)
        board = next((c for c in directory["circles"] if c["kind"] == "GOVERNANCE"), None)
        if board is None:
            return None
        rows = [row for row in forms._board_listing(credential, org, board["circle_uuid"], governance_only=True)[
            "categories"] if row["can_start_topic"]]
    except (discussion.DiscussionUnavailable, member_navigation.NavigationUnavailable):
        return None
    if not rows:
        return None
    category = next((row for row in rows if row["functional_code"] == "DISCUSSION"), rows[0])
    return board["circle_uuid"], category["category_uuid"]


def asking_place(credential, org):
    """As board_place, and for an Organisation Coordinator without a seat the place the database's rule 0304 gives them.

    Only a page that starts an allowed prepared Board vote asks here. Other callers keep board_place."""
    from core import board_seats, models
    place = board_place(credential, org)
    person = None if place else models.Identity.objects.filter(credential=credential).first()
    return place or (board_seats.asking_place(org, person) if person else None)


class PolicyForm(django_forms.Form):
    title = django_forms.CharField(max_length=90, label="Policy title")
    agreed_by = django_forms.ChoiceField(
        label="Who agreed it?", choices=[(key, words[0].upper() + words[1:]) for key, words in
                                         library_policy.AGREED_BY.items()])
    agreed_on = django_forms.DateField(
        required=False, label="When was it agreed?", widget=django_forms.DateInput(attrs={"type": "date"}),
        help_text="The date of the meeting or decision. Leave it empty if you do not know the date.")
    wording = django_forms.CharField(
        label="Wording", widget=django_forms.Textarea(attrs={"rows": 14}),
        help_text="Type it, or paste it from the document your organisation already has.")
    family = django_forms.ChoiceField(
        required=False, label="Which family does it belong to?", widget=django_forms.RadioSelect,
        choices=[(key, f"{name}: {question}") for key, (name, question, _) in FAMILIES.items()])
    key = django_forms.UUIDField(widget=django_forms.HiddenInput)

    def __init__(self, *args, writing=False, **kwargs):
        super().__init__(*args, **kwargs)
        self.writing = writing
        if writing:
            del self.fields["agreed_on"]
            del self.fields["agreed_by"]
            self.fields["wording"].help_text = "Write it here, or paste it from a document."

    def clean_agreed_on(self):
        from django.utils import timezone
        day = self.cleaned_data["agreed_on"]
        if day is None:
            return None
        if day > timezone.localdate(database_now()):
            raise django_forms.ValidationError("Give a date that has already passed.")
        return day


def content(data, person):
    """The Policy's recorded words: the title the person gave, then their wording, and nothing of INTEVIA's."""
    return f"{data['title'].strip()}\n\n{data['wording'].strip()}"


def record(credential, org, data, person):
    return first_laws.record(credential=credential, organism_uuid=org, key=data["key"], law_class="POLICY",
                             content=content(data, person), family=data["family"],
                             agreed_by=data.get("agreed_by"), agreed_on=data.get("agreed_on"))


@login_required(login_url="login")
@require_http_methods(["POST"])
def again(request, org, reference):
    """Put a first version the Board did not adopt to the Board again, as a new Topic with the same words."""
    from src.intevia.services.organism_command_support import _lock_registered_organism

    board = None
    try:
        with transaction.atomic():
            # As in the other Board asks, take the actor and organisation before
            # reading what still waits. The press and the question are one turn.
            discussion._actor(request.user)
            _lock_registered_organism("default", org)
            place = standing(request.user, org)
            board = asking_place(request.user, org) if place and place["open"] else None
            rows = first_laws.proposed(org, reference) if board else []
            if not rows:
                return forms._unavailable(request, org, refused_submission=True)
            row = rows[0]
            if not _again_allowed(request.user, org, row):
                return forms._unavailable(request, org, refused_submission=True)
            if not row["at_vote"] and row["law_class"] == "POLICY" and voting_policy.wrote(org, row["content"]):
                # The Board has one voting Policy. Put again here, an old one could come into force beside the one in force
                # (direction 840). Its draft puts the same words again, as the first version or as the next.
                response = HttpResponseRedirect(reverse("voting_policy", args=[org]))
                response.status_code = 303
                return response
            if row["at_vote"] and row["vote"]:
                # A press beside the first, or after it, goes to the question already there.
                thread = row["vote"]["thread"]
            elif first_laws.can_put_again(row):
                words = f"{row['label']} {first_laws.AGAIN}"
                if row["law_class"] == "BYLAW":
                    # The vote shows a Policy's own text, and none for a Bylaw. The Topic carries what the Board read first.
                    said, made = first_laws.put_words(row["vote"]["thread"]), first_laws.question(org, reference)
                    if made and first_laws.says_it(org, reference, made["title"], said) is False:
                        said = made["words"]
                    words += "\n\n" + said
                thread = first_laws.put(
                    credential=request.user, organism_uuid=org, circle_uuid=board[0], category_uuid=board[1], key=uuid4(),
                    reference=reference, law_class=row["law_class"], content=row["content"],
                    heading=("Adopt: " + row["title"])[:90], markdown=words)
            else:
                return forms._unavailable(request, org, refused_submission=True)
    except (IntegrityError, DatabaseError, discussion.DiscussionRefused, discussion.DiscussionUnavailable) as refused:
        log.warning("Not put again. %s", type(refused).__name__)
        from core import outside_meeting
        if board and outside_meeting.meeting_only(org):
            return forms.refusal(request, "CQ_MEETING_ONLY")
        return forms._unavailable(request, org, refused_submission=True)
    response = HttpResponseRedirect(reverse("discussion_topic", args=(org, board[0], thread)) + "#vote")
    response.status_code = 303
    return response


def _again_allowed(credential, org, row):
    """Keep the wider route to questions the database permits a Coordinator without a seat to ask."""
    if board_place(credential, org):
        return True
    return row["law_class"] == "POLICY" or (
        row["law_class"] == "BYLAW" and bool(first_laws.question(org, row["reference"])))


def may_put_again(credential, org, row=None):
    """Offer another vote only where this person and this law may use the Board's asking place."""
    from core import outside_meeting
    place = standing(credential, org)
    return bool(place and place["open"] and asking_place(credential, org) and not outside_meeting.meeting_only(org)
                and (row is None or _again_allowed(credential, org, row)))


def _kept_words(before):
    """What an earlier press kept, as the page shows it."""
    title, _, wording = before["content"].partition("\n\n")
    return {"title": title, "paragraphs": [part.strip() for part in re.split(r"\n\s*\n", wording.strip()) if part.strip()],
            "family": FAMILIES[before["family"]][0] if before["family"] in FAMILIES else "",
            "agreed_by": library_policy.AGREED_BY.get(before["agreed_by"], ""), "agreed_on": before["agreed_on"]}


def _check_context(context, data, person):
    context.update(step="check", title=data["title"].strip(), family=FAMILIES[data["family"]][0] if data.get("family") in FAMILIES else "",
                   agreed_on=data.get("agreed_on"), person=person, own_document=library_policy.OWN_DOCUMENT,
                   agreed_by=library_policy.AGREED_BY.get(data.get("agreed_by"), ""),
                   paragraphs=[part.strip() for part in re.split(r"\n\s*\n", data["wording"].strip())])


def _opened(org, binding):
    response = HttpResponseRedirect(reverse("organisation_law_version", args=(org, binding, 1)))
    response.status_code = 303
    return response


def _own_names(key, credential, why):
    """Names for a new Policy, the same on every press by this person, so that a repeat makes no other. Two people
    who hold one page's key never share them."""
    return uuid5(key, f"{why}:{credential.pk}")


def _same(before, data, person):
    return (before["content"], before["agreed_by"], before["agreed_on"]) == (
        content(data, person), data.get("agreed_by"), data.get("agreed_on"))


def _already_recorded(request, org, context, before):
    """The press names a Policy already in force, with something else typed since. It stands as it was recorded."""
    context["stands"] = _kept_words(before) | {"url": reverse("organisation_law_version", args=(org, before["binding"], 1))}
    return render(request, "core/policy_add.html", context, status=409)


def _road_changed(request, org, context, checked, do, writing, members=False):
    """The Board opened, or closed, between the check and the press. Nothing is recorded. The page comes back on the
    road the person checked, with every word they typed, who agreed it and when, and says what will happen now."""
    form = PolicyForm(request.POST, writing=checked == TO_THE_BOARD)
    form.is_valid()
    # An earlier press may have kept these first words and stopped. The page then says so, and what is written as
    # a new Policy has its own names, so that it is never joined to the words already kept.
    key = form.cleaned_data.get("key")
    person = shown_name(request.intevia_identity.pk)
    before = first_laws.kept(credential=request.user, organism_uuid=org, key=key, law_class="POLICY") if key else None
    if before and before["mine"] and before["adopted"] and do in ("record", "finish") and form.is_valid():
        # An earlier press finished before the Board opened: the repeat opens the Policy that stands.
        if do == "finish" or (_same(before, form.cleaned_data, person) and before["family"] == form.cleaned_data["family"]):
            return _opened(org, before["binding"])
        _check_context(context, form.cleaned_data, person)
        context.update(form=form, road=checked, writing=False, board_open_now=writing)
        return _already_recorded(request, org, context, before)
    if before:
        if before["mine"] and not before["adopted"]:
            context["kept_before"] = _kept_words(before)
        form = PolicyForm({**request.POST.dict(), "key": str(_own_names(key, request.user, "written-as-new"))},
                          writing=checked == TO_THE_BOARD)
        form.is_valid()
    data = {name: form.cleaned_data.get(name, request.POST.get(name, "")) for name in ("title", "wording", "family", "agreed_by", "agreed_on")}
    _check_context(context, {**data, "title": data["title"] or "", "wording": data["wording"] or ""}, person)
    context.update(form=form, road=checked, writing=checked == TO_THE_BOARD, road_changed=BOARD_OPENED if writing else BOARD_CLOSED,
                   board_open_now=writing, members_decide=members,
                   heading="Write a Policy" if checked == TO_THE_BOARD else "Add a Policy you already have",
                   why=OPEN if writing and not context.get("meeting_only") else MEMBERS_DECIDE if members else context["why"])
    log.warning("Policy not recorded: the Board %s between the check and the press.", "opened" if writing else "closed")
    return render(request, "core/policy_add.html", context, status=409)


def _press(request, org, context, form, do):
    """Record a Policy as already agreed: once, and by the person who began it.

    A repeat opens the Policy that stands. Where an earlier press kept the first words and stopped before they were
    adopted, and the person has changed something since, there are two ways: finish it as it was, or start a new one
    with what is typed now. "Start a new one", and nothing else, makes a new one."""
    data, me = form.cleaned_data, request.user
    person = shown_name(request.intevia_identity.pk)
    if do == "fresh":
        data = {**data, "key": _own_names(data["key"], me, "start-a-new-one")}
        form = PolicyForm({**request.POST.dict(), "key": str(data["key"])})
        context["form"] = form
    _check_context(context, data, person)
    names = dict(credential=me, organism_uuid=org, key=data["key"], law_class="POLICY")
    before = first_laws.kept(**names)
    if before and not before["mine"]:
        context["begun_by_other"] = True
        return render(request, "core/policy_add.html", context, status=409)
    if before and not before["adopted"] and do != "finish" and _same(before, data, person) and before["family"] != data["family"]:
        if not first_laws.set_family(credential=me, resource_pk=before["resource"], family=data["family"]):
            before = first_laws.kept(**names)  # It came into force since it was read.
    if before and before["adopted"]:
        if do == "finish" or (_same(before, data, person) and before["family"] == data["family"]):
            return _opened(org, before["binding"])
        return _already_recorded(request, org, context, before)
    if do == "finish":
        if not before:
            return render(request, "core/policy_add.html", context)
    elif before and not _same(before, data, person):
        context["half"] = _kept_words(before)
        return render(request, "core/policy_add.html", context, status=409)
    try:
        if do == "finish":
            binding = first_laws.record(**names, content=before["content"], family=before["family"] or "",
                                        agreed_by=before["agreed_by"], agreed_on=before["agreed_on"])
        else:
            binding = record(me, org, data, person)
    except (library_policy.PolicyRefused, law_acts.LawUnavailable, DatabaseError) as refused:
        log.warning("Policy not recorded. %s", refused)
        # No page says that nothing was saved when something was.
        after = first_laws.kept(**names)
        if after and after["mine"] and after["adopted"]:
            # Another press of the same page finished first. It is recorded, and this page says so (direction 213).
            if do == "finish" or (_same(after, data, person) and after["family"] == data["family"]):
                return _opened(org, after["binding"])
            return _already_recorded(request, org, context, after)
        kept_only = after and after["mine"] and not after["adopted"]
        if do == "finish":
            context["problem"] = NOT_FINISHED
            if kept_only:
                context["half"] = _kept_words(after)
        else:
            context["problem"] = (KEPT_NOT_IN_FORCE if kept_only else
                                  str(refused) if isinstance(refused, library_policy.PolicyRefused) else FAILURE)
        return render(request, "core/policy_add.html", context, status=409)
    return _opened(org, binding)


def _went(org, circle, thread):
    response = HttpResponseRedirect(reverse("discussion_topic", args=(org, circle, thread)) + "#vote")
    response.status_code = 303
    return response


def _send_press(request, org, context, form, do, board, tried=False):
    """Send a new Policy to the Board: once, by the person who wrote it (direction 213).

    A repeat opens the vote that is there. Where the words or the family were changed after it was sent, nothing more
    is sent: the page says so, and gives the way to that vote, or a new Policy with what is typed now."""
    data, me = form.cleaned_data, request.user
    person = shown_name(request.intevia_identity.pk)
    if do == "fresh":
        data = {**data, "key": _own_names(data["key"], me, "start-a-new-one")}
        form = PolicyForm({**request.POST.dict(), "key": str(data["key"])}, writing=True)
        context["form"] = form
    _check_context(context, data, person)
    before = first_laws.kept(credential=me, organism_uuid=org, key=data["key"], law_class="POLICY")
    if before:
        context["board_open_now"] = True
        if not before["mine"]:
            context["begun_by_other"] = True
            return render(request, "core/policy_add.html", context, status=409)
        same = _same(before, data, person) and before["family"] == data["family"]
        if before["adopted"]:
            return _opened(org, before["binding"]) if same else _already_recorded(request, org, context, before)
        law = next(iter(first_laws.proposed(org, first_laws.reference("POLICY", data["key"]))), None)
        vote = law and law["vote"]
        if vote and law["at_vote"]:
            url = reverse("discussion_topic", args=(org, vote["circle"], vote["thread"])) + "#vote"
        else:
            url = reverse("law_proposed", args=(org, first_laws.reference("POLICY", data["key"])))
        if same:
            response = HttpResponseRedirect(url)
            response.status_code = 303
            return response
        from core import outside_meeting
        context["question_notice"] = outside_meeting.question_notice(vote["thread"]) if vote else ""
        context["sent"] = _kept_words(before) | {"url": url, "at_vote": bool(vote and law["at_vote"]),
                                                 "label": law["label"] if law else first_laws.PROPOSED}
        return render(request, "core/policy_add.html", context, status=409)
    if context.get("meeting_only"):
        return render(request, "core/policy_add.html", context, status=409)
    try:
        thread = first_laws.send(
            credential=me, organism_uuid=org, circle_uuid=board[0], category_uuid=board[1], key=data["key"],
            law_class="POLICY", content=content(data, person), family=data["family"],
            heading=("Adopt: " + data["title"].strip())[:90],
            markdown=f"A new {FAMILIES[data['family']][0]} Policy is put to the Board. Read it in the vote below.")
    except (library_policy.PolicyRefused, discussion.DiscussionRefused, DatabaseError) as refused:
        log.warning("Policy not sent. %s", refused)
        if not tried and first_laws.kept(credential=me, organism_uuid=org, key=data["key"], law_class="POLICY"):
            # Another press of the same page sent it first.
            return _send_press(request, org, context, form, "record", board, tried=True)
        context["problem"] = NOT_SENT
        return render(request, "core/policy_add.html", context, status=409)
    return _went(org, board[0], thread)


@personal_response
@login_required(login_url="login")
@require_http_methods(["GET", "HEAD", "POST"])
def add(request, org):
    posting = request.method == "POST"
    try:
        organisation = member_navigation.member_organisation_name(credential=request.user, organism_uuid=org)
        place = standing(request.user, org)
    except (discussion.DiscussionUnavailable, member_navigation.NavigationUnavailable):
        place = None
    do = request.POST.get("do") if posting else None
    members = False
    if place is None and do == "record" and request.POST.get("road") == TO_THE_BOARD:
        # The members can stand their Board down by a vote. The Coordinator who had checked a Policy for it keeps their words.
        members = _members_decide(request.user, org)
        place = {"board": True, "open": False} if members else None
    writing = bool(place and place["open"])
    board = asking_place(request.user, org) if writing else None
    if place is None or (writing and board is None):
        return forms._unavailable(request, org, refused_submission=posting)
    laws = reverse("organisation_laws", args=(org,))
    context = {"organisation": organisation, "home": reverse("organisation_home", args=(org,)), "laws": laws,
               "action": reverse("policy_add", args=(org,)), "why": OPEN if writing else NOT_OPEN if place["board"] else NO_BOARD,
               "step": "write", "two_jobs": TWO_JOBS, "writing": writing,
               "heading": "Write a Policy" if writing else "Add a Policy you already have"}
    if writing:
        from core import outside_meeting
        if outside_meeting.meeting_only(org):
            context["meeting_only"] = context["why"] = outside_meeting.only_words()
    # The check page carries the road it showed. If the Board has opened or closed since, the press records
    # nothing: the page comes back with every word the person typed, on the road they checked.
    road = TO_THE_BOARD if writing else ALREADY_AGREED
    checked = request.POST.get("road") if posting else None
    if checked not in (ALREADY_AGREED, TO_THE_BOARD):
        # A check page drawn before it carried its road: who agreed the Policy is asked on one road alone.
        checked = ALREADY_AGREED if "agreed_by" in request.POST else TO_THE_BOARD
    if do in ("record", "finish", "fresh") and checked != road:
        return _road_changed(request, org, context, checked, do, writing, members)
    context["road"] = road
    form = PolicyForm(request.POST, writing=writing) if posting else PolicyForm(initial={"key": uuid4()}, writing=writing)
    context["form"] = form
    if context.get("meeting_only"):
        # Resolve a previous successful press before refusing a new one.
        if do not in ("record", "fresh") or not form.is_valid() or not form.cleaned_data["family"]:
            return render(request, "core/policy_add.html", context, status=409 if posting else 200)
    if do in ("record", "finish", "fresh") and not writing and form.is_valid() and form.cleaned_data["family"]:
        return _press(request, org, context, form, do)
    if do in ("record", "fresh") and writing and form.is_valid() and form.cleaned_data["family"]:
        return _send_press(request, org, context, form, do, board)
    if do in ("finish", "fresh"):
        do = "check"
    if posting and form.is_valid() and do in ("family", "check", "record"):
        data = form.cleaned_data
        close = suggest(data["title"], data["wording"])
        context.update(close=[FAMILIES[key][0] for key in close], step="family")
        if do == "family" or not data["family"]:
            if not data["family"] and close:
                form = PolicyForm({**request.POST.dict(), "family": close[0]}, writing=writing)
                context["form"] = form
            if do != "family":
                context["problem"] = "Choose one family for this Policy."
        else:
            person = shown_name(request.intevia_identity.pk)
            context.update(step="check", title=data["title"].strip(), family=FAMILIES[data["family"]][0],
                           agreed_on=data.get("agreed_on"), person=person, own_document=library_policy.OWN_DOCUMENT,
                           agreed_by=library_policy.AGREED_BY.get(data.get("agreed_by"), ""),
                           paragraphs=[part.strip() for part in re.split(r"\n\s*\n", data["wording"].strip())])
    return render(request, "core/policy_add.html", context, status=400 if posting and form.errors else 200)

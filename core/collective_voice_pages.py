"""The pages of the Collective voice: the writer's page for a decision's reasons (directions 578 and 585)."""
from uuid import UUID, uuid4

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.dateparse import parse_datetime
from django.views.decorators.http import require_http_methods

from core.cache import personal_response
from core.vote_tests import outcome_word
from src.intevia.services import collective_voice, discussion, discussion_posts, member_navigation


def _sealed_refusal(thread, *values):
    from core import sealed_pages
    from src.intevia.services import sealed_motion
    return (sealed_pages.enabled() and (not values or any(v != sealed_motion.MARKER for v in values))
            and sealed_motion.find(thread=thread) is not None)


def _unavailable(request, org, *, typed=None):
    return render(request, "core/discussion_unavailable.html",
                  {"back_organisation": _back(request, org), "voice_typed": typed,
                   "refused_submission": request.method == "POST"}, status=404)


def _back(request, org):
    from core.discussion_pages import _back_organisation
    return _back_organisation(request.user, org)


def _typed_reasons(request):
    # The further lines and the date are given back only where they hold words.
    lines = [(label, request.POST.get(kind.lower(), "")) for kind, label in collective_voice.LINES + collective_voice.FURTHER]
    lines.append(("Look again on", request.POST.get("again_on", "")))
    return lines[:2] + [line for line in lines[2:] if line[1]]


def _uuid(value):
    try:
        return UUID(str(value))
    except ValueError:
        return None


@personal_response
@login_required(login_url="login")
@require_http_methods(["GET", "HEAD", "POST"])
def decision_reasons(request, org, circle, thread, result):
    scope = dict(credential=request.user, organism_uuid=org, circle_uuid=circle, thread_uuid=thread, result_uuid=result)
    try:
        found = collective_voice.draft(**scope)
    except discussion.DiscussionUnavailable:
        return _unavailable(request, org, typed=_typed_reasons(request) if request.method == "POST" else None)
    result_url = reverse("discussion_result", args=(org, circle, thread, result))
    now = found["versions"][0] if found["versions"] else None
    typed = {line["kind"]: line["words"] for line in now["lines"]} if now and not now["removed"] else {}
    wanted = collective_voice.lines_of(found["tier"])
    again_on = str(now["again_on"] or "") if now and not now["removed"] else ""
    problems, stale, key = {}, False, uuid4()
    if request.method == "POST" and request.POST.get("act") == "raise":
        try:
            collective_voice.raise_to_critical(**scope)
        except discussion.DiscussionUnavailable:
            return _unavailable(request, org)
        return redirect(reverse("decision_reasons", args=(org, circle, thread, result)))
    if request.method == "POST":
        typed = {kind: request.POST.get(kind.lower(), "") for kind, _ in wanted}
        if _sealed_refusal(thread, *typed.values()):
            return _unavailable(request, org)
        again_on = request.POST.get("again_on", "")
        key = _uuid(request.POST.get("request")) or key
        try:
            after = int(request.POST.get("after", ""))
        except ValueError:
            after = -1
        try:
            collective_voice.record(**scope, request_uuid=key, after=after, words=typed, again_on=again_on)
        except discussion.DiscussionUnavailable:
            return _unavailable(request, org, typed=_typed_reasons(request))
        except collective_voice.Refused as refused:
            problems = refused.problems
        except collective_voice.Stale:
            stale, key = True, uuid4()
        else:
            return redirect(result_url + "#collective-voice")
    record = found["record"]
    closed = record.get("closed_at") if record.get("ballot") is not None else None
    context = {
        "result_url": result_url, "request_key": key, "after": found["after"], "correcting": bool(now), "stale": stale,
        "fields": [{"kind": kind, "name": kind.lower(), "label": label, "words": typed.get(kind, ""),
                    "problem": problems.get(kind), "rows": {"DECIDED": 3, "WHY": 8}.get(kind, 5)}
                   for kind, label in wanted],
        "critical": collective_voice.how_critical(found["critical"]), "again_on": again_on,
        "looked": collective_voice.looked(result), "again_problem": problems.get("AGAIN_ON"), "may_raise": found["may_raise"],
        "counted": collective_voice.counted(found["critical"]),
        "outcome_word": outcome_word(record["count"]["kind"]) if record.get("count") else None,
        "voting_closed": parse_datetime(closed) if isinstance(closed, str) else closed,
        "action": reverse("decision_reasons", args=(org, circle, thread, result)), "library_org": org,
        "thoughts": found["thoughts"],
    }
    try:
        nav = member_navigation.member_navigation(credential=request.user, organism_uuid=org, circle_uuid=circle,
                                                  include_offices=False)
        context.update(organisation=nav["organisation"],
                       circle=next((row for row in nav["circles"] if row["circle_uuid"] == circle), None))
    except member_navigation.NavigationUnavailable:
        pass
    try:
        detail = discussion_posts.read_thread(credential=request.user, organism_uuid=org, circle_uuid=circle, thread_uuid=thread)
    except discussion.DiscussionUnavailable:
        detail = None
    if detail and detail["topic"]["title"] is not None:
        from core import vote_words
        context["topic_url"] = reverse("discussion_topic", args=(org, circle, thread))
        context["topic_title"] = vote_words.title(vote_words.attached(thread), detail["topic"]["title"])
    return render(request, "core/decision_reasons.html", context, status=400 if problems or stale else 200)


def on_result(request, org, circle, thread, result, context):
    """Put the Collective voice and the path here on the decision's page. The page has admitted its reader."""
    voice = collective_voice.for_page(result)
    if voice is None:
        return
    if collective_voice.standing(request.user, result) is not None:
        voice["write_url"] = reverse("decision_reasons", args=(org, circle, thread, result))
    context["voice"] = voice
    critical = voice["critical"]
    times = context.get("times") or {}
    rows = collective_voice.path_rows(voice["versions"])
    for row, version in zip(rows, voice["versions"]):
        row["link"] = {"url": reverse("voice_record_check", args=(org, circle, thread, result, version["id"])),
                       "words": "Check this record"}
        if version["linked_later"]:
            row["sentences"].append("The link was made after the reasons were written.")
    if critical["how"] == "RAISED":
        rows.append({"at": critical["raised_at"], "strong": "The person doing the Chair’s part raised the decision to critical", "sentences": []})
        rows.sort(key=lambda row: row["at"], reverse=True)
    recorded = times.get("result_recorded") or times.get("took_effect")
    if recorded:
        said = collective_voice.counted(critical) if critical["how"] == "VOTES" else None
        rows.append({"at": recorded, "strong": "The result was recorded",
                     "sentences": [said.replace("marked it", "marked the decision") + "."] if said else []})
    if times.get("voting_closed"):
        row = {"at": times["voting_closed"], "strong": "Voting closed", "sentences": []}
        if context.get("topic_url"):
            row["link"] = {"url": context["topic_url"], "words": "Read the Topic"}
        rows.append(row)
    again = collective_voice.look_again(result)
    if again is not None:
        if again["due"] and again["came_at"] is None:
            collective_voice.mark_came(result)
        person = getattr(request, "intevia_identity", None)
        may = (again["due"] and again["answer"] is None and person is not None
               and collective_voice.does_chairs_part(person.pk, result))
        context["look_again"] = {"on": again["again_on"], "due": again["due"], "answer": again["answer"], "may_answer": may,
                                 "action": reverse("decision_look_again", args=(org, circle, thread, result)),
                                 "answers": collective_voice.ANSWERS}
        if again["answer"] == "TOPIC":
            row = {"at": again["answered_at"], "strong": "A Topic was started to look at this decision again", "sentences": []}
            if again["topic_uuid"]:
                row["link"] = {"url": reverse("discussion_topic", args=(org, circle, again["topic_uuid"])), "words": "Read that Topic"}
        elif again["answer"] == "NOTHING":
            row = {"at": again["answered_at"], "strong": "The decision was looked at again, and nothing was changed", "sentences": [again["why"]]}
        elif again["due"]:
            row = {"day": again["again_on"], "strong": "The date to look at this decision again came", "sentences": []}
        else:
            row = {"day": again["again_on"], "ahead": True, "strong": "The Board looks at this decision again",
                   "sentences": ["INTEVIA asks whoever does the Chair's part on that day."]}
        rows.insert(0, row)
    if voice["versions"] or critical["how"]:
        context["voice_path"] = rows


@personal_response
@login_required(login_url="login")
@require_http_methods(["POST"])
def discussion_thought(request, org, circle, thread):
    """Keep a trustee's thought for the Chair. It shares nothing with the answer's own request."""
    topic = reverse("discussion_topic", args=(org, circle, thread))
    if _sealed_refusal(thread):
        return _unavailable(request, org)
    words = request.POST.get("thought", "")
    more = {name: request.POST.get(name, "") for name in ("set_aside", "again_if", "again_on")}
    typed = [("Your thought", words)] + [(label, more[name]) for name, label in (
        ("set_aside", "What did we consider and set aside?"), ("again_if", "When should we look at this again?"),
        ("again_on", "A date to look again")) if more[name]]
    try:
        discussion_posts.read_thread(credential=request.user, organism_uuid=org, circle_uuid=circle, thread_uuid=thread)
    except discussion.DiscussionUnavailable:
        return _unavailable(request, org, typed=typed)
    ballot = request.POST.get("ballot")
    done = collective_voice.write_thought(credential=request.user, thread_uuid=thread, words=words, ballot_uuid=ballot, **more)
    if done in ("long", "date", "shut", "further"):
        reason = {"long": f"Your thought was not kept, because one answer is longer than {collective_voice.LIMIT} characters.",
                  "date": "Your thought was not kept, because the date could not be read.",
                  "further": "Your thought was not kept, because the further questions are no longer being asked.",
                  "shut": "Your thought was not kept, because its time has ended or it is no longer yours to send."}[done]
        return render(request, "core/voice_thought_refused.html",
                      {"reason": reason, "typed": typed, "topic": topic}, status=400)
    if done == "gone":
        messages.success(request, "Your thought was taken back.")
    else:
        messages.success(request, "Your thought is kept for the Chair.")
    return redirect(topic + "#thought")


def on_topic(request, thread, context):
    """Offer the reader their own thought under their recorded answer, where they may write one."""
    context["voice_tick"] = bool(discussion._rows("""SELECT 1 FROM public.core_circle c WHERE c.circle_uuid=%s AND public.cv_offered(c.id)""",
                                                  [context.get("board_circle")]))
    try:
        thought = collective_voice.thought_for(request.user, thread)
    except discussion.DiscussionUnavailable:
        thought = None
    if thought is None:
        return
    context["thought"] = thought


def before_answer(request, ballot):
    """Keep the tick that came with an answer, before the answer and apart from it. Nothing here can stop the vote."""
    if request.POST.get("critical") != "yes":
        return
    person = getattr(request, "intevia_identity", None)
    if person is not None and getattr(person, "pk", None):
        collective_voice.tick(person.pk, ballot)


@personal_response
@login_required(login_url="login")
@require_http_methods(["POST"])
def decision_look_again(request, org, circle, thread, result):
    """The answer of whoever does the Chair's part when a critical decision's date has come."""
    if _sealed_refusal(thread, request.POST.get("why", "")):
        return _unavailable(request, org)
    back = reverse("discussion_result", args=(org, circle, thread, result))
    try:
        new = collective_voice.answer_look_again(
            credential=request.user, organism_uuid=org, circle_uuid=circle, thread_uuid=thread, result_uuid=result,
            answer=request.POST.get("answer", ""), why=request.POST.get("why", ""))
    except discussion.DiscussionUnavailable:
        why = request.POST.get("why", "")
        return _unavailable(request, org, typed=[("Why nothing needs to change", why)] if why else None)
    except (collective_voice.Refused, collective_voice.Stale) as refused:
        reason = (" ".join(refused.problems.values()) if isinstance(refused, collective_voice.Refused)
                  else "The answer is no longer waiting. Nothing was changed.")
        answer = request.POST.get("answer", "")
        return render(request, "core/voice_look_again_refused.html",
                      {"reason": reason, "answer": dict(collective_voice.ANSWERS).get(answer, answer),
                       "why": request.POST.get("why", ""), "back": back}, status=400)
    if new is not None:
        return redirect(reverse("discussion_topic", args=(org, circle, new)))
    return redirect(back + "#path-here")


def link_back(thread, context):
    """On a Topic that was started to look at a decision again, the link to that decision."""
    back = collective_voice.looks_again_at(thread)
    if back:
        context["looks_again_url"] = reverse("discussion_result", args=(back["org"], back["circle"], back["thread"], back["result"]))

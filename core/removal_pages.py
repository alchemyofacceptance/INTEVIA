"""Removal's two pages, reached (direction 197, boxes 2 and 3).

F7 is the person's own page of their request to have their personal data removed. It is drawn at the request's own
address under You, so every link to the request already arrives here. Every value comes from ``core/removal.py``.
"""
import logging
from uuid import uuid4

from django import forms
from django.contrib import messages
from django.db import transaction
from email_foundation import mail

from django.http import HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse

from core import removal, removal_decision, support

_log = logging.getLogger(__name__)

# What the person is told goes and stays, in their own words (the pictures he has seen: 183 box 4, 192 box 1).
GOES = ["Your name, as INTEVIA shows it.", "Your username, your email address and your password.",
        "Any authenticator and recovery codes.", "Any Study Notes and Reading List.", "Any choice you made about emails when work waits.",
        "Any thought you wrote for a Chair while voting.",
        "What you wrote to INTEVIA Support."]
#: A name that comes off a Board's record because showing it puts the person in danger. It names no Board and no danger:
#: somebody may be reading over their shoulder. They hear it here, and nowhere that the Board keeps their name.
NAME_OFF = "Your name also comes off a record that would have kept it. INTEVIA decided that, to keep you safe."
#: Each line with what it is about (a key of removal.PLACES or PAGE_PLACES). It is said only to somebody who has such a thing.
STAYS = [("posts", "Posts you wrote stay, and show Former member in place of your name."),
         ("posts", "If a post's own words still say who you are, tell the Privacy Coordinator, and its words can go too."),
         ("put_to_a_vote", "Words of yours that were put forward for a vote stay as they are, even where they name you."),
         ("titles", "The title of a Topic you started stays as you wrote it."),
         ("teaching_offers", "Your offers to teach stay on record, without your name."),
         ("proposed", "If you were proposed for an office and did not take it, your answer stays on record."),
         ("nominated", "If somebody nominated you for an office, that nomination stays on record, without your name."),
         ("successor", "Your nomination to succeed INTEVIA's founder stays on its founding record."),
         ("votes", "Votes you gave stay in each result, without your name{unless}."),
         ("motions", "Other things you did about votes stay on record, such as starting one or changing how votes work."),
         ("reasons", "Reasons you wrote for a Board's decision stay, and say only which office wrote them."),
         ("lookagain", "A sentence you wrote when a decision was looked at again stays, without your name."),
         ("announcements", "Announcements you published stay in the Circle’s name."),
         ("documents", "A Library document you published keeps your name as its author."),
         ("applications", "Your answers on applications to join an organisation stay with that organisation, without your name."),
         ("joins", "The words you wrote when you asked to join a Circle stay, without your name."),
         ("constitution", "The name you gave a constitution file you added stays with that file."),
         ("projects", "Service Projects you led or worked on stay with their Circle, without your name."),
         ("activities", "What you did in a Service Project stays with its Circle, without your name."),
         ("laws", "Laws you entered in INTEVIA stay with their organisation, without your name."),
         ("objective_settings", "Changes you made to the requirement for new projects stay without your name."),
         ("rules", "Voting rules you checked or chose stay with their organisation, without your name."),
         ("offers", "If a Board offered you a seat and you did not take it, the offer stays with that Board."),
         ("chosen", "If a Board voted on giving you a seat, that vote stays with that Board, without your name."),
         ("circle_events", "The record of events you planned or hosted, changes you made and invitations you sent stays without your name."),
         ("meetings", "Records of your part in Board meetings stay without your name{unless_meeting}."),
         ("meeting_words", "Business you wrote for a Board meeting, and what you wrote about how it went, stays as that Board's record."),
         ("member", "A record that you were a member stays with each organisation you have left, without your name."),
         ("requests", "Your other requests to Support stay, with their numbers, their dates and Support's replies."),
         ("replies", "What you wrote for INTEVIA on other people's requests stays, without your name.")]
#: One line for Courses, Circles and offices, and one for Policies, naming those alone that are true of this person (ABZ1, ACD1,
#: and direction 369 for "wrote").
COURSES, POLICIES = [("courses", "enrolled on"), ("taught", "were named to teach"), ("wrote_course", "wrote")], [("wrote", "wrote"), ("suggested", "suggested")]
ON_RECORD = [("circles", "Circles you belonged to"), ("offices", "offices you held")]
UNLESS = ", unless it was a vote of a Board named above"
UNLESS_MEETING = ", unless they were records of a Board named above"


def goes(request, *, done=False):
    """What goes, for this person."""
    off = removal.models.RemovalGround.objects.filter(request=request, ground=removal.Ground.NAME_OFF_DANGER).exists()
    asked = removal.models.MeetingAgendaRequest.objects.filter(requester_id=request.sender_id).exists() if request else False
    return [*GOES, *(["What you asked a Board to put on the business of a meeting."] if asked else []), *([NAME_OFF.replace("also comes", "also came") if done else NAME_OFF] if off else [])]


def what_they_did(held, said, verbs):
    """Join the verbs that are true of this person into one phrase after ``said``, in a list of one. An empty
    list where none is. A place that could not be read (None) counts as not true."""
    true = [verb for key, verb in verbs if held[key]]
    return [said + " or ".join([*([", ".join(true[:-1])] if true[1:] else []), true[-1]])] if true else []


def on_record(held):
    """Give back the lines on Policies, and on Courses, Circles and offices, that are true of this person. A
    place that could not be read is left out here: ``stays`` says so."""
    named = [*what_they_did(held, "Courses you ", COURSES), *(words for key, words in ON_RECORD if held[key])]
    lines = [f"{policies} stay with their organisation, without your name." for policies in what_they_did(held, "Policies you ", POLICIES)]
    if named:
        said = " and ".join([*([", ".join(named[:-1])] if named[1:] else []), named[-1]])
        lines.insert(0, f"{said[0].upper()}{said[1:]} stay on record, without your name.")
    return lines


def stays(person, *, boards, done=False, emptied=0, request=None):
    """What stays, and only what is true of this person. ``boards`` says whether the page names a Board that keeps their name
    (None where that could not be read), and ``emptied`` how many of their posts lose their words. Of a place that could not
    be read nothing is said as a fact: STAYS_UNREAD stands once for them all (return 338, O6)."""
    own = removal.held_for_page(person, request)
    held = removal.held(person, {key for key, _ in STAYS} - set(own)) | own
    if held["posts"] is not None:
        held["posts"] = max(held["posts"] - emptied, 0)
    if boards is None or removal.was_trustee(person) is None:
        held["votes"] = held["meetings"] = None  # The Board name rule cannot be read now.
    lines = [line.replace("{unless}", UNLESS if boards else "").replace("{unless_meeting}", UNLESS_MEETING if boards else "")
             for key, line in STAYS
             if held[key] and not (done and "tell the Privacy Coordinator" in line)]
    lines += on_record(held)
    if None in held.values():
        lines += removal.STAYS_UNREAD
    lines.append("Your request stays, with its number and its dates, so that INTEVIA can show what it did.")
    return [line.replace(" stays", " was kept").replace(" stay", " were kept", 1) for line in lines] if done else lines


# What a person in one of the two standings from which nobody can leave by themselves is told, and who can act (S1).
HELD_IN = {"SUSPENDED": "Your membership is suspended, and you cannot leave by yourself while it is.",
           "RESTRICTED": "Your membership has restrictions, and you cannot leave by yourself while it has."}
WHO_ACTS = "Ask an Organisation Coordinator of {name} to act on it, and tell the Privacy Coordinator on this page."
STANDINGS = {"SUSPENDED": "a suspended member", "RESTRICTED": "a member with restrictions", "PROBATIONARY": "a member on probation"}
NOTICES = {"sent": "Your request has been sent to the INTEVIA Privacy Coordinator.", "added": "Your words have been added.",
           "withdrawn": "You have withdrawn this request. Nothing was removed.",
           "waived": "You have given up your days to think again. Your request is with the Privacy Coordinator now."}


def _memberships(person):
    """Each organisation of the person's, with the way to leave it where they are still in it."""
    rows = []
    for row in removal.memberships(person):
        org = row["organisation"].organism_id
        name = removal.named(row["organisation"])
        held = [HELD_IN[row["standing"]], WHO_ACTS.format(name=name)] if row["standing"] in HELD_IN else []
        rows.append({"name": name, "active": row["active"], "held": held,
                     "only_coordinator": row["only_coordinator"], "probation": row["standing"] == "PROBATIONARY",
                     "url": "" if not row["active"] or held else reverse("organisation_home", args=[org]) if row["only_coordinator"]
                     else reverse("organisation_leave", args=[org])})
    return rows


def person(request, one, timed, crumbs):
    """F7. The person reads where their request stands, adds to it, withdraws it, or gives up the days to think again."""
    me, own = request.intevia_identity, reverse("support_request", args=[one.request_uuid])
    refusal, words = "", ""
    if request.method == "POST":
        act, words = request.POST.get("act", ""), request.POST.get("words", "")
        try:
            if act in ("withdraw", "close"):
                removal.withdraw(me, one)
                return HttpResponseRedirect(own + "?withdrawn=1")
            if act == "waive":
                removal.waive(me, one, password=request.POST.get("password", ""))
                return HttpResponseRedirect(own + "?waived=1")
            support.add(me, one, key=forms.UUIDField().clean(request.POST.get("key", "")), words=words)
            return HttpResponseRedirect(own + "?added=1#said")
        except forms.ValidationError:
            refusal = "This could not be sent. Nothing was sent. Open the page again and try once more."
        except support.Refused as said_no:
            refusal = str(said_no)
    one.refresh_from_db()
    now = support._now()
    found = removal.state(one, now)
    # The address keeps "?waived=1" when the page is opened again later, so each is said only while it is true (finding 105).
    vacant = found in (removal.THINKING, removal.WITH_COORDINATOR) and support.nobody_yet(one.kind)
    title = "Waiting for a Privacy Coordinator" if vacant and found == removal.WITH_COORDINATOR else removal.NAMES[found]
    true = {"waived": found == removal.WITH_COORDINATOR and
            removal.models.RemovalStep.objects.filter(request=one, step=removal.Step.WAIVED).exists(),
            "withdrawn": found == removal.WITHDRAWN}
    notice = next((words_ for key, words_ in NOTICES.items() if request.method != "POST" and request.GET.get(key) and true.get(key, True)), "")
    if notice == NOTICES["waived"] and vacant:
        notice = "You have given up your days to think again."
    if notice == NOTICES["sent"] and support.nobody_yet(one.kind):
        notice = "Your request has been sent, and is kept."
    try:
        memberships = _memberships(me)
    except Exception as unread:  # The page stands without the list; it never shows a wrong one.
        _log.error("Removal page: memberships unavailable. %s", type(unread).__name__)
        memberships = None
    ended, when = found in removal.ENDED, removal.dates(one)
    link, kept = removal_decision.open_link(one, now) if when["decided"] else None, removal.kept_boards_shown(one)
    if link is not None:
        removal_decision.seen(one)
    return render(request, "core/removal_person.html", {
        "decided": when["decided"], "decision_link": removal_decision.address(one) if link else "",
        "decision_last_day": removal_decision.last_day(link) if link else "", "open_days": removal_decision.OPEN_DAYS,
        "number": one.number, "state_name": title, "vacant": vacant, "tag": "neutral", "refusal": refusal, "notice": notice,
        "stands": removal.for_the_person(one, now), "path": removal.path(one, now, for_person=True),
        "said": timed(support.said(one, me), now), "memberships": memberships, "memberships_unread": memberships is None,
        "still_in": bool(memberships) and any(row["active"] for row in memberships),
        "can_leave": bool(memberships) and any(row["url"] for row in memberships),
        "closes": [] if ended else removal.closes(me), "has_address": support.has_address(me), "no_email": support.no_email(me),
        "goes": goes(one), "stays": stays(me, boards=None if kept is None else bool(kept), emptied=len(removal.ticked_posts(one)), request=one),
        "kept_boards": [removal.named(board) for board in kept or []],
        "was_trustee": removal.was_trustee(me),
        "dates": when, "must_answer_by": None if ended or when["decided"] else when["last_day"], "open": support.can_write(one),
        "can_withdraw": not ended, "can_waive": found == removal.THINKING, "ended": ended,
        "words": words, "key": uuid4(), "action": own, "up_url": reverse("support_requests"), "crumbs": crumbs},
        status=400 if refusal else 200)


# F6: the INTEVIA Privacy Coordinator's page for one request (direction 197, box 3).

CODE_REFUSALS = {
    "holder_or_password": "That is not your password. Nothing was changed.",
    "not_enabled": "You have no authenticator set up. Set one up under You, then press again. Nothing was changed.",
    "not_enabled_or_stale": "You have no authenticator set up. Set one up under You, then press again. Nothing was changed.",
    "locked": "Your authenticator is locked for now, after wrong codes. Wait, then press again. Nothing was changed.",
    "authenticator_unavailable": "Your authenticator could not be read just now. Nothing was changed.",
}
WRONG_CODE = "That code from your authenticator is not right. Nothing was changed."
F6_NOTICES = {"decided": "Your decision is recorded.", "ticks": "Your ticks are saved.", "replied": "Your reply has been sent.",
              "closed": "The request is closed. Nothing was removed.", "done": "This person's data has been removed. One last email to them was handed over for sending. INTEVIA cannot tell whether it was sent, or whether it arrived.",
              "unsent": "This person's data has been removed. No email was sent to them."}


RECORD_UNSENT = "The record of this removal went to nobody by email. The removal stands."
RECORD_HANDED = "The record was handed over for sending to a Privacy Coordinator. INTEVIA cannot tell whether it arrived."


def _check_code(me, password, code):
    """The authenticator's code is checked before the press's transaction (178 box 2): main's check of a code takes
    its own top-level transaction, so it cannot run inside the press. A code is spent only on a right password."""
    from core.accounts.second_step import service
    started = service.start_sign_in(me, password)
    if not started.ok:
        raise support.Refused(CODE_REFUSALS.get(started.reason, WRONG_CODE))
    if not service.check(me, started.handle, code).ok:
        raise support.Refused(WRONG_CODE)


DONE_ALL_THE_SAME = ("This person's data has been removed, and something went wrong just after. INTEVIA cannot tell whether the last "
                     "email was handed over for sending.")
NOT_CARRIED_OUT = "This could not be carried out just now. Nothing was removed. Please try again."


def _press(me, one, post):
    """Check the number, that the page sent its list of ticked posts, and the authenticator's code. Then carry
    the removal out. Gives back what ``carry_out`` gives.

    It raises Refused with a sentence for the page. For any other error it reads the state again: where the
    removal stands as carried out, the sentence says so, else that nothing was removed."""
    from core import removal_press
    if (post.get("number") or "").strip().upper() != one.number:
        raise support.Refused("That is not this request's number. Nothing was changed.")
    if not post.get("selection"):  # The page that shows the ticked posts sends them. Without them nothing was reviewed.
        raise support.Refused(removal_press.SELECTION_CHANGED)
    try:
        _check_code(me, post.get("password", ""), post.get("code", ""))
        return removal_press.carry_out(me, one, number=post.get("number"), password=post.get("password", ""),
                                       texts=post.getlist("selected"), reasons=post.getlist("selected_reasons"))
    except support.Refused:
        raise
    except Exception as error:  # Whatever stopped it: a sentence, and no error page.
        _log.error("A removal was stopped. %s", type(error).__name__)
        if removal.state(one) == removal.CARRIED_OUT:  # Stopped after the press's one transaction had ended.
            said = ("This person's data has been removed, and something went wrong just after. No email was sent."
                    if mail.off() else DONE_ALL_THE_SAME)
            raise support.Refused(said) from error
        raise support.Refused(NOT_CARRIED_OUT) from error


def _decide(me, one, post):
    """Read the decision form and pass it to ``removal.decide``, which judges it. An organisation that is not
    found is passed as None, and is refused there. A value that is no number is left out."""
    from core import models
    grounds = [(removal.Ground.NAME_OFF_DANGER, models.LivingOrganism.objects.filter(pk=value).first(), "")
               for value in post.getlist("danger") if value.isdigit()]
    if post.get("ground"):
        grounds.append((post.get("ground"), None, post.get("sentence", "")))
    removal.decide(me, one, post.get("outcome", ""), grounds, kept=post.get("kept", ""))


def _press_does(one, person, ticked, reasons_ticked=0):
    """Give back the lines that tell the Privacy Coordinator what a press would do now. ``ticked`` is the number
    of ticked posts. It changes nothing."""
    lines = ["Each application they made to join an organisation and that still waits is withdrawn.",
             "Each request they made to join a Circle and that still waits is closed.",
             "Their other requests to INTEVIA are closed.", "Their private Study Notes and Reading List are removed.", "Their authenticator and recovery codes are erased.",
             "They are signed out everywhere.", "Email waiting to be sent to them is deleted.",
             "Their password is made unusable and their account is closed.",
             "Their name is cut, and their username is replaced and can never be taken by anybody else."]
    lines += [f"{removal.named(board)} keeps their name, offices, dates and votes on its own Board's record."
              for board in removal.kept_boards(one)]
    if ticked:
        lines.append(f"The words of {ticked} ticked post{'' if ticked == 1 else 's'} go.")
    if reasons_ticked:
        lines.append(f"The words of {reasons_ticked} ticked version{'' if reasons_ticked == 1 else 's'} of a Board's reasons go.")
    return lines + ["What they wrote to INTEVIA Support is emptied.",
                    *(["No email is sent because email is switched off."] if mail.off() else
                      ["One last email, to the address they had, is handed over for sending. INTEVIA cannot tell whether it is sent, or whether it arrives."]
                      if support.has_address(person) else
                      ["No email is sent: they have no confirmed email address, so nothing tells them that it is done."]),
                    "The request is marked carried out, and they can no longer sign in to read it.",
                    f"For {removal_decision.OPEN_DAYS} days after that they can read the decision, and what was kept, by a private link."]


def _coordinator_notice(request, true):
    """Say what happened on this removal, including when email is switched off."""
    notice = next((said for key, said in F6_NOTICES.items()
                   if request.method != "POST" and request.GET.get(key) and true.get(key, True)), "")
    return F6_NOTICES["unsent"] if notice == F6_NOTICES["done"] and mail.off() else notice


def coordinator(request, one, here, up_url, crumbs, timed):
    """F6. The Privacy Coordinator reads the request, opens the posts he is asked to judge, decides, and presses."""
    me = request.intevia_identity
    refusal, words = "", ""
    if request.method == "POST":
        act, words = request.POST.get("act", ""), request.POST.get("words", "")
        try:
            if act == "open-post":
                removal.open_post(me, one, forms.UUIDField().clean(request.POST.get("post", "")))
                return HttpResponseRedirect(here + "#posts")
            if act == "ticks":
                removal.tick_posts(me, one, request.POST.getlist("go"), shown=request.POST.getlist("shown"))
                return HttpResponseRedirect(here + "?ticks=1#posts")
            if act == "open-reasons":
                removal.open_reasons(me, one, forms.UUIDField().clean(request.POST.get("reasons", "")))
                return HttpResponseRedirect(here + "#reasons")
            if act == "reasons-ticks":
                removal.tick_reasons(me, one, request.POST.getlist("go"), shown=request.POST.getlist("shown"))
                return HttpResponseRedirect(here + "?ticks=1#reasons")
            if act == "decide":
                _decide(me, one, request.POST)
                return HttpResponseRedirect(here + "?decided=1")
            if act == "not-them":
                removal.not_them(me, one)
                return HttpResponseRedirect(here + "?closed=1")
            if act == "press":
                done = _press(me, one, request.POST)
                if done["record_kept"]:
                    messages.info(request, RECORD_HANDED)
                else:
                    messages.warning(request, RECORD_UNSENT)
                return HttpResponseRedirect(here + ("?done=1" if done["last_email"] else "?unsent=1")
                                            + ("" if done["record_kept"] else "&record=unsent"))
            support.reply(me, one, key=forms.UUIDField().clean(request.POST.get("key", "")), words=words)
            return HttpResponseRedirect(here + "?replied=1#said")
        except forms.ValidationError:
            refusal = "This could not be done. Nothing was changed. Open the page again and try once more."
        except support.Refused as said_no:
            refusal = str(said_no)
    return _coordinator_read(request, one, here, up_url, crumbs, timed, refusal, words)


@transaction.atomic
def _coordinator_read(request, one, here, up_url, crumbs, timed, refusal, words):
    # A transfer may have won even while an old page was trying to post.
    # Keep the root lock until the private response has been rendered.
    from core import privacy_office
    from core.paging import page_list
    from src.intevia.services.person_names import shown
    privacy_office.lock_root()
    me = request.intevia_identity
    if not support.is_privacy_coordinator(me) or one.sender_id == me.pk:
        return render(request, "core/organisation_unavailable.html", status=404)
    one.refresh_from_db()
    now, person = support._now(), one.sender
    found, when = removal.state(one, now), removal.dates(one)
    ended = found in removal.ENDED
    true = {"decided": when["decided"], "closed": found == removal.NOT_THEM, "done": found == removal.CARRIED_OUT, "unsent": found == removal.CARRIED_OUT}
    notice = _coordinator_notice(request, true)
    context = {"number": one.number, "state_name": removal.NAMES[found], "tag": "neutral", "refusal": refusal, "notice": notice,
               "path": removal.path(one, now, for_person=False), "said": timed(support.team_said(one), now),
               "person_name": (shown(person) if person is not None else "") or "A removed person", "ended": ended,
               "late": "" if ended or when["decided"] or now.date() <= removal._as_day(when["last_day"]) else
               "The day INTEVIA must answer by has passed.",
               "has_address": support.has_address(person), "words": words,
               "no_email_them": ("" if not support.no_email(person) else "Email is switched off, so no email tells them."
                                 if support.no_email(person) == support.EMAIL_OFF else
                                 "They have no confirmed email address, so no email tells them."), "key": uuid4(), "action": here, "up_url": up_url, "crumbs": crumbs,
               "open": support.can_write(one)}
    if found == removal.CARRIED_OUT:
        from core import removal_press
        context |= {"record_line": removal_press.record_line(one)}
    if not ended and person is not None:
        in_ = removal.memberships(person)
        still = [removal.named(row["organisation"]) for row in in_ if row["active"]]
        held_in = [(removal.named(row["organisation"]), STANDINGS[row["standing"]]) for row in in_ if row["active"] and not row["can_leave"]]
        report = removal.report(person)
        from core import models as records
        opened = {str(row.post_uuid): row for row in records.RemovalPostOpened.objects.filter(request=one)}
        read, going = removal.post_words(one), {str(post) for post in removal.ticked_posts(one)}
        rows = [{"id": str(row["post_uuid"]), "at": row["at"], "where": removal.named(_organisation(row["organisation"])),
                 "opened": str(row["post_uuid"]) in opened, "go": str(row["post_uuid"]) in going,
                 "words": [line for line in read.get(str(row["post_uuid"]), "").splitlines() if line.strip()],
                 "old": row["permanent"], "put_forward": row["put_forward"], "gone": row["already_gone"]} for row in removal.posts(person)]
        ticked = sum(1 for row in rows if row["go"])
        reasons_opened = {str(row.reasons_id) for row in records.RemovalReasonsOpened.objects.filter(request=one)}
        reasons_read, reasons_going = removal.reasons_words(one), {str(value) for value in removal.ticked_reasons(one)}
        reasons_rows = [{"id": str(row["id"]), "at": row["at"], "where": removal.named(_organisation(row["organisation"])),
                         "opened": str(row["id"]) in reasons_opened, "go": str(row["id"]) in reasons_going,
                         "words": reasons_read.get(str(row["id"]), []), "gone": row["already_gone"]}
                        for row in removal.reasons(person)]
        reasons_ticked = sum(1 for row in reasons_rows if row["go"])
        waits = removal_decision.wait_until(one, now)
        context |= {
            "memberships": [{"name": removal.named(row["organisation"]), "active": row["active"],
                             "standing": STANDINGS.get(row["standing"], ""), "can_leave": row["can_leave"],
                             "only_coordinator": row["only_coordinator"]} for row in in_],
            "report": [{"action": wanted, "rows": [row for row in report["places"] if row["action"] == wanted]}
                       for wanted in (removal.GOES, removal.TICK, removal.STAYS_UNNAMED, removal.STAYS)],
            "boards": [{"id": row["organisation"].pk, "name": removal.named(row["organisation"])} for row in report["boards"]],
            "posts": page_list(rows, request.GET, page_key="page", size_key="size", anchor="posts", label="posts"),
            "thinking_until": when["think_until"] if found == removal.THINKING else None,
            "deciding": found == removal.WITH_COORDINATOR, "pressing": found == removal.GRANTED,
            "still_in": [f"This person is still a member of {', '.join(still)}.", "They leave each organisation themselves.",
                         *(f"They are {standing} of {name}, so they cannot leave by themselves: an Organisation Coordinator of "
                           f"{name} has to act first." for name, standing in held_in),
                         "The press stays shut until they have."] if still else None,
            "not_seen": ["This person has not opened the decision yet." if not support.no_email(person) else
                         "No email can reach this person, and they have not opened the decision yet.",
                         f"You can carry it out once they have, or from {removal_decision.moment(waits)}, whichever is first."] if waits else None,
            "ticked": ticked, "selected": [row for row in rows if row["go"]],
            "press_does": _press_does(one, person, ticked, reasons_ticked),
            "reasons": page_list(reasons_rows, request.GET, page_key="rpage", size_key="rsize", anchor="reasons", label="versions"),
            "reasons_ticked": reasons_ticked, "selected_reasons": [row for row in reasons_rows if row["go"]]}
    return render(request, "core/removal_coordinator.html", context, status=400 if refusal else 200)


def _organisation(pk):
    """Give back the organisation with this key. One that is not there raises DoesNotExist."""
    from core import models
    return models.LivingOrganism.objects.get(pk=pk)

"""End only an explicit election wait, without changing a clock or a vote."""
from uuid import uuid4

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core import signing
from django.db import connection
from django.http import Http404
from django.shortcuts import redirect
from django.views.decorators.http import require_POST

from core import demo_votes, discussion_pages
from core.cache import personal_response
from core.founding.conceive import _scope
from src.intevia.services import cq, discussion


SALT = "demonstration.election.wait"


def times(org_id, thread):
    with connection.cursor() as cur:
        cur.execute("SELECT * FROM demo_times(%s,%s,intevia_clock_statement())", [org_id, thread])
        return cur.fetchone()


def terms(called, nominations, notice):
    rows = []
    for name, date, text in (
            ("nominations", nominations, "nominations stay open for"),
            ("notice", notice, "the election requires notice of")):
        if date:
            days = round((date - called).total_seconds() / 86400)
            rows.append(dict(key=name, date=date, rule=f"In your organisation, {text} {days} day{'s' if days != 1 else ''}."))
    return rows


def binding(request, org, circle, thread, row):
    return [_scope(request), str(org), str(circle), str(thread), *map(str, row)]


def panel(request, org, circle, thread):
    if not getattr(request, "demonstration_key", None):
        return
    owner = demo_votes.target(request, org, circle, thread)
    if not owner:
        return
    with connection.cursor() as cur:
        cur.execute("SELECT called,nominations,notice FROM demo_wait WHERE org=%s AND thread=%s ORDER BY at",
                    [owner.pk, thread])
        history = [terms(*item) for item in cur.fetchall()]
    row = times(owner.pk, thread)
    if not row:
        return dict(history=history)
    choices = terms(*row[2:])
    return dict(history=history, choices=choices, until=max(item["date"] for item in choices),
                token=signing.dumps(binding(request, org, circle, thread, row), salt=SALT))


@personal_response
@login_required(login_url="login")
@require_POST
def choose(request, org, circle, thread):
    owner = demo_votes.target(request, org, circle, thread)
    if not owner or len(request.POST.getlist("wait")) != 1:
        raise Http404
    try:
        signed = signing.loads(request.POST["wait"], salt=SALT, max_age=3600)
        with cq.command_atomic():
            key = uuid4()
            received = cq._lock(key, org)
            row = times(owner.pk, thread)
            if not row or binding(request, org, circle, thread, row) != signed:
                raise Http404
            head, board, called, nominations, notice = row
            if discussion._board_id(org, circle) != board:
                raise Http404
            _, context = discussion_pages._read_page(request.user, org, circle, thread)
            if context["posts"][0]["hidden"]:
                raise Http404
            answer = request.POST.getlist("choice")
            if answer not in (["wait"], ["now"]) or "notice" in request.POST or "nominations" in request.POST:
                raise Http404
            if answer == ["wait"]:
                messages.info(request, "The dates stay as they are. You can choose again while you wait.")
            else:
                person = request.intevia_identity
                with connection.cursor() as cur:
                    cur.execute("""INSERT INTO demo_wait(k,org,principal,thread,head,board,called,nominations,notice)
                        VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)""", [key, owner.pk, person.pk, thread, *row])
                cq._execute(person, org, board, thread, "PREPARATION_DUE", key, {}, received)
    except signing.BadSignature:
        raise Http404
    except Http404:
        raise
    except Exception:
        messages.warning(request, "The wait could not be ended. Check the current nominations and rules.")
    return redirect("discussion_topic", org=org, circle=circle, thread=thread)

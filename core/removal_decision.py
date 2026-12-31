"""The private page with INTEVIA's decision on a request to remove personal data (direction 304; Astra's part 8, finding 5).

A person's account is closed when their data is removed, and they can then not sign in to read what was kept, or why.
This page is theirs without signing in, by a link that nobody can guess and the number of their request.

WHAT IS STORED. One row a request (``models.RemovalDecisionLink``): the fingerprint of the link's secret, the moment the
link ends, and when the person first saw the decision on their own page. No name, no address, no reason. What the page
says is read from the request's own rows, which INTEVIA keeps already.

THE SECRET is made from the site's own key and the request, and is stored nowhere. It stands after ``#`` in the link, so a
browser never sends it in an address: it is in no server's log and is passed on to no other site.

THE END is one moment, and the clock alone decides. It is set when INTEVIA decides, and once more when the data is
removed by the press.
"""
import base64
import hashlib
import re
from datetime import datetime, time, timedelta, timezone

from django.shortcuts import render
from django.urls import reverse
from django.utils.crypto import salted_hmac
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_http_methods

from core import models, removal, support

#: How many whole days the page can be read, after the day of the decision or of the removal. Proposed to Carmian Owen.
OPEN_DAYS = 30
#: How long the press waits for a person who has not seen the decision, whether or not they have an address: an email can
#: fail, and once the account is closed nothing else tells them. It is shorter than the
#: days INTEVIA has to carry a decision out (removal.CARRY_OUT_DAYS), so it never makes a removal late.
WAIT_DAYS = 2

LABEL = "intevia-removal-decision-link-v1"
SECRET = re.compile(r"[A-Za-z0-9_-]{43}")
#: The one thing said of a link that has ended, a wrong link and a wrong number. It tells nothing about anybody.
NOTHING_HERE = ["There is nothing to read here.", "Check the number in the email, or where you wrote it down.",
                "If the number is right, the link may have ended, or a part of it may be missing."]
#: THE ONE PLACE for the address at which anybody can complain to INTEVIA itself about their personal data. It is public. It is
#: Carmian Owen's to give, and he gave it (capture AAR1, C1-2144). Were it empty, no page would show one, and a test would fail.
COMPLAINTS_ADDRESS = "privacy@openintevia.org"
#: The subject of every email to the person about their request. A locked telephone shows it, so it says neither what was
#: decided, nor the number that opens the page, nor what the request is about.
SUBJECT = "About your request to INTEVIA"
# For a lawyer to read: the words on whom a person can turn to (UK GDPR, Article 12(4); Data Protection Act 2018, section 164A).
COMMISSIONER = "https://ico.org.uk/"


def _secret(request):
    """Make the secret of this request's link, 43 letters, digits, "-" or "_". The same request and site key
    give the same one."""
    return base64.urlsafe_b64encode(salted_hmac(LABEL, str(request.request_uuid), algorithm="sha256").digest()).decode().rstrip("=")


def _fingerprint(secret):
    """Give back the SHA-256 of a secret with the label, in hex: what is stored in place of the secret."""
    return hashlib.sha256(f"{LABEL}:{secret}".encode()).hexdigest()


def _end(at):
    """The end of the last day on which the page can be read."""
    return datetime.combine(at.astimezone(timezone.utc).date() + timedelta(days=OPEN_DAYS + 1), time(), timezone.utc)


def moment(value):
    """Give back a moment as words, day and minute. The hour is in UTC. The day is that of the value's own time
    zone."""
    return f"{support._day(value)} at {value.astimezone(timezone.utc):%H:%M} UTC"


def last_day(row):
    """Give back in words the last day on which the link can be read. The row's end is the midnight after it."""
    return support._day(row.ends_at - timedelta(seconds=1))


def sweep(at=None):
    """Delete the row of every link that has ended. A link that has ended opens nothing, whether or not its row has gone."""
    models.RemovalDecisionLink.objects.filter(ends_at__lte=at or support._now()).delete()


def give(request, at):
    """Open the link from now: when INTEVIA decides, and again when the press removes the data. Called inside that act."""
    sweep(at)
    return models.RemovalDecisionLink.objects.update_or_create(
        request=request, defaults={"digest": _fingerprint(_secret(request)), "ends_at": _end(at)})[0]


def path(request):
    """The link, without the site's own origin. The secret stands after ``#`` and never enters a request's address."""
    return reverse("removal_decision") + "#" + _secret(request)


def address(request):
    """Give back the whole link, with the site's origin and the secret. Whoever has it and the request's number
    can read the decision while it is open."""
    from email_foundation.service import base_url
    return base_url() + path(request)


def open_link(request, at=None):
    """The row of this request's link while it is open, or None. A link is shown or sent only after this."""
    row = models.RemovalDecisionLink.objects.filter(request=request, ends_at__gt=at or support._now()).first()
    if row is not None and row.digest != _fingerprint(_secret(request)):  # The site's own key has changed since.
        row.digest = _fingerprint(_secret(request))
        row.save(update_fields=["digest"])
    return row


def email_lines(row, *, removed):
    """What an email says of the link. Never the decision, and never the reason."""
    until = f"You can open it until the end of {last_day(row)}." if removed else (
        f"You can open it until the end of {last_day(row)}. If your data is removed, you can open it for {OPEN_DAYS} days after that.")
    return ["You do not need to sign in. INTEVIA asks you for the number of your request.", until]


def seen(request):
    """The person has read the decision, on their own page or on the private one."""
    models.RemovalDecisionLink.objects.filter(request=request, seen_at__isnull=True).update(seen_at=support._now())


def wait_until(request, at=None):
    """Where the person has not seen the decision: the moment until which the press waits. It protects everybody alike.
    None where it does not wait. It always ends, whether or not anybody reads."""
    decided = removal.dates(request)["decided"]
    if decided is None:
        return None
    until = decided + timedelta(days=WAIT_DAYS)
    row = models.RemovalDecisionLink.objects.filter(request=request).first()
    return until if row is not None and row.seen_at is None and (at or support._now()) < until else None


def _found(link):
    """The secret inside whatever was typed or pasted as the link, or "" where there is none."""
    secret = (link or "").strip().rsplit("#", 1)[-1]
    return secret if SECRET.fullmatch(secret) else ""


def _same(number):
    """A request's number by its letters and digits alone: a space, a long dash or the word "Request" before it changes nothing."""
    return re.sub(r"[^A-Z0-9]", "", (number or "").upper()).removeprefix("REQUEST")


def _read(secret, number):
    """The request that this link and this number open now, with the link's row, or None."""
    secret = _found(secret)
    if not secret:
        return None
    row = models.RemovalDecisionLink.objects.select_related("request__sender").filter(
        digest=_fingerprint(secret), ends_at__gt=support._now()).first()
    return row if row is not None and _same(row.request.number) == _same(number) else None


def decision(request, row):
    """Everything the page says, from the request's own rows."""
    from core import removal_pages
    steps = removal._steps(request)
    found, when = removal.state(request, steps=steps), removal.dates(request, steps)
    done, refused = found == removal.CARRIED_OUT, found == removal.REFUSED
    back = found in (removal.WITHDRAWN, removal.NOT_THEM)
    lines = [f"INTEVIA decided on {support._day(when['decided'])}."]
    if back:
        lines += removal.FOR_THE_PERSON[found]
    elif refused:
        lines += ["INTEVIA cannot remove your data now.", "Nothing was removed."]
    else:
        lines.append("Your request was granted.")
        lines += [f"Your personal data was removed on {support._day(when['done'])}."] if done else [
            f"INTEVIA aims to remove your personal data by {support._day(when['carry_by'])}.", *removal.must_leave(request.sender)]
    goes, stays, boards = [], [], []
    if not back and not refused:
        posts = len(removal.ticked_posts(request))
        goes = [*removal_pages.goes(request, done=done), *([f"The words of {posts} post{'' if posts == 1 else 's'} you wrote."] if posts else []),
                *([f"The words of {said} record{'' if said == 1 else 's'} of a Board's reasons, which said who you are."]
                  if (said := len(removal.ticked_reasons(request))) else []),
                *removal.closed_with(request)]
        kept = [row_.living_organism for row_ in models.KeptName.objects.filter(request=request).select_related(
            "living_organism").order_by("pk")] if done else removal.kept_boards_shown(request)
        boards = [removal.named(board) for board in kept or []]
        stays = removal_pages.stays(request.sender, boards=None if kept is None else bool(boards), done=done, emptied=posts, request=request)
    # Whatever this page is about: once a removal of theirs was carried out, their account is closed (finding 103).
    if done or models.RemovalStep.objects.filter(request__sender=request.sender, step=removal.Step.CARRIED_OUT).exists():
        after = [f"Keep the number of your request: {request.number}."]
    elif back:
        after = ["You can sign in to INTEVIA as before."]
    else:
        after = [f"Keep the number of your request: {request.number}.", "You can still sign in and answer. Your request is under You."]
        if refused:
            after.append("You can ask again.")
        else:
            after.append("You can sign in and take your request back until your data has been removed.")
    return {"number": request.number, "state_name": removal.NAMES[found], "stands": lines,
            "refusal": removal.refusal(request) if refused else [], "done": done,
            "goes": goes, "stays": stays, "kept_boards": boards, "after": after,
            "best_effort": removal.BEST_EFFORT, "can_complain": not back, "commissioner": COMMISSIONER,
            "complaints_address": COMPLAINTS_ADDRESS,
            "last_day": last_day(row), "extends": not (done or refused or back), "open_days": OPEN_DAYS}


@sensitive_post_parameters()
@never_cache
@require_http_methods(["GET", "POST"])
@csrf_protect
def page(request):
    """The page asks for the number, and then shows the decision. Before that it is the same for every link and everybody."""
    context, status = {}, 200
    if request.method == "POST":
        sweep()
        row = _read(request.POST.get("link", ""), request.POST.get("number", ""))
        if row is not None:
            seen(row.request)
            context = decision(row.request, row)
        else:  # The link goes back into the form as this browser sent it, so that one wrong letter in the number does not lose it.
            context, status = {"nothing": NOTHING_HERE, "link": _found(request.POST.get("link", ""))}, 404
    response = render(request, "core/removal_decision.html", context, status=status)
    # No address goes to another site. A stricter policy would make a browser send the form from no origin at all, and Django refuse it.
    response["Referrer-Policy"] = "same-origin"
    response["X-Robots-Tag"] = "noindex, nofollow, noarchive"
    return response

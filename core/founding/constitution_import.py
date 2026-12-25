"""Read a founder's constitution from its file, and let them check INTEVIA's copy clause by clause."""

import hashlib
import json
import logging
import os
import re
from contextlib import contextmanager
from datetime import date
from difflib import SequenceMatcher
from functools import wraps

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import IntegrityError, transaction
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.http import require_http_methods

from core import models
from core.cache import personal_response
from core.founding import progress
from src.intevia.services import constitution_reader as reader
from src.intevia.services import constitution_templates as templates
from src.intevia.services.clock import database_now

log = logging.getLogger(__name__)
NO_PLACE = "Say where your charity is registered."
NO_FILE = "Choose your constitution's file."
NO_NUMBER = "Give the clause its number, as your document does."
NO_WORDS = "A clause needs its words. To take a clause out, leave it out with a note."
UNANSWERED = "Answer each thing INTEVIA found: yes, or enter it yourself."
# Pasting the text is a later page. Until it exists, no refusal offers it.
_PASTE = (" You can paste the text instead.", ", or paste the text instead")
CHECK, READING = "Check this", "Kept for reading"
APPROVED_LATE = "Your copy is approved. It is recorded as your constitution when your organisation is born."
PUT_RIGHT_LATER = ("A word copied wrongly is put right after Birth, once your organisation has a Board with a Chair, when "
                   "that Board checks INTEVIA's copy against your document.")
WAITING = "INTEVIA's copy of your constitution is waiting for you to check it."


def _shown(sentence):
    for words in _PASTE:
        sentence = sentence.replace(words, "")
    return sentence


def _founders_own(request, org):
    organisation = models.LivingOrganism.objects.filter(
        organism_id=org, founder_identity=request.intevia_identity).first()
    if organisation is None:
        log.warning("Constitution import refused. Not this person's organisation.")
        return None, render(request, "core/organisation_unavailable.html",
                            {"refused_submission": request.method == "POST"}, status=404)
    journey = progress.read(organisation)
    late = journey["next"] != progress.GERMINATE
    if late and (request.resolver_match.url_name == "founding-constitution" or open_reading(organisation) is None):
        # After Germinate no new file is read. A copy already open can still be checked and approved, before Birth or after it.
        return None, redirect("founding-continue", org=org)
    journey["late"] = late
    journey["back_url"] = reverse("founding-continue" if late else "founding-germinate", args=[org])
    journey["back_label"] = "Back to Birthing" if late else "Back to step 2"
    return (organisation, journey), None


def open_reading(organisation):
    return models.ConstitutionImport.objects.filter(
        living_organism=organisation, approved_at__isnull=True, set_aside_at__isnull=True).first()


CLOSED = ("This copy is no longer open: it was approved or set aside while this page was open. "
          "Nothing was changed by this request.")
MOVED = "The copy changed while this page was open. Nothing was changed by this request. Check the list again."
MOVED_BEFORE_ADDING = ("The copy changed while this page was open. Nothing was added. Your words are still here. "
                       "Choose again where the clause stands.")
CHANGED_SINCE = ("The copy changed after you opened the approval page, so nothing was approved. "
                 "Check the list again, then approve.")


class CopyClosed(Exception):
    """The copy was approved or set aside before this request could change it."""


class CopyMoved(Exception):
    """The clause this request was about is no longer where the page showed it."""


def _as_shown(copy, *rows):
    """What an edit page showed, as one short name its form sends back: this copy, and these clauses with every
    word and answer. An address names a place in the list, and another clause can come to stand there."""
    told = [copy.pk, [[row.pk, row.position, row.number, row.heading, row.words, row.checked, row.left_out_note,
                       [[fact.pk, fact.confirmed, fact.entered] for fact in row.facts.order_by("pk")]] for row in rows]]
    return hashlib.sha256(json.dumps(told, ensure_ascii=False).encode()).hexdigest()


def _order(copy):
    """The clauses' order as the Add page showed it, as one short name."""
    told = [copy.pk, [list(row) for row in copy.clauses.order_by("position").values_list("pk", "position")]]
    return hashlib.sha256(json.dumps(told).encode()).hexdigest()


@contextmanager
def _held(copy, *rows, shown=None):
    """One at a time for a copy (direction 140): every edit and the approval lock the same row, then look
    again that the copy is open and that the clauses in hand are still as the page showed them (direction 209)."""
    with transaction.atomic():
        if models.ConstitutionImport.objects.select_for_update().filter(
                pk=copy.pk, approved_at__isnull=True, set_aside_at__isnull=True).first() is None:
            raise CopyClosed
        for row in rows:
            place = row.position
            try:
                row.refresh_from_db()
            except models.ConstitutionClause.DoesNotExist:
                raise CopyMoved from None
            if row.position != place:
                raise CopyMoved
        if shown is not None and shown != _as_shown(copy, *rows):
            raise CopyMoved
        yield


def _one_at_a_time(view):
    """Say plainly, and change nothing, when the copy closed or moved under a request."""
    @wraps(view)
    def answer(request, org, *args, **kwargs):
        try:
            return view(request, org, *args, **kwargs)
        except CopyClosed:
            messages.error(request, CLOSED)
            return redirect("founding-continue", org=org)
        except CopyMoved:
            messages.error(request, MOVED)
            return redirect("founding-constitution-list", org=org)
    return answer


def revision(copy):
    """The copy exactly as it stands, as one short name: every clause and every answer. The approval form
    carries the name of the copy that was read, and an approval is taken only for that copy."""
    told = [[row.position, row.number, row.heading, row.words, row.checked, row.added_by_person, row.left_out_note]
            for row in copy.clauses.all()]
    told.append([[fact.pk, fact.clause_id, fact.confirmed, fact.entered] for fact in copy.facts.all()])
    return hashlib.sha256(json.dumps(told, ensure_ascii=False).encode()).hexdigest()


def confirmed_title(copy):
    """The constitution's title as the founder confirmed or corrected it, or as it was read where they were not asked."""
    fact = copy.facts.filter(key="title", clause__isnull=True, confirmed__isnull=False).order_by("id").first()
    said = ((fact.found if fact.confirmed else fact.entered) or "").strip() if fact else ""
    return said[:200] or copy.title


def _upload_page(request, journey, *, errors=(), refusal="", place="", status=200):
    return render(request, "core/founding/constitution_upload.html", {
        "journey": journey, "errors": list(errors), "refusal": refusal, "place": place,
        "question": templates.QUESTION, "places": templates.choices(database_now().date()),
        "elsewhere": templates.ELSEWHERE, "elsewhere_words": templates.ELSEWHERE_WORDS,
        "support": settings.INTEVIA_SUPPORT_ADDRESS,
    }, status=status)


def _keep(organisation, person, upload_name, data, place, row, reading, now):
    digest = hashlib.sha256(data).hexdigest()
    with transaction.atomic():
        original, _ = models.ConstitutionFile.objects.get_or_create(
            living_organism=organisation, sha256=digest, defaults=dict(
                name=os.path.basename(upload_name or "")[:200] or "constitution", kind=reading.kind,
                size=len(data), content=data, added_by=person, added_at=now))
        copy = models.ConstitutionImport.objects.create(
            living_organism=organisation, file=original, jurisdiction=place, template=row,
            title=reading.title[:200], pages=reading.pages, read_at=now,
            before_the_first_clause=reading.before_the_first_clause, could_not=list(reading.could_not))
        by_number = {}
        for position, clause in enumerate(reading.clauses, 1):
            kept = models.ConstitutionClause.objects.create(
                reading=copy, position=position, number=clause.number[:40], heading=clause.heading[:300],
                page=clause.page, kind=clause.kind[:40], words_read=clause.words, words=clause.words,
                unsure=list(clause.unsure))
            by_number.setdefault(clause.number, kept)
        models.ConstitutionFact.objects.bulk_create([
            models.ConstitutionFact(reading=copy, clause=by_number.get(fact.clause), key=fact.key[:40],
                                    label=fact.label[:80], found=fact.value, quote=fact.quote)
            for fact in reading.facts])
    return copy


@personal_response
@login_required(login_url="login")
@require_http_methods(["GET", "HEAD", "POST"])
def upload(request, org):
    found, answer = _founders_own(request, org)
    if answer:
        return answer
    organisation, journey = found
    if open_reading(organisation) is not None:
        return redirect("founding-constitution-list", org=org)
    if request.method != "POST":
        return _upload_page(request, journey)
    try:
        declared = int(request.META.get("CONTENT_LENGTH") or 0)
    except ValueError:
        declared = 0
    if declared > reader.MAX_BYTES + 65536:
        # Refused on its declared size. Django has already spooled the upload to a temporary file by its own
        # handlers; the file is not read into memory or kept.
        log.warning("Constitution file refused. Larger than the limit.")
        return _upload_page(request, journey, refusal=_shown(reader.REFUSALS["TOO_LARGE"]), status=400)
    place = request.POST.get("place", "")
    sent = request.FILES.get("file")
    errors = []
    if place not in dict(templates.choices(database_now().date())):
        errors.append(NO_PLACE)
    if sent is None:
        errors.append(NO_FILE)
    if errors:
        return _upload_page(request, journey, errors=errors, place=place, status=400)
    now = database_now()
    row = None if place == templates.ELSEWHERE else templates.in_effect(place, now.date())
    try:
        if sent.size > reader.MAX_BYTES:
            raise reader.Refused("TOO_LARGE")
        data = sent.read()
        reading = reader.read_apart(data, row.content if row else None)
    except reader.Refused as refused:
        log.warning("Constitution file refused. %s", refused.code)
        return _upload_page(request, journey, refusal=_shown(refused.sentence), place=place, status=400)
    try:
        _keep(organisation, request.intevia_identity, sent.name, data, place, row, reading, now)
    except IntegrityError:
        # A second press of the same upload: the first copy stands.
        log.warning("Constitution copy already open. This press kept nothing more.")
    return redirect("founding-constitution-list", org=org)


def _state(clause, facts):
    if clause.left_out_note:
        return "Left out"
    return CHECK if facts else READING


@personal_response
@login_required(login_url="login")
@require_http_methods(["GET", "HEAD", "POST"])
@_one_at_a_time
def clause_list(request, org):
    found, answer = _founders_own(request, org)
    if answer:
        return answer
    organisation, journey = found
    copy = open_reading(organisation)
    if copy is None:
        return redirect("founding-constitution", org=org)
    if request.method == "POST":
        if request.POST.get("act") == "start_again" and not journey["late"]:
            with _held(copy):
                models.ConstitutionImport.objects.filter(pk=copy.pk, approved_at__isnull=True).update(
                    set_aside_at=database_now())
            log.info("Constitution copy set aside by its founder.")
            return redirect("founding-constitution", org=org)
        return redirect("founding-constitution-list", org=org)
    facts = {}
    for fact in copy.facts.all():
        facts.setdefault(fact.clause_id, []).append(fact)
    rows = [{"clause": clause, "state": _state(clause, facts.get(clause.pk)),
             "first_words": " ".join(clause.words.split())[:90]} for clause in copy.clauses.all()]
    place = dict(templates.choices(copy.read_at.date())).get(copy.jurisdiction, copy.jurisdiction)
    return render(request, "core/founding/constitution_list.html", {
        "journey": journey, "copy": copy, "rows": rows, "place": place,
        "checked": sum(1 for row in rows if row["clause"].checked), "check": CHECK, "reading": READING,
        "elsewhere": copy.jurisdiction == templates.ELSEWHERE, "elsewhere_words": templates.ELSEWHERE_WORDS,
        "support": settings.INTEVIA_SUPPORT_ADDRESS,
    })


@personal_response
@login_required(login_url="login")
@require_http_methods(["GET", "HEAD", "POST"])
@_one_at_a_time
def clause(request, org, position):
    found, answer = _founders_own(request, org)
    if answer:
        return answer
    organisation, journey = found
    copy = open_reading(organisation)
    one = copy and copy.clauses.filter(position=position).first()
    if not one:
        return redirect("founding-constitution-list", org=org)
    if request.method == "POST":
        facts, shown = list(one.facts.all()), request.POST.get("shown", "")
    else:
        with _held(copy, one):  # What is shown, and its name, are read at one moment.
            facts, shown = list(one.facts.all()), _as_shown(copy, one)
    given = {"number": one.number, "heading": one.heading, "words": one.words}
    errors = []
    if request.method == "POST":
        given = {name: request.POST.get(name, "").strip() for name in given}
        if not given["number"] or len(given["number"]) > 40:
            errors.append(NO_NUMBER)
        if not given["words"]:
            errors.append(NO_WORDS)
        for fact in facts:
            said = request.POST.get(f"fact-{fact.pk}", "")
            fact.confirmed = {"yes": True, "no": False}.get(said)
            fact.entered = request.POST.get(f"entered-{fact.pk}", "").strip() if said == "no" else ""
        if any(fact.confirmed is None for fact in facts):
            errors.append(UNANSWERED)
        if not errors:
            with _held(copy, one, shown=shown):
                changed = models.ConstitutionClause.objects.filter(pk=one.pk, reading__approved_at__isnull=True).update(
                    number=given["number"], heading=given["heading"][:300],
                    words=given["words"].replace("\r\n", "\n").replace("\r", "\n"), checked=True)
                if changed:
                    for fact in facts:
                        fact.save(update_fields=["confirmed", "entered"])
            return redirect("founding-constitution-list", org=org)
    return render(request, "core/founding/constitution_clause.html", {
        "journey": journey, "copy": copy, "one": one, "facts": facts, "given": given, "errors": errors,
        "state": _state(one, facts), "shown": shown,
    }, status=400 if errors else 200)


JOINED = "The two clauses are joined. Check the joined clause."
SPLIT = "The clause is split in two. Check both."
NO_NOTE = "Say in a few words why this clause is left out."
NO_PLACE_TO_SPLIT = "Choose where the second clause starts."
NOT_ALL_CHECKED = "Check every clause before you approve. {left} still to check."
NOT_TICKED = "Tick the box to say you have checked INTEVIA's copy against your document."
MARK_IN_WORDS = ("Clause {number} has a line that begins with [# or §. INTEVIA uses those marks itself. "
                 "Put a word before it, then approve.")
STATEMENT = "I have checked INTEVIA's copy against our constitution, and it says what our document says."
_OWN_MARK = re.compile(r"(?m)^[ \t]*(?:\[#|§)")
_MONTHS = ("january", "february", "march", "april", "may", "june", "july", "august", "september", "october",
           "november", "december")


def _parts(words):
    # Where a clause can be split: at its lines, or at its sentences when it is one line.
    lines = [line for line in words.split("\n") if line.strip()]
    if len(lines) > 1:
        return lines, "\n"
    return [part for part in re.split(r"(?<=[.;])\s+", words.strip()) if part], " "


def _in_second(fact, first, second):
    """Whether a found rule's own sentence went to the second half of a split clause. Where the founder has
    corrected that sentence, it is the half that holds the sentence most like it."""
    said = " ".join(fact.quote.split())
    halves = [" ".join(half.split()) for half in (first, second)]
    if not said or said in halves[0]:
        return False
    if said in halves[1]:
        return True
    alike = [max((SequenceMatcher(None, said, " ".join(sentence.split()), autojunk=False).ratio()
                  for sentence in re.split(r"(?<=[.;])\s+|\n", half)), default=0) for half in (first, second)]
    return alike[1] > alike[0]


def _move(copy, start, by):
    # Positions are unique, so they are moved one at a time from the far end.
    later = copy.clauses.filter(position__gte=start).order_by("-position" if by > 0 else "position")
    for row in later:
        row.position += by
        row.save(update_fields=["position"])


@personal_response
@login_required(login_url="login")
@require_http_methods(["GET", "HEAD", "POST"])
@_one_at_a_time
def divide(request, org, position, do):
    found, answer = _founders_own(request, org)
    if answer:
        return answer
    organisation, journey = found
    copy = open_reading(organisation)
    one = copy and copy.clauses.filter(position=position).first()
    above = one and copy.clauses.filter(position=position - 1).first()
    if not one or do not in ("join", "split", "leave-out", "put-back") or (do == "join" and not above):
        return redirect("founding-constitution-list", org=org)
    rows = [one, above] if do == "join" else [one]
    if request.method == "POST":
        shown = request.POST.get("shown", "")
    else:
        with _held(copy, *rows):  # What is shown, and its name, are read at one moment.
            shown = _as_shown(copy, *rows)
    parts, glue = _parts(one.words)
    errors = []
    if request.method == "POST":
        with _held(copy, *rows, shown=shown):
            if do == "join":
                head = " ".join(filter(None, (one.number, one.heading)))
                above.words = "\n".join(filter(None, (above.words, head, one.words)))
                above.words_read = "\n".join(filter(None, (above.words_read, head, one.words_read)))
                above.unsure = [*above.unsure, f"A person joined clause {one.number} to this one."]
                above.checked = False
                above.save(update_fields=["words", "words_read", "unsure", "checked"])
                one.facts.update(clause=above)
                one.delete()
                _move(copy, position + 1, -1)
                messages_ = JOINED
                target = position - 1
            elif do == "split":
                try:
                    at = int(request.POST.get("at", ""))
                except ValueError:
                    at = 0
                number = request.POST.get("number", "").strip()
                if not 0 < at < len(parts):
                    errors.append(NO_PLACE_TO_SPLIT)
                if not number or len(number) > 40:
                    errors.append(NO_NUMBER)
                if not errors:
                    second = glue.join(parts[at:])
                    one.words, one.checked = glue.join(parts[:at]), False
                    one.unsure = [*one.unsure, f"A person split this clause. The second part is clause {number}."]
                    one.save(update_fields=["words", "checked", "unsure"])
                    _move(copy, position + 1, 1)
                    new = models.ConstitutionClause.objects.create(
                        reading=copy, position=position + 1, number=number,
                        heading=request.POST.get("heading", "").strip()[:300], page=one.page, words_read=second,
                        words=second, unsure=[f"A person split this from clause {one.number}."])
                    # Each rule INTEVIA found goes with its words, so that it is never cited to the other clause.
                    one.facts.filter(pk__in=[fact.pk for fact in one.facts.all()
                                             if _in_second(fact, one.words, second)]).update(clause=new)
                messages_ = SPLIT
                target = position
            elif do == "leave-out":
                note = request.POST.get("note", "").strip()
                if not note:
                    errors.append(NO_NOTE)
                else:
                    one.left_out_note, one.checked = note, True
                    one.save(update_fields=["left_out_note", "checked"])
                messages_, target = "", None
            else:
                one.left_out_note, one.checked = "", False
                one.save(update_fields=["left_out_note", "checked"])
                messages_, target = "", position
        if not errors:
            if messages_:
                messages.info(request, messages_)
            if target is None:
                return redirect("founding-constitution-list", org=org)
            return redirect("founding-constitution-clause", org=org, position=target)
    return render(request, "core/founding/constitution_change.html", {
        "journey": journey, "one": one, "above": above, "do": do, "parts": list(enumerate(parts)),
        "errors": errors, "given": request.POST, "shown": shown,
    }, status=400 if errors else 200)


@personal_response
@login_required(login_url="login")
@require_http_methods(["GET", "HEAD", "POST"])
@_one_at_a_time
def add(request, org):
    found, answer = _founders_own(request, org)
    if answer:
        return answer
    organisation, journey = found
    copy = open_reading(organisation)
    if copy is None:
        return redirect("founding-constitution", org=org)
    with _held(copy):
        rows, shown = list(copy.clauses.all()), _order(copy)
    given = {name: request.POST.get(name, "").strip() for name in ("number", "heading", "words", "after")}
    errors = []
    if request.method == "POST":
        try:
            after = int(given["after"] or 0)
        except ValueError:
            after = len(rows)
        after = min(max(after, 0), len(rows))
        if request.POST.get("shown", "") != shown:
            errors.append(MOVED_BEFORE_ADDING)
        if not given["number"] or len(given["number"]) > 40:
            errors.append(NO_NUMBER)
        if not given["words"]:
            errors.append(NO_WORDS)
        if not errors:
            with _held(copy):
                if _order(copy) != shown:
                    raise CopyMoved
                _move(copy, after + 1, 1)
                models.ConstitutionClause.objects.create(
                    reading=copy, position=after + 1, number=given["number"], heading=given["heading"][:300],
                    words=given["words"].replace("\r\n", "\n").replace("\r", "\n"), checked=True, added_by_person=True)
            return redirect("founding-constitution-list", org=org)
    return render(request, "core/founding/constitution_change.html", {
        "journey": journey, "do": "add", "rows": rows, "errors": errors, "given": given, "shown": shown,
    }, status=400 if errors else 200)


def _summary(copy):
    rows = list(copy.clauses.all())
    kept = [row for row in rows if not row.left_out_note]
    facts = list(copy.facts.all())
    return {
        "clauses": len(kept), "unchecked": sum(1 for row in rows if not row.checked),
        "added": [row.number for row in kept if row.added_by_person],
        "changed": [row.number for row in kept if not row.added_by_person and row.words != row.words_read],
        "left_out": [(row.number, row.left_out_note) for row in rows if row.left_out_note],
        "confirmed": sum(1 for fact in facts if fact.confirmed), "entered": sum(1 for fact in facts if fact.confirmed is False),
        "marked": next((row.number for row in kept if _OWN_MARK.search(row.words)), None),
    }


@personal_response
@login_required(login_url="login")
@require_http_methods(["GET", "HEAD", "POST"])
@_one_at_a_time
def approve(request, org):
    found, answer = _founders_own(request, org)
    if answer:
        return answer
    organisation, journey = found
    copy = open_reading(organisation)
    if copy is None:
        return redirect("founding-constitution", org=org)
    # One moment (direction 154): under the copy's lock, the title and date (which belong to no clause and
    # are confirmed here), what was checked, and the copy's name. Every showing of the page, a refusal
    # included, is made from these three, so the page and its approval speak of the same copy.
    with _held(copy):
        whole, summary, shown = list(copy.facts.filter(clause__isnull=True)), _summary(copy), revision(copy)
    errors = []
    if request.method == "POST":
        for fact in whole:
            said = request.POST.get(f"fact-{fact.pk}", "")
            fact.confirmed = {"yes": True, "no": False}.get(said)
            fact.entered = request.POST.get(f"entered-{fact.pk}", "").strip() if said == "no" else ""
        if summary["unchecked"]:
            errors.append(NOT_ALL_CHECKED.format(left=summary["unchecked"]))
        if summary["marked"]:
            errors.append(MARK_IN_WORDS.format(number=summary["marked"]))
        if any(fact.confirmed is None for fact in whole):
            errors.append(UNANSWERED)
        if request.POST.get("checked") != "yes":
            errors.append(NOT_TICKED)
        if not errors:
            with _held(copy):
                # Approve what was read: the form names the copy it showed, and only that copy is approved.
                same = request.POST.get("revision", "") == revision(copy)
                if same:
                    for fact in whole:
                        fact.save(update_fields=["confirmed", "entered"])
                    models.ConstitutionImport.objects.filter(pk=copy.pk, approved_at__isnull=True).update(
                        approved_at=database_now(), approved_by=request.intevia_identity, statement=STATEMENT)
            if not same:
                messages.error(request, CHANGED_SINCE)
                return redirect("founding-constitution-list", org=org)
            log.info("Constitution copy approved by its founder.")
            if not journey["late"]:
                messages.success(request, "Your copy is approved. Step 2 is filled in from it. Check it, then press Germinate.")
                return redirect("founding-germinate", org=org)
            if journey["next"] == progress.BORN:
                from core.founding import constitution_words
                return constitution_words.record_copy(request, org)
            messages.success(request, APPROVED_LATE)
            return redirect("founding-continue", org=org)
    return render(request, "core/founding/constitution_approve.html", {
        "journey": journey, "copy": copy, "summary": summary, "whole": whole, "errors": errors,
        "statement": STATEMENT, "revision": shown,
    }, status=400 if errors else 200)


def approved(organisation):
    return models.ConstitutionImport.objects.filter(
        living_organism=organisation, approved_at__isnull=False).order_by("-approved_at", "-pk").first()


def _iso(text):
    named = re.fullmatch(r"(\d{1,2})(?:st|nd|rd|th)?\s+([A-Za-z]+)\s+(\d{4})", text.strip())
    american = re.fullmatch(r"([A-Za-z]+)\s+(\d{1,2}),\s+(\d{4})", text.strip())
    slashed = re.fullmatch(r"(\d{1,2})/(\d{1,2})/(\d{4})", text.strip())
    try:
        if named and named[2].lower() in _MONTHS:
            day, month, year = int(named[1]), _MONTHS.index(named[2].lower()) + 1, int(named[3])
        elif american and american[1].lower() in _MONTHS:
            day, month, year = int(american[2]), _MONTHS.index(american[1].lower()) + 1, int(american[3])
        elif slashed:
            day, month, year = int(slashed[1]), int(slashed[2]), int(slashed[3])
        else:
            return ""
        return date(year, month, day).isoformat()
    except ValueError:
        return ""


def _source(fact):
    if fact.clause_id is None:
        return "From your constitution."
    page = f", page {fact.clause.page}" if fact.clause.page else ""
    return f"From your constitution, clause {fact.clause.number}{page}."


def size_differs(organisation, smallest, seats):
    # One plain sentence where the Board size the founder typed is not the size they confirmed from the clause.
    found, sources = filled(organisation)
    if not (found.get("smallest") and found.get("seats") and str(smallest).isdigit() and str(seats).isdigit()):
        return ""
    if (int(found["smallest"]), int(found["seats"])) == (int(smallest), int(seats)):
        return ""
    where = sources["smallest"].removeprefix("From your constitution, ").rstrip(".")
    where = f"Your constitution, {where}," if sources["smallest"].startswith("From your constitution, ") else (
        "Your constitution, as you checked it,")
    return (f"{where} says the Board has {found['smallest']} to {found['seats']} trustees. "
            f"You entered {smallest} to {seats}. INTEVIA follows what you entered.")


def filled(organisation):
    # Germinate's answers as the founder confirmed them, each with where it came from. Nothing unconfirmed fills anything.
    copy = approved(organisation)
    if copy is None:
        return {}, {}
    said = {}
    for fact in copy.facts.select_related("clause").filter(confirmed__isnull=False):
        value = fact.found if fact.confirmed else fact.entered
        if value and fact.key not in said:
            said[fact.key] = (value, _source(fact) if fact.confirmed else "As you entered it when you checked your constitution.")
    answers, sources = {"constitution": "yes"}, {}
    for key, field, shape in (("title", "title", lambda text: text[:200]), ("date", "date", _iso),
                              ("board_min", "smallest", lambda text: text if text.isdigit() else ""),
                              ("board_max", "seats", lambda text: text if text.isdigit() else "")):
        if key in said and shape(said[key][0]):
            answers[field], sources[field] = shape(said[key][0]), said[key][1]
    if "smallest" in answers or "seats" in answers:
        answers["board"] = "yes"
    return answers, sources

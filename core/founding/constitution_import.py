"""Read a founder's constitution from its file, and let them check INTEVIA's copy clause by clause."""

import hashlib
import json
import logging
import os
import re
import textwrap
from contextlib import contextmanager
from datetime import date
from difflib import SequenceMatcher
from functools import wraps

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import IntegrityError, OperationalError, connection, transaction
from django.db.models import Q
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
DOUBTED, CHECK, READING, CHECKED, LEFT_OUT = "Is this a clause?", "Check this", "Kept for reading", "Checked", "Left out"
# The list's groups in his order (capture YR), each with a line that says what it holds. The first two open by themselves.
GROUPS = ((DOUBTED, "These look wrong to INTEVIA. Decide on them first.", True),
          (CHECK, "INTEVIA found something here that it can act on. You confirm it.", True),
          (READING, "INTEVIA keeps these words for your members to read. It does not act on them.", False),
          (CHECKED, "You have checked these against your document.", False),
          (LEFT_OUT, "These are not in INTEVIA's copy. Your note is kept.", False))
# What INTEVIA found, in the few words a row of the list has room for.
SHORT = {"charity_name": "the charity's name", "board_min": "smallest Board", "board_max": "largest Board", "quorum": "quorum",
         "majority": "majority", "casting_vote": "casting vote", "term": "length of a term", "rotation": "retirement by rotation",
         "chosen_by_members": "who chooses trustees", "chosen_by_trustees": "who chooses trustees", "vacancy": "who fills a vacancy",
         "officers": "who chooses officers", "meeting_notice": "notice of meetings", "resignation_notice": "notice of a resignation",
         "amendment": "how it is changed", "date": "date"}
SETS_NONE = {"board_min": "It sets no smallest Board", "board_max": "It sets no largest Board", "quorum": "It sets no quorum"}
# "A casting vote but not a second vote" can be read in two ways, so it is asked (direction 249, his ruling). The first is how
# INTEVIA reads it. The vote itself is direction 245's, and reads "casting_meaning" below.
ONE_VOTE_DECIDES, ONLY_IF_NOT_ANSWERED = "ONE_VOTE_DECIDES", "ONLY_IF_NOT_ANSWERED"
MEANINGS = ((ONE_VOTE_DECIDES, "{who} has one vote, and when the votes are equal, that vote decides."),
            (ONLY_IF_NOT_ANSWERED, "{who} can use the casting vote only if they have not answered yet."))
SCAN_HELP = ("Turn it into a text file first: use the text recognition (OCR) in your scanner or PDF software, or ask an AI "
             "assistant to make a Word file from it. Then check every clause against your original.",
             "Your document may name people. Use a tool your charity trusts.")
APPROVED_LATE = "Your copy is approved. It is recorded as your constitution when your organisation is born."
PUT_RIGHT_LATER = ("A word copied wrongly is put right after Birth, once your organisation has a Board with a Chair, when "
                   "that Board checks INTEVIA's copy against your document.")
WAITING = "INTEVIA's copy of your constitution is waiting for you to check it."
# While the import is shut (direction 294): what each page says in place of the offer, and what the founder does meanwhile.
SHUT = ("INTEVIA does not read constitutions from their files yet, so nothing was changed. "
        "You can go on with Birthing without it.")
SHUT_BORN = "INTEVIA does not read constitutions from their files yet, so nothing was changed."
TYPE_IT = "INTEVIA does not read constitutions from their files yet. Type the answers below, from your own document."
KEPT_SHUT = ("INTEVIA's copy of your constitution is kept, but it cannot be checked or approved yet. "
             "You can go on without it.")
BY_HAND = ("INTEVIA follows no rule from your constitution yet, so its usual rules are shown. If your constitution says something else, "
           "enter its rules after Birth, before voting is switched on: open Organisation settings, then “How your "
           "organisation votes”, then “Record the rules by hand”.")
USUAL_RULES = ("These are INTEVIA's usual rules. If your organisation votes by other rules, enter them after Birth, before voting is "
               "switched on: open Organisation settings, then “How your organisation votes”, then “Record the rules by hand”.")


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
    if not progress.import_open():
        # Every page and every press of the import comes through here. Nothing is read, saved or approved.
        log.warning("Constitution import refused. It is shut on this site.")
        messages.warning(request, SHUT_BORN if journey["next"] == progress.BORN else SHUT)
        return None, redirect("founding-continue" if late else "founding-germinate", org=org)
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


def waits(organisation):
    """Whether this founder has a copy to check and approve now. While the import is shut, nobody has."""
    return progress.import_open() and open_reading(organisation) is not None


def kept_shut(organisation):
    """The sentence for a founder whose copy was open when the import was shut, or nothing."""
    return KEPT_SHUT if not progress.import_open() and open_reading(organisation) is not None else ""


class ImportShut(Exception):
    """Nothing about a constitution's copy is written while the import is shut, whoever asks."""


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
                       [[fact.pk, fact.confirmed, fact.entered, fact.meaning] for fact in row.facts.order_by("pk")]] for row in rows]]
    return hashlib.sha256(json.dumps(told, ensure_ascii=False).encode()).hexdigest()


def _order(copy):
    """The clauses' order as the Add page showed it, as one short name."""
    told = [copy.pk, [list(row) for row in copy.clauses.order_by("position").values_list("pk", "position")]]
    return hashlib.sha256(json.dumps(told).encode()).hexdigest()


@contextmanager
def _held(copy, *rows, shown=None):
    """One at a time for a copy (direction 140): every edit and the approval lock the same row, then look
    again that the copy is open and that the clauses in hand are still as the page showed them (direction 209)."""
    if not progress.import_open():
        raise ImportShut
    with transaction.atomic():
        try:
            with connection.cursor() as cursor:
                # Another request may be reading this same copy. This one waits for it a little, and then says so: a page
                # that waits holds one of the few threads that the site answers with (direction 274).
                cursor.execute("SET LOCAL lock_timeout = '3s'")
            open_ = models.ConstitutionImport.objects.select_for_update().filter(
                pk=copy.pk, approved_at__isnull=True, set_aside_at__isnull=True).first()
        except OperationalError:
            raise reader.Refused("BUSY") from None
        if open_ is None:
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
        except reader.Refused as refused:
            messages.error(request, refused.sentence)
            return redirect("founding-constitution-list", org=org)
    return answer


def revision(copy):
    """The copy exactly as it stands, as one short name: every clause and every answer. The approval form
    carries the name of the copy that was read, and an approval is taken only for that copy."""
    told = [[row.position, row.number, row.heading, row.words, row.checked, row.added_by_person, row.left_out_note]
            for row in copy.clauses.all()]
    told.append([[fact.pk, fact.clause_id, fact.confirmed, fact.entered, fact.meaning] for fact in copy.facts.all()])
    return hashlib.sha256(json.dumps(told, ensure_ascii=False).encode()).hexdigest()


def confirmed_title(copy):
    """The constitution's title as the founder confirmed or corrected it, or as it was read where they were not asked."""
    fact = copy.facts.filter(key="title", clause__isnull=True, confirmed__isnull=False).order_by("id").first()
    said = ((fact.found if fact.confirmed else fact.entered) or "").strip() if fact else ""
    return said[:200] or copy.title


def _upload_page(request, journey, *, errors=(), refusal="", more=(), place="", status=200):
    return render(request, "core/founding/constitution_upload.html", {
        "journey": journey, "errors": list(errors), "refusal": refusal, "refusal_lines": [refusal, *more], "place": place,
        "question": templates.QUESTION, "places": templates.choices(database_now().date()),
        "elsewhere": templates.ELSEWHERE, "elsewhere_words": templates.ELSEWHERE_WORDS,
        "support": settings.INTEVIA_SUPPORT_ADDRESS,
    }, status=status)


def _keep(organisation, person, upload_name, data, place, row, reading, now):
    if not progress.import_open():
        raise ImportShut
    digest = hashlib.sha256(data).hexdigest()
    with transaction.atomic():
        original, _ = models.ConstitutionFile.objects.get_or_create(
            living_organism=organisation, sha256=digest, defaults=dict(
                name=os.path.basename(upload_name or "")[:200] or "constitution", kind=reading.kind,
                size=len(data), content=data, added_by=person, added_at=now))
        copy = models.ConstitutionImport.objects.create(
            living_organism=organisation, file=original, jurisdiction=place, template=row,
            title=reading.title[:200], pages=reading.pages, read_at=now,
            before_the_first_clause=reading.before_the_first_clause, could_not=list(reading.could_not),
            clauses_found=len(reading.clauses), read_by=reader.EDITION)
        kept = []
        for position, clause in enumerate(reading.clauses, 1):
            kept.append(models.ConstitutionClause.objects.create(
                reading=copy, position=position, number=clause.number[:40], heading=clause.heading[:300],
                page=clause.page, last_page=clause.last_page, doubted=clause.doubted, kind=clause.kind[:40], section=clause.section, words_read=clause.words, words=clause.words,
                unsure=list(clause.unsure)))
        # Each fact goes to the clause it was read in, and not to another that carries the same number.
        models.ConstitutionFact.objects.bulk_create([
            models.ConstitutionFact(reading=copy, clause=None if fact.at is None else kept[fact.at], key=fact.key[:40],
                                    label=fact.label[:80], found=fact.value, quote=fact.quote, read_as=fact.read_as, why=fact.why)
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
        reading = reader.read_apart(data, row.content if row else None, person=request.intevia_identity.pk)
    except reader.Refused as refused:
        log.warning("Constitution file refused. %s", refused.code)
        return _upload_page(request, journey, refusal=_shown(refused.sentence), place=place, status=400,
                            more=SCAN_HELP if refused.code == "SCAN" else ())
    try:
        _keep(organisation, request.intevia_identity, sent.name, data, place, row, reading, now)
    except IntegrityError:
        # A second press of the same upload: the first copy stands.
        log.warning("Constitution copy already open. This press kept nothing more.")
    return redirect("founding-constitution-list", org=org)


def _plain(words):
    return " ".join(words.split())


def _template(copy):
    return copy.template.content if copy.template_id else None


def two_ways(fact):
    """Whether this rule can be read in two ways, so that "yes, that is what it says" is no answer yet."""
    return fact.key == "casting_vote" and fact.found.endswith(reader.NOT_A_SECOND)


def meanings(fact):
    who = "Whoever chairs the meeting" if fact.found.startswith(reader.WHO_CHAIRS_CASTS) else "The Chair"
    return [(code, words.format(who=who)) for code, words in MEANINGS] if two_ways(fact) else []


def casting_meaning(copy):
    """For the vote: what the approved copy's "a casting vote but not a second vote" means, or "" where no clause says that, or
    where the person entered a rule of their own."""
    return next((fact.meaning for fact in copy.facts.filter(key="casting_vote", confirmed=True, clause__left_out_note="").order_by("pk")
                 if two_ways(fact)), "")


# An answer holds only for the words it was given to (direction 266). What the page says where one no longer does.
AGAIN_WORDS = "The words changed after you answered, so INTEVIA asks again."
AGAIN_HEADING = "The heading changed after you answered, so INTEVIA asks again. A heading says whose rule this is, and when."
AGAIN_READER = "INTEVIA reads this better than when you answered, so it asks again."
AGAIN_ELSEWHERE = "Another clause changed after you answered, and it bears on this one."
FIRST_ASKED = "INTEVIA did not ask this when it first read your document."
# Words that say when, for whom or how far a rule holds. A sentence with one of them can change a rule it does not name.
_BEARS = re.compile(r"\b(?:only|except|unless|appl(?:y|ies)|following|committees?|until|during|while|first|if|where|when|provided|however|but|instead|save|subject"
                    r"|this|these|that|other than|notwithstanding|despite)\b", re.IGNORECASE)
_MAY_ANSWER = re.compile(rf"\d|\b(?:{reader.WORD_NUMBER}|all|every|each|half|third|quarter|most|majority|quorum|casting)\b", re.IGNORECASE)


def _stands_as(row):
    """The heading over a clause and its words, as an answer about it is given to them."""
    return (row.heading or row.section).strip() + "\n" + row.words


def _could_answer(key, sentence):
    """Whether a sentence could hold what was not found, or what the person entered for it."""
    about = reader._part_kind(sentence)
    if about and about != key and key in ("quorum", "majority", "casting_vote"):
        return False
    return bool(_MAY_ANSWER.search(sentence) or key in ("majority", "casting_vote") and re.search(r"\b(?:vot|agree|decid|decision|pass)", sentence, re.IGNORECASE))


def _bare(words):
    return _plain(words).rstrip(" .:").casefold()


def _no_longer(fact, row):
    """Why an answer that was given does not hold for the clause as it stands, or nothing where it does. The sentence it was
    given for is looked for by the caller; here it is what stands over it and around it."""
    if not fact.given_to:
        # Answered before INTEVIA kept what an answer was given to.
        return AGAIN_WORDS if not fact.quote and _touched(row) else ""
    heading, _, words = fact.given_to.partition("\n")
    if _bare(heading) != _bare(row.heading or row.section):
        return AGAIN_HEADING
    before, now = ({_plain(reader._LIST_LINE.sub("", one)) for one in re.split(r"(?<=[.;])\s+|\n", text) if one.strip()} for text in (words, row.words))
    changed = before ^ now
    if any(_BEARS.search(one) or not fact.quote and _could_answer(fact.key, one) for one in changed):
        return AGAIN_WORDS
    return ""


def _asked_again(why, fact):
    said = fact.found if fact.confirmed else fact.entered
    return f"{why} Your answer was {'“' + textwrap.shorten(said, 200, placeholder=' …') + '”' if said else 'that it does not say'}{'' if said.endswith('.') else '.'}"


def _touched(row):
    """Whether a person changed what a clause says: its words, a split, a join, or a clause of their own."""
    return bool(row.added_by_person or row.by_person or row.words != row.words_read)


def _compare(copy, touched):
    """The copy read for its rules again, as it now stands, beside what is kept for each clause (directions 237 and 266).
    For each clause in hand: the rules to ask about, the kept ones to take away, the answers that hold, with the fact INTEVIA
    now reads, the answers to ask for again, with why, and what INTEVIA is not sure of. A clause that is not in hand is here
    only where another clause now bears on a rule of it."""
    rows = [row for row in copy.clauses.all() if not row.left_out_note]
    wanted = {row.pk for row in touched}
    clauses = [reader.Clause(row.number, row.heading, row.page, row.words, last_page=row.last_page, section=row.section,
                             doubted="" if row.pk in wanted or row.checked else row.doubted) for row in rows]
    found = reader.read_again_apart(copy.title, copy.before_the_first_clause, clauses, _template(copy),
                                    person=copy.living_organism.founder_identity_id)
    kept, first = {}, copy.read_by != reader.EDITION
    for fact in copy.facts.all():
        kept.setdefault(fact.clause_id, []).append(fact)
    everything = [fact for facts in kept.values() for fact in facts]
    dated = any(fact.key == "date" for fact in everything)
    told = {}
    for index, row in enumerate(rows):
        read, left = [fact for fact in found if fact.at == index and not (fact.key == "date" and dated)], list(kept.get(row.pk, ()))
        if row.pk not in wanted:
            for one in left:
                # The same rule, read in the same words, where another clause now says something else about it, or no longer does.
                now = next((fact for fact in read if (fact.key, fact.label) == (one.key, one.label) and (one.found or one.read_as) == (fact.value or fact.read_as)
                            and (reader.about_elsewhere(one.why) != reader.about_elsewhere(fact.why) or one.found and reader.of_another_clause(fact))), None)
                if now:
                    new, gone, holds, *_ = told.setdefault(row.pk, ([], [], [], [], None))
                    if now.value and now.value == one.entered:
                        holds.append((one, now))  # The limit is gone, and what was entered is what the clause itself says.
                        continue
                    # An answer that waits to be given again is still said after a second change (direction 294).
                    new.append((now, _asked_again(AGAIN_ELSEWHERE, one) if one.confirmed is not None else one.asked_again))
                    gone.append(one)
            continue
        text, new, holds, again, gone = _plain(row.heading + "\n" + row.words), [], [], [], []
        for fact in read:
            if not (fact.value or fact.read_as or fact.quote) and any(one.key == fact.key and one.label == fact.label and one not in left for one in everything):
                continue  # The question for a thing no clause gives is asked once.
            same = next((one for one in left if (one.key, one.label, one.found, one.read_as, _plain(one.quote), "" if one.found else one.why)
                         == (fact.key, fact.label, fact.value, fact.read_as, _plain(fact.quote), "" if fact.value else fact.why)), None)
            if same is None:
                new.append(fact)
                continue
            left.remove(same)
            why = _no_longer(same, row) if same.confirmed is not None else ""
            if why:
                again.append((same, why, False))
            elif same.confirmed is not None:
                holds.append((same, fact))
        for one in left:
            why = _no_longer(one, row) or (AGAIN_READER if not one.given_to else AGAIN_WORDS)
            answer = one.found if one.confirmed else one.entered
            # The words changed and the answer fits them: "3" was entered, and the clause now says three. It holds.
            now = next((fact for fact in new if answer and (fact.key, fact.label, fact.value) == (one.key, one.label, answer)), None)
            if now and not _no_longer(one, row):
                new.remove(now)
                holds.append((one, now))
            elif any(fact.key == one.key and (fact.value or fact.read_as) for fact in new) or one.confirmed is None and one.quote:
                gone.append(one)  # What INTEVIA now reads is asked in its place.
            elif one.quote and _plain(one.quote) not in text:
                gone.append(one)  # Its own words are gone from the clause.
            elif one.confirmed is not None and (one.quote or _no_longer(one, row)):
                again.append((one, why, bool(one.quote)))  # The sentence is there, and INTEVIA no longer reads this rule in it.
        asked = []
        for fact in new:
            before = next((one for one in gone if one.key == fact.key and one.confirmed is not None), None)
            # A question that nobody has answered again yet keeps what it says of the earlier answer.
            waits_ = next((one.asked_again for one in sorted(gone, key=lambda one: one.label != fact.label) if one.key == fact.key and one.asked_again), "")
            why = _asked_again(_no_longer(before, row) or (AGAIN_READER if not before.given_to else AGAIN_WORDS), before) if before else (
                waits_ or (FIRST_ASKED if first and row.checked else ""))
            asked.append((fact, why))
        told[row.pk] = (asked, gone, holds, again, clauses[index].unsure)
    return told


def _read_again(copy, touched):
    """Bring what is kept to what the clauses now say. Called with the copy held. A clause with a question that nobody has
    answered is no longer checked. Returns whether any clause in hand has one, and the numbers of others that now have one."""
    told, others = _compare(copy, touched), []
    rows = {row.pk: row for row in touched}
    beside = [row for row in copy.clauses.filter(pk__in=[pk for pk in told if pk not in rows])]
    asked = False
    for row in [*touched, *beside]:
        if row.left_out_note:
            continue  # It is not in the copy. It is read when it is put back.
        new, gone, holds, again, doubts = told.get(row.pk, ((), (), (), (), None))
        models.ConstitutionFact.objects.filter(pk__in=[one.pk for one in gone]).delete()
        for one, fact in holds:
            models.ConstitutionFact.objects.filter(pk=one.pk).update(
                found=fact.value, quote=fact.quote, read_as=fact.read_as, why=fact.why, given_to=_stands_as(row))
        for one, why, unread in again:
            models.ConstitutionFact.objects.filter(pk=one.pk).update(
                confirmed=None, entered="", meaning="", given_to="", asked_again=_asked_again(why, one),
                **({"found": "", "quote": "", "read_as": "", "why": ""} if unread else {}))
        models.ConstitutionFact.objects.bulk_create([
            models.ConstitutionFact(reading=copy, clause=row, key=fact.key[:40], label=fact.label[:80], found=fact.value,
                                    quote=fact.quote, read_as=fact.read_as, why=fact.why, asked_again=why) for fact, why in new])
        for one in row.facts.filter(key="casting_vote", confirmed=True, meaning=""):
            if two_ways(one):
                models.ConstitutionFact.objects.filter(pk=one.pk).update(confirmed=None)
        if doubts is not None:
            row.unsure = [note for note in row.unsure if note not in reader.RULE_NOTES] + list(doubts)
        if row.facts.filter(confirmed__isnull=True).exists():
            others += [row.number] if row.pk not in rows and row.checked else []
            row.checked, asked = False, asked or row.pk in rows
        row.save(update_fields=["unsure", "checked"])
    return asked, others


def _to_ask_again(copy):
    """The clauses that are marked as checked and hold an answer that no longer fits their words, or a question nobody answered."""
    rows = [row for row in copy.clauses.all() if row.checked and not row.left_out_note]
    open_ = set(copy.facts.filter(clause__isnull=False, confirmed__isnull=True).values_list("clause_id", flat=True))
    # A rule that can be read in two ways, and was answered with "yes" before INTEVIA asked which.
    open_ |= {fact.clause_id for fact in copy.facts.filter(key="casting_vote", confirmed=True, meaning="") if two_ways(fact)}
    given = {}
    for fact in copy.facts.filter(clause__isnull=False, confirmed__isnull=False):
        given.setdefault(fact.clause_id, []).append(fact.given_to)
    touched = [row for row in rows if _touched(row) or any(one != _stands_as(row) for one in given.get(row.pk, ()))]
    told = _compare(copy, touched) if touched else {}
    return [row for row in rows if row.pk in open_ or any(told.get(row.pk, ((), (), (), ()))[at] for at in (0, 1, 3))]


NOT_COMPARED = ("INTEVIA could not compare this copy with what it reads now, so it cannot be approved yet. Nothing is lost. "
                "Open it again in a minute. If it still says this, start again with your file.")
COMPARED = ("INTEVIA reads constitutions better than when it first read yours. It compared this copy with what it reads now. "
            "{which} to answer before you approve. Your other answers stand.")


def _open_copy(request, organisation):
    """The copy that is open. One read by an earlier edition of the reader is first compared, clause by clause, with what
    INTEVIA reads now, and each difference is asked. The clauses stay divided as they are, with every word."""
    copy = open_reading(organisation)
    if copy is None or copy.read_by == reader.EDITION:
        return copy
    with _held(copy):
        copy.refresh_from_db()
        if copy.read_by != reader.EDITION:
            before = set(copy.clauses.filter(checked=True, left_out_note="").values_list("pk", flat=True))
            try:
                _read_again(copy, [row for row in copy.clauses.all() if not row.left_out_note and not row.doubted])
            except reader.Refused as refused:
                # The copy can be looked at, and is not approved until it has been compared.
                log.warning("Constitution copy not compared. %s", refused.code)
                messages.error(request, NOT_COMPARED)
                return copy
            copy.read_by = reader.EDITION
            copy.save(update_fields=["read_by"])
            now = list(copy.clauses.filter(pk__in=before, checked=False).values_list("number", flat=True))
            if now:
                messages.info(request, COMPARED.format(which=_with_questions(now)))
    return copy


def _with_questions(numbers):
    return f"Clause{'' if len(numbers) == 1 else 's'} {reader._listed(numbers)} {'has' if len(numbers) == 1 else 'have'} questions"


def _say_others(request, numbers):
    if numbers:
        messages.info(request, f"{_with_questions(numbers)} to answer again, because of what this clause now says.")


def _state(clause, facts):
    if clause.left_out_note:
        return LEFT_OUT
    if clause.checked:
        return CHECKED
    return DOUBTED if clause.doubted else CHECK if facts else READING


def _notes(clause):
    """INTEVIA's doubts about a clause, and what the founder did to it. An older copy keeps both in one list."""
    theirs = [note for note in clause.unsure if note.startswith("A person ")]
    return [note for note in clause.unsure if note not in theirs], [*theirs, *clause.by_person]


def _row(clause, facts):
    """One clause as the list shows it. A checked clause says no more than that."""
    state = _state(clause, facts)
    about = [clause.pages.capitalize()] if clause.pages else []
    if clause.added_by_person:
        about.append("Added by you")
    if state == DOUBTED:
        about.append(clause.doubted.rstrip("."))
    elif state == CHECK:
        found = ", ".join(dict.fromkeys(SHORT.get(fact.key, fact.label.lower()) for fact in facts))
        about.append(found[:1].upper() + found[1:])
    elif state == LEFT_OUT:
        about.append("Your note: " + clause.left_out_note)
    if state in (CHECK, READING):
        about += ["INTEVIA is not sure: " + note for note in _notes(clause)[0] if note != reader.BRACKETS]
    return {"clause": clause, "state": state, "about": " · ".join(about),
            "first_words": textwrap.shorten(clause.words, 90, placeholder="")}


def _what_to_do(copy, rows):
    """The first lines of the list: how many clauses, and the steps that are left, in order."""
    held = {state: sum(row["state"] == state for row in rows) for state, *_ in GROUPS}
    steps = []
    if held[DOUBTED]:
        steps.append(f"Look at “{DOUBTED}”. Leave out anything that is not one.")
    if held[CHECK]:
        steps.append(f"Answer the questions under “{CHECK}”. INTEVIA will act on your answers.")
    if held[READING]:
        steps.append("Read the rest, and save each one as checked." if steps else "Read each one, and save it as checked.")
    if not steps:
        return "Every clause is checked. Go to approval, and approve them all together.", []
    now = len(rows) - held[LEFT_OUT]
    found = copy.clauses_found
    many = f"{now} clause{'' if now == 1 else 's'}"
    said = (f"INTEVIA found {found} clause{'' if found == 1 else 's'}." + ("" if found == now else f" With your changes there are {now}.")
            if found is not None else f"There {'is' if now == 1 else 'are'} {many}.")
    return said + " You check every one, then approve them all together.", steps


def _ask_to_start_again(request, copy, journey):
    # One press set every checked clause aside. It is asked once, with what is lost.
    kept = copy.clauses.filter(left_out_note="")
    return render(request, "core/founding/constitution_change.html", {
        "journey": journey, "do": "start-again", "copy": copy, "checked": kept.filter(checked=True).count()})


@personal_response
@login_required(login_url="login")
@require_http_methods(["GET", "HEAD", "POST"])
@_one_at_a_time
def clause_list(request, org):
    found, answer = _founders_own(request, org)
    if answer:
        return answer
    organisation, journey = found
    copy = _open_copy(request, organisation)
    if copy is None:
        return redirect("founding-constitution", org=org)
    if request.method == "POST":
        if request.POST.get("act") == "start_again" and not journey["late"]:
            if request.POST.get("sure") != "yes":
                return _ask_to_start_again(request, copy, journey)
            with _held(copy):
                models.ConstitutionImport.objects.filter(pk=copy.pk, approved_at__isnull=True).update(
                    set_aside_at=database_now())
            log.info("Constitution copy set aside by its founder.")
            return redirect("founding-constitution", org=org)
        return redirect("founding-constitution-list", org=org)
    facts = {}
    for fact in copy.facts.all():
        facts.setdefault(fact.clause_id, []).append(fact)
    rows = [_row(clause, facts.get(clause.pk, ())) for clause in copy.clauses.all()]
    groups = [{"label": label, "about": about, "open": opened, "rows": [row for row in rows if row["state"] == label]}
              for label, about, opened in GROUPS]
    start, steps = _what_to_do(copy, rows)
    place = dict(templates.choices(copy.read_at.date())).get(copy.jurisdiction, copy.jurisdiction)
    return render(request, "core/founding/constitution_list.html", {
        "journey": journey, "copy": copy, "place": place,
        # A clause left out is not one to check: both counts are of the others, and it has its own group.
        "rows_count": sum(1 for row in rows if row["state"] != LEFT_OUT),
        "checked": sum(1 for row in rows if row["state"] == CHECKED), "start": start, "steps": steps,
        "groups": [group for group in groups if group["rows"]],
        "elsewhere": copy.jurisdiction == templates.ELSEWHERE, "elsewhere_words": templates.ELSEWHERE_WORDS,
        "support": settings.INTEVIA_SUPPORT_ADDRESS,
    })


def _now(one, given, words):
    return (given["heading"][:300] or one.section).strip() + "\n" + words


def _move_section(copy, one, heading):
    """Where clauses have no headings of their own, a small heading rules the clauses under it. When it is changed on the
    clause that carries it, they stand under the new one, and their answers were given under the old. Returns them."""
    before, under = one.heading.strip(), []
    if not before or one.section.strip() != before or before == heading:
        return []
    one.section = heading
    for row in copy.clauses.filter(position__gt=one.position):
        if row.heading or row.section.strip() != before:
            break
        row.section = heading
        row.save(update_fields=["section"])
        under.append(row)
    return [row for row in under if not row.left_out_note]


def _said(fact):
    """What was found, as a person says it, where INTEVIA reads a quorum whole. Its own sentence always stands under it."""
    from core import voting_rules

    if fact.key != "quorum" or not fact.found:
        return fact.found
    setting = voting_rules._quorum(fact.found)[0]
    share = (setting or {}).get("share")
    if not share:
        return fact.found
    who = "members" if voting_rules._body(fact)[0] == "MEMBERS" else "trustees"
    said = voting_rules.take_part_words({**setting, **share}, who).rstrip(".")
    return said.replace("At least ", "", 1)


@personal_response
@login_required(login_url="login")
@require_http_methods(["GET", "HEAD", "POST"])
@_one_at_a_time
def clause(request, org, position):
    found, answer = _founders_own(request, org)
    if answer:
        return answer
    organisation, journey = found
    copy = _open_copy(request, organisation)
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
        given = {name: request.POST.get(name, "").strip().replace("\r\n", "\n").replace("\r", "\n") for name in given}
        # A clause whose words change is read again, and so is one INTEVIA doubted and the person keeps.
        anew = (given["heading"][:300], given["words"]) != (one.heading.strip(), one.words.strip()) or bool(one.doubted)
        if not given["number"] or len(given["number"]) > 40:
            errors.append(NO_NUMBER)
        if not given["words"] and (one.words_read or not given["heading"]):
            # A clause that is a heading and nothing more, in the document itself, has no words to give.
            errors.append(NO_WORDS)
        stood, new_words = _stands_as(one), given["words"] if anew else one.words
        for fact in facts:
            said, before = request.POST.get(f"fact-{fact.pk}", ""), (fact.confirmed, fact.entered)
            # "Yes" is said to what the page showed. What the person enters now, they enter for the words they send with it.
            fact.given_to = stood
            if not fact.found:
                # Nothing is offered here, so there is nothing to say yes to: the person enters it, or says it is not there.
                fact.entered = request.POST.get(f"entered-{fact.pk}", "").strip()
                fact.confirmed = False if fact.entered or said == "none" else None
                fact.given_to = _now(one, given, new_words) if (fact.confirmed, fact.entered) != before else stood
                continue
            fact.confirmed = {"yes": True, "no": False}.get(said)
            fact.meaning = ""
            if two_ways(fact):
                # The choice of a meaning is the yes. "Yes" alone does not say which.
                fact.meaning = said if said in (ONE_VOTE_DECIDES, ONLY_IF_NOT_ANSWERED) else ""
                fact.confirmed = True if fact.meaning else False if said == "no" else None
            fact.entered = request.POST.get(f"entered-{fact.pk}", "").strip() if said == "no" else ""
            if fact.confirmed is False and (fact.confirmed, fact.entered) != before:
                fact.given_to = _now(one, given, new_words)
        if any(fact.confirmed is None for fact in facts):
            errors.append(UNANSWERED)
        if not errors:
            asked, kept, others = False, bool(one.doubted), []
            too_much = _too_much(given)
            if too_much:
                errors.append(too_much)
        if not errors:
            try:
                with _held(copy, one, shown=shown):
                    under = _move_section(copy, one, given["heading"][:300])
                    one.number, one.heading, one.words, one.checked = given["number"], given["heading"][:300], given["words"], True
                    if kept:
                        one.doubted, one.by_person = "", [*one.by_person, KEPT_AS_CLAUSE]
                    one.save(update_fields=["number", "heading", "words", "checked", "doubted", "by_person", "section"])
                    for fact in facts:
                        fact.asked_again = ""
                        fact.save(update_fields=["confirmed", "entered", "meaning", "given_to", "asked_again"])
                    if anew:
                        asked, others = _read_again(copy, [one])
                    if under:
                        others = [*others, *_read_again(copy, under)[1], *(row.number for row in under if not row.checked)]
            except reader.Refused as refused:
                # Nothing was saved. The page shows what was typed, with why.
                errors.append(refused.sentence)
                one.refresh_from_db()
        if not errors:
            _say_others(request, others)
            if asked:
                messages.info(request, KEPT_ASKED if kept else CHANGED_ASKED)
                return redirect("founding-constitution-clause", org=org, position=one.position)
            return redirect("founding-constitution-list", org=org)
    doubts, theirs = _notes(one)
    for fact in facts:
        fact.said, fact.none_said = _said(fact), SETS_NONE.get(fact.key, "It does not say")
        fact.meanings = meanings(fact)
    return render(request, "core/founding/constitution_clause.html", {
        "journey": journey, "copy": copy, "one": one, "facts": facts, "given": given, "errors": errors,
        "state": _state(one, facts), "shown": shown, "doubts": doubts, "theirs": theirs, "question": _state(one, facts) in (DOUBTED, CHECK),
    }, status=400 if errors else 200)


NOT_READ_IN_TIME = ("INTEVIA could not read these words in time, so nothing was changed. The clauses stand as they did. "
                    "Split them into shorter clauses, or make them shorter, then try again.")


def _too_much(given):
    """The sentence that refuses words too long to read, before anything is read or held."""
    return reader.REFUSALS["TOO_MANY_WORDS"] if len(given.get("words", "")) > reader.MOST_WORDS else ""


KEPT_AS_CLAUSE = "INTEVIA was not sure that this is a clause. You kept it."
KEPT_ASKED = "You kept this clause, so INTEVIA read it for its rules. Answer what it found."
CHANGED_ASKED = "The words changed, so INTEVIA read this clause again. Your words are saved. Answer what it found."
ADDED_ASKED = "Your clause is added, and INTEVIA read it for its rules. Answer what it found."
ASKED_AGAIN = ("Nothing was approved. {which} questions to answer, because the words changed after the answers were given. "
               "Open {it}, and answer what INTEVIA found.")
JOINED = "The two clauses are joined. Check the joined clause."
SPLIT = "The clause is split into {many}. Check each one."
SPLIT_LEFT_OUT = "The clause is split into {many}. Every part is still left out, with your note. Put back each part that belongs."
JOINED_LEFT_OUT = "The two clauses are joined, and left out. Your note is kept."
SAY_WHICH = "Say whether the joined clause is in INTEVIA's copy or left out."
NO_NOTE = "Say in a few words why this clause is left out."
NO_PLACE_TO_SPLIT = "Tick at least one line where a new clause starts."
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


# Inside a line, a new clause can start where a sentence ends and a number and a capital letter follow: "monthly. 4 Money".
_RAN_ON = re.compile(r"(?<=[.;:])[ \t]+(?=\d{1,3}[A-Z]?\.?[ \t]+[“\"‘']?[A-Z]|\d{1,3}(?:\.\d{1,3})+\.?[ \t])")


def _places(words):
    """Where a clause can be split: each place's words, and what stood before them: the start, a new line or a space."""
    lines, glue = _parts(words)
    if glue == " ":
        return [(line, " " if at else "") for at, line in enumerate(lines)]
    return [(piece, "" if not at and not place else " " if place else "\n")
            for at, line in enumerate(lines) for place, piece in enumerate(_RAN_ON.split(line))]


def _together(places):
    return "".join((glue if at else "") + words for at, (words, glue) in enumerate(places))


def _pieces(one, ticked):
    """The clause as it would stand after the split: its own part first, then one for each ticked line, with the number
    and the heading that the document's own words give it. The first lines of a run-on clause can be "4 Money": then
    "Money" is its heading. A number that goes into its own box leaves the words, and is not lost."""
    places = _places(one.words)
    own = reader.own_numbers([(words, glue != " ") for words, glue in places], one.number)
    ends = [*ticked[1:], len(places)]
    pieces = [{"at": 0, "number": one.number, "heading": one.heading, "words": _together(places[:ticked[0]]) if ticked else one.words}]
    for at, end in zip(ticked, ends):
        number, rest = own[at]
        whole = _together(places[at:end])
        heading, words = "", whole
        if number:
            # A whole number, a few words with no stop, and more lines under them: a heading.
            if re.fullmatch(r"\d{1,3}[A-Z]?", number) and rest[:1].isupper() and end > at + 1 and len(rest.split()) <= 18 \
                    and not rest.endswith((".", ";", ":", ",")):
                heading, words = rest, _together(places[at + 1:end])
            else:
                words = _together([(rest, ""), *places[at + 1:end]] if rest else places[at + 1:end])
        pieces.append({"at": at, "number": number, "heading": heading, "words": words, "whole": whole, "own": (number, heading)})
    return pieces


def _place_for(fact, pieces):
    """Which part of a split clause holds a found rule's own sentence. Where the founder has corrected that sentence,
    it is the part that holds the sentence most like it. A rule that was not found stays with the first."""
    said = " ".join(fact.quote.split())
    if not said:
        return 0
    held = [" ".join(piece["whole"].split()) if "whole" in piece else " ".join(piece["words"].split()) for piece in pieces]
    within = next((at for at, words in enumerate(held) if said in words), None)
    if within is not None:
        return within
    alike = [max((SequenceMatcher(None, said, " ".join(sentence.split()), autojunk=False).ratio()
                  for sentence in re.split(r"(?<=[.;])\s+|\n", piece.get("whole", piece["words"]))), default=0) for piece in pieces]
    return max(range(len(alike)), key=alike.__getitem__)


def _split(copy, one, pieces):
    # Called with the copy held. Every word goes to one part, and each found rule goes with its own sentence.
    facts, numbers = list(one.facts.all()), [piece["number"] for piece in pieces[1:]]
    # Both halves of a clause that was left out stay out, each with the note, and each can be put back (direction 266).
    out = one.left_out_note
    one.words, one.checked = pieces[0]["words"], bool(out)
    one.by_person = [*one.by_person, f"You split this clause. The rest is clause{'' if len(numbers) == 1 else 's'} {reader._listed(numbers)}."]
    one.save(update_fields=["words", "checked", "by_person"])
    _move(copy, one.position + 1, len(pieces) - 1)
    rows = [one]
    for place, piece in enumerate(pieces[1:], 1):
        # Where the person gives another number or heading than the document's own, the document's stays in the words.
        words = piece["words"] if piece["own"] == (piece["number"], piece["heading"]) or (
            piece["own"][0] == piece["number"] and not piece["own"][1]) else piece["whole"]
        rows.append(models.ConstitutionClause.objects.create(
            reading=copy, position=one.position + place, number=piece["number"], heading=piece["heading"], page=one.page,
            last_page=one.last_page, section=one.section, words_read=words, words=words,
            left_out_note=out, checked=bool(out), by_person=[f"You split this from clause {one.number}."]))
    for fact in facts:
        fact.clause = rows[_place_for(fact, pieces)]
        fact.save(update_fields=["clause"])
    # A clause from a split is read for its rules like every other. What was answered and still stands keeps its answer.
    return _read_again(copy, rows)[1]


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
    copy = _open_copy(request, organisation)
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
    parts = [words for words, _ in _places(one.words)]
    errors, pieces, ticked = [], [], []
    ask_first, others = False, []
    if request.method == "POST":
        try:
            with _held(copy, *rows, shown=shown):
                if do == "join" and bool(one.left_out_note) != bool(above.left_out_note) and request.POST.get("joined") not in ("in", "out"):
                    errors.append(SAY_WHICH)
                elif do == "join":
                    notes = list(dict.fromkeys(filter(None, (above.left_out_note, one.left_out_note))))
                    out = "" if not notes or request.POST.get("joined") == "in" and not (one.left_out_note and above.left_out_note) else " ".join(notes)
                    head = " ".join(filter(None, (one.number, one.heading)))
                    above.words = "\n".join(filter(None, (above.words, head, one.words)))
                    above.words_read = "\n".join(filter(None, (above.words_read, head, one.words_read)))
                    above.by_person = [*above.by_person, f"You joined clause {one.number} to this one."]
                    above.checked, above.last_page, above.left_out_note = bool(out), one.last_page or above.last_page, out
                    above.save(update_fields=["words", "words_read", "by_person", "checked", "last_page", "left_out_note"])
                    one.facts.update(clause=above)
                    one.delete()
                    _move(copy, position + 1, -1)
                    others = _read_again(copy, [above])[1]
                    messages_ = JOINED_LEFT_OUT if out else JOINED
                    target = None if out else position - 1
                elif do == "split":
                    ticked = sorted({int(at) for at in request.POST.getlist("at") if at.isdigit() and 0 < int(at) < len(parts)})
                    pieces = _pieces(one, ticked)
                    for piece in pieces[1:]:
                        # What the person typed for a line stays with that line, whatever else is ticked since.
                        piece["number"] = request.POST.get(f"number-{piece['at']}", piece["number"]).strip()
                        piece["heading"] = request.POST.get(f"heading-{piece['at']}", piece["heading"]).strip()[:300]
                    if not ticked:
                        errors.append(NO_PLACE_TO_SPLIT)
                    elif request.POST.get("named", "") != ",".join(map(str, ticked)):
                        # The page has not yet shown these clauses with their numbers. Nothing is split unseen.
                        ask_first = True
                    elif any(not piece["number"] or len(piece["number"]) > 40 for piece in pieces[1:]):
                        errors.append(NO_NUMBER)
                    if not errors and not ask_first:
                        others = _split(copy, one, pieces)
                    messages_ = (SPLIT_LEFT_OUT if one.left_out_note else SPLIT).format(many=len(pieces))
                    target = None if one.left_out_note else position
                elif do == "leave-out":
                    note = request.POST.get("note", "").strip()
                    if not note:
                        errors.append(NO_NOTE)
                    else:
                        one.left_out_note, one.checked = note, True
                        one.save(update_fields=["left_out_note", "checked"])
                        others = _read_again(copy, [])[1]
                    messages_, target = "", None
                else:
                    one.left_out_note, one.checked = "", False
                    one.save(update_fields=["left_out_note", "checked"])
                    others = _read_again(copy, [one])[1]
                    messages_, target = "", position
        except reader.Refused as refused:
            # Nothing was changed: the clauses stand as they did, and are shown as they stand.
            errors.append(refused.sentence if refused.code in reader.TRY_AGAIN else NOT_READ_IN_TIME)
            one, above = copy.clauses.filter(position=position).first(), copy.clauses.filter(position=position - 1).first()
        if not errors and not ask_first:
            if messages_:
                messages.info(request, messages_)
            _say_others(request, others)
            if target is None:
                return redirect("founding-constitution-list", org=org)
            return redirect("founding-constitution-clause", org=org, position=target)
    return render(request, "core/founding/constitution_change.html", {
        "journey": journey, "one": one, "above": above, "do": do,
        "one_is_out": do == "join" and bool(one.left_out_note) != bool(above.left_out_note),
        "parts": [(index, words, index in ticked) for index, words in enumerate(parts)],
        "pieces": pieces if ticked else [], "named": ",".join(map(str, ticked)),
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
    copy = _open_copy(request, organisation)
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
        if _too_much(given):
            errors.append(_too_much(given))
        if not errors:
            try:
                with _held(copy):
                    if _order(copy) != shown:
                        raise CopyMoved
                    _move(copy, after + 1, 1)
                    one = models.ConstitutionClause.objects.create(
                        reading=copy, position=after + 1, number=given["number"], heading=given["heading"][:300],
                        words=given["words"].replace("\r\n", "\n").replace("\r", "\n"), checked=True, added_by_person=True)
                    asked, others = _read_again(copy, [one])
            except reader.Refused as refused:
                errors.append(refused.sentence)
        if not errors:
            _say_others(request, others)
            if asked:
                messages.info(request, ADDED_ASKED)
                return redirect("founding-constitution-clause", org=org, position=one.position)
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
        "confirmed": sum(1 for fact in facts if fact.confirmed), "entered": sum(1 for fact in facts if fact.confirmed is False and (fact.found or fact.entered)),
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
    copy = _open_copy(request, organisation)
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
        if copy.read_by != reader.EDITION:
            errors.append(NOT_COMPARED)
        if summary["unchecked"]:
            errors.append(NOT_ALL_CHECKED.format(left=summary["unchecked"]))
        if summary["marked"]:
            errors.append(MARK_IN_WORDS.format(number=summary["marked"]))
        if any(fact.confirmed is None for fact in whole):
            errors.append(UNANSWERED)
        if request.POST.get("checked") != "yes":
            errors.append(NOT_TICKED)
        if not errors:
            try:
                with _held(copy):
                    again = _to_ask_again(copy)
                    if again:
                        _read_again(copy, again)
            except reader.Refused as refused:
                errors.append(refused.sentence if refused.code in reader.TRY_AGAIN else NOT_COMPARED)
        if not errors:
            if again:
                numbers = reader._listed([row.number for row in again])
                messages.error(request, ASKED_AGAIN.format(
                    which=f"Clause {numbers} has" if len(again) == 1 else f"Clauses {numbers} have", it="it" if len(again) == 1 else "each one"))
                return redirect("founding-constitution-list", org=org)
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
    page = f", {fact.clause.pages}" if fact.clause.pages else ""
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
    # A clause left out is not in the copy, and fills nothing.
    for fact in copy.facts.select_related("clause").filter(Q(clause__isnull=True) | Q(clause__left_out_note=""), confirmed__isnull=False):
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

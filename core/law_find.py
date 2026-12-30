"""Find a law: the one search over the laws that a reader may open.

The page "Organisation laws" uses it, and so may any form that needs a law. ``asked`` reads the fields from what a
page or a form sent. ``find`` gives the choices and the laws found. ``core/components/law_find_fields.html`` draws the
fields with no form around them, so they can stand inside another form. ``prefix`` keeps their names apart there.

Only laws that ``library_laws.our_laws`` has released to this reader are ever looked at, and of each only the words
that its own page would show this reader. Nothing here counts or hints at anything else.
"""
from datetime import date, timedelta, timezone
import re
from unicodedata import combining, normalize

from django.db import connections, transaction
from django.urls import reverse
from django.utils.safestring import SafeString

from core import models
from src.intevia.services import _record_names, library_laws, member_navigation

NOW, PAST, BOTH = "now", "past", "all"
SHOW = [(NOW, "In force now"), (PAST, "No longer in force"), (BOTH, "Both")]
#: Who keeps a law, by the owner that its record holds (question 3 of return 581, accepted in capture ALK).
KEEPERS = {"MEMBERS": "The members", "GOVERNANCE": "The Board", "LO_COORDINATOR": "The Organisation Coordinator",
           "CIRCLE": "A Circle", "PARENT_LO": "The organisation", "INTEVIA": "INTEVIA"}
NOT_A_DAY = "This is not a day in the calendar."
NOT_A_CHOICE = "This is not one of the choices. Choose again."
WRONG_WAY = "This day is before the first one."
ABOUT = 160  # Characters of wording shown with a law that was found.


def asked(data, prefix=""):
    def said(name):
        value = data.get(prefix + name, "").replace("\0", "")
        return value if name == "words" else " ".join(value.split())[:200]

    wanted = {name: said(name) for name in ("words", "kind", "circle", "held", "from", "to")}
    if len(wanted["words"]) <= 200:
        wanted["words"] = " ".join(wanted["words"].split())
    wanted["show"] = said("show") or NOW
    return {**wanted, "prefix": prefix, "any": any(value for name, value in wanted.items() if name != "show") or wanted["show"] != NOW}


def _fold(text):
    if text.isascii():
        return text.lower()
    return "".join(letter for letter in normalize("NFKD", text) if not combining(letter)).casefold()


def _day(moment):
    return f"{moment.astimezone(timezone.utc):%d %B %Y}".lstrip("0")


def _lives(org, bindings, known, alias):
    # When each law began to apply here, and when it ended. Past laws are asked for with bindings=None. An inherited
    # law can be older than the organisation, as in library_laws._version_coordinates.
    with connections[alias].cursor() as cursor:
        cursor.execute("""
            SELECT b.binding_uuid, greatest(b.in_force_from, life.first_at), ending.end_at
              FROM public.core_livingorganism subject
              JOIN public.core_organismlawbinding b ON (b.organism_id=subject.id OR b.scope_kind='PLATFORM')
              JOIN public.core_livingorganismevent adoption ON adoption.id=b.adoption_event_id
              CROSS JOIN LATERAL (SELECT min(e.effective_at) AS first_at FROM public.core_livingorganismevent e
                                   WHERE e.living_organism_id=subject.id AND e.recorded_at<=%(known)s) life
              LEFT JOIN LATERAL (SELECT e.effective_at AS end_at FROM public.core_organismlawending x
                                   JOIN public.core_livingorganismevent e ON e.id=x.end_event_id
                                  WHERE x.binding_id=b.binding_uuid AND e.recorded_at<=%(known)s
                                    AND x.end_kind IN ('SUPERSEDED','RETIRED')) ending ON true
             WHERE subject.organism_id=%(org)s AND adoption.recorded_at<=%(known)s AND life.first_at IS NOT NULL
               AND CASE WHEN %(live)s::uuid[] IS NULL THEN ending.end_at<=%(known)s
                        AND greatest(b.in_force_from, life.first_at)<ending.end_at
                        ELSE b.binding_uuid=ANY(%(live)s::uuid[]) END
        """, {"org": org, "known": known, "live": bindings})
        return {binding: (since, until) for binding, since, until in cursor.fetchall()}


def _ended(credential, org, current, alias):
    """The laws no longer in force, each released by the same read that its own page uses.

    One read releases every law in force at its moment. So the moments are chosen to be few: the last instant of the
    law that ended first, then of the first one that this instant did not hold, and so on."""
    known = current["known_at"]
    lives = _lives(org, None, known, alias)
    rows, waiting = [], set(lives)
    for binding in sorted(lives, key=lambda one: lives[one][1]):
        if binding not in waiting:
            continue
        instant = lives[binding][1] - timedelta(microseconds=1)
        then = library_laws.our_laws(credential=credential, organism_uuid=org, at=instant, known_at=known, database_alias=alias)
        for row in then["laws"]:
            if row["binding"] in waiting:
                waiting.discard(row["binding"])
                rows.append(row)
        waiting.discard(binding)
    return rows, lives


def _circles(credential, org, rows):
    # The Circles that a law names and that this reader may see: {key: (address, name)}.
    named = {row.get(name) for row in rows for name in ("owner_circle", "proposing_circle")} - {None}
    scoped = {row.get("scope_circle") for row in rows} - {None}
    if not named and not scoped:
        return {}
    actor, owner, cut, state = member_navigation._admitted_scope(credential, org)
    seen = member_navigation.visible_circles(owner, actor.pk, cut, state)
    found = models.Circle.objects.filter(pk__in=seen, parent_organism_id=owner)
    return {circle.pk: (circle.circle_uuid, _record_names.full_name_and_short_label(owner_id=owner, cut=cut, circle=circle)[0])
            for circle in found if circle.pk in named or circle.circle_uuid in scoped}


def _shelf(org, rows, circles, once):
    # Name, order and describe released laws as the list of laws does: its own first, then what INTEVIA gives.
    if not rows:
        return []
    by_binding = {row["binding"]: row for row in rows}
    marks = [mark for mark in library_laws.register_rows(org, rows, library_laws.law_display_rows(org, rows))
             if str(mark["binding"]) not in once]
    foreign = {row["binding"] for row in rows if row.get("issuer", org) != org}
    addresses = {address: name for address, name in circles.values()}
    shelf = []
    for given in (False, True):
        for group in library_laws.law_class_groups([mark for mark in marks if (mark["binding"] in foreign) == given]):
            for mark in group["rows"]:
                law = by_binding[mark["binding"]]
                keeper = "INTEVIA" if given else law.get("owner")
                keeping = circles.get(law.get("owner_circle"))
                about = {address for address, _ in filter(None, (keeping, circles.get(law.get("proposing_circle"))))}
                if law.get("scope_circle") in addresses:
                    about.add(law["scope_circle"])
                who = KEEPERS.get(keeper, "")
                shelf.append({
                    "law": law, "binding": mark["binding"], "version": mark["version_number"], "title": mark["title"],
                    "class": mark["class_name"], "kind": mark["display_class"] or mark["class_name"], "keeper": keeper,
                    "circles": about if not given else set(),
                    "holder": "Kept by " + (keeping[1] if keeper == "CIRCLE" and keeping else who if keeper == "INTEVIA"
                                            else who[:1].lower() + who[1:]) if who else ""})
    return shelf


def _words_shown(credential, entry):
    # The clauses that the law's own page shows this reader: [(clause or None, words)]. A payment decision that a
    # Policy cites is given to its own readers alone, so its place in the stored text is never searched.
    from core import law_pages
    law = entry["law"]
    heading, rest = library_laws.law_heading(law["content"])
    content = library_laws.words_for_reading(law) or (rest if heading == entry["title"] else law["content"])
    parts = law_pages.law_display_parts(credential, law["issuer"], content)
    summary = law_pages._version_words(law["content"], parts)
    if summary:
        return [(None, summary)]
    shown = []
    for clause, words in parts:
        if clause == "payment-result":
            if words:
                shown.append((None, words["wording"]))
        else:
            shown.append((clause, words))
    return shown


def _passage(words, tests):
    from core.templatetags.law_render import _Visible, law_formatted
    drawn = law_formatted(words)
    if isinstance(drawn, SafeString):
        reader = _Visible()
        reader.feed(drawn)
        words = "".join(reader.words)
    words = " ".join(normalize("NFC", words).split())
    start = next((word.start() for word in re.finditer(r"\w+", words) if any(test.match(_fold(word[0])) for test in tests)), 0)
    first = 0
    if start > ABOUT // 2:
        first = words.find(" ", start - ABOUT // 2) + 1
        first = first if 0 < first <= start else start
    last = len(words)
    if last - first > ABOUT:
        last = words.rfind(" ", start + 1, first + ABOUT)
        last = last if last > start else first + ABOUT
    return ("… " if first else "") + words[first:last] + (" …" if last < len(words) else "")


def _match(credential, entry, tests):
    # None where a word is missing. Otherwise whether the title alone holds them all, and the clause to open.
    title = _fold(entry["title"])
    clauses = [(clause, words, _fold(words)) for clause, words in _words_shown(credential, entry)]
    everything = "\n".join([title, *(folded for *_, folded in clauses)])
    if not all(test.search(everything) for test in tests):
        return None
    holding = [sum(bool(test.search(folded)) for test in tests) for *_, folded in clauses]
    best = max(holding, default=0)
    clause, words = clauses[holding.index(best)][:2] if best else (None, "")
    return {"named": all(test.search(title) for test in tests), "clause": clause, "passage": _passage(words, tests) if best else ""}


def _choices(wanted, shelf, circles):
    kinds = {}
    for entry in shelf:
        kinds.setdefault(entry["class"], entry["kind"])
    used = {address for entry in shelf for address in entry["circles"]}
    places = sorted(((str(address), name) for address, name in circles.values() if address in used), key=lambda one: one[1].casefold())
    keepers = {entry["keeper"] for entry in shelf}
    lists = (("kind", "Kind of law", "Any kind", list(kinds.items())), ("circle", "Circle", "Any Circle", places),
             ("held", "Who keeps it", "Anyone", [(code, words) for code, words in KEEPERS.items() if code in keepers]))
    given = [{"name": name, "label": label, "options": [("", every), *options], "chosen": wanted[name]}
             for name, label, every, options in lists]
    return [*given, {"name": "show", "label": "In force", "options": SHOW, "chosen": wanted["show"]}]


def _days(wanted, problems):
    days = {}
    for name in ("from", "to"):
        try:
            days[name] = date.fromisoformat(wanted[name]) if wanted[name] else None
            if wanted[name] and len(wanted[name]) != 10:
                raise ValueError
        except ValueError:
            days[name], problems[name] = None, NOT_A_DAY
    if days["from"] and days["to"] and days["to"] < days["from"]:
        problems["to"] = WRONG_WAY
    return days


def find(credential, org, wanted, *, release=None, once=None, database_alias="default"):
    """Give the choices for the fields and, where something was asked, the laws found.

    ``release`` is what our_laws gave this same reader in this same transaction, where the page has it already.
    ``found`` is None where nothing was asked, or where a field holds something that cannot be used; ``problems``
    then says what, by field. It raises what our_laws raises for a reader who may not read these laws."""
    from core.founding import constitution_words
    with transaction.atomic(using=database_alias):
        release = release or library_laws.our_laws(credential=credential, organism_uuid=org, database_alias=database_alias)
        live = release["laws"]
        ended, lives = _ended(credential, org, release, database_alias) if wanted["show"] in (PAST, BOTH) else ([], {})
        if once is None:
            once = constitution_words.shown_once(org, [law["binding"] for law in live])
        circles = _circles(credential, org, [*live, *ended])
        shelf = [dict(entry, ended=False) for entry in _shelf(org, live, circles, once)]
        past = [dict(entry, ended=True) for entry in _shelf(org, ended, circles, set())]
        choices = _choices(wanted, [*shelf, *past], circles)
        problems = {one["name"]: NOT_A_CHOICE for one in choices if one["chosen"] not in {str(value) for value, _ in one["options"]}}
        if len(wanted["words"]) > 200:
            problems["words"] = "Use at most 200 characters."
        days = _days(wanted, problems)
        # Keep a selected filter on resubmission even when it has only one possible value.
        fields = [dict(one, error=problems.get(one["name"])) for one in choices if len(one["options"]) > 2 or one["chosen"]]
        answer = {**wanted, "fields": fields, "since": wanted["from"], "until": wanted["to"], "problems": problems,
                  "from_error": problems.get("from"), "to_error": problems.get("to"), "found": None, "said": ""}
        if problems or not wanted["any"]:
            return answer
        if wanted["show"] != PAST:
            lives.update(_lives(org, [law["binding"] for law in live], release["known_at"], database_alias))
        tests = [re.compile(r"(?<!\w)" + re.escape(word)) for word in re.findall(r"\w+", _fold(wanted["words"]))]
        found = []
        for entry in [*(shelf if wanted["show"] != PAST else ()), *past]:
            since, until = lives[entry["binding"]]
            began = since.astimezone(timezone.utc).date()
            if (wanted["kind"] and entry["class"] != wanted["kind"] or wanted["held"] and entry["keeper"] != wanted["held"]
                    or wanted["circle"] and wanted["circle"] not in {str(one) for one in entry["circles"]}
                    or days["from"] and began < days["from"] or days["to"] and began > days["to"]):
                continue
            hit = {"named": False, "clause": None, "passage": ""}
            if wanted["words"]:
                hit = _match(credential, entry, tests) if tests else None
                if hit is None:
                    continue
            address = reverse("organisation_law_version", args=(org, entry["binding"], entry["version"]))
            found.append({**hit, **{name: entry[name] for name in ("binding", "version", "title", "kind", "holder", "ended")},
                          "url": address + (f"#clause-{hit['clause']}" if hit["clause"] else ""),
                          "standing": f"In force from {_day(since)}" + (f" until {_day(until)}" if entry["ended"] else "")})
        found.sort(key=lambda law: not law["named"])  # Those named with the words first. Each part keeps the list's order.
        answer["found"] = found
        answer["said"] = _said(wanted, choices, days)
        return answer


def _said(wanted, choices, days):
    # The filters in words, so that the folded part of the form hides none of them.
    said = [f"{one['label']}: {dict((str(value), words) for value, words in one['options'])[one['chosen']]}."
            for one in choices if one["name"] != "show" and one["chosen"]]
    said.append({NOW: "In force now.", PAST: "No longer in force.", BOTH: "In force now, and no longer in force."}[wanted["show"]])
    for name, words in (("from", "or later"), ("to", "or earlier")):
        if days[name]:
            said.append(f"In force from {days[name].day} {days[name]:%B %Y} {words}.")
    return " ".join(said)

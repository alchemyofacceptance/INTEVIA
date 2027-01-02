"""Reading-list revisions and exact release assembly. The signed staging area is not a save."""

from uuid import UUID

from django.urls import reverse

from core.education_pages import address
from core import education_access as access, education_forms as f, models as m
from core import education_courses as courses, education_lessons as lessons
from src.intevia.services import education_session_commands as cmd, library_document_reads as library
from src.intevia.services.education_circle_authority import CourseRefused, require
from src.intevia.services import education_delivery_mode as mode
from src.intevia.services.education_release_reads import _committed


def document(p, key):
    record = m.LibraryDocument.objects.select_related("organisation").filter(document_key=key).first()
    if not record or (record.organisation_id != p.lo.pk and not record.organisation.platform_root):
        return None
    return library.read_document(document_key=record.document_key, credential=p.user)


def reading_card(p, index, key, level, session, declared="", **extra):
    doc = document(p, key)
    if not doc:
        return False
    p.card(doc["title"], level.title() + " · " + (session or "Whole course"),
           reverse("library_document", args=[key]), label=f"Reading {index}",
           detail=f"Current version {doc['version_number']} · {doc['published_at']:%d %b %Y} " + declared, **extra)
    return True


def revisions(p):
    releases = p.task == "releases"
    model = m.CourseRelease if releases else m.CourseCollectionRevision
    rows = _committed(model.objects.filter(placement=p.place)).order_by("-number")
    path = []
    for row in rows:
        if releases:
            url = p.url("release", release=row.reference)
            title = f"Release {row.number}"
        else:
            url = p.url("readings", revision=row.reference)
            title = f"Revision {row.number}"
        path.append(dict(title=title, date=row.occurred_at, line=row.reason, url=url))
    p.context["timeline"] = path
    p.paginate("timeline", p.task)
    if releases and access.can_release(p):
        p.button("Create release" if path else "Create first release", p.url("prepare"), "primary")
    return p.page("Releases" if releases else "Reading list revisions", "" if path else
                  "No releases yet." if releases else "No reading list saved yet.", back="Back to course")


def readings(p):
    bound = lessons.heads(p)
    historical = p.q.get("revision")
    revision = historical or bound.collection
    saved = {}
    if revision:
        record = m.CourseCollectionRevision.objects.get(placement=p.place, reference=revision)
        saved = {str(i.document_id): i for i in record.items.select_related("session").order_by("position")}
    sessions = {k: row.body.title for k, row in lessons.latest(p).items()}
    me = str(p.actor.identity_id)
    coordinator = False
    if p.writes:
        try:
            cmd._clear_office(p.place, p.actor, m.Circle.objects.get(circle_uuid=p.circle))
            coordinator = True
        except CourseRefused:
            pass
    writable = p.writes and not historical
    first = []
    for key, item in saved.items():
        if document(p, key):
            first.append([key, item.level, str(item.session.session_uuid) if item.session_id else "", me in item.declarations])
        elif writable:
            first.append([f"blocked:{item.position}", "", "", False])
    if not writable:
        for i, (key, level, session, mine) in enumerate(first, 1):
            reading_card(p, i, key, level, sessions.get(session), "I wrote or co-wrote this" if mine else "")
        p.paginate(label="readings")
        return p.page("Reading list", "" if first else "No readings to show", back="Back to course")
    items = p.state.setdefault("items", first)
    for index, row in enumerate(items):
        if not row[0].startswith("blocked:") and not document(p, row[0]):
            items[index] = [f"blocked:{index + 1}", "", "", False]
    if p.action.startswith("replace:"):
        index = int(p.action.partition(":")[2])
        require(0 <= index < len(items) and items[index][0].startswith("blocked:"))
        p.state["replace"] = index
    elif p.action in ("edit", "add"):
        p.state.pop("replace", None)
    if p.data is not None:
        for key, *rest in items:
            if key.startswith("blocked:") or "level_" + key not in p.data:
                continue
            level, scope = p.data["level_" + key], p.data["scope_" + key]
            require(level in ("REQUIRED", "RECOMMENDED") and (not scope or scope in sessions))
            items[items.index([key, *rest])] = [key, level, scope, "mine_" + key in p.data]
    if p.action.startswith("pick:"):
        key = str(UUID(p.action[5:]))
        require(document(p, key), "Document unavailable.")
        if any(row[0] == key for row in items):
            p.notice("This reading is already on the list", "Each document can appear only once.",
                     "The list hasn’t changed.", "Open the existing reading to change how it’s used.",
                     "Your Circle Coordinator can help you choose where it belongs.", tone="error")
            p.button("Open existing reading", "#step-" + str(next(i for i,r in enumerate(items) if r[0] == key)))
        elif "replace" in p.state:
            index = p.state.pop("replace")
            require(0 <= index < len(items) and items[index][0].startswith("blocked:"))
            items[index] = [key, "REQUIRED", "", key in saved and me in saved[key].declarations]
        else:
            items.append([key, "REQUIRED", "", key in saved and me in saved[key].declarations])
    if p.action.startswith("remove:"):
        index = int(p.action.split(":")[1])
        require(0 <= index < len(items))
        p.state["remove"] = index
        selected = items[index][0]
        p.context.update(removing="this reading" if selected.startswith("blocked:") else document(p, selected)["title"])
    elif p.action == "remove":
        items.pop(p.state.pop("remove"))
    courses.move(p, items)
    if p.action in ("search", "add") or p.action.startswith(("find:", "replace:")):
        search = p.data.get("search", "")
        family = p.data.get("family", "")
        require(len(search) <= 255 and family in ("", "root", "host"))
        hits = library.document_link_choices(credential=p.user, organism_uuid=p.org, public=False,
            search=search, library=family, include_libraries=True, query={"page": p.action.partition(":")[2] or "1"})
        require(hits is not None)
        for hit in hits["rows"]:
            hit["key"] = hit["address"].strip("/").split("/")[-1]
        p.context.update(hits=hits, search=search, family=family)
    names = dict(access.member_names(p.lo, p.actor))
    ordered = []
    changes = []
    for key, level, session, mine in items:
        if key.startswith("blocked:"):
            ordered.append(dict(title="Document unavailable", blocked=True))
            continue
        doc = document(p, key)
        old = saved[key].declarations if key in saved else {}
        delta = None if mine == (me in old) else "AUTHOR" if mine else "WITHDRAW"
        changes.append(cmd.Reading(UUID(key), level, UUID(session) if session else None, delta))
        links = []
        if coordinator:
            links = [(names.get(k, "Member"), p.url("clear", document=key, declarer=k)) for k in old if k != me]
        ordered.append(dict(key=key, title=doc["title"], url=reverse("library_document", args=[key]),
            detail=f"Current version {doc['version_number']} · {doc['published_at']:%d %b %Y}",
            level=level, session=session, mine=mine, clear=links))
    p.context.update(ordered=ordered, targets=sessions.items(), reading=True)
    if p.action.startswith("path:"):
        p.q = p.q.copy()
        p.q.update({"page": p.action[5:], "size": p.data.get("pathsize", "10")})
        p.action = "review"
    values = p.form(dict(reason=f.reason()), "Review reading list")
    if len(changes) != len(items):
        return p.page("Reading list", "Replace or remove unavailable readings before saving.", save=None)
    if values:
        from src.intevia.services.education_curriculum_commands import _digest
        fingerprint = _digest([items, values["reason"]])
        if p.action == "confirm":
            require(p.state["review"] == fingerprint, "Review the exact change again.")
            cmd.save_reading_list(scope=p.scope, heads=bound, readings=changes, request=p.ref, **values)
            return p.done(p.url("readings"))
        p.state["review"] = fingerprint
        prior = m.CourseCollectionRevision.objects.filter(placement=p.place).order_by("-number")
        p.context["timeline"] = [dict(title="Proposed changes", line=values["reason"])] + [
            dict(title=f"Revision {r.number}", date=r.occurred_at, line=r.reason,
                 url=p.url("readings", revision=r.reference)) for r in prior]
        p.paginate("timeline", "revisions")
        for key in saved.keys() - {item[0] for item in items}:
            doc = document(p, key)
            p.card("Remove reading", doc["title"] if doc else "Document unavailable")
        p.context.update(confirm=True, save="Save reading list")
        return p.page("Review reading list", "" if items else "No readings")
    p.button("Reading list revisions", p.url("revisions"))
    p.button("Removal of your declaration", p.url("removals"))
    if not revision and not items:
        p.card("No reading list saved yet", "Add a reading or save an empty list if there are no readings.")
    return p.page("Reading list", "This list belongs to the course. Your personal Reading List stays separate.")


def clearance(p):
    names = dict(access.member_names(p.lo, p.actor))
    p.cancel = p.url("readings")
    if p.task == "removals":
        path = []
        for row in m.CourseCollectionRevision.objects.filter(placement=p.place,
                clearance__declarer=str(p.actor.identity_id)).order_by("-number"):
            doc = document(p, row.clearance["document"])
            if doc:
                path.append(dict(title=doc["title"], date=row.occurred_at, line=row.reason,
                    detail="Removed by · Name unavailable · Circle Coordinator"))
        p.context.update(timeline=path)
        p.paginate("timeline", "removals")
        return p.page("Removal of your declaration", "Declaration removed · I wrote or co-wrote this" if path else "")
    cmd._clear_office(p.place, p.actor, m.Circle.objects.get(circle_uuid=p.circle))
    bound = lessons.heads(p)
    key, person = UUID(p.q["document"]), UUID(p.q["declarer"])
    item = m.CourseCollectionItem.objects.get(revision__placement=p.place, revision__reference=bound.collection, document_id=key)
    require(person != p.actor.identity_id and str(person) in item.declarations)
    doc = document(p, key)
    require(doc)
    p.card(doc["title"], "I wrote or co-wrote this")
    values = p.form(dict(reason=f.reason("Reason", "Give a reason of up to 999 characters.", 999)),
                    "Remove declaration", danger=True)
    if values and p.action == "save":
        cmd.clear_reading_declaration(scope=p.scope, heads=bound, request=p.ref, document=key, declarer=person, **values)
        return p.done(p.cancel)
    return p.page(f"Remove {names.get(str(person), 'Member')}’s declaration?")


def release(p):
    data = lessons.projection(p)
    from core.object_discussion import section
    p.context["talk"] = section(p.request, p.org, UUID(p.circle), "course", p.key, data["number"])
    if p.q.get("origin") == "courses":
        p.cancel = address(p.org, circle=p.q.get("filter"), page=p.q.get("from_page"),
                           size=p.q.get("from_size")) + "#course-" + p.course
    if p.latest.number != data["number"]:
        p.notice("You're reading an earlier release")
    courses.details(p, data["text"], True)
    for i, lesson in enumerate(data["sessions"], 1):
        p.card(lesson["text"]["title"], f"Version {lesson['number']}",
               p.url("published", release=data["release"], version=lesson["version"]), label=f"Session {i}")
    for i, item in enumerate(data["readings"], 1):
        session = next((s["text"]["title"] for s in data["sessions"] if item["session"] == s["session"]), None)
        reading_card(p, i, item["document"], item["level"], session)
    from core.public_course_pages import founder_page
    from django.urls import reverse
    release_row = m.CourseRelease.objects.get(reference=data["release"])
    if founder_page(p.request, release_row):
        p.button("Open or close to everyone", reverse("public_course_manage", args=[data["release"]]))
    if p.lo.platform_root and (p.writes or founder_page(p.request, release_row)) and m.PublicCourseOffer.objects.filter(release=release_row).exists():
        p.button("Who has taken this Course", reverse("public_course_learners", args=[data["release"]]))
    if p.scope:
        if p.writes:
            p.button("Teaching and classes", p.url("teaching", release=data["release"]), "primary")
        p.button("Releases", p.url("releases"))
    else:
        if p.q.get("origin") != "courses":
            p.cancel = p.url("courses", group=None, circle=None, course=None)
    return p.page(data["text"]["title"], f"Release {data['number']}", back="Back to course" if p.scope else "Back to courses")


def prepare(p):
    p.cancel = p.url("releases")
    if not access.can_release(p, notify=True):
        return p.page("Prepare release", back="Back to releases")
    bound = lessons.heads(p)
    if not bound.collection:
        p.button("Reading list", p.url("readings"))
        return p.page("Prepare release", "Save a reading list, even if it’s empty.")
    latest = lessons.latest(p)
    if not latest:
        p.button("Sessions", p.url("sessions"))
        return p.page("Prepare release", "Choose at least one session.")
    previous = {str(i.session.session_uuid): str(i.version.reference) for i in
                p.latest.items.select_related("session", "version").order_by("position")} if p.latest else {}
    order = p.state.setdefault("order", list(dict.fromkeys([*previous, *latest])))
    tips = p.state.setdefault("tips", {k: str(m.SessionAct.objects.filter(session=v.session).latest("sequence").reference)
                                     for k, v in latest.items()})
    courses.move(p, order)
    ordered, selections = [], []
    for key in order:
        row = latest[key]
        versions = [(str(r.reference), r.version_number) for r in lessons.saves(p).filter(session=row.session, body__isnull=False)]
        selected = (p.data.get("version_" + key) if p.data is not None else previous.get(key, str(row.reference)))
        include = ("include_" + key in p.data) if p.data is not None else not previous or key in previous
        require(selected in dict(versions))
        ordered.append(dict(title=row.body.title, key=key, options=versions, selected=selected, include=include))
        if include:
            selections.append(cmd.Selection(UUID(selected), UUID(tips[key])))
    versions = [(v.lineage_reference, f"Version {v.version_number} · {v.course_name}") for v in
                courses.definitions(p).filter(detail__isnull=False)]
    require(versions)
    p.context.update(ordered=ordered, composing=True)
    values = p.form(dict(definition=f.choice("Course details", versions), **f.availability_fields(),
                         reason=f.reason("Reason for release")), "Review release")
    if values:
        args = dict(scope=p.scope, heads=bound, versions=selections, request=p.ref, **values)
        if p.action == "confirm":
            result = cmd.confirm_release(**args, confirmation=p.state["seal"], confirmed=True, csrf_checked=True)
            return p.done(p.url("release", release=result.reference))
        proposal = cmd.prepare_release(**args)
        if proposal.places:
            if proposal.places.refusal:
                p.state.pop("seal", None)
                p.notice("Check your Course places", proposal.places.refusal, tone="error")
                return p.page("Prepare release")
            if proposal.places.warning:
                p.notice("Course places during Beta", proposal.places.warning)
        p.state["seal"] = proposal.confirmation
        names = dict(access.member_names(p.lo, p.actor))
        p.card(proposal.title, f"Version {proposal.definition_number}", detail=p.name + " · " + p.provider)
        courses.details(p, vars(proposal))
        p.card("How people learn", mode.LABELS[proposal.delivery_mode])
        days, opening, last = proposal.offer_dates
        if days is not None:
            p.card("Estimated duration in days", str(days))
        if opening:
            p.card("Enrolment opens", opening, detail="Dates use UTC")
            p.card("Available until", last or "No closing date")
        if proposal.educator:
            educator = dict(access.educator_names(p)).get(str(proposal.educator))
            require(educator, mode.CHOOSE)
            p.card("Educator", educator)
        selected_titles = {}
        for i, lesson in enumerate(proposal.sessions, 1):
            selected_titles[lesson.session] = lesson.source.title
            authors = ", ".join(names.get(str(k), "Member") for k in lesson.authors)
            detail = "" if lesson.enterer in lesson.authors else "Entered and saved by · " + names.get(str(lesson.enterer), "Member")
            p.card(lesson.source.title, "Authors · " + authors, label=f"Session {i} · Version {lesson.number}", detail=detail)
            lessons.sections(p, vars(lesson.source))
        for key, ref in previous.items():
            if UUID(key) not in selected_titles:
                p.card("Other sessions", latest[key].body.title)
        revision = m.CourseCollectionRevision.objects.get(reference=bound.collection)
        p.card("Reading list", f"Revision {revision.number}", detail="This release keeps the reading list. Library documents may change.")
        for i, (doc, level, session) in enumerate(proposal.readings, 1):
            item = revision.items.get(document_id=doc)
            credit = ", ".join(names.get(k, "Member") for k in item.declarations)
            require(reading_card(p, i, doc, level, selected_titles.get(session), credit))
        p.card("Reason for release", proposal.reason if hasattr(proposal, "reason") else values["reason"])
        p.context.update(confirm=True, save="Create release")
        summary = ("This keeps these versions together and sets the dates for self-led enrolment." if opening
                   else "This keeps these versions together. It does not publish or schedule the course.")
        return p.page(f"Review release {proposal.number}", summary)
    return p.page(f"Prepare release {p.latest.number + 1 if p.latest else 1}")


COLLECTIONS = dict(readings=readings, revisions=revisions, clear=clearance, removals=clearance,
                   releases=revisions, release=release, prepare=prepare)

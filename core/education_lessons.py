"""Session authoring and read-only display of a sealed lesson."""

from dataclasses import asdict
from uuid import UUID

from core import education_access as access, education_display as display, education_forms as f, models as m
from core.education_pages import ERRORS
from src.intevia.services import education_session_commands as cmd, education_release_reads as released
from src.intevia.services.education_circle_authority import require

LABELS = (("objective", "Learning objective"), ("sequence_context", "Where this fits"),
          ("materials", "Materials"), ("teaching_text", "Session text"),
          ("source_references", "Sources"), ("evidence_expected", "What to submit"))


def heads(p):
    collection = m.CourseCollectionRevision.objects.filter(placement=p.place).order_by("-number").first()
    prev = p.state.setdefault("release", str(p.latest.reference) if p.latest else None)
    rev = p.state.setdefault("collection", str(collection.reference) if collection else None)
    return cmd.Heads(p.key, UUID(prev) if prev else None, UUID(rev) if rev else None)


def saves(p):
    return m.SessionAct.objects.filter(session__placement=p.place, kind="SAVE").select_related(
        "body", "session").order_by("session_id", "-version_number")


def latest(p):
    result = {}
    for row in saves(p):
        if hasattr(row, "body"):
            result.setdefault(str(row.session.session_uuid), row)
    return result


def sessions(p):
    rows = latest(p)
    included = {}
    if p.latest:
        included = {str(i.session.session_uuid): i.version.version_number
                    for i in p.latest.items.select_related("session", "version").order_by("position")}
    for key in dict.fromkeys([*included, *rows]):
        row = rows[key]
        title = row.body.title
        label = "Other saved sessions" if p.latest else "Saved sessions"
        line = f"Version {row.version_number}"
        if key in included:
            label = f"In release {p.latest.number}"
            title = f"Session {list(included).index(key) + 1} · {title}"
            line = (line + " · Unchanged" if included[key] == row.version_number else
                    f"Released version {included[key]} · Latest saved version {row.version_number}")
        p.card(title, line, p.url("lesson", version=row.reference), label=label,
               links=[("Versions", p.url("history", session=key))])
    for key in dict.fromkeys(str(r.session.session_uuid) for r in saves(p)):
        if key not in rows:
            p.card("Session text erased", url=p.url("history", session=key))
    if not p.context["cards"]:
        p.card("No sessions yet", "Add the first session, then choose which sessions to include in the release." if p.writes else "")
    if p.writes:
        p.button("Add a session", p.url("write"), "primary")
        if rows and access.can_release(p):
            p.button("Choose sessions and order", p.url("prepare"))
    p.paginate(label="sessions")
    return p.page("Sessions", grid=True, back="Back to course")


def history(p):
    rows = saves(p).filter(session__session_uuid=UUID(p.q["session"]))
    p.context["timeline"] = [dict(title=f"Version {r.version_number}", date=r.occurred_at,
        line=r.body.title if hasattr(r, "body") else "Erased",
        url=p.url("lesson", version=r.reference) if hasattr(r, "body") else None) for r in rows]
    require(p.context["timeline"])
    p.paginate("timeline", "versions")
    p.cancel = p.url("sessions")
    return p.page("Session versions", back="Back to sessions")


def sections(p, source, rendered=False, ask=None):
    parts = [(label, source[k] if rendered else display.formatted(p.lo, p.user, source[k]))
             for k, label in LABELS if source[k]]
    if display.note(value for _, value in parts) and not p.context.get("blocked"):
        p.context.update(blocked=True, ask=ask)
    for label, value in parts:
        p.card(label, value)


def lesson(p):
    row = saves(p).get(reference=UUID(p.q["version"]), body__isnull=False)
    source = {k: getattr(row.body, k) for k, _ in LABELS}
    key = str(row.session.session_uuid)
    recent = latest(p)[key]
    if recent.pk != row.pk:
        p.notice(f"You're reading version {row.version_number}.")
    elif p.q.get("saved") and row.actor_id == p.actor.pk and str(row.request) == p.q["saved"]:
        p.notice("Session saved", f"Version {row.version_number} was saved. Going back opens a new edit of the latest version.", tone="success")
    sections(p, source, ask=p.url("ask", version=row.reference))
    names = dict(access.member_names(p.lo, p.actor))
    authors = [names.get(str(c.person.identity_id), "Member") for c in row.credits.filter(survives=True)]
    p.card("Authors", ", ".join(authors), detail=f"Version {row.version_number}")
    p.context["facts"] = [("Saved by", names.get(str(row.actor.identity_id), "Member")),
                          ("Reason for saving", row.reason)]
    if p.writes:
        p.button("Edit session", p.url("write", session=key), "primary")
    p.button("Versions", p.url("history", session=key))
    if p.writes and not row.targeting_acts.filter(kind__in=("RETAIN", "ERASE")).exists():
        p.button(f"Erase version {row.version_number}", p.url("erase", version=row.reference), "danger")
    p.cancel = p.url("sessions")
    return p.page(row.body.title, back="Back to sessions")


def write(p):
    key = p.q.get("session")
    session = UUID(key or p.state["new"])
    acts = m.SessionAct.objects.filter(session__placement=p.place, session__session_uuid=session)
    tip = acts.order_by("-sequence").first()
    last = acts.filter(kind="SAVE").order_by("-version_number").first()
    if key:
        require(last)
    base = latest(p).get(key)
    names = dict(access.member_names(p.lo, p.actor))
    prior = {}
    initial = {}
    if last:
        for credit in last.credits.filter(survives=True).select_related("person"):
            person = str(credit.person.identity_id)
            prior[person] = names.setdefault(person, "Member")
    if base:
        initial = {name: getattr(base.body, name) for name in cmd.SessionSource.__dataclass_fields__}
    initial["authors"] = list(prior)
    previous = p.state.setdefault("tip", str(tip.reference) if tip else None)
    target = p.state.setdefault("base", str(last.reference) if last else None)
    p.cancel = p.url("sessions")
    values = p.form(f.session(list(names.items()), prior, writer=str(p.actor.identity_id)), "Save session", preview=True, **initial)
    if values:
        source = cmd.SessionSource(**{name: values[name] for name in cmd.SessionSource.__dataclass_fields__})
        if p.action == "preview":
            p.card(source.title, "By " + ", ".join(names[k] for k in values["authors"]))
            sections(p, asdict(source))
            p.card("For your Circle", values["reason"])
            return p.page("Preview session")
        if p.action == "save":
            if previous != (str(tip.reference) if tip else None) and not (tip and tip.request == p.ref):
                p.context["error"] = ERRORS[4]
                if base:
                    p.card("Current version", base.body.title)
                    sections(p, initial)
                p.card("Your changes", source.title)
                sections(p, values)
                from uuid import uuid4
                p.state.update(tip=str(tip.reference) if tip else None, base=str(last.reference) if last else None,
                               request=str(uuid4()))
                return p.page("Compare versions", reapply=True, save=None)
            receipt = cmd.save_session(scope=p.scope, heads=cmd.Heads(p.key, None, None),
                session=session, target=UUID(target) if target else None, previous=UUID(previous) if previous else None,
                request=p.ref, reason=values["reason"], source=source, authors=[UUID(k) for k in values["authors"]],
                none_survives=[(UUID(k), values["why_" + k]) for k in prior if values["drop_" + k]])
            return p.done(p.url("lesson", version=receipt.reference, saved=p.ref))
    return p.page("Edit session" if key else "Add a session", f"Based on version {base.version_number}" if base else "")


def erase(p):
    row = saves(p).get(reference=UUID(p.q["version"]), body__isnull=False)
    require(not row.targeting_acts.filter(kind__in=("RETAIN", "ERASE")).exists())
    p.cancel = p.url("lesson", version=row.reference)
    previous = p.state.setdefault("tip", str(m.SessionAct.objects.filter(session=row.session).latest("sequence").reference))
    bound = heads(p)
    values = p.form(dict(reason=f.reason("Reason for erasing", "Give a reason for erasing this version.")), "Review deletion")
    p.card(row.body.title, f"Version {row.version_number}")
    if values:
        args = dict(scope=p.scope, heads=bound, session=row.session.session_uuid, previous=UUID(previous),
                    target=row.reference, request=p.ref, reason=values["reason"])
        if p.action == "confirm":
            cmd.erase_session_version(**args, confirmation=p.state["confirm"], confirmed=True, csrf_checked=True)
            return p.done(p.url("history", session=row.session.session_uuid))
        p.state["confirm"] = cmd.prepare_session_erasure(**args)
        p.context.update(confirm=True, danger=True, save=f"Erase version {row.version_number}")
    return p.page("Erase this version?", "This permanently removes the text of this version. The record of the change stays.")


def projection(p):
    data = released._project(p.user, p.key, UUID(p.q["release"]), formatted=True)
    require(data)
    return data


def outside_board(p):
    """Match the native Board participation check, including ended places."""
    from src.intevia.services import discussion
    return not discussion._rows("""
        SELECT public.disc_board_place_ok(parent_organism_id,id,%s,public.intevia_clock_statement()) AS admitted
          FROM public.core_circle WHERE parent_organism_id=%s AND circle_uuid=%s
    """, [p.actor.pk, p.lo.pk, p.circle])[0]["admitted"]


def published(p):
    data = projection(p)
    lesson = next((item for item in data["sessions"] if str(item["version"]) == p.q["version"]), None)
    require(lesson)
    if p.latest.number != data["number"]:
        p.notice("You're reading an earlier release.")
    p.context["board_outside"] = outside_board(p)
    ask = None if p.context["board_outside"] else p.url("ask", release=data["release"], version=lesson["version"])
    sections(p, lesson["text"], True, ask)
    p.cancel = p.url("release", release=data["release"])
    return p.page(lesson["text"]["title"], f"Version {lesson['number']}", back="Back to course")


LESSONS = dict(sessions=sessions, history=history, lesson=lesson, write=write, erase=erase, published=published)

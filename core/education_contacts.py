"""Organisation totals and exact Education discussions. No assignment, notification or escalation."""

from uuid import UUID, uuid5

from django.db import Error, transaction

from core import education_display as display, education_forms as f, education_lessons as lessons, models as m
from core.education_courses import settings_access
from core.education_pages import address
from src.intevia.services import discussion_posts as posts, education_questions as threads
from src.intevia.services.education_circle_authority import require
from src.intevia.services.education_usage import organisation_usage
from src.intevia.services.organism_entitlement_service import entitlement_summary, S015EntitlementTechnicalFailure


def may_measure(p):
    """DD2 includes vacant Circles with admitted working lists and excludes vote-only presenters."""
    return any(d.curricula for _, d in p.owners.values()) or settings_access(p, presenting=False)


def figures(p):
    # A released course alone does not confer access to aggregate figures.
    require(may_measure(p))
    with transaction.atomic():
        return organisation_usage(p.lo)


def per_course(p, data, key, title, location):
    root = p.lo.platform_root
    amount = data["course_bytes"].get(UUID(key), {}).get("value")
    row = display.measure(title, amount, 25_000_000 if root else 1_000_000, byte_count=True,
                          institutional=root, ask=address(p.org, "ask-use", **location))
    row["url"] = address(p.org, "course", **location)
    return row


def usage(p):
    """Draw the page of Education use for the organisation, and for each Course the page's own groups hold.
    Where the database cannot give the figures, the page says so and offers to try again. A subscription that
    cannot be read leaves out its sentence and nothing else."""
    p.cancel = address(p.org, "manage")
    try:
        totals = figures(p)
    except Error:
        p.notice("We couldn’t show Education use", "The figures aren’t available just now.", "You can keep working.",
                 "Try again or go back to Manage courses.", "If this continues, ask INTEVIA Support.", tone="error")
        p.button("Try again", p.request.get_full_path())
        return p.page("Education use", back="Back to Manage courses")
    root = p.lo.platform_root
    measures = [display.measure(label, totals[k]["value"], cap if root else totals[k]["level"],
                                byte_count=k.endswith("_bytes"), institutional=root)
                for k, label, cap in (("curricula", "Curricula", 2000), ("courses", "Courses", 50000),
                    ("education_bytes", "Education text", 500_000_000_000),
                    ("library_bytes", "Library text", 500_000_000_000))]
    detail = "We’re testing these figures in Beta. You can keep working."
    if not root:
        try:
            with transaction.atomic():
                source = entitlement_summary(p.org)["source"]
        except (Error, S015EntitlementTechnicalFailure):
            source = None
        if source == "COMPLIMENTARY":
            detail += " Your complimentary subscriber access covers this use."
        elif source == "PLATFORM_RULE":
            detail += " A subscription covers more than the free allowance."
    p.context["measured"] = [per_course(p, totals, key, name, dict(circle=circle, course=key, group=group))
        for group, (circle, _, rows) in p.groups.items() for key, (name, _, _) in rows.items()]
    p.paginate("measured")
    return p.page("Education use", f"Across {p.name}", measures=measures, back="Back to Manage courses",
        help="Tentative limits for the highest tier, to be reviewed with the subscription tiers." if root else
             detail)


def ask(p):
    use = p.task == "ask-use"
    if use:
        data = figures(p)
        figure = per_course(p, data, p.course, p.title, dict(circle=p.circle, course=p.course, group=p.group))
        require(figure["ask"])
        usage_bytes = data["course_bytes"][p.key]["value"]
        title, about = p.title, p.title
        release = p.latest.reference if not p.working and p.latest else None
        line = f"Your question starts a new discussion for the Organisation Coordinators of {p.name}."
        help_line = "They can see it and reply."
        hint = "Say what you need to add or change."
        heading = "Ask about Education use"
        p.cancel = address(p.org, "usage")
        target, circle, version = p.url("course"), None, None
        about += f" · {figure['value']} of {figure['cap']} ({figure['percent']})"
    else:
        require(not lessons.outside_board(p))
        usage_bytes = None
        version = UUID(p.q["version"])
        circle = m.Circle.objects.get(parent_organism=p.lo, circle_uuid=p.circle)
        if p.q.get("release"):
            data = lessons.projection(p)
            entry = next((r for r in data["sessions"] if r["version"] == version), None)
            require(entry)
            course, about = data["text"]["title"], entry["text"]["title"]
            target = p.url("published", release=data["release"], version=version)
        else:
            require(p.scope)
            row = lessons.saves(p).get(reference=version, body__isnull=False)
            course, about = p.title, row.body.title
            target = p.url("lesson", version=version)
        title, about = about, course + " · " + about
        release = data["release"] if p.q.get("release") else None
        p.cancel = target
        heading = "Ask about this session"
        from src.intevia.services import member_navigation as nav
        from src.intevia.services.clock import database_now
        name, _ = nav._record_names.full_name_and_short_label(owner_id=p.lo.pk, cut=database_now(), circle=circle)
        line = f"Your question starts a new discussion in {name}."
        help_line = "Its Circle Coordinators can see it and reply."
        hint = "Say what you were trying to read. You don't need to name the document."
    bound = [title, about, str(release), usage_bytes]
    require(p.state.setdefault("subject", bound) == bound)
    fields = {}
    if len(title) > 90:
        fields["topic"] = f.topic_title()
    fields["question"] = f.words("Your question", "Enter your question.", hint, rich=True)
    values = p.form(fields, "Start discussion", topic=title)
    if values and p.action == "save":
        thread = threads.ask(lo=p.lo, actor=p.actor, course=p.key, circle=circle, version=version,
                             about_label=p.title if use else about, usage_bytes=usage_bytes,
                             release=release, title=values.get("topic", title), text=values["question"], request=p.ref)
        return p.done(address(p.org, "question", thread=thread))
    return p.page(heading, line, introduction=help_line, about=(None if "topic" in fields else title, about, target))


def bound_about(p, row):
    """Only the original question context travels with the thread. Resolve links afresh."""
    label = row["about_label"]
    key = str(row["course"])
    version = row["session_version"]
    if not version:
        root = p.lo.platform_root
        figure = display.measure(label, row["usage_bytes"], 25_000_000 if root else 1_000_000,
                                 byte_count=True, institutional=root)
        label += f" · {figure['value']} of {figure['cap']} ({figure['percent']})"
    for group, (circle, working, rows) in p.groups.items():
        if key not in rows:
            continue
        loc = dict(circle=circle, group=group, course=key)
        if not version:
            return None, label, address(p.org, "course", **loc)
        if row["release_ref"]:
            return None, label, address(p.org, "published", version=version, release=row["release_ref"], **loc)
        if working and m.SessionBody.objects.filter(version__reference=version).exists():
            return None, label, address(p.org, "lesson", version=version, **loc)
    # FM6 keeps the question after access ends. Never expose a new private location.
    return None, label, None


def can_edit(row, item, actor):
    return (row["asker"] == actor.pk == item["author_id"]
            and item["effective_at"] <= item["read_at"] < item["effective_at"] + posts.EDIT_WINDOW)


def questions(p):
    if p.task == "questions":
        for row in threads.topics(p.lo, p.actor):
            p.card(row["title"], url=address(p.org, "question", thread=row["thread"]))
        p.paginate(label="questions")
        return p.page("Questions")
    key = UUID(p.q["thread"])
    result = threads.topics(p.lo, p.actor, key)
    require(result)
    row = result[0]
    p.cancel = address(p.org, "questions")
    p.context["about"] = bound_about(p, row)
    parent = m.Circle.objects.get(pk=row["circle_id"]).circle_uuid if row["circle_id"] else None
    args = dict(credential=p.user, organism_uuid=p.org, category_uuid=row["category"],
                circle_uuid=parent, thread_uuid=key, request_uuid=p.ref)
    items = threads.messages(p.lo, p.actor, key)
    if "edit" in p.q:
        selected = UUID(p.q["edit"])
        item = next((post for post in items if post["post_uuid"] == selected), None)
        require(item and can_edit(row, item, p.actor))
        p.cancel = address(p.org, "question", thread=key)
        predecessor = p.state.setdefault("predecessor", str(item["version_uuid"]))
        values = p.form(dict(body=f.words("Your post", "Enter your post.", rich=True)),
                        "Save changes", body=item["markdown"])
        if values and p.action == "save":
            posts.edit_post(**args, post_uuid=selected, predecessor=UUID(predecessor),
                            markdown=values["body"], quote_version=None)
            return p.done(p.cancel)
        return p.page("Edit post")
    for item in items:
        links = []
        if can_edit(row, item, p.actor):
            links.append(("Edit", address(p.org, "question", thread=key, edit=item["post_uuid"])))
        p.card(item["effective_at"], display.formatted(p.lo, p.user, item["markdown"]), links=links)
    p.paginate(label="replies")
    if not row["closed"]:
        values = p.form(dict(reply=f.words("Reply", "Enter your reply.", rich=True)), "Reply")
        if values and p.action == "save":
            posts.reply(**args, post_uuid=uuid5(p.ref, "reply"), markdown=values["reply"])
            return p.done(address(p.org, "question", thread=key))
    require(threads.topics(p.lo, p.actor, key))
    return p.page(row["title"])


CONTACTS = {"usage": usage, "ask-use": ask, "ask": ask, "questions": questions, "question": questions}

"""A1 to A3. Resolve ownership before offering work. All saves use the governed commands."""

from uuid import UUID, uuid4

from django.db import transaction
from django.urls import reverse

from core import education_access as access, education_display as display, education_forms as f, models as m
from core.button_groups import groups as button_groups
from core.education_pages import address, ERRORS
from src.intevia.services import cq, education_circle_authority as auth, education_curriculum_commands as cmd
from src.intevia.services import education_draft_deletion as deletion, education_draft_reads as drafts
from src.intevia.services import education_succession_reads as succession, education_delivery_mode as mode
from src.intevia.services.clock import database_now
from src.intevia.services.education_circle_authority import require, CourseRefused
from src.intevia.services.organism_entitlement_service import entitlement_effective


def can_begin(p, group):
    from src.intevia.services import circle_commands as circles, discussion
    circle = m.Circle.objects.get(circle_uuid=group.owner)
    cut = database_now()
    if circle.kind != "GENERIC" or circles._chair_reserved("default", circle, cut):
        return False
    member = auth.standing("default", p.lo, p.actor, cut)
    return discussion._rows("""
        SELECT public.circle_vacant(%s,NULL,%s,%s)
          AND (public.circle_direct_volunteer(%s,%s,%s)
            OR public.circle_lo_office(%s,%s,%s,%s) IS NOT NULL)
          AND EXISTS(SELECT FROM public.core_circleparticipation p WHERE p.circle_id=%s AND p.membership_id=%s
              AND public.circle_office_place(p.circle_id,p.membership_id,'place:'||p.participation_uuid,%s,%s)) AS ok
    """, [circle.pk, cut, cut, p.lo.pk, cut, cut, p.lo.pk, p.actor.pk, cut, cut,
          circle.pk, member.pk, cut, cut])[0]["ok"]


def _vacancy_flag(p, group):
    return "education.vacancy." + str(p.actor.identity_id) + "." + str(group.owner)


def _remember_vacancy(p, group):
    if p.request.method == "GET":
        # A late refusal rolls back the page transaction and discards the callback.
        def remember():
            p.request.session[_vacancy_flag(p, group)] = True

        transaction.on_commit(remember)


def _vacancy_link(p, group):
    if can_begin(p, group):
        return True, ("Choose a Coordinator", address(p.org, "reseat", circle=group.owner))
    return False, ("Contact the Organisation Coordinator", address(p.org, "contact"))


def vacancy(p, group, one=False):
    flag = _vacancy_flag(p, group)
    if group.has_coordinator:
        if not group.grant:
            if one or p.circle == str(group.owner) or group.curricula:
                p.notice("Course changes are paused", group.owner_name, group.paused, tone="error")
            return
        if p.request.method == "GET" and p.request.session.pop(flag, False):
            scope = p.owners[str(group.owner)][0]
            lo, actor, circle = auth.lock_scope(scope)
            auth.qualify("default", lo, actor, circle)
            p.notice("The Circle has a Coordinator again", "You can manage these courses.", tone="success")
        return
    eligible, (label, url) = _vacancy_link(p, group)
    p.notice("No one can currently manage " + ("this course" if one else "these courses"),
             f"{group.owner_name} has no Coordinator.",
             "You can still read these courses, but changes are paused.",
             "Until then, no course can be changed, released or scheduled; courses already running carry on.",
             "Choose a Coordinator so members can manage courses again." if eligible else
             "Ask a member who can start the process to choose a Coordinator.",
             "Your Organisation Coordinator can help with the process.", tone="error")
    p.card("Coordinator", "Vacant", reverse("circle_page", args=[p.org, group.owner]), detail=group.owner_name)
    p.context["section"] = "H7"
    p.button(label, url)
    _remember_vacancy(p, group)


def reseat(p):
    require(p.scope and not p.writes and can_begin(p, p.drafts))
    p.card(p.provider, "Coordinator · Vacant", reverse("circle_page", args=[p.org, p.circle]))
    p.button("Topics and Board votes", reverse("board_discussion", args=[p.org, p.circle]))
    return p.page("Choose a Coordinator", "Your Organisation Coordinator can help with the process.")


def guide(p):
    from pathlib import Path
    from src.intevia.services.text_display import teaching_text
    body = Path(__file__).with_name("course_ownership.md").read_text(encoding="utf-8")
    intro, *parts = body.split("\n## ")
    title, lead = intro.split("\n", 1)
    for part in parts:
        name, words = part.split("\n", 1)
        p.card(name, teaching_text(words.strip(), set()), anchor=name.lower().replace(" ", "-"))
    return p.page(title.lstrip("# "), lead.strip())


def _pauses(p, choices, writers, managing):
    # Decide over the full filtered set before pagination. A Circle without
    # a curriculum can still be a working route to a first save.
    paused = {}
    for key, (_, group) in choices.items():
        if key in writers:
            vacancy(p, group)
        elif not group.has_coordinator and (group.curricula or not writers):
            # With no working route, a vacancy also blocks the first curriculum.
            paused[key] = f"{group.owner_name} has no Coordinator."
        elif group.has_coordinator and group.curricula:
            paused[key] = f"{group.owner_name} · {group.paused}"
    if not paused:
        return {}
    if writers:
        return paused if managing else {}
    p.notice("No one can currently manage these courses",
             *paused.values(),
             "You can still read these courses, but changes are paused.",
             "Courses already running carry on.", tone="error")
    shown = set()
    for key in paused:
        group = choices[key][1]
        if group.has_coordinator:
            continue
        _, link = _vacancy_link(p, group)
        _remember_vacancy(p, group)
        if link not in shown:
            p.context["section"] = "H7"
            label, url = link
            if len(paused) > 1 and url != address(p.org, "contact"):
                label += " · " + choices[key][1].owner_name
            p.button(label, url)
            shown.add(link)
    return {}


def courses(p):
    managing = p.task == "manage"
    require(not p.course and not p.group)
    choices = {k: v for k, v in p.owners.items() if not p.circle or k == p.circle}
    writers = [k for k, (_, group) in choices.items() if group.grant]
    groups = [(k, *v) for k, v in p.groups.items() if not p.circle or v[0] == p.circle]
    paused, orders = _pauses(p, choices, writers, managing), []
    for key, (_, group) in choices.items():
        if managing and group.has_coordinator and (group.grant or group.curricula):
            p.button("Course visibility · " + group.owner_name, address(p.org, "visibility", circle=key))
    for group, circle, working, rows in groups:
        loc = dict(circle=circle, group=group)
        owner = p.circles.get(circle, {}).get("full_name", "another Circle")
        if managing:
            if not working:
                continue
            buttons = []
            if circle in writers:
                buttons = [("Edit curriculum", address(p.org, "rename", **loc)),
                           ("Add a course", address(p.org, "add", **loc))]
                if len(rows) > 1:
                    buttons.append(("Change order", address(p.org, "order", origin="manage", filter=p.circle, from_page=p.q.get("page"), from_size=p.q.get("size"), **loc)))
            line = paused.get(circle, "")
            p.card(working.name, working.description, detail=owner, links=buttons, focus=group,
                   pause=line)
        else:
            for key, (name, _, latest) in rows.items():
                group_name = working.name if working and len(groups) > 1 else ""
                status = "Released" if latest else "Draft"
                if latest and working:
                    changed = next(item.version for item in working.courses if str(item.course) == key)
                    if latest.definition.lineage_reference != changed:
                        status += " · Draft changes"
                p.card(name, "Offered by " + owner, address(p.org, "course", course=key, origin="courses",
                    filter=p.circle, from_page=p.q.get("page"), from_size=p.q.get("size"), **loc),
                       label=group_name, detail=status, focus=key, release=latest.reference if latest else None)
            if circle in writers and len(rows) > 1:
                orders.append(("Change order" + (" · " + working.name if len(groups) > 1 else ""),
                               address(p.org, "order", filter=p.circle, from_page=p.q.get("page"),
                                       from_size=p.q.get("size"), **loc), "secondary"))
    if managing:
        require(choices or settings_access(p))
        for key in writers:
            if not choices[key][1].curricula:
                p.button("Add a course for " + choices[key][1].owner_name, address(p.org, "add", circle=key))
        p.button("Education options", address(p.org, "options"))
        from core.education_contacts import may_measure
        if may_measure(p):
            p.button("Education use", address(p.org, "usage"))
        p.paginate(label="curricula")
        # Only the displayed slice can tell the reader about a local vacancy.
        for card in p.context["cards"]:
            if card.get("pause"):
                owner_key = p.groups[card["focus"]][0]
                owner_group = choices[owner_key][1]
                if not owner_group.has_coordinator:
                    _, link = _vacancy_link(p, owner_group)
                    card["links"].append(link)
                    _remember_vacancy(p, owner_group)
        return p.page("Manage courses", "A curriculum is an ordered list of courses. Each belongs to one Circle.")
    learn = [("Courses you can join", address(p.org, "join"), "secondary" if writers else "primary"),
             ("Questions", address(p.org, "questions"), "secondary")]
    if not p.context["cards"]:
        if writers:
            p.card("No courses yet", "Save a first draft to get started.")
        else:
            from core.education_enrolment import open_courses
            count = open_courses(p, database_now())
            if count:
                # Nothing here is this person's to read, but there is something to join (direction 244, addendum 1).
                p.card(f"You can join {count} {'Course' if count == 1 else 'Courses'} "
                       + ("of this Circle" if p.circle else "here"), "Check the dates and the reading, then enrol.",
                       address(p.org, "join", circle=p.circle))
            else:
                p.card("No courses to show here", "Courses you can read will appear here.")
            learn.append(("View Circles", reverse("organisation_circles", args=[p.org]), "secondary"))
    manage = [("Add a course", address(p.org, "add" if len(writers) == 1 else "choose",
                                       circle=writers[0] if len(writers) == 1 else None), "primary")] if writers else []
    if choices or settings_access(p):
        manage.append(("Manage courses", address(p.org, "manage", circle=p.circle), "secondary"))
    # A way to choose or ask for a missing Coordinator (_pauses, above) leads the group that it would open again.
    p.context["button_groups"] = button_groups(
        ("Learn", learn), ("Manage your Circles’ courses" if len(choices) > 1 else "Manage your Circle’s courses" if choices
                           else "Manage courses", p.context["actions"] + manage + orders))
    p.context["actions"] = []
    p.cancel = reverse("circle_page", args=[p.org, p.circle]) if p.circle else reverse("organisation_home", args=[p.org])
    p.paginate()
    from src.intevia.services import education_release_reads as released
    for card in p.context["cards"]:
        if card.get("release"):
            exact = released.read_release(credential=p.user, course=UUID(card["focus"]), release=card["release"])
            if exact:
                card["about"] = display.summary(exact["text"]["description"])
    return p.page("Courses", "Offered by " + p.provider if p.circle else "",
                  back="Back to " + (p.provider if p.circle else p.name))


def choose(p):
    for key, (_, group) in p.owners.items():
        if group.grant:
            p.card(group.owner_name, p.name, reverse("circle_page", args=[p.org, key]),
                   tick=address(p.org, "add", circle=key))
    p.paginate(label="Circles")
    return p.page("Choose a Circle", grid=True)


def trial(p):
    from src.intevia.services.education_authority import _read
    tier = _read(p.lo, database_now())["package"]["tier"]
    if tier == "BETA":
        return "During Beta your organisation can authorise more than one teaching Circle."
    if tier in ("SUBSCRIBER", "ROOT"):
        return "Your organisation can authorise more than one teaching Circle."
    return "The free plan covers one teaching Circle. Open Organisation settings to review your subscription."


def options(p):
    p.card("Education options", trial(p))
    return p.page("Education options", "Each authorised Circle has one curriculum. Save its first course to create it.",
                  help="Showing courses to members does not show drafts.")


def curriculum(p):
    if p.task == "start":
        require(p.data is None)
        p.button("Add a course", address(p.org, "add", circle=p.circle))
        return p.page("Your curriculum", "Your Circle’s first saved course starts its curriculum.")
    require(p.working)
    previous = dict(name=p.working.name, description=p.working.description)
    expected = p.state.setdefault("expected", p.working.revision)
    p.card("Owning Circle", p.provider)
    values = p.form(f.curriculum(False), "Save changes", preview=True, **previous)
    if values:
        if p.action == "preview":
            p.card("Preview of " + values["name"], values["description"])
            for title, _, _ in p.rows.values():
                p.card(title)
        elif p.action == "save":
            if expected != p.working.revision:
                p.card("Current version", previous["name"], detail=previous["description"])
                p.card("Your changes", values["name"], detail=values["description"])
                p.state.update(expected=p.working.revision, request=str(uuid4()))
                return p.page("Compare versions", error=ERRORS[4], reapply=True, save=None)
            cmd.revise_curriculum(scope=p.scope, request=p.ref, curriculum=UUID(p.group), expected=expected, **values)
            return p.done(address(p.org, "manage", circle=p.circle))
    return p.page("Edit curriculum", "Change how this list appears in Courses.")


def move(p, order):
    if p.action.startswith(("up:", "down:", "move:")):
        op, index = p.action.split(":")
        i = int(index)
        j = i + {"up": -1, "down": 1, "move": 0}[op]
        if op == "move":
            j = int(p.data["position" + index]) - 1
        require(0 <= i < len(order) and 0 <= j < len(order))
        order.insert(j, order.pop(i))
        p.context["focus"] = j
    p.context["positions"] = range(1, len(order) + 1)


def order(p):
    manage = p.q.get("origin") == "manage"
    p.cancel = address(p.org, "manage" if manage else "courses", circle=p.q.get("filter"),
                       page=p.q.get("from_page"), size=p.q.get("from_size")) + "#course-" + (
                       p.group if manage else next(iter(p.rows), p.group))
    keys = p.state.setdefault("order", list(p.rows))
    rev = p.state.setdefault("revision", p.working.revision)
    if rev != p.working.revision:
        current = [(k, v[0]) for k, v in p.rows.items()]
        proposed = [(k, p.rows[k][0] if k in p.rows else "No longer in the list") for k in keys]
        p.button("Start from current order", p.url("order"))
        p.button("Compare lists", "#comparison")
        return p.page("The list has changed", "Highlighted courses were moved, or are in only one list.",
                      error=("The list has changed", "The courses or their order have changed.",
                             "Your order hasn’t been saved.", "Compare the two lists and move the courses again.",
                             "Your Circle Coordinator can help with the order."),
                      comparison=display.compare(current, proposed))
    move(p, keys)
    if p.action == "save":
        cmd.change_order(scope=p.scope, request=p.ref, curriculum=UUID(p.group), expected=rev,
                         order=[UUID(k) for k in keys], reason="Change order")
        return p.done(p.cancel)
    return p.page("Change order", "Move courses into the order you want people to see them.",
                  ordered=[dict(title=p.rows[k][0]) for k in keys], save="Save order")


def definitions(p):
    require(p.working)
    return m.CourseVersion.objects.filter(course=p.place.course).order_by("-version_number")


def versions(p):
    timeline = []
    for v in definitions(p):
        exists = hasattr(v, "detail")
        timeline.append(dict(title=f"Version {v.version_number}", date=v.occurred_at,
            line=v.course_name if exists else "Deleted", url=p.url("course", version=v.lineage_reference) if exists else None))
    p.context["timeline"] = timeline
    p.paginate("timeline", "versions")
    return p.page("Course versions", "Choose a saved version to read it.")


def current(p):
    ref = next(r.version for r in p.working.courses if r.course == p.key)
    if not ref:
        return None
    draft = drafts.read_drafts(scope=p.scope, curriculum=UUID(p.group), course=p.key,
        version=p.q.get("version", ref), admitted_names={UUID(k): v for k, v in access.member_names(p.lo, p.actor)})
    require(draft and draft.selected)
    return draft.selected


def details(p, data, rendered=False):
    for label, key in (("About this course", "description"), ("Learning objectives", "objectives"), ("Who it’s for", "audience")):
        value = data[key]
        result = value if rendered else display.formatted(p.lo, p.user, value) if value else "Not specified"
        if display.note([result]):
            p.context["blocked"] = True
        p.card(label, result)
    p.card("Evaluation", "Feedback")


def course(p):
    if p.q.get("origin") == "courses":
        p.cancel = address(p.org, circle=p.q.get("filter"), page=p.q.get("from_page"),
                           size=p.q.get("from_size")) + "#course-" + p.course
    if not p.working:
        require(p.latest and not p.q.get("version"))
        return p.done(p.url("release", release=p.latest.reference, origin=p.q.get("origin"),
                            filter=p.q.get("filter"), from_page=p.q.get("from_page"), from_size=p.q.get("from_size")))
    record = current(p)
    if not record:
        if p.writes:
            p.button("Edit course", p.url("edit"), "primary")
            p.button("Delete draft course", p.url("delete"), "danger")
        return versions(p)
    vacancy(p, p.drafts, True)
    if record.title != p.title or record.number != definitions(p).filter(detail__isnull=False).first().version_number:
        p.notice(f"You're reading version {record.number}")
    from core.object_discussion import section
    p.context["talk"] = section(p.request, p.org, UUID(p.circle), "course", p.key)
    details(p, vars(record))
    detail = definitions(p).get(lineage_reference=record.version).detail
    p.card("How people learn", mode.LABELS.get(detail.delivery_mode, "Decide later"))
    if detail.estimated_duration_days is not None:
        p.card("Estimated duration in days", str(detail.estimated_duration_days))
    p.card("Educator", record.educator or ("Member" if record.educator_chosen else "No educator chosen"))
    # Teaching and classes is the newest release's own page, under the same rule as its button there.
    teach = [("Teaching and classes", p.url("teaching", release=p.latest.reference), "primary")] if p.latest and p.writes else []
    change = [("Edit course", p.url("edit"), "secondary" if teach else "primary")] if p.writes else []
    change += [("Sessions", p.url("sessions"), "secondary"), ("Reading list", p.url("readings"), "secondary")]
    kept = [(f"View release {p.latest.number}", p.url("release", release=p.latest.reference), "secondary")] if p.latest else []
    kept += [("Releases", p.url("releases"), "secondary"), ("Course versions", p.url("versions"), "secondary")]
    if p.writes and p.place.course.pk is not None:
        if not m.CourseRelease.objects.filter(definition__lineage_reference=record.version, placement=p.place).exists():
            kept.append(("Delete draft version", p.url("delete", version=record.version), "danger"))
        if not p.latest:
            kept.append(("Delete draft course", p.url("delete"), "danger"))
    # What a vacancy offers (vacancy, above) comes first: until it is mended nothing below can change the course.
    p.context["button_groups"] = button_groups(
        ("Teach this course", teach), ("Change this course", p.context.pop("actions") + change), ("Releases and versions", kept))
    p.context["actions"] = []
    return p.page(record.title, "Offered by " + p.provider, back="Back to courses",
                  help="This draft is only for your Circle. Saving it does not release or schedule it.")


def write(p):
    edit = p.task == "edit"
    candidates = p.drafts.curricula
    require(p.writes and len(candidates) <= 1 and (not p.group or p.working))
    group = p.working if p.group else candidates[0] if candidates else None
    initial = {}
    if edit:
        prior = current(p)
        token, _ = cmd.editing_state(scope=p.scope, course=p.key)
        if prior:
            detail = definitions(p).get(lineage_reference=prior.version).detail
            initial = dict(title=prior.title, description=prior.description, objectives=prior.objectives,
                           delivery_mode=detail.delivery_mode or "", audience=prior.audience,
                           estimated_duration_days=detail.estimated_duration_days,
                           educator=str(detail.educator.identity_id) if detail.educator else "")
        expected = p.state.setdefault("expected", token)
    else:
        explicit = group is not None
        p.state.setdefault("destination", str(group.curriculum) if explicit else None)
        expected = p.state.setdefault("expected", group.revision if explicit else None)
    names = list(access.educator_names(p))
    stale = False
    if p.action == "educators":
        search = p.data.get("name_search", "").strip()
        hits = [(key, name, address(p.org, "educator", circle=p.circle, person=key))
                for key, name in names if search.casefold() in name.casefold()]
        p.context.update(picking=True, people=hits, name_search=search)
    elif p.action == "remove-educator":
        p.data = p.data.copy()
        p.data["educator"] = ""
    elif p.action.startswith("educator:"):
        selected = p.action.split(":", 1)[1]
        p.data = p.data.copy()
        p.data["educator"] = selected
    fields = p.data if p.data is not None else initial
    selected = fields.get("educator")
    if selected and selected not in dict(names):
        stale = True
        if p.data is not None:
            p.data = p.data.copy()
            fields = p.data
        fields["educator"] = ""
        p.notice(mode.CHOOSE, "The previous choice is no longer available.", tone="error")
    p.context.update(educator_label=dict(names).get(fields.get("educator")))
    p.card("Owning Circle", p.provider, detail=group.name if group else "")
    values = p.form(f.definition(edit, names), "Save course", preview=True, **initial)
    if values and not stale:
        if p.action == "preview":
            details(p, values)
            p.card("How people learn", mode.LABELS.get(values["delivery_mode"], "Decide later"))
            if values["estimated_duration_days"] is not None:
                p.card("Estimated duration in days", str(values["estimated_duration_days"]))
            p.card("Educator", dict(names).get(values["educator"], "No educator chosen"))
            return p.page("Course preview", "This is how your draft will look. Nothing has been saved.")
        if p.action == "save":
            if edit and expected != token:
                p.context["error"] = ERRORS[4]
                p.card("Current version", prior.title if prior else "Deleted")
                if initial:
                    details(p, initial)
                p.card("Your changes", values["title"])
                details(p, values)
                p.state.update(expected=token, request=str(uuid4()))
                return p.page("Compare versions", reapply=True, save=None)
            source = cmd.Definition(values["title"], values["description"], values["objectives"],
                                    values["audience"], UUID(values["educator"]) if values["educator"] else None,
                                    values["delivery_mode"], values["estimated_duration_days"])
            args = dict(scope=p.scope, request=p.ref, reason=values["reason"], source=source, expected=expected)
            if edit:
                receipt = cmd.append_definition(**args, course=p.key)
            else:
                dest = p.state["destination"]
                receipt = cmd.save_course(**args, course=UUID(p.state["new"]), curriculum=UUID(dest) if dest else None)
            return p.done(p.url("course", course=receipt.course, group=receipt.curriculum, version=receipt.version))
    help_line = (f"The first course starts the curriculum for {p.provider}."
                 if not group else "Your course will be added at the end of the list.")
    return p.page("Edit course" if edit else "Add a course",
                  "Saving creates a draft version. Earlier releases stay as they are." if edit else "Save a draft for your Circle to work on.",
                  help=("The current release will stay the same." if p.latest else "This will stay a draft.") if edit else help_line,
                  educators=names, evaluation=True)


def delete(p):
    token, _ = cmd.editing_state(scope=p.scope, course=p.key)
    ref = p.q.get("version")
    if ref:
        require(current(p))
    values = p.form(dict(reason=f.reason("Reason for deletion", "Give a reason for deletion.")), "Review deletion")
    if values:
        target = deletion.Deletion(UUID(p.group), p.state.setdefault("revision", p.working.revision), p.key,
                                   p.state["expected"], ref, p.ref, values["reason"])
        if p.action == "confirm":
            deletion.confirm_deletion(scope=p.scope, target=target, confirmation=p.state["confirm"],
                                      confirmed=True, csrf_checked=True)
            return p.done(address(p.org, circle=p.circle))
        p.state["confirm"] = deletion.prepare_deletion(scope=p.scope, target=target)
        p.context.update(confirm=True, save="Delete draft version" if ref else "Delete draft course", danger=True)
    p.state.setdefault("expected", token)
    p.state.setdefault("revision", p.working.revision)
    return p.page("Delete draft version" if ref else "Delete draft course", p.title)


def settings_access(p, *, presenting=True):
    try:
        auth.settings_route(p.lo, p.actor, presenting=presenting)
        return True
    except CourseRefused:
        return False


def propose(p, circle, title, wording, attachment=None):
    from uuid import uuid5
    from src.intevia.services import discussion, discussion_posts
    route = dict(credential=p.user, organism_uuid=p.org, circle_uuid=circle)
    discussion.ensure_board(**route, request_uuid=uuid5(p.ref, "board"))
    category = next((c for c in discussion.board_categories(**route)["categories"]
                     if c["functional_code"] == "DISCUSSION" and c["can_start_topic"]), None)
    require(category)
    topic = discussion_posts.start_topic(**route, category_uuid=category["category_uuid"],
        thread_uuid=uuid5(p.ref, "proposal"), post_uuid=uuid5(p.ref, "post"), request_uuid=uuid5(p.ref, "open"),
        topic_type="SUGGESTION", title=title, markdown=wording)
    cq.put_forward(**route, thread_uuid=topic["thread"], version_uuid=topic["version"],
                   request_uuid=p.ref, attachment=attachment)
    return p.done(reverse("discussion_topic", args=[p.org, circle, topic["thread"]]) if circle else address(p.org, "ownership"))


def ownership(p):
    vote_required, _ = auth.settings_route(p.lo, p.actor, presenting=True)
    p.cancel = reverse("organisation_settings", args=[p.org]) + "?tab=education"
    p.context.update(back="Back to Organisation settings")
    for item in m.Curriculum.objects.filter(organisation=p.lo):
        row = auth.head(item)
        if not row or not auth.unmanaged(p.lo, row.owner):
            continue
        scope = auth.Scope(p.user, p.actor.identity_id, p.actor.access_epoch, p.org, row.owner.circle_uuid)
        rev, available = cmd.management_state(scope=scope, curriculum=item.curriculum_uuid)
        require(available)
        if p.task == "ownership":
            label = p.circles.get(str(row.owner.circle_uuid), {}).get("full_name", "The owning Circle")
            if auth.active("default", "core_circle", row.owner, database_now()):
                lines = (f"{label} has no members.", "The courses and their history stay with the Circle.",
                         "Review course ownership or help people rejoin the Circle.",
                         "Your Organisation Coordinator can explain the next step.")
            else:
                lines = (f"{label} has closed.", "Its courses and their history have been kept.",
                         "Review course ownership to choose another Circle.",
                         "Your Organisation Coordinator can help with the change.")
            p.notice("No one can currently manage these courses", *lines, tone="error")
            p.card(row.name, "",
                   address(p.org, "transfer", target=item.curriculum_uuid), detail="Review course ownership")
            continue
        if str(item.curriculum_uuid) != p.q.get("target"):
            continue
        choices = []
        for key, label in p.circles.items():
            c = m.Circle.objects.get(circle_uuid=key)
            if c != row.owner:
                from src.intevia.services.education_grant import destination
                try:
                    at = database_now()
                    auth.operating("default", p.lo, c, at)
                    destination(p.lo, c, at)
                except CourseRefused:
                    continue
                choices.append((key, label["full_name"]))
        if not choices:
            p.button("Circles", reverse("organisation_circles", args=[p.org]))
            p.notice("No one can currently manage these courses", "An active Circle needs a Coordinator, permission to deliver Courses and no curriculum of its own to take over.",
                     "Ownership hasn’t changed.", "Check the Circles in this organisation.", "Your Organisation Coordinator can help restore an eligible Circle.", tone="error")
            return p.page("Course ownership")
        expected = p.state.setdefault("expected", rev)
        p.card("Curriculum", row.name, detail=p.circles.get(str(row.owner.circle_uuid), {}).get("full_name","The owning Circle"))
        values = p.form(dict(new=f.choice("New Circle", [("", "Choose a new Circle"), *choices]),
                             reason=f.reason("Reason for the change")), "Review change")
        if values:
            args = dict(scope=scope, curriculum=item.curriculum_uuid, new_circle=UUID(values["new"]),
                        reason=values["reason"], expected=expected)
            proposal = succession.succession_proposal(**args)
            if p.action == "confirm":
                require(proposal.binding == p.state["binding"])
                if p.data.get("vote") == "new" and proposal.vote_required:
                    return propose(p, None, "Course ownership", proposal.binding)
                vote = None
                if proposal.vote_required:
                    vote = {str(x.vote.result): x.vote for x in proposal.choices}[p.data.get("vote")]
                cmd.succeed(**args, request=p.ref, vote=vote)
                return p.done(p.cancel)
            p.state["binding"] = proposal.binding
            p.card("Check the change", proposal.text)
            p.context.update(confirm=True, save="Put to a vote" if proposal.vote_required and not proposal.choices else "Change ownership",
                             votes=proposal.choices, voting=proposal.vote_required)
        return p.page("Choose a new owning Circle", "The courses and their history will stay together.")
    require(p.task == "ownership")
    # The same card as on every settings page (rulings LG4 and LG5). Who decides is main's own settings route:
    # the Organisation Coordinator, or a vote where the organisation changes its settings by vote.
    decision = ("Your organisation decides this change by vote." if vote_required else
                "The Organisation Coordinator decides which Circle takes over a curriculum.")
    p.notice("Who decides changes here", decision, tone="info")
    return p.page("Course ownership")


def visibility(p):
    from src.intevia.services import discussion
    require(p.scope)
    circle = UUID(p.circle)
    args = dict(credential=p.user, organism_uuid=p.org, circle_uuid=circle)
    current = cq.circle_course_visibility(**args)
    before = str(current["version"]) if current["version"] else None
    previous = p.state.setdefault("previous", before)
    enabled = entitlement_effective(p.org, "COURSE_MEMBER_VISIBILITY", at=database_now())
    on = current["choice"] == "ON"
    p.card("Recorded choice", "Yes" if on else "No")
    audience = f"All members of {p.name}" if enabled and on else f"Members of {p.provider} only"
    if on and not enabled:
        audience += ". The saved choice will apply again when subscriber access returns."
    p.card("Who can see releases now", audience)
    basis = discussion._rows("""
        SELECT public.edu_visibility_round(l.id,c.circle_uuid::text,%s,public.intevia_clock_statement()) AS result,
          (public.disc_office(l.id,c.id,%s,public.intevia_clock_statement())->>'route'='CIRCLE_COORDINATOR') AS office,
          (public.cq_settings_at(l.id,public.intevia_clock_statement())->>'enabled')::boolean AND
           (SELECT count(DISTINCT m.identity_id) FROM public.core_organismmembership m WHERE
            m.living_organism_id=l.id AND public.disc_member_state(l.id,m.identity_id,public.intevia_clock_statement())='ACTIVE'
            AND public.disc_audience(l.id,c.id,m.identity_id,'MEMBERS',public.intevia_clock_statement()))>=3 AS voting
        FROM public.core_livingorganism l JOIN public.core_circle c ON c.parent_organism_id=l.id
        WHERE l.id=%s AND c.circle_uuid=%s""", [before, p.actor.pk, p.lo.pk, circle])[0]
    result = basis["result"]
    if isinstance(result, str):
        import json
        result = json.loads(result)
    direct = not basis["voting"] or "repeat_result" in result
    p.context["proposing"] = not direct
    if result.get("open"):
        from src.intevia.services import discussion_posts
        candidate = discussion._rows("""
            SELECT thread_uuid FROM public.core_cqact WHERE organism_id=%s AND operation='INITIATE'
            AND request#>>'{attachment,kind}'='CIRCLE_COURSE_VISIBILITY'
            AND request#>>'{attachment,spec,circle}'=%s
            AND request#>>'{attachment,spec,predecessor}' IS NOT DISTINCT FROM %s
            AND recorded_at<=public.intevia_clock_statement() AND effective_at<=public.intevia_clock_statement()
            ORDER BY ordinal DESC LIMIT 1""", [p.lo.pk, str(circle), before])
        if candidate:
            thread = candidate[0]["thread_uuid"]
            try:
                topic = discussion_posts.read_thread(**args, thread_uuid=thread)["topic"]
            except (discussion.DiscussionUnavailable, discussion.DiscussionRefused):
                topic = None
            if topic and topic["title"]:
                p.button("View vote", reverse("discussion_topic", args=[p.org, circle, thread]))
    if result.get("open"):
        p.button("Topics and Board votes", reverse("board_discussion", args=[p.org, p.circle]))
        p.notice("The vote is still open", "The recorded choice hasn’t changed.")
    elif p.writes and (not direct or basis["office"]):
        pair = {k: UUID(result[k]) for k in ("first_result", "repeat_result") if k in result}
        if pair:
            p.notice("Two votes could not decide", "The Circle Coordinator can now decide.")
        if result.get("repeat_of"):
            p.notice("The vote could not decide", "Put the question to the Circle again.")
        fields = dict(choice=f.choice("Show released courses to all organisation members?",
                      ([("ON", "Yes")] if enabled else []) + [("OFF", "No")], current["choice"]))
        if direct:
            fields["reason"] = f.words("Reason", "Give a reason of up to 999 characters.", "Explain your choice in up to 999 characters.", 999)
        saved = p.state.setdefault("round", result)
        values = p.form(fields, "Save visibility" if direct else "Put to a vote again" if result else "Propose a change")
        if values:
            require(before == previous and saved == result)
            if direct:
                cq.decide_course_visibility(**args, predecessor=previous, request_uuid=p.ref, **values, **pair)
                return p.done(p.url("visibility"))
            attachment = cq.circle_course_visibility_attachment(organism_uuid=p.org, circle_uuid=circle,
                predecessor=UUID(previous) if previous else None, choice=values["choice"])
            p.card("Course visibility", "Yes" if values["choice"] == "ON" else "No")
            if p.action == "confirm":
                require(p.state["choice"] == values["choice"])
                return propose(p, circle, "Course visibility", attachment["text"], attachment)
            p.state["choice"] = values["choice"]
            p.context.update(confirm=True, save="Put to a vote")
    return p.page("Course visibility", f"Choose whether members of {p.name} can see this Circle’s released courses before they are scheduled.",
                  help=f"Subscriber feature. Drafts stay in {p.provider}. Access to Library documents is checked separately.")


def contact(p):
    """Draw a card for each name held by an Organisation Coordinator of this organisation now. Two of them with
    the same name get one card. With none there is no card."""
    from src.intevia.services import discussion
    from src.intevia.services.person_names import shown_name_sql
    rows = discussion._rows("SELECT DISTINCT " + shown_name_sql("i.id") + """ AS display_name FROM public.core_identity i
        JOIN public.core_organismmembership m ON m.identity_id=i.id
        WHERE m.living_organism_id=%s AND public.circle_lo_office(m.living_organism_id,i.id,
        public.intevia_clock_statement(),public.intevia_clock_statement()) IS NOT NULL""", [p.lo.pk])
    for row in rows:
        p.card("Organisation Coordinator", row["display_name"] or "Name unavailable")
    p.cancel = reverse("organisation_home", args=[p.org])
    return p.page("Contact the Organisation Coordinator", p.name, back="Back to " + p.name)


def educator(p):
    name = dict(access.educator_names(p))[p.q["person"]]
    return p.page(name, "Member of " + p.provider)


COURSES = dict(contact=contact, guide=guide, reseat=reseat, educator=educator, courses=courses, manage=courses, choose=choose, options=options, start=curriculum, rename=curriculum,
               order=order, course=course, versions=versions, add=write, edit=write, delete=delete,
               ownership=ownership, transfer=ownership, visibility=visibility)

"""Let Support look: Support's own fixed pages of an organisation (direction 192, box 5; design way C).

Each page is drawn from the record by a reader that takes the organisation and a moment, and **no person**: no
reader here admits anybody by membership, and none of main's readers of members' pages is called. So nothing
that is a person's own can show, and nothing can be written: these functions only read.

What is never read here: Study Notes, Reading Lists, any discussion, Topic or post, any ballot or vote, any
application or its answers, any email address or username, Courses and enrolments, and Library documents that
are not laws.

Every page is opened through ``support_look.read``, which checks the look and writes the page's line in the same
transaction that calls the reader.
"""
from django.db import connection

from core import models
from src.intevia.services import _record_names
from src.intevia.services.person_names import shown_name_sql

PAGES = {"organisation": "The organisation", "board": "The Board", "voting": "How this organisation votes",
         "laws": "Its laws in force", "law": "One law", "person": "The person who asked"}
OFFICES = {("LIVING_ORGANISM", "COORDINATOR"): "Organisation Coordinator", ("CIRCLE", "COORDINATOR"): "Circle Coordinator"}
KINDS = {"GOVERNANCE": "The Board", "GENERIC": "A Circle", "COMMITTEE": "A committee"}
STATES = {"ACTIVE": "Open", "DORMANT": "Dormant", "CLOSED": "Closed", "FORMING": "Being formed"}


def _rows(sql, params):
    """Run a query and give back its rows as dicts. It asks nobody's leave: ``support_look.read`` has checked
    the look."""
    with connection.cursor() as cursor:
        cursor.execute(sql, params)
        names = [column.name for column in cursor.description]
        return [dict(zip(names, row)) for row in cursor.fetchall()]


def _office(scope, code):
    """Give back an office in words. One that is not in ``OFFICES`` gets its code, with spaces and one capital."""
    return OFFICES.get((scope, code), code.replace("_", " ").capitalize())


def organisation(owner, cut):
    """Its name, and each Circle with its kind, its state and who coordinates it."""
    name, short = _record_names.full_name_and_short_label(owner_id=owner.pk, cut=cut)
    circles = []
    for circle in models.Circle.objects.filter(parent_organism=owner).order_by("pk"):
        full, _ = _record_names.full_name_and_short_label(owner_id=owner.pk, cut=cut, circle=circle)
        state = _rows("SELECT public.circle_effective_state(%s,%s,%s) AS state", [circle.pk, cut, cut])[0]["state"]
        holders = _rows(f"""SELECT {shown_name_sql("h.person")} AS name FROM public.circle_holders(%s,%s,%s) h ORDER BY 1""",
                        [circle.pk, cut, cut])
        circles.append({"name": full, "kind": KINDS.get(circle.kind, "A Circle"), "state": STATES.get(state, state or "Not open"),
                        "coordinators": ", ".join(row["name"] for row in holders) or "Nobody is seated"})
    counted = _rows("""SELECT count(*) AS members FROM public.core_organismmembership m
                       WHERE m.living_organism_id=%s AND public.disc_member_state(%s,m.identity_id,%s)='ACTIVE'""",
                    [owner.pk, owner.pk, cut])[0]["members"]
    return {"name": name, "short": short, "members": counted, "circles": circles}


def board(owner, cut):
    """The trustees, and each office of the organisation with who holds it in good standing now."""
    seats = _rows(f"""
        SELECT {shown_name_sql("m.identity_id")} AS name, t.effective_at AS since
          FROM public.core_circle c JOIN public.core_circleparticipation t ON t.circle_id=c.id
          JOIN public.core_organismmembership m ON m.id=t.membership_id
         WHERE c.parent_organism_id=%s AND c.kind='GOVERNANCE' AND t.effective_at<=%s
           AND NOT EXISTS(SELECT FROM public.core_circleparticipationend e WHERE e.participation_id=t.id AND e.effective_at<=%s)
         ORDER BY t.effective_at, t.id""", [owner.pk, cut, cut])
    held = _rows(f"""
        SELECT f.role_scope, f.role_code, {shown_name_sql("m.identity_id")} AS name, a.circle_id
          FROM public.c2_seat_facts(%s,%s,%s) f JOIN public.core_organismmembership m ON m.id=f.membership_id
          JOIN public.core_contextualroleassignment a ON a.id=f.assignment_id
         WHERE f.standing='QUALIFIED' ORDER BY f.role_scope DESC, f.role_code, 3""", [owner.pk, cut, cut])
    vacant = _rows("""
        SELECT d.code FROM public.core_organismroledefinition d
         WHERE d.living_organism_id=%s AND d.kind='BOARD_OFFICE' AND d.active AND NOT EXISTS(
           SELECT FROM public.core_contextualroleassignment a WHERE a.role_definition_id=d.id
              AND public.elect_office_effective(a.id,%s,%s)) ORDER BY d.code""", [owner.pk, cut, cut])
    return {"trustees": seats,
            "offices": [{"office": _office(row["role_scope"], row["role_code"]), "holder": row["name"]} for row in held]
            + [{"office": _office("LIVING_ORGANISM", row["code"]), "holder": "Vacant"} for row in vacant]}


def voting(owner, cut):
    """Show Support the same checked preview, or the settings in force once voting is on."""
    import json

    from core import voting_rules, voting_rules_page
    from src.intevia.services import voting_policy
    row = _rows("""SELECT public.cq_settings_values_at(%s,%s,%s) AS settings,
        (SELECT a.act_uuid FROM public.core_cqact a WHERE a.organism_id=%s AND a.operation='SETTINGS'
         AND a.effective_at<=%s AND a.recorded_at<=%s ORDER BY a.ordinal DESC LIMIT 1) AS version""",
        [owner.pk, cut, cut, owner.pk, cut, cut])[0]
    found = row["settings"]
    settings = json.loads(found) if isinstance(found, str) else (found or {})
    preview = not settings.get("enabled")
    facts = [("Voting", "Off" if preview else "On")]
    if settings:
        board = models.Circle.objects.filter(parent_organism=owner, kind="GOVERNANCE").values_list("circle_uuid", flat=True).first()
        displayed = voting_rules.as_switched_on(owner, board, settings) if preview else settings
        named = voting_rules_page._named_rules(owner, row["version"]) if preview else None
        held = voting_rules_page._trustees(owner) if preview and board and named and "take_part" in named else 0
        # Once the Board has adopted its voting Policy, its votes are counted by that (0650).
        policy = voting_policy.adopted(owner) if board and not preview else None
        policy = policy if policy and policy["state"] == "IN_FORCE" else None
        for body, whose, who in (("BOARD", "The Board", "trustees"), ("MEMBERS", "The members", "members")):
            if body == "BOARD" and board is None:
                continue
            if preview:
                scope = ("ALL_BOARDS", str(board) if body == "BOARD" else "LO")
                lines = voting_rules_page.body_lines(displayed, scope, {}, who=who,
                    size=voting_rules_page._seats(owner) if body == "BOARD" else None,
                    named=(named if named is not None else {}) if body == "BOARD" else named, held=held)
                facts += [(f"{whose}: {line['label'][0].lower()}{line['label'][1:]}", line["words"]) for line in lines[:-1]]
            else:
                counted = voting_rules.main_counts_by(settings, body, board)
                if body == "BOARD" and policy:
                    clauses = [law for law in settings.get("provisions", []) if law.get("stage") == "VOTE" and law.get("decision") == "ALL_DECISIONS"
                               and law.get("body") in ("ALL_BOARDS", str(board))]
                    counted |= voting_policy.over(counted, clauses, policy)
                said = voting_rules.words(counted, who)
                facts += [(f"{whose}: {label[0].lower()}{label[1:]}", said[key]) for key, label in voting_rules.LABELS]
        facts += [("Days to prepare a vote", displayed.get("preparation_days")), ("Days a vote is open", displayed.get("vote_days")),
                  ("A Clarity stage before a vote", "Yes" if displayed.get("clarity_stage") else "No")]
        if policy:
            facts += [("The Board’s voting Policy", f"In force since {policy['adopted_at'][:10]}"), ("The Board: days a vote is open", policy["rules"]["vote_days"]),
                      ("The Board: a Clarity stage before a vote", "Yes" if policy["rules"]["clarity_stage"] else "No")]
    return {"preview": preview, "facts": [(label, value) for label, value in facts if value is not None]}


def laws(owner, cut):
    """Each law in force: its class, version and date. The words are on the law's own page of the look."""
    return {"laws": _rows("""
        SELECT l.binding, l.display_class, l.class_name, l.version_number, l.effective_from, l.inherited
          FROM public.l_laws_at(%s,%s,%s) l ORDER BY l.inherited, l.class_name, l.effective_from, l.binding""",
        [owner.organism_id, cut, cut])}


def law(owner, cut, binding):
    """One law in force, with its words. None where it is not this organisation's, or not in force now."""
    found = _rows("""
        SELECT l.binding, l.display_class, l.class_name, l.version_number, l.effective_from, l.inherited, v.content
          FROM public.l_laws_at(%s,%s,%s) l JOIN public.core_libraryresourceversion v ON v.id=l.version
         WHERE l.binding::text=%s""", [owner.organism_id, cut, cut, str(binding)])
    return found[0] if found else None


def person(owner, cut, asker):
    """The person who asked: their membership here, their Board seat and their offices. Nothing else of theirs."""
    if asker is None:
        return {"asked_by_intevia": True}
    state = _rows("SELECT public.disc_member_state(%s,%s,%s) AS state", [owner.pk, asker.pk, cut])[0]["state"]
    name = _rows(f"SELECT {shown_name_sql('i.id')} AS name FROM public.core_identity i WHERE i.id=%s", [asker.pk])[0]["name"]
    offices = _rows("""
        SELECT f.role_scope, f.role_code FROM public.c2_seat_facts(%s,%s,%s) f
          JOIN public.core_organismmembership m ON m.id=f.membership_id
         WHERE m.identity_id=%s AND f.standing='QUALIFIED' ORDER BY 1 DESC, 2""", [owner.pk, cut, cut, asker.pk])
    trustee = bool(_rows("""
        SELECT 1 FROM public.core_circle c JOIN public.core_circleparticipation t ON t.circle_id=c.id
          JOIN public.core_organismmembership m ON m.id=t.membership_id
         WHERE c.parent_organism_id=%s AND c.kind='GOVERNANCE' AND m.identity_id=%s AND t.effective_at<=%s
           AND NOT EXISTS(SELECT FROM public.core_circleparticipationend e WHERE e.participation_id=t.id AND e.effective_at<=%s)""",
        [owner.pk, asker.pk, cut, cut]))
    states = {"ACTIVE": "A member", "PROBATIONARY": "A member on probation", "SUSPENDED": "A suspended member",
              "RESTRICTED": "A member with restrictions"}
    return {"name": name, "membership": states.get(state, "Not a member now"), "trustee": trustee,
            "offices": [_office(row["role_scope"], row["role_code"]) for row in offices]}


def draw(page, look, record=""):
    """What one page of a look shows. Raises LookupError for a page or a record that is not there."""
    from core import support
    owner, cut = look.living_organism, support._now()
    if page == "law":
        found = law(owner, cut, record)
        if found is None:
            raise LookupError(page)
        return found
    if page == "person":
        return person(owner, cut, look.request.sender)
    if page not in ("organisation", "board", "voting", "laws"):
        raise LookupError(page)
    return {"organisation": organisation, "board": board, "voting": voting, "laws": laws}[page](owner, cut)

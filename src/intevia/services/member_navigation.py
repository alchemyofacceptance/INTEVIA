"""Member destinations in one organisation at one post-lock cut."""

from uuid import UUID

from django.db import DatabaseError, InterfaceError, transaction

from core.models import CircleBirthDescription, CircleStateEvent, OrganismMembership, OrganismRoleDefinition
from src.intevia.services import _circle_activity, _record_names, discussion, discussion_posts
from src.intevia.services._office_family import office_family, office_family_head
from src.intevia.services.circle_participation import LIVE_PLACES
from src.intevia.services.clock import database_now
from src.intevia.services.organism_command_support import _lock_actor, _lock_registered_organism
from src.intevia.services.person_names import membership_label_sql


class NavigationUnavailable(PermissionError):
    def __init__(self, *args):
        super().__init__("This organisation is unavailable to you.")


def _probation_destinations(owner_id, reader_id, cut):
    """Return reachable Circle IDs and exact pinned offices, including superseded pins."""
    coordinator = "public.disc_office(b.organism_id,b.circle_id,%(reader)s,%(cut)s) IS NOT NULL"
    rows = discussion._rows(f"""
        WITH categories AS (
            SELECT b.organism_id, b.circle_id, c.category_uuid
              FROM public.core_discboard b
              JOIN public.disc_categories c ON c.board_uuid=b.board_uuid
             WHERE b.organism_id=%(owner)s AND b.circle_id IS NOT NULL
               AND public.disc_audience(b.organism_id,b.circle_id,%(reader)s,c.access_level,%(cut)s)
        )
        SELECT circle_id, NULL AS role_uuid FROM categories
        UNION
        SELECT b.circle_id, d.role_uuid
          FROM categories b
          JOIN public.core_discthread t ON t.category_uuid=b.category_uuid
          JOIN public.discp_posts opening ON opening.thread_uuid=t.thread_uuid AND opening.post_number=1
          JOIN public.core_organismroledefinition d ON d.role_uuid=t.office_definition_uuid
         WHERE d.living_organism_id=b.organism_id AND d.scope='LIVING_ORGANISM' AND d.kind='BOARD_OFFICE'
           AND d.received_at<=%(cut)s AND d.effective_at<=%(cut)s AND d.recorded_at<=%(cut)s
           AND opening.received_at<=%(cut)s AND opening.effective_at<=%(cut)s AND opening.recorded_at<=%(cut)s
           AND (public.disc_audience(b.organism_id,b.circle_id,%(reader)s,'MEMBERS',%(cut)s)
             OR public.disc_audience(b.organism_id,b.circle_id,%(reader)s,'PROBATIONARY',%(cut)s))
           AND {discussion_posts._title_visible_sql(coordinator)}
    """, {"owner": owner_id, "reader": reader_id, "cut": cut})
    pins_by_circle = {}
    for row in rows:
        pins = pins_by_circle.setdefault(row["circle_id"], set())
        if row["role_uuid"] is not None:
            pins.add(row["role_uuid"])
    return pins_by_circle


def _board_offices(owner_id, cut):
    roles = OrganismRoleDefinition.objects.filter(
        living_organism_id=owner_id, scope="LIVING_ORGANISM", kind="BOARD_OFFICE", active=True,
        effective_at__lte=cut, received_at__lte=cut, recorded_at__lte=cut,
    ).order_by("code", "role_uuid").values_list("role_uuid", "code")
    offices = []
    for definition, code in roles:
        family = office_family(owner_id=owner_id, code=code, requested=definition, at=cut)
        if family is not None:
            current, _, tenure = family
            row = {"office_definition_uuid": current, "label": _record_names.office_label(code),
                   "vacant": any(term["state"] == "vacant" for term in tenure)}
            ongoing = next((term for term in tenure if term["state"] == "ongoing"), {})
            if ongoing.get("holder_name"):
                row["holder_name"] = ongoing["holder_name"]
            offices.append(row)
    return offices


def _circle_description(birth, full_name, cut):
    """Project the introduction for this admitted Circle at the navigation cut."""
    if birth.circle.kind == "GOVERNANCE":
        return {"source": "board_interface", "text": (
            f"The {full_name} is the organisation's Governance Circle. "
            "Here you can find its offices and the records you can read."
        )}
    if birth.circle.kind in ("APPLICATION", "FINANCE", "OPERATIONS"):
        prefix = "circle-purpose:"
        if birth.action == "CREATE_DORMANT" and birth.evidence_reference.startswith(prefix):
            purpose = birth.evidence_reference[len(prefix):]
            if purpose.strip():
                return {"source": "birth_purpose", "text": purpose}
    if birth.circle.kind == "GENERIC":
        purpose = CircleBirthDescription.objects.filter(
            circle_id=birth.circle_id, birth_event_id=birth.pk, effective_at__lte=cut, recorded_at__lte=cut,
        ).values_list("purpose", flat=True).first()
        if purpose and purpose.strip():
            return {"source": "birth_purpose", "text": purpose}
    return None


def _admitted_scope(credential, organism_uuid):
    if getattr(credential, "pk", None) is None or not isinstance(organism_uuid, UUID):
        raise NavigationUnavailable()
    actor = _lock_actor(database_alias="default", credential=credential, unavailable=NavigationUnavailable)
    # An anchor locates the lock. Only effective membership after the lock admits the read.
    owner_id = OrganismMembership.objects.filter(
        living_organism__organism_id=organism_uuid, identity=actor,
    ).values_list("living_organism_id", flat=True).first()
    if owner_id is None:
        raise NavigationUnavailable()
    _lock_registered_organism("default", organism_uuid)
    cut = database_now()
    state = discussion._rows("SELECT public.disc_member_state(%s,%s,%s) AS state",
                             [owner_id, actor.pk, cut])[0]["state"]
    if state not in ("ACTIVE", "SUSPENDED", "RESTRICTED", "PROBATIONARY"):
        raise NavigationUnavailable()

    return actor, owner_id, cut, state


def may_create_circle(actor, owner_id, cut, state):
    # Same membership and effective office as a named GENERIC command.
    # Both callers hold the actor and organisation locks for this cut.
    if state != "ACTIVE" or not OrganismMembership.objects.filter(
        living_organism_id=owner_id, identity=actor, state="ACTIVE",
    ).exists():
        return False
    return discussion._rows(
        "SELECT public.circle_lo_office(%s,%s,%s,%s) IS NOT NULL AS held",
        [owner_id, actor.pk, cut, cut],
    )[0]["held"]


def _organisation_name(organism_uuid, owner_id, cut):
    full, short = _record_names.full_name_and_short_label(owner_id=owner_id, cut=cut)
    return {"organism_uuid": organism_uuid, "full_name": full, "short_label": short}


def member_organisation_name(*, credential, organism_uuid):
    """Read just the admitted label for an organisation chip."""
    with transaction.atomic():
        _, owner_id, cut, _ = _admitted_scope(credential, organism_uuid)
        return _organisation_name(organism_uuid, owner_id, cut)


def own_organisations(*, identity, organisms):
    """The names of this person's own organisations, for the chips: three questions, however many there are.

    It takes no lock, so a page that already holds an organisation's lock can call it (direction 258, addendum 1).
    It tells a person only what is theirs: each row is their own membership, judged by the same state as
    _admitted_scope judges it. "active" is what Education asks for: the membership and the organisation both
    active. The page behind a chip admits its reader for itself.
    """
    with transaction.atomic():
        cut = database_now()
        rows = discussion._rows("""
            SELECT m.living_organism_id AS owner_id, lo.organism_id AS organism_uuid,
                   public.disc_member_state(m.living_organism_id, m.identity_id, %(cut)s) AS state,
                   m.state='ACTIVE' AND public.s015_fold_effective_state(
                       'core_livingorganism', m.living_organism_id, %(cut)s, %(cut)s)='ACTIVE' AS open
              FROM public.core_organismmembership m
              JOIN public.core_livingorganism lo ON lo.id=m.living_organism_id
             WHERE m.identity_id=%(person)s AND lo.organism_id=ANY(%(organisms)s::uuid[])
             ORDER BY m.living_organism_id
        """, {"cut": cut, "person": identity.pk, "organisms": list(organisms)})
        rows = [row for row in rows if row["state"] in ("ACTIVE", "SUSPENDED", "RESTRICTED", "PROBATIONARY")]
        labels = _record_names.organisation_labels(owner_ids=[row["owner_id"] for row in rows], cut=cut)
    return [{"owner_id": row["owner_id"], "organism_uuid": row["organism_uuid"],
             "full_name": labels[row["owner_id"]][0], "short_label": labels[row["owner_id"]][1],
             "active": row["state"] == "ACTIVE" and row["open"]} for row in rows]


def _linked_office(offices, owner_id, cut, pin):
    """Select only from released destinations, retaining a directly admitted historical pin."""
    by_definition = {row["office_definition_uuid"]: row for row in offices}
    if pin in by_definition:
        return by_definition[pin]
    if not offices:
        return None
    code = OrganismRoleDefinition.objects.filter(living_organism_id=owner_id, role_uuid=pin,
                                                kind="BOARD_OFFICE", scope="LIVING_ORGANISM").values_list("code", flat=True).first()
    if code is None:
        return None
    head = office_family_head(owner_id=owner_id, code=code, requested=pin, at=cut)
    return by_definition.get(head["role_uuid"]) if head else None


def _open_topic_ids(credential, organism_uuid, circle_uuid, *, governance_only):
    # BY and AG1 use exactly the discussion list's category audience and title test.
    scope = {"credential": credential, "organism_uuid": organism_uuid, "circle_uuid": circle_uuid}
    topics = discussion_posts.board_topics(**scope, governance_only=governance_only)["topics"]
    return [row["thread_uuid"] for rows in topics.values() for row in rows if row["title"] is not None]


def _circle_people(organism_uuid, circle_id, cut):
    """Give back the names of the people with a place in this Circle at ``cut``, in two sorted lists:
    "coordinators" and "members". A person is in one of them only. "Former member" for a removed person, and
    "Member" where there is no name."""
    # AZ: only after the selected destination and reader have been admitted together.
    # A live place and an office are separate facts. Never resolve through a severed link.
    rows = discussion._rows(f"""
        WITH places AS ({LIVE_PLACES}),
        here AS (
            SELECT DISTINCT membership_id, membership_uuid, identity_id
              FROM places WHERE circle_id=%(circle)s
        )
        SELECT {membership_label_sql('p.identity_id', 'p.membership_id')} AS name, h.member IS NOT NULL AS coordinator
          FROM here p
          LEFT JOIN public.circle_holders(%(circle)s, %(at)s, %(known)s) h
            ON h.member=p.membership_uuid AND h.person=p.identity_id
         ORDER BY p.membership_id
    """, {"lo": organism_uuid, "circle": circle_id, "at": cut, "known": cut})
    groups = {"coordinators": [], "members": []}
    for row in rows:
        group = "coordinators" if row["coordinator"] else "members"
        groups[group].append((row["name"] or "").strip() or "Member")
    for names in groups.values():
        names.sort(key=str.casefold)
    return groups


def _visible_births(owner_id, reader_id, cut, state):
    """The Circles that this admitted reader may see, by their birth, and for somebody on probation what they reach there.
    The one answer for the tab "Circles", a Circle's page and the names on the list of people (direction 283)."""
    births = CircleStateEvent.objects.filter(
        circle__parent_organism_id=owner_id, sequence=1, received_at__lte=cut,
        effective_at__lte=cut, recorded_at__lte=cut,
    ).select_related("circle").only(
        "action", "evidence_reference", "circle", "circle__circle_uuid", "circle__kind", "circle__parent_organism_id",
    ).order_by("circle__circle_uuid")
    if state != "PROBATIONARY":
        return births, {}
    reachable = _probation_destinations(owner_id, reader_id, cut)
    return births.filter(circle_id__in=reachable.keys()), reachable


def visible_circles(owner_id, reader_id, cut, state):
    """The keys of the Circles whose name this admitted reader may read."""
    return {birth.circle_id for birth in _visible_births(owner_id, reader_id, cut, state)[0]}


def member_navigation(*, credential, organism_uuid, circle_uuid=None, include_discussion=False, office_pin=None,
                      include_offices=True, include_settings_link=False, include_applications=False,
                      include_people=False, include_activity=False):
    """Read member destinations and the optional selected Circle's introduction at one cut.

    include_offices=False skips the Board's office list for a page that shows none (box 9 Advisor, part 2,
    finding 1); a pinned office still reads it, so the pin is validated as before. The home
    requests settings-link visibility from this admission cut without reading CARE.
    """
    with transaction.atomic():
        actor, owner_id, cut, state = _admitted_scope(credential, organism_uuid)
        births, reachable = _visible_births(owner_id, actor.pk, cut, state)

        if circle_uuid is not None and not any(b.circle.circle_uuid == circle_uuid for b in births):
            raise NavigationUnavailable()

        circles = []
        selected = None
        selected_id = None
        for birth in births:
            circle = birth.circle
            full, short = _record_names.full_name_and_short_label(owner_id=owner_id, cut=cut, circle=circle)
            destination = {"circle_uuid": circle.circle_uuid, "kind": circle.kind,
                           "full_name": full, "short_label": short}
            circles.append(destination)
            if circle.circle_uuid == circle_uuid:
                selected_id = birth.circle_id
                selected = {**destination, "description": _circle_description(birth, full, cut)}
                if circle.kind in ("FINANCE", "OPERATIONS"):
                    selected["page_heading"] = _record_names.circle_heading(
                        owner_id=owner_id, cut=cut, circle=circle, full_name=full,
                    )

        if not include_offices and office_pin is None:
            offices = []
        elif state == "PROBATIONARY":
            pins = {pin for birth in births for pin in reachable[birth.circle_id]}
            offices = [{"office_definition_uuid": pin, "label": "Office record"} for pin in sorted(pins)]
        elif any(circle["kind"] == "GOVERNANCE" for circle in circles):
            offices = _board_offices(owner_id, cut)
        else:
            offices = []

        page = {"evaluated_at": cut,
                "organisation": _organisation_name(organism_uuid, owner_id, cut),
                "circles": circles, "board_offices": offices}
        if include_settings_link:
            page["show_settings"] = state != "PROBATIONARY"
            page["show_circle_birth"] = may_create_circle(actor, owner_id, cut, state)
        if office_pin is not None:
            page["linked_office"] = _linked_office(offices, owner_id, cut, office_pin)
        if selected is not None:
            page["selected_circle"] = selected
            if include_people and state == "ACTIVE":
                try:
                    with transaction.atomic():
                        page["people"] = _circle_people(organism_uuid, selected_id, cut)
                except (DatabaseError, InterfaceError):
                    page["people"] = {"unavailable": True}
            open_topics = None
            if include_activity and state in ("ACTIVE", "SUSPENDED", "RESTRICTED"):
                try:
                    with transaction.atomic():
                        try:
                            open_topics = _open_topic_ids(
                                credential, organism_uuid, circle_uuid, governance_only=selected["kind"] == "GOVERNANCE",
                            )
                        except discussion.DiscussionUnavailable:
                            # No readable discussion is normal for a Circle without a board or a place.
                            open_topics = []
                        page["activity"] = _circle_activity.read(owner_id, selected_id, cut, open_topics)
                except (DatabaseError, InterfaceError):
                    page["activity"] = {"unavailable": True}
            if include_applications and selected["kind"] == "GENERIC" and state == "ACTIVE":
                from src.intevia.services import circle_applications

                page["applications"] = circle_applications._panel(actor, owner_id, cut, circle_uuid)
            elif include_applications and selected["kind"] == "GENERIC" and state in ("SUSPENDED", "RESTRICTED"):
                page["applications"] = {"blocked": True}
            # A Board's discussion is read by every member; any other Circle's by its own members alone.
            if include_discussion:
                try:
                    destinations = discussion_posts.visible_boards(credential=credential, circle_uuid=circle_uuid)
                except discussion.DiscussionUnavailable:
                    destinations = ()
                page["discussion_available"] = any(
                    row["organism_uuid"] == organism_uuid and row["circle_uuid"] == circle_uuid
                    for row in destinations
                )
                if page["discussion_available"]:
                    try:
                        if open_topics is None:
                            open_topics = _open_topic_ids(credential, organism_uuid, circle_uuid,
                                                          governance_only=selected["kind"] == "GOVERNANCE")
                        page["discussion_topic_count"] = len(open_topics)
                    except discussion.DiscussionUnavailable:
                        # The discussion closed to this reader between the two reads: no row and no count.
                        page["discussion_available"] = False
        return page

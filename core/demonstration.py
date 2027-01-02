"""One signed-in founder. Never bind a session to a represented trustee."""
from uuid import uuid4

from django.core.exceptions import PermissionDenied
from django.db import connection, transaction

from core import models
from core.identity import canonical_username_v1

SUFFIX = " [DEMO]"
NAMES = ("Fern", "Reed", "Lark", "Ash", "Pine", "Elm", "Birch", "Oak")


def labelled(name):
    name = name.strip()
    if not name or len(name) > 83 or "[demo]" in name.casefold():
        raise ValueError("Use up to 83 characters and leave out [DEMO].")
    return name + SUFFIX


def made_up(person):
    with connection.cursor() as cur:
        cur.execute("SELECT EXISTS(SELECT FROM demo_subject WHERE person=%s)", [person])
        return cur.fetchone()[0]


def room(org):
    with connection.cursor() as cur:
        cur.execute("SELECT founder,closed FROM demo_room WHERE org=%s", [org])
        return cur.fetchone()


def subjects(org):
    with connection.cursor() as cur:
        cur.execute("SELECT person FROM demo_subject WHERE org=%s ORDER BY slot", [org])
        ids = [row[0] for row in cur.fetchall()]
    rows = models.Identity.objects.select_related("credential").in_bulk(ids)
    return [rows[key] for key in ids]


@transaction.atomic
def create_people(owner, founder, number):
    if not 1 <= number <= len(NAMES):
        raise ValueError("Up to nine trustees including you.")
    with connection.cursor() as cur:
        cur.execute("SELECT founder FROM demo_room WHERE org=%s AND closed IS NULL FOR UPDATE", [owner.pk])
        if cur.fetchone() != (founder.pk,):
            raise PermissionDenied
        people = subjects(owner.pk)
        for index in range(len(people), number):
            username = "demo_" + uuid4().hex
            canonical = canonical_username_v1(username)
            cur.execute("""INSERT INTO auth_user(password,is_superuser,username,first_name,last_name,email,
                         is_staff,is_active,date_joined) VALUES ('!',false,%s,'','','',false,true,
                         intevia_clock_transaction()) RETURNING id""", [username])
            account = cur.fetchone()[0]
            cur.execute("SELECT set_config('intevia.demo_slot',%s,true)", [f"{owner.pk}:{index+1}"])
            cur.execute("""INSERT INTO core_identity(display_name,created_at,credential_id,identity_id,
                        canonical_username,access_state,access_epoch,updated_at)
                        VALUES (%s,intevia_clock_transaction(),%s,%s,%s,'active',0,intevia_clock_transaction())
                        RETURNING id""", [NAMES[index], account, uuid4(), canonical])
            person = cur.fetchone()[0]
            cur.execute("""INSERT INTO core_identityresolution(identity_id,display_name,canonical_username,
                        credential_link) VALUES (%s,%s,%s,%s)""", [person, NAMES[index], canonical, account])
    return subjects(owner.pk)


def attribute(founder, person, org, board, thread, key, operation):
    """Inside the same transaction as the native command. The server supplies the signed-in identity."""
    with connection.cursor() as cur:
        cur.execute("""INSERT INTO demo_press(k,org,principal,person,board,thread,op)
                       VALUES(%s,%s,%s,%s,%s,%s,%s)""",
                    [key, org, founder.pk, person.pk, board, thread, operation])


def open_for(founder):
    with connection.cursor() as cur:
        cur.execute("""SELECT l.organism_id FROM demo_room d JOIN core_livingorganism l ON l.id=d.org
                       WHERE d.founder=%s AND d.closed IS NULL""", [founder.pk])
        row = cur.fetchone()
        return row[0] if row else None


def capacity(minimum, maximum):
    return min(maximum, max(4, minimum))


def panel(owner, founder):
    if room(owner.pk) != (founder.pk, None):
        return None
    from core.founding.answers import kept
    answers = kept(owner)
    if not answers or not answers.smallest_board or not models.LOBirthingSnapshot.objects.filter(
            living_organism=owner).exists():
        return None
    count = capacity(answers.smallest_board, answers.board_seats)
    seated = models.CircleParticipation.objects.filter(
        circle__parent_organism=owner, circle__kind="GOVERNANCE").count()
    names = ", ".join(NAMES[:count-2]) + " and " + NAMES[count-2] if count <= 9 else ""
    return dict(total=count, over=count > 9, names=names, ready=seated >= count,
                circle=models.Circle.objects.get(parent_organism=owner,kind="GOVERNANCE").circle_uuid,
                org=owner.organism_id)


@transaction.atomic
def admit(owner, founder, person):
    """A demonstration-only JOIN anchored to the founder and the exact represented identity."""
    import hashlib
    from src.intevia.services.clock import database_now
    from src.intevia.services.organism_formation_service import _empty_anchor_fingerprint, OrganismFormationService
    from src.intevia.services.organism_membership_service import _insert_membership_transition_row

    with connection.cursor() as cur:
        cur.execute("""SELECT s.person FROM demo_subject s JOIN demo_room d USING(org)
                       WHERE s.org=%s AND d.founder=%s AND d.closed IS NULL AND s.person=%s FOR UPDATE OF d""",
                    [owner.pk, founder.pk, person.pk])
        if not cur.fetchone():
            raise PermissionDenied
        existing = models.OrganismMembership.objects.filter(living_organism=owner, identity=person).first()
        if existing:
            return existing
        at = database_now()
        key, event = uuid4(), uuid4()
        reference = f"demonstration:{person.identity_id}"
        digest = hashlib.sha256(f"{reference}:{owner.organism_id}:{founder.identity_id}".encode()).hexdigest()
        membership = models.OrganismMembership.objects.create(
            membership_uuid=key, identity=person, living_organism=owner, state="ACTIVE",
            current_state_effective_at=at, state_known_at=at,
            state_source_event_set_fingerprint=_empty_anchor_fingerprint(
                database_alias="default", anchor_token="core_organismmembership", anchor_uuid=key))
        _insert_membership_transition_row(
            database_alias="default", event_uuid=event, membership_id=membership.pk, sequence=1,
            predecessor_id=None, predecessor_sequence=None, action="JOIN", prior_state=None,
            resulting_state="ACTIVE", reason_class="DEMONSTRATION", actor_id=founder.pk,
            actor_state="PARTY", actor_capacity="STANDING", enterer_identity_id=founder.pk,
            entry_mode="TRANSPORT", composing_rule_state="NA_TRANSPORT", composing_rule_reference=None,
            composer_state="NA_TRANSPORT", composer_identity_id=None, effective_until=None,
            effective_until_state="NONE", l1_commitment=None, l2_commitment=None,
            actor_access_epoch=founder.access_epoch, authority_basis_id=owner.founding_authority_basis_id,
            authority_decision_reference="s015d1:"+digest, evidence_reference=reference,
            request_reference=reference, idempotency_key=reference, payload_fingerprint=digest,
            lineage_reference=OrganismFormationService._lineage_reference("demonstration",event,digest),
            temporal_basis_kind=None, temporal_basis_reference=None, occurred_at=at,effective_at=at,received_at=at)
        cur.execute("SELECT s015_refresh_governed_cache('core_organismmembership',%s,%s,NULL)", [membership.pk,at])
        return membership


def seat_all(owner, founder):
    from core.board_seats import _service, boards
    from src.intevia.services.clock import database_now
    state = panel(owner, founder)
    if not state or state["over"]:
        raise PermissionDenied
    circle = models.Circle.objects.get(parent_organism=owner, kind="GOVERNANCE")
    first = models.CircleParticipation.objects.get(circle=circle,membership__identity=founder,seat_id="trustee-0")
    service = _service()
    for n, person in enumerate(create_people(owner, founder, state["total"]-1),1):
        membership = admit(owner, founder, person)
        if models.CircleParticipation.objects.filter(circle=circle, membership=membership).exists():
            continue
        seat = f"trustee-{n}"
        def fields(step, who):
            key = f"demo:{person.identity_id}:{step}"
            return dict(credential=who.credential, living_organism_uuid=owner.organism_id,
                        request_reference=key, idempotency_key=key, effective_at=database_now())
        asked = models.CircleJoinRequest.objects.filter(circle=circle,membership=membership,seat_id=seat).first()
        if not asked:
            asked = service.request_governance_seat(boards.RequestGovernanceSeatCommand(
                **fields("request",person),circle_uuid=circle.circle_uuid,seat_rule_uuid=first.seat_rule_uuid,
                seat_id=seat))
        service.decide_governance_seat(boards.DecideGovernanceSeatCommand(
            **fields("decide",founder), request_uuid=asked.request_uuid, outcome="ACCEPT"))


def made_up_ids():
    from django.db.models.expressions import RawSQL
    return RawSQL("SELECT person FROM demo_subject", ())


def private_ids(closed=False):
    from django.db.models.expressions import RawSQL
    where = " WHERE closed IS NOT NULL" if closed else ""
    return RawSQL("SELECT org FROM demo_room"+where, ())


def for_request(request, kwargs):
    """Private route admission even on a saved URL, including before birth."""
    from django.http import Http404
    from uuid import UUID
    org = kwargs.get("org") or kwargs.get("organism_uuid")
    document = kwargs.get("document_key")
    if not isinstance(org, UUID) and not isinstance(document, UUID):
        return
    with connection.cursor() as cur:
        cur.execute("""SELECT d.founder,d.closed,l.organism_id,v.name FROM demo_room d
          JOIN core_livingorganism l ON l.id=d.org
          JOIN core_lofoundingcontentversion v ON v.living_organism_id=d.org AND v.version=1
          WHERE l.organism_id=%s OR EXISTS(SELECT FROM core_librarydocument doc
           WHERE doc.document_key=%s AND doc.organisation_id=d.org)""",
          [org if isinstance(org,UUID) else None,document if isinstance(document,UUID) else None])
        rows=cur.fetchall()
    if not rows:
        return
    person=getattr(request,"intevia_identity",None)
    founder,closed,key,name=rows[0]
    if len(rows)!=1 or not person or person.pk!=founder or closed or (org and org!=key):
        raise Http404
    route = request.resolver_match.url_name
    if route in {"guest_manage", "organisation_leave", "application_settings", "application_link", "application_link_replace",
                 "library_public_request", "library_public_switch", "organisation_support_looks",
                 "application_queue", "organisation_setting_up",
                 "board_meeting_call", "board_meetings", "board_meeting_rules",
                 "board_meeting", "board_meeting_agenda",
                 "board_meeting_cancel", "board_meeting_status", "meeting_seals", "seal_in_meeting"}:
        raise Http404
    request.demonstration_name=name
    request.demonstration_key=key

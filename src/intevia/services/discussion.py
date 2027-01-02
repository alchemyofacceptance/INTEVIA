"""DISC1 P1 board/category commands and pure audience-filtered reads.

D2 is interim until C1-65; historical acts keep their recorded authority.
Caller-owned outer COMMIT errors must be translated by that caller with
translate_refusal(): a returned service cannot catch a later transaction exit.
"""
import json
from uuid import NAMESPACE_URL, UUID, uuid5

from django.db import IntegrityError, connections, transaction

from src.intevia.services import timed_events_handoff as handoff
from src.intevia.services.law_records import _records
from src.intevia.services.organism_command_support import (
    _lock_actor,
    _lock_registered_organism,
)
from src.intevia.services.organism_entitlement_service import (
    DISCUSSION_CATEGORY_CAPABILITY,
    entitlement_effective,
)

UNAVAILABLE = "This discussion is unavailable to you."
MESSAGES = {
    "C500_RECOVERY": "This organisation is restoring its Coordinator. Your change was not recorded.",
    "C500_ENDED": "This organisation has closed. Your change was not recorded.",
    "CQ_WINDOW_LOCKED": "The Clarity window has ended. Its Coordinator can extend it. To change the wording otherwise, start a new Suggestion.",
    "CQ_EDIT_DUE": "The time for responding to Clarity has ended. A check is due. To change the wording, start a new Suggestion.",
    "CQ_CLOSED_LOCKED": "This Suggestion closed without a vote. To change its wording, start a new Suggestion.",
    "CQ_RESPONSE_DUE": "The time for the Coordinator to respond in Clarity has ended. Open the Topic to see where the vote stands.",
    "CQ_VOTE_LOCKED": "This wording is locked because voting has opened. Start a new Suggestion to change it.",
    "REVIEW_VOTE_WORDS": "INTEVIA wrote these words from the Board's review of its constitution, and the Board votes on exactly these words. They cannot be edited. To ask the Board something different, reopen an article in the review and send it again.",
    "LAW_VOTE_WORDS": "This vote puts the attached Bylaw or Policy in force, whatever its words say. So its words cannot be edited. To ask the Board something different, start a new Suggestion.",
    "VOTE_WORDS": "This vote is decided by its own record, whatever its words say. So its words cannot be edited.",
    "BOARD_SEAT_WORDS": "INTEVIA wrote these words from the seat, the person and the dates, so that the vote changes exactly that seat. They cannot be edited. To ask the Board something different, start a new vote from the Board's page.",
    "CQ_LOCKED": "This wording is locked because clarity was reached on it. Start a new Suggestion to change it.",
    "DISC_POST_INPUT": "Supply a title of 1 to 90 characters, a topic, question or suggestion type, and Markdown text.",
    "DISC_OFFICE_SELECTION": "Choose a current Board office in this organisation.",
    "DISC_POST_AUTHORITY": "You do not have permission to perform this act on this discussion. Suspended and restricted members cannot change discussions.",
    "DISC_CATEGORY_RETIRED": "This category is retired. Its history remains readable, but it accepts no new topics or replies.",
    "DISC_CLOSED": "This topic is closed. Its history remains readable, but it accepts no new replies.",
    "DISC_HIDDEN": "Restore this hidden post or topic before replying or editing it.",
    "DISC_POST_PREDECESSOR": "Choose the current post version before editing it.",
    "DISC_QUOTE": "Choose a readable earlier post version in this thread to quote.",
    "DISC_MODERATED": "A Coordinator has hidden this post. Only this board's effective Coordinator may restore it.",
    "DISC_UNAVAILABLE": UNAVAILABLE,
    "DISC_AUTHORITY": "This act requires the selected board's effective Coordinator. Suspended and restricted members cannot change discussions.",
    "DISC_CATEGORY_LIMIT": "This board already has nine or more custom categories. Subscriber access is needed to add another. Every existing category remains available for reading and posting after a subscription ends.",
    "DISC_PREDECESSOR": "Choose the current category version; a retired category cannot be changed and a new category needs a new identity.",
    "DISC_FUNCTIONAL": "INTEVIA's functional categories cannot be changed or retired through this route.",
    "DISC_WELCOME_OPEN": "Welcome is already open on this board.",
    "DISC_PROBATION": "The LO must permit probationary discussion before its Coordinator or a Circle Coordinator opens a probationary category.",
    "DISC_REQUEST_CONFLICT": "This request identity already records a different discussion act.",
    "DISC_INPUT": "Supply exact UUID references, true or false for probation access, and valid category fields: a name of 1 to 45 characters, text description, integer order and supported access level.",
    "DISC_RECORD": "The discussion record does not match its attributed act. No changes were committed.",
    "DISC_COMPLETE": "The discussion act could not complete with its authority and complete lineage. No changes were committed.",
}
CAPABILITY = DISCUSSION_CATEGORY_CAPABILITY


class DiscussionRefused(ValueError):
    def __init__(self, message=None, *, code="DISC_UNAVAILABLE"):
        self.code = code
        super().__init__(MESSAGES.get(code, UNAVAILABLE) if message is None else message)


class DiscussionUnavailable(PermissionError):
    def __init__(self, message=None):
        super().__init__(UNAVAILABLE)


def translate_refusal(error):
    code = getattr(getattr(error.__cause__, "diag", None), "message_primary", None)
    if code in MESSAGES:
        raise DiscussionRefused(code=code) from error
    raise error


def _rows(sql, params=()):
    with connections["default"].cursor() as cursor:
        cursor.execute(sql, params)
        return _records(cursor) if cursor.description else []


class Each(str):
    # Stands where one value stood in a statement's values: the name of the key that takes its place.
    pass


def _rows_each(sql, params, keys):
    # One statement asked once for many keys, with its words unchanged. ``keys`` gives each key's type and values;
    # every row comes back with its keys as ``each_<name>``. A key for which the statement finds nothing has no row.
    parts = sql.split("%s")
    if len(parts) - 1 != len(params):
        raise ValueError("The statement and its values do not match.")
    said, values = [parts[0]], []
    for value, rest in zip(params, parts[1:]):
        if isinstance(value, Each):
            said.append("k." + value)
        else:
            said.append("%s")
            values.append(value)
        said.append(rest)
    names = list(keys)
    held = ", ".join(f"%s::{kind}[]" for kind, _ in keys.values())
    shown = ", ".join(f"k.{name} AS each_{name}" for name in names)
    return _rows(f"SELECT {shown}, x.* FROM unnest({held}) AS k({', '.join(names)}) CROSS JOIN LATERAL ({''.join(said)}) x",
                 [[item if isinstance(item, bool) else str(item) for item in items] for _, items in keys.values()] + values)


def _uuid(value):
    if type(value) is not UUID:
        raise DiscussionRefused(code="DISC_INPUT")
    return str(value)


def _read_uuid(value):
    if type(value) is not UUID:
        raise ValueError("Choose an exact UUID for the discussion reference.")
    return str(value)


def _board_id(organism, circle):
    return uuid5(NAMESPACE_URL, "intevia:discussion:board:" + str(organism) + ":" + str(circle))


def _actor(credential):
    # The shared identity gate's details do not become an existence oracle.
    try:
        return _lock_actor(database_alias="default", credential=credential, unavailable=DiscussionUnavailable)
    except DiscussionUnavailable:
        raise DiscussionUnavailable() from None


def _execute(actor, *, organism_uuid, circle_uuid, operation, request_uuid, **fields):
    board = _board_id(organism_uuid, circle_uuid)
    payload = {"organism": _uuid(organism_uuid), "circle": _uuid(circle_uuid) if circle_uuid is not None else None,
               "board": str(board), "operation": operation, "request": _uuid(request_uuid), **fields}
    stamp = _rows("SELECT public.intevia_clock_statement() AS stamp")[0]["stamp"]
    result = _rows("SELECT public.disc_execute(%s::jsonb,%s,%s,%s) AS result",
                   [json.dumps(payload), actor.pk, actor.access_epoch, stamp])[0]["result"]
    return {key: UUID(value) if key in {"board", "act"} else value for key, value in result.items()}


def _command(credential, **args):
    try:
        with transaction.atomic():
            actor = _actor(credential)
            return _execute(actor, **args)
    except IntegrityError as exc:
        translate_refusal(exc)


def _ensure_board(actor, *, organism_uuid, circle_uuid, request_uuid):
    result = _execute(actor, organism_uuid=organism_uuid, circle_uuid=circle_uuid,
                      operation="PROVISION", request_uuid=request_uuid)
    # Circle Welcome is never a provisioning side effect (HG P2c R1).
    if circle_uuid is None:
        facts = _rows("""SELECT public.disc_probation_open(b.organism_id,public.intevia_clock_statement()) AS allowed,
            public.disc_office(b.organism_id,NULL,%s,public.intevia_clock_statement()) IS NOT NULL AS coordinator,
            EXISTS(SELECT FROM public.core_disccategory c WHERE c.board_uuid=b.board_uuid
                AND c.functional_code='WELCOME') AS welcomed
            FROM public.core_discboard b WHERE b.board_uuid=%s""", [actor.pk, result["board"]])[0]
        if facts["allowed"] and facts["coordinator"] and not facts["welcomed"]:
            _execute(actor, organism_uuid=organism_uuid, circle_uuid=None,
                     operation="WELCOME", request_uuid=uuid5(request_uuid, "welcome"))
    return result


def ensure_board(*, credential, organism_uuid, circle_uuid=None, request_uuid):
    """Provision universal defaults; only an LO board can also provision Welcome."""
    try:
        with transaction.atomic():
            return _ensure_board(_actor(credential), organism_uuid=organism_uuid,
                                 circle_uuid=circle_uuid, request_uuid=request_uuid)
    except IntegrityError as exc:
        translate_refusal(exc)


def open_circle_welcome(*, credential, organism_uuid, circle_uuid, request_uuid):
    """Deliberate local OFFICE act, requiring LO probation permission (D7)."""
    _uuid(circle_uuid)
    _uuid(request_uuid)
    try:
        with transaction.atomic():
            actor = _actor(credential)
            _ensure_board(actor, organism_uuid=organism_uuid, circle_uuid=circle_uuid,
                          request_uuid=uuid5(request_uuid, "board"))
            return _execute(actor, organism_uuid=organism_uuid, circle_uuid=circle_uuid,
                            operation="WELCOME", request_uuid=request_uuid)
    except IntegrityError as exc:
        translate_refusal(exc)


def set_probation_access(*, credential, organism_uuid, enabled, request_uuid):
    """LO forum permission, not admission or an SE grant; one actor acquisition."""
    _uuid(request_uuid)
    if type(enabled) is not bool:
        raise DiscussionRefused(code="DISC_INPUT")
    try:
        with transaction.atomic():
            actor = _actor(credential)
            _ensure_board(actor, organism_uuid=organism_uuid, circle_uuid=None,
                          request_uuid=uuid5(request_uuid, "board"))
            result = _execute(actor, organism_uuid=organism_uuid, circle_uuid=None,
                              operation="PROBATION_ACCESS", request_uuid=request_uuid, enabled=enabled)
            if enabled:
                _ensure_board(actor, organism_uuid=organism_uuid, circle_uuid=None,
                              request_uuid=uuid5(request_uuid, "welcome-board"))
            return result
    except IntegrityError as exc:
        translate_refusal(exc)


def _category_fields(name, description, order, access):
    if (type(name) is not str or not name.strip() or not 1 <= len(name) <= 45
            or type(description) is not str or type(order) is not int
            or not -(2**31) <= order < 2**31 or type(access) is not str or access not in {"COORDINATORS", "MEMBERS", "PROBATIONARY"}):
        raise DiscussionRefused(code="DISC_INPUT")
    return {"name": name, "description": description, "order": order, "access": access}


def create_category(*, credential, organism_uuid, category_uuid, request_uuid, name,
                    description="", order=0, access="MEMBERS", circle_uuid=None):
    return _command(credential, organism_uuid=organism_uuid, circle_uuid=circle_uuid,
                    operation="CREATE_CATEGORY", request_uuid=request_uuid, category=_uuid(category_uuid),
                    **_category_fields(name, description, order, access))


def revise_category(*, credential, organism_uuid, category_uuid, predecessor, request_uuid,
                    name, description, order, access, circle_uuid=None):
    return _command(credential, organism_uuid=organism_uuid, circle_uuid=circle_uuid,
                    operation="REVISE_CATEGORY", request_uuid=request_uuid, category=_uuid(category_uuid),
                    predecessor=_uuid(predecessor), **_category_fields(name, description, order, access))


def retire_category(*, credential, organism_uuid, category_uuid, predecessor, request_uuid, circle_uuid=None):
    return _command(credential, organism_uuid=organism_uuid, circle_uuid=circle_uuid,
                    operation="RETIRE_CATEGORY", request_uuid=request_uuid, category=_uuid(category_uuid),
                    predecessor=_uuid(predecessor))


_NO_CATEGORY = object()


def _read_owner(organism_uuid, circle_uuid):
    """After authentication, validate owner inputs before any object lookup."""
    _read_uuid(organism_uuid)
    if circle_uuid is not None:
        _read_uuid(circle_uuid)


# Shared with the office lookup. Filter each real board by the authenticated
# person's present standing before using its office or its category permissions.
_READABLE_BOARDS = """
    SELECT b.*, circle.circle_uuid, circle.kind AS circle_kind, clock.cut AS audience_at
    FROM public.core_discboard b
    JOIN public.core_livingorganism lo ON lo.id=b.organism_id
    LEFT JOIN public.core_circle circle ON circle.id=b.circle_id
    CROSS JOIN (SELECT public.intevia_clock_statement() AS cut) clock
    WHERE lo.organism_id=%(owner)s
      AND (public.disc_read_audience(b.organism_id,b.circle_id,%(reader)s,'MEMBERS',clock.cut)
        OR public.disc_read_audience(b.organism_id,b.circle_id,%(reader)s,'PROBATIONARY',clock.cut))
"""

# For one named place, only its own board is judged. The outer test of circle_uuid still decides.
_READABLE_BOARD = f"""{_READABLE_BOARDS}
      AND b.circle_id IS NOT DISTINCT FROM (SELECT one.id FROM public.core_circle one WHERE one.circle_uuid=%(circle)s::uuid)"""


def _standing_sql(cut):
    """What this reader is in board ``b`` at one moment. The office is a long question, so each reading asks it once."""
    return f"""public.disc_member_state(b.organism_id,%(reader)s,{cut}) AS member_state,
        NOT public.disc_board_place_ok(b.organism_id,b.circle_id,%(reader)s,{cut}) AS reads_without_board_place,
        public.disc_office(b.organism_id,b.circle_id,%(reader)s,{cut}) AS office"""


def _audience(actor, organism_uuid, circle_uuid, category_uuid=_NO_CATEGORY, standing=True):
    # Omitted category is valid for a board read; explicit None is not a UUID.
    # ``standing`` False only admits: the caller asks for the person's state, place and office itself.
    _read_owner(organism_uuid, circle_uuid)
    if category_uuid is not _NO_CATEGORY:
        _read_uuid(category_uuid)
    query = f"""SELECT b.*{", " + _standing_sql("b.audience_at") if standing else ""}
        FROM ({_READABLE_BOARD}) b WHERE b.circle_uuid IS NOT DISTINCT FROM %(circle)s::uuid"""
    params = {"owner": organism_uuid, "reader": actor.pk, "circle": circle_uuid}
    # Before the lock, only whether this person may read the board at all. Everything returned is read after it.
    if not _rows(f"SELECT 1 AS found FROM ({_READABLE_BOARD}) b WHERE b.circle_uuid IS NOT DISTINCT FROM %(circle)s::uuid", params):
        raise DiscussionUnavailable()
    _lock_registered_organism("default", organism_uuid)
    rows = _rows(query, params)
    if not rows:
        raise DiscussionUnavailable()
    # TIMED EVENTS: this person's standing in this LO is established here. A hint only.
    handoff.mark(organism_uuid, actor)
    return rows[0]


def board_categories(*, credential, organism_uuid, circle_uuid=None, governance_only=False):
    """Pure read, including retired categories; provision through ensure_board first."""
    with transaction.atomic():
        actor = _actor(credential)
        return _listing(actor, _admitted_board(actor, organism_uuid, circle_uuid, governance_only), organism_uuid)


def _admitted_board(actor, organism_uuid, circle_uuid, governance_only):
    """Gives the board this reader may read, for listing its categories. It refuses a reader who may not read it,
    and any board that is not the Board's own when only that was asked for. The reader's state, place and office are
    not in it: _listing asks for them."""
    board = _audience(actor, organism_uuid, circle_uuid, standing=False)
    if governance_only and board["circle_kind"] != "GOVERNANCE":
        raise DiscussionUnavailable()
    return board


_HELD_COORDINATOR = "(s.office IS NOT NULL AND s.member_state IN ('ACTIVE','PROBATIONARY','RESTRICTED','SUSPENDED'))"
_CATEGORY_READ = f"""CASE WHEN c.access_level='COORDINATORS' THEN {_HELD_COORDINATOR}
          AND (c.functional_code IS DISTINCT FROM 'COORDINATION'
            OR EXISTS (SELECT FROM public.core_discthread t WHERE t.category_uuid=c.category_uuid)
            OR public.disc_two_coordinators(s.organism_id,s.circle_id,%(reader)s,s.audience_at))
          ELSE public.disc_read_audience(s.organism_id,s.circle_id,%(reader)s,c.access_level,s.audience_at) END"""


def _listing(actor, board, organism_uuid):
    """The categories of a board that _admitted_board has just admitted this reader to.

    The reader's state, place and office are asked once, at the one moment at which the categories are asked for, and
    hold for every category (finding 61). They are put into ``board`` with that moment, for what is read after this.
    """
    # A category for Coordinators opens to the office alone, for reading and for posting. The office is asked here by
    # the same rule, so the long question is not put again for each category.
    held = _HELD_COORDINATOR
    rows = _rows(f"""WITH standing AS MATERIALIZED (
          SELECT b.board_uuid,b.organism_id,b.circle_id,clock.cut AS audience_at, public.disc_probation_open(b.organism_id,clock.cut) AS probation_open, {_standing_sql("clock.cut")}
          FROM public.core_discboard b CROSS JOIN (SELECT public.intevia_clock_statement() AS cut) clock
          WHERE b.board_uuid=%(board)s)
        SELECT c.*, CASE WHEN c.functional_code='COORDINATION'
            THEN public.disc_two_coordinators(s.organism_id,s.circle_id,%(reader)s,s.audience_at) ELSE true END AS may_open,
          s.audience_at AS standing_audience_at, s.member_state AS standing_member_state,
          s.reads_without_board_place AS standing_reads_without_board_place, s.office AS standing_office, s.probation_open,
          CASE WHEN c.access_level='COORDINATORS' THEN {held}
          ELSE public.disc_audience(s.organism_id,s.circle_id,%(reader)s,c.access_level,s.audience_at) END AS posting_audience
        FROM standing s LEFT JOIN public.disc_categories c ON c.board_uuid=s.board_uuid
          AND {_CATEGORY_READ}
        ORDER BY c.sort_order,c.name,c.category_uuid""", {"reader": actor.pk, "board": board["board_uuid"]})
    for row in rows:
        for name in ("audience_at", "member_state", "reads_without_board_place", "office"):
            board[name] = row.pop(f"standing_{name}")
    rows = [row for row in rows if row["category_uuid"] is not None]  # A reader with no category still has a standing.
    coordinator = board["office"] is not None
    posting_state = board["member_state"] in ("ACTIVE", "PROBATIONARY")
    for row in rows:
        posting_audience = row.pop("posting_audience")
        allowed = (posting_state and posting_audience
                   and not board["reads_without_board_place"] and not row["retired"])
        if board["circle_id"] is None:
            row["can_moderate"] = allowed and coordinator
        row["can_reply"] = allowed
        row["can_start_topic"] = row.pop("may_open") and allowed and (row["functional_code"] != "ANNOUNCEMENTS" or coordinator)
    return {"board": board["board_uuid"], "categories": rows, "circle_kind": board["circle_kind"],
            "reads_without_board_place": board["reads_without_board_place"],
            "member_state": board["member_state"],
            "subscriber_categories": entitlement_effective(organism_uuid, CAPABILITY)}


def category_history(*, credential, organism_uuid, category_uuid, circle_uuid=None):
    with transaction.atomic():
        actor = _actor(credential)
        board = _audience(actor, organism_uuid, circle_uuid, category_uuid)
        rows = _rows("""SELECT v.*,a.actor_id,a.authority_source,a.received_at,a.effective_at,a.recorded_at,
            a.fingerprint,e.lineage_reference FROM public.disc_categories current
            JOIN public.core_discboard b ON b.board_uuid=current.board_uuid
            JOIN public.core_disccategoryversion v ON v.category_uuid=current.category_uuid
            JOIN public.core_discact a ON a.act_uuid=v.act_uuid
            JOIN public.core_livingorganismevent e ON e.event_uuid=a.act_uuid
            WHERE current.category_uuid=%s AND current.board_uuid=%s
              AND (current.functional_code IS DISTINCT FROM 'COORDINATION'
                OR EXISTS (SELECT FROM public.core_discthread WHERE category_uuid=current.category_uuid)
                OR public.disc_two_coordinators(b.organism_id,b.circle_id,%s,public.intevia_clock_statement()))
              AND public.disc_read_audience(b.organism_id,b.circle_id,%s,current.access_level,public.intevia_clock_statement())
            ORDER BY v.version_number""", [category_uuid, board["board_uuid"], actor.pk, actor.pk])
        if not rows:
            raise DiscussionUnavailable()
        return rows

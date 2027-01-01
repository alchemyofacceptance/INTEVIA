"""DISC1 post commands and pure reads. Typed Markdown is data, never rendered HTML.

An outer-transaction caller translates deferred commit errors with
 discussion.translate_refusal; no returned function can catch that later exit.
"""
import hashlib
import json
from datetime import timedelta
from uuid import UUID, uuid5

from django.db import IntegrityError, transaction

from src.intevia.services import cq_reads
from src.intevia.services import discussion as disc
from src.intevia.services.person_names import FORMER_MEMBER, seat_vote_title_sql, seat_vote_words_sql, shown_name_sql


PLAIN = "plain"


def _text_bytes(markdown):
    if type(markdown) is not str or "\x00" in markdown:
        raise disc.DiscussionRefused(code="DISC_POST_INPUT")
    return markdown.replace("\r\n", "\n").replace("\r", "\n").encode("utf-8")


def body_fingerprint(markdown):
    """The plain fingerprint: a text recorded before texts had keys, and CARE's fixed sentences."""
    return hashlib.sha256(_text_bytes(markdown)).hexdigest()


def keyed_body_fingerprint(key, markdown):
    """The fingerprint of a text locked with its own key: public.discp_body_fingerprint(bytea,text), byte for byte.

    The database makes the key and this fingerprint when it records a text. This twin lets a
    reader check a text against its record while the text and its key are still there.
    """
    if type(key) is not bytes or len(key) != 32:
        raise ValueError("A text's fingerprint key is 32 bytes")
    return hashlib.sha256(key + _text_bytes(markdown)).hexdigest()


def _command(*, credential, organism_uuid, category_uuid, thread_uuid, request_uuid,
             operation, circle_uuid=None, post_uuid=None, markdown=None, grammar=PLAIN, **fields):
    try:
        with transaction.atomic():
            actor = disc._actor(credential)
            payload = {"board": str(disc._board_id(organism_uuid, circle_uuid)),
                       "organism": disc._uuid(organism_uuid), "circle": disc._uuid(circle_uuid) if circle_uuid is not None else None,
                       "category": disc._uuid(category_uuid), "thread": disc._uuid(thread_uuid),
                       "post": disc._uuid(post_uuid) if operation in {"START", "REPLY", "EDIT", "HIDE", "RESTORE"} else None,
                       "request": disc._uuid(request_uuid), "operation": operation, **fields}
            if operation in {"START", "REPLY", "EDIT"}:
                # The database makes this text's key and writes its fingerprint into the payload.
                # The key never passes through here. Only the input is checked.
                _text_bytes(markdown)
                from src.intevia.services.text_display import SIMPLE_MARKDOWN_1
                if grammar not in (PLAIN, SIMPLE_MARKDOWN_1):
                    raise disc.DiscussionRefused(code="DISC_POST_INPUT")
                # An absent marker means plain, including every pre-existing act.
                if grammar == SIMPLE_MARKDOWN_1:
                    payload["body_grammar"] = grammar
            stamp = disc._rows("SELECT public.intevia_clock_statement() AS stamp")[0]["stamp"]
            result = disc._rows("SELECT public.discp_execute(%s::jsonb,%s,%s,%s,%s) AS result",
                               [json.dumps(payload), markdown, actor.pk, actor.access_epoch, stamp])[0]["result"]
            # Initiation may have finished after the early check. The native writer now holds the
            # organisation lock. Check the version being replaced and roll back the edit if it was fixed.
            if operation == "EDIT" and recorded_vote_words(thread_uuid, post_uuid, version=fields["predecessor"]):
                raise disc.DiscussionRefused(code="VOTE_WORDS")
            # Inspect the chosen version only after the native writer admits this command.
            # A CARE quotation refuses the whole transaction, including the human post.
            if fields.get("quote") and disc._rows("""
                SELECT 1 FROM public.core_discpostversion v
                JOIN public.core_discpostact a ON a.act_uuid=v.act_uuid
                WHERE v.version_uuid=%s AND a.authority_source->>'kind'='CARE_GUIDANCE'
            """, [fields["quote"]]):
                raise disc.DiscussionRefused(code="DISC_QUOTE")
            receipt = {key: UUID(value) if value is not None else None for key, value in result.items()}
            if operation == "EDIT" and _edited_during_clarity(receipt):
                receipt["clarity_notice"] = "The wording has changed. An eligible author stays clear. Other members can respond to the new wording."
            if operation == "HIDE" and circle_uuid is None and fields.get("as_coordinator") and fields.get("reason"):
                from core import home_notices
                event = disc._rows("SELECT id FROM public.core_livingorganismevent WHERE event_uuid=%s",
                                   [receipt["act"]])[0]["id"]
                home_notices.tell("post_hidden", event)
            return receipt
    except IntegrityError as exc:
        disc.translate_refusal(exc)


def _edited_during_clarity(receipt):
    # Bind the notice to the original edit, including on replay after closure.
    rows = disc._rows("""SELECT 1 FROM public.core_discpost p
      JOIN public.core_livingorganismevent edit ON edit.event_uuid=%s
      JOIN LATERAL (SELECT a.facts->>'phase' AS phase FROM public.core_cqact a
        JOIN public.core_livingorganismevent event ON event.event_uuid=a.act_uuid
        WHERE a.thread_uuid=p.thread_uuid AND a.facts ? 'phase' AND event.sequence<edit.sequence
        ORDER BY a.ordinal DESC LIMIT 1) prior ON prior.phase='CLARITY'
      WHERE p.post_uuid=%s AND p.post_number=1""", [receipt["act"], receipt["post"]])
    return bool(rows)


def start_topic(*, credential, organism_uuid, category_uuid, thread_uuid, post_uuid, request_uuid,
                title, markdown, topic_type="TOPIC", circle_uuid=None, office_definition_uuid=None, grammar=PLAIN):
    """Open a Topic, optionally pinning the selected Board office definition at START."""
    if type(title) is not str or not title.strip() or "\x00" in title or not 1 <= len(title) <= 90 or type(topic_type) is not str or topic_type not in {"TOPIC", "QUESTION", "SUGGESTION"}:
        raise disc.DiscussionRefused(code="DISC_POST_INPUT")
    selection = {}
    if office_definition_uuid is not None:
        selection["office_definition_uuid"] = disc._uuid(office_definition_uuid)
    return _command(credential=credential, organism_uuid=organism_uuid, category_uuid=category_uuid,
                    thread_uuid=thread_uuid, post_uuid=post_uuid, request_uuid=request_uuid, operation="START",
                    circle_uuid=circle_uuid, title=title, markdown=markdown, grammar=grammar, type=topic_type, quote=None, **selection)


def reply(*, credential, organism_uuid, category_uuid, thread_uuid, post_uuid, request_uuid,
          markdown, quote_version=None, circle_uuid=None, grammar=PLAIN):
    return _command(credential=credential, organism_uuid=organism_uuid, category_uuid=category_uuid,
                    thread_uuid=thread_uuid, post_uuid=post_uuid, request_uuid=request_uuid, operation="REPLY",
                    circle_uuid=circle_uuid, markdown=markdown, grammar=grammar, quote=disc._uuid(quote_version) if quote_version is not None else None)


_KEEP_QUOTE = object()


def edit_post(*, credential, organism_uuid, category_uuid, thread_uuid, post_uuid, predecessor,
              request_uuid, markdown, quote_version=_KEEP_QUOTE, circle_uuid=None, grammar=PLAIN):
    """Omit quote_version to retain it; pass None to remove it explicitly."""
    if recorded_vote_words(thread_uuid, post_uuid):
        raise disc.DiscussionRefused(code="VOTE_WORDS")
    if seat_vote_words(thread_uuid, post_uuid):
        raise disc.DiscussionRefused(code="BOARD_SEAT_WORDS")
    if review_vote_words(thread_uuid, post_uuid):
        raise disc.DiscussionRefused(code="REVIEW_VOTE_WORDS")
    if law_vote_words(thread_uuid, post_uuid):
        raise disc.DiscussionRefused(code="LAW_VOTE_WORDS")
    quote = {} if quote_version is _KEEP_QUOTE else {"quote": disc._uuid(quote_version) if quote_version is not None else None}
    return _command(credential=credential, organism_uuid=organism_uuid, category_uuid=category_uuid,
                    thread_uuid=thread_uuid, post_uuid=post_uuid, request_uuid=request_uuid, operation="EDIT",
                    circle_uuid=circle_uuid, markdown=markdown, grammar=grammar, predecessor=disc._uuid(predecessor),
                    **quote)


def recorded_vote_words(thread_uuid, post_uuid, *, version=None):
    """Whether this is an election's opening post, or an opening post that is a vote's own record. Nobody edits those."""
    from core import vote_words

    thread, post = disc._uuid(thread_uuid), disc._uuid(post_uuid)
    if not disc._rows("""SELECT 1 AS found FROM public.core_discpost
            WHERE thread_uuid=%s AND post_uuid=%s AND post_number=1""", [thread, post]):
        return False
    if not vote_words.attached(thread):
        return False
    # The words are only compared with the record; none of them leaves this function.
    held = disc._rows(POST_SELECT + " WHERE p.post_uuid=%s AND v.version_uuid=coalesce(%s::uuid,p.version_uuid)",
                      [True, True, post, version])
    return bool(held) and vote_words.fixed_by_record(thread, held[0]["markdown"])


def seat_vote_words(thread_uuid, post_uuid):
    """Whether this post is the wording of a Board vote about a seat. INTEVIA writes those words, so nobody edits them."""
    return bool(disc._rows("""SELECT 1 FROM public.core_boardvotesubject s
        JOIN public.core_discpost p ON p.thread_uuid=s.thread_uuid AND p.post_number=1
        WHERE s.thread_uuid=%s AND p.post_uuid=%s""", [disc._uuid(thread_uuid), disc._uuid(post_uuid)]))


# The closing vote of a constitution review (direction 153). INTEVIA writes its words from the review, and
# the Board votes on them, so nobody edits them. A review keeps no table of its votes: each asking's Topic is
# found again from the project and its number, here and in core/service_project_review.py.
REVIEW_TEMPLATE = "constitution-review"


def review_vote_thread(project_uuid, number):
    return uuid5(project_uuid, f"constitution-review-vote:{number}")


def law_vote_words(thread_uuid, post_uuid):
    """Whether this post is the wording of a vote that puts a first Bylaw or Policy in force (first_laws.put).

    The law is attached to the vote and does not change with the Topic's words. So the words the trustees read
    stay the ones that say it: a Topic edited to "let us postpone this" would still put the law in force
    (direction 209).
    """
    return bool(disc._rows("""SELECT 1 AS found FROM public.core_discpost p
        JOIN public.core_cqact i ON i.thread_uuid=p.thread_uuid AND i.operation='INITIATE'
             AND i.request#>>'{attachment,kind}'='LAW' AND i.request#>>'{attachment,spec,version}'='1'
        JOIN public.core_libraryresource r ON r.resource_id=i.request#>>'{attachment,spec,resource}'
        JOIN public.core_lawparticulars l ON l.resource_id=r.id AND l.organism_id=i.organism_id
        WHERE p.thread_uuid=%s AND p.post_uuid=%s AND p.post_number=1 LIMIT 1""",
                                [disc._uuid(thread_uuid), disc._uuid(post_uuid)]))


def review_vote_words(thread_uuid, post_uuid):
    """Whether this post is the wording of a review's closing vote. INTEVIA wrote those words, so nobody edits them."""
    thread = disc._uuid(thread_uuid)  # Text, for the query. Refuses anything that is not a UUID.
    # Each asking of a review has the next number, so none is higher than the number of Topics on its board.
    rows = disc._rows("""SELECT s.project_uuid, (SELECT count(*) FROM public.core_discthread o
            JOIN public.core_disccategory k ON k.category_uuid=o.category_uuid WHERE k.board_uuid=b.board_uuid) AS topics
        FROM public.core_discpost p
        JOIN public.core_discthread t ON t.thread_uuid=p.thread_uuid
        JOIN public.core_disccategory c ON c.category_uuid=t.category_uuid
        JOIN public.core_discboard b ON b.board_uuid=c.board_uuid
        JOIN public.core_serviceproject s ON s.living_organism_id=b.organism_id AND s.template_key=%s
        WHERE p.thread_uuid=%s AND p.post_uuid=%s AND p.post_number=1""",
                      [REVIEW_TEMPLATE, thread, disc._uuid(post_uuid)])
    # Compare UUID with UUID: `thread` above is text, and a UUID is never equal to its text (direction 167).
    return any(review_vote_thread(UUID(str(row["project_uuid"])), number) == thread_uuid
               for row in rows for number in range(1, row["topics"] + 1))


def moderate_thread(*, credential, organism_uuid, category_uuid, thread_uuid, request_uuid, operation, circle_uuid=None):
    """PIN, UNPIN, CLOSE or REOPEN; each requires this board's effective office."""
    if operation not in {"PIN", "UNPIN", "CLOSE", "REOPEN"}:
        raise disc.DiscussionRefused(code="DISC_POST_INPUT")
    return _command(credential=credential, organism_uuid=organism_uuid, category_uuid=category_uuid,
                    thread_uuid=thread_uuid, request_uuid=request_uuid, operation=operation, circle_uuid=circle_uuid)


def set_post_hidden(*, credential, organism_uuid, category_uuid, thread_uuid, post_uuid, request_uuid,
                    hidden, as_coordinator=False, circle_uuid=None, reason=None):
    """Author layer by default. An explicit Coordinator restoration clears both layers."""
    if reason is not None and (not hidden or not as_coordinator or circle_uuid is not None
                               or not isinstance(reason, str) or not reason.strip() or len(reason) > 240 or "\x00" in reason):
        raise disc.DiscussionRefused(code="DISC_POST_INPUT")
    if type(hidden) is not bool or type(as_coordinator) is not bool:
        raise disc.DiscussionRefused(code="DISC_POST_INPUT")
    return _command(credential=credential, organism_uuid=organism_uuid, category_uuid=category_uuid,
                    thread_uuid=thread_uuid, post_uuid=post_uuid, request_uuid=request_uuid,
                    operation="HIDE" if hidden else "RESTORE", as_coordinator=as_coordinator, circle_uuid=circle_uuid,
                    **({"reason": reason} if reason is not None else {}))


def visible_boards(*, credential, governance_only=False, circle_uuid=None, for_home=False):
    """The discussion boards that this person may read, one row for each, or DiscussionUnavailable where there is
    none. ``governance_only`` keeps to Boards, and ``circle_uuid`` to one Circle. ``for_home`` leaves out a board
    where the person has posted nothing, unless it is a Board's own and holds a Suggestion. It narrows the list and
    never adds to it."""
    with transaction.atomic():
        actor = disc._actor(credential)
        rows = disc._rows("""SELECT b.board_uuid,lo.organism_id AS organism_uuid,c.circle_uuid
          FROM public.core_discboard b JOIN public.core_livingorganism lo ON lo.id=b.organism_id
          LEFT JOIN public.core_circle c ON c.id=b.circle_id
          WHERE NOT EXISTS(SELECT FROM demo_room d WHERE d.org=lo.id AND d.closed IS NOT NULL)
            AND (NOT %s OR c.kind='GOVERNANCE') AND (%s::uuid IS NULL OR c.circle_uuid=%s::uuid)
            AND (NOT %s OR EXISTS(SELECT FROM public.discp_threads t WHERE t.board_uuid=b.board_uuid
              AND ((c.kind='GOVERNANCE' AND t.topic_type='SUGGESTION')
                OR EXISTS(SELECT FROM public.discp_posts p WHERE p.thread_uuid=t.thread_uuid AND p.author_id=%s))))
            AND EXISTS(SELECT FROM public.disc_categories cat WHERE cat.board_uuid=b.board_uuid
            AND public.disc_read_audience(b.organism_id,b.circle_id,%s,cat.access_level,public.intevia_clock_statement()))
          ORDER BY lo.organism_id,c.circle_uuid NULLS FIRST""", [governance_only, circle_uuid, circle_uuid, for_home, actor.pk, actor.pk])
        if not rows:
            raise disc.DiscussionUnavailable()
        return rows


_VISIBLE_REPLIES = """SELECT max(p.recorded_at) AS latest FROM public.discp_posts p
              JOIN public.core_discpostact a ON a.act_uuid=p.creation_act
              WHERE p.thread_uuid=t.thread_uuid AND a.operation='REPLY'
                AND NOT p.author_hidden AND NOT p.coordinator_hidden"""


def organisation_discussions(*, credential, organism_uuid):
    from src.intevia.services import _record_names, member_navigation
    with transaction.atomic():
        actor, owner, cut, _ = member_navigation._admitted_scope(credential, organism_uuid)
        organisation = member_navigation._organisation_name(organism_uuid, owner, cut)
        # The board_topics admission and category gate, over all the organisation's boards in one statement.
        # No vote stage, edit, hidden opening or hidden reply can move a row into Lately.
        rows = disc._rows(f"""WITH readable AS MATERIALIZED ({disc._READABLE_BOARDS}),
          standing AS MATERIALIZED (
            SELECT b.*, {disc._standing_sql("b.audience_at")} FROM readable b
          ), categories AS MATERIALIZED (
            SELECT s.board_uuid,c.category_uuid FROM standing s
            JOIN public.disc_categories c ON c.board_uuid=s.board_uuid AND {disc._CATEGORY_READ}
          ), topics AS (
            SELECT t.board_uuid,t.thread_uuid,t.created_sequence,
              {seat_vote_title_sql("t.thread_uuid", "t.title")} AS title,
              greatest(t.created_at,opening.recorded_at,replies.latest) AS latest
            FROM categories c JOIN public.discp_threads t ON t.category_uuid=c.category_uuid
            JOIN public.discp_posts opening ON opening.thread_uuid=t.thread_uuid AND opening.post_number=1
            LEFT JOIN LATERAL (
              {_VISIBLE_REPLIES}
            ) replies ON true
            WHERE NOT opening.coordinator_hidden AND NOT opening.author_hidden
          ), ranked AS (
            SELECT *,count(*) OVER (PARTITION BY board_uuid) AS topic_count,
              row_number() OVER (PARTITION BY board_uuid ORDER BY latest DESC,created_sequence DESC,thread_uuid) AS rank
            FROM topics WHERE title IS NOT NULL
          )
          SELECT s.circle_uuid,s.circle_kind,s.audience_at,
            d.name,d.short_label,r.thread_uuid,r.title,r.latest,coalesce(r.topic_count,0) AS topic_count
          FROM standing s LEFT JOIN ranked r ON r.board_uuid=s.board_uuid AND r.rank=1
          LEFT JOIN public.core_circlebirthdescription d ON d.circle_id=s.circle_id
            AND d.effective_at<=s.audience_at AND d.recorded_at<=s.audience_at
          WHERE EXISTS (SELECT FROM categories c WHERE c.board_uuid=s.board_uuid)
          ORDER BY s.circle_uuid""", {"owner": organism_uuid, "reader": actor.pk})
        for row in rows:
            _, short = _record_names._CIRCLE_NAMES.get(row["circle_kind"], ("Circle", "Circle"))
            if row["circle_kind"] == "GENERIC" and (row["name"] or "").strip():
                short = row["short_label"] or row["name"]
            row["label"] = short if row["circle_uuid"] else "Members’ discussion"
        return organisation, rows


def own_thread_ids(*, credential, organism_uuid, circle_uuid=None, thread_uuids):
    """Find supplied Topics the reader posted in.

    For the C1-644 home cards, pass only thread_uuids
    returned with a title for this reader on one Board.
    This query checks neither title nor post visibility.

    Resolve the reader in the same transaction as the list.
    The board and categories come only from board_categories.
    An omitted circle is passed as None, not filled in here.
    Judge each post by its thread's board and category.
    This reader must have written it, and the caller named it.
    That board and a returned category have to match as well.
    Opening posts and replies both count.

    Return a set of matching thread UUIDs only, empty
    for no matches. This read lets errors propagate.
    """
    with transaction.atomic():
        actor = disc._actor(credential)
        listing = disc.board_categories(credential=credential, organism_uuid=organism_uuid, circle_uuid=circle_uuid)
        return _own_threads(actor, listing, thread_uuids)


def _own_threads(actor, listing, thread_uuids):
    """Gives which of the named Topics this reader has posted in, counting only this board and the listed
    categories. It checks no access itself: the caller has already admitted the reader."""
    rows = disc._rows("""SELECT DISTINCT p.thread_uuid
      FROM public.discp_posts p JOIN public.discp_threads t ON t.thread_uuid=p.thread_uuid
      WHERE t.board_uuid=%s AND p.author_id=%s AND t.category_uuid=ANY(%s::uuid[])
        AND p.thread_uuid=ANY(%s::uuid[])""",
                      [listing["board"], actor.pk, [row["category_uuid"] for row in listing["categories"]],
                       list(thread_uuids)])
    return {row["thread_uuid"] for row in rows}


def _category(actor, organism_uuid, circle_uuid, category_uuid, *, standing=True):
    board = disc._audience(actor, organism_uuid, circle_uuid, category_uuid, standing=standing)
    rows = disc._rows("""SELECT c.* FROM public.disc_categories c JOIN public.core_discboard b USING(board_uuid)
      WHERE c.category_uuid=%s AND c.board_uuid=%s
      AND (c.functional_code IS DISTINCT FROM 'COORDINATION'
        OR EXISTS (SELECT FROM public.core_discthread WHERE category_uuid=c.category_uuid)
        OR public.disc_two_coordinators(b.organism_id,b.circle_id,%s,%s))
      AND public.disc_read_audience(b.organism_id,b.circle_id,%s,c.access_level,%s)""",
                     [category_uuid, board["board_uuid"], actor.pk, board["audience_at"], actor.pk, board["audience_at"]])
    if not rows:
        raise disc.DiscussionUnavailable()
    return board, rows[0]


def _title_visible_sql(coordinator_sql):
    """Both operands concern this board and this Topic's opening. Callers supply fixed SQL.
    Callers must name the opening post `opening`.
    """
    return f"({coordinator_sql} OR NOT opening.coordinator_hidden)"


def category_topics(*, credential, organism_uuid, category_uuid, circle_uuid=None):
    with transaction.atomic():
        actor = disc._actor(credential)
        board, category = _category(actor, organism_uuid, circle_uuid, category_uuid)
        return _topics(actor, board, [category])[category_uuid]


def board_topics(*, credential, organism_uuid, circle_uuid=None, governance_only=False, own=False, only=None):
    """One board's categories with every category's Topics, read at once (direction 248).

    The same admission as board_categories, and in each category the same Topics in the same order as
    category_topics gives this reader. The board is judged once, however many categories it has. Adds
    ``topics``, by category; and, when asked, ``own``: the Topics with a title that the reader posted in.
    """
    with transaction.atomic():
        actor = disc._actor(credential)
        board = disc._admitted_board(actor, organism_uuid, circle_uuid, governance_only)
        listing = disc._listing(actor, board, organism_uuid)
        topics = _topics(actor, board, listing["categories"], only)
        result = {**listing, "topics": topics}
        if own:
            titled = [row["thread_uuid"] for rows in topics.values() for row in rows if row["title"] is not None]
            result["own"] = _own_threads(actor, listing, titled) if titled else set()
        return result


def _topics(actor, board, categories, only=None):
    """Every Topic of these categories, by category. The caller has admitted the reader to the board and to each category."""
    grouped = {category["category_uuid"]: [] for category in categories}
    if not grouped or only is not None and not only:
        return grouped
    coordinator = board["office"] is not None
    rows = disc._rows(f"""SELECT t.category_uuid,t.thread_uuid,t.topic_type,t.record_kind,t.created_at,t.actor_id,t.pinned,t.closed,
      opening.coordinator_hidden AS hidden, t.created_sequence,
      CASE WHEN NOT opening.coordinator_hidden AND NOT opening.author_hidden
        THEN greatest(t.created_at,opening.recorded_at,replies.latest) END AS latest_activity,
      CASE WHEN {_title_visible_sql("%(coordinator)s")} THEN {seat_vote_title_sql("t.thread_uuid", "t.title")} END AS title
      FROM unnest(%(categories)s::uuid[],%(levels)s::text[]) AS asked(category,access)
      JOIN public.discp_threads t ON t.category_uuid=asked.category
        AND (%(only)s::uuid[] IS NULL OR t.thread_uuid=ANY(%(only)s::uuid[]))
      JOIN public.discp_posts opening ON opening.thread_uuid=t.thread_uuid AND opening.post_number=1
      LEFT JOIN LATERAL ({_VISIBLE_REPLIES}) replies ON true
      LEFT JOIN LATERAL (
        SELECT max(a.recorded_at) AS latest FROM public.discp_posts p
        JOIN public.core_discpostversion v ON v.version_uuid=p.version_uuid
        JOIN public.core_discpostact a ON a.act_uuid=v.act_uuid
        WHERE p.thread_uuid=t.thread_uuid AND (%(coordinator)s OR NOT
          (p.author_hidden OR p.coordinator_hidden OR opening.coordinator_hidden))
      ) posts ON true
      LEFT JOIN LATERAL (
        SELECT max(stage.recorded_at) AS latest FROM (
          SELECT a.operation,a.recorded_at,a.facts->>'phase' AS phase,
            lag(a.facts->>'phase') OVER (ORDER BY a.ordinal) AS previous
          FROM public.core_cqact a WHERE a.thread_uuid=t.thread_uuid AND a.board_uuid=t.board_uuid
            AND (a.facts ? 'phase' OR a.operation IN ('SETTLE','CLOSE','NO_BALLOT'))
        ) stage WHERE {_title_visible_sql("%(coordinator)s")} AND (
          stage.operation IN ('SETTLE','CLOSE','NO_BALLOT') OR (
            stage.phase IS DISTINCT FROM stage.previous
            AND (%(coordinator)s OR NOT opening.author_hidden OR EXISTS (
              SELECT FROM public.core_cqact released WHERE released.thread_uuid=t.thread_uuid
                AND released.board_uuid=t.board_uuid
                AND released.operation IN ('PROCEED','OPEN_VOTE','CLOSE','NO_BALLOT')))
            AND (stage.operation IN ('PROCEED','OPEN_VOTE','REOPEN_VOTE')
              OR public.disc_audience(%(owner)s,%(circle)s,%(reader)s,asked.access,%(cut)s))))
      ) vote ON true
      ORDER BY t.pinned DESC,greatest(t.created_at,posts.latest,vote.latest) DESC,t.created_sequence DESC,t.thread_uuid""",
      {"coordinator": coordinator, "owner": board["organism_id"], "circle": board["circle_id"],
       "reader": actor.pk, "cut": board["audience_at"], "categories": list(grouped),
       "levels": [category["access_level"] for category in categories], "only": only})
    for row in rows:
        grouped[row.pop("category_uuid")].append(row)
    return grouped


# The quote is dereferenced at read time using the quoted post's CURRENT hide
# state, while its text is the EXACT quoted version. Hiding never copies text.
POST_SELECT = """SELECT p.post_uuid,p.thread_uuid,p.author_id,p.post_number,
 p.received_at,p.effective_at,p.recorded_at,v.version_uuid,v.version_number,v.predecessor,
 v.body_fingerprint,v.quote_version,a.actor_id AS version_author,a.received_at AS version_received_at,
 a.effective_at AS version_effective_at,a.recorded_at AS version_recorded_at,a.authority_source,
 first.coordinator_hidden AS topic_hidden,
 (p.post_number=1 AND EXISTS(SELECT FROM public.core_chairappointmentvote cv WHERE cv.thread_uuid=p.thread_uuid)) AS chair_appointment_vote,
 (p.author_hidden OR p.coordinator_hidden OR first.coordinator_hidden) AS hidden,
 CASE WHEN %s OR NOT (p.author_hidden OR p.coordinator_hidden OR first.coordinator_hidden)
   THEN CASE WHEN p.post_number=1 THEN __OPENING__ ELSE body.markdown END END AS markdown,
 CASE WHEN q.post_uuid IS NULL THEN NULL ELSE
   (q.author_hidden OR q.coordinator_hidden OR first.coordinator_hidden) END AS quote_hidden,
 coalesce(a.payload->>'body_grammar','plain') AS grammar,
 coalesce(qa.payload->>'body_grammar','plain') AS quoted_grammar,
 quoted.markdown AS quoted_markdown, quoted.version_number AS quoted_version_number,
 (quoted.markdown IS NOT NULL AND q.post_number=1) AS quoted_opening,
 (SELECT gone.at FROM public.core_removedtext gone WHERE gone.kind='POST' AND gone.version_uuid=v.version_uuid) AS removed_at,
 (SELECT gone.at FROM public.core_removedtext gone WHERE gone.kind='POST' AND gone.version_uuid=v.quote_version) AS quote_removed_at
 FROM public.discp_posts p JOIN public.discp_posts first ON first.thread_uuid=p.thread_uuid AND first.post_number=1
 JOIN public.core_discpostversion v ON v.post_uuid=p.post_uuid
 JOIN public.core_discbody body ON body.version_uuid=v.version_uuid
 JOIN public.core_discpostact a ON a.act_uuid=v.act_uuid
 LEFT JOIN public.core_discpostversion qv ON qv.version_uuid=v.quote_version
 LEFT JOIN public.core_discpostact qa ON qa.act_uuid=qv.act_uuid
 LEFT JOIN public.discp_posts q ON q.post_uuid=qv.post_uuid
 LEFT JOIN LATERAL (
   SELECT CASE WHEN q.post_number=1 THEN __QUOTED__ ELSE qb.markdown END AS markdown, qv.version_number FROM public.core_discbody qb
   WHERE qb.version_uuid=qv.version_uuid AND (%s OR NOT (p.author_hidden OR p.coordinator_hidden
     OR first.coordinator_hidden OR q.author_hidden OR q.coordinator_hidden))
 ) quoted ON true
 """.replace("__OPENING__", seat_vote_words_sql("p.thread_uuid", "body.markdown")).replace(
    "__QUOTED__", seat_vote_words_sql("q.thread_uuid", "qb.markdown"))


def _name_authors(posts):
    """Give each readable post its author's name, as person_names shows it.

    The Human Governor's ruling of 24 Nov 2026 (capture AM1): the name is the person's current
    identity resolution, and it is dropped once that link is severed. By direction 139 a severed
    author reads "Former member", as the vote on the same page does; "Member", the Group Gaze's
    word, stays for a person with no name to show. A post whose text is withheld names no one.
    """
    authors = sorted({post["author_id"] for post in posts if post["markdown"] is not None})
    names = {}
    if authors:
        rows = disc._rows(
            f"SELECT i.id, {shown_name_sql('i.id')} AS name FROM public.core_identity i WHERE i.id = ANY(%s)", [authors])
        names = {row["id"]: row["name"] for row in rows}
    removed = {}
    if FORMER_MEMBER in names.values():
        removed = {row["identity_id"]: row["severed_at"] for row in disc._rows(
            "SELECT identity_id, severed_at FROM public.core_identityresolutionsevered WHERE identity_id = ANY(%s)", [authors])}
    for post in posts:
        if not post.get("chair_appointment_vote"):
            post.pop("chair_appointment_vote", None)
        post["author_name"] = names.get(post["author_id"]) if post["markdown"] is not None else None
        # For "Personal data removed on 4 January 2027." beside a removed author's "Former member".
        post["author_removed_at"] = removed.get(post["author_id"]) if post["author_name"] == FORMER_MEMBER else None


# INTERIM (the Human Governor, capture AM2 of 24 Nov 2026): a reply, and the opening post of a Topic
# or Question, may be edited by its author for 15 minutes after posting. Until the December plan the
# limit is held by the edit page's route (core/discussion_edit.py), not by this service or the
# database: edit_post itself accepts an author's edit at any time. A database guard beside
# cq_edit_lock replaces the route's check in the December plan; edits recorded before then stay as
# recorded. A Suggestion's opening post is outside this limit: cq_edit_lock decides it.
EDIT_WINDOW = timedelta(minutes=15)


def edit_standing(*, credential, organism_uuid, thread_uuid, circle_uuid=None):
    """For the edit control and the edit page: which posts of this Topic are the reader's own, and the time.

    Returns {"read_at": the INTEVIA Clock's statement time, "own": the set of the reader's post
    identities in this Topic}. Only a reader admitted to the Topic's category receives it, and it
    tells that reader nothing about anyone else. A pure read.
    """
    with transaction.atomic():
        actor = disc._actor(credential)
        # Admission still checks the category, including the office for Coordinator-only posts.
        _thread(actor, organism_uuid, circle_uuid, thread_uuid, standing=False)
        read_at = disc._rows("SELECT public.intevia_clock_statement() AS read_at")[0]["read_at"]
        rows = disc._rows("SELECT post_uuid FROM public.discp_posts WHERE thread_uuid=%s AND author_id=%s",
                          [thread_uuid, actor.pk])
        return {"read_at": read_at, "own": {row["post_uuid"] for row in rows}}


def _thread(actor, organism_uuid, circle_uuid, thread_uuid, *, standing=True):
    disc._read_owner(organism_uuid, circle_uuid)
    disc._read_uuid(thread_uuid)
    rows = disc._rows("SELECT category_uuid FROM public.core_discthread WHERE thread_uuid=%s", [thread_uuid])
    if not rows:
        raise disc.DiscussionUnavailable()
    board, category = _category(actor, organism_uuid, circle_uuid, rows[0]["category_uuid"], standing=standing)
    return board, category


def read_thread(*, credential, organism_uuid, thread_uuid, circle_uuid=None):
    """Read the Topic and show its original office version whenever its opening title is visible."""
    with transaction.atomic():
        actor = disc._actor(credential)
        board, category = _thread(actor, organism_uuid, circle_uuid, thread_uuid)
        coordinator = board["office"] is not None
        rows = disc._rows(f"""
            SELECT t.*, {_title_visible_sql("%s")} AS title_visible,
                   {seat_vote_title_sql("t.thread_uuid", "t.title")} AS title_shown,
                   h.office_definition_uuid, d.definition_version AS office_definition_version
            FROM public.discp_threads t
            JOIN public.core_discthread h USING (thread_uuid)
            JOIN public.discp_posts opening ON opening.thread_uuid=t.thread_uuid AND opening.post_number=1
            LEFT JOIN public.core_organismroledefinition d ON d.role_uuid=h.office_definition_uuid
            WHERE t.thread_uuid=%s AND t.board_uuid=%s AND t.category_uuid=%s
        """, [coordinator, thread_uuid, board["board_uuid"], category["category_uuid"]])
        if not rows:
            raise disc.DiscussionUnavailable()
        topic = rows[0]
        title_visible, topic["title"] = topic.pop("title_visible"), topic.pop("title_shown")
        if not title_visible:
            topic["title"] = None
        if not title_visible or topic["office_definition_uuid"] is None:
            del topic["office_definition_uuid"], topic["office_definition_version"]
        posts = disc._rows(POST_SELECT + " WHERE p.thread_uuid=%s AND v.version_uuid=p.version_uuid ORDER BY p.post_number",
                           [coordinator, coordinator, thread_uuid])
        _name_authors(posts)
        results = cq_reads._thread_results(board["board_uuid"], thread_uuid, title_visible)
        if results:
            posts = sorted([*posts, *results], key=lambda post: post["post_number"])
        if circle_uuid is None and coordinator and any(p.get("hidden") for p in posts):
            reasons = disc._rows("""SELECT DISTINCT ON (a.payload->>'post') a.payload->>'post' AS post,
                    a.payload->>'reason' AS reason FROM public.core_discpostact a
                JOIN public.core_livingorganismevent e ON e.event_uuid=a.act_uuid
                WHERE a.payload->>'thread'=%s AND a.operation IN ('HIDE','RESTORE')
                  AND a.payload->>'as_coordinator'='true'
                ORDER BY a.payload->>'post', e.sequence DESC""", [str(thread_uuid)])
            by_post = {row["post"]: row["reason"] for row in reasons}
            for post in posts:
                if post.get("hidden"):
                    post["hide_reason"] = by_post.get(str(post["post_uuid"]))
        return {"topic": topic, "posts": posts, "category_retired": category["retired"]}


def topics_about_office(*, credential, organism_uuid, office_definition_uuid) -> list:
    """List visible Circle Topic openings across the versions of one organisation's Board office."""
    with transaction.atomic():
        actor = disc._actor(credential)
        disc._read_uuid(organism_uuid)
        disc._read_uuid(office_definition_uuid)
        params = {"owner": organism_uuid, "reader": actor.pk, "office": office_definition_uuid}
        if not disc._rows(f"SELECT 1 FROM ({disc._READABLE_BOARDS}) b LIMIT 1", params):
            return []
        disc._lock_registered_organism("default", organism_uuid)
        coordinator = "public.disc_office(b.organism_id,b.circle_id,%(reader)s,b.audience_at) IS NOT NULL"
        rows = disc._rows(f"""
            WITH readable_boards AS ({disc._READABLE_BOARDS}), visible AS (
                SELECT t.thread_uuid, b.board_uuid, b.circle_uuid, c.category_uuid, {seat_vote_title_sql("t.thread_uuid", "t.title")} AS title,
                       opening.effective_at AS created_at, pin.role_uuid AS office_definition_uuid,
                       pin.definition_version AS office_definition_version, event.sequence
                FROM readable_boards b
                JOIN public.core_organismroledefinition target ON target.living_organism_id=b.organism_id
                    AND target.role_uuid=%(office)s AND target.scope='LIVING_ORGANISM' AND target.kind='BOARD_OFFICE'
                JOIN public.core_organismroledefinition pin ON pin.living_organism_id=target.living_organism_id
                    AND pin.scope=target.scope AND pin.kind=target.kind AND pin.code=target.code
                JOIN public.core_discthread t ON t.office_definition_uuid=pin.role_uuid
                JOIN public.disc_categories c ON c.category_uuid=t.category_uuid AND c.board_uuid=b.board_uuid
                JOIN public.discp_posts opening ON opening.thread_uuid=t.thread_uuid AND opening.post_number=1
                JOIN public.core_livingorganismevent event ON event.event_uuid=t.creation_act
                WHERE b.circle_id IS NOT NULL
                  AND public.disc_read_audience(b.organism_id,b.circle_id,%(reader)s,c.access_level,b.audience_at)
                  AND {_title_visible_sql(coordinator)}
            )
            SELECT v.thread_uuid, v.board_uuid, v.circle_uuid, v.category_uuid, v.title, v.created_at,
                   v.office_definition_uuid, v.office_definition_version
            FROM (SELECT 1 FROM readable_boards LIMIT 1) standing
            LEFT JOIN visible v ON true
            ORDER BY v.sequence DESC, v.thread_uuid
        """, params)
        if not rows:
            return []
        # The left join distinguishes confirmed standing with zero matches from
        # lost standing. Its null row is internal to the handoff, never a result.
        disc.handoff.mark(organism_uuid, actor)
        return rows if rows[0]["thread_uuid"] is not None else []


def post_history(*, credential, organism_uuid, post_uuid, circle_uuid=None):
    with transaction.atomic():
        actor = disc._actor(credential)
        disc._read_owner(organism_uuid, circle_uuid)
        disc._read_uuid(post_uuid)
        rows = disc._rows("SELECT thread_uuid FROM public.core_discpost WHERE post_uuid=%s", [post_uuid])
        if not rows:
            raise disc.DiscussionUnavailable()
        board, _ = _thread(actor, organism_uuid, circle_uuid, rows[0]["thread_uuid"])
        coordinator = board["office"] is not None
        return disc._rows(POST_SELECT + " WHERE p.post_uuid=%s ORDER BY v.version_number", [coordinator, coordinator, post_uuid])


def moderation_history(*, credential, organism_uuid, thread_uuid, circle_uuid=None):
    """Metadata only: who hid/restored or pinned/closed, when and under which source."""
    with transaction.atomic():
        actor = disc._actor(credential)
        _thread(actor, organism_uuid, circle_uuid, thread_uuid)
        return disc._rows("""SELECT a.act_uuid,a.operation,a.actor_id,a.authority_source,a.payload->>'post' AS post_uuid,
          a.received_at,a.effective_at,a.recorded_at,a.author_hidden,a.coordinator_hidden,a.pinned,a.closed
          FROM public.core_discpostact a JOIN public.core_livingorganismevent e ON e.event_uuid=a.act_uuid
          WHERE a.payload->>'thread'=%s AND a.operation IN ('HIDE','RESTORE','PIN','UNPIN','CLOSE','REOPEN')
          ORDER BY e.sequence""", [str(thread_uuid)])

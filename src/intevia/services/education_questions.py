"""Use native DISCUSSION receipts, with one narrow counterpart to Coordination access."""

from uuid import uuid5

from django.db import connection, transaction

from src.intevia.services import discussion as boards, discussion_posts as posts
from src.intevia.services.education_circle_authority import require


def topics(lo, actor, thread=None):
    """Never project a board, quote, hidden opening or neighbouring topic through a question."""
    return boards._rows("""
        SELECT q.thread, t.title, t.closed, b.circle_id, q.category, q.asker, q.course,
               q.session_version, q.release_ref, q.about_label, q.usage_bytes
          FROM public.core_educationquestion q
          JOIN public.discp_threads t ON t.thread_uuid=q.thread AND t.creation_act=q.opening
          JOIN public.disc_categories c ON c.category_uuid=t.category_uuid
          JOIN public.core_discboard b ON b.board_uuid=t.board_uuid
          JOIN public.discp_posts p ON p.thread_uuid=t.thread_uuid AND p.post_number=1
         WHERE b.organism_id=%s AND c.functional_code='COORDINATION'
           AND c.access_level='COORDINATORS' AND NOT c.retired
           AND NOT p.author_hidden AND NOT p.coordinator_hidden
           AND (%s::uuid IS NULL OR q.thread=%s)
           AND (q.asker=%s OR public.disc_audience(b.organism_id,b.circle_id,%s,
                'COORDINATORS',public.intevia_clock_statement()))
         ORDER BY t.created_sequence DESC
    """, [lo.pk, thread, thread, actor.pk, actor.pk])


def messages(lo, actor, thread):
    require(topics(lo, actor, thread))
    return boards._rows("""
        SELECT p.effective_at, v.markdown, p.post_uuid, p.version_uuid, p.author_id,
               public.intevia_clock_statement() AS read_at FROM public.discp_posts p
        JOIN public.core_discbody v USING(version_uuid)
        WHERE p.thread_uuid=%s AND NOT p.author_hidden AND NOT p.coordinator_hidden
        ORDER BY p.post_number
    """, [thread])


def prepare_board(lo, actor, circle, request):
    """Use only the current participant's native authority, never another person's login."""
    parent = circle.circle_uuid if circle else None
    board = boards._board_id(lo.organism_id, parent)
    if not boards._rows("SELECT 1 FROM public.core_discboard WHERE board_uuid=%s", [board]):
        boards.ensure_board(credential=actor.credential, organism_uuid=lo.organism_id,
                            circle_uuid=parent, request_uuid=uuid5(request, "board"))
    return board


@transaction.atomic
def ask(*, lo, actor, course, circle, version, release, title, text, request, about_label, usage_bytes=None):
    """Caller holds the admitted course and local organisation lock through native START."""
    board = prepare_board(lo, actor, circle, request)
    args = dict(credential=actor.credential, organism_uuid=lo.organism_id,
                circle_uuid=circle.circle_uuid if circle else None)
    rows = boards._rows("""SELECT category_uuid FROM public.disc_categories
        WHERE board_uuid=%s AND functional_code='COORDINATION'
          AND access_level='COORDINATORS' AND NOT retired""", [board])
    require(len(rows) == 1)
    category = rows[0]["category_uuid"]
    thread = uuid5(request, "discussion")
    with connection.cursor() as cursor:
        cursor.execute("""INSERT INTO public.core_educationquestion
            (thread, opening, category, asker, course, session_version, release_ref, about_label, usage_bytes)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT (thread) DO NOTHING""",
            [thread, request, category, actor.pk, course, version, release, about_label, usage_bytes])
    receipt = posts.start_topic(**args, request_uuid=request, thread_uuid=thread,
        category_uuid=category, post_uuid=uuid5(request, "opening"), topic_type="QUESTION",
        title=title, markdown=text)
    require(topics(lo, actor, receipt["thread"]))
    return receipt["thread"]

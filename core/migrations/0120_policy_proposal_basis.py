"""Validate the exact local law and originating Board record of a held revision."""
from django.db import migrations


FORWARD = """
CREATE TYPE public.c500_basis AS (
    kind text, binding uuid, physical_head bigint, textual_basis bigint
);
CREATE TYPE public.c500_origin AS (
    kind text, thread_id uuid, result_id uuid
);

CREATE FUNCTION public.c500_revision_current(p_org bigint, p_basis public.c500_basis,
                                              p_cut timestamptz)
RETURNS boolean LANGUAGE sql STABLE AS $$
    SELECT p_basis.kind IS NOT DISTINCT FROM 'REVISION' AND EXISTS (
        SELECT FROM public.core_organismlawbinding b
        JOIN public.core_libraryresource r ON r.id = b.resource_id
        JOIN public.core_libpolicyversion m ON m.version_id = b.version_id
        JOIN public.core_livingorganism o ON o.id = b.organism_id
        WHERE b.binding_uuid = p_basis.binding AND b.organism_id = p_org
          AND NOT o.platform_root AND b.scope_kind = 'LIVING_ORGANISM'
          AND b.law_class = 'POLICY' AND m.organism_id = p_org
          AND public.l_visible_window(b, p_cut, p_cut)
          AND r.state = 'published' AND r.current_version_id = p_basis.physical_head
          AND p_basis.physical_head = b.version_id AND p_basis.textual_basis = b.version_id
          AND EXISTS (SELECT FROM public.core_libpublicationfact f WHERE f.version_id = b.version_id
                      AND f.kind = 'PUBLICATION' AND f.recorded_at <= p_cut))
$$;

CREATE FUNCTION public.c500_origin_ok(p_org bigint, p_board uuid, p_origin public.c500_origin)
RETURNS boolean LANGUAGE sql STABLE AS $$
    SELECT EXISTS (
        SELECT FROM public.core_discboard b JOIN public.core_circle c ON c.id = b.circle_id
        WHERE b.organism_id = p_org AND b.board_uuid = p_board
          AND c.parent_organism_id = p_org AND c.kind = 'GOVERNANCE'
          AND CASE p_origin.kind
            WHEN 'POLICY' THEN p_origin.thread_id IS NULL AND p_origin.result_id IS NULL
            WHEN 'RESULT' THEN EXISTS (
                SELECT FROM public.core_cqact a WHERE a.act_uuid = p_origin.result_id
                  AND a.board_uuid = p_board AND a.thread_uuid = p_origin.thread_id
                  AND a.organism_id = p_org AND a.operation = 'SETTLE'
                  AND a.facts->'count'->>'kind' IN ('QUALIFIED','NOT_QUALIFIED_VOTE','NOT_QUALIFIED_TIE'))
            WHEN 'LIVE_PAYMENT' THEN p_origin.result_id IS NULL AND EXISTS (
                SELECT FROM public.discp_threads t JOIN public.discp_posts p USING(thread_uuid)
                WHERE t.thread_uuid = p_origin.thread_id AND t.board_uuid = p_board
                  AND t.topic_type = 'SUGGESTION' AND p.post_number = 1
                  AND NOT t.closed AND NOT p.author_hidden AND NOT p.coordinator_hidden
                  AND NOT EXISTS (SELECT FROM public.core_cqact a WHERE a.thread_uuid = t.thread_uuid
                                  AND a.operation = 'INITIATE'))
            ELSE false END)
$$;
"""

REVERSE = """
DROP FUNCTION public.c500_origin_ok(bigint, uuid, public.c500_origin);
DROP FUNCTION public.c500_revision_current(bigint, public.c500_basis, timestamptz);
DROP TYPE public.c500_origin, public.c500_basis;
"""


class Migration(migrations.Migration):
    dependencies = [("core", "0119_board_discussion_read_audience")]
    operations = [migrations.RunSQL(FORWARD, REVERSE)]

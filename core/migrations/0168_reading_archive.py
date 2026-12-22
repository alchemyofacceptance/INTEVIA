"""Release a Library hold when the last Course use ends."""

from django.db import migrations


ARCHIVE_REASON = r"""
CREATE OR REPLACE FUNCTION public.education_reading_archive_reason(
    p_resource bigint, p_deprecate boolean DEFAULT false
) RETURNS text
LANGUAGE plpgsql VOLATILE SET search_path = pg_catalog AS $use$
DECLARE
    at_time CONSTANT timestamptz := public.intevia_clock_statement();
    action_word CONSTANT text := CASE WHEN p_deprecate THEN 'deprecated' ELSE 'archived' END;
    prefix CONSTANT text := 'This document cannot be ' || action_word || ' yet. ';
    document_key_used uuid;
    reason text;
    candidate record;
    taking_status text;
    held_release bigint;
    failure text;
BEGIN
    SELECT doc.document_key INTO document_key_used FROM public.core_librarydocument doc
     WHERE doc.resource_id=p_resource;
    IF NOT FOUND THEN RETURN NULL; END IF;

    -- An upcoming class already needs its current list. Its end is exclusive.
    SELECT 'It is on the reading list of a class of ' || v.course_name ||
           '. The class''s Educator can remove it from the list.'
      INTO reason
      FROM public.core_deliveryreadingitem i
      JOIN public.core_deliveryreading r ON r.id=i.revision_id
      JOIN public.core_scheduledcourse d ON d.id=r.delivery_id
      JOIN public.core_courserelease rel ON rel.id=d.starting_release_id
      JOIN public.core_courseversion v ON v.id=rel.definition_id
     WHERE i.document_id=document_key_used AND NOT r.personal
       AND (d.ends_at IS NULL OR d.ends_at>at_time)
       AND NOT EXISTS (SELECT FROM public.core_deliveryreading child WHERE child.predecessor_id=r.id)
     ORDER BY d.id LIMIT 1;
    IF FOUND THEN RETURN prefix || reason; END IF;

    -- Resolve a taking once, even when both the accepted list and release name the document.
    -- A list reason precedes every release reason. Keep the lowest held release for the last query.
    FOR candidate IN
        WITH uses AS (
            SELECT e.id, true AS on_list FROM public.core_deliveryreadingitem i
              JOIN public.core_courseenrolment e ON e.reading_revision_id=i.revision_id
             WHERE i.document_id=document_key_used
            UNION ALL
            SELECT e.id, false FROM public.core_coursecollectionitem i
              JOIN public.core_courserelease rel ON rel.collection_id=i.revision_id
              JOIN public.core_courseenrolment e ON e.accepted_release_id=rel.id
             WHERE i.document_id=document_key_used
        )
        SELECT e AS taking, u.on_list, v.course_name, rel.id AS release_id
          FROM (SELECT id, bool_or(on_list) AS on_list FROM uses GROUP BY id) u
          JOIN public.core_courseenrolment e ON e.id=u.id
          JOIN public.core_courserelease rel ON rel.id=e.accepted_release_id
          JOIN public.core_courseversion v ON v.id=rel.definition_id
         ORDER BY u.on_list DESC, e.id
    LOOP
        failure := 'unexpected taking status';
        BEGIN
            SELECT s.status INTO STRICT taking_status
              FROM public.sc_taking_state(candidate.taking, at_time) s;
        EXCEPTION WHEN check_violation OR data_exception OR no_data_found OR too_many_rows THEN
            GET STACKED DIAGNOSTICS failure = CONSTRAINT_NAME;
            failure := coalesce(nullif(failure, ''), SQLSTATE);
            taking_status := NULL;
        END;
        IF taking_status IN ('ENDED','WITHDRAWN') THEN CONTINUE; END IF;
        IF taking_status IS DISTINCT FROM 'LIVE' THEN
            RAISE WARNING 'Course taking % needs Governor review (%). The document remains in use.',
                (candidate.taking).id, failure USING CONSTRAINT='education_taking_review';
        END IF;
        IF candidate.on_list THEN
            RETURN prefix || 'A learner enrolled on ' || candidate.course_name ||
                ' has it on their reading list. It can be ' || action_word || ' when their enrolment ends.';
        END IF;
        held_release := least(held_release, candidate.release_id);
    END LOOP;

    -- New self-led menus close on supersession or removal, even without an available_until.
    -- Before then the current release holds independently, including after its menu closes.
    -- Older pinned runs without an opening keep their original end or unbounded hold.
    SELECT CASE WHEN use_state.is_current THEN
               'It is on the reading list of ' || v.course_name ||
               '. Remove it from the Course''s reading list and issue a new release first.'
           ELSE
               'A class or learner is still on release ' || rel.number || ' of ' ||
               v.course_name || ', which lists it.'
           END
      INTO reason
      FROM public.core_coursecollectionitem i
      JOIN public.core_courserelease rel ON rel.collection_id=i.revision_id
      JOIN public.core_courseversion v ON v.id=rel.definition_id
      CROSS JOIN LATERAL (
          SELECT NOT EXISTS (SELECT FROM public.core_courseremoval gone WHERE gone.placement_id=rel.placement_id)
             AND NOT EXISTS (SELECT FROM public.core_courserelease newer
                             WHERE newer.placement_id=rel.placement_id AND newer.number>rel.number) AS is_current
      ) use_state
     WHERE i.document_id=document_key_used AND (
         use_state.is_current OR rel.id=held_release
         OR EXISTS (SELECT FROM public.core_scheduledcourse d WHERE d.starting_release_id=rel.id
                    AND (d.delivery_mode='EDUCATOR_LED' OR (d.release_policy='PINNED' AND d.opens_on IS NULL))
                    AND (d.ends_at IS NULL OR d.ends_at>at_time))
     )
     ORDER BY use_state.is_current DESC, rel.id LIMIT 1;
    RETURN prefix || reason;
END;
$use$;
"""


class Migration(migrations.Migration):
    dependencies = [("core", "0167_course_places")]
    operations = [migrations.RunSQL(ARCHIVE_REASON)]

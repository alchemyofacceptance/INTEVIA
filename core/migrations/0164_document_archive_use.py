"""Protect whole Library documents used by releases, classes and live learners."""

from django.db import migrations

from ._education_authority import SQL as AUTHORITY

GUARDS = r"""
CREATE FUNCTION public.education_reading_archive_reason(p_resource bigint, p_deprecate boolean DEFAULT false) RETURNS text
LANGUAGE sql VOLATILE SET search_path = pg_catalog AS $use$
    WITH cut AS MATERIALIZED (
        SELECT public.intevia_clock_statement() AS at_time,
               CASE WHEN p_deprecate THEN 'deprecated' ELSE 'archived' END AS action_word
    )
    SELECT 'This document cannot be ' || cut.action_word || ' yet. ' || COALESCE(
      (SELECT 'It is on the reading list of a class of ' || v.course_name ||
              '. The class''s Educator can remove it from the list.'
         FROM public.core_deliveryreadingitem i
         JOIN public.core_deliveryreading r ON r.id=i.revision_id
         JOIN public.core_scheduledcourse d ON d.id=r.delivery_id
         JOIN public.core_courserelease rel ON rel.id=d.starting_release_id
         JOIN public.core_courseversion v ON v.id=rel.definition_id
        WHERE i.document_id=doc.document_key AND NOT r.personal
          AND (d.ends_at IS NULL OR d.ends_at>cut.at_time)
          AND NOT EXISTS (SELECT FROM public.core_deliveryreading child WHERE child.predecessor_id=r.id)
        ORDER BY d.id LIMIT 1),
      (SELECT 'A learner enrolled on ' || v.course_name ||
              ' has it on their reading list. It can be ' || cut.action_word || ' when their enrolment ends.'
         FROM public.core_deliveryreadingitem i
         JOIN public.core_courseenrolment e ON e.reading_revision_id=i.revision_id
         JOIN public.core_courserelease rel ON rel.id=e.accepted_release_id
         JOIN public.core_courseversion v ON v.id=rel.definition_id
        WHERE i.document_id=doc.document_key AND e.ended_at IS NULL
        ORDER BY e.id LIMIT 1),
      (SELECT CASE WHEN use_state.is_current THEN
                  'It is on the reading list of ' || v.course_name ||
                  '. Remove it from the Course''s reading list and issue a new release first.'
              ELSE
                  'A class or learner is still on release ' || rel.number || ' of ' ||
                  v.course_name || ', which lists it.'
              END
         FROM public.core_coursecollectionitem i
         JOIN public.core_courserelease rel ON rel.collection_id=i.revision_id
         JOIN public.core_courseversion v ON v.id=rel.definition_id
         CROSS JOIN LATERAL (
             SELECT NOT EXISTS (SELECT FROM public.core_courseremoval gone WHERE gone.placement_id=rel.placement_id)
                AND NOT EXISTS (SELECT FROM public.core_courserelease newer
                                WHERE newer.placement_id=rel.placement_id AND newer.number>rel.number) AS is_current
         ) use_state
        WHERE i.document_id=doc.document_key AND (
          use_state.is_current
          OR EXISTS (SELECT FROM public.core_scheduledcourse d WHERE d.starting_release_id=rel.id
                     AND (d.delivery_mode='EDUCATOR_LED' OR d.release_policy='PINNED')
                     AND (d.ends_at IS NULL OR d.ends_at>cut.at_time))
          OR EXISTS (SELECT FROM public.core_courseenrolment e
                     WHERE e.accepted_release_id=rel.id AND e.ended_at IS NULL)
        )
        ORDER BY use_state.is_current DESC, rel.id LIMIT 1)
    )
    FROM public.core_librarydocument doc CROSS JOIN cut WHERE doc.resource_id=p_resource
$use$;

CREATE FUNCTION public.education_check_reading_archive() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog AS $guard$
DECLARE
    resource_pk bigint;
    deprecating boolean;
    reason text;
BEGIN
    IF TG_TABLE_NAME='core_libraryresource' THEN
        resource_pk := NEW.id;
        deprecating := NEW.state='deprecated' AND NEW.archived_at IS NULL;
    ELSE
        resource_pk := NEW.resource_id;
        deprecating := NEW.to_state<>'archived' AND NEW.command<>'archive_library_resource';
    END IF;
    PERFORM 1 FROM public.core_libraryresource WHERE id=resource_pk FOR UPDATE;
    reason := public.education_reading_archive_reason(resource_pk, deprecating);
    IF reason IS NOT NULL THEN
        RAISE EXCEPTION USING MESSAGE=reason, ERRCODE='23514', CONSTRAINT='education_document_in_use';
    END IF;
    RETURN NEW;
END;
$guard$;

CREATE TRIGGER education_resource_archive BEFORE UPDATE OF state, archived_at ON public.core_libraryresource
FOR EACH ROW WHEN (NEW.state IN ('deprecated','archived') OR NEW.archived_at IS NOT NULL)
EXECUTE FUNCTION public.education_check_reading_archive();
CREATE TRIGGER education_transition_archive BEFORE INSERT ON public.core_libraryresourcetransition
FOR EACH ROW WHEN (NEW.to_state IN ('deprecated','archived')
                   OR NEW.command IN ('deprecate_library_resource','archive_library_resource'))
EXECUTE FUNCTION public.education_check_reading_archive();

-- Serialize new uses with the archive row lock, including direct writes outside the services.
CREATE FUNCTION public.education_lock_reading_use() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog AS $lock$
DECLARE
    held record;
BEGIN
    IF TG_TABLE_NAME='core_courserelease' THEN
        FOR held IN
            SELECT res.state, res.archived_at FROM public.core_coursecollectionitem item
            JOIN public.core_librarydocument doc ON doc.document_key=item.document_id
            JOIN public.core_libraryresource res ON res.id=doc.resource_id
            WHERE item.revision_id=NEW.collection_id ORDER BY res.id FOR UPDATE OF res
        LOOP
            IF held.state='archived' OR held.archived_at IS NOT NULL THEN
                RAISE EXCEPTION 'An archived document cannot enter a new release.'
                    USING ERRCODE='23514', CONSTRAINT='education_archived_reading';
            ELSIF held.state='deprecated' THEN
                RAISE EXCEPTION 'A deprecated document cannot enter a new release.'
                    USING ERRCODE='23514', CONSTRAINT='education_archived_reading';
            END IF;
        END LOOP;
    ELSE
        -- An unchanged assignment may have been archived before this migration (HD2).
        IF EXISTS (
            SELECT FROM public.core_deliveryreading rev
            JOIN public.core_deliveryreadingitem kept ON kept.revision_id=rev.predecessor_id
            WHERE rev.id=NEW.revision_id AND NOT rev.personal AND kept.document_id=NEW.document_id
              AND kept.publication_number=NEW.publication_number
              AND kept.session_id IS NOT DISTINCT FROM NEW.session_id
              AND kept.level=NEW.level AND kept.declarations=NEW.declarations
        ) THEN
            RETURN NEW;
        END IF;
        SELECT res.state, res.archived_at INTO held FROM public.core_libraryresource res
        JOIN public.core_librarydocument doc ON doc.resource_id=res.id
        WHERE doc.document_key=NEW.document_id FOR UPDATE OF res;
        IF held.state='archived' OR held.archived_at IS NOT NULL THEN
            RAISE EXCEPTION 'An archived document cannot enter a new reading list.'
                USING ERRCODE='23514', CONSTRAINT='education_archived_reading';
        ELSIF held.state='deprecated' THEN
            RAISE EXCEPTION 'A deprecated document cannot enter a new reading list.'
                USING ERRCODE='23514', CONSTRAINT='education_archived_reading';
        END IF;
    END IF;
    RETURN NEW;
END;
$lock$;

-- A collection can be completed after its release header in the same transaction.
CREATE CONSTRAINT TRIGGER education_release_reading_use AFTER INSERT ON public.core_courserelease
DEFERRABLE INITIALLY DEFERRED
FOR EACH ROW EXECUTE FUNCTION public.education_lock_reading_use();
CREATE TRIGGER education_reading_item_use AFTER INSERT ON public.core_deliveryreadingitem
FOR EACH ROW EXECUTE FUNCTION public.education_lock_reading_use();
"""


class Migration(migrations.Migration):
    dependencies = [("core", "0163_scheduled_course_enrolment")]
    operations = [migrations.RunSQL(GUARDS), migrations.RunSQL(AUTHORITY)]

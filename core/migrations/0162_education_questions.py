"""A question author may post only to the bound Coordination thread."""

from django.db import migrations

from core.migrations._c500_rule_edits import edit_rules


SQL = """
CREATE TABLE public.core_educationquestion (
 thread uuid PRIMARY KEY REFERENCES public.core_discthread DEFERRABLE INITIALLY DEFERRED,
 opening uuid UNIQUE NOT NULL REFERENCES public.core_discpostact DEFERRABLE INITIALLY DEFERRED,
 category uuid NOT NULL REFERENCES public.core_disccategory,
 asker bigint NOT NULL REFERENCES public.core_identity,
 course uuid NOT NULL, session_version uuid, release_ref uuid,
 about_label text NOT NULL, usage_bytes bigint,
 CHECK ((session_version IS NULL) = (usage_bytes IS NOT NULL)),
 CHECK (thread <> opening)
);
-- No capability via PUBLIC. Runtime needs SELECT and INSERT, never ownership.
REVOKE ALL ON public.core_educationquestion FROM PUBLIC;

-- Freeze the place, visibility and usage predicates at the 0162 contract.
-- The ordinary audience and native receipt checks remain in DISCUSSION.
CREATE FUNCTION public.edu_question_target(q public.core_educationquestion, stamp timestamptz)
RETURNS boolean LANGUAGE sql STABLE SET search_path = pg_catalog, public AS $$
 WITH target AS (
   SELECT lo.id AS org, lo.organism_id, lo.platform_root, p.id AS place,
          h.owner_id, b.circle_id, c.circle_uuid
     FROM public.disc_categories cat
     JOIN public.core_discboard b ON b.board_uuid=cat.board_uuid
     JOIN public.core_livingorganism lo ON lo.id=b.organism_id
     JOIN public.core_curriculum a ON a.organisation_id=lo.id
     JOIN LATERAL (SELECT * FROM public.core_curriculumversion v
                    WHERE v.curriculum_id=a.id ORDER BY v.number DESC LIMIT 1) h ON true
     JOIN public.core_circle c ON c.id=h.owner_id AND c.parent_organism_id=lo.id
     JOIN public.core_curriculumcourse e ON e.revision_id=h.id
     JOIN public.core_courseplacement p ON p.id=e.placement_id
     JOIN public.core_course co ON co.id=p.course_id
     JOIN public.core_curriculumversion i ON i.id=p.introduced_in_id AND i.curriculum_id=a.id
    WHERE co.course_id=q.course AND cat.category_uuid=q.category
      AND cat.functional_code='COORDINATION' AND cat.access_level='COORDINATORS' AND NOT cat.retired
      AND public.disc_member_state(lo.id,q.asker,stamp)='ACTIVE'
      AND public.s015_fold_effective_state('core_livingorganism',lo.id,stamp,stamp)='ACTIVE'
      AND public.s015_fold_effective_state('core_circle',c.id,stamp,stamp)='ACTIVE'
      AND NOT EXISTS (SELECT FROM public.core_courseremoval r WHERE r.placement_id=p.id)
 ), places AS (
    SELECT c.id AS circle_id FROM target t
      JOIN public.core_circle c ON c.parent_organism_id=t.org
      JOIN public.core_circleparticipation p ON p.circle_id=c.id
      JOIN public.core_organismmembership m ON m.id=p.membership_id AND m.living_organism_id=t.org
     WHERE m.identity_id=q.asker AND m.state='ACTIVE'
       AND public.s015_fold_effective_state('core_circle',c.id,stamp,stamp)='ACTIVE'
       AND public.s015_fold_effective_state('core_organismmembership',m.id,stamp,stamp)='ACTIVE'
       AND p.effective_at<=stamp AND p.received_at<=stamp AND p.recorded_at<=stamp
       AND NOT EXISTS (SELECT FROM public.core_circleparticipationend x WHERE x.participation_id=p.id
           AND x.effective_at<=stamp AND x.received_at<=stamp AND x.recorded_at<=stamp)
 ), retained AS (
    SELECT t.place, a.id, a.reference, a.source_bytes, s.id AS session_id FROM target t
      JOIN public.core_coursesession s ON s.placement_id=t.place
      JOIN public.core_sessionact a ON a.session_id=s.id AND a.kind='SAVE'
      JOIN public.core_sessionbody d ON d.version_id=a.id
 )
 SELECT EXISTS (SELECT FROM target t WHERE
   CASE WHEN q.release_ref IS NULL THEN EXISTS (SELECT FROM places WHERE circle_id=t.owner_id)
   ELSE EXISTS (
     SELECT FROM public.core_courserelease r WHERE r.reference=q.release_ref AND r.placement_id=t.place
      AND (q.session_version IS NULL OR EXISTS (
         SELECT FROM public.core_coursereleaseitem i JOIN retained d ON d.id=i.version_id
         WHERE i.release_id=r.id AND i.session_id=d.session_id AND d.reference=q.session_version))
      AND (EXISTS (SELECT FROM places WHERE circle_id=t.owner_id) OR
        (public.s015_entitlement_effective(t.organism_id,'COURSE_MEMBER_VISIBILITY',stamp)
         AND EXISTS (SELECT FROM public.edu_visibility_version(t.org,t.owner_id,stamp) v
           WHERE v.facts#>>'{domain_plan,choice}'='ON'
             AND v.execution_xid IS DISTINCT FROM pg_current_xact_id_if_assigned())))
   ) END
   AND CASE WHEN q.session_version IS NOT NULL THEN
     t.circle_id=t.owner_id
     AND public.disc_board_place_ok(t.org,t.owner_id,q.asker,stamp)
     AND EXISTS (SELECT FROM retained d WHERE d.reference=q.session_version)
   ELSE
     t.circle_id IS NULL AND (public.circle_lo_office(t.org,q.asker,stamp,stamp) IS NOT NULL OR
       EXISTS (SELECT FROM public.core_curriculum a
         JOIN LATERAL (SELECT owner_id FROM public.core_curriculumversion v
           WHERE v.curriculum_id=a.id ORDER BY v.number DESC LIMIT 1) h ON true
         JOIN places p ON p.circle_id=h.owner_id WHERE a.organisation_id=t.org))
     AND q.usage_bytes = (coalesce((SELECT sum(source_bytes) FROM retained),0)
        + coalesce((SELECT sum(octet_length(convert_to(v.course_name,'UTF8'))::bigint
          + octet_length(convert_to(v.course_description,'UTF8'))
          + octet_length(convert_to(v.course_learning_objectives,'UTF8'))
          + octet_length(convert_to(d.audience,'UTF8')))
          FROM public.core_courseversiondetail d JOIN public.core_courseversion v ON v.id=d.version_id
          WHERE d.placement_id=t.place),0))
     AND q.usage_bytes > CASE WHEN t.platform_root THEN 25000000 ELSE 1000000 END
   END)
$$;

CREATE FUNCTION public.edu_question_guard() RETURNS trigger LANGUAGE plpgsql
 SET search_path = pg_catalog, public AS $$
BEGIN
 IF TG_OP <> 'INSERT' OR NOT EXISTS (
    SELECT FROM public.discp_threads t JOIN public.disc_categories c USING(category_uuid)
    JOIN public.core_discboard b ON b.board_uuid=t.board_uuid
    JOIN public.core_discpostact a ON a.act_uuid=t.creation_act
    WHERE t.thread_uuid=NEW.thread AND t.creation_act=NEW.opening AND t.actor_id=NEW.asker
      AND t.category_uuid=NEW.category AND c.functional_code='COORDINATION'
      AND c.access_level='COORDINATORS' AND t.topic_type='QUESTION'
      AND a.execution_xid=pg_current_xact_id() AND a.operation='START'
      AND public.edu_question_target(NEW::public.core_educationquestion,a.effective_at)
      AND (b.circle_id IS NULL)=(NEW.session_version IS NULL)
 ) THEN RAISE EXCEPTION 'DISC_UNAVAILABLE' USING ERRCODE='23514'; END IF;
 RETURN NULL;
END $$;
CREATE CONSTRAINT TRIGGER education_question_guard AFTER INSERT OR UPDATE OR DELETE
 ON public.core_educationquestion DEFERRABLE INITIALLY DEFERRED
 FOR EACH ROW EXECUTE FUNCTION public.edu_question_guard();

CREATE FUNCTION public.edu_asker(p jsonb, person bigint, cut timestamptz)
 RETURNS boolean LANGUAGE sql STABLE SET search_path = pg_catalog, public AS $$
 SELECT EXISTS (
   SELECT FROM public.core_educationquestion q
   JOIN public.disc_categories c ON c.category_uuid=q.category
   JOIN public.core_discboard b ON b.board_uuid=c.board_uuid
   WHERE q.thread::text=p->>'thread' AND q.asker=person AND q.category::text=p->>'category'
    AND b.board_uuid::text=p->>'board' AND c.functional_code='COORDINATION'
    AND c.access_level='COORDINATORS' AND NOT c.retired
    AND public.disc_member_state(b.organism_id,person,cut)='ACTIVE'
    AND (p->>'quote') IS NULL
    AND ((p->>'operation'='START' AND p->>'type'='QUESTION' AND p->>'request'=q.opening::text
         AND public.edu_question_target(q,cut))
      OR (p->>'operation' IN ('REPLY','EDIT') AND EXISTS (
       SELECT FROM public.core_discthread t WHERE t.thread_uuid=q.thread AND t.creation_act=q.opening
         AND t.category_uuid=q.category
         AND (p->>'operation'='REPLY' OR EXISTS (
           SELECT FROM public.discp_posts own
            WHERE own.thread_uuid=q.thread AND own.post_uuid::text=p->>'post'
              AND own.author_id=person AND cut < own.effective_at + interval '15 minutes'
              AND cut >= own.effective_at
         )))))
 )
$$;
"""


# Source 0073 + 0119 and executor 0100 + 0110, both with the forward 0138 edits.
SOURCE = "public.disc_audience(v_board.organism_id,v_board.circle_id,p_person,v_category.access_level,p_cut)"
EXECUTE = "public.disc_audience(v_board.organism_id,v_board.circle_id,p_actor,c.access_level,v_stamp)"
RULES = (
    ("public.discp_source(jsonb,bigint,timestamptz)",
     "8bb015f6dc4fcd497d73d4c1a9dc6c303bcacee7a8db74185a018c90eb2e36b2", SOURCE,
     "(" + SOURCE + " OR public.edu_asker(p_payload,p_person,p_cut))"),
    ("public.discp_execute(jsonb,text,bigint,bigint,timestamptz)",
     "442bd44f457ae8bbe9cf1e69ed33b7700ae8a269393bcddf2342675a0056b1a5", EXECUTE,
     "(" + EXECUTE + " OR public.edu_asker(p_payload,p_actor,v_stamp))"),
)


def install(apps, editor):
    editor.execute(SQL, params=None)
    edit_rules(editor, RULES, forward=True)


class Migration(migrations.Migration):
    dependencies = [("core", "0161_circle_course_visibility")]
    operations = [migrations.RunPython(install)]

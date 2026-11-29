"""Bind independently proposed words to their source, separating the proposer from the writer."""
from importlib import import_module

from django.db import migrations
from core.migrations._clock_conversion import swap

division = import_module("core.migrations.0127_divide_bundle")
clarity = import_module("core.migrations.0126_pair_clarity")
dispatch = import_module("core.migrations.0125_typed_mandates")


FORWARD = """
CREATE TABLE public.core_c500alternative (
 request_uuid uuid PRIMARY KEY, source_child uuid NOT NULL REFERENCES public.core_discthread,
 child uuid NOT NULL UNIQUE REFERENCES public.core_discthread, proposer bigint NOT NULL REFERENCES public.core_identity,
 actor_epoch bigint NOT NULL, changed_words text, declaration text, base_is_law boolean NOT NULL,
 CHECK(child<>source_child AND (changed_words IS NULL OR btrim(changed_words)<>''))
);
CREATE VIEW public.c500_independent_words AS
 WITH entries AS (
   SELECT d.child,d.child AS source_child,d.parent,d.pair,d.purpose,NULL::bigint AS proposer,
          NULL::uuid AS alternative,NULL::text AS changed_words,false AS base_is_law FROM public.c500_divided_parts d
   UNION ALL
   SELECT a.child,d.child,d.parent,d.pair,d.purpose,a.proposer,a.request_uuid,a.changed_words,a.base_is_law
   FROM public.core_c500alternative a JOIN public.c500_divided_parts d ON d.child=a.source_child
 ), origin AS (
   SELECT e.*,v.board_uuid,v.organism_id,v.binding_id,v.head_id,v.text_basis_id,
          CASE WHEN e.purpose='POLICY' THEN v.policy_author ELSE v.payment_author END AS original_author,
          CASE WHEN e.purpose='POLICY' THEN v.policy_version ELSE v.payment_version END AS source_version,
          CASE WHEN e.purpose='POLICY' THEN v.policy_words ELSE v.payment_words END AS original_words,
          CASE WHEN e.purpose='PAYMENT' THEN ARRAY[v.payment_author]
               WHEN e.base_is_law THEN m.author_ids ELSE v.author_ids END AS prior_authors
   FROM entries e JOIN public.c500_version_words v ON v.thread_uuid=e.parent AND v.pair=e.pair
   JOIN public.core_libpolicyversion m ON m.version_id=v.text_basis_id
 )
 SELECT child,source_child,parent,pair,purpose,organism_id,board_uuid,binding_id,head_id,text_basis_id,
    coalesce(proposer,original_author) AS proposer,original_author,source_version,
    CASE WHEN changed_words IS NULL THEN source_version ELSE alternative END AS version,
    coalesce(changed_words,original_words) AS wording,
    CASE WHEN changed_words IS NULL THEN prior_authors
         ELSE ARRAY(SELECT DISTINCT id FROM unnest(prior_authors||ARRAY[proposer]) id ORDER BY id) END AS credits,
    alternative FROM origin;

CREATE FUNCTION public.c500_independent_eligible(p_child uuid,p_person bigint,p_cut timestamptz)
RETURNS boolean LANGUAGE sql STABLE AS $$
 SELECT EXISTS(SELECT FROM public.c500_independent_words i
   JOIN public.discp_threads t ON t.thread_uuid=i.child
   JOIN public.discp_posts p ON p.thread_uuid=i.child AND p.post_number=1
   JOIN public.disc_categories c ON c.category_uuid=t.category_uuid
   JOIN public.core_discboard b ON b.board_uuid=i.board_uuid
   WHERE i.child=p_child AND NOT t.closed AND NOT p.author_hidden AND NOT p.coordinator_hidden AND NOT c.retired
     AND public.disc_member_state(i.organism_id,p_person,p_cut)='ACTIVE'
     AND public.disc_audience(i.organism_id,b.circle_id,p_person,c.access_level,p_cut)
     AND EXISTS(SELECT FROM jsonb_array_elements(public.cq_roster(i.board_uuid,i.child,p_cut)) m
                WHERE m->>'person'=p_person::text))
$$;
CREATE FUNCTION public.c500_original_released(p_child uuid,p_person bigint) RETURNS boolean LANGUAGE sql STABLE AS $$
 SELECT EXISTS(SELECT FROM public.c500_independent_words i JOIN public.discp_posts first
   ON first.thread_uuid=i.parent AND first.post_number=1
   WHERE i.child=p_child AND (i.purpose='PAYMENT' OR i.original_author=p_person
     OR (NOT first.coordinator_hidden AND NOT first.author_hidden AND EXISTS
         (SELECT FROM public.core_cqact a WHERE a.thread_uuid=i.parent AND a.operation='INITIATE'))))
$$;
CREATE FUNCTION public.c500_alternative_check() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE origin public.c500_independent_words; basis text; cut timestamptz;
BEGIN
 SELECT * INTO STRICT origin FROM public.c500_independent_words WHERE child=NEW.source_child AND alternative IS NULL;
 PERFORM public.s015_lock_organisms(ARRAY[o.organism_id]) FROM public.core_livingorganism o WHERE o.id=origin.organism_id;
 cut:=public.intevia_clock_statement();
 IF NOT public.c500_independent_eligible(NEW.source_child,NEW.proposer,cut)
    OR NOT EXISTS (SELECT FROM public.core_discthread t
       JOIN public.core_discthread source ON source.thread_uuid=origin.child AND t.category_uuid=source.category_uuid
       JOIN public.core_discpostact a ON a.act_uuid=t.creation_act
       JOIN public.discp_posts p ON p.thread_uuid=t.thread_uuid AND p.post_number=1
       JOIN public.core_discbody b ON b.version_uuid=p.version_uuid
       WHERE t.thread_uuid=NEW.child AND t.topic_type='SUGGESTION' AND a.actor_id=NEW.proposer
       AND a.actor_epoch=NEW.actor_epoch AND a.operation='START' AND a.execution_xid=pg_current_xact_id()
       AND p.version_number=1 AND b.markdown='I suggest that the Board considers this part separately.')
    OR EXISTS(SELECT FROM public.c500_independent_words WHERE child=NEW.child)
    OR EXISTS(SELECT FROM public.core_cqact WHERE thread_uuid=NEW.child)
    OR EXISTS(SELECT FROM public.core_c500bundle WHERE thread_uuid=NEW.child)
    OR EXISTS(SELECT FROM public.core_policyproposalstart WHERE thread_uuid=NEW.child)
    OR (origin.purpose='POLICY' AND NOT public.c500_revision_current(origin.organism_id,
       ROW('REVISION',origin.binding_id,origin.head_id,origin.text_basis_id)::public.c500_basis,cut))
    OR (NOT NEW.base_is_law AND NOT public.c500_original_released(origin.child,NEW.proposer))
 THEN RAISE EXCEPTION 'C500_INDEPENDENT' USING ERRCODE='23514'; END IF;
 IF NEW.base_is_law THEN
   IF origin.purpose<>'POLICY' OR NEW.changed_words IS NULL
      OR public.c500_original_released(origin.child,NEW.proposer) THEN
     RAISE EXCEPTION 'C500_BASIS' USING ERRCODE='23514'; END IF;
   SELECT content INTO STRICT basis FROM public.core_libraryresourceversion WHERE id=origin.text_basis_id;
 ELSE basis:=origin.wording; END IF;
 IF (NEW.changed_words IS NOT NULL AND NEW.changed_words=basis)
    OR NEW.declaration IS DISTINCT FROM (CASE WHEN NEW.changed_words IS NOT NULL AND origin.purpose='POLICY'
       THEN 'I wrote the changes shown here. The contributor list above is complete.'::text END)
 THEN RAISE EXCEPTION 'C500_SIGNATURE' USING ERRCODE='23514'; END IF;
 RETURN NEW;
END $$;
CREATE TRIGGER c500_verify BEFORE INSERT ON public.core_c500alternative FOR EACH ROW EXECUTE FUNCTION public.c500_alternative_check();
CREATE TRIGGER c500_keep BEFORE UPDATE OR DELETE ON public.core_c500alternative FOR EACH ROW EXECUTE FUNCTION public.s015_refuse_row_mutation();
CREATE TRIGGER c500_keep_all BEFORE TRUNCATE ON public.core_c500alternative FOR EACH STATEMENT EXECUTE FUNCTION public.s015_refuse_row_mutation();

CREATE FUNCTION public.c500_independent_proposer(p_thread uuid,p_original bigint)
RETURNS bigint LANGUAGE sql STABLE AS $$
 SELECT coalesce((SELECT proposer FROM public.c500_independent_words WHERE child=p_thread),p_original)
$$;
CREATE FUNCTION public.c500_independent_lineage(p_thread uuid) RETURNS jsonb LANGUAGE sql STABLE AS $$
 SELECT jsonb_build_object('parent',parent,'source',source_child,'pair',pair,'purpose',purpose,'intent',parent,
     'version',version,'original_version',source_version,'proposer',proposer,'credits',credits,
     'words_sha256',encode(sha256(convert_to(wording,'UTF8')),'hex'))
 FROM public.c500_independent_words WHERE child=p_thread
$$;
CREATE FUNCTION public.c500_distinct_origin() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 IF EXISTS(SELECT FROM public.c500_independent_words i WHERE i.child=NEW.thread_uuid)
    OR EXISTS(SELECT FROM public.core_c500bundle b WHERE b.thread_uuid=NEW.thread_uuid)
 THEN RAISE EXCEPTION 'C500_ORIGIN' USING ERRCODE='23514'; END IF;
 RETURN NEW;
END $$;
CREATE TRIGGER c500_distinct_origin BEFORE INSERT ON public.core_policyproposalstart FOR EACH ROW
 EXECUTE FUNCTION public.c500_distinct_origin();
CREATE FUNCTION public.c500_keep_independent_opening() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 IF EXISTS(SELECT FROM public.core_discpost p JOIN public.c500_independent_words i ON i.child=p.thread_uuid
   WHERE p.post_uuid::text=NEW.payload->>'post' AND p.post_number=1)
 THEN PERFORM public.cq_refuse('CQ_VOTE_LOCKED'); END IF;
 RETURN NEW;
END $$;
CREATE TRIGGER c500_independent_wording BEFORE INSERT ON public.core_discpostact FOR EACH ROW
 WHEN (NEW.operation='EDIT') EXECUTE FUNCTION public.c500_keep_independent_opening();
"""

def function(sql, name):
    start = sql.index("CREATE FUNCTION public." + name + "(")
    return sql[start:sql.index("END $$;",start)+7].replace("CREATE FUNCTION","CREATE OR REPLACE FUNCTION",1)


floor = function(division.FORWARD,"c500_division_floor")
formation = function(division.FORWARD,"c500_divided_formation")
mandates = dispatch.FORWARD.split("DROP TRIGGER",1)[0].strip().replace("CREATE VIEW","CREATE OR REPLACE VIEW")
extended = mandates.rstrip(";")+"""
 UNION ALL SELECT i.child,i.organism_id,i.board_uuid,i.binding_id,i.head_id,i.text_basis_id,
 jsonb_build_object('kind','PUBLISH_AND_ADOPT_POLICY','topic',i.child,'policy',i.version,
 'policy_hash',encode(sha256(convert_to(i.wording,'UTF8')),'hex'),'division',public.c500_independent_lineage(i.child))
 FROM public.c500_independent_words i WHERE i.purpose='POLICY';"""
old_dispatch = clarity.BASE.replace("     IF a.operation='SETTLE'",clarity.FREEZE+"     IF a.operation='SETTLE'")
payment_guard = """
 IF EXISTS(SELECT FROM public.c500_independent_words i WHERE i.child=a.thread_uuid AND i.purpose='PAYMENT') THEN
   IF a.operation='INITIATE' AND (a.request ? 'attachment' OR a.request ? 'referral_result'
        OR a.request->>'previous_thread' IS NOT NULL)
   THEN PERFORM public.cq_refuse('CQ_ATTACHMENT'); END IF;
   RETURN public.c500_legacy_attachment_facts(a,p_cut) ||
     jsonb_build_object('independent_payment',public.c500_independent_lineage(a.thread_uuid));
 END IF;
"""
new_dispatch = old_dispatch.replace("BEGIN\n", "BEGIN\n"+payment_guard,1)
forward_rules = (floor.replace("   OR EXISTS(SELECT FROM public.c500_divided_parts d WHERE d.child=NEW.thread_uuid)\n","")
                 +formation.replace("public.c500_divided_parts","public.c500_independent_words")+extended+new_dispatch)


def qualified_bodies():
    for signature, _, before in clarity.qualified_bodies():
        phase = signature == clarity.prior.BR2.PHASE
        target = "SELECT * INTO " + ("STRICT " if phase else "") + "v_first FROM public.discp_posts WHERE thread_uuid=p_thread AND post_number=1;"
        if before.count(target)!=1:
            raise RuntimeError("Independent Suggestion author predecessor differs in "+signature)
        addition = "\n   v_first.author_id:=public.c500_independent_proposer(p_thread,v_first.author_id);"
        if not phase:
            addition += """
   IF p_op='INITIATE' AND EXISTS(SELECT FROM public.c500_independent_words WHERE child=p_thread)
     AND (p_person<>v_first.author_id OR NOT public.c500_independent_eligible(p_thread,p_person,p_cut))
   THEN PERFORM public.cq_refuse('CQ_INITIATOR'); END IF;"""
        yield signature,before,before.replace(target,target+addition)


def install(apps,schema_editor):
    with schema_editor.connection.cursor() as cursor:
        for sig,before,after in qualified_bodies():
            swap(cursor,sig,before,after)


def uninstall(apps,schema_editor):
    with schema_editor.connection.cursor() as cursor:
        for sig,before,after in reversed(list(qualified_bodies())):
            swap(cursor,sig,after,before)


class Migration(migrations.Migration):
    dependencies=[("core","0127_divide_bundle")]
    operations=[
        migrations.RunSQL(FORWARD,"""
         DROP TRIGGER c500_independent_wording ON public.core_discpostact;
         DROP TRIGGER c500_verify ON public.core_c500alternative;
         DROP TRIGGER c500_distinct_origin ON public.core_policyproposalstart;
         DROP FUNCTION public.c500_distinct_origin();
         DROP FUNCTION public.c500_keep_independent_opening(),public.c500_independent_lineage(uuid),
          public.c500_independent_proposer(uuid,bigint),public.c500_original_released(uuid,bigint),
          public.c500_independent_eligible(uuid,bigint,timestamptz),public.c500_alternative_check();
         DROP VIEW public.c500_independent_words;
         DROP TABLE public.core_c500alternative;"""),
        migrations.RunSQL(forward_rules,old_dispatch+mandates+formation+floor),
        migrations.RunPython(install,uninstall)]

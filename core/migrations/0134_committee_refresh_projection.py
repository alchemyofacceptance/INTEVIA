"""Share the installed committee selector and predict refusal at the decision cut."""
from django.db import migrations
from core.migrations._c500_rule_edits import edit_rules

SQL = """
CREATE FUNCTION public.cmt_refresh_targets(lo bigint,cut timestamptz,stamp timestamptz,forming uuid,terms uuid,
 circ bigint,rules_ boolean,gov boolean,member_ bigint,office_ bigint,work_ boolean,chair_ boolean,
 inherited_ boolean,reseat_ boolean,cascade_ boolean) RETURNS uuid[] LANGUAGE sql STABLE AS $$
 WITH RECURSIVE affected(binding) AS (SELECT m.binding FROM public.cmt_mandates m
 WHERE (m.organism_id=lo OR inherited_) AND m.effective_at<=cut AND m.recorded_at<=stamp
 AND (m.binding=forming OR m.mandate->'terms_effect'->>'binding_uuid'=terms::text OR m.circle_id=circ
 OR rules_ OR (gov AND member_ IS NULL)
 OR ((gov OR office_ IS NOT NULL) AND member_ IS NOT NULL AND EXISTS (
   SELECT FROM public.core_circleparticipation p WHERE p.circle_id=m.circle_id AND p.membership_id=member_
     AND p.effective_at<=cut AND NOT EXISTS(SELECT FROM public.core_circleparticipationend e
       WHERE e.participation_id=p.id AND e.effective_at<cut AND e.recorded_at<=stamp)))
 OR ((work_ OR chair_ OR office_ IS NOT NULL OR (gov AND member_ IS NOT NULL)) AND EXISTS (
   SELECT FROM public.core_cmtcustody w JOIN public.core_serviceactivity a ON a.id=w.activity
   WHERE w.board_circle IS NULL AND w.mandate=m.binding AND w.office IS NOT NULL AND a.state IN ('assigned','in_progress') AND w.effective_at<=cut
   AND (work_ OR chair_ OR w.office=office_ OR (gov AND member_=(SELECT a.membership_id
        FROM public.core_contextualroleassignment a WHERE a.id=w.office))) AND NOT EXISTS(
     SELECT FROM public.core_cmtcustody next_ WHERE next_.predecessor=w.receipt AND next_.effective_at<=cut))))
 AND ((reseat_ AND m.circle_id=circ) OR m.binding=forming OR NOT coalesce((SELECT g.unmet FROM public.core_cmtcomposition g
      WHERE g.mandate=m.binding AND g.requirement='MANDATE' AND g.effective_at<cut
      ORDER BY g.effective_at DESC,g.recorded_at DESC LIMIT 1),false)
 OR EXISTS (SELECT FROM public.core_cmtcustody w JOIN public.core_serviceactivity a ON a.id=w.activity
   WHERE w.mandate=m.binding AND w.board_circle IS NULL AND w.office IS NOT NULL AND w.effective_at<=cut
     AND a.state IN ('assigned','in_progress') AND NOT EXISTS (
       SELECT FROM public.core_cmtcustody next_ WHERE next_.predecessor=w.receipt)))
   UNION
   SELECT child.binding FROM affected parent JOIN public.cmt_mandates child
     ON child.mandate->>'delegating_parent'=parent.binding::text
   WHERE cascade_ AND child.effective_at<=cut AND child.recorded_at<=stamp

 ) SELECT array_agg(binding ORDER BY binding) FROM affected
$$;

-- A local Policy change can reach a Chair rule or a return-to-Chair clause.
-- Ending and adoption are distinct sources, but refresh the same mandate/cut only once.
CREATE FUNCTION public.c500_committee_impacts(p_prior uuid,p_words text,p_cut timestamptz,p_known timestamptz)
RETURNS TABLE(binding uuid, checks_chair boolean, checks_work boolean) LANGUAGE sql STABLE AS $$
 WITH local_policy AS (
   SELECT b.*,v.content FROM public.core_organismlawbinding b
   JOIN public.core_libraryresourceversion v ON v.id=b.version_id
   WHERE b.binding_uuid=p_prior AND b.scope_kind='LIVING_ORGANISM' AND b.law_class='POLICY'
 ), rules AS (
   SELECT b.organism_id,source.board_route AND jsonb_typeof(doc#>'{committees,chair_board_member}')='boolean' AS chair_rule,
     doc#>>'{committee_work,return_to}'='CHAIR' AS returns_work
   FROM local_policy b CROSS JOIN LATERAL (VALUES
     (public.elect_document(b.content),b.decision_route='CQ_GOVERNANCE_CIRCLE'),
     (public.elect_document(p_words),true)) source(doc,board_route)
 )
 SELECT item,bool_or(change.chair),bool_or(change.work) FROM rules r
 CROSS JOIN LATERAL (VALUES (r.chair_rule,false),(false,r.returns_work)) change(chair,work)
 CROSS JOIN LATERAL unnest(public.cmt_refresh_targets(
     r.organism_id,p_cut,p_known,NULL,NULL,NULL,change.chair,false,NULL,NULL,change.work,false,false,false,true)) item
 WHERE change.chair OR change.work GROUP BY item ORDER BY item
$$;

CREATE FUNCTION public.c500_committee_targets(p_prior uuid,p_words text,p_cut timestamptz,p_known timestamptz)
RETURNS SETOF uuid LANGUAGE sql STABLE AS $$
 SELECT binding FROM public.c500_committee_impacts(p_prior,p_words,p_cut,p_known)
$$;

CREATE FUNCTION public.c500_committee_refusal(p_prior uuid,p_words text,p_cut timestamptz,p_known timestamptz)
RETURNS text LANGUAGE plpgsql AS $$
DECLARE targets uuid[]; item uuid; owner bigint; mandate public.cmt_mandates; activity_id bigint; latest uuid;
BEGIN
 SELECT array_agg(t ORDER BY t) INTO targets FROM public.c500_committee_targets(p_prior,p_words,p_cut,p_known) t;
 IF targets IS NULL THEN RETURN NULL; END IF;
 SELECT organism_id INTO STRICT owner FROM public.core_organismlawbinding WHERE binding_uuid=p_prior;
 PERFORM id FROM public.core_livingorganism WHERE id=owner FOR UPDATE;
 IF p_cut>p_known THEN RETURN 'The committee refresh cannot be recorded at this date.'; END IF;
 FOREACH item IN ARRAY targets LOOP
   SELECT * INTO STRICT mandate FROM public.cmt_mandates WHERE binding=item;
   IF mandate.organism_id<>owner OR NOT EXISTS(SELECT FROM public.core_organismlawbinding basis
       WHERE basis.binding_uuid=(mandate.mandate#>>'{terms_effect,binding_uuid}')::uuid
         AND basis.organism_id=owner AND basis.law_class='TERMS_OF_REFERENCE') THEN
      RETURN 'The committee’s governing terms could not be established.'; END IF;
 END LOOP;
 -- The real custody guard locks this same activity before reading its predecessor.
 -- Decisions deriving a new head run under the owner lock; read again after taking the activity lock.
 FOR activity_id IN SELECT a.id FROM public.core_serviceactivity a WHERE a.state IN ('assigned','in_progress')
   AND EXISTS(SELECT FROM public.core_cmtcustody w WHERE w.mandate=ANY(targets) AND w.activity=a.id
     AND w.board_circle IS NULL AND w.office IS NOT NULL AND w.effective_at<=p_cut
     AND NOT EXISTS(SELECT FROM public.core_cmtcustody child WHERE child.predecessor=w.receipt))
   ORDER BY a.id FOR UPDATE OF a LOOP
   SELECT w.receipt INTO STRICT latest FROM public.core_cmtcustody w WHERE w.activity=activity_id
     ORDER BY w.effective_at DESC,w.recorded_at DESC LIMIT 1;
   IF EXISTS(SELECT FROM public.core_cmtcustody w WHERE w.activity=activity_id AND w.mandate=ANY(targets)
      AND w.board_circle IS NULL AND w.office IS NOT NULL AND w.effective_at<=p_cut AND w.receipt<>latest
      AND NOT EXISTS(SELECT FROM public.core_cmtcustody child WHERE child.predecessor=w.receipt)) THEN
     RETURN 'The committee work has a different current holder. Review the Policy again.'; END IF;
 END LOOP;
 RETURN NULL;
END $$;
"""

RULES = (
    ("public.cmt_changed()", "d4f7ff3824b08a3f62486bd5a1eea773706ec08a14be26315615a5ef9dd8e257", """ SELECT array_agg(m.binding) INTO targets FROM public.cmt_mandates m
 WHERE (m.organism_id=lo OR inherited_) AND m.effective_at<=cut AND m.recorded_at<=stamp
 AND (m.binding=forming OR m.mandate->'terms_effect'->>'binding_uuid'=terms::text OR m.circle_id=circ
 OR rules_ OR (gov AND member_ IS NULL)
 OR ((gov OR office_ IS NOT NULL) AND member_ IS NOT NULL AND EXISTS (
   SELECT FROM public.core_circleparticipation p WHERE p.circle_id=m.circle_id AND p.membership_id=member_
     AND p.effective_at<=cut AND NOT EXISTS(SELECT FROM public.core_circleparticipationend e
       WHERE e.participation_id=p.id AND e.effective_at<cut AND e.recorded_at<=stamp)))
 OR ((work_ OR chair_ OR office_ IS NOT NULL OR (gov AND member_ IS NOT NULL)) AND EXISTS (
   SELECT FROM public.core_cmtcustody w JOIN public.core_serviceactivity a ON a.id=w.activity
   WHERE w.board_circle IS NULL AND w.mandate=m.binding AND w.office IS NOT NULL AND a.state IN ('assigned','in_progress') AND w.effective_at<=cut
   AND (work_ OR chair_ OR w.office=office_ OR (gov AND member_=(SELECT a.membership_id
        FROM public.core_contextualroleassignment a WHERE a.id=w.office))) AND NOT EXISTS(
     SELECT FROM public.core_cmtcustody next_ WHERE next_.predecessor=w.receipt AND next_.effective_at<=cut))))
 AND ((reseat_ AND m.circle_id=circ) OR m.binding=forming OR NOT coalesce((SELECT g.unmet FROM public.core_cmtcomposition g
      WHERE g.mandate=m.binding AND g.requirement='MANDATE' AND g.effective_at<cut
      ORDER BY g.effective_at DESC,g.recorded_at DESC LIMIT 1),false)
 OR EXISTS (SELECT FROM public.core_cmtcustody w JOIN public.core_serviceactivity a ON a.id=w.activity
   WHERE w.mandate=m.binding AND w.board_circle IS NULL AND w.office IS NOT NULL AND w.effective_at<=cut
     AND a.state IN ('assigned','in_progress') AND NOT EXISTS (
       SELECT FROM public.core_cmtcustody next_ WHERE next_.predecessor=w.receipt)));
 IF targets IS NULL THEN RETURN NULL; END IF;
 WITH RECURSIVE affected(binding) AS (
   SELECT unnest(targets)
   UNION
   SELECT child.binding FROM affected parent JOIN public.cmt_mandates child
     ON child.mandate->>'delegating_parent'=parent.binding::text
   WHERE cascade_ AND child.effective_at<=cut AND child.recorded_at<=stamp
 ) SELECT jsonb_object_agg(jsonb_build_array(binding,cut)::text,true) INTO touches FROM affected;
""", """ targets:=public.cmt_refresh_targets(lo,cut,stamp,forming,terms,circ,rules_,gov,member_,office_,work_,chair_,inherited_,reseat_,cascade_);
 IF targets IS NULL THEN RETURN NULL; END IF;
 SELECT jsonb_object_agg(jsonb_build_array(k,cut)::text,true) INTO touches FROM unnest(targets) k;
"""),
    ("public.c500_law_plan(uuid,uuid,bigint,bigint,bigint,timestamptz,timestamptz,boolean,bigint)", "34f98272ae3ecac3085241874960b764ce04957aa0869a04e5bea163cd674c39", " RETURN lib||jsonb_build_object('version',p_version,'law',law);", """ IF NOT p_published THEN
    ref:=public.c500_committee_refusal(b.binding_uuid,signature->>'wording',p_cut,p_known);
    IF ref IS NOT NULL THEN RETURN jsonb_build_object('row','14','reason',ref); END IF;
 END IF;
 RETURN lib||jsonb_build_object('version',p_version,'law',law);"""),
)

def install(apps, editor):
    edit_rules(editor, RULES, forward=True)


def uninstall(apps, editor):
    edit_rules(editor, RULES, forward=False)


class Migration(migrations.Migration):
    dependencies = [("core","0133_recovery_and_paused_ballots")]
    operations = [migrations.RunSQL(SQL, """
        DROP FUNCTION public.c500_committee_refusal(uuid,text,timestamptz,timestamptz),
          public.c500_committee_targets(uuid,text,timestamptz,timestamptz),
          public.c500_committee_impacts(uuid,text,timestamptz,timestamptz),
          public.cmt_refresh_targets(bigint,timestamptz,timestamptz,uuid,uuid,bigint,boolean,boolean,bigint,bigint,boolean,boolean,boolean,boolean,boolean)
    """), migrations.RunPython(install, uninstall)]

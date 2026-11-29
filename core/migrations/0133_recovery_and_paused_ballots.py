"""FC-1 and FE-1 at the recorded organisation head, including rule-driven work."""
from django.db import migrations
from core.migrations._c500_rule_edits import edit_rules


SQL = """
CREATE FUNCTION public.c500_recovery_state(p_lo bigint) RETURNS text LANGUAGE sql STABLE AS $$
 SELECT CASE WHEN e.action IN ('WITHOUT_COORDINATOR','K2_DEACTIVATE') THEN 'PAUSED'
             WHEN e.action='K2_DISSOLVE' OR lo.state='CLOSED' THEN 'ENDED' ELSE 'OPEN' END
 FROM public.core_livingorganism lo JOIN public.core_livingorganismevent e ON e.id=lo.head_event_id
 WHERE lo.id=p_lo AND e.living_organism_id=lo.id
$$;
CREATE FUNCTION public.c500_governed_topic(t uuid) RETURNS boolean LANGUAGE sql STABLE AS $$
 SELECT EXISTS(SELECT FROM public.core_policyproposalstart WHERE thread_uuid=t)
     OR EXISTS(SELECT FROM public.core_c500bundle WHERE thread_uuid=t)
     OR EXISTS(SELECT FROM public.c500_divided_parts WHERE child=t)
     OR EXISTS(SELECT FROM public.core_c500alternative WHERE child=t)
$$;
-- New writes call after admission. A replay retrieved before INSERT remains a read.
CREATE FUNCTION public.c500_require_open(p_lo bigint) RETURNS void LANGUAGE plpgsql AS $$
DECLARE state_ text;
BEGIN
 PERFORM public.s015_lock_organisms(ARRAY[lo.organism_id]) FROM public.core_livingorganism lo WHERE lo.id=p_lo;
 state_:=public.c500_recovery_state(p_lo);
 IF state_ IS NULL OR state_='ENDED' THEN PERFORM public.cq_refuse('C500_ENDED'); END IF;
 IF state_='PAUSED' THEN PERFORM public.cq_refuse('C500_RECOVERY'); END IF;
END $$;

CREATE FUNCTION public.c500_guard_write() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE lo bigint; t uuid;
BEGIN
 CASE TG_TABLE_NAME
 WHEN 'core_heldpolicyproposal' THEN lo:=NEW.organism_id;
 WHEN 'core_policyproposalstart' THEN SELECT organism_id INTO STRICT lo FROM public.core_heldpolicyproposal WHERE request_uuid=NEW.proposal_id;
 WHEN 'core_c500bundle' THEN SELECT organism_id INTO STRICT lo FROM public.core_heldpolicyproposal WHERE request_uuid=NEW.policy_signature;
 WHEN 'core_policyproposalend' THEN t:=NEW.thread_uuid;
 WHEN 'core_c500edition' THEN t:=NEW.thread_uuid;
 WHEN 'core_c500division' THEN t:=NEW.parent;
 WHEN 'core_c500alternative' THEN t:=NEW.source_child;
 WHEN 'core_discpostact' THEN
   t:=(NEW.payload->>'thread')::uuid;
   IF NOT public.c500_governed_topic(t) THEN RETURN NEW; END IF;
 ELSE RAISE EXCEPTION 'Unregistered C1-500 write owner';
 END CASE;
 IF lo IS NULL THEN
   SELECT b.organism_id INTO STRICT lo FROM public.core_discthread topic
   JOIN public.disc_categories c ON c.category_uuid=topic.category_uuid
   JOIN public.core_discboard b ON b.board_uuid=c.board_uuid WHERE topic.thread_uuid=t;
 END IF;
 PERFORM public.c500_require_open(lo);
 RETURN NEW;
END $$;

-- Only an episode recorded after the ballot opened can close it on restoration.
-- Sequence, rather than a comparison of effective dates, also covers late discovery.
CREATE FUNCTION public.c500_pause_window(o public.core_cqact)
RETURNS TABLE(count_at timestamptz,resumed_at timestamptz) LANGUAGE sql STABLE AS $$
 SELECT least(lost.recorded_at,(o.facts->>'deadline')::timestamptz),restored.recorded_at
 FROM public.core_livingorganismevent opened
 CROSS JOIN LATERAL (SELECT e.sequence,e.recorded_at FROM public.core_livingorganismevent e
   WHERE e.living_organism_id=o.organism_id AND e.sequence>opened.sequence AND e.action='WITHOUT_COORDINATOR'
   ORDER BY e.sequence LIMIT 1) lost
 CROSS JOIN LATERAL (SELECT e.recorded_at FROM public.core_livingorganismevent e
   WHERE e.living_organism_id=o.organism_id AND e.sequence>lost.sequence AND e.action='K2_RESTORED'
   ORDER BY e.sequence LIMIT 1) restored
 WHERE opened.event_uuid=o.act_uuid AND opened.living_organism_id=o.organism_id
 AND public.c500_governed_topic(o.thread_uuid)
$$;
"""

TABLES = ("core_heldpolicyproposal","core_policyproposalstart","core_policyproposalend","core_c500bundle",
          "core_c500edition","core_c500division","core_c500alternative","core_discpostact")
INSTALL = SQL + "".join(
    f"CREATE TRIGGER zz_c500_recovery BEFORE INSERT ON public.{table} FOR EACH ROW EXECUTE FUNCTION public.c500_guard_write();\n"
    for table in TABLES
)
REMOVE = "".join(f"DROP TRIGGER zz_c500_recovery ON public.{table};\n" for table in reversed(TABLES)) + """
 DROP FUNCTION public.c500_pause_window(public.core_cqact),public.c500_guard_write(),
 public.c500_require_open(bigint),public.c500_governed_topic(uuid),public.c500_recovery_state(bigint);
"""
SOURCE = " IF NEW.operation='INITIATE' AND NEW.request#>>'{attachment,kind}'='BOARD_RESTORE'"
CLOSED = "   IF p_op<>'SETTLE' AND p_cut>=v_deadline THEN"
COUNT = "v_cut:=least(p_cut,v_deadline);"
CAN = " SELECT ((o.facts->>'event_kind'"
DUE = "CROSS JOIN LATERAL (SELECT CASE WHEN p_head='CLARITY' THEN h.response_deadline ELSE h.deadline END AS at) d"
RULES = (
 ("public.cq_input()", "e76e85a5e65c224b7144630c241b129b446b7e55c59e6027be1f3e33a856b40f", SOURCE, """
 IF public.c500_governed_topic(NEW.thread_uuid) OR NEW.request#>>'{attachment,kind}' IN ('PUBLISH_AND_ADOPT_POLICY','BUNDLED_BALLOT')
 THEN PERFORM public.c500_require_open(NEW.organism_id); END IF;
""" + SOURCE),
 ("public.cq_can_settle(uuid,timestamptz)", "264ee0c7eb59922a2ef4f5485be80583e5fe50becbc1d29850b9bebf3d04d02e", CAN, """ SELECT CASE
 WHEN public.c500_governed_topic(o.thread_uuid) AND public.c500_recovery_state(o.organism_id) IS DISTINCT FROM 'OPEN' THEN false
 WHEN EXISTS(SELECT FROM public.c500_pause_window(o) w WHERE w.resumed_at<=p_cut) THEN true
 ELSE ((o.facts->>'event_kind'""",
  (" FROM public.core_cqact o WHERE", " END FROM public.core_cqact o WHERE")),
 ("public.cq_ballot_facts(bigint,uuid,uuid,text,uuid,jsonb,bigint,timestamptz)", "3767a3312527528c33453605d32dde7fb247f1a1c882292ea62260b9208e3a73", CLOSED,
  """   IF p_op IN ('ANSWER','CONFLICT') AND EXISTS(SELECT FROM public.c500_pause_window(v_open) w WHERE w.resumed_at<=p_cut)
   THEN PERFORM public.cq_refuse('CQ_VOTE_CLOSED'); END IF;
""" + CLOSED,
  (COUNT, "v_cut:=least(p_cut,v_deadline,(SELECT w.count_at FROM public.c500_pause_window(v_open) w WHERE w.resumed_at<=p_cut));")),
 ("public.te_cq_due(bigint,timestamptz,text)", "702fcb1225aaad85bba7b1d777d0fbe04ad443765fc2628944450f699b950beb", DUE, """LEFT JOIN public.core_cqact opening ON opening.act_uuid=h.act_uuid AND p_head='VOTING'
 LEFT JOIN LATERAL public.c500_pause_window(opening) w ON w.resumed_at<=p_known
 CROSS JOIN LATERAL (SELECT CASE WHEN p_head='CLARITY' THEN h.response_deadline
    ELSE least(h.deadline,w.resumed_at) END AS at) d""",
  ("WHERE h.organism_id=p_lo", "WHERE (NOT public.c500_governed_topic(h.thread_uuid) OR public.c500_recovery_state(p_lo)='OPEN') AND h.organism_id=p_lo")),
)

def install(apps, editor):
    edit_rules(editor, RULES, forward=True)


def uninstall(apps, editor):
    edit_rules(editor, RULES, forward=False)


class Migration(migrations.Migration):
    dependencies = [("core","0132_policy_only_settlement")]
    operations = [migrations.RunSQL(INSTALL, REMOVE), migrations.RunPython(install, uninstall)]

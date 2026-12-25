"""The election rule a Board records: a term as a length, notice, and a citation that survives a new version.

Five installed rules change, each by anchored edits against its pinned text
(core/migrations/_c500_rule_edits.py). No table changes. Forward only.

elect_plan: a rule may give its term as {"months": n} and may carry "notice_days";
an office is accepted when its OFFICE_BASIS cites the provision, at whichever version
of the law is in force (Human Governor, 23 December 2026, direction 107). The entry may be
named with the provision alone, or with the provision and the office, so that several offices
one clause creates can share a law (direction 139). The rule may
stand in another document, such as a Bylaw, only while the law the office cites still
has a version in force: an office left citing a retired law is refused (direction 135).
elect_settlement: a term given as a length ends that many months after it starts.
cq_ballot_facts: voting does not open until the rule's notice has run since the call.
elect_recognition_facts: the same citation test as elect_plan, for recording who already holds an office.
elect_resignation_facts: a resignations clause may carry "notice_days" for a seat.
"""
from django.db import migrations

from core.migrations._c500_rule_edits import edit_rules

KEYS = " IF rule-ARRAY['place','body','type','nomination','counting','term']<>'{}'::jsonb THEN"
KEYS_NEW = " IF rule-ARRAY['place','body','type','nomination','counting','term','notice_days']<>'{}'::jsonb THEN"
CITED = """ AND v.provision_reference=spec->>'provision'
        AND v.provision_version=spec->>'version') THEN"""
# The law an office cites is the document its recorded version belongs to. It is in force while
# any version of that document is among the organisation's own laws at the cut.
IN_FORCE = """ OR EXISTS(SELECT FROM public.core_libraryresourceversion cited
          JOIN public.core_livingorganism own ON own.id=%s
          JOIN public.l_laws_at(own.organism_id,p_cut,p_cut) l ON l.resource=cited.resource_id AND NOT l.inherited
          WHERE cited.id::text=v.provision_version))"""
# One clause often creates several offices, and a law holds one entry under one name. So an entry may be
# named with the clause alone, as before, or with the clause and the office: "14 · CHAIR" (direction 139).
NAMED = "spec->>'provision' IN (v.provision_reference,v.provision_reference||' · '||(spec->>'place'))"
CITED_NEW = (" AND " + NAMED + "\n        AND (v.provision_version=spec->>'version'"
             + IN_FORCE % "p_lo" + ") THEN")
TERM = " IF rule ? 'term' AND rule->'term'<>'null'::jsonb THEN"
TERM_NEW = """ IF rule ? 'notice_days' AND (jsonb_typeof(rule->'notice_days')<>'number'
    OR rule->>'notice_days' !~ '^[0-9]{1,3}$') THEN
   RETURN jsonb_build_object('code','ELECT_METHOD_NOTICE','reason','Review the notice. Give it as a whole number of days.');
 END IF;
""" + TERM
DATES = "   IF (rule->'term')-ARRAY['start','end']<>'{}'"
DATES_NEW = """   IF rule->'term' ? 'months' THEN
     IF (rule->'term')-ARRAY['months']<>'{}' OR jsonb_typeof(rule->'term'->'months')<>'number'
        OR rule->'term'->>'months' !~ '^[1-9][0-9]{0,2}$' THEN
       RETURN jsonb_build_object('code','ELECT_METHOD_LENGTH','reason','Review the term. Give its length as a whole number of months.');
     END IF;
   ELSIF (rule->'term')-ARRAY['start','end']<>'{}'"""
PLAN = "   'term',rule->'term');"
PLAN_NEW = """   'term',rule->'term')||(CASE WHEN rule ? 'notice_days'
     THEN jsonb_build_object('notice_days',rule->'notice_days') ELSE '{}'::jsonb END);"""

END = "   'end',plan->'term'->'end','result',p_act.act_uuid),"
END_NEW = """   'end',coalesce(plan->'term'->'end',to_jsonb(greatest((plan->'term'->>'start')::timestamptz,p_cut)
      +make_interval(months=>(plan->'term'->>'months')::integer))),'result',p_act.act_uuid),"""

SLATE = "     slate:=public.elect_slate(p_thread,mandate,p_cut);"
SLATE_NEW = """     IF mandate ? 'notice_days' AND p_cut<(SELECT min(i.effective_at) FROM public.core_cqact i
        WHERE i.thread_uuid=p_thread AND i.operation='INITIATE')+make_interval(days=>(mandate->>'notice_days')::integer)
     THEN PERFORM public.cq_refuse('ELECT_NOTICE'); END IF;
""" + SLATE

CLAIMED = " AND v.provision_reference=claim->>'provision' AND v.provision_version=claim->>'version');"
CLAIMED_NEW = (" AND " + NAMED.replace("spec->>", "claim->>") + "\n       AND (v.provision_version=claim->>'version'"
               + IN_FORCE % "a.organism_id" + ");")

CLAUSE = "    AND rule_-ARRAY['place','effect','effective_at','handover']='{}'::jsonb THEN"
CLAUSE_NEW = """    AND rule_-ARRAY['place','effect','effective_at','handover','notice_days']='{}'::jsonb
    AND coalesce(rule_->>'notice_days','0') ~ '^[0-9]{1,3}$' THEN"""
AT_ONCE = "     IF notice_.act_uuid IS NULL THEN due_:=p_cut;"
AT_ONCE_NEW = "     IF notice_.act_uuid IS NULL THEN due_:=p_cut+make_interval(days=>coalesce((rule_->>'notice_days')::integer,0));"
NOTICED = "'resignations',notice_.effective_at)=rule_ THEN due_:=notice_.effective_at;"
NOTICED_NEW = ("'resignations',notice_.effective_at)=rule_ THEN due_:=notice_.effective_at"
               "+make_interval(days=>coalesce((rule_->>'notice_days')::integer,0));")

# Each digest is of the rule as the last migration to change it left it:
# elect_plan 0089, elect_settlement 0082, cq_ballot_facts 0173,
# elect_recognition_facts 0089, elect_resignation_facts 0083.
RULES = (
    ("public.elect_plan(bigint,uuid,jsonb,timestamptz)",
     "dc201081e15664351102f6c7fbd7b50dc734c82f51abc50346b4dadc9ed42bab", KEYS, KEYS_NEW, (CITED, CITED_NEW), (TERM, TERM_NEW), (DATES, DATES_NEW), (PLAN, PLAN_NEW)),
    ("public.elect_settlement(public.core_cqact,public.core_cqact,jsonb,timestamptz)",
     "b049a3d9b46655cb02570cf471114b844e7e905a516bfcb8593bb9503ba85f84", END, END_NEW),
    ("public.cq_ballot_facts(bigint,uuid,uuid,text,uuid,jsonb,bigint,timestamptz)",
     "c443f5d22a0bb9478ecf8398d2314cb83fe5e9ccf5fea0018cafd2d922ac2e23", SLATE, SLATE_NEW),
    ("public.elect_recognition_facts(public.core_cqact,timestamptz)",
     "dc35dc413370cdd248fd594cd0ea46ac37e0d353c059a098ee34c077be768317", CLAIMED, CLAIMED_NEW),
    ("public.elect_resignation_facts(public.core_cqact,timestamptz)",
     "6f28cc7377adcfb7fc65e06d8cb0505b5e65591ed041d39b7fb45cdac99cd4b3", CLAUSE, CLAUSE_NEW, (AT_ONCE, AT_ONCE_NEW), (NOTICED, NOTICED_NEW)),
)


def install(apps, editor):
    edit_rules(editor, RULES, forward=True)


class Migration(migrations.Migration):
    dependencies = [("core", "0180_root_founding_with_no_successor_named")]
    operations = [migrations.RunPython(install)]

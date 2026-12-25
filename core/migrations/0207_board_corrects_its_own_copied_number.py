"""The Board corrects its own copied number (directions 162 and 174, ruling WQ1).

A voting setting is the members' to change (HG:DISC4:Q1). One narrow exception is admitted here. Where INTEVIA's
copy of the constitution gave a number wrongly in one of the Board's own voting rules, the vote that closes the
Board's review of that copy may carry the right number to main's settings. Nothing else may ride with it.

How main knows a vote is the review's own. When the Chair sends the review, INTEVIA keeps, in the same
transaction as the Topic, which Topic it is and the exact change it carries (core_reviewrulevote, plain data,
made here). Main then asks two things:
- before a vote is opened (cq4_plan, elect_settings_plan): is this change, to the letter, the one an open review
  of this organisation sent in this Board? Any other change is the members' to decide, as before;
- when the carried change is written (cq4_checked): is the vote that carries it that review's own Topic? If it
  is not, the clause's rule holds and nothing is written.

What else public.cq4_board_copy checks, each time:
- the vote is in the Board (the GOVERNANCE Circle) of this organisation;
- the change holds provisions only: the same clauses in the same order, alike in everything but a value;
- each changed clause names that Board as its body and is current law;
- numbers alone change: how many must take part (CQPT) keeps its form, and what counts as carried (CQT) keeps
  its form. What a vote is counted from (BASE) never changes this way;
- the words the review marked as copied wrongly contain that very rule: the sentence the rule was read from,
  as the founder confirmed it, stands inside a marked part of the same article. Marking another clause of the
  article is not enough (direction 174).

The review's marks, the confirmed sentence and the note of the sending are plain application data (rule KQ1).
A hand edit of the database is not guarded against (WC8). Main cannot read that the new number is what the
right words say: the review's own send step reads it (core/corrected_rules.py).

Everything else stays as it was. A Coordinator's press carries no vote, so no Board is named for it and the
clause's rule holds. A vote already open keeps the rule it opened with: a ballot is counted from the rules in
its own opening (0075, "v_rules:=v_open.facts->'rules'").

Three anchored edits, each pinned to the text now installed: cq4_plan and elect_settings_plan as migration 0085
left them, cq4_checked as migration 0101 left it. No later migration names those rules. The new rule is run by
whoever runs the rule that calls it, as main's other rules are. Forward only (practice item 340).
"""

import core.clock_fields
import django.db.models.deletion
from django.db import migrations, models

from core.migrations._c500_rule_edits import edit_rules

HELPER = r"""
CREATE FUNCTION public.cq4_flat(p_words text) RETURNS text LANGUAGE sql IMMUTABLE AS $$
 SELECT lower(btrim(regexp_replace(coalesce(p_words,''),'\s+',' ','g')))
$$;
CREATE FUNCTION public.cq4_board_copy(p_lo bigint,p_board uuid,p_patch jsonb,p_cut timestamptz)
RETURNS boolean LANGUAGE plpgsql STABLE AS $$
DECLARE body_ text; circle_ bigint; owner_ uuid; held jsonb; sent jsonb;
BEGIN
 SELECT c.circle_uuid::text,c.id,lo.organism_id INTO body_,circle_,owner_
 FROM public.core_discboard b JOIN public.core_circle c ON c.id=b.circle_id
 JOIN public.core_livingorganism lo ON lo.id=b.organism_id
 WHERE b.board_uuid=p_board AND b.organism_id=p_lo AND c.kind='GOVERNANCE';
 IF body_ IS NULL OR jsonb_typeof(p_patch) IS DISTINCT FROM 'object'
    OR p_patch-ARRAY['predecessor','changes']<>'{}'::jsonb
    OR jsonb_typeof(p_patch->'changes') IS DISTINCT FROM 'object'
    OR (p_patch->'changes')-'provisions'<>'{}'::jsonb
    OR jsonb_typeof(p_patch->'changes'->'provisions') IS DISTINCT FROM 'array' THEN RETURN false; END IF;
 -- This very change is the one an open review of this organisation sent in this Board.
 IF NOT EXISTS(SELECT FROM public.core_reviewrulevote r JOIN public.core_serviceproject p ON p.id=r.project_id
      WHERE p.living_organism_id=p_lo AND p.circle_id=circle_ AND p.template_key='constitution-review'
        AND p.status<>'COMPLETE' AND r.patch=p_patch) THEN RETURN false; END IF;
 held:=public.cq_settings_at(p_lo,p_cut)->'provisions'; sent:=p_patch->'changes'->'provisions';
 IF jsonb_typeof(held) IS DISTINCT FROM 'array' OR jsonb_array_length(held)<>jsonb_array_length(sent)
    OR EXISTS(SELECT FROM jsonb_array_elements(sent) x(law) WHERE jsonb_typeof(x.law) IS DISTINCT FROM 'object')
    THEN RETURN false; END IF;
 -- The same clauses in the same order, alike in everything but a value.
 IF EXISTS(SELECT FROM jsonb_array_elements(sent) WITH ORDINALITY s(law,n)
      JOIN jsonb_array_elements(held) WITH ORDINALITY h(law,n) USING (n)
      WHERE s.law-'value' IS DISTINCT FROM h.law-'value') THEN RETURN false; END IF;
 -- Each changed clause: this Board's own, current law, numbers alone, and its own sentence inside a marked part.
 IF EXISTS(SELECT FROM jsonb_array_elements(sent) WITH ORDINALITY s(law,n)
      JOIN jsonb_array_elements(held) WITH ORDINALITY h(law,n) USING (n)
      WHERE s.law->'value' IS DISTINCT FROM h.law->'value'
        AND (h.law->>'body' IS DISTINCT FROM body_ OR NOT public.cq_law_current(owner_,h.law,p_cut)
          OR coalesce(h.law->>'setting' IN ('CQPT','CQT'),false) IS NOT TRUE
          OR jsonb_typeof(s.law->'value') IS DISTINCT FROM 'object'
          OR (h.law->>'setting'='CQPT' AND (s.law->'value')-ARRAY['quorum_value','waive_minimum']
                IS DISTINCT FROM (h.law->'value')-ARRAY['quorum_value','waive_minimum'])
          OR (h.law->>'setting'='CQT' AND (s.law->'value')-ARRAY['numerator','denominator']
                IS DISTINCT FROM (h.law->'value')-ARRAY['numerator','denominator'])
          OR NOT EXISTS(SELECT FROM public.core_serviceproject p
               JOIN public.core_serviceprojectactivity a ON a.project_id=p.id
               JOIN public.core_constitutionclause k ON k.id=a.about_id
               JOIN public.core_constitutionfact f ON f.clause_id=k.id AND f.confirmed
                    AND f.key=CASE h.law->>'setting' WHEN 'CQPT' THEN 'quorum' ELSE 'majority' END
               CROSS JOIN LATERAL jsonb_each(CASE WHEN jsonb_typeof(a.answers->'clauses')='object'
                    THEN a.answers->'clauses' ELSE '{}'::jsonb END) part
               WHERE p.living_organism_id=p_lo AND p.circle_id=circle_ AND p.template_key='constitution-review'
                 AND p.status<>'COMPLETE' AND k.number=h.law->>'provision'
                 AND public.cq4_flat(CASE WHEN public.cq4_flat(f.quote)<>'' THEN f.quote ELSE f.found END)<>''
                 AND position(public.cq4_flat(CASE WHEN public.cq4_flat(f.quote)<>'' THEN f.quote ELSE f.found END)
                              in public.cq4_flat(part.value->>'entered'))>0)))
    THEN RETURN false; END IF;
 RETURN EXISTS(SELECT FROM jsonb_array_elements(sent) WITH ORDINALITY s(law,n)
      JOIN jsonb_array_elements(held) WITH ORDINALITY h(law,n) USING (n)
      WHERE s.law->'value' IS DISTINCT FROM h.law->'value');
END $$;
"""

HOLDER = " SELECT * INTO v_holder FROM public.cq4_holder(p_lo,p_cut);\n"
HOLDER_OR_BOARD = HOLDER + """ IF public.cq4_board_copy(p_lo,p_board,v_patch,p_cut) THEN
   SELECT p_board AS holder_board,(SELECT b.circle_id FROM public.core_discboard b WHERE b.board_uuid=p_board) AS holder_circle,
     'CQ_BOARD_COPY'::text AS route,'HG:WQ1:BOARD_COPY'::text AS mandate INTO v_holder;
 END IF;
"""
# The check is told which Board, only by main's own two plans. A plan writes nothing.
ASKED = "   PERFORM public.cq4_checked(p_lo,NULL,v_patch,p_cut);\n"
ASKED_FOR_BOARD = """   PERFORM public.cq4_checked(p_lo,NULL,CASE WHEN v_holder.route='CQ_BOARD_COPY'
     THEN v_patch||jsonb_build_object('board_copy',p_board) ELSE v_patch END,p_cut);
"""

DECLARED = "\nDECLARE checked jsonb; owner_uuid uuid; executed timestamptz;\nBEGIN\n"
# With no key the check is a plan's, and the plan names the Board. With a key it is a settings version being
# written: the Board is read from the vote's own act in this same transaction, never from the request.
DECLARED_WITH_BOARD = """
DECLARE checked jsonb; owner_uuid uuid; executed timestamptz; copy_board uuid;
BEGIN
 IF p_patch ? 'board_copy' THEN
   IF p_key IS NOT NULL THEN PERFORM public.cq_refuse('CQ_INPUT'); END IF;
   copy_board:=(p_patch->>'board_copy')::uuid; p_patch:=p_patch-'board_copy';
 ELSIF p_key IS NOT NULL THEN
   SELECT (i.facts->'domain_plan'->>'holder_board')::uuid INTO copy_board FROM public.core_cqact i
   WHERE i.operation='IMPLEMENT' AND i.organism_id=p_lo AND i.execution_xid=pg_current_xact_id()
     AND i.facts->'domain_plan'->>'domain'='SETTINGS' AND i.facts->'domain_plan'->>'route'='CQ_BOARD_COPY'
     AND i.facts->'domain_plan'->'patch'=p_patch
     -- The vote that carries it is the review's own Topic, as INTEVIA kept it when the review was sent.
     AND EXISTS(SELECT FROM public.core_reviewrulevote r WHERE r.thread_uuid=i.thread_uuid AND r.patch=p_patch)
   LIMIT 1;
 END IF;
 IF copy_board IS NOT NULL AND NOT public.cq4_board_copy(p_lo,copy_board,p_patch,p_cut) THEN
   PERFORM public.cq_refuse('CQ_SETTINGS_PROVISION'); END IF;
"""
KEPT = "   IF EXISTS(SELECT FROM jsonb_array_elements(checked->'previous'->'provisions') old_law\n"
KEPT_UNLESS_BOARD = "   IF copy_board IS NULL AND EXISTS(SELECT FROM jsonb_array_elements(checked->'previous'->'provisions') old_law\n"

RULES = (
    ("public.cq4_plan(bigint,uuid,jsonb,timestamptz)",
     "f0be016e830e30bf93682657b31af96e6e9abe235d9fd820d4367b1027ca61ea",
     HOLDER, HOLDER_OR_BOARD, (ASKED, ASKED_FOR_BOARD)),
    ("public.elect_settings_plan(bigint,uuid,jsonb,timestamptz,jsonb)",
     "31d13f9aa54b69e6c50474d9d71a847c9f7244e46725c4017424b113cfe2ce20",
     ASKED, ASKED_FOR_BOARD),
    ("public.cq4_checked(bigint,uuid,jsonb,timestamptz)",
     "cae512af709a0c82dd96a2512db99ccf9a76f29cdc85242afba74d4760de7870",
     DECLARED, DECLARED_WITH_BOARD, (KEPT, KEPT_UNLESS_BOARD)),
)


def install(apps, editor):
    editor.execute(HELPER, params=None)
    edit_rules(editor, RULES, forward=True)


class Migration(migrations.Migration):
    dependencies = [("core", "0206_voting_rule_choice")]
    operations = [
        migrations.CreateModel(
            name="ReviewRuleVote",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("thread_uuid", models.UUIDField(unique=True)),
                ("patch", models.JSONField()),
                ("sent_at", core.clock_fields.ClockDateTimeField(auto_now_add=True)),
                ("project", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="rule_votes",
                                              to="core.serviceproject")),
            ],
            options={"default_permissions": ()},
        ),
        migrations.RunPython(install),
    ]

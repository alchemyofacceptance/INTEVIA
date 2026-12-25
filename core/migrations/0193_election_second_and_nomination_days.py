"""A second for a nomination, and how long nominations stay open.

Four installed rules change, each by anchored edits against its pinned text
(core/migrations/_c500_rule_edits.py). One small rule is added. No table changes.
Forward only. Human Governor, 23 December 2026, direction 125 (rulings VU1 and VU2).

elect_plan: an election rule may say "second": true and may say "nomination_days".
A rule that says neither gives the plan it gave before.
elect_nomination: a new act, ELECT_SECOND. Where the rule asks for a second, one
other person may second a nomination while nominations are open. The nominee and
the person who nominated them are refused. One second is enough. Once the time for
nominations has passed, by database time, nominating, consenting and seconding are refused.
elect_slate: where the rule asks for a second, a nomination without one stays off
the ballot.
cq_input: the new act is admitted, and when an election is called its nominations
stay open for the days the rule gives. Where the rule is silent an election of an
office has seven days; every other vote keeps the organisation's own setting.
Closing nominations early is unchanged.

core_cqact's check on its acts admits ELECT_SECOND the way migration 0161 admitted
COURSE_VISIBILITY: the installed expression is kept word for word. PostgreSQL
checks the new constraint against every existing row of core_cqact; no row is
rewritten.
"""
from django.db import migrations

from core.migrations._c500_rule_edits import edit_rules

# elect_plan
KEYS = " IF rule-ARRAY['place','body','type','nomination','counting','term','notice_days']<>'{}'::jsonb THEN"
KEYS_NEW = (" IF rule-ARRAY['place','body','type','nomination','counting','term','notice_days',"
            "'second','nomination_days']<>'{}'::jsonb THEN")
NOTICE = " IF rule ? 'notice_days' AND (jsonb_typeof(rule->'notice_days')<>'number'"
NOTICE_NEW = """ IF rule ? 'second' AND jsonb_typeof(rule->'second')<>'boolean' THEN
   RETURN jsonb_build_object('code','ELECT_METHOD_SECOND','reason','Review the second. Say whether a nomination needs one: yes or no.');
 END IF;
 IF rule ? 'nomination_days' AND (jsonb_typeof(rule->'nomination_days')<>'number'
    OR rule->>'nomination_days' !~ '^[1-9][0-9]{0,2}$') THEN
   RETURN jsonb_build_object('code','ELECT_METHOD_DAYS','reason','Review how long nominations stay open. Give it as a whole number of days.');
 END IF;
""" + NOTICE
PLAN = "     THEN jsonb_build_object('notice_days',rule->'notice_days') ELSE '{}'::jsonb END);"
PLAN_NEW = """     THEN jsonb_build_object('notice_days',rule->'notice_days') ELSE '{}'::jsonb END)
   ||(CASE WHEN rule->'second'='true'::jsonb THEN '{"second":true}'::jsonb ELSE '{}'::jsonb END)
   ||(CASE WHEN rule ? 'nomination_days'
     THEN jsonb_build_object('nomination_days',rule->'nomination_days') ELSE '{}'::jsonb END);"""

# elect_nomination
OWN = (" IF nom.act_uuid IS NULL OR nom.facts->>'person' IS DISTINCT FROM "
       "(SELECT identity_id::text FROM public.core_identity WHERE id=p_act.actor_id)")
OWN_NEW = """ IF p_act.operation='ELECT_SECOND' THEN
   plan:=public.elect_plan(p_act.organism_id,p_act.board_uuid,att,p_cut);
   IF plan ? 'reason' THEN PERFORM public.cq_refuse(plan->>'code'); END IF;
   IF NOT coalesce((plan->>'second')::boolean,false) THEN PERFORM public.cq_refuse('ELECT_SECOND_NOT_ASKED'); END IF;
   SELECT identity_id INTO person_ FROM public.core_identity WHERE id=p_act.actor_id;
   IF nom.act_uuid IS NULL THEN PERFORM public.cq_refuse('CQ_INPUT'); END IF;
   IF nom.actor_id=p_act.actor_id OR nom.facts->>'person'=person_::text
   THEN PERFORM public.cq_refuse('ELECT_SECOND_OTHER'); END IF;
   IF plan->>'route'='CQ_GOVERNANCE_CIRCLE' AND NOT EXISTS(SELECT FROM public.core_circleparticipation t
       JOIN public.core_organismmembership m ON m.id=t.membership_id
       WHERE t.circle_id=(plan->>'circle')::bigint AND m.identity_id=p_act.actor_id AND t.effective_at<=p_cut
       AND NOT EXISTS(SELECT FROM public.core_circleparticipationend e WHERE e.participation_id=t.id AND e.effective_at<=p_cut))
   THEN PERFORM public.cq_refuse('ELECT_SECOND_BODY'); END IF;
   IF EXISTS(SELECT FROM public.core_cqact a WHERE a.thread_uuid=p_act.thread_uuid AND a.request->>'nomination'=nom.act_uuid::text
      AND a.operation IN ('ELECT_WITHDRAW','ELECT_SECOND')) THEN PERFORM public.cq_refuse('ELECT_DUPLICATE'); END IF;
   RETURN jsonb_build_object('nomination',nom.act_uuid,'person',nom.facts->'person','seconder',person_);
 END IF;
""" + OWN

# elect_nomination: the phase can lag behind the clock. Once the time for nominations has passed, by database
# time, nominating, consenting and seconding are refused. Withdrawing is as it was (direction 132, point 1).
LOCKED = """ IF phase_ IS DISTINCT FROM 'PREPARATION' AND NOT (p_act.operation='ELECT_WITHDRAW' AND phase_ IN ('CLARITY','VOTING')) THEN
   PERFORM public.cq_refuse('ELECT_SLATE_LOCKED'); END IF;"""
LOCKED_NEW = LOCKED + """
 IF p_act.operation<>'ELECT_WITHDRAW' AND p_cut>=(SELECT deadline FROM public.cq_phases
    WHERE thread_uuid=p_act.thread_uuid AND phase='PREPARATION') THEN
   PERFORM public.cq_refuse('ELECT_SLATE_LOCKED'); END IF;"""

# elect_slate
ACTIVE = " AND public.disc_member_state(n.organism_id,m.identity_id,p_cut)='ACTIVE'"
ACTIVE_NEW = ACTIVE + """
 AND (NOT coalesce((p_plan->>'second')::boolean,false) OR EXISTS(SELECT FROM public.core_cqact s
   WHERE s.thread_uuid=p_thread AND s.operation='ELECT_SECOND' AND s.request->>'nomination'=n.act_uuid::text))"""

# cq_input
ALLOWED = "   WHEN 'ELECT_CONSENT' THEN ARRAY['nomination'] WHEN 'ELECT_WITHDRAW' THEN ARRAY['nomination']"
ALLOWED_NEW = ALLOWED + " WHEN 'ELECT_SECOND' THEN ARRAY['nomination']"
ACTS = " ELSIF NEW.operation IN ('ELECT_NOMINATE','ELECT_CONSENT','ELECT_WITHDRAW') THEN"
ACTS_NEW = " ELSIF NEW.operation IN ('ELECT_NOMINATE','ELECT_CONSENT','ELECT_WITHDRAW','ELECT_SECOND') THEN"
CALLED = " IF NEW.operation='INITIATE' AND NEW.request->'attachment'->>'kind'='ELECTION' THEN"
CALLED_NEW = """ IF NEW.operation='INITIATE' AND NEW.request->'attachment'->>'kind'='ELECTION' THEN
   NEW.facts:=NEW.facts||public.elect_nomination_window(NEW.organism_id,NEW.board_uuid,NEW.request->'attachment',v_stamp);
 END IF;
""" + CALLED

WINDOW = """
CREATE FUNCTION public.elect_nomination_window(p_lo bigint,p_board uuid,p_att jsonb,p_cut timestamptz)
RETURNS jsonb LANGUAGE sql STABLE AS $$
 SELECT CASE WHEN x.plan ? 'reason' THEN '{}'::jsonb
   WHEN x.plan ? 'nomination_days'
     THEN jsonb_build_object('deadline',public.cq_deadline(p_cut,(x.plan->>'nomination_days')::integer))
   WHEN x.plan->>'type'='OFFICE' THEN jsonb_build_object('deadline',public.cq_deadline(p_cut,7))
   ELSE '{}'::jsonb END
 FROM (SELECT public.elect_plan(p_lo,p_board,p_att,p_cut) AS plan) x
$$;
"""

# Each digest is of the rule as the last migration to change it left it, worked out
# through every migration that names the rule (the list is in this return's GATES.md):
# elect_plan 0184, elect_nomination 0084, elect_slate 0082, cq_input 0161.
RULES = (
    ("public.elect_plan(bigint,uuid,jsonb,timestamptz)",
     "20e324f17a6becfa3e4f7f75579c23ec8a3ba6b690e2d296c68372bf565470c7", KEYS, KEYS_NEW, (NOTICE, NOTICE_NEW), (PLAN, PLAN_NEW)),
    ("public.elect_nomination(public.core_cqact,timestamptz)",
     "3a67708c9b0f72661ebbab238381e2fc3ca99c95a3851c799d3abeca26487d80", OWN, OWN_NEW, (LOCKED, LOCKED_NEW)),
    ("public.elect_slate(uuid,jsonb,timestamptz)",
     "bdfd0a04152d7d3b2cca366b519120654a638dbf337bbc5ed2ab0a7f3cf1dcaf", ACTIVE, ACTIVE_NEW),
    ("public.cq_input()",
     "098f4bd19cfdba19677bf24b6dbf4ef3e765b3063e8fe4b280ea4d01aafc9279", ALLOWED, ALLOWED_NEW, (ACTS, ACTS_NEW), (CALLED, CALLED_NEW)),
)


def admit_the_act(editor):
    with editor.connection.cursor() as cursor:
        cursor.execute("""
            SELECT conname,pg_get_expr(conbin,conrelid),
              ARRAY(SELECT attname::text FROM pg_attribute
                    WHERE attrelid=g.conrelid AND attnum=ANY(g.conkey) ORDER BY attname)
            FROM pg_constraint g WHERE conrelid='public.core_cqact'::regclass AND contype='c'
        """)
        checks = cursor.fetchall()
    matches = [(name, expr) for name, expr, keys in checks if keys == ["operation"] and "ELECT_WITHDRAW" in expr]
    if len(matches) != 1:
        raise RuntimeError(f"core_cqact expected one check on its acts, found {len(matches)}.")
    name, expr = matches[0]
    if "ELECT_SECOND" in expr:
        raise RuntimeError("core_cqact already admits ELECT_SECOND.")
    name = editor.quote_name(name)
    editor.execute(
        f"ALTER TABLE public.core_cqact DROP CONSTRAINT {name}, ADD CONSTRAINT {name} "
        f"CHECK (CASE WHEN operation='ELECT_SECOND' THEN TRUE ELSE ({expr}) END)", params=None,
    )


def install(apps, editor):
    editor.execute(WINDOW, params=None)
    edit_rules(editor, RULES, forward=True)
    admit_the_act(editor)


class Migration(migrations.Migration):
    dependencies = [("core", "0191_first_law_by_one_vote")]
    operations = [migrations.RunPython(install)]

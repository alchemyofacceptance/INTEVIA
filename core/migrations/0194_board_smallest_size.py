"""A Board below its smallest size does not vote, but to bring in a new trustee.

The smallest size is the greater of three and the least number the organisation's own
law gives (public.c108_board_makeup, the reader the Board's birth uses). With no number
given, three. Below it, a person's press to put a Board vote forward or to open it is
refused in plain words. A vote already open when the Board falls below it closes as
"not counted as a decision", with the two numbers on the record. A vote whose subject
is filling a seat is let through. Human Governor, 23 December 2026, rulings VY2 and VZ1.

One anchored edit to cq_input (core/migrations/_c500_rule_edits.py): one line, before the
attachment's effects are planned, so a vote that is not counted plans no effect.

core_boardvotesubject says what a Board vote about a seat is about: the act, the seat,
the person and the last day or term, kept when the Topic is started. Plain application
data, with no guard, as a seat offer is. Forward only.

One anchored edit to elect_resignation_facts: the Organisation Coordinator's ending of a
seat "on the Board's decision" (0190) now takes only a carried vote whose subject is
ending that seat for that person, on the last day the vote names or today if that day
has passed, and takes it once. Human Governor, 23 December 2026, ruling VZ2.

A placement. core_boardseatoffer gains placed_with: the number of trustees seated when
the Organisation Coordinator placed a person because the Board had too few to vote. One
anchored edit to sbg_guard_circlejoinrequest: on an open Board the person's acceptance is
also taken for an offer marked as a placement, while fewer than three trustees are seated.
The same condition stands in organism_application_authority.py for the Coordinator's
confirmation. With three or more seated nothing changes. Ruling VY3, direction 136.
"""
import core.clock_fields
import django.db.models.deletion
from django.db import migrations, models

from core.migrations._c500_rule_edits import edit_rules

SQL = """
CREATE FUNCTION public.board_smallest(p_lo bigint,p_cut timestamptz) RETURNS integer LANGUAGE sql STABLE AS $$
 SELECT greatest(3,coalesce((SELECT CASE WHEN m.rule->>'problem' IS NULL AND jsonb_typeof(m.rule->'minimum')='number'
     AND (m.rule->>'minimum')::numeric=trunc((m.rule->>'minimum')::numeric)
     AND (m.rule->>'minimum')::numeric BETWEEN 1 AND 1000 THEN (m.rule->>'minimum')::numeric::integer END
   FROM (SELECT public.c108_board_makeup(p_lo,p_cut,p_cut) AS rule) m),3))
$$;

CREATE FUNCTION public.board_seated(p_circle bigint,p_cut timestamptz) RETURNS integer LANGUAGE sql STABLE AS $$
 SELECT count(*)::integer FROM public.core_circleparticipation p
 WHERE p.circle_id=p_circle AND p.seat_id IS NOT NULL AND p.effective_at<=p_cut
   AND NOT EXISTS(SELECT FROM public.core_circleparticipationend e
     WHERE e.participation_id=p.id AND e.effective_at<=p_cut)
$$;

-- Returns the act's facts, changed only for a carried Board decision that is not counted.
-- Only a person's own press is refused: an act the database writes for itself is never stopped here.
CREATE FUNCTION public.board_smallest_gate(p_act public.core_cqact,p_cut timestamptz) RETURNS jsonb
LANGUAGE plpgsql STABLE AS $$
DECLARE v_circle bigint; v_need integer; v_have integer;
BEGIN
 IF p_act.board_uuid IS NULL OR p_act.thread_uuid IS NULL
    OR p_act.operation NOT IN ('INITIATE','PROCEED','SETTLE') THEN RETURN p_act.facts; END IF;
 IF p_act.operation='SETTLE' AND (p_act.facts->>'event_kind'='ELECTION'
    OR p_act.facts->'count'->>'kind' IS DISTINCT FROM 'QUALIFIED') THEN RETURN p_act.facts; END IF;
 SELECT c.id INTO v_circle FROM public.core_discboard b JOIN public.core_circle c ON c.id=b.circle_id
  WHERE b.board_uuid=p_act.board_uuid AND c.kind='GOVERNANCE';
 IF v_circle IS NULL THEN RETURN p_act.facts; END IF;
 IF EXISTS(SELECT FROM public.core_boardvotesubject s WHERE s.thread_uuid=p_act.thread_uuid AND s.act='fill')
   THEN RETURN p_act.facts; END IF;
 v_need:=public.board_smallest(p_act.organism_id,p_cut);
 v_have:=public.board_seated(v_circle,p_cut);
 IF v_have>=v_need THEN RETURN p_act.facts; END IF;
 IF p_act.operation='SETTLE' THEN
   RETURN jsonb_set(p_act.facts,'{count}',(p_act.facts->'count')||jsonb_build_object(
     'kind','NO_DECISION_BOARD_BELOW_SMALLEST','counted_as',p_act.facts->'count'->'kind',
     'board_seated',v_have,'board_smallest',v_need));
 END IF;
 IF pg_trigger_depth()=1 THEN PERFORM public.cq_refuse('CQ_BOARD_SMALLEST'); END IF;
 RETURN p_act.facts;
END $$;
"""

PLANNED = """ IF NEW.operation IN ('INITIATE','PROCEED','OPEN_VOTE','REOPEN_VOTE','SETTLE') THEN
   BEGIN
"""
PLANNED_NEW = " NEW.facts:=public.board_smallest_gate(NEW,v_stamp);\n" + PLANNED

DUE = "   due_:=(CASE WHEN day_=today_ THEN p_cut ELSE ((day_+1)::timestamp AT TIME ZONE 'UTC') END);\n"
DUE_NEW = """   IF why_='decision' AND NOT EXISTS(SELECT FROM public.core_cqact r
       JOIN public.core_boardvotesubject s ON s.thread_uuid=r.thread_uuid
       WHERE r.act_uuid::text=split_part(said_,':',3) AND s.act='end' AND s.living_organism_id=a.organism_id
       AND s.membership_id=target.membership_id AND s.seat_rule_uuid=target.seat_rule_uuid
       AND s.seat_id=target.seat_id AND day_=greatest(s.last_day,today_)
       AND NOT EXISTS(SELECT FROM public.core_cqact u WHERE u.organism_id=a.organism_id
         AND u.operation='BOARD_RESIGN' AND u.facts->>'result'=r.act_uuid::text AND u.act_uuid<>a.act_uuid))
     THEN PERFORM public.cq_refuse('BOARD_SEAT_VOTE'); END IF;
""" + DUE

PLACED = """               AND (o.board_result_uuid IS NOT NULL OR o.members_chose_on IS NOT NULL)
               AND o.offered_at<=NEW.recorded_at"""
PLACED_NEW = """               AND (o.board_result_uuid IS NOT NULL OR o.members_chose_on IS NOT NULL
                    OR (o.placed_with IS NOT NULL AND public.board_seated(NEW.circle_id,NEW.recorded_at)<3))
               AND o.offered_at<=NEW.recorded_at"""

# Each digest is of the rule as the last migration to change it left it, worked out through every
# migration that names the rule (the list is in this return's GATES.md): cq_input 0193,
# elect_resignation_facts 0190, sbg_guard_circlejoinrequest 0190.
RULES = (
    ("public.sbg_guard_circlejoinrequest()",
     "1bab2430c0442779c00e702c911a4b268990c66ad5bcf797dc1b57602a85e850", PLACED, PLACED_NEW),
    ("public.cq_input()", "6b9d7e1825f19b0952f6ad6a194601c33f1bfbb33a5449abcb61e3d2f84b1e8d", PLANNED, PLANNED_NEW),
    ("public.elect_resignation_facts(public.core_cqact,timestamptz)",
     "8da664a62dede90f20325a7fa017e2307d14e67d0a1c4b4406a369bf71cd0c0c", DUE, DUE_NEW),
)


def install(apps, editor):
    edit_rules(editor, RULES, forward=True)


class Migration(migrations.Migration):
    dependencies = [("core", "0193_election_second_and_nomination_days")]
    operations = [
        migrations.CreateModel(
            name="BoardVoteSubject",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("thread_uuid", models.UUIDField(unique=True)),
                ("act", models.CharField(max_length=8)),
                ("seat_rule_uuid", models.UUIDField()),
                ("seat_id", models.CharField(max_length=64)),
                ("last_day", models.DateField(blank=True, null=True)),
                ("term_ends_on", models.DateField(blank=True, null=True)),
                ("no_term", models.BooleanField(default=False)),
                ("words", models.TextField()),
                ("started_at", core.clock_fields.ClockDateTimeField(auto_now_add=True)),
                ("living_organism", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="+",
                                                      to="core.livingorganism")),
                ("membership", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="+",
                                                 to="core.organismmembership")),
                ("started_by", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="+",
                                                 to="core.identity")),
            ],
            options={
                "default_permissions": (),
                "constraints": [models.CheckConstraint(condition=models.Q(("act__in", ["fill", "renew", "end"])),
                                                       name="board_vote_subject_act")],
            },
        ),
        migrations.AddField(
            model_name="boardseatoffer",
            name="placed_with",
            field=models.PositiveSmallIntegerField(blank=True, null=True),
        ),
        migrations.RunSQL(SQL),
        migrations.RunPython(install),
    ]

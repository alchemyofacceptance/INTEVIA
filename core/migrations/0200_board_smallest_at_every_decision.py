"""The smallest Board, at every decision (direction 140, box 3).

Migration 0194 left elections out when a Board's vote closes, so a Board that fell below its smallest size
while a ballot for its Chair was open still appointed the Chair. The size is now read again when any Board
decision closes, elections for an office included. The one exception stays: choosing a trustee, by a vote
whose subject is filling a seat or by an election to a seat, which is how a small Board grows.

One anchored edit to public.board_smallest_gate, pinned to the text migration 0194 left. No later migration
names that rule. Forward only (practice item 340).
"""

from django.db import migrations

from core.migrations._c500_rule_edits import edit_rules

ELECTIONS_OUT = " IF p_act.operation='SETTLE' AND (p_act.facts->>'event_kind'='ELECTION'\n    OR p_act.facts->'count'->>'kind' IS DISTINCT FROM 'QUALIFIED') THEN RETURN p_act.facts; END IF;\n"
ELECTIONS_IN = " IF p_act.operation='SETTLE' AND p_act.facts->'count'->>'kind' IS DISTINCT FROM 'QUALIFIED'\n   THEN RETURN p_act.facts; END IF;\n -- An election that chooses a trustee is how a small Board grows. It stays free, as a vote to choose one does.\n IF p_act.operation='SETTLE' AND EXISTS(SELECT FROM public.core_cqact o WHERE o.thread_uuid=p_act.thread_uuid\n     AND o.board_uuid=p_act.board_uuid AND o.facts->>'event_kind'='ELECTION' AND o.facts->'mandate'->>'type'='SEAT')\n   THEN RETURN p_act.facts; END IF;\n"

RULES = (
    ("public.board_smallest_gate(public.core_cqact,timestamptz)",
     "ab31e8f986e7012a565bcb9c195f5aa5d4e1ecf6ad08af479c89c091af53491a", ELECTIONS_OUT, ELECTIONS_IN),
)


def install(apps, editor):
    edit_rules(editor, RULES, forward=True)


class Migration(migrations.Migration):
    dependencies = [("core", "0199_one_vote_one_change")]
    operations = [migrations.RunPython(install)]

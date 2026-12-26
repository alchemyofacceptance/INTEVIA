"""An act stays valid at commit when the clock has stepped back (direction 226, GPT Astra's finding 2). Forward only.

Every act on a governed record is checked again as it is committed: s015_guard_aggregate_chain (0108) asks
s015_requalify_governed_cache (0097) whether the record's cache is the fold of its own events. That rule still compared
the cache's known_at with one bare reading of the clock. When the clock had stepped back since the act, a lawful act was
refused at commit.

- s015_requalify_governed_cache now goes by the later of this reading and public.s015_recorded_floor (0244): the start of
  the statement and the latest recorded_at in the record's own chain. Both are the database's own readings.
- s015_refresh_governed_cache, when no known_at is given, takes the latest recorded_at in the chain wherever the state
  asked for is no later than that. It took the start of the statement. The events it takes in are the same: all of them.
  The difference is at commit. A recorded_at is still on the record then; the start of an earlier statement is not, and
  a clock that stepped back afterwards made it look like the future.

Nobody's proposed time proves itself: a known_at that was given is compared, and never used as its own bound. The
checks on order, on future times, on fingerprints and on the whole chain stay word for word.
s015_guard_aggregate_chain reads no clock of its own and is not changed.
"""
from django.db import migrations

from core.migrations._c500_rule_edits import edit_rules

BARE = "        IF v_known_at > public.intevia_clock_instant() THEN RETURN FALSE; END IF;\n"
FLOOR = ("        IF v_known_at > greatest(public.intevia_clock_instant(), public.s015_recorded_floor(p_token, p_anchor_id))"
         " THEN RETURN FALSE; END IF;\n")
CASE = "        v_fp := v_row->>'status_source_event_set_fingerprint';\n"
OTHERS = "        v_fp := v_row->>'state_source_event_set_fingerprint'; v_state := v_row->>'state';\n"

# Each digest is of the rule as the last migration to change it left it (0097, and 0244).
RULES = (
    ("public.s015_requalify_governed_cache(text,bigint)", "c6480788597d66dd9b9670e88c63630cc532bcb298e8300bc31afe3958fde4db",
     CASE + BARE, CASE + FLOOR, (OTHERS + BARE, OTHERS + FLOOR)),
    ("public.s015_refresh_governed_cache(text,bigint,timestamptz,timestamptz)", "383661d9bb544576be327f10597b0d759530569c5442c06315f728e58d1ba08f",
     "    p_known_at := coalesce(p_known_at, v_now);\n",
     "    IF p_known_at IS NULL THEN\n"
     "        EXECUTE format('SELECT max(recorded_at) FROM public.%I WHERE %I = $1', m.event_table, m.fk_col)\n"
     "            INTO p_known_at USING p_anchor_id;\n"
     "        IF p_known_at IS NULL OR p_state_at > p_known_at THEN p_known_at := v_now; END IF;\n"
     "    END IF;\n"),
)


def install(apps, editor):
    """Edits the two cache rules so that a lawful act is not refused at commit after the clock has stepped back. A
    rule that differs from its pinned text stops the migration."""
    # A rule that is not its pinned text stops the migration and nothing is changed.
    edit_rules(editor, RULES, forward=True)


class Migration(migrations.Migration):
    """Keeps an act valid at commit when the clock has stepped back since it was made. A proposed time is never used
    as its own bound. Forward only."""
    dependencies = [("core", "0244_one_act_goes_by_one_reading_of_the_clock")]
    operations = [migrations.RunPython(install)]

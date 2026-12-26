"""One database act goes by one reading of the clock (row C1-804). Forward only.

An act that moves an organisation's record read the clock three times: in s015_append_event, s015_refresh_governed_cache
and s015_compute_governed_cache. Each later reading had to be no earlier than the one before. A computer's clock can
step back by a millisecond, and then the act was refused with "S015 cache coordinates must satisfy state_at <=
known_at <= now", nothing was recorded and the person saw an error.

New rule, public.s015_recorded_floor(anchor token, anchor id): the latest moment the database itself has already
stamped for this act and this record. It is the later of the start of the statement, which does not move while an act
runs, and the latest recorded_at in the record's own chain. Both are the database's readings of its own clock: nobody
supplies recorded_at (s015_assign_event_record_time refuses it) and nobody changes it.

- s015_append_event no longer reads the clock again. It asks for the state as known at that floor.
- s015_refresh_governed_cache and s015_compute_governed_cache still refuse a coordinate later than now. "Now" is this
  reading of the clock or the floor, whichever is later, because a moment already stamped is not in the future.
- A caller that wants the state as known now gives no known_at (NULL), and the floor is used. NULL was not checked
  before: it passed the comparison unseen. The three rules for Circles that gave a reading of their own now do this.
- circle_close_on_final_exit looks for the ending it was called for up to now or the start of its statement, whichever
  is later. With the clock stepped back it could miss that ending and leave the Circle open.

No guard is removed. A known_at in the future is refused as before, and so is a state_at after known_at.
"""
from django.db import migrations

from core.migrations._c500_rule_edits import edit_rules

FLOOR = """
CREATE FUNCTION public.s015_recorded_floor(p_anchor_token text, p_anchor_id bigint) RETURNS timestamptz
LANGUAGE plpgsql STABLE SET search_path TO 'pg_catalog', 'public', 'pg_temp' AS $$
DECLARE m record; v_recorded timestamptz;
BEGIN
    SELECT * INTO m FROM public.s015_anchor_map() WHERE anchor_token = p_anchor_token;
    IF m IS NULL THEN RAISE EXCEPTION 'S015 unknown anchor token %', p_anchor_token; END IF;
    EXECUTE format('SELECT max(recorded_at) FROM public.%I WHERE %I = $1', m.event_table, m.fk_col)
        INTO v_recorded USING p_anchor_id;
    RETURN greatest(public.intevia_clock_statement(), v_recorded);
END $$;
"""

INSTANT = "public.intevia_clock_instant()"
OF_CIRCLE = "PERFORM public.s015_refresh_governed_cache('core_circle',"

# Each digest is of the rule as the last migration to change it left it.
RULES = (
    ("public.s015_append_event(text,bigint,text,text,timestamptz,timestamptz,timestamptz,bigint,bigint,text,text,text,"
     "text,jsonb,timestamptz,uuid,bigint,integer,bigint,text,text)",
     "9b19927072eb2b8877c06b2d6b87ca5b57d0683d5d6a71c95de2be9b861e06d4",
     f"        least(at_time,{INSTANT})),{INSTANT});",
     "        least(at_time,public.s015_recorded_floor(token,anchor))),NULL);"),
    ("public.s015_refresh_governed_cache(text,bigint,timestamptz,timestamptz)",
     "7f788b04e0a5cacfb9b5a71f212eb46d8d2a088c0625e3fb0943453d264e3876",
     f"    v_now := {INSTANT};\n",
     "    v_now := public.s015_recorded_floor(p_anchor_token, p_anchor_id);\n"
     "    p_known_at := coalesce(p_known_at, v_now);\n"
     f"    v_now := greatest(v_now, {INSTANT});\n"),
    ("public.s015_compute_governed_cache()",
     "e377602a56a2bd7e865d1e5b43adec829fd653790cb9ce5884499dcf67303cc9",
     f"    v_now := {INSTANT};\n",
     f"    v_now := greatest(public.s015_recorded_floor(TG_TABLE_NAME, NEW.id), {INSTANT});\n"),
    ("public.circle_close_on_final_exit()",
     "0499ac9a1df9448afddae13a8ee76d27c674f6972dfcb85cc17e15cc07da8809",
     f" now_cut:={INSTANT};\n", f" now_cut:=greatest({INSTANT},public.intevia_clock_statement());\n",
     (f"{OF_CIRCLE}x.id,last_exit.at_time,{INSTANT});", f"{OF_CIRCLE}x.id,last_exit.at_time,NULL);")),
    ("public.circle_coordinator_event()",
     "4fc5f320613f3d2367b7bc5c815ac19ad273989561775b7f97644c04dee9f157",
     f"{OF_CIRCLE}office.circle_id,NEW.effective_at,{INSTANT});", f"{OF_CIRCLE}office.circle_id,NEW.effective_at,NULL);"),
    ("public.circle_record_vacancy(bigint,uuid,text,bigint)",
     "db7495814528a9216a634ef43ce015e5a12fda00219f56d1e920f4a1e894cf21",
     f"{OF_CIRCLE}owed.circle_id,cut_,{INSTANT});", f"{OF_CIRCLE}owed.circle_id,cut_,NULL);"),
)


def install(apps, editor):
    """Edits the record and Circle rules so that one act goes by one reading of the database's clock. A rule that
    differs from its pinned text stops the migration."""
    # A rule that is not its pinned text stops the migration and nothing is changed.
    edit_rules(editor, RULES, forward=True)


class Migration(migrations.Migration):
    """Stops an act being refused because the computer's clock stepped back while it ran. A known_at in the future
    is still refused. 0245 does the same at commit. Forward only."""
    dependencies = [("core", "0243_the_pcs_founding_instruction_pinned")]
    operations = [migrations.RunSQL(FLOOR), migrations.RunPython(install)]

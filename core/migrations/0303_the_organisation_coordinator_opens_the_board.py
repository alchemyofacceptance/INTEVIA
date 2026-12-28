"""The Organisation Coordinator opens the Board without a seat on it (direction 317, Carmian's ruling AAK1). Forward only.

A Board's discussion opens in the act that opens the Board, and it asked whoever opened it for a place on that Board.
So a founder who said that they are not on the Board could seat three trustees, switch voting on, and not open it.

One new rule, public.disc_board_opening, answers one question: is this person opening this Board now, as its
Organisation Coordinator? It answers yes only where all of this is so:

- the Circle is a Board (GOVERNANCE) of this organisation;
- the newest event of that Board is its opening, entered by this person, and written by the transaction that asks;
- this person is an ACTIVE member whose Organisation Coordinator office is in force at that moment.

Two rules ask it, for the operation PROVISION alone, and only where the person has no place in the Circle:
disc_execute and disc_source. disc_input and disc_complete ask disc_source as before, so the answer is proved again
when the row is written and when the transaction ends. A person with a place opens it by the rule they had, and their
record reads as it did. No condition for opening a Board changes: three seated and voting on are asked, as today,
before that event can be written. disc_audience is not touched, so posting, answering, preparing, marking,
moderating and voting ask for a place as they did.
"""
from django.db import migrations

from core.migrations._c500_rule_edits import edit_rules

# sc_pending_row is main's own answer (0167) to "did the transaction that asks write this row?", savepoints and reused
# numbers included. The time is asked as well: an event of an earlier transaction is refused before its number is read.
OPENING = """
CREATE FUNCTION public.disc_board_opening(p_lo bigint,p_circle bigint,p_person bigint,p_cut timestamptz)
RETURNS jsonb LANGUAGE plpgsql STABLE SECURITY INVOKER AS $$
DECLARE v_event record; v_office jsonb;
BEGIN
 IF NOT EXISTS(SELECT FROM public.core_circle c WHERE c.id=p_circle AND c.parent_organism_id=p_lo
   AND c.kind='GOVERNANCE') THEN RETURN NULL; END IF;
 SELECT e.event_uuid,e.action,e.resulting_state,e.enterer_identity_id,e.effective_at,e.recorded_at,e.xmin AS row_xid
   INTO v_event FROM public.core_circlestateevent e WHERE e.circle_id=p_circle ORDER BY e.sequence DESC LIMIT 1;
 IF v_event.action IS DISTINCT FROM 'ACTIVATE' OR v_event.resulting_state IS DISTINCT FROM 'ACTIVE'
   OR v_event.enterer_identity_id IS DISTINCT FROM p_person OR (v_event.effective_at<=p_cut) IS NOT TRUE
   OR (v_event.recorded_at>=public.intevia_clock_transaction()) IS NOT TRUE THEN RETURN NULL; END IF;
 IF public.sc_pending_row(v_event.row_xid) IS NOT TRUE THEN RETURN NULL; END IF;
 IF public.disc_member_state(p_lo,p_person,p_cut) IS DISTINCT FROM 'ACTIVE' THEN RETURN NULL; END IF;
 v_office:=public.disc_office(p_lo,NULL,p_person,p_cut);
 IF v_office IS NULL THEN RETURN NULL; END IF;
 RETURN v_office||jsonb_build_object('route','BOARD_OPENING','opening',v_event.event_uuid);
END $$;
"""

# Each digest is of the rule as 0099 left it, the last migration to change it.
RULES = (
    ("public.disc_source(uuid,bigint,text,timestamptz)", "461116226a11d93f06a57ea9169777154c937a3633d8b3bc5a36e099069c520b",
     "'route','PROVISION');\n   END IF;\n   RETURN NULL;\n",
     "'route','PROVISION');\n   END IF;\n"
     "   -- The Organisation Coordinator, in the act that opens the Board, and nobody else (0303).\n"
     "   RETURN public.disc_board_opening(v_board.organism_id,v_board.circle_id,p_person,p_cut);\n"),
    ("public.disc_execute(jsonb,bigint,bigint,timestamptz)", "e4e3472e82dbe447f3fa4831e92e22b6139005d67d0648f94fcd0d28fb7a6edb",
     "v_conflict_schema text;\nBEGIN", "v_conflict_schema text; v_opening jsonb;\nBEGIN",
     ("p_actor,'PROBATIONARY',v_stamp) THEN\n   RAISE EXCEPTION 'DISC_UNAVAILABLE' USING ERRCODE='23514'; END IF;\n",
      "p_actor,'PROBATIONARY',v_stamp) THEN\n"
      "   -- One way in without a place: the Organisation Coordinator, in the act that opens the Board (0303).\n"
      "   IF v_op='PROVISION' THEN v_opening:=public.disc_board_opening(v_lo.id,v_circle,p_actor,v_stamp); END IF;\n"
      "   IF v_opening IS NULL THEN RAISE EXCEPTION 'DISC_UNAVAILABLE' USING ERRCODE='23514'; END IF;\n"
      " END IF;\n"),
     ("   IF public.disc_member_state(v_lo.id,p_actor,v_stamp)='ACTIVE' THEN\n     v_source:=",
      "   IF v_opening IS NOT NULL THEN v_source:=v_opening;\n"
      "   ELSIF public.disc_member_state(v_lo.id,p_actor,v_stamp)='ACTIVE' THEN\n     v_source:=")),
)


def install(apps, editor):
    # A rule that is not its pinned text stops the migration, and nothing is changed.
    editor.execute(OPENING, params=None)
    edit_rules(editor, RULES, forward=True)


class Migration(migrations.Migration):
    dependencies = [("core", "0302_are_you_yourself_on_that_board")]
    operations = [migrations.RunPython(install)]

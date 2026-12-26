"""One answer for the Board's Coordinator, and one open election for one office (direction 231, findings 7 and 8).

disc_office, last changed by 0253 (ruling XC3): on a Board with a Chair in office the Chair is the Board's
Coordinator and nobody else is. 0253 asked for the Chair only where the person asked about held no seated Circle
Coordinator office, so a Board with both had two answers.

What becomes of somebody seated as the Board's own Coordinator when this runs: their office is not ended and
nothing on their record is changed. While the Board has no Chair they are its Coordinator, as they were, and no
Organisation Coordinator stands in. While it has a Chair, the Chair does that work, and the Board's page says so
with their name (core/election_pages.py, boards_coordinator). A Circle that is not a Board is answered as before.

cq_input, last changed by 0255: a call for the election of an office is refused while an election for the same
office of the same organisation is open. It stands beside the rule that a vacancy is called once. Seats on the
Board are not touched. Forward only.
"""
from django.db import migrations

from core.migrations._c500_rule_edits import edit_rules

RULES = (
    ("public.disc_office(bigint,bigint,bigint,timestamptz)", "d39327e469b88a6b27e7e018e625862fe5692834023face046c6778d19288574",
     " v_as text; v_chair bigint;", " v_as text; v_chair bigint; v_board uuid;",
     (" IF v_assignment IS NULL AND p_circle IS NOT NULL THEN\n   SELECT c.circle_uuid INTO v_circle\n",
      " IF p_circle IS NOT NULL THEN\n   SELECT c.circle_uuid INTO v_board\n"),
     ("   IF v_circle IS NOT NULL THEN\n", "   IF v_board IS NOT NULL THEN\n     v_circle:=v_board;\n"),
     ("     ELSIF NOT EXISTS(SELECT FROM public.circle_holders(p_circle,p_cut,p_cut)) THEN",
      "     ELSIF v_assignment IS NULL AND NOT EXISTS(SELECT FROM public.circle_holders(p_circle,p_cut,p_cut)) THEN")),
    ("public.cq_input()", "64fa61c295ae35951c81b579441a5c73c3afcbc2d196c06431d5c8d098ef8373",
     "      PERFORM public.cq_refuse('ELECT_VACANCY_USED'); END IF;\n",
     """      PERFORM public.cq_refuse('ELECT_VACANCY_USED'); END IF;
   IF public.elect_plan(NEW.organism_id,NEW.board_uuid,NEW.request->'attachment',v_stamp)->>'type'='OFFICE'
      AND EXISTS(SELECT FROM public.core_cqact i JOIN public.cq_phases h ON h.thread_uuid=i.thread_uuid
       WHERE i.organism_id=NEW.organism_id AND i.operation='INITIATE' AND i.thread_uuid<>NEW.thread_uuid
       AND i.request->'attachment'->>'kind'='ELECTION' AND h.phase IN ('PREPARATION','CLARITY','VOTING')
       AND i.request->'attachment'->'spec'->>'place'=NEW.request->'attachment'->'spec'->>'place') THEN
      PERFORM public.cq_refuse('ELECT_ALREADY_OPEN'); END IF;
"""),
)


def install(apps, editor):
    """Edits ``disc_office`` and ``cq_input``. A rule that differs from its pinned text stops the migration."""
    edit_rules(editor, RULES, forward=True)


class Migration(migrations.Migration):
    """Makes the Chair the only one who acts for a Board that has a Chair, even where somebody else is seated as its
    Coordinator, and refuses to call an election for an office while another for it is open. Forward only."""
    dependencies = [("core", "0255_a_nominees_acceptance_makes_the_office_record")]
    operations = [migrations.RunPython(install)]

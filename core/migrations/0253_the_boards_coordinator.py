"""The Board's Coordinator: its Chair, and until there is a Chair, an Organisation Coordinator stands in (ruling XC3).

Main has one reader for "the Coordinator of this Circle", ``disc_office``. No Board founded on the web has a seated
Coordinator, so for a Board that reader answered nobody, and an election could not be called. This is a reading and
not a seat: nothing is written when a Chair takes office or leaves it, so nothing can be missed or be late.

For a Board (a GOVERNANCE Circle) that is open, where the person holds no seated Coordinator office:

1. the Board has one Chair in office at that moment (main's own ``cmt_board_chair``): the Chair is the Board's
   Coordinator, and nobody else;
2. it has no Chair, and no seated Coordinator either: each Organisation Coordinator stands in (main's own
   ``circle_lo_office``).

The answer keeps its route, CIRCLE_COORDINATOR, so every list of routes stands as it is, and gains one fact, ``as``:
CHAIR or ORGANISATION_COORDINATOR_STANDING_IN. Its reference is the office the person truly holds: the Chair's
own, or the Organisation Coordinator's own. Every act that records its source therefore records who acted, and as what.

The rule first asks one short question (0246): could this person hold such an office here at all? For a Circle and for
the organisation it stays as it is. For a Board, the Chair and an Organisation Coordinator pass it too, for neither
needs a Coordinator's seat in the Board. Everybody else is answered "no office" at once, so Home stays quick.

It gives nobody a place on the Board and nobody a vote. Forward-only (practice item 340).
"""
from django.db import migrations

from core.migrations._c500_rule_edits import edit_rules

DISC_OFFICE = "public.disc_office(bigint,bigint,bigint,timestamptz)"
PIN = "c383c609beb42af2c6c32b61dc6d49b31c45e4988fd4146fcec0338f35dd4097"

DECLARED = ("DECLARE v_assignment uuid; v_organism uuid; v_circle uuid;",
            "DECLARE v_assignment uuid; v_organism uuid; v_circle uuid; v_as text; v_chair bigint;")

STANDS_IN = ("""   ORDER BY a.id LIMIT 1;
 END IF;
""",
             """   ORDER BY a.id LIMIT 1;
 END IF;
 IF v_assignment IS NULL AND p_circle IS NOT NULL THEN
   SELECT c.circle_uuid INTO v_circle
   FROM public.core_circle c JOIN public.core_livingorganism lo ON lo.id=c.parent_organism_id
   WHERE c.id=p_circle AND c.parent_organism_id=p_lo AND c.kind='GOVERNANCE'
     AND public.circle_effective_state(c.id,p_cut,p_cut)='ACTIVE'
     AND public.s015_fold_effective_state('core_livingorganism',p_lo,p_cut,p_cut)='ACTIVE'
     AND public.c2_basis_in_force(lo.founding_authority_basis_id,p_cut,p_cut)
     AND (NOT lo.platform_root OR public.r_circle_root_qualified(p_lo,p_cut,p_cut));
   IF v_circle IS NOT NULL THEN
     v_chair:=public.cmt_board_chair(p_lo,p_cut,p_cut);
     IF v_chair IS NOT NULL THEN
       SELECT a.assignment_uuid INTO v_assignment FROM public.core_contextualroleassignment a
       JOIN public.core_organismmembership m ON m.id=a.membership_id
       WHERE a.id=v_chair AND m.identity_id=p_person AND m.living_organism_id=p_lo;
       v_as:='CHAIR';
     ELSIF NOT EXISTS(SELECT FROM public.circle_holders(p_circle,p_cut,p_cut)) THEN
       v_assignment:=public.circle_lo_office(p_lo,p_person,p_cut,p_cut);
       v_as:='ORGANISATION_COORDINATOR_STANDING_IN';
     END IF;
   END IF;
 END IF;
""")

SAYS_AS = ("""   'route',CASE WHEN p_circle IS NULL THEN 'COORDINATOR_ROUTE' ELSE 'CIRCLE_COORDINATOR' END);""",
           """   'route',CASE WHEN p_circle IS NULL THEN 'COORDINATOR_ROUTE' ELSE 'CIRCLE_COORDINATOR' END)
   ||CASE WHEN v_as IS NULL THEN '{}'::jsonb ELSE jsonb_build_object('as',v_as) END;""")

# Whoever has never been given an office below cannot be answered by anything after it, on a Board or elsewhere.
MAY_HOLD = (""" -- Every answer below needs a Coordinator's seat given to this person in this very place.
""",
            """ -- Every answer below needs an office given to this person: a Coordinator's seat in this very place or, for a
 -- Board, the Chair's office or an Organisation Coordinator's.
""")
MAY_LEAD_A_BOARD = ("""AND r.code='COORDINATOR'
     AND a.circle_id IS NOT DISTINCT FROM p_circle) THEN RETURN NULL; END IF;""",
                    """AND (
     (r.code='COORDINATOR' AND a.circle_id IS NOT DISTINCT FROM p_circle)
     OR ((r.code='CHAIR' OR (r.code='COORDINATOR' AND a.circle_id IS NULL)) AND EXISTS(SELECT FROM public.core_circle c
       WHERE c.id=p_circle AND c.parent_organism_id=p_lo AND c.kind='GOVERNANCE')))) THEN RETURN NULL; END IF;""")

RULES = [(DISC_OFFICE, PIN, *DECLARED, MAY_HOLD, MAY_LEAD_A_BOARD, STANDS_IN, SAYS_AS)]


def forward(apps, schema_editor):
    """Edits ``disc_office`` so that it answers for an open Board as well. A rule that differs from its pinned text
    stops the migration."""
    edit_rules(schema_editor, RULES, forward=True)


class Migration(migrations.Migration):
    """Gives a Board a Coordinator who acts without a seat: its Chair or, where there is neither a Chair nor anybody
    seated, each Organisation Coordinator (ruling XC3). 0257 and 0259 change this answer again. Forward only."""
    dependencies = [("core", "0246_reading_a_circle_asks_for_an_office_only_when_it_needs_one")]
    operations = [migrations.RunPython(forward)]

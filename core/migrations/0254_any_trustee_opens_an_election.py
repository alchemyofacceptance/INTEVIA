"""Any trustee opens an election on their own Board (rulings VT1, VU1), and a stand-in who is no trustee reads no
Board category kept for Coordinators (direction 192, box 2).

1. ``cmt_admin`` answers for a trustee, for the one act INITIATE: an election for an office, held by the Board
   itself (no transfer of it stands), on the Board's own discussion board, for a person who holds a place on that
   Board now and is an active member. The answer is the person, as a member, with the route BOARD_TRUSTEE and their
   own seat, so the record says they acted as a trustee. It is given inside the one rule that is told the act, so
   it cannot reach running the election (prepared, extend, close, proceed, open the vote), election settings, or
   passing an election to a committee. Who may nominate another stays the organisation's own election rule.

2. ``disc_audience``: an Organisation Coordinator who stands in as the Board's Coordinator (migration 0253) and has
   no place on the Board is not in the audience of a category kept for Coordinators.

Forward-only (practice item 340). No table, no trigger, no REVOKE.
"""
from django.db import migrations

from core.migrations._c500_rule_edits import edit_rules

RULES = [
    ('public.cmt_admin(bigint,uuid,jsonb,bigint,timestamptz,uuid,text)', '9d86f6d08f595dc013ab27891839d5b30664d21ebcdd804fb9e2ba32f8419170',
     " IF g.transfer->>'committee_binding' IS NULL THEN RETURN normal_; END IF;",
     " IF g.transfer->>'committee_binding' IS NULL THEN\n   IF normal_ IS NULL AND p_op='INITIATE' AND g.act_uuid IS NULL\n      AND public.elect_plan(p_lo,p_board,p_att,p_at)->>'type'='OFFICE' THEN\n     SELECT jsonb_build_object('kind','MEMBER','reference',p_person,'route','BOARD_TRUSTEE',\n            'seat',t.participation_uuid,'circle',c.circle_uuid) INTO normal_\n     FROM public.core_discboard b JOIN public.core_circle c ON c.id=b.circle_id\n     JOIN public.core_circleparticipation t ON t.circle_id=c.id\n     JOIN public.core_organismmembership om ON om.id=t.membership_id\n     WHERE b.organism_id=p_lo AND b.board_uuid=p_board AND c.parent_organism_id=p_lo AND c.kind='GOVERNANCE'\n       AND om.identity_id=p_person AND om.living_organism_id=p_lo\n       AND t.effective_at<=p_at AND t.received_at<=p_at AND t.recorded_at<=p_at\n       AND NOT EXISTS(SELECT FROM public.core_circleparticipationend x WHERE x.participation_id=t.id\n         AND x.effective_at<=p_at AND x.received_at<=p_at AND x.recorded_at<=p_at)\n       AND public.circle_effective_state(c.id,p_at,p_at)='ACTIVE'\n       AND public.disc_member_state(p_lo,p_person,p_at)='ACTIVE'\n       AND EXISTS(SELECT FROM public.core_identity i JOIN public.auth_user u ON u.id=i.credential_id\n         WHERE i.id=p_person AND i.access_state='active' AND u.is_active)\n     ORDER BY t.id LIMIT 1;\n   END IF;\n   RETURN normal_;\n END IF;",
     ),
    ('public.disc_audience(bigint,bigint,bigint,text,timestamptz)', 'c699e2aac1b13ef5690d10ecc657b833064d2fa69ccbebfe9f01b70733bb51c0',
     "   RETURN v_office IS NOT NULL;\n END IF;",
     "   RETURN v_office IS NOT NULL\n   AND (v_office->>'as' IS DISTINCT FROM 'ORGANISATION_COORDINATOR_STANDING_IN'\n        OR public.disc_board_place_ok(p_lo,p_circle,p_person,p_cut));\n END IF;",
     ),
]


def forward(apps, schema_editor):
    """Edits ``cmt_admin`` and ``disc_audience``. A rule that differs from its pinned text stops the migration."""
    edit_rules(schema_editor, RULES, forward=True)


class Migration(migrations.Migration):
    """Lets any trustee open an election for an office on their own Board (rulings VT1 and VU1), and keeps a stand-in
    who has no place on the Board out of its Coordinators' categories. Forward only."""
    dependencies = [("core", "0253_the_boards_coordinator")]
    operations = [migrations.RunPython(forward)]

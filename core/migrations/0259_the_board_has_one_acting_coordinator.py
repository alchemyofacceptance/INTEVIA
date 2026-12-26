"""The Board has one acting Coordinator, from one place (direction 245, findings 8 and 12; ruling XC3). Forward only.

His words: "the chair is the board's coordinator, yes. And until there is a chair, the organization's coordinator
stands in."

And, of a Board with no Chair whose Organisation Coordinator is not a trustee, the question was whether "a trustee who
holds the office of the Board's Coordinator" should act, with the election of a Chair as the way on where there is none:
"Agreed." (capture AAD, 25 Dec 2026).

board_leader, one new rule, is the one place. It answers for one person, with the office they truly hold:
1. the Board's Chair in office, where they can act on the Board (board_can_act). While somebody holds that office, nobody
   else: a Chair who cannot act keeps it, and two people who both hold it are not "no Chair" (direction 325, findings 47
   and 48). Then nobody acts, and the pages say why;
2. while nobody holds it, each Organisation Coordinator who is a trustee and can act on the Board (board_can_act);
3. where there is none of those either, each trustee who holds the Board's own Coordinator office;
4. otherwise nobody.
board_chairs, one more new rule, lists everybody who holds the Chair's office now, and whether each can act. Main's
cmt_board_chair gives no name for none and for two alike; it has many readers, so it stays as it is and this one is asked.
disc_office, last changed by 0257, asks it for a Board that is open, so Discussion, elections, the Board's page and every
command get that answer. An office that does not act now is not ended, and its record keeps it. A Circle that is not a
Board is answered as before.

cq_source, never edited by release 2: on a Board, marking a Suggestion as prepared, opening its vote, extending and closing
asked for the Chair alone, so a Board with no Chair had nobody but the author. It now takes the same answer. The act records the office truly held, and as what the person acted.
"""
from django.db import migrations

from core.migrations._c500_rule_edits import edit_rules

CAN_ACT = """
CREATE FUNCTION public.board_can_act(p_lo bigint,p_board bigint,p_person bigint,p_cut timestamptz) RETURNS boolean LANGUAGE sql STABLE AS $$
 SELECT public.disc_board_place_ok(p_lo,p_board,p_person,p_cut)
    AND coalesce(public.disc_member_state(p_lo,p_person,p_cut)='ACTIVE',false)
    AND EXISTS(SELECT FROM public.core_identity i JOIN public.auth_user u ON u.id=i.credential_id
      WHERE i.id=p_person AND i.access_state='active' AND u.is_active)
$$;
"""

CHAIRS = """
CREATE FUNCTION public.board_chairs(p_lo bigint,p_board bigint,p_cut timestamptz)
RETURNS TABLE(office uuid,person bigint,on_board boolean,can_act boolean) LANGUAGE sql STABLE AS $$
 SELECT a.assignment_uuid,m.identity_id,public.disc_board_place_ok(p_lo,p_board,m.identity_id,p_cut),
        public.board_can_act(p_lo,p_board,m.identity_id,p_cut)
 FROM public.core_contextualroleassignment a
 JOIN public.core_organismroledefinition d ON d.id=a.role_definition_id
 JOIN public.core_organismmembership m ON m.id=a.membership_id AND m.living_organism_id=p_lo
 WHERE d.living_organism_id=p_lo AND d.kind='BOARD_OFFICE' AND d.scope='LIVING_ORGANISM' AND d.code='CHAIR'
 AND public.elect_office_effective(a.id,p_cut,p_cut)
$$;
"""

LEADER = """
CREATE FUNCTION public.board_leader(p_lo bigint,p_board bigint,p_person bigint,p_cut timestamptz,p_seated uuid) RETURNS jsonb LANGUAGE plpgsql STABLE AS $$
DECLARE v_chairs integer; v_office uuid;
BEGIN
 SELECT count(*),(array_agg(c.office) FILTER (WHERE c.person=p_person AND c.can_act))[1] INTO v_chairs,v_office
 FROM public.board_chairs(p_lo,p_board,p_cut) c;
 IF v_chairs>0 THEN
   RETURN CASE WHEN v_chairs=1 AND v_office IS NOT NULL THEN jsonb_build_object('office',v_office,'as','CHAIR') END;
 END IF;
 IF NOT public.board_can_act(p_lo,p_board,p_person,p_cut) THEN RETURN NULL; END IF;
 v_office:=public.circle_lo_office(p_lo,p_person,p_cut,p_cut);
 IF v_office IS NOT NULL THEN
   RETURN jsonb_build_object('office',v_office,'as','ORGANISATION_COORDINATOR_STANDING_IN');
 END IF;
 -- p_seated is this person's own office of the Board's Coordinator, as disc_office has just read it.
 IF p_seated IS NULL OR EXISTS(SELECT FROM public.core_circleparticipation p
     JOIN public.core_organismmembership m ON m.id=p.membership_id
     WHERE p.circle_id=p_board AND m.living_organism_id=p_lo
       AND public.board_can_act(p_lo,p_board,m.identity_id,p_cut)
       AND public.circle_lo_office(p_lo,m.identity_id,p_cut,p_cut) IS NOT NULL) THEN RETURN NULL; END IF;
 RETURN jsonb_build_object('office',p_seated,'as','BOARDS_COORDINATOR_NO_CHAIR');
END $$;
"""

RULES = (
    ("public.disc_office(bigint,bigint,bigint,timestamptz)", "a448e09013a481e9198b3c4af2eda8755a818956ab2c9bd48f9456174c37efac",
     " v_as text; v_chair bigint; v_board uuid;", " v_as text; v_leads jsonb; v_board uuid;",
     ("""     v_circle:=v_board;
     v_chair:=public.cmt_board_chair(p_lo,p_cut,p_cut);
     IF v_chair IS NOT NULL THEN
       SELECT a.assignment_uuid INTO v_assignment FROM public.core_contextualroleassignment a
       JOIN public.core_organismmembership m ON m.id=a.membership_id
       WHERE a.id=v_chair AND m.identity_id=p_person AND m.living_organism_id=p_lo;
       v_as:='CHAIR';
     ELSIF v_assignment IS NULL AND NOT EXISTS(SELECT FROM public.circle_holders(p_circle,p_cut,p_cut)) THEN
       v_assignment:=public.circle_lo_office(p_lo,p_person,p_cut,p_cut);
       v_as:='ORGANISATION_COORDINATOR_STANDING_IN';
     END IF;
""", """     v_circle:=v_board;
     v_leads:=public.board_leader(p_lo,p_circle,p_person,p_cut,v_assignment);
     v_assignment:=(v_leads->>'office')::uuid;
     v_as:=v_leads->>'as';
""")),
    ("public.cq_source(bigint,uuid,uuid,text,bigint,timestamptz)", "d068597487c614f383023e529b3f69dad00e6b76171bb49a7a934028f6b1ea65",
     " v_caller bigint:=p_person;\n", " v_caller bigint:=p_person; v_stands_in jsonb;\n",
     (""" IF p_op IN ('PREPARED','PROCEED','EXTEND','CLOSE') AND EXISTS (
""", """ v_stands_in:=CASE WHEN v_office->>'as' IN ('ORGANISATION_COORDINATOR_STANDING_IN','BOARDS_COORDINATOR_NO_CHAIR') THEN v_office END;
 IF p_op IN ('PREPARED','PROCEED','EXTEND','CLOSE') AND EXISTS (
"""),
     ("""       AND (grant_.act_uuid IS NULL OR (grant_.transfer->>'holder_circle')::bigint=c.id);
""", """       AND (grant_.act_uuid IS NULL OR (grant_.transfer->>'holder_circle')::bigint=c.id);
   v_office:=coalesce(v_office,v_stands_in);
""")),
)


def install(apps, editor):
    """Edits ``disc_office`` and ``cq_source`` to take the answer of ``board_leader``. A rule that differs from its
    pinned text stops the migration."""
    edit_rules(editor, RULES, forward=True)


class Migration(migrations.Migration):
    """Adds the one rule for who acts for a Board (``board_leader``): its Chair, then each Organisation Coordinator
    who is a trustee, then a trustee seated as its Coordinator, and nobody while a Chair in office cannot act (rulings
    XC3 and AAD1). Whoever stands in may also prepare, extend, close and open the Board's votes. Forward only."""
    dependencies = [("core", "0258_two_answers_two_people")]
    operations = [migrations.RunSQL(CAN_ACT), migrations.RunSQL(CHAIRS), migrations.RunSQL(LEADER), migrations.RunPython(install)]

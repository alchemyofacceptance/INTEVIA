"""A Finance, Operations or Applications Circle finds its Coordinator again (direction 246, box 2).

His ruling of 4 November 2026: while a Circle has no Coordinator, an Organisation Coordinator may join it and take the
office, or appoint a consenting member who has joined. A General Circle could; these three could not, because the
engine knew no other nominator than a sitting Circle Coordinator. Four installed rules change, each at the named line,
and each is pinned to the installed predecessor text. No trigger, no table, no row.

public.circle_vacant           the three kinds can be without a Coordinator too, also when nobody is left in one: a
                               General Circle closes with its last member, and these do not.
public.u4a_issuer              while the office is empty the one who may nominate and appoint is the Organisation
                               Coordinator, and only then may they name themself. Every other test it makes stands: the
                               Board's veto, the seven days to answer, consent, standing, one office for one person.
public.u4a_proved              an office that its holder took this way is a proved one.
public.sbg_guard_circleparticipation_occupancy
                               a place made for taking the office counts only with that office, in these kinds' own form.

What does not change: with an active Board, no one Coordinator fills this office alone.
Forward-only (practice item 340)."""

from django.db import migrations

from core.migrations._c500_rule_edits import edit_rules

VACANT = " WHERE x.id=c AND x.kind='GENERIC' AND ("
VACANT_NEW = " WHERE x.id=c AND x.kind IN ('GENERIC','APPLICATION','FINANCE','OPERATIONS') AND ("
PEOPLED = "    AND EXISTS(SELECT FROM public.core_circleparticipation p WHERE p.circle_id=c\n"
PEOPLED_NEW = "    AND (x.kind<>'GENERIC' OR EXISTS(SELECT FROM public.core_circleparticipation p WHERE p.circle_id=c\n"
SEATED = "               AND public.circle_place_at(c,p.membership_id,at_time,known))\n"
SEATED_NEW = "               AND public.circle_place_at(c,p.membership_id,at_time,known)))\n"

ISSUER = "   ON issuer.assignment_uuid=public.u4j_office(c.id,p_actor,p_cut,p_known)\n"
ISSUER_NEW = """   ON issuer.assignment_uuid=CASE WHEN public.circle_vacant(c.id,p_key,p_cut,p_known)
           AND NOT public.cmt_empty(c.id,p_cut,p_known)
      THEN public.circle_lo_office(lo.id,p_actor,p_cut,p_known)
      ELSE public.u4j_office(c.id,p_actor,p_cut,p_known) END
"""
OTHER = "   AND p_actor<>p_subject AND public.circle_effective_state("
OTHER_NEW = "   AND (p_actor<>p_subject OR issuer.circle_id IS NULL) AND public.circle_effective_state("
AGREED = """        AND EXISTS (SELECT FROM public.core_organismmembership m
           JOIN public.core_officeappointmentconsent k ON k.nominee_membership_id=m.id
"""
AGREED_NEW = """        AND (issuer.circle_id IS NULL AND p_actor=p_subject AND public.circle_office_consent(a.id,p_cut,p_known)=p.event_uuid
         AND EXISTS (SELECT FROM public.core_organismmembership m
           WHERE m.id=a.membership_id AND m.identity_id=p_subject AND m.living_organism_id=lo.id
             AND public.c1b_period_at(m.id,p.effective_at,p.recorded_at)=public.c1b_period_at(m.id,p_cut,p_known)
             AND public.circle_office_place(c.id,m.id,p.evidence_reference,p_cut,p_known))
         OR EXISTS (SELECT FROM public.core_organismmembership m
           JOIN public.core_officeappointmentconsent k ON k.nominee_membership_id=m.id
"""
IN_TIME = "             AND public.u4a_in_time(p.recorded_at,k.recorded_at))\n"
IN_TIME_NEW = "             AND public.u4a_in_time(p.recorded_at,k.recorded_at)))\n"

PROVED = " ELSE EXISTS(SELECT FROM public.core_governeddetermination d\n"
PROVED_NEW = """ WHEN c.kind IN ('APPLICATION','FINANCE','OPERATIONS') AND EXISTS (
       SELECT FROM public.core_contextualroleassignmentstateevent e
       JOIN public.core_contextualroleassignmentstateevent p ON p.id=e.predecessor_id AND p.sequence=1
       WHERE e.assignment_id=a.id AND e.action='ASSIGN' AND e.sequence=2
         AND e.effective_at<=p_cut AND e.received_at<=p_known AND e.recorded_at<=p_known
         AND p.actor_id=m.identity_id AND e.enterer_identity_id=m.identity_id
         AND e.evidence_reference='cw1:'||p.event_uuid||':'||p.event_uuid
         AND public.circle_office_place(c.id,m.id,p.evidence_reference,p_cut,p_known))
 THEN true
""" + PROVED

TAKEN = "         AND split_part(assigned.evidence_reference,'|',7)='CB1') THEN\n"
ISSUED = "         AND split_part(assigned.evidence_reference,'|',2)=issuer.assignment_uuid::text\n"
ISSUED_NEW = """         AND (assigned.evidence_reference='cw1:'||proposal.event_uuid||':'||proposal.event_uuid
              AND assigned.authority_decision_reference=(SELECT public.circle_office_decision(issuer.assignment_uuid,
                  x.circle_uuid,'APPOINT:'||a.assignment_uuid||':NONE',NEW.enterer_identity_id,NEW.enterer_identity_id)
                  FROM public.core_circle x WHERE x.id=NEW.circle_id AND x.kind IN ('APPLICATION','FINANCE','OPERATIONS'))
           OR split_part(assigned.evidence_reference,'|',2)=issuer.assignment_uuid::text
"""
TAKEN_NEW = "         AND split_part(assigned.evidence_reference,'|',7)='CB1')) THEN\n"

RULES = (
    ("public.circle_vacant(bigint,uuid,timestamptz,timestamptz)",
     "39a2fe1048f2916ab196e71fc16f645350ffc2b88626c7b268c7ac79bc272576",
     VACANT, VACANT_NEW, (PEOPLED, PEOPLED_NEW), (SEATED, SEATED_NEW)),
    ("public.u4a_issuer(bigint,bigint,bigint,uuid,text,timestamptz,timestamptz)",
     "0e5707f6fe26733251ebce1f4caf4b68db8af126456019b54b29b006a9c8b82d",
     ISSUER, ISSUER_NEW, (OTHER, OTHER_NEW), (AGREED, AGREED_NEW), (IN_TIME, IN_TIME_NEW)),
    ("public.u4a_proved(bigint,bigint,uuid,timestamptz,timestamptz)",
     "b07df65019316c0bb58648262080ceebbe26001370137c533faef0ce28eb9cb8", PROVED, PROVED_NEW),
    ("public.sbg_guard_circleparticipation_occupancy()",
     "4520bd9c8b3d6059a7eaa8da54d5ead652c0a639e06864fcdb948b0204d0daaa", ISSUED, ISSUED_NEW, (TAKEN, TAKEN_NEW)),
)


def install(apps, editor):
    edit_rules(editor, RULES, forward=True)


class Migration(migrations.Migration):
    dependencies = [("core", "0362_circle_office_set_aside")]
    operations = [migrations.RunPython(install)]

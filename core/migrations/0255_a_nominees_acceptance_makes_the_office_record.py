"""A nominee's own acceptance makes the office's record (direction 192, box 2; the design of direction 190, box 2).

Main lets any member put their own name on an office's record, and asks for an Organisation Coordinator to put
forward somebody else. So a trustee who names another trustee could not complete a nomination. Now:

1. ``elect_nomination``: a nomination of **another** person for an office may carry no office record. A person's
   nomination of themselves carries their own, as before. A nomination that names an office record is checked as
   before.
2. ``elect_nomination``: where the nomination carried none, the nominee's ELECT_CONSENT must carry the nominee's own
   proposal of themselves for that office: made by them, for them, for the election's office, and still proposed.
   It is kept in the consent's own facts.
3. ``cq_input``: ELECT_CONSENT may carry ``assignment``.
4. ``elect_slate``: a name goes to the vote with the office record from its consent where its nomination has none.
   Everything that reads the slate afterwards (the winner, the seating, a withdrawal) reads it from there.

The nominee's consent then rests on two acts of their own: the proposal they made of themselves, which the slate
already reads as consent, and their ELECT_CONSENT. Forward-only (practice item 340). No table, no trigger, no REVOKE.
"""
from django.db import migrations

from core.migrations._c500_rule_edits import edit_rules

RULES = [
    ('public.elect_nomination(core_cqact,timestamptz)', '2c42c559c3514a210f2b4555a045289a8f2cbd3fc7a88d706f6dbdcd6f4b5664',
     "      IF assignment_ IS NULL THEN PERFORM public.cq_refuse('ELECT_CANDIDATE'); END IF;\n   ELSIF p_act.request->>'assignment' IS NOT NULL",
     "      IF assignment_ IS NULL AND (p_act.request->>'assignment' IS NOT NULL OR member_.identity_id=p_act.actor_id)\n      THEN PERFORM public.cq_refuse('ELECT_CANDIDATE'); END IF;\n   ELSIF p_act.request->>'assignment' IS NOT NULL",
     (" RETURN jsonb_build_object('nomination',nom.act_uuid,'person',nom.facts->'person');\nEND ",
      " IF p_act.operation='ELECT_CONSENT' AND nom.facts->>'assignment' IS NULL THEN\n   plan:=public.elect_plan(p_act.organism_id,p_act.board_uuid,att,p_cut);\n   IF plan->>'type'='OFFICE' THEN\n     SELECT a.assignment_uuid INTO assignment_ FROM public.core_contextualroleassignment a\n      JOIN public.core_contextualroleassignmentstateevent e ON e.assignment_id=a.id AND e.sequence=1 AND e.action='PROPOSE'\n      JOIN public.core_organismmembership om ON om.id=a.membership_id\n      WHERE a.assignment_uuid::text=p_act.request->>'assignment' AND om.identity_id=p_act.actor_id\n       AND om.living_organism_id=p_act.organism_id AND e.actor_id=p_act.actor_id\n       AND a.role_definition_id=(plan->>'role_id')::bigint\n       AND public.s015_fold_effective_state('core_contextualroleassignment',a.id,p_cut,p_cut)='PROPOSED';\n     IF assignment_ IS NULL THEN PERFORM public.cq_refuse('ELECT_CANDIDATE'); END IF;\n     RETURN jsonb_build_object('nomination',nom.act_uuid,'person',nom.facts->'person','assignment',assignment_);\n   END IF;\n END IF;\n IF p_act.request->>'assignment' IS NOT NULL THEN PERFORM public.cq_refuse('CQ_INPUT'); END IF;\n RETURN jsonb_build_object('nomination',nom.act_uuid,'person',nom.facts->'person');\nEND "),
     ),
    ('public.cq_input()', 'b3d034186e467df47bfc08df7ffedf4fb97a006aa76d6674bfa898fbf1fcc4cb',
     "WHEN 'ELECT_CONSENT' THEN ARRAY['nomination'] WHEN 'ELECT_WITHDRAW'",
     "WHEN 'ELECT_CONSENT' THEN ARRAY['nomination','assignment'] WHEN 'ELECT_WITHDRAW'",
     ),
    ('public.elect_slate(uuid,jsonb,timestamptz)', '5f132f64d27d569409318885ba55392d40c667bf37a7fe35373fbf5f11a3624a',
     " SELECT coalesce(jsonb_agg(n.facts||jsonb_build_object('nomination',n.act_uuid,'consent',",
     " SELECT coalesce(jsonb_agg(n.facts||(CASE WHEN n.facts->>'assignment' IS NULL AND c.facts->>'assignment' IS NOT NULL\n   THEN jsonb_build_object('assignment',c.facts->'assignment') ELSE '{}'::jsonb END)||jsonb_build_object('nomination',n.act_uuid,'consent',",
     (" WHERE a.assignment_uuid::text=n.facts->>'assignment' AND a.role_definition_id=(p_plan->>'role_id')::bigint",
      " WHERE a.assignment_uuid::text=coalesce(n.facts->>'assignment',c.facts->>'assignment') AND a.role_definition_id=(p_plan->>'role_id')::bigint"),
     ),
]


def forward(apps, schema_editor):
    """Edits ``elect_nomination``, ``cq_input`` and ``elect_slate``. A rule that differs from its pinned text stops
    the migration."""
    edit_rules(schema_editor, RULES, forward=True)


class Migration(migrations.Migration):
    """Lets one person nominate another for an office without an office record: the nominee's acceptance then carries
    their own proposal, and the slate takes it from there. Forward only."""
    dependencies = [("core", "0254_any_trustee_opens_an_election")]
    operations = [migrations.RunPython(forward)]

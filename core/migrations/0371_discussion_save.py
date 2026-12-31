# Keep all immediate and deferred proofs. Change only the way their inputs are read.
from django.db import migrations

from core.migrations._c500_rule_edits import edit_rules

# These are pinned edits to 0370. No owner, grants, volatility or search path changes.
RULES = (
    # Only the office branch consumes this value. Audience and place checks still precede it.
    ("public.discp_source(jsonb,bigint,timestamptz)",
     "1aa7c9eb71b4ba4da9bb1ef937ce343ee96d6d21d784c49035f1c2923d27e7db",
     ' v_office jsonb; v_op',
     ' v_op',
     (""" v_office:=public.disc_office(v_board.organism_id,v_board.circle_id,p_person,p_cut);
""",
     ''),
     ('THEN RETURN v_office;',
     'THEN RETURN public.disc_office(v_board.organism_id,v_board.circle_id,p_person,p_cut);')),
    # Visibility and quotation are the only two decisions here that depend on the office.
    ("public.discp_validate(jsonb,bigint,timestamptz)",
     "6bd99359c97b1ad551e8e53f2296dbd83092e03c84a94ef1e7fb5ef8a9dcc252",
     'v_office:=public.disc_office(v_board.organism_id,v_board.circle_id,p_person,p_cut) IS NOT NULL;',
     'v_office:=false;',
     (" IF v_op='REPLY' AND v_thread.closed",
     """ IF (v_op IN ('REPLY','EDIT') AND (v_first.coordinator_hidden OR
     (v_op='EDIT' AND (v_post.author_hidden OR v_post.coordinator_hidden))))
     OR (v_op IN ('START','REPLY','EDIT') AND p_payload->>'quote' IS NOT NULL) THEN
   v_office:=public.disc_office(v_board.organism_id,v_board.circle_id,p_person,p_cut) IS NOT NULL;
 END IF;
 IF v_op='REPLY' AND v_thread.closed""")),
    # A recorded CARE action requires this kind in its exact authority JSON. Keep the full
    # matcher for every candidate. An ordinary transport can never satisfy that equality.
    ("public.discp_event_matches(public.core_livingorganismevent)",
     "e6f8dc0d7a28469d8558e475e794e3772ce10650aed98cec080910e3a1f95b60",
     ' OR public.c500_guidance_recorded(a.act_uuid,a.actor_id)',
     " OR (CASE WHEN a.authority_source->>'kind'='CARE_GUIDANCE' THEN public.c500_guidance_recorded(a.act_uuid,a.actor_id) ELSE false END)",
     ('CASE WHEN public.c500_guidance_recorded(a.act_uuid,a.actor_id)',
     "CASE WHEN (CASE WHEN a.authority_source->>'kind'='CARE_GUIDANCE' THEN public.c500_guidance_recorded(a.act_uuid,a.actor_id) ELSE false END)")),
    # A seat query cannot find a row without its own two inner joins. Board leadership still follows.
    ("public.disc_office(bigint,bigint,bigint,timestamptz)",
     "3dc71bd2ccfab1e38c6b19dcb1cd4ed2db3f56efca33953c8b17d5633a2ef73a",
     """ ELSE
   SELECT a.assignment_uuid,c.circle_uuid INTO v_assignment,v_circle""",
     """ ELSIF EXISTS(SELECT FROM public.core_organismmembership m
   JOIN public.core_contextualroleassignment a ON a.membership_id=m.id
   WHERE m.living_organism_id=p_lo AND m.identity_id=p_person AND a.circle_id=p_circle) THEN
   SELECT a.assignment_uuid,c.circle_uuid INTO v_assignment,v_circle"""),
    # The generic branch already requires this exact kind. Give the planner a one-time filter.
    ("public.circle_holders(bigint,timestamptz,timestamptz)",
     "dd192e51f0d04f63eb3e54774b5f9ac507741606b49331dbe0684fe84ce8beb3",
     'SELECT g.member,g.person FROM public.circle_generic_offices(c_id,at_time,known) g',
     """SELECT g.member,g.person FROM public.circle_generic_offices(c_id,at_time,known) g
 WHERE EXISTS(SELECT FROM public.core_circle z WHERE z.id=c_id AND z.kind='GENERIC')"""),
    # Only the organisation has this shortcut. In particular keep the Circle reducer intact.
    ("public.s015_fold_effective_state(text,bigint,timestamptz,timestamptz)",
     "639b343a5c0406e69faec984ea879eff801dd52680c2457757038e1dc4231625",
     'public.s015_reduce_projection(p_token, public.s015_eligible_event_ids(p_token, p_anchor_id, p_state_at, p_known_at))',
     """CASE WHEN p_token='core_livingorganism' THEN (
      SELECT e.resulting_state::text FROM public.core_livingorganismevent e
      WHERE e.living_organism_id=p_anchor_id AND e.effective_at<=p_state_at
        AND e.received_at<=p_known_at AND e.recorded_at<=p_known_at
      ORDER BY e.effective_at DESC,e.occurred_at DESC,e.received_at DESC,
               e.recorded_at DESC,e.sequence DESC,e.event_uuid DESC LIMIT 1)
    ELSE public.s015_reduce_projection(p_token, public.s015_eligible_event_ids(p_token, p_anchor_id, p_state_at, p_known_at)) END"""),
    # Serialise a typed whole row in catalogue order. Compute the column rules once per set.
    # Unsupported shapes continue through the original strict reader, including its refusals.
    ("public.s015_event_set_preimage(text,bigint,timestamptz,timestamptz)",
     "19c5f64c6b0063bdd8526b6fd3d25c6f338a70abb3502dc0e99d61d9d58d4b9f",
     'v_records text[];',
     'v_records text[]; v_fields text;',
     ('    -- every column of every eligible row travels:',
     """    IF p_token='core_livingorganism' THEN
        -- concat takes two arguments per column and one final closing brace.
        SELECT string_agg(format('%L,%s', (CASE WHEN pos=1 THEN '{' ELSE ',' END) || '"' || attname || '":',
            CASE WHEN atttypid='timestamptz'::regtype THEN
                format('public.s015_canonical_json_ts(t.%I)',attname)
            ELSE format('coalesce(to_json(t.%I)::text,''null'')',attname) END),
            ',' ORDER BY attname COLLATE "C")
        INTO v_fields FROM (
            SELECT attname, atttypid, row_number() OVER (ORDER BY attname COLLATE "C") AS pos
            FROM pg_catalog.pg_attribute
            WHERE attrelid='public.core_livingorganismevent'::regclass AND attnum>0 AND NOT attisdropped
        ) columns_in_order
        HAVING count(*) BETWEEN 1 AND 49 AND bool_and(atttypid IN
            ('timestamptz'::regtype,'uuid'::regtype,'varchar'::regtype,'text'::regtype,
             'int8'::regtype,'int4'::regtype,'int2'::regtype));
        IF v_fields IS NOT NULL THEN
            EXECUTE format(
                'SELECT coalesce(array_agg(concat(%s,''}'')
                    ORDER BY t.effective_at,t.occurred_at,t.received_at,t.recorded_at,t.sequence,t.event_uuid),
                    ''{}''::text[])
                 FROM public.core_livingorganismevent t WHERE t.living_organism_id=$1
                   AND t.effective_at<=$2 AND t.received_at<=$3 AND t.recorded_at<=$3',v_fields)
                INTO v_records USING p_anchor_id,p_state_at,p_known_at;
            RETURN public.s015_canonical_envelope(p_token,v_identity,v_records);
        END IF;
    END IF;
    -- every column of every eligible row travels:""")),
)


def install(apps, editor):
    edit_rules(editor, RULES, forward=True)


class Migration(migrations.Migration):
    dependencies = [("core", "0370_teaching_continues_at_board_activation")]
    operations = [
        migrations.RunSQL("""
            CREATE INDEX lo_effective_order ON public.core_livingorganismevent
            (living_organism_id, effective_at, occurred_at, received_at, recorded_at, sequence, event_uuid);
        """),
        migrations.RunPython(install),
    ]

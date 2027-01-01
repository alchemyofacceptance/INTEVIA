import uuid

import django.db.models.deletion
from django.db import migrations, models

# The Board's voting Policy (direction 794, boxes D1 and C1 of return 456). One function writes the whole text from the
# values, so no Board can adopt words that say 5 and get 7. One table keeps each text that was written, and is never
# changed. One plain table keeps the draft that the Organisation Coordinators work on.
RULES = r"""
-- The values of a voting Policy, checked against the lists. With p_whole every value must be there (a text can be
-- written); without it a value may be missing (a draft that is not finished). It answers with the first fault, or NULL.
CREATE FUNCTION public.board_voting_policy_fault(p_values jsonb, p_whole boolean) RETURNS text
LANGUAGE plpgsql IMMUTABLE SET search_path = pg_catalog, public AS $$
DECLARE k text; item jsonb; line jsonb;
BEGIN
    IF p_values IS NULL OR jsonb_typeof(p_values) <> 'object' THEN RETURN 'values'; END IF;
    FOR k IN SELECT jsonb_object_keys(p_values) LOOP
        IF k NOT IN ('clarity','clear','clear_percent','days','abstain','total','carried','carried_percent','take_part','constitution')
        THEN RETURN k; END IF;
    END LOOP;
    IF p_values ? 'clarity' AND NOT coalesce(p_values->'clarity' IN ('"on"','"off"'), false) THEN RETURN 'clarity'; END IF;
    IF p_values ? 'clear' AND NOT coalesce(p_values->'clear' IN ('"answers"','"all"','"percent"'), false) THEN RETURN 'clear'; END IF;
    IF p_values ? 'total' AND NOT coalesce(p_values->'total' IN ('"all"','"cast"','"part"'), false) THEN RETURN 'total'; END IF;
    IF p_values ? 'carried' AND NOT coalesce(p_values->'carried' IN
        ('"half"','"three_fifths"','"two_thirds"','"three_quarters"','"everyone"','"percent"'), false) THEN RETURN 'carried'; END IF;
    -- How many must take part is the Policy's own only where no clause sets it. Where one does, the text says so and gives no number.
    IF p_values ? 'take_part' AND NOT coalesce(p_values->'take_part' = '"constitution"', false) THEN RETURN 'take_part'; END IF;
    IF p_values ? 'abstain' AND jsonb_typeof(p_values->'abstain') <> 'boolean' THEN RETURN 'abstain'; END IF;
    IF p_values ? 'days' AND NOT coalesce(jsonb_typeof(p_values->'days') = 'number'
        AND p_values->>'days' ~ '^[1-9][0-9]?$' AND (p_values->>'days')::integer BETWEEN 1 AND 28, false) THEN RETURN 'days'; END IF;
    FOREACH k IN ARRAY ARRAY['clear_percent','carried_percent'] LOOP
        IF p_values ? k AND NOT coalesce(jsonb_typeof(p_values->k) = 'number' AND p_values->>k ~ '^[1-9][0-9]{1,2}$'
            AND (p_values->>k)::integer BETWEEN 51 AND 100, false) THEN RETURN k; END IF;
    END LOOP;
    -- A percentage belongs to its choice, and to no other.
    IF (p_values ? 'clear_percent') <> coalesce(p_values->>'clear' = 'percent', false)
       AND (p_whole OR p_values ? 'clear' OR p_values ? 'clear_percent') AND (p_values ? 'clear_percent' OR p_whole)
    THEN RETURN 'clear_percent'; END IF;
    IF (p_values ? 'carried_percent') <> coalesce(p_values->>'carried' = 'percent', false)
       AND (p_values ? 'carried_percent' OR p_whole)
    THEN RETURN 'carried_percent'; END IF;
    -- Without Clarity nobody has to be clear.
    IF p_values->>'clarity' = 'off' AND p_values ? 'clear' THEN RETURN 'clear'; END IF;
    IF p_values ? 'constitution' THEN
        IF jsonb_typeof(p_values->'constitution') <> 'array' OR jsonb_array_length(p_values->'constitution') > 12 THEN RETURN 'constitution'; END IF;
        FOR item IN SELECT jsonb_array_elements(p_values->'constitution') LOOP
            IF jsonb_typeof(item) <> 'object' OR (SELECT count(*) FROM jsonb_object_keys(item)) <> 2
               OR jsonb_typeof(item->'where') <> 'string' OR length(item->>'where') NOT BETWEEN 1 AND 60 OR item->>'where' ~ '[\n\r]'
               OR jsonb_typeof(item->'lines') <> 'array' OR jsonb_array_length(item->'lines') NOT BETWEEN 1 AND 12
            THEN RETURN 'constitution'; END IF;
            FOR line IN SELECT jsonb_array_elements(item->'lines') LOOP
                IF jsonb_typeof(line) <> 'string' OR length(line#>>'{}') NOT BETWEEN 1 AND 300 OR line#>>'{}' ~ '[\n\r]'
                THEN RETURN 'constitution'; END IF;
            END LOOP;
        END LOOP;
    END IF;
    IF p_whole THEN
        FOREACH k IN ARRAY ARRAY['clarity','days','abstain','total','carried'] LOOP
            IF NOT p_values ? k THEN RETURN k; END IF;
        END LOOP;
        IF p_values->>'clarity' = 'on' AND NOT p_values ? 'clear' THEN RETURN 'clear'; END IF;
    END IF;
    RETURN NULL;
END $$;

-- The whole text of a Board's voting Policy, from its values. The same values always give the same text.
CREATE FUNCTION public.board_voting_policy_text(p_values jsonb) RETURNS text
LANGUAGE plpgsql IMMUTABLE SET search_path = pg_catalog, public AS $$
DECLARE fault text := public.board_voting_policy_fault(p_values, true);
        days integer; share text; said text[]; item jsonb; line jsonb; clear text; opens text;
BEGIN
    IF fault IS NOT NULL THEN RAISE EXCEPTION 'BOARD_VOTING_POLICY_VALUE %', fault USING ERRCODE = '23514'; END IF;
    days := (p_values->>'days')::integer;
    share := CASE p_values->>'carried' WHEN 'half' THEN 'More than half of' WHEN 'three_fifths' THEN 'At least three fifths of'
        WHEN 'two_thirds' THEN 'At least two thirds of' WHEN 'three_quarters' THEN 'At least three quarters of'
        WHEN 'everyone' THEN 'All of' ELSE 'At least ' || (p_values->>'carried_percent') || '% of' END;
    said := ARRAY['Board voting rules in Discussion', '',
        'These rules cover the Board’s votes in Discussion where the constitution leaves a choice.',
        'The members’ own votes and elections keep their own rules.', '',
        'Before the vote',
        'Only the author can put a Suggestion forward.'];
    IF p_values->>'clarity' = 'on' THEN
        clear := CASE p_values->>'clear' WHEN 'answers' THEN 'Everyone who answers must be clear about the wording.'
            WHEN 'all' THEN 'Every trustee must be clear about the wording.'
            ELSE 'At least ' || (p_values->>'clear_percent') || '% of all trustees must be clear about the wording.' END;
        opens := CASE p_values->>'clear' WHEN 'answers' THEN 'The vote opens only if more than half of all trustees are clear.'
            WHEN 'all' THEN 'The vote opens only if every trustee is clear.'
            ELSE 'The vote opens only if at least ' || (p_values->>'clear_percent') || '% of all trustees are clear.' END;
        said := said || ARRAY[
            'The Board has up to 3 days to discuss the Suggestion before Clarity, and marking it as prepared starts Clarity sooner.', '',
            'Clarity', clear,
            'Trustees have 7 days to say that the wording is clear, or to ask a question.',
            'As soon as every trustee is clear, the vote opens, without waiting for the 7 days to end.',
            'An open question holds the vote.'];
        -- Where every trustee must be clear, nobody is passed over: the engine opens no vote (0074, cdpt_percent 100; capture AGE3).
        said := said || CASE WHEN p_values->>'clear' = 'all' THEN ARRAY[
            'If a question is still open when the 7 days end, the Chair, or whoever acts for the Chair, can extend once.',
            'If one trustee says nothing in Clarity, no vote can open.',
            'The Chair, or whoever acts for the Chair, cannot go ahead without them.']
          ELSE ARRAY[
            'If a question is still open when the 7 days end, the Chair, or whoever acts for the Chair, can extend once, and can then go ahead.',
            'A trustee who stays silent, or whose question is still open, cannot vote, and the record says so.'] END;
        -- Where only the votes cast, or those taking part, make the total, a trustee who cannot vote is not in it.
        IF p_values->>'clear' <> 'all' AND p_values->>'total' = 'all' THEN said := said || 'They still count in the total.'::text; END IF;
        said := said || ARRAY[opens,
            'If the wording changes, everyone must say again that they are clear.'];
    ELSE
        said := said || ARRAY[
            'The Board has up to 3 days to discuss the Suggestion before the vote, and marking it as prepared opens the vote sooner.', '',
            'Clarity', 'The Board has not adopted the Clarity phase in decision-making.'];
    END IF;
    said := said || ARRAY['', 'The vote',
        'A vote lasts up to ' || days || CASE WHEN days = 1 THEN ' day.' ELSE ' days.' END,
        'A vote ends sooner once everyone who can vote has answered.',
        CASE WHEN (p_values->>'abstain')::boolean THEN 'Trustees may abstain.' ELSE 'Trustees may not abstain.' END, '',
        'The count'];
    said := said || CASE p_values->>'total'
        WHEN 'all' THEN ARRAY[CASE WHEN p_values->>'carried' = 'everyone' THEN 'All trustees' ELSE share || ' all trustees' END
                              || ' in office when the vote closes must vote for a proposal to carry it.',
                              'The total includes trustees who stay silent, abstain, sit out or have a conflict.']
        WHEN 'cast' THEN ARRAY[share || ' the votes cast must be for a proposal to carry it.',
                               'The total leaves out trustees who stay silent, abstain, sit out or have a conflict.']
        ELSE ARRAY[share || ' the trustees who take part must vote for a proposal to carry it.',
                   'The total includes trustees who abstain, and leaves out those who stay silent, sit out or have a conflict.'] END;
    said := said || CASE WHEN p_values ? 'take_part' THEN ARRAY['The constitution sets how many trustees must take part.']
        WHEN p_values->>'total' = 'all' THEN '{}'::text[] ELSE ARRAY['More than half of all trustees must take part.'] END;
    said := said || ARRAY[
        'A trustee with a conflict cannot vote.',
        -- A new trustee is among all trustees at the close, and never among the votes cast or those taking part (capture ARI).
        CASE WHEN p_values->>'total' = 'all' THEN 'A trustee who joins while a vote is open counts in the total, but cannot vote on it.'
            ELSE 'A trustee who joins while a vote is open cannot vote on it.' END,
        'A trustee who leaves before the vote closes no longer counts, and neither does their answer.',
        'The Board needs at least three trustees in office.',
        'A tied Suggestion does not pass.'];
    IF jsonb_array_length(coalesce(p_values->'constitution', '[]'::jsonb)) > 0 THEN
        said := said || ARRAY['', 'What the constitution decides'];
        FOR item IN SELECT jsonb_array_elements(p_values->'constitution') LOOP
            said := said || ('Constitution, ' || (item->>'where'));
            FOR line IN SELECT jsonb_array_elements(item->'lines') LOOP
                said := said || (line#>>'{}');
            END LOOP;
        END LOOP;
    END IF;
    RETURN array_to_string(said, E'\n');
END $$;

-- Each text is written by the database from its values, once, and its version is the next for its organisation.
CREATE FUNCTION public.voting_policy_text_input() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, public AS $$
BEGIN
    PERFORM 1 FROM public.core_livingorganism WHERE id = NEW.living_organism_id FOR UPDATE;
    NEW.text := public.board_voting_policy_text(NEW.policy_values);
    NEW.digest := encode(sha256(convert_to(NEW.text, 'UTF8')), 'hex');
    NEW.version := coalesce((SELECT max(t.version) FROM public.core_votingpolicytext t
                              WHERE t.living_organism_id = NEW.living_organism_id), 0) + 1;
    NEW.written_at := public.intevia_clock_statement();
    RETURN NEW;
END $$;
CREATE TRIGGER voting_policy_text_input BEFORE INSERT ON public.core_votingpolicytext
FOR EACH ROW EXECUTE FUNCTION public.voting_policy_text_input();
CREATE TRIGGER voting_policy_text_kept BEFORE UPDATE OR DELETE ON public.core_votingpolicytext
FOR EACH ROW EXECUTE FUNCTION public.s015_refuse_row_mutation();
CREATE TRIGGER s015_voting_policy_text_no_truncate BEFORE TRUNCATE ON public.core_votingpolicytext
FOR EACH STATEMENT EXECUTE FUNCTION public.s015_refuse_row_mutation();

-- A draft holds only values from the lists. It may be unfinished.
CREATE FUNCTION public.voting_policy_draft_input() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, public AS $$
DECLARE fault text := public.board_voting_policy_fault(NEW.policy_values, false);
BEGIN
    IF fault IS NOT NULL THEN RAISE EXCEPTION 'BOARD_VOTING_POLICY_VALUE %', fault USING ERRCODE = '23514'; END IF;
    IF TG_OP = 'UPDATE' AND (NEW.living_organism_id, NEW.send_key) IS DISTINCT FROM (OLD.living_organism_id, OLD.send_key)
    THEN RAISE EXCEPTION 'BOARD_VOTING_POLICY_DRAFT_FIXED' USING ERRCODE = '23514'; END IF;
    NEW.saves := CASE WHEN TG_OP = 'UPDATE' THEN OLD.saves + 1 ELSE 1 END;
    NEW.saved_at := public.intevia_clock_statement();
    RETURN NEW;
END $$;
CREATE TRIGGER voting_policy_draft_input BEFORE INSERT OR UPDATE ON public.core_votingpolicydraft
FOR EACH ROW EXECUTE FUNCTION public.voting_policy_draft_input();
"""


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0531_only_the_login_of_one_run_writes_an_opening"),
    ]

    operations = [
        migrations.CreateModel(
            name="VotingPolicyText",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("text_uuid", models.UUIDField(default=uuid.uuid4, editable=False, unique=True)),
                ("version", models.PositiveIntegerField()),
                ("policy_values", models.JSONField()),
                ("advice", models.JSONField(default=list)),
                ("compared_with", models.JSONField(default=dict)),
                ("text", models.TextField()),
                ("digest", models.CharField(max_length=64)),
                ("written_at", models.DateTimeField()),
                ("living_organism", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="+", to="core.livingorganism")),
            ],
            options={
                "default_permissions": (),
                "constraints": [models.UniqueConstraint(fields=("living_organism", "version"), name="voting_policy_text_one_version")],
            },
        ),
        migrations.CreateModel(
            name="VotingPolicyDraft",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("policy_values", models.JSONField(default=dict)),
                ("steps", models.JSONField(default=list)),
                ("saves", models.PositiveIntegerField()),
                ("saved_at", models.DateTimeField()),
                ("send_key", models.UUIDField(default=uuid.uuid4, editable=False, unique=True)),
                ("living_organism", models.OneToOneField(on_delete=django.db.models.deletion.PROTECT, related_name="+", to="core.livingorganism")),
                ("saved_by", models.ForeignKey(null=True, on_delete=django.db.models.deletion.PROTECT, related_name="+", to="core.identity")),
            ],
            options={"default_permissions": ()},
        ),
        migrations.RunSQL(RULES),
    ]

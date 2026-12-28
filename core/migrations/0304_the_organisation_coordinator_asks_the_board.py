"""The Organisation Coordinator asks the Board without a seat on it (direction 334, Carmian's rulings AAY and AAZ). Forward only.

Whoever starts a Topic in the Board's discussion, or puts one forward, is asked for a place on that Board. So a
Coordinator with no seat could open the Board (0303) and then ask it for nothing.

public.disc_board_asking answers who: an ACTIVE member whose Organisation Coordinator office is in force, with no
place on this Board, while the Board is open, in its category "Discussion", and only for a Topic that this same person
starts in the transaction that asks. public.disc_board_asker reads a Topic's opening for it: a Suggestion, no other act.
public.disc_board_asked answers what, when the transaction ends, from the rows themselves and never from the caller: one
subject, of one of five kinds, in INTEVIA's own words, and the putting forward by the same person.

- give a seat, renew it, or change its date: core_boardvotesubject. An ending is not among them;
- adopt a Policy, or an election rule (a Bylaw that holds elections and nothing but what an election rule holds);
- confirm what was entered from before INTEVIA: core_boardconfirmationitem.

The words are held to what they are about (direction 347). public.disc_law_question makes a law question's title and words from
the one published version it adopts, and public.disc_law_said compares: when the question is put, and again when its vote ends
(c500_legacy_attachment_facts), where other words put nothing in force. Before the terms may stand the page's check of each
clause, in its own sentences, and what they say of the proposal is what the version says. A change of date holds the entry of
the record it changes (changes_term), read as the newest one under the organisation's lock. A new trustee is asked about for an
empty seat, and a new term ends on a day still to come. public.disc_member_apart says what
tells two active members of one name apart, and is empty for everybody else.

Such a vote has no author with a place, so public.disc_board_asked_trustee answers who else may mark it prepared (direction
341, his ruling ABH1): an ACTIVE member whose place on this Board is in force, where the Topic's own act carries the route
BOARD_ASKING and its words are still the ones INTEVIA wrote (public.disc_board_words_kept, direction 347): once somebody
changes them, the ordinary rule holds. cq_source asks it for PREPARED alone, after the author and the Chair and just before it refuses. The act is
recorded as that trustee's, with their place. cq_phase_facts holds it to the preparation, as it holds everybody.

Three rules ask the first: discp_execute and discp_source for START, and cq_source for INITIATE. discp_complete asks the
third. discp_input, discp_complete, cq_input and cq_complete ask discp_source and cq_source again as before. A person with
a place is answered by the rules they had, before these are asked. disc_audience is not touched, so replying, editing,
marking, preparing, moderating and voting ask for a place as they did.
"""
import django.db.models.deletion
from django.db import migrations, models

from core.migrations._c500_rule_edits import edit_rules

ASKING = """
CREATE FUNCTION public.disc_board_asking(p_lo bigint,p_circle bigint,p_person bigint,p_category uuid,p_thread uuid,p_cut timestamptz)
RETURNS jsonb LANGUAGE plpgsql STABLE SECURITY INVOKER AS $$
DECLARE v_office jsonb;
BEGIN
 IF p_thread IS NULL OR public.cq3_board(p_lo,p_cut,p_cut) IS DISTINCT FROM p_circle THEN RETURN NULL; END IF;
 IF NOT EXISTS(SELECT FROM public.disc_categories c JOIN public.core_discboard b ON b.board_uuid=c.board_uuid
   WHERE c.category_uuid=p_category AND b.organism_id=p_lo AND b.circle_id=p_circle
     AND c.functional_code='DISCUSSION' AND c.access_level='MEMBERS' AND NOT c.retired) THEN RETURN NULL; END IF;
 IF public.disc_member_state(p_lo,p_person,p_cut) IS DISTINCT FROM 'ACTIVE' THEN RETURN NULL; END IF;
 -- A person with a place acts by the rules they have.
 IF public.disc_board_place_ok(p_lo,p_circle,p_person,p_cut) IS DISTINCT FROM false THEN RETURN NULL; END IF;
 -- A Topic that is there already is one that this person started in this very transaction, and no other.
 IF EXISTS(SELECT FROM public.core_discthread t WHERE t.thread_uuid=p_thread) AND NOT EXISTS(
   SELECT FROM public.core_discthread t JOIN public.core_discpostact a ON a.act_uuid=t.creation_act
   WHERE t.thread_uuid=p_thread AND t.category_uuid=p_category AND t.topic_type='SUGGESTION'
     AND a.actor_id=p_person AND a.execution_xid=pg_current_xact_id()) THEN RETURN NULL; END IF;
 v_office:=public.disc_office(p_lo,NULL,p_person,p_cut);
 IF v_office IS NULL THEN RETURN NULL; END IF;
 RETURN v_office||jsonb_build_object('route','BOARD_ASKING','thread',p_thread);
END $$;
"""

ASKER = """
CREATE FUNCTION public.disc_board_asker(p_payload jsonb,p_person bigint,p_cut timestamptz)
RETURNS jsonb LANGUAGE sql STABLE SECURITY INVOKER AS $$
 SELECT public.disc_board_asking(b.organism_id,b.circle_id,p_person,(p_payload->>'category')::uuid,(p_payload->>'thread')::uuid,p_cut)
 FROM public.core_discboard b WHERE b.board_uuid=(p_payload->>'board')::uuid
  AND p_payload->>'operation'='START' AND p_payload->>'type'='SUGGESTION' AND p_payload->>'quote' IS NULL
  AND NOT p_payload ? 'office_definition_uuid'
$$;
"""

APART = """
CREATE FUNCTION public.disc_member_apart(p_membership bigint)
RETURNS text LANGUAGE sql STABLE SECURITY INVOKER AS $$
 WITH me AS (SELECT m.id,m.living_organism_id AS lo,public.disc_shown_name(m.identity_id) AS name
     FROM public.core_organismmembership m WHERE m.id=p_membership),
  named AS MATERIALIZED (SELECT m.* FROM me JOIN public.core_organismmembership m ON m.living_organism_id=me.lo
     WHERE public.disc_same_name(public.disc_shown_name(m.identity_id))=public.disc_same_name(me.name)),
  same AS (SELECT m.id,(coalesce((SELECT min(t.effective_at) FROM public.core_organismmembershiptransition t
       WHERE t.membership_id=m.id AND t.resulting_state='ACTIVE'),m.created_at) AT TIME ZONE 'UTC')::date AS joined
     FROM named m WHERE (m.id=p_membership OR public.disc_member_state(m.living_organism_id,m.identity_id,public.intevia_clock_statement())='ACTIVE')),
  day AS (SELECT s.id,s.joined,row_number() OVER (PARTITION BY s.joined ORDER BY s.id) AS at,
       count(*) OVER (PARTITION BY s.joined) AS that_day,count(*) OVER () AS people FROM same s)
 SELECT 'joined '||CASE WHEN d.that_day>1 THEN coalesce((ARRAY['first','second','third','fourth','fifth'])[d.at],'number '||d.at)
     ||' of '||coalesce((ARRAY['one','two','three','four','five'])[d.that_day],d.that_day::text)||' ' ELSE '' END
   ||'on '||to_char(d.joined,'FMDD FMMonth YYYY')
 FROM day d WHERE d.id=p_membership AND d.people>1
$$;
"""

TITLE = """
CREATE FUNCTION public.disc_seat_title(p_start text,p_membership bigint,p_name text)
RETURNS text LANGUAGE sql STABLE SECURITY INVOKER AS $$
 -- A title holds 90 letters. A long name is shortened, and never the words that tell two people apart.
 SELECT left(p_start||p_name,90-length(a.said))||a.said FROM (SELECT coalesce(' ('||public.disc_member_apart(p_membership)||')','') AS said) a
$$;
"""

NAMES = """
CREATE FUNCTION public.disc_shown_name(p_identity bigint)
RETURNS text LANGUAGE sql STABLE SECURITY INVOKER AS $$
 SELECT CASE WHEN EXISTS(SELECT FROM public.core_identityresolutionsevered c WHERE c.identity_id=p_identity) THEN 'Former member'
   ELSE coalesce((SELECT nullif(btrim(n.display_name),'') FROM public.core_identityresolution n WHERE n.identity_id=p_identity),'Member') END
$$;
CREATE FUNCTION public.disc_same_name(p_name text)
RETURNS text LANGUAGE sql IMMUTABLE SECURITY INVOKER AS $$ SELECT lower(regexp_replace(btrim(p_name),'\\s+',' ','g')) $$;
"""

LAW_QUESTION = """
CREATE FUNCTION public.disc_law_question(p_lo bigint,p_resource text,p_version text)
RETURNS jsonb LANGUAGE plpgsql STABLE SECURITY INVOKER AS $$
DECLARE v_text text; v_class text; v_family text; v_law jsonb; v_entry record; v_rule jsonb; v_all jsonb; v_one jsonb; v_place text;
 v_label text; v_route text; v_labels text[]:='{}'; v_created text[]:='{}'; v_routes text[]:='{}'; v_lines text[]; v_says text[]:='{}';
 v_count jsonb; v_share text; v_base text; v_part text; v_months int; v_days int; v_notice int; v_term text; v_put text; v_n int; v_abstain text;
BEGIN
 SELECT v.content,p.law_class,p.family INTO v_text,v_class,v_family FROM public.core_libraryresource r
  JOIN public.core_libraryresourceversion v ON v.resource_id=r.id JOIN public.core_lawparticulars p ON p.resource_id=r.id
  WHERE r.resource_id=p_resource AND v.version_number::text=p_version AND p.organism_id=p_lo;
 IF v_text IS NULL THEN RETURN NULL; END IF;
 IF v_class='POLICY' THEN
   IF v_family NOT IN ('CORE','GOVERNANCE','MANAGEMENT') OR btrim(split_part(v_text,chr(10),1))='' THEN RETURN NULL; END IF;
   RETURN jsonb_build_object('title',rtrim(left('Adopt: '||split_part(v_text,chr(10),1),90)),'says','[]'::jsonb,
     'words','A new '||initcap(v_family)||' Policy is put to the Board. Read it in the vote below.');
 END IF;
 IF v_class<>'BYLAW' OR NOT pg_input_is_valid(v_text,'jsonb') THEN RETURN NULL; END IF;
 v_law:=v_text::jsonb;
 IF jsonb_typeof(v_law)<>'object' OR v_law-ARRAY['title','clause','elections','recognitions','vacancies','counting_clauses']<>'{}'::jsonb
   OR jsonb_typeof(v_law->'title') IS DISTINCT FROM 'string' OR btrim(v_law->>'title')=''
   OR jsonb_typeof(v_law->'elections') IS DISTINCT FROM 'object' OR jsonb_typeof(v_law->'recognitions') IS DISTINCT FROM 'object'
   OR jsonb_typeof(v_law->'vacancies') IS DISTINCT FROM 'object' OR jsonb_typeof(coalesce(v_law->'counting_clauses','{}')) <>'object'
   THEN RETURN NULL; END IF;
 -- An entry in any section is an entry in every section: nothing is adopted that these words do not say.
 IF (SELECT array_agg(k ORDER BY k) FROM jsonb_object_keys(v_law->'elections') k) IS DISTINCT FROM (SELECT array_agg(k ORDER BY k) FROM jsonb_object_keys(v_law->'recognitions') k)
   OR (SELECT array_agg(k ORDER BY k) FROM jsonb_object_keys(v_law->'elections') k) IS DISTINCT FROM (SELECT array_agg(k ORDER BY k) FROM jsonb_object_keys(v_law->'vacancies') k)
   OR EXISTS(SELECT FROM jsonb_object_keys(coalesce(v_law->'counting_clauses','{}')) k WHERE NOT v_law->'elections' ? k) THEN RETURN NULL; END IF;

 FOR v_entry IN SELECT e.key,e.value FROM jsonb_each(v_law->'elections') e ORDER BY e.value->>'place' COLLATE "C",e.key COLLATE "C" LOOP
   v_rule:=v_entry.value; v_place:=v_rule->>'place';
   IF jsonb_typeof(v_rule) IS DISTINCT FROM 'object' OR v_rule->>'type' IS DISTINCT FROM 'OFFICE' OR v_place IS NULL OR v_rule->>'body' IS NULL
     OR v_rule-ARRAY['type','place','body','counting','term','notice_days','second','nomination_days']<>'{}'::jsonb
     OR v_law#>ARRAY['recognitions',v_entry.key] IS DISTINCT FROM jsonb_build_object('type','OFFICE','place',v_place,
          'authority','office:LO_COORDINATOR','term','APPOINTMENT_RECORD')
     OR (v_law#>ARRAY['vacancies',v_entry.key])-'route' IS DISTINCT FROM jsonb_build_object('type','OFFICE','place',v_place,'authority','GOVERNANCE')
     THEN RETURN NULL; END IF;
   -- One set of terms for every office it covers. The words say them once.
   v_one:=(v_rule-'place')||jsonb_build_object('vacancy',v_law#>ARRAY['vacancies',v_entry.key,'route'],'cited_for_counting',v_law#>ARRAY['counting_clauses',v_entry.key]);
   IF v_all IS NOT NULL AND v_all IS DISTINCT FROM v_one THEN RETURN NULL; END IF;
   v_all:=v_one;
   -- Match office_label: a digit ends a run of letters, so B2B stays B2B.
   SELECT string_agg(CASE WHEN upper(w)='INTEVIA' THEN 'INTEVIA' ELSE
            (SELECT string_agg(initcap(piece),'' ORDER BY i)
               FROM regexp_split_to_table(w,'(?<=[0-9])(?=[A-Za-z])') WITH ORDINALITY part(piece,i))
          END,' ' ORDER BY n) INTO v_label
     FROM unnest(string_to_array(v_place,'_')) WITH ORDINALITY u(w,n);
   v_labels:=v_labels||v_label;
   v_created:=v_created||('the '||v_label||' in clause '||split_part(v_entry.key,' · ',1));
   SELECT CASE WHEN d.nomination_basis='SILENT' AND d.nomination_policy IN ('A','B') THEN 'C' ELSE d.nomination_policy END INTO v_route
     FROM public.core_organismroledefinition d WHERE d.living_organism_id=p_lo AND d.code=v_place AND d.kind='BOARD_OFFICE' AND d.scope='LIVING_ORGANISM'
       AND d.active AND NOT EXISTS(SELECT FROM public.core_organismroledefinition n WHERE n.supersedes_id=d.id) ORDER BY d.id DESC LIMIT 1;
   v_routes:=v_routes||CASE v_route WHEN 'A' THEN 'A member nominates another member. A nominee is a candidate only if they accept.'
     WHEN 'B' THEN 'The Organisation Coordinator nominates. A nominee is a candidate only if they accept.'
     WHEN 'C' THEN 'A person puts their own name forward.' ELSE 'Read the office record.' END;
 END LOOP;
 v_n:=cardinality(v_labels);
 IF v_n=0 OR (SELECT count(DISTINCT x) FROM unnest(v_labels) x)<>v_n THEN RETURN NULL; END IF;
 IF v_law->>'title' IS DISTINCT FROM (CASE WHEN v_n=1 THEN 'Election of the '||v_labels[1] ELSE 'Election of the Board''s officers' END) THEN RETURN NULL; END IF;
 v_put:=CASE WHEN v_all->>'body'='GOVERNANCE' THEN 'The Board' ELSE 'The members' END;
 IF v_n=1 THEN v_lines:=ARRAY[v_put||' elects the '||v_labels[1]||'.'];
 ELSE
   v_lines:=ARRAY[v_put||CASE WHEN v_all->>'body'='GOVERNANCE' THEN ' elects' ELSE ' elect' END||' each of these offices: '
       ||array_to_string(v_labels[1:v_n-1],', ')||' and '||v_labels[v_n]||'.',
     'Your constitution creates '||array_to_string(v_created[1:v_n-1],', ')||' and '||v_created[v_n]||'.'];
 END IF;
 IF (SELECT count(DISTINCT x) FROM unnest(v_routes) x)=1 THEN v_lines:=v_lines||v_routes[1];
 ELSE v_lines:=v_lines||(SELECT array_agg('For the '||v_labels[i]||': '||v_routes[i] ORDER BY i) FROM generate_subscripts(v_labels,1) i); END IF;

 IF v_all ? 'second' AND v_all->'second'<>'true'::jsonb OR v_all ? 'nomination_days' AND NOT v_all->>'nomination_days' ~ '^[1-9][0-9]{0,2}$'
   OR v_all ? 'notice_days' AND NOT v_all->>'notice_days' ~ '^[1-9][0-9]{0,2}$'
   OR v_all ? 'term' AND ((v_all->'term')-'months'<>'{}'::jsonb OR NOT coalesce(v_all#>>'{term,months}','') ~ '^[1-9][0-9]{0,5}$')
   THEN RETURN NULL; END IF;
 v_days:=coalesce((v_all->>'nomination_days')::int,7); v_notice:=(v_all->>'notice_days')::int; v_months:=(v_all#>>'{term,months}')::int;
 v_lines:=v_lines||CASE WHEN v_all ? 'second' THEN 'A nomination needs a second trustee to support it before it goes to the vote.' ELSE 'A nomination needs no second.' END
   ||('Nominations stay open '||v_days||CASE WHEN v_days=1 THEN ' day' ELSE ' days' END||', unless they are closed sooner.');

 v_count:=v_all->'counting';
 IF (v_count IS NULL)<>(v_all->'cited_for_counting'='null'::jsonb) THEN RETURN NULL; END IF;
 IF v_count IS NULL THEN
   v_lines:=v_lines||ARRAY['The vote is counted by how your organisation votes.','If the leading candidates tie, nobody is elected.'];
 ELSE
   v_share:=CASE WHEN v_count->>'threshold'='MAJORITY' AND NOT v_count ?| ARRAY['numerator','denominator'] THEN 'more than half'
     WHEN v_count->>'threshold'='FRACTION' THEN CASE (v_count->>'numerator')||'/'||(v_count->>'denominator')
       WHEN '2/3' THEN 'at least two thirds' WHEN '3/4' THEN 'at least three quarters' WHEN '3/5' THEN 'at least three fifths' END END;
   v_base:=CASE v_count->>'threshold_base' WHEN 'VOTES_CAST' THEN 'the votes cast' WHEN 'PARTICIPANTS' THEN 'everyone who takes part, abstentions included'
     WHEN 'ELIGIBLE' THEN 'everyone who may vote' END;
   v_part:=CASE WHEN v_count->>'quorum_form'='MAJORITY' AND NOT v_count ? 'quorum_value' THEN 'more than half of those who may vote'
     WHEN NOT coalesce(v_count->>'quorum_value','') ~ '^[1-9][0-9]*$' THEN NULL
     WHEN v_count->>'quorum_form'='ABSOLUTE' THEN 'at least '||(v_count->>'quorum_value')||' people'
     WHEN v_count->>'quorum_form'='PERCENT' THEN 'at least '||(v_count->>'quorum_value')||'% of those who may vote' END;
   v_abstain:=CASE v_count->'abstention' WHEN 'true'::jsonb THEN 'a voter may abstain' WHEN 'false'::jsonb THEN 'the ballot offers no abstention' END;
   IF v_share IS NULL OR v_base IS NULL OR v_part IS NULL OR v_abstain IS NULL OR v_count->>'tie' IS DISTINCT FROM 'NOT_QUALIFIED'
     OR v_count-ARRAY['threshold','numerator','denominator','threshold_base','abstention','tie','quorum_form','quorum_value']<>'{}'::jsonb THEN RETURN NULL; END IF;
   v_lines:=v_lines||ARRAY['Clause '||(v_all->>'cited_for_counting')||' gives this office its own way of counting.',
     'The winner needs '||v_share||' of '||v_base||'.',upper(left(v_abstain,1))||substr(v_abstain,2)||'.',
     'If the leading candidates tie, nobody is elected.',upper(left(v_part,1))||substr(v_part,2)||' must take part.'];
   v_says:=ARRAY[v_share,v_base,v_part,v_abstain];
 END IF;

 v_term:=CASE WHEN v_months IS NULL THEN NULL WHEN v_months%12=0 THEN (v_months/12)||CASE WHEN v_months=12 THEN ' year' ELSE ' years' END
   ELSE v_months||CASE WHEN v_months=1 THEN ' month' ELSE ' months' END END;
 v_n:=CASE WHEN v_months%12=0 THEN v_months/12 ELSE v_months END;
 v_says:=v_says||CASE WHEN v_months IS NULL THEN 'no end to the term'
   ELSE coalesce((ARRAY['one','two','three','four','five','six','seven','eight','nine','ten'])[v_n],v_n::text)||substr(v_term,length(v_n::text)+1) END;
 IF v_all->>'vacancy' IS NULL OR v_all->>'vacancy' NOT IN ('BY_ELECTION','BOARD_CQ') THEN RETURN NULL; END IF;
 v_lines:=v_lines||ARRAY[coalesce('A term lasts '||v_term||', from the day the result is declared.','Your constitution sets no end to the term.'),
   coalesce('An election needs '||v_notice||CASE WHEN v_notice=1 THEN ' day' ELSE ' days' END||' of notice. Voting opens that long after the election is called.',
     'Your constitution asks for no notice of an election.'),
   'If the office falls empty, '||CASE v_all->>'vacancy' WHEN 'BY_ELECTION' THEN 'the Board holds a new election' ELSE 'the Board chooses someone by a vote' END||'.',
   'A holder appointed before INTEVIA is recorded by an Organisation Coordinator and confirmed by the holder, with the date the term ends.'];
 RETURN jsonb_build_object('title',rtrim(left('Adopt: '||(v_law->>'title'),90)),'words',array_to_string(v_lines,chr(10)||chr(10)),'says',to_jsonb(v_says));
END $$;
"""

LAW_SAID = """
CREATE FUNCTION public.disc_law_said(p_lo bigint,p_resource text,p_version text,p_title text,p_words text)
RETURNS boolean LANGUAGE plpgsql STABLE SECURITY INVOKER AS $$
DECLARE v_made jsonb:=public.disc_law_question(p_lo,p_resource,p_version); v_words text; v_rest text; v_part text; v_said text;
 v_break text:=chr(10)||chr(10);
 v_rule text:='(no end to the term|(one|two|three|four|five|six|seven|eight|nine|ten|[0-9]+) (years?|months?)'
  '|more than half|everyone|at least [^.;:]{1,60}|a voter may abstain|the ballot offers no abstention'
  '|the vote is counted from (the votes cast|everyone who takes part, abstentions included|everyone who may vote)'
  '|(more than half of those who may vote|any number of people|at least [^.;:]{1,120}) must take part)';
 v_ours text:='(more than half|everyone|at least [^.;:]{1,120}|the votes cast|everyone who takes part, abstentions included|everyone who may vote'
  '|more than half of those who may vote|any number of people|a voter may abstain|the ballot offers no abstention)';
BEGIN
 IF v_made IS NULL THEN
   -- NULL is reserved for other Bylaws. An incomplete election is still an election.
   IF EXISTS(SELECT FROM public.core_libraryresource r
       JOIN public.core_libraryresourceversion v ON v.resource_id=r.id JOIN public.core_lawparticulars p ON p.resource_id=r.id
       WHERE r.resource_id=p_resource AND v.version_number::text=p_version AND p.organism_id=p_lo
         AND (p.law_class='POLICY' OR (p.law_class='BYLAW' AND CASE WHEN pg_input_is_valid(v.content,'jsonb')
              THEN jsonb_typeof(v.content::jsonb)='object' AND v.content::jsonb ? 'elections' END))) THEN RETURN false; END IF;
   RETURN NULL;
 END IF;
 IF rtrim(p_title) IS DISTINCT FROM v_made->>'title' OR p_words IS NULL THEN RETURN false; END IF;
 v_words:=v_made->>'words';
 IF p_words=v_words THEN RETURN true; END IF;
 -- Put to the Board again: one line first says so. A Policy's name is in the title, and its text in the vote.
 v_rest:=regexp_replace(p_words,'^(Not adopted on|Withdrawn on|Closed without a vote on) [0-9]{1,2} [A-Z][a-z]+ [0-9]{4}\\.( Not in force\\.)? It is put to the Board again, with the same words\\.','');
 IF v_rest<>p_words THEN
   IF v_rest='' THEN RETURN v_made->'says'='[]'::jsonb; END IF;
   IF NOT starts_with(v_rest,v_break) THEN RETURN false; END IF;
   v_rest:=substr(v_rest,3);
 END IF;
 IF v_rest=v_words THEN RETURN true; END IF;
 IF right(v_rest,length(v_words)+2)<>v_break||v_words THEN RETURN false; END IF;
 -- What stands before the terms is the page's check of each clause, and what it says of this proposal is what the version says.
 FOREACH v_part IN ARRAY string_to_array(left(v_rest,length(v_rest)-length(v_words)-2),v_break) LOOP
   v_said:=(SELECT x FROM jsonb_array_elements_text(v_made->'says') x WHERE right(v_part,length(x)+21)=' This proposal says '||x||'.' LIMIT 1);
   IF v_said IS NOT NULL THEN
     IF left(v_part,length(v_part)-length(v_said)-21) !~ ('^Your clause [[:alnum:].,/() -]{1,40} says '||v_rule||'\\.$') THEN RETURN false; END IF;
   ELSIF jsonb_array_length(v_made->'says')<>1
     OR v_part !~ ('^Your clause [[:alnum:].,/() -]{1,40} says '||v_rule||'\\. This election would follow how your organisation votes: '||v_ours||'\\.$') THEN RETURN false;
   END IF;
 END LOOP;
 RETURN true;
END $$;
"""

ASKED = """
CREATE FUNCTION public.disc_board_asked(p_act public.core_discpostact)
RETURNS boolean LANGUAGE plpgsql STABLE SECURITY INVOKER AS $$
DECLARE v_thread uuid:=(p_act.payload->>'thread')::uuid; v_lo bigint; v_circle bigint; v_vote public.core_cqact;
 v_seat public.core_boardvotesubject; v_att jsonb; v_title text; v_words text; v_rule record; v_name text; v_place text;
 v_term text; v_apart text; v_was text; v_seats boolean; v_items boolean;
BEGIN
 SELECT b.organism_id,b.circle_id INTO v_lo,v_circle FROM public.core_discboard b WHERE b.board_uuid=p_act.board_uuid;
 SELECT * INTO v_vote FROM public.core_cqact a WHERE a.thread_uuid=v_thread AND a.operation='INITIATE';
 IF v_vote.act_uuid IS NULL OR v_vote.actor_id IS DISTINCT FROM p_act.actor_id OR v_vote.execution_xid IS DISTINCT FROM p_act.execution_xid
   OR v_vote.authority_source IS DISTINCT FROM p_act.authority_source OR v_vote.request->>'version' IS DISTINCT FROM p_act.act_uuid::text
   OR v_vote.request ? 'referral_result' OR v_vote.request->>'previous_thread' IS NOT NULL THEN RETURN false; END IF;
 SELECT t.title,b.markdown INTO v_title,v_words FROM public.core_discthread t, public.core_discbody b
  WHERE t.thread_uuid=v_thread AND b.version_uuid=p_act.act_uuid;
 v_att:=v_vote.request->'attachment';
 SELECT * INTO v_seat FROM public.core_boardvotesubject s WHERE s.thread_uuid=v_thread;
 v_seats:=FOUND;
 v_items:=EXISTS(SELECT FROM public.core_boardconfirmationitem i WHERE i.thread_uuid=v_thread);
 -- One subject, and one alone.
 IF v_seats::int+v_items::int+(v_att IS NOT NULL)::int<>1 THEN RETURN false; END IF;

 IF v_seats THEN
   SELECT r.rule_uuid,r.body INTO v_rule FROM public.core_governedrule r WHERE r.scope_kind='LIVING_ORGANISM'
     AND r.scope_organism_id=v_lo AND r.code='GOVERNANCE_CONSTITUTION' ORDER BY r.version DESC LIMIT 1;
   IF v_seat.act NOT IN ('fill','renew') OR v_seat.living_organism_id<>v_lo OR v_seat.started_by_id<>p_act.actor_id
     OR v_seat.words IS DISTINCT FROM v_words OR v_seat.seat_rule_uuid IS DISTINCT FROM v_rule.rule_uuid
     OR v_seat.last_day IS NOT NULL OR (v_seat.term_ends_on IS NULL)<>v_seat.no_term THEN RETURN false; END IF;
   -- A new term ends on a day still to come. A change of date may put an old record right, so it is not asked this.
   IF v_seat.changes_term_id IS NULL AND v_seat.term_ends_on<=(public.intevia_clock_statement() AT TIME ZONE 'UTC')::date THEN RETURN false; END IF;
   -- A new trustee is chosen for a seat that is empty: the vote is about this vacancy (direction 347).
   IF v_seat.act='fill' AND EXISTS(SELECT FROM public.core_circleparticipation p WHERE p.circle_id=v_circle AND p.seat_id=v_seat.seat_id
       AND NOT EXISTS(SELECT FROM public.core_circleparticipationend x WHERE x.participation_id=p.id
         AND x.effective_at<=public.intevia_clock_statement())) THEN RETURN false; END IF;
   -- The person: seated in that very seat for a renewal or a change, and in no seat for a new trustee.
   IF NOT EXISTS(SELECT FROM public.core_organismmembership m WHERE m.id=v_seat.membership_id AND m.living_organism_id=v_lo)
     OR (v_seat.act='renew')<>EXISTS(SELECT FROM public.core_circleparticipation p WHERE p.circle_id=v_circle
       AND p.membership_id=v_seat.membership_id AND (v_seat.act='fill' OR p.seat_id=v_seat.seat_id)
       AND NOT EXISTS(SELECT FROM public.core_circleparticipationend x WHERE x.participation_id=p.id
         AND x.effective_at<=public.intevia_clock_statement())) THEN RETURN false; END IF;
   -- The words are written again here from the subject, and the Topic must carry them.
   SELECT CASE WHEN EXISTS(SELECT FROM public.core_identityresolutionsevered c WHERE c.identity_id=i.id)
       THEN coalesce(nullif(btrim(i.display_name),''),'Former member') ELSE public.disc_shown_name(i.id) END
     INTO v_name FROM public.core_organismmembership m JOIN public.core_identity i ON i.id=m.identity_id WHERE m.id=v_seat.membership_id;
   -- Two members of one name: the title and the words say which of them this is.
   v_apart:=public.disc_member_apart(v_seat.membership_id);
   SELECT format('seat %s of %s. ',seat.at,jsonb_array_length(v_rule.body->'seats')) INTO v_place
     FROM jsonb_array_elements(v_rule.body->'seats') WITH ORDINALITY seat(entry,at) WHERE seat.entry->>'seat_id'=v_seat.seat_id;
   v_term:=CASE WHEN v_seat.no_term THEN 'Your constitution sets no term.'
     ELSE 'The term ends on '||to_char(v_seat.term_ends_on,'FMDD FMMonth YYYY')||'.' END;
   IF v_place IS NULL THEN RETURN false; END IF;
   v_apart:=coalesce(' This is the '||v_name||' who '||v_apart||'.','');
   IF v_seat.act='fill' THEN
     RETURN v_seat.changes_term_id IS NULL AND v_title=public.disc_seat_title('Appoint a trustee: ',v_seat.membership_id,v_name)
       AND v_words='The Board chooses '||v_name||' as a trustee, in '||v_place||v_term||' '||v_name||' takes the seat only once they accept it.'||v_apart;
   END IF;
   IF v_seat.changes_term_id IS NULL THEN
     RETURN v_title=public.disc_seat_title('Renew a trustee''s term: ',v_seat.membership_id,v_name)
       AND v_words='The Board renews '||v_name||'''s term as a trustee, in '||v_place||v_term||v_apart;
   END IF;
   -- A change of date is about one entry of the record. It is still the newest, and both dates in the words are the record's.
   SELECT CASE WHEN n.no_term THEN 'The record sets no term.' ELSE 'On the record it ends on '||to_char(n.ends_on,'FMDD FMMonth YYYY')||'.' END INTO v_was
     FROM (SELECT t.* FROM public.core_boardseatterm t WHERE t.living_organism_id=v_lo AND t.seat_rule_uuid=v_seat.seat_rule_uuid
       AND t.seat_id=v_seat.seat_id AND t.membership_id=v_seat.membership_id ORDER BY t.recorded_at DESC,t.id DESC LIMIT 1) n WHERE n.id=v_seat.changes_term_id;
   RETURN coalesce(v_title=public.disc_seat_title('Change when a trustee''s term ends: ',v_seat.membership_id,v_name)
     AND v_words='The Board changes when '||v_name||'''s term as a trustee ends, in '||v_place||v_was||' '
       ||CASE WHEN v_seat.no_term THEN v_term ELSE replace(v_term,'The term ends','It will end') END||v_apart,false);
 END IF;

 IF v_items THEN
   RETURN v_title='Confirm what was entered from before INTEVIA'
     AND starts_with(v_words,'These documents were agreed before this organisation used INTEVIA, and were entered here as shown.')
     AND NOT EXISTS(SELECT FROM public.core_boardconfirmationitem i WHERE i.thread_uuid=v_thread AND (i.living_organism_id<>v_lo
       OR NOT EXISTS(SELECT FROM public.core_organismlawbinding l WHERE l.organism_id=v_lo AND l.resource_id=i.resource_id
         AND l.version_id=i.version_id)));
 END IF;

 -- The attached law is what the Board adopts. cq3_plan has read it already: published, exact, and this organisation's.
 IF v_att->>'kind' IS DISTINCT FROM 'LAW' OR v_att->'spec'->>'operation' IS DISTINCT FROM 'ADOPT'
   OR v_att->'spec'->>'predecessor' IS NOT NULL OR v_att->'spec' ? 'recommendation' THEN RETURN false; END IF;
 -- Its title and words are made from that one version, and the Topic must carry them.
 RETURN v_att->'spec'->>'law_class' IN ('POLICY','BYLAW')
   AND public.disc_law_said(v_lo,v_att->'spec'->>'resource',v_att->'spec'->>'version',v_title,v_words) IS TRUE;
END $$;
"""

KEPT = """
CREATE FUNCTION public.disc_board_words_kept(p_thread uuid)
RETURNS boolean LANGUAGE sql STABLE SECURITY INVOKER AS $$
 -- The question still asks what INTEVIA wrote: its first post is still the version that started it.
 SELECT EXISTS(SELECT FROM public.core_discthread t JOIN public.discp_posts p ON p.thread_uuid=t.thread_uuid AND p.post_number=1
   WHERE t.thread_uuid=p_thread AND p.version_uuid=t.creation_act)
$$;
"""

TRUSTEE = """
CREATE FUNCTION public.disc_board_asked_trustee(p_lo bigint,p_circle bigint,p_person bigint,p_thread uuid,p_cut timestamptz)
RETURNS jsonb LANGUAGE sql STABLE SECURITY INVOKER AS $$
 SELECT jsonb_build_object('kind','MEMBER','reference',p_person,'route','BOARD_TRUSTEE','place',p.participation_uuid)
 FROM public.core_circleparticipation p JOIN public.core_organismmembership m ON m.id=p.membership_id
 JOIN public.core_circle c ON c.id=p.circle_id
 WHERE c.id=p_circle AND c.kind='GOVERNANCE' AND c.parent_organism_id=p_lo AND m.living_organism_id=p_lo AND m.identity_id=p_person
   AND public.disc_member_state(p_lo,p_person,p_cut)='ACTIVE'
   AND p.effective_at<=p_cut AND p.received_at<=p_cut AND p.recorded_at<=p_cut
   AND NOT EXISTS(SELECT FROM public.core_circleparticipationend x WHERE x.participation_id=p.id
     AND x.effective_at<=p_cut AND x.received_at<=p_cut AND x.recorded_at<=p_cut)
   AND EXISTS(SELECT FROM public.core_discthread t JOIN public.core_discpostact a ON a.act_uuid=t.creation_act
     JOIN public.core_discboard b ON b.board_uuid=a.board_uuid
     WHERE t.thread_uuid=p_thread AND b.circle_id=p_circle AND a.authority_source->>'route'='BOARD_ASKING')
   AND public.disc_board_words_kept(p_thread)
 ORDER BY p.id LIMIT 1
$$;
"""

# Each digest is of the rule as the last migration to change it left it. 0259 was the last to change cq_source, and 0264 discp_execute.
RULES = (
    ("public.discp_source(jsonb,bigint,timestamptz)", "5561fcfdaf50e7ba823af4bf142aae5d4e840725ec00016ab3e5be9870ef22ca",
     "p_person, p_cut) THEN\n   RETURN NULL; END IF;\n",
     "p_person, p_cut) THEN\n"
     "   -- The Organisation Coordinator without a place, starting one of the Board's prepared votes (0304).\n"
     "   RETURN public.disc_board_asker(p_payload,p_person,p_cut); END IF;\n"),
    ("public.discp_execute(jsonb,text,bigint,bigint,timestamptz)", "d4339b258ace7cb57d40747a87fe01950a1f3f35737c73d3765dc5c5eb5a4808",
     "OR public.c500_guidance_source(p_payload,p_actor) IS NOT NULL)) THEN",
     "OR public.c500_guidance_source(p_payload,p_actor) IS NOT NULL\n"
     "     OR public.disc_board_asker(p_payload,p_actor,v_stamp) IS NOT NULL)) THEN"),
    ("public.discp_complete()", "f8df934be0b3b53948cf327e2821d07d159e833018841717617141070259e3fa",
     "   RAISE EXCEPTION 'DISC_COMPLETE' USING ERRCODE='23514'; END IF;\n",
     "   RAISE EXCEPTION 'DISC_COMPLETE' USING ERRCODE='23514'; END IF;\n"
     " -- One at a time for an organisation, as every entry about a seat's term is, so what is read here stays true (0304).\n"
     " IF v_act.authority_source->>'route'='BOARD_ASKING' THEN PERFORM FROM public.core_livingorganism o JOIN public.core_discboard b\n"
     "   ON b.organism_id=o.id WHERE b.board_uuid=v_act.board_uuid FOR NO KEY UPDATE OF o; END IF;\n"
     " -- Asked without a place: the subject and the putting forward are here too, or nothing is (0304).\n"
     " IF v_act.authority_source->>'route'='BOARD_ASKING' AND public.disc_board_asked(v_act) IS NOT TRUE THEN\n"
     "   RAISE EXCEPTION 'DISC_COMPLETE' USING ERRCODE='23514'; END IF;\n"),
    ("public.cq_source(bigint,uuid,uuid,text,bigint,timestamptz)", "490b263a1463156d658ea3cbdc1ca26c711d352c22f9585cb070f85ea742d653",
     "   IF NOT public.disc_audience(p_lo,v_board.circle_id,p_person,v_category.access_level,p_cut) THEN PERFORM",
     "   -- The Organisation Coordinator without a place puts forward the vote they start, in the same act (0304).\n"
     "   IF p_op='INITIATE' THEN\n"
     "     v_office:=public.disc_board_asking(p_lo,v_board.circle_id,p_person,v_category.category_uuid,p_thread,p_cut);\n"
     "     IF v_office IS NOT NULL THEN RETURN v_office; END IF;\n"
     "   END IF;\n"
     "   IF NOT public.disc_audience(p_lo,v_board.circle_id,p_person,v_category.access_level,p_cut) THEN PERFORM",
     ("   PERFORM public.cq_refuse('CQ_PREPARE_SUGGESTION');\n",
      "   -- A vote that a Coordinator without a place asked for: any trustee may mark it prepared (0304, ruling ABH1).\n"
      "   v_office:=public.disc_board_asked_trustee(p_lo,v_board.circle_id,p_person,p_thread,p_cut);\n"
      "   IF v_office IS NOT NULL THEN RETURN v_office; END IF;\n"
      "   PERFORM public.cq_refuse('CQ_PREPARE_SUGGESTION');\n")),
    ("public.c500_legacy_attachment_facts(public.core_cqact,timestamptz)", "2ec49029fe5074d059aec2a61816044bd4198c7dfb179234894953c777305f6e",
     " IF NOT public.cq3_qualified(a.facts->'count'->>'kind') THEN RETURN extra||'{\"disposition\":\"NO_AUTHORITY\"}'::jsonb; END IF;\n",
     " IF NOT public.cq3_qualified(a.facts->'count'->>'kind') THEN RETURN extra||'{\"disposition\":\"NO_AUTHORITY\"}'::jsonb; END IF;\n"
     " -- A law that a Coordinator without a place asked for: the words voted on still say this one version (0304).\n"
     " IF att->>'kind'='LAW' AND EXISTS(SELECT FROM public.core_discthread t JOIN public.core_discpostact s ON s.act_uuid=t.creation_act\n"
     "     WHERE t.thread_uuid=a.thread_uuid AND s.authority_source->>'route'='BOARD_ASKING')\n"
     "   AND (SELECT public.disc_law_said(a.organism_id,att#>>'{spec,resource}',att#>>'{spec,version}',t.title,b.markdown)\n"
     "     FROM public.core_discthread t, public.core_discbody b WHERE t.thread_uuid=a.thread_uuid\n"
     "       AND b.version_uuid::text=a.facts->>'version') IS NOT TRUE THEN\n"
     "   RETURN extra||jsonb_build_object('disposition','NO_EFFECT','reason',\n"
     "     'The words the Board voted on no longer say what this law says, so it is not in force. Ask the Board again.'); END IF;\n"),
)


def install(apps, editor):
    # A rule that is not its pinned text stops the migration, and nothing is changed.
    for made in (NAMES, APART, TITLE, LAW_QUESTION, LAW_SAID, ASKING, ASKER, ASKED, KEPT, TRUSTEE):
        editor.execute(made, params=None)
    edit_rules(editor, RULES, forward=True)


class Migration(migrations.Migration):
    dependencies = [("core", "0303_the_organisation_coordinator_opens_the_board")]
    operations = [
        # Which entry of the record a change of date is about. Empty for every row there is, so no row is written.
        migrations.AddField("boardvotesubject", "changes_term", models.ForeignKey(
            blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name="+", to="core.boardseatterm")),
        migrations.RunPython(install),
    ]

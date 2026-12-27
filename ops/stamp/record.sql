-- One organisation's own record, as one text file. It holds people's words: keep it off every Machine and every public place.
-- Run:  psql <connection> -XAtq -v ON_ERROR_STOP=1 -v org=<the organisation's reference> -f ops/stamp/record.sql -o <file>
-- Every statement is bound to that one organisation by :lo. The trustee checks the file with receipts/check_record.py.
-- Lines, fields parted by a tab:
--   record  1  <organisation>  <the instant it was read>
--   chain   <kind>  <the chain's reference>
--   entry   <position>  <link>  <the exact text the link was made from>
--   text    <kind>  <reference>  <fingerprint>  <bytes hashed before the text, in hex, or ->  <the exact text hashed, as a JSON string>
--   removed <kind>  <reference>  <fingerprint>  (the words were removed with a person's data; their fingerprint stays in the act)
BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;
SELECT id AS lo FROM public.core_livingorganism WHERE organism_id = :'org'::uuid \gset
SELECT 'record' || E'\t1\t' || :'org'::uuid || E'\t' || to_char(now() AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US"Z"');

-- The chains. Eight kinds carry a column that ties them to one organisation. The other five kinds of chain (authority basis,
-- contested determination, visibility grant, obligation case, planning classification) carry none, so they are left out:
-- nothing is written here that cannot be shown to be this organisation's own.
SELECT format($q$SELECT x.line FROM (
    SELECT a.id, 0 AS n, 'chain' || E'\t' || %1$L || E'\t' || a.%2$I AS line FROM public.%1$I a WHERE %5$s
    UNION ALL
    SELECT a.id, e.sequence, 'entry' || E'\t' || e.sequence || E'\t' || e.l1_commitment || E'\t'
           || public.s015_0022_l1_preimage(('public.' || %3$L)::regclass, to_jsonb(e))
      FROM public.%1$I a JOIN public.%3$I e ON e.%4$I = a.id WHERE %5$s) x ORDER BY x.id, x.n$q$,
    k.token, k.reference, k.entries, k.link, k.owner)
FROM (VALUES
    ('core_livingorganism', 'organism_id', 'core_livingorganismevent', 'living_organism_id', 'a.id = ' || :lo),
    ('core_circle', 'circle_uuid', 'core_circlestateevent', 'circle_id', 'a.parent_organism_id = ' || :lo),
    ('core_organismmembership', 'membership_uuid', 'core_organismmembershiptransition', 'membership_id', 'a.living_organism_id = ' || :lo),
    ('core_contextualroleassignment', 'assignment_uuid', 'core_contextualroleassignmentstateevent', 'assignment_id',
     'a.membership_id IN (SELECT id FROM public.core_organismmembership WHERE living_organism_id = ' || :lo || ')'),
    ('core_membershipcondition', 'condition_uuid', 'core_membershipconditionstateevent', 'condition_id',
     'a.subject_membership_id IN (SELECT id FROM public.core_organismmembership WHERE living_organism_id = ' || :lo || ')'),
    ('core_essentialcoveragecase', 'case_uuid', 'core_coverageassessment', 'case_id', 'a.living_organism_id = ' || :lo),
    ('core_restrictedcontinuitycase', 'case_uuid', 'core_restrictedcontinuityevent', 'case_id', 'a.living_organism_id = ' || :lo),
    ('core_applicationlineage', 'lineage_uuid', 'core_applicationlineageevent', 'application_lineage_id',
     'a.application_id IN (SELECT id FROM public.core_application WHERE living_organism_id = ' || :lo || ')')
) k(token, reference, entries, link, owner) \gexec

-- The words. Each line gives the exact text that was hashed. Its fingerprint must be found in an entry above, or in a text
-- that is itself found there. A post's words are hashed after their own key (from version 26); older posts have none.

-- Discussion boards and categories: the act holds the name and the description.
SELECT 'text' || E'\tboard act\t' || a.act_uuid || E'\t' || a.fingerprint || E'\t-\t' || to_json('INTEVIA:DISC1:1:' || public.l_canonical(a.payload))
  FROM public.core_discact a JOIN public.core_discboard b USING (board_uuid) WHERE b.organism_id = :lo ORDER BY a.recorded_at, a.act_uuid;

-- Discussion topics, posts and edits: the act holds the title and the fingerprint of the words.
SELECT 'text' || E'\tpost act\t' || a.act_uuid || E'\t' || a.fingerprint || E'\t-\t' || to_json('INTEVIA:DISC1:1:' || public.l_canonical(a.payload))
  FROM public.core_discpostact a JOIN public.core_discboard b USING (board_uuid) WHERE b.organism_id = :lo ORDER BY a.recorded_at, a.act_uuid;
SELECT 'text' || E'\tpost words\t' || v.version_uuid || E'\t' || v.body_fingerprint || E'\t' || coalesce(encode(d.fingerprint_key, 'hex'), '-')
       || E'\t' || to_json(replace(replace(d.markdown, E'\r\n', E'\n'), E'\r', E'\n'))
  FROM public.core_discbody d JOIN public.core_discpostversion v USING (version_uuid)
  JOIN public.core_discpostact a ON a.act_uuid = v.act_uuid JOIN public.core_discboard b ON b.board_uuid = a.board_uuid
 WHERE b.organism_id = :lo AND NOT (d.markdown = '' AND d.fingerprint_key IS NULL) ORDER BY a.recorded_at, v.version_uuid;
-- Words that were removed (migration 0267 empties them and destroys their key). They must not read as words that were changed.
SELECT 'removed' || E'\tpost words\t' || v.version_uuid || E'\t' || v.body_fingerprint
  FROM public.core_discbody d JOIN public.core_discpostversion v USING (version_uuid)
  JOIN public.core_discpostact a ON a.act_uuid = v.act_uuid JOIN public.core_discboard b ON b.board_uuid = a.board_uuid
 WHERE b.organism_id = :lo AND d.markdown = '' AND d.fingerprint_key IS NULL ORDER BY a.recorded_at, v.version_uuid;

-- A Topic's title, for a Topic started after migration 0264: its first act holds the title's fingerprint and not the title.
-- The fingerprint is SHA-256 over the Topic's own 32-byte key, then the title as UTF-8 with its line ends made LF
-- (discp_body_fingerprint, migration 0175), as for a post's words. An older Topic's title is in its act, above.
-- A title that has been removed has no key: its fingerprint then matches nothing, as intended, and it is said to be removed.
-- Before 0264 there is no such column, so the key is read through the row itself, and there is no such Topic.
SELECT 'text' || E'\ttopic title\t' || t.thread_uuid || E'\t' || (a.payload ->> 'title_fingerprint') || E'\t' || encode((to_jsonb(t) ->> 'title_key')::bytea, 'hex')
       || E'\t' || to_json(replace(replace(t.title, E'\r\n', E'\n'), E'\r', E'\n'))
  FROM public.core_discthread t JOIN public.core_discpostact a ON a.act_uuid = t.creation_act
  JOIN public.core_discboard b ON b.board_uuid = a.board_uuid
 WHERE b.organism_id = :lo AND to_jsonb(t) ->> 'title_key' IS NOT NULL AND a.payload ? 'title_fingerprint' ORDER BY a.recorded_at, t.thread_uuid;
SELECT 'removed' || E'\ttopic title\t' || t.thread_uuid || E'\t' || (a.payload ->> 'title_fingerprint')
  FROM public.core_discthread t JOIN public.core_discpostact a ON a.act_uuid = t.creation_act
  JOIN public.core_discboard b ON b.board_uuid = a.board_uuid
 WHERE b.organism_id = :lo AND to_jsonb(t) ->> 'title_key' IS NULL AND a.payload ? 'title_fingerprint' ORDER BY a.recorded_at, t.thread_uuid;

-- Votes: the act holds the request and the facts of the result. The question is a post, whose words are above.
SELECT 'text' || E'\tvote act\t' || a.act_uuid || E'\t' || a.fingerprint || E'\t-\t' || to_json('INTEVIA:DISC1:1:' || public.l_canonical(
         jsonb_build_object('domain', 'DISC2', 'operation', a.operation, 'request', a.request, 'facts', a.facts, 'owner', :'org'::uuid,
                            'thread', a.thread_uuid, 'board', a.board_uuid, 'act', a.act_uuid, 'source', a.authority_source)))
  FROM public.core_cqact a WHERE a.organism_id = :lo ORDER BY a.ordinal;

-- Law acts: the command that was fingerprinted. It names the Policy by document and version number.
SELECT 'text' || E'\tlaw act\t' || e.event_uuid || E'\t' || i.request_fingerprint || E'\t'
       || encode(convert_to('INTEVIA:S015:COMMAND_INTAKE:v1', 'UTF8') || '\x00'::bytea, 'hex') || E'\t' || to_json(public.l_canonical(
         jsonb_build_object('schema', i.fingerprint_schema, 'entry', i.entry, 'action', i.action, 'actor_identity_id', i.actor_identity_id,
                            'actor_access_epoch', i.actor_access_epoch, 'request_reference', i.request_reference,
                            'idempotency_key', i.idempotency_key, 'target', jsonb_build_object('organism', d.target -> 'spec' ->> 'organism',
                            'resource', d.target -> 'spec' ->> 'resource'), 'command', d.target -> 'spec', 'omitted', '[]'::jsonb)))
  FROM public.core_lawact l JOIN public.core_livingorganismevent e ON e.id = l.event_id
  JOIN public.core_commandintake i ON i.id = l.intake_id JOIN public.core_authoritydecision d ON d.id = l.decision_id
 WHERE e.living_organism_id = :lo ORDER BY e.sequence;

-- Policies: the words of each version a law act of this organisation names. Their fingerprint is not in the command today,
-- so the checker says of each: it matches its own fingerprint, and that fingerprint is nowhere in the stamped record.
-- A law that was not written as a Policy here (INTEVIA's charters) has no fingerprint of its own kept. It is made here from its
-- words, so that no adopted law is left out of the file without a word.
SELECT DISTINCT 'text' || E'\tPolicy words\t' || r.resource_id || ' version ' || v.version_number || E'\t'
       || coalesce(p.content_sha256, encode(sha256(convert_to(v.content, 'UTF8')), 'hex')) || E'\t-\t' || to_json(v.content)
  FROM public.core_lawact l JOIN public.core_livingorganismevent e ON e.id = l.event_id
  JOIN public.core_authoritydecision d ON d.id = l.decision_id
  JOIN public.core_libraryresource r ON r.resource_id::text = d.target -> 'spec' ->> 'resource'
  JOIN public.core_libraryresourceversion v ON v.resource_id = r.id AND v.version_number = (d.target -> 'spec' ->> 'version')::integer
  LEFT JOIN public.core_libpolicyversion p ON p.version_id = v.id
 WHERE e.living_organism_id = :lo;
-- A vote can adopt a version without a core_lawact. Tie these rows to the implementing vote's event.
SELECT 'text' || E'\tPolicy words\t' || r.resource_id || ' version ' || v.version_number || ' adopted by ' || e.event_uuid || E'\t'
       || coalesce(p.content_sha256, encode(sha256(convert_to(v.content, 'UTF8')), 'hex')) || E'\t-\t' || to_json(v.content)
  FROM public.core_organismlawbinding b JOIN public.core_livingorganismevent e ON e.id = b.adoption_event_id
  JOIN public.core_libraryresource r ON r.id = b.resource_id
  JOIN public.core_libraryresourceversion v ON v.id = b.version_id AND v.resource_id = r.id
  LEFT JOIN public.core_libpolicyversion p ON p.version_id = v.id
 WHERE b.organism_id = :lo AND e.living_organism_id = :lo AND e.action = 'RECORD_CQ' ORDER BY e.sequence;
COMMIT;

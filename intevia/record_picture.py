"""The whole lineage record as one picture, so that a release can compare the record before it with the record after it.

Counts, seconds and one fingerprint may leave the Machine. No word, no reference of a chain and no link may."""

import hashlib
import json
from pathlib import Path
import re
import time

SECONDS = 120
KINDS = 13
# Two fingerprints can be compared only where the same program made them.
FORM = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()[:12]
# The one line that leaves the Machine. An older image says it to a newer release, so its words stay as they are.
LINE = ("INTEVIA record {when}. Form: {form}. Fingerprint: {fingerprint}. Chains: {chains}. Entries: {entries}. Words: {words}. "
        "Faults: {faults}. Seconds: {seconds}.")
WORD = "INTEVIA record {when}. {word}."
SAID = re.compile(r"INTEVIA record (?P<when>before|after|judge)\. (?:(?P<word>Not read|No record)|Form: (?P<form>[a-f0-9]{12})\. "
                  r"Fingerprint: (?P<fingerprint>[a-f0-9]{64})\. Chains: (?P<chains>\d{1,12})\. Entries: (?P<entries>\d{1,12})\. "
                  r"Words: (?P<words>\d{1,12})\. Faults: (?P<faults>\d{1,12})\. Seconds: (?P<seconds>\d{1,6}\.\d))\.", re.ASCII)
FAULTS = {"links_not_made_again": "links are not made again from their entries",
          "links_the_database_does_not_make": "links are not made again by the database's own function",
          "entries_that_do_not_follow": "entries do not follow the entry before them",
          "heads_not_at_the_last_entry": "chains do not point to their last entry",
          "voices_not_whole": "records of a Collective voice do not read whole"}
# The words that a chain only points to: every kind of text line in ops/stamp/record.sql, for all organisations.
# Each gives a reference, a fingerprint, the bytes hashed before the text, and the exact text.
ACT = "'INTEVIA:DISC1:1:'||public.l_canonical("
LINES = r"replace(replace(%s,E'\r\n',E'\n'),E'\r',E'\n')"
WORDS = {
    "board act": f"SELECT a.act_uuid::text,a.fingerprint,NULL::bytea,{ACT}a.payload) FROM public.core_discact a",
    "post act": f"SELECT a.act_uuid::text,a.fingerprint,NULL::bytea,{ACT}a.payload) FROM public.core_discpostact a",
    "post words": f"""SELECT v.version_uuid::text,v.body_fingerprint,d.fingerprint_key,{LINES % 'd.markdown'}
        FROM public.core_discbody d JOIN public.core_discpostversion v USING (version_uuid)
        WHERE NOT (d.markdown='' AND d.fingerprint_key IS NULL)""",
    "topic title": f"""SELECT t.thread_uuid::text,a.payload->>'title_fingerprint',(to_jsonb(t)->>'title_key')::bytea,{LINES % 't.title'}
        FROM public.core_discthread t JOIN public.core_discpostact a ON a.act_uuid=t.creation_act
        WHERE to_jsonb(t)->>'title_key' IS NOT NULL AND a.payload ? 'title_fingerprint'""",
    "vote act": f"""SELECT a.act_uuid::text,a.fingerprint,NULL::bytea,{ACT}jsonb_build_object('domain','DISC2','operation',a.operation,
        'request',a.request,'facts',a.facts,'owner',o.organism_id,'thread',a.thread_uuid,'board',a.board_uuid,'act',a.act_uuid,
        'source',a.authority_source)) FROM public.core_cqact a JOIN public.core_livingorganism o ON o.id=a.organism_id""",
    "law act": r"""SELECT e.event_uuid::text,i.request_fingerprint,convert_to('INTEVIA:S015:COMMAND_INTAKE:v1','UTF8')||'\x00'::bytea,
        public.l_canonical(jsonb_build_object('schema',i.fingerprint_schema,'entry',i.entry,'action',i.action,
        'actor_identity_id',i.actor_identity_id,'actor_access_epoch',i.actor_access_epoch,'request_reference',i.request_reference,
        'idempotency_key',i.idempotency_key,'target',jsonb_build_object('organism',d.target->'spec'->>'organism',
        'resource',d.target->'spec'->>'resource'),'command',d.target->'spec','omitted','[]'::jsonb))
        FROM public.core_lawact l JOIN public.core_livingorganismevent e ON e.id=l.event_id
        JOIN public.core_commandintake i ON i.id=l.intake_id JOIN public.core_authoritydecision d ON d.id=l.decision_id""",
    "Policy words": """SELECT DISTINCT r.resource_id||' version '||v.version_number,
        coalesce(p.content_sha256,encode(sha256(convert_to(v.content,'UTF8')),'hex')),NULL::bytea,v.content
        FROM public.core_lawact l JOIN public.core_authoritydecision d ON d.id=l.decision_id
        JOIN public.core_libraryresource r ON r.resource_id::text=d.target->'spec'->>'resource'
        JOIN public.core_libraryresourceversion v ON v.resource_id=r.id AND v.version_number=(d.target->'spec'->>'version')::integer
        LEFT JOIN public.core_libpolicyversion p ON p.version_id=v.id""",
    "Policy words adopted by a vote": """SELECT r.resource_id||' version '||v.version_number||' adopted by '||e.event_uuid,
        coalesce(p.content_sha256,encode(sha256(convert_to(v.content,'UTF8')),'hex')),NULL::bytea,v.content
        FROM public.core_organismlawbinding b JOIN public.core_livingorganismevent e ON e.id=b.adoption_event_id
        JOIN public.core_libraryresource r ON r.id=b.resource_id
        JOIN public.core_libraryresourceversion v ON v.id=b.version_id AND v.resource_id=r.id
        LEFT JOIN public.core_libpolicyversion p ON p.version_id=v.id
        WHERE e.living_organism_id=b.organism_id AND e.action='RECORD_CQ'"""}


class NotRead(Exception):
    pass


class Reader:
    # The caller holds the transaction. Rows come in parts, so that a long record does not have to fit into memory.
    def __init__(self, cursor, seconds):
        self.db, self.start = cursor.connection, time.monotonic()
        self.end = self.start + seconds

    def limit(self, cursor):
        left = self.end - time.monotonic()
        if left <= 0:
            raise NotRead("The record was not read within its time.")
        cursor.execute("SELECT set_config('statement_timeout', %s, true)", [str(max(1, int(left * 1000)))])

    def rows(self, sql, *values):
        with self.db.cursor() as plain, self.db.cursor(name="record_picture") as cursor:
            self.limit(plain)
            cursor.execute(sql, values or None)
            while part := cursor.fetchmany(2000):
                yield from part
                self.limit(plain)


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def picture(cursor, seconds=SECONDS, voices=True):
    cursor.execute("SELECT current_setting('statement_timeout')")
    timeout, = cursor.fetchone()
    read = Reader(cursor, seconds)
    kinds = list(read.rows("SELECT anchor_token,identity_col,event_table,fk_col,head_col,empty_chain_permitted FROM public.s015_anchor_map() ORDER BY 1"))
    if len(kinds) != KINDS or not all(re.fullmatch("[a-z0-9_]+", name) for kind in kinds for name in kind[:5]):
        raise NotRead("The map of the chains is not the one expected.")
    tables = sorted({kind[0] for kind in kinds} | {kind[2] for kind in kinds})
    layout = list(read.rows("""SELECT c.relname::text,a.attnum::text,a.attname::text,format_type(a.atttypid,a.atttypmod)
        FROM pg_catalog.pg_attribute a JOIN pg_catalog.pg_class c ON c.oid=a.attrelid
        WHERE c.relnamespace='public'::regnamespace AND c.relname=ANY(%s) AND a.attnum>0 AND NOT a.attisdropped
        ORDER BY c.relname,a.attnum""", tables))
    faults, chains, entries = dict.fromkeys(FAULTS, 0), {}, 0
    for token, _, events, fk, head, empty in kinds:
        last = {}
        for owner, number, key, before, link, link_before, text, made in read.rows(f"""SELECT e.{fk}::text,e.sequence,e.id::text,
                coalesce(e.predecessor_id::text,'-'),coalesce(e.l1_commitment,'-'),coalesce(e.predecessor_l1_commitment,'-'),x.text,
                public.s015_0022_digest('s015r1',x.text) FROM public.{events} e
                CROSS JOIN LATERAL (SELECT public.s015_0022_l1_preimage('public.{events}'::regclass,to_jsonb(e)) AS text OFFSET 0) x
                ORDER BY e.{fk},e.sequence,e.id"""):
            entries += 1
            faults["links_not_made_again"] += link != "s015r1:" + digest(text or "")
            faults["links_the_database_does_not_make"] += link != made
            faults["entries_that_do_not_follow"] += (number, before, link_before) != last.get(owner, (1, "-", "-"))
            last[owner] = number + 1, key, link
            count, whole = chains.setdefault((events, owner), [0, hashlib.sha256()])
            chains[events, owner][0] = count + 1
            whole.update((json.dumps([number, key, before, link, link_before, text]) + "\n").encode())
        for owner, tip in read.rows(f"SELECT a.id::text,coalesce(to_jsonb(a)->>'{head}','-') FROM public.{token} a"):
            found = last.pop(owner, None)
            faults["heads_not_at_the_last_entry"] += tip != found[1] if found else tip != "-" or not empty
        faults["heads_not_at_the_last_entry"] += len(last)
    words = {}
    for kind, sql in WORDS.items():
        count, whole = 0, hashlib.sha256()
        for row in read.rows("SELECT q.r,q.f,encode(sha256(coalesce(q.b,''::bytea)||convert_to(q.t,'UTF8')),'hex') FROM ("
                             + sql + ") q(r,f,b,t) ORDER BY q.r COLLATE \"C\",q.f COLLATE \"C\",3"):
            count += 1
            whole.update((json.dumps(row) + "\n").encode())
        words[kind] = count, whole.hexdigest()
    # The website's own login may not ask this one. The release's login must.
    if voices and next(read.rows("SELECT to_regprocedure('public.cv_stamp_faults()') IS NOT NULL"))[0]:
        faults["voices_not_whole"], = next(read.rows("SELECT count(*) FROM public.cv_stamp_faults()"))
    cursor.execute("SELECT set_config('statement_timeout', %s, true)", [timeout])
    chains = {name: (count, whole.hexdigest()) for name, (count, whole) in chains.items()}
    layout = digest(json.dumps(layout))
    return dict(layout=layout, chains=chains, words=words, faults=faults, entries=entries, seconds=round(time.monotonic() - read.start, 1),
                fingerprint=digest(json.dumps([layout, sorted([*name, *value] for name, value in chains.items()), sorted(words.items())])))


def public(seen):
    return dict(fingerprint=seen["fingerprint"], chains=len(seen["chains"]), entries=seen["entries"],
                words=sum(count for count, _ in seen["words"].values()), seconds=seen["seconds"], **seen["faults"])


def unclean(seen):
    return [f"{count} {FAULTS[name]}." for name, count in seen["faults"].items() if count]


def compare(before, after, allowed=None):
    if allowed is not None:
        return ["No release may add entries: that exception is not built."]
    said = unclean(after)
    if before["layout"] != after["layout"]:
        said.append("The layout that the links are made of has changed.")
    old, new = before["chains"], after["chains"]
    for name, (count, whole) in old.items():
        if name not in new:
            said.append(f"A chain is gone ({name[0]}).")
        elif new[name] != (count, whole):
            said.append(f"A chain differs ({name[0]}: {count} entries before, {new[name][0]} after).")
    if more := len(new.keys() - old.keys()):
        said.append(f"{more} chains are new.")
    for kind, (count, whole) in before["words"].items():
        if after["words"].get(kind) != (count, whole):
            said.append(f"The words differ ({kind}: {count} before, {after['words'].get(kind, (0, ''))[0]} after).")
    return said


def line(when, seen=None, word="Not read"):
    if seen is None:
        return WORD.format(when=when, word=word)
    numbers = public(seen)
    return LINE.format(when=when, form=FORM, faults=sum(numbers[name] for name in FAULTS),
                       **{name: numbers[name] for name in ("fingerprint", "chains", "entries", "words", "seconds")})


def heard(text):
    # What one line says, or None where it is not such a line.
    found = SAID.fullmatch(text.strip())
    if not found:
        return None
    said = {name: value for name, value in found.groupdict().items() if value is not None}
    return {name: value if name in ("when", "word", "form", "fingerprint") else float(value) if name == "seconds" else int(value)
            for name, value in said.items()}


def judge(seconds=SECONDS):
    # The second judge: this version's own program, run from its image on the website's Machine by the release that follows it.
    try:
        import django
        django.setup()
        from django.db import connection, transaction
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            print(line("judge", picture(cursor, seconds, voices=False)), flush=True)
    except Exception:
        print(line("judge"), flush=True)

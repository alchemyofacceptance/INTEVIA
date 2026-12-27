"""A new Topic's title is kept outside the permanent record, as a post's words are (C1-1536).

Until now a Topic's title sat in the START act's own payload, in plain words, so no later
removal could reach it. From here the database takes the title out of the payload before the
act is recorded. It makes a random 32-byte key, keeps it beside the title on the Topic's own
row and nowhere else, and records in the payload SHA-256 over the key followed by the title.
Destroying the key with the title leaves a fingerprint that matches nothing.

A caller still sends the title inside the payload: nothing changes for a page. A replay finds
the key stored the first time, so the same title gives the same payload and the same receipt.

Two kinds of Topic keep a plain title in the payload. A Topic recorded before this migration
keeps what it has: its act is not touched, and its title stays in the permanent record. A
CARE guidance act is one of INTEVIA's own fixed sentences, and its rule compares the whole
payload with a view that cannot hold a key.

This migration removes nothing and builds no removal. It makes one possible, for every Topic
started from here on (the removal itself is built with the removal flow, ruling TO8).

Forward only. No existing row is read or changed: the new column is empty for rows already
recorded. Each installed rule is pinned by digest; if it is not the text this migration
expects, nothing is changed and the cause is shown.
"""
from django.db import migrations

from core.migrations._c500_rule_edits import edit_rules

SQL = r"""
ALTER TABLE public.core_discthread ADD COLUMN title_key bytea;
COMMENT ON COLUMN public.core_discthread.title_key IS
 'The key that locks this title''s fingerprint. It lives here only and is destroyed with the title.';
"""

EXECUTE = "public.discp_execute(jsonb,text,bigint,bigint,timestamptz)"
INPUT = "public.discp_input()"
VALIDATE = "public.discp_validate(jsonb,bigint,timestamptz)"

# The executor. The title is read before it leaves the payload, and the Topic's row is made from that reading.
DECLARED = " v_text_key bytea;\n"
DECLARED_WITH_TITLE = DECLARED + " v_title text:=p_payload->>'title'; v_title_key bytea;\n"

SOURCE_READ = " v_source:=public.discp_source(p_payload,p_actor,v_stamp);\n"
TITLE_MOVED = """ -- Take a new Topic's title out of the payload, and put in a fingerprint locked with a key that only
 -- the Topic's own row will hold. A replay finds the key it stored the first time. A title that the
 -- check would refuse stays where it is, and is refused as before. CARE's fixed sentences stay plain.
 IF v_op='START' AND jsonb_typeof(p_payload->'title')='string' AND length(v_title) BETWEEN 1 AND 90
    AND btrim(v_title)<>'' AND NOT (p_payload ? 'care_guidance') THEN
   SELECT t.title_key INTO v_title_key FROM public.core_discthread t WHERE t.creation_act=v_key;
   IF NOT FOUND THEN v_title_key:=uuid_send(gen_random_uuid())||uuid_send(gen_random_uuid()); END IF;
   IF v_title_key IS NOT NULL THEN
     p_payload:=(p_payload-'title'-'title_fingerprint')||jsonb_build_object('title_fingerprint',
       public.discp_body_fingerprint(v_title_key,v_title));
   END IF;
 END IF;
""" + SOURCE_READ

ROW_MADE = """   INSERT INTO public.core_discthread
      (thread_uuid, category_uuid, creation_act, topic_type, title, record_kind, office_definition_uuid)
   VALUES (v_thread,(p_payload->>'category')::uuid,v_key,p_payload->>'type',p_payload->>'title',
           'ORDINARY',(p_payload->>'office_definition_uuid')::uuid);"""
ROW_MADE_WITH_KEY = """   INSERT INTO public.core_discthread
      (thread_uuid, category_uuid, creation_act, topic_type, title, record_kind, office_definition_uuid, title_key)
   VALUES (v_thread,(p_payload->>'category')::uuid,v_key,p_payload->>'type',v_title,
           'ORDINARY',(p_payload->>'office_definition_uuid')::uuid,v_title_key);"""

# The record guard. A new act carries a fingerprint and no title: the row's title and key must give it.
# An act with a plain title is an old one or CARE's: its row has the same title and no key.
PLAIN_TITLE = " OR NEW.title IS DISTINCT FROM v_act.payload->>'title'\n"
EITHER_TITLE = """ OR (CASE WHEN v_act.payload ? 'title_fingerprint'
            THEN v_act.payload ? 'title' OR NEW.title_key IS NULL OR octet_length(NEW.title_key)<>32
              OR public.discp_body_fingerprint(NEW.title_key,NEW.title) IS DISTINCT FROM v_act.payload->>'title_fingerprint'
            ELSE NEW.title_key IS NOT NULL OR NEW.title IS DISTINCT FROM v_act.payload->>'title' END)
"""

# The check of a new act. From here a START act holds a title's fingerprint and never the title, so no
# caller can put a title into the permanent record. The title's own length is checked by the executor
# before it moves, and by the Topic row's own constraint. CARE's fixed sentences keep the old check.
TITLE_CHECKED = """   IF jsonb_typeof(p_payload->'title') IS DISTINCT FROM 'string' OR length(p_payload->>'title') NOT BETWEEN 1 AND 90
     OR btrim(p_payload->>'title')='' OR coalesce(p_payload->>'type' IN ('TOPIC','QUESTION','SUGGESTION'),false) IS NOT TRUE THEN"""
FINGERPRINT_CHECKED = """   IF coalesce(p_payload->>'type' IN ('TOPIC','QUESTION','SUGGESTION'),false) IS NOT TRUE
     OR (CASE WHEN p_payload ? 'care_guidance'
           THEN jsonb_typeof(p_payload->'title') IS DISTINCT FROM 'string' OR length(p_payload->>'title') NOT BETWEEN 1 AND 90
             OR btrim(p_payload->>'title')=''
           ELSE p_payload ? 'title' OR jsonb_typeof(p_payload->'title_fingerprint') IS DISTINCT FROM 'string'
             OR (p_payload->>'title_fingerprint') COLLATE "C" !~ '^[0-9a-f]{64}$' END) THEN"""

# Digests are of the rules as installed today: the executor and the record guard as 0175 left them
# (replayed from 0100 through 0110, 0138, 0162 and 0175, each earlier pin reproduced), the check as 0073 made it.
RULES = (
    (EXECUTE, "db9e6d5c0d1ea62288a837cb9319fdfb78b7d9b79e00eed2417ff0669a5d0f16",
     DECLARED, DECLARED_WITH_TITLE, (SOURCE_READ, TITLE_MOVED), (ROW_MADE, ROW_MADE_WITH_KEY)),
    (INPUT, "04eac2b7bd4b95330f26f4adc3dd393f6e69fecce32c81cf71f394fc7e5e4453",
     PLAIN_TITLE, EITHER_TITLE),
    (VALIDATE, "55c477b61cfc7e4795f02ef844b49ff9e3e803745875b94ba72207a4d18c4f0a",
     TITLE_CHECKED, FINGERPRINT_CHECKED),
)


def install(apps, editor):
    """Add the key column, then apply the rule edits, forward only.

    A rule that is not the pinned text stops the migration and nothing is changed.
    """
    editor.execute(SQL, params=None)
    edit_rules(editor, RULES, forward=True)


class Migration(migrations.Migration):
    dependencies = [("core", "0263_support_removal_requests")]
    operations = [migrations.RunPython(install)]

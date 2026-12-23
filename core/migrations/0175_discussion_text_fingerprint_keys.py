"""The fingerprint of a new Discussion text is locked with a key of its own.

Until now a post's fingerprint was a plain SHA-256 of its words, so anyone who could read
the permanent record could test a guess at a removed text. From here the database makes a
random 32-byte key for each new text and each edit, keeps it beside the words and nowhere
else, and records SHA-256 over the key followed by the words. Destroying the key with the
words leaves a fingerprint that matches nothing.

The key never enters the act's payload, so it is not in the act, in the act's own
fingerprint input or in the organisation's history. A caller no longer supplies the
fingerprint: the executor writes it into the payload, as it already writes an omitted
quote. A replay reads the key stored the first time, so the same words give the same
payload and the same receipt.

Two kinds of text keep a plain fingerprint. A post recorded before this migration keeps
what it has. A CARE guidance post is one of INTEVIA's own fixed sentences, and its rule
compares the whole payload with a view that cannot hold a key.

Forward only. No existing row is read or changed: the new column is empty for rows already
recorded. Each installed rule is pinned by digest; if it is not the text this migration
expects, nothing is changed and the cause is shown.
"""
from django.db import migrations

from core.migrations._c500_rule_edits import edit_rules

SQL = r"""
ALTER TABLE public.core_discbody ADD COLUMN fingerprint_key bytea;
COMMENT ON COLUMN public.core_discbody.fingerprint_key IS
 'The key that locks this text''s fingerprint. It lives here only and is destroyed with the text.';

CREATE FUNCTION public.discp_body_fingerprint(p_key bytea,p_body text) RETURNS text LANGUAGE sql IMMUTABLE STRICT AS $$
 SELECT encode(sha256(p_key||convert_to(replace(replace(p_body,E'\r\n',E'\n'),E'\r',E'\n'),'UTF8')),'hex')
$$;
"""

EXECUTE = "public.discp_execute(jsonb,text,bigint,bigint,timestamptz)"
INPUT = "public.discp_input()"
REFERRAL = "public.cq3_accept_referral(public.core_cqact,timestamptz)"

DECLARED = " v_conflict_name text; v_conflict_table text; v_conflict_schema text;\n"
DECLARED_WITH_KEY = DECLARED + " v_text_key bytea;\n"

QUOTE_RESOLVED = "   p_payload:=p_payload||jsonb_build_object('quote',v_quote);\n END IF;\n"
FINGERPRINT_MADE = QUOTE_RESOLVED + """ -- Make the text's fingerprint here, locked with a key that only the body row will hold.
 -- A replay finds the key it stored the first time. CARE's fixed sentences stay plain.
 IF v_op IN ('START','REPLY','EDIT') AND p_body IS NOT NULL AND NOT (p_payload ? 'care_guidance') THEN
   SELECT b.fingerprint_key INTO v_text_key FROM public.core_discbody b WHERE b.version_uuid=v_key;
   IF NOT FOUND THEN v_text_key:=uuid_send(gen_random_uuid())||uuid_send(gen_random_uuid()); END IF;
   p_payload:=(p_payload-'body_fingerprint')||jsonb_build_object('body_fingerprint',
     CASE WHEN v_text_key IS NULL THEN public.discp_body_fingerprint(p_body)
          ELSE public.discp_body_fingerprint(v_text_key,p_body) END);
 END IF;
"""

PLAIN_CHECK = "public.discp_body_fingerprint(p_body) IS DISTINCT FROM p_payload->>'body_fingerprint'"
EITHER_CHECK = ("(CASE WHEN v_text_key IS NULL THEN public.discp_body_fingerprint(p_body)"
                " ELSE public.discp_body_fingerprint(v_text_key,p_body) END)"
                " IS DISTINCT FROM p_payload->>'body_fingerprint'")

BODY_STORED = "INSERT INTO public.core_discbody VALUES(v_key,p_body);"
BODY_STORED_WITH_KEY = ("INSERT INTO public.core_discbody(version_uuid,markdown,fingerprint_key)"
                        " VALUES(v_key,p_body,v_text_key);")

PLAIN_RECORD = "   IF v_version.body_fingerprint IS DISTINCT FROM public.discp_body_fingerprint(NEW.markdown) THEN"
# A text without a key is admitted for CARE guidance alone. A key is always 32 bytes.
KEYED_RECORD = """   IF (NEW.fingerprint_key IS NULL AND NOT (v_act.payload ? 'care_guidance'))
     OR octet_length(NEW.fingerprint_key)<>32
     OR v_version.body_fingerprint IS DISTINCT FROM (CASE WHEN NEW.fingerprint_key IS NULL
          THEN public.discp_body_fingerprint(NEW.markdown)
          ELSE public.discp_body_fingerprint(NEW.fingerprint_key,NEW.markdown) END) THEN"""

# A Board with too few voters passes its motion to the members, who must be given the same words. Two texts
# with the same words no longer share a fingerprint, so the words themselves are compared. Where either text
# is no longer there, the match cannot be shown and the referral is refused, as different words are.
SAME_FINGERPRINT = "   OR ref->>'wording_fingerprint' IS DISTINCT FROM a.facts->>'wording_fingerprint'\n"
SAME_WORDS = """   OR NOT EXISTS(SELECT FROM public.core_discbody was JOIN public.core_discbody carried
        ON public.discp_body_fingerprint(carried.markdown)=public.discp_body_fingerprint(was.markdown)
      WHERE was.version_uuid=(ref->>'wording_version')::uuid AND carried.version_uuid=(a.facts->>'version')::uuid)
"""

# Digests are of the rules as installed today: the executor after 0100, 0110, 0138 and 0162,
# the record guard after 0100 and 0110, the referral's check as 0076 made it.
RULES = (
    (EXECUTE, "7b8308d59de24b7385ede496c1403771d827b5f67f208752cf7b8d356ff93977",
     DECLARED, DECLARED_WITH_KEY,
     (QUOTE_RESOLVED, FINGERPRINT_MADE), (PLAIN_CHECK, EITHER_CHECK), (BODY_STORED, BODY_STORED_WITH_KEY)),
    (INPUT, "017b549834bba9a758fe56228b029040bfac92e25f9430ab3ce9862b9ec7d6c4",
     PLAIN_RECORD, KEYED_RECORD),
    (REFERRAL, "b937f177305f7db17d5da0920e51810916b8f05de79581931a8865eef774e6cc",
     SAME_FINGERPRINT, SAME_WORDS),
)


def install(apps, editor):
    """Add the key column and the keyed fingerprint function, then apply the rule edits, forward only.

    A rule that is not the pinned text stops the migration and nothing is changed.
    """
    editor.execute(SQL, params=None)
    edit_rules(editor, RULES, forward=True)


class Migration(migrations.Migration):
    dependencies = [("core", "0174_publisher_and_education_evidence_by_reference")]
    operations = [migrations.RunPython(install)]

"""A Library version may be recorded as the organisation's own document, with who agreed it and when. Forward only.

Three columns on core_libpolicyversion: origin, which is AUTHORED unless the recorder says OWN_DOCUMENT, and for
an own document who agreed it and on what date, as the person recording it declares. One column on the
founder's kept answers for the same question at Germinate.
One installed rule, lib_author_input, changed by anchored edits against its pinned text
(core/migrations/_c500_rule_edits.py): an OWN_DOCUMENT version takes the recording sentence and no other,
every other version takes the sentences it took before and never the recording one.
"""
from django.db import migrations, models

from core.migrations._c500_rule_edits import edit_rules

OWN_DOCUMENT = ("This is our organisation's own document. I am recording it; I do not claim to have written it. "
                "To the best of my knowledge it was agreed as I say here.")

# The origin is written with the version and the table refuses every later change. An own document has
# one name on it, the person recording it, who must say so themselves.
COLUMN = """
ALTER TABLE public.core_libpolicyversion
 ADD COLUMN origin text NOT NULL DEFAULT 'AUTHORED',
 ADD COLUMN agreed_by text,
 ADD COLUMN agreed_on date,
 ADD CONSTRAINT lib_origin CHECK (
   (origin='AUTHORED' AND agreed_by IS NULL AND agreed_on IS NULL)
   OR (origin='OWN_DOCUMENT' AND declared_self AND author_ids=ARRAY[actor_id]
       AND agreed_by IS NOT NULL AND agreed_by IN ('BOARD','MEMBERS','FIRST_TRUSTEES','UNKNOWN')));
"""

HELD = " IF meta.authority_source->>'kind'='CQ_RESULT' AND NEW.held_proof IS NULL THEN"
# Only a first version, recorded by the person who drafted it, in their own words, with no carried or held claim.
HELD_NEW = """ IF meta.origin='OWN_DOCUMENT' AND (v.predecessor_id IS NOT NULL OR NEW.inherited_from IS NOT NULL
    OR NEW.held_proof IS NOT NULL OR NEW.author_id<>meta.actor_id OR NEW.actor_id<>meta.actor_id) THEN
  RAISE EXCEPTION 'LIB: an organisation''s own document is recorded once, by the person recording it.' USING ERRCODE='23514'; END IF;
""" + HELD
SENTENCE = "      THEN 'I declare my authorship of this exact version and confirm its recorded author list is complete.'"
SENTENCE_NEW = ("      THEN (CASE WHEN meta.origin='OWN_DOCUMENT' THEN '" + OWN_DOCUMENT.replace("'", "''") + "'\n"
                "        ELSE 'I declare my authorship of this exact version and confirm its recorded author list is complete.' END)")

# The digest is of lib_author_input as 0129 left it, the last migration to change it.
RULES = (
    ("public.lib_author_input()", "cb8f4d811854deb101b11f79eba6871ddd6d126c8019e2875e03cd533aa84d2c",
     HELD, HELD_NEW, (SENTENCE, SENTENCE_NEW)),
)


def forward(apps, schema_editor):
    edit_rules(schema_editor, RULES, forward=True)


class Migration(migrations.Migration):
    dependencies = [("core", "0187_constitution_import")]
    operations = [
        migrations.RunSQL(COLUMN), migrations.RunPython(forward),
        migrations.AddField(model_name="foundinganswers", name="agreed_by",
                            field=models.CharField(blank=True, db_default="", default="", max_length=20)),
    ]

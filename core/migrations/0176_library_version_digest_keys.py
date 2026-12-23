"""The digest of a new Library document version is locked with a key of its own.

Until now a version's digest was a plain SHA-256 of its title, credit, source and text, so
anyone who could read the permanent record could test a guess at a removed text. From here
each new version has a random 32-byte key on its own detail row. The digest is SHA-256
over the key followed by the same parts as before. Destroying the key with the text leaves
a digest that matches nothing.

The database makes the key and the digest, inside the detail row's own guard. No caller
sends either: a row that arrives with a key or a digest is refused. So the key is never a
value in a statement, where a statement log could hold it. The guard makes the key last,
after every refusal it can foresee, including a second detail for one version, so a
refused row never holds a key that an error's detail could print. The caller reads back
the digest alone.

The key is on the detail row only. The author's claim and the publication record copy the
digest, never the key.

Forward only. No existing row is read or changed: the new column is empty for versions
already recorded, which keep their plain digest. The installed rule is pinned by digest;
if it is not the text this migration expects, nothing is changed and the cause is shown.
"""
from django.db import migrations, models

from core.migrations._c500_rule_edits import edit_rules

PLAIN_DIGEST = """    expected_digest := encode(sha256(
        convert_to('library-document-v1', 'UTF8') || separator ||
"""
KEYED_DIGEST = """    -- The key and the digest are made here and nowhere else. A caller sends neither.
    IF NEW.digest_key IS NOT NULL OR coalesce(NEW.digest, '') <> '' THEN
        RAISE EXCEPTION 'LIBRARY_DOCUMENT_DIGEST_MISMATCH' USING ERRCODE = '23514';
    END IF;
    -- Refuse a second detail for one version here, before any key exists. The version row
    -- is locked above, so no other transaction can add one between this look and the insert.
    PERFORM 1 FROM public.core_librarydocumentversion AS recorded_detail
     WHERE recorded_detail.version_id = NEW.version_id;
    IF FOUND THEN
        RAISE EXCEPTION 'LIBRARY_DOCUMENT_DETAIL_IMMUTABLE' USING ERRCODE = '23514';
    END IF;
    -- Every refusal this rule can foresee is above this line. Only now is the key made.
    NEW.digest_key := uuid_send(gen_random_uuid()) || uuid_send(gen_random_uuid());
    expected_digest := encode(sha256(
        NEW.digest_key ||
        convert_to('library-document-v1', 'UTF8') || separator ||
"""

DIGEST_COMPARED = """    IF NEW.digest IS DISTINCT FROM expected_digest THEN
        RAISE EXCEPTION 'LIBRARY_DOCUMENT_DIGEST_MISMATCH' USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
"""
DIGEST_RECORDED = """    -- A missing part would leave no digest, and the column's own refusal prints the row.
    IF expected_digest IS NULL THEN
        RAISE EXCEPTION 'LIBRARY_DOCUMENT_DIGEST_MISMATCH' USING ERRCODE = '23514';
    END IF;
    NEW.digest := expected_digest;
    RETURN NEW;
"""

# The digest is of the rule as installed by 0152; no later migration changes it.
RULES = (
    ("public.guard_library_document_detail()",
     "aeb0497bf0751503e9042a55f64b8ce73e1162e313c2a29a977a6e2a2a1df0c8", PLAIN_DIGEST, KEYED_DIGEST,
     (DIGEST_COMPARED, DIGEST_RECORDED)),
)


def install(apps, editor):
    """Apply this migration's rule edits, forward only.

    A rule that is not the pinned text stops the migration and nothing is changed.
    """
    edit_rules(editor, RULES, forward=True)


class Migration(migrations.Migration):
    dependencies = [("core", "0175_discussion_text_fingerprint_keys")]
    operations = [
        migrations.AddField(
            model_name="librarydocumentversion",
            name="digest_key",
            field=models.BinaryField(blank=True, editable=False, null=True),
        ),
        migrations.RunPython(install),
    ]

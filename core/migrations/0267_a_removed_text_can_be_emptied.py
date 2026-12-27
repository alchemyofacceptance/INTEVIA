"""A post's words, or a Topic's title, can be emptied by the removal of a person's data, and by nothing else.

Until now no row of a Discussion could be changed at all. From here the database allows exactly one change to
a post's words: they become empty and their fingerprint key is destroyed, in the same transaction that writes
the line saying so (``core_removedtext``). It allows exactly one change to a Topic's row: its title becomes
"Title removed" and its key is destroyed, on the same condition. Every other change, and every deletion, is
refused as before, with the same error.

Only a keyed text can be emptied. A post recorded before migration 0175, a Topic started before 0264, and
CARE's fixed sentences have no key: their words are in the permanent record already, and emptying the row
would change nothing there.

The permanent record is not touched: the act keeps its fingerprint, which now matches nothing.

Forward only. No existing row is read or changed. No REVOKE is added that main's other rules do not have.
The two triggers keep their names, so the count of triggers does not change.
"""
from django.db import migrations

SQL = r"""
ALTER TABLE public.core_removedtext ADD COLUMN execution_xid xid8 NOT NULL DEFAULT pg_current_xact_id();
COMMENT ON COLUMN public.core_removedtext.execution_xid IS
 'The transaction that wrote this line. A text can be emptied only inside it.';

CREATE FUNCTION public.discp_empty_or_refuse() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 IF TG_OP='UPDATE' AND TG_TABLE_NAME='core_discbody' THEN
   IF OLD.fingerprint_key IS NOT NULL AND NEW.fingerprint_key IS NULL AND NEW.markdown=''
      AND NEW.version_uuid=OLD.version_uuid
      AND EXISTS(SELECT FROM public.core_removedtext r WHERE r.kind='POST' AND r.version_uuid=OLD.version_uuid
                 AND r.execution_xid=pg_current_xact_id()) THEN
     RETURN NEW;
   END IF;
 ELSIF TG_OP='UPDATE' AND TG_TABLE_NAME='core_discthread' THEN
   IF OLD.title_key IS NOT NULL AND NEW.title_key IS NULL AND NEW.title='Title removed'
      AND (to_jsonb(NEW)-'title'-'title_key')=(to_jsonb(OLD)-'title'-'title_key')
      AND EXISTS(SELECT FROM public.core_removedtext r WHERE r.kind='TITLE' AND r.thread_uuid=OLD.thread_uuid
                 AND r.execution_xid=pg_current_xact_id()) THEN
     RETURN NEW;
   END IF;
 END IF;
 RAISE EXCEPTION 'S015 immutable or append-only row mutation refused'
   USING ERRCODE = 'integrity_constraint_violation';
END $$;

DROP TRIGGER discp_immutable ON public.core_discbody;
CREATE TRIGGER discp_immutable BEFORE UPDATE OR DELETE ON public.core_discbody
 FOR EACH ROW EXECUTE FUNCTION public.discp_empty_or_refuse();
DROP TRIGGER discp_immutable ON public.core_discthread;
CREATE TRIGGER discp_immutable BEFORE UPDATE OR DELETE ON public.core_discthread
 FOR EACH ROW EXECUTE FUNCTION public.discp_empty_or_refuse();
"""


def install(apps, editor):
    """Run this migration's SQL as it is written, with no parameters."""
    editor.execute(SQL, params=None)


class Migration(migrations.Migration):
    dependencies = [("core", "0266_kept_names_and_removed_texts")]
    operations = [migrations.RunPython(install)]

"""Require a reason on new ordinary Circle applications without rewriting earlier requests."""

from django.db import migrations, models

PREFLIGHT = """
LOCK TABLE public.core_circlejoinrequest IN ACCESS EXCLUSIVE MODE;
DO $check$
BEGIN
    IF (SELECT count(*) FROM pg_catalog.pg_trigger
         WHERE tgrelid = 'public.core_circlejoinrequest'::regclass
           AND tgname IN ('sbg_circlejoinrequest_record_time', 'sbg_circlejoinrequest_validate',
                          'sbg_circlejoinrequest_immutable', 's015_circlejoinrequest_truncate_immutable')
           AND tgenabled IN ('O', 'A')) <> 4 THEN
        RAISE EXCEPTION 'Check the immutable Circle request guards';
    END IF;
END;
$check$;
"""

INSTALL = r"""
CREATE FUNCTION public.u4_join_message_input() RETURNS trigger LANGUAGE plpgsql
SECURITY INVOKER SET search_path = pg_catalog SET row_security = off AS $guard$
BEGIN
    IF NEW.initiated_by = 'CIRCLE_MEMBER' AND EXISTS (
        SELECT FROM public.core_circle c
         WHERE c.id = NEW.circle_id AND c.kind = 'GENERIC'
           AND NOT EXISTS (SELECT FROM public.cmt_mandates m WHERE m.circle_id = c.id)
    ) THEN
        -- Only the exact counted text may be inserted, even through a direct write.
        IF NEW.join_message IS NULL OR char_length(NEW.join_message) NOT BETWEEN 180 AND 9999
           OR NEW.join_message IS DISTINCT FROM btrim(
            replace(NEW.join_message, E'\r\n', E'\n'),
            U&'\0009\000A\000B\000C\000D\001C\001D\001E\001F\0020\0085\00A0\1680' ||
            U&'\2000\2001\2002\2003\2004\2005\2006\2007\2008\2009\200A\2028\2029\202F\205F\3000'
        ) THEN
            RAISE EXCEPTION 'CIRCLE_MESSAGE_SCOPE' USING ERRCODE = '23514';
        END IF;
    ELSIF NEW.join_message IS NOT NULL THEN
        RAISE EXCEPTION 'CIRCLE_MESSAGE_SCOPE' USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END;
$guard$;
CREATE TRIGGER u4_join_message_input BEFORE INSERT ON public.core_circlejoinrequest
FOR EACH ROW EXECUTE FUNCTION public.u4_join_message_input();
"""

REVERSE = """
LOCK TABLE public.core_circlejoinrequest IN ACCESS EXCLUSIVE MODE;
DO $check$
BEGIN
    IF EXISTS (SELECT FROM public.core_circlejoinrequest WHERE join_message IS NOT NULL) THEN
        RAISE EXCEPTION 'Reversal would remove a recorded Circle message';
    END IF;
END;
$check$;
DROP TRIGGER u4_join_message_input ON public.core_circlejoinrequest;
DROP FUNCTION public.u4_join_message_input();
"""


class Migration(migrations.Migration):
    atomic = True
    dependencies = (("core", "0144_circle_short_labels"),)
    operations = (
        migrations.RunSQL(PREFLIGHT, migrations.RunSQL.noop),
        migrations.AddField(
            model_name="circlejoinrequest",
            name="join_message",
            field=models.TextField(null=True, editable=False, serialize=False),
        ),
        migrations.RunSQL(INSTALL, REVERSE),
    )

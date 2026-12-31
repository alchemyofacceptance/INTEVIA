from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [("core", "0375_collective_voice_part_2")]
    operations = [migrations.RunSQL("""
        CREATE TABLE public.core_homenotice (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            recipient_id bigint NOT NULL REFERENCES public.core_identity(id),
            kind text NOT NULL,
            record_id bigint NOT NULL,
            happened_at timestamptz NOT NULL,
            opened_at timestamptz,
            UNIQUE (recipient_id, kind, record_id)
        );
        CREATE INDEX home_unopened ON public.core_homenotice
            (recipient_id, happened_at DESC, id DESC) WHERE opened_at IS NULL;
    """)]

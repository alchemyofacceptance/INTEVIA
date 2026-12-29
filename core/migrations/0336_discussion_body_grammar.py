"""Version-bound Discussion text grammar; absent markers remain literal plain text."""
from django.db import migrations

SQL = """
ALTER TABLE public.core_discpostact
ADD CONSTRAINT discp_body_grammar CHECK (
    NOT (payload ? 'body_grammar') OR (
        operation IN ('START','REPLY','EDIT')
        AND jsonb_typeof(payload->'body_grammar') = 'string'
        AND payload->>'body_grammar' IN ('plain', 'simple Markdown 1')
    )
) NOT VALID;
"""


class Migration(migrations.Migration):
    dependencies = [("core", "0333_apply_welcome")]
    operations = [migrations.RunSQL(SQL)]

"""Number complete Library publications for readers."""

from django.db import migrations


INSTALL = """
CREATE FUNCTION public.lib_document_editions(p_resource bigint)
RETURNS TABLE(version_id bigint, number integer)
LANGUAGE sql STABLE STRICT SET search_path = pg_catalog, public AS $$
    SELECT t.version_id, (row_number() OVER (ORDER BY t.id))::integer
      FROM public.core_libraryresourcetransition t
     WHERE t.resource_id=p_resource AND t.command='publish_library_resource'
       AND public.lib_document_publication_complete(t)
$$;

CREATE FUNCTION public.lib_document_publication_number(p_version bigint) RETURNS integer
LANGUAGE sql STABLE STRICT SET search_path = pg_catalog, public AS $$
    SELECT e.number FROM public.core_libraryresourceversion v
      CROSS JOIN LATERAL public.lib_document_editions(v.resource_id) e
     WHERE v.id=p_version AND e.version_id=v.id
$$;

"""


class Migration(migrations.Migration):
    dependencies = (("core", "0155_library_document_public_sharing"),)
    operations = (migrations.RunSQL(INSTALL),)

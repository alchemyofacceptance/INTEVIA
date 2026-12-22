"""Apply the platform floor without changing the local law cited in Board proofs."""

from django.db import migrations


# Rank the two scopes independently at the same effective and recorded cuts.
# Only local sources belong in the five fields hashed by cq3_birth_proof.
BOARD_MAKEUP = """
CREATE OR REPLACE FUNCTION public.c108_board_makeup(p_lo bigint,p_cut timestamptz,p_known timestamptz)
RETURNS jsonb LANGUAGE sql STABLE STRICT AS $$
 WITH provisions AS MATERIALIZED (
   SELECT law.binding,law.version,law.version_number,law.class_name,law.inherited,
          public.l_law_rank(law.class_name) AS authority_rank,
          public.elect_document(v.content)->'board_makeup' AS provision
   FROM public.core_livingorganism lo
   CROSS JOIN LATERAL public.l_laws_at(lo.organism_id,p_cut,p_known) law
   JOIN public.core_libraryresourceversion v ON v.id=law.version
   WHERE lo.id=p_lo AND (law.inherited OR
         (law.scope='LO:'||lo.organism_id AND law.class_name IN ('ARTICLE','BYLAW','POLICY')))
 ), declarations AS (
   SELECT p.*,field,
          CASE WHEN jsonb_typeof(provision->field)='number'
               THEN (provision->>field)::numeric END AS n,
          dense_rank() OVER (PARTITION BY inherited,field ORDER BY authority_rank) AS priority
   FROM provisions p CROSS JOIN (VALUES ('minimum'),('maximum')) AS fields(field)
   WHERE (NOT inherited OR field='minimum')
     AND provision IS NOT NULL AND (jsonb_typeof(provision)<>'object' OR provision ? field)
 ), bounds AS (
   SELECT inherited,field,min(n) AS n,
          bool_and(n IS NOT NULL AND n=trunc(n) AND n>=1) AND count(DISTINCT n)=1 AS usable,
          jsonb_agg(jsonb_build_object('binding',binding,'version',version,
              'version_number',version_number,'class',class_name) ORDER BY binding) AS sources
   FROM declarations WHERE priority=1 GROUP BY inherited,field
 )
 SELECT jsonb_build_object(
     'minimum',low.n,'maximum',high.n,'minimum_sources',coalesce(low.sources,'[]'),
     'maximum_sources',coalesce(high.sources,'[]'),
     'problem',CASE WHEN low.field IS NULL THEN 'CIRCLE_G4_MAKEUP_MISSING'
          WHEN NOT low.usable OR NOT high.usable OR high.n<low.n OR NOT platform.usable
            THEN 'CIRCLE_G4_MAKEUP_INVALID'
          WHEN low.n<greatest(3,coalesce(platform.n,3)) THEN 'CIRCLE_G4_MAKEUP_BELOW_FLOOR' END)
 FROM (SELECT 1) seed
 LEFT JOIN bounds low ON NOT low.inherited AND low.field='minimum'
 LEFT JOIN bounds high ON NOT high.inherited AND high.field='maximum'
 LEFT JOIN bounds platform ON platform.inherited AND platform.field='minimum'
$$;
"""


class Migration(migrations.Migration):
    dependencies = [("core", "0168_reading_archive")]
    operations = [migrations.RunSQL(BOARD_MAKEUP)]

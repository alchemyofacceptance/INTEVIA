"""Keep Board vacancies pending until the organisation has a Coordinator again."""

from django.db import migrations


# Use the writer with the governed clock from 0100 and the timed selector from 0092.
# Preserve the ending as the source. Neither path may cover the recovery head.
SQL = r"""
CREATE OR REPLACE FUNCTION public.elect_start_vacancy(p_lo bigint,p_ending uuid,p_enterer bigint) RETURNS boolean LANGUAGE plpgsql VOLATILE AS $$
DECLARE writes integer;
BEGIN
 PERFORM 1 FROM public.core_livingorganism WHERE id=p_lo FOR UPDATE;
 INSERT INTO public.core_electvacancy(ending,organism_id,enterer)
 SELECT s.ending,s.organism_id,p_enterer FROM public.elect_vacancy_sources s WHERE s.organism_id=p_lo AND s.ending=p_ending
 AND public.c500_recovery_state(p_lo)='OPEN'
 AND NOT public.elect_already_replaced(s,public.intevia_clock_statement())
 AND greatest(s.effective_at,s.recorded_at)<=public.intevia_clock_statement()
 AND EXISTS(SELECT FROM public.core_identity i JOIN public.auth_user u ON u.id=i.credential_id
   WHERE i.id=p_enterer AND i.access_state='active' AND u.is_active)
 AND EXISTS(SELECT FROM public.core_circle c WHERE c.parent_organism_id=p_lo AND c.kind='GOVERNANCE')
 AND (public.cq_settings_at(p_lo,greatest(s.recorded_at,s.effective_at))->>'enabled')::boolean
 AND NOT EXISTS(SELECT FROM public.core_electvacancy v WHERE v.ending=s.ending)
 ON CONFLICT(ending) DO NOTHING;
 GET DIAGNOSTICS writes=ROW_COUNT; RETURN writes=1;
END $$;

CREATE OR REPLACE FUNCTION public.te_elect_vacancy_due(p_lo bigint,p_known timestamptz)
RETURNS TABLE(source_ref text,occurrence text,due_at timestamptz) LANGUAGE sql STABLE AS $$
 SELECT s.ending::text,'VACANCY'::text,s.effective_at
 FROM public.elect_vacancy_sources s
 WHERE s.organism_id=p_lo AND greatest(s.effective_at,s.recorded_at)<=p_known
 AND public.c500_recovery_state(p_lo)='OPEN'
 AND NOT public.elect_already_replaced(s,p_known)
 AND EXISTS(SELECT FROM public.core_circle c WHERE c.parent_organism_id=p_lo AND c.kind='GOVERNANCE')
 AND (public.cq_settings_at(p_lo,greatest(s.recorded_at,s.effective_at))->>'enabled')::boolean
 AND NOT EXISTS(SELECT FROM public.core_electvacancy v WHERE v.ending=s.ending)
$$;
"""


class Migration(migrations.Migration):
    dependencies = [("core", "0169_board_minimum_floor")]
    operations = [migrations.RunSQL(SQL)]

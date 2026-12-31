"""A setting history and the exact version that a project started under."""
from django.db import migrations

SQL = """
CREATE TABLE public.core_objectiverequirement (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    organism_id bigint NOT NULL REFERENCES public.core_livingorganism,
    required boolean NOT NULL,
    actor_id bigint NOT NULL REFERENCES public.core_identity,
    changed_at timestamptz NOT NULL DEFAULT public.intevia_clock_statement()
);
CREATE INDEX objective_setting_history ON public.core_objectiverequirement(organism_id,id DESC);

CREATE TABLE public.core_projectobjective (
    project_id bigint PRIMARY KEY REFERENCES public.core_serviceproject ON DELETE CASCADE,
    version_uuid uuid NOT NULL REFERENCES public.core_giversion,
    actor_id bigint NOT NULL REFERENCES public.core_identity,
    linked_at timestamptz NOT NULL DEFAULT public.intevia_clock_statement()
);
CREATE INDEX objective_projects ON public.core_projectobjective(version_uuid);

CREATE FUNCTION public.objective_fact() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE stamp timestamptz := public.intevia_clock_statement();
BEGIN
    IF TG_OP='DELETE' AND TG_TABLE_NAME='core_projectobjective' THEN
        IF NOT EXISTS (SELECT FROM public.core_serviceproject WHERE id=OLD.project_id) THEN
            RETURN OLD;
        END IF;
    END IF;
    IF TG_OP <> 'INSERT' THEN
        RAISE EXCEPTION 'Keep the original decision' USING ERRCODE='23514';
    END IF;
    IF TG_TABLE_NAME='core_objectiverequirement' THEN
        IF public.circle_lo_office(NEW.organism_id,NEW.actor_id,stamp,stamp) IS NULL THEN
            RAISE EXCEPTION 'Only the Organisation Coordinator can decide' USING ERRCODE='23514';
        END IF;
        NEW.changed_at := stamp;
    ELSE
        IF NOT EXISTS (
            SELECT FROM public.core_serviceproject p
            JOIN public.core_guidingintention g ON g.organism_id=p.living_organism_id
            JOIN public.core_giversion v ON v.gi_uuid=g.gi_uuid
            WHERE p.id=NEW.project_id AND p.created_by_id=NEW.actor_id AND v.version_uuid=NEW.version_uuid
              AND NOT EXISTS (SELECT FROM public.core_giversion n WHERE n.predecessor=v.version_uuid)
              AND NOT EXISTS (SELECT FROM public.core_giact a WHERE a.gi_uuid=g.gi_uuid AND a.operation='RETIRE')
              AND NOT EXISTS (SELECT FROM public.core_gicitation x JOIN public.core_organismlawbinding b
                  ON b.binding_uuid=x.binding_uuid WHERE x.version_uuid=v.version_uuid
                  AND NOT public.l_visible_window(b,stamp,stamp))
        ) THEN RAISE EXCEPTION 'Choose a current intention' USING ERRCODE='23514'; END IF;
        NEW.linked_at := stamp;
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER keep_requirement BEFORE INSERT OR UPDATE OR DELETE ON public.core_objectiverequirement
FOR EACH ROW EXECUTE FUNCTION public.objective_fact();
CREATE TRIGGER keep_project_objective BEFORE INSERT OR UPDATE OR DELETE ON public.core_projectobjective
FOR EACH ROW EXECUTE FUNCTION public.objective_fact();
"""


class Migration(migrations.Migration):
    dependencies = [('core', '0393_home_office_proofs')]
    operations = [migrations.RunSQL(SQL)]

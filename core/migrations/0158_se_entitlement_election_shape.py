"""Require a complete entitlement election or no election on each settings version."""

from django.db import migrations, models


BLANK = """
-- Python str.strip whitespace, independent of the database locale.
CREATE FUNCTION public.text_is_blank(value_text text) RETURNS boolean
LANGUAGE sql IMMUTABLE PARALLEL SAFE SET search_path = pg_catalog AS $$
    SELECT value_text IS NULL OR btrim(value_text,
       chr(9)||chr(10)||chr(11)||chr(12)||chr(13)||chr(28)||
       chr(29)||chr(30)||chr(31)||chr(32)||chr(133)||chr(160)||
       chr(5760)||chr(8192)||chr(8193)||chr(8194)||chr(8195)||chr(8196)||
       chr(8197)||chr(8198)||chr(8199)||chr(8200)||chr(8201)||chr(8202)||
       chr(8232)||chr(8233)||chr(8239)||chr(8287)||chr(12288))=''
$$;
"""


PARTIAL_COUNT = """
    SELECT count(*)
    FROM public.core_loapplicationsettingsversion
    WHERE pg_catalog.num_nonnulls(
        entitlement_choice, entitlement_election_route, entitlement_policy_version,
        entitlement_policy_text_sha256, entitlement_authority_source, entitlement_authority_version
    ) BETWEEN 1 AND 5
"""


BLANK_AUTHORITY_COUNT = """
    SELECT count(*)
    FROM public.core_loapplicationsettingsversion
    WHERE pg_catalog.num_nonnulls(
        entitlement_choice, entitlement_election_route, entitlement_policy_version,
        entitlement_policy_text_sha256, entitlement_authority_source, entitlement_authority_version
    ) = 6
      AND (public.text_is_blank(entitlement_authority_source) OR public.text_is_blank(entitlement_authority_version))
"""


def check_elections(apps, schema_editor):
    with schema_editor.connection.cursor() as cursor:
        cursor.execute("LOCK TABLE public.core_loapplicationsettingsversion IN ACCESS EXCLUSIVE MODE")
        cursor.execute(PARTIAL_COUNT)
        count = cursor.fetchone()[0]
        cursor.execute(BLANK_AUTHORITY_COUNT)
        blank = cursor.fetchone()[0]
    if count:
        raise RuntimeError(
            f"Partial entitlement elections in {count} settings version(s) (1 to 5 of 6 fields present). "
            "Stopped before replacing se_entitlement_election_shape_ck. Refer for governed review."
        )
    if blank:
        raise RuntimeError(
            f"Entitlement elections in {blank} settings version(s) have an authority source or version made only "
            "of spaces. Stopped before replacing se_entitlement_election_shape_ck. Refer for governed review."
        )


class Migration(migrations.Migration):
    atomic = True
    dependencies = [("core", "0157_library_reading_list_and_study_notes")]

    operations = [
        migrations.RunSQL(BLANK),
        migrations.RunPython(check_elections),
        migrations.RemoveConstraint(
            model_name="loapplicationsettingsversion",
            name="se_entitlement_election_shape_ck",
        ),
        migrations.AddConstraint(
            model_name="loapplicationsettingsversion",
            constraint=models.CheckConstraint(
                condition=(
                    models.Q(
                        entitlement_choice__isnull=True,
                        entitlement_election_route__isnull=True,
                        entitlement_policy_version__isnull=True,
                        entitlement_policy_text_sha256__isnull=True,
                        entitlement_authority_source__isnull=True,
                        entitlement_authority_version__isnull=True,
                    )
                    | models.Q(
                        entitlement_choice__isnull=False,
                        entitlement_election_route__isnull=False,
                        entitlement_policy_version__isnull=False,
                        entitlement_policy_text_sha256__isnull=False,
                        entitlement_authority_source__isnull=False,
                        entitlement_authority_version__isnull=False,
                        entitlement_choice__in=("FREE", "COMPLIMENTARY_BETA"),
                        entitlement_election_route__in=("BIRTHING", "POST_BIRTHING"),
                        entitlement_policy_version__gt=0,
                        entitlement_policy_text_sha256__regex=r"^[0-9a-f]{64}$",
                    )
                    & ~models.Func("entitlement_authority_source", function="public.text_is_blank",
                                   output_field=models.BooleanField())
                    & ~models.Func("entitlement_authority_version", function="public.text_is_blank",
                                   output_field=models.BooleanField())
                ),
                name="se_entitlement_election_shape_ck",
            ),
        ),
    ]

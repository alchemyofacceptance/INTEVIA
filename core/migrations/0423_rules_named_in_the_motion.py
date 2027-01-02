from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("core", "0422_casting_scope")]
    operations = [
        migrations.CreateModel(
            name="RuleCheckItem",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("thread_uuid", models.UUIDField(db_index=True)),
                ("body", models.CharField(max_length=8)),
                ("line", models.CharField(max_length=16)),
                ("as_named", models.JSONField()),
                ("at", models.DateTimeField()),
                ("check_row", models.ForeignKey(blank=True, null=True, on_delete=models.PROTECT,
                                               related_name="+", to="core.votingrulecheck")),
                ("living_organism", models.ForeignKey(on_delete=models.PROTECT, related_name="+",
                                                     to="core.livingorganism")),
            ],
            options={
                "ordering": ("pk",), "default_permissions": (),
                "constraints": [models.UniqueConstraint(fields=("thread_uuid", "body", "line"),
                                                        name="one_motion_rule_per_line")],
            },
        ),
        migrations.RunSQL("""
            CREATE TRIGGER rules_as_named_keep BEFORE UPDATE OR DELETE ON public.core_rulecheckitem
              FOR EACH ROW EXECUTE FUNCTION public.s015_refuse_row_mutation();
            CREATE TRIGGER s015_rules_as_named_no_truncate BEFORE TRUNCATE ON public.core_rulecheckitem
              FOR EACH STATEMENT EXECUTE FUNCTION public.s015_refuse_row_mutation();
        """),
    ]

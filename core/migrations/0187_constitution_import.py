"""The constitution import: the original file, INTEVIA's copy of its clauses, and the facts found. Four new empty tables."""

import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0186_constitution_templates"),
    ]

    operations = [
        migrations.CreateModel(
            name="ConstitutionClause",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True,
                        primary_key=True,
                        serialize=False,
                        verbose_name="ID",
                    ),
                ),
                ("position", models.PositiveIntegerField()),
                ("number", models.CharField(max_length=40)),
                (
                    "heading",
                    models.CharField(
                        blank=True, db_default="", default="", max_length=300
                    ),
                ),
                ("page", models.PositiveIntegerField(null=True)),
                (
                    "kind",
                    models.CharField(
                        blank=True, db_default="", default="", max_length=40
                    ),
                ),
                ("words_read", models.TextField(blank=True, db_default="", default="")),
                ("words", models.TextField(blank=True, db_default="", default="")),
                ("unsure", models.JSONField(default=list)),
                ("checked", models.BooleanField(db_default=False, default=False)),
                (
                    "added_by_person",
                    models.BooleanField(db_default=False, default=False),
                ),
                (
                    "left_out_note",
                    models.TextField(blank=True, db_default="", default=""),
                ),
            ],
            options={
                "ordering": ("position",),
                "default_permissions": (),
            },
        ),
        migrations.CreateModel(
            name="ConstitutionFile",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True,
                        primary_key=True,
                        serialize=False,
                        verbose_name="ID",
                    ),
                ),
                ("sha256", models.CharField(max_length=64)),
                ("name", models.CharField(max_length=200)),
                ("kind", models.CharField(max_length=4)),
                ("size", models.PositiveIntegerField()),
                ("content", models.BinaryField()),
                ("added_at", models.DateTimeField()),
                (
                    "added_by",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="core.identity",
                    ),
                ),
                (
                    "living_organism",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="core.livingorganism",
                    ),
                ),
            ],
            options={
                "default_permissions": (),
            },
        ),
        migrations.CreateModel(
            name="ConstitutionImport",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True,
                        primary_key=True,
                        serialize=False,
                        verbose_name="ID",
                    ),
                ),
                ("jurisdiction", models.CharField(max_length=40)),
                (
                    "title",
                    models.CharField(
                        blank=True, db_default="", default="", max_length=200
                    ),
                ),
                ("pages", models.PositiveIntegerField(null=True)),
                (
                    "before_the_first_clause",
                    models.TextField(blank=True, db_default="", default=""),
                ),
                ("could_not", models.JSONField(default=list)),
                ("read_at", models.DateTimeField()),
                ("approved_at", models.DateTimeField(null=True)),
                ("statement", models.TextField(blank=True, db_default="", default="")),
                ("set_aside_at", models.DateTimeField(null=True)),
                (
                    "approved_by",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="core.identity",
                    ),
                ),
                (
                    "file",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="core.constitutionfile",
                    ),
                ),
                (
                    "living_organism",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="core.livingorganism",
                    ),
                ),
                (
                    "template",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="core.constitutiontemplate",
                    ),
                ),
            ],
            options={
                "default_permissions": (),
            },
        ),
        migrations.CreateModel(
            name="ConstitutionFact",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True,
                        primary_key=True,
                        serialize=False,
                        verbose_name="ID",
                    ),
                ),
                ("key", models.CharField(max_length=40)),
                ("label", models.CharField(max_length=80)),
                ("found", models.TextField()),
                ("quote", models.TextField(blank=True, db_default="", default="")),
                ("confirmed", models.BooleanField(null=True)),
                ("entered", models.TextField(blank=True, db_default="", default="")),
                (
                    "clause",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="facts",
                        to="core.constitutionclause",
                    ),
                ),
                (
                    "reading",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="facts",
                        to="core.constitutionimport",
                    ),
                ),
            ],
            options={
                "ordering": ("id",),
                "default_permissions": (),
            },
        ),
        migrations.AddField(
            model_name="constitutionclause",
            name="reading",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.PROTECT,
                related_name="clauses",
                to="core.constitutionimport",
            ),
        ),
        migrations.AddConstraint(
            model_name="constitutionfile",
            constraint=models.UniqueConstraint(
                fields=("living_organism", "sha256"), name="constitution_file_once"
            ),
        ),
        migrations.AddConstraint(
            model_name="constitutionfile",
            constraint=models.CheckConstraint(
                condition=models.Q(("kind__in", ("pdf", "docx"))),
                name="constitution_file_kind",
            ),
        ),
        migrations.AddConstraint(
            model_name="constitutionfile",
            constraint=models.CheckConstraint(
                condition=models.Q(("size__gte", 1), ("size__lte", 10485760)),
                name="constitution_file_size",
            ),
        ),
        migrations.AddConstraint(
            model_name="constitutionimport",
            constraint=models.UniqueConstraint(
                condition=models.Q(
                    ("approved_at__isnull", True), ("set_aside_at__isnull", True)
                ),
                fields=("living_organism",),
                name="constitution_import_one_open",
            ),
        ),
        migrations.AddConstraint(
            model_name="constitutionimport",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("approved_at__isnull", True),
                    ("approved_by__isnull", False),
                    _connector="OR",
                ),
                name="constitution_import_approved_by_someone",
            ),
        ),
        migrations.AddConstraint(
            model_name="constitutionclause",
            constraint=models.UniqueConstraint(
                fields=("reading", "position"), name="constitution_clause_position_once"
            ),
        ),
    ]

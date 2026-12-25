"""One small table: what INTEVIA knows of a jurisdiction's usual constitution, by version and date of effect.

Seeds England and Wales, version 1, from the headings of the Charity Commission's two model
constitutions for a charitable incorporated organisation. Headings to match, and no clause text.
"""

from datetime import date

from django.db import migrations, models

ENGLAND_AND_WALES = {
    "words": {"trustee": ["charity trustees", "trustees"], "bylaw": ["rules"],
              "annual_meeting": ["annual general meeting", "AGM"]},
    "clauses": [
        {"key": "name", "headings": ["Name", "The name of the Charitable Incorporated Organisation"], "tells": ["charity_name"]},
        {"key": "principal_office", "headings": ["National location of principal office", "The principal office of the CIO"], "tells": []},
        {"key": "objects", "headings": ["Objects", "Object", "Object s"], "tells": []},
        {"key": "powers", "headings": ["Powers"], "tells": []},
        {"key": "income", "headings": ["Application of income and property"], "tells": []},
        {"key": "benefits", "headings": ["Benefits and payments to charity trustees and connected persons"], "tells": []},
        {"key": "conflicts", "headings": ["Conflicts of interest and conflicts of loyalty"], "tells": []},
        {"key": "liability", "headings": ["Liability of members to contribute to the assets of the CIO if it is wound up"], "tells": []},
        {"key": "membership", "headings": ["Membership of the CIO"], "tells": []},
        {"key": "members_decisions", "headings": ["Members' decisions", "Decisions which must be made by the members of the CIO"], "tells": ["majority"]},
        {"key": "general_meetings", "headings": ["General meetings of members"], "tells": ["meeting_notice", "quorum", "majority"]},
        {"key": "trustees", "headings": ["Charity trustees"], "tells": ["board_min", "board_max"]},
        {"key": "appointment", "headings": ["Appointment of charity trustees"],
         "tells": ["chosen_by_members", "chosen_by_trustees", "term", "rotation"]},
        {"key": "information", "headings": ["Information for new charity trustees"], "tells": []},
        {"key": "retirement", "headings": ["Retirement and removal of charity trustees"],
         "tells": ["term", "rotation", "resignation_notice"]},
        {"key": "reappointment", "headings": ["Reappointment of charity trustees", "Re-appointment of charity trustees"], "tells": ["term"]},
        {"key": "trustees_decisions", "headings": ["Taking of decisions by charity trustees"], "tells": ["majority"]},
        {"key": "delegation", "headings": ["Delegation by charity trustees"], "tells": []},
        {"key": "trustees_meetings", "headings": ["Meetings and proceedings of charity trustees", "Meetings of charity trustees"],
         "tells": ["quorum", "officers"]},
        {"key": "saving", "headings": ["Saving provisions"], "tells": []},
        {"key": "execution", "headings": ["Execution of documents"], "tells": []},
        {"key": "electronic", "headings": ["Use of electronic communications", "Use of electronic communication"], "tells": []},
        {"key": "registers", "headings": ["Keeping of Registers"], "tells": []},
        {"key": "minutes", "headings": ["Minutes"], "tells": []},
        {"key": "accounts", "headings": ["Accounting records, accounts, annual reports and returns, register maintenance"], "tells": []},
        {"key": "rules", "headings": ["Rules"], "tells": []},
        {"key": "disputes", "headings": ["Disputes"], "tells": []},
        {"key": "amendment", "headings": ["Amendment of constitution"], "tells": ["amendment", "majority"]},
        {"key": "winding_up", "headings": ["Voluntary winding up or dissolution"], "tells": []},
        {"key": "interpretation", "headings": ["Interpretation"], "tells": []},
    ],
}


def seed(apps, schema_editor):
    Template = apps.get_model("core", "ConstitutionTemplate")
    Template.objects.using(schema_editor.connection.alias).get_or_create(
        jurisdiction="ENGLAND_AND_WALES", version=1, defaults=dict(
            label="England and Wales", in_effect_from=date(2026, 12, 23), offered=True, content=ENGLAND_AND_WALES,
            note="From the headings of the Charity Commission's association and foundation model constitutions."))


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0184_election_term_notice_and_citation'),
    ]

    operations = [
        migrations.CreateModel(
            name='ConstitutionTemplate',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('jurisdiction', models.CharField(max_length=40)),
                ('label', models.CharField(max_length=80)),
                ('version', models.PositiveIntegerField()),
                ('in_effect_from', models.DateField()),
                ('in_effect_until', models.DateField(blank=True, null=True)),
                ('offered', models.BooleanField(db_default=False, default=False)),
                ('content', models.JSONField()),
                ('note', models.TextField(blank=True, db_default='', default='')),
            ],
            options={
                'ordering': ('label', '-version'),
                'constraints': [
                    models.UniqueConstraint(fields=('jurisdiction', 'version'), name='constitution_template_version_once'),
                    models.CheckConstraint(condition=models.Q(('version__gte', 1)), name='constitution_template_version_from_one'),
                    models.CheckConstraint(
                        condition=models.Q(('in_effect_until__isnull', True), ('in_effect_until__gte', models.F('in_effect_from')), _connector='OR'),
                        name='constitution_template_dates_in_order'),
                ],
            },
        ),
        migrations.RunPython(seed),
    ]

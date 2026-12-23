"""Keep Germinate's answers about the governing document until Birth. One new empty table."""

import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0171_second_step'),
    ]

    operations = [
        migrations.CreateModel(
            name='FoundingAnswers',
            fields=[
                ('living_organism', models.OneToOneField(on_delete=django.db.models.deletion.PROTECT, primary_key=True, related_name='+', serialize=False, to='core.livingorganism')),
                ('document_title', models.CharField(max_length=200)),
                ('document_date', models.DateField()),
                ('smallest_board', models.PositiveSmallIntegerField(null=True)),
                ('board_seats', models.PositiveSmallIntegerField(null=True)),
            ],
            options={
                'default_permissions': (),
                'constraints': [models.CheckConstraint(condition=models.Q(('document_title', ''), _negated=True), name='founding_answers_title_given'), models.CheckConstraint(condition=models.Q(models.Q(('board_seats__isnull', True), ('smallest_board__isnull', True)), models.Q(('board_seats__gte', models.F('smallest_board')), ('board_seats__isnull', False), ('smallest_board__gte', 1), ('smallest_board__isnull', False)), _connector='OR'), name='founding_answers_board_numbers')],
            },
        ),
    ]

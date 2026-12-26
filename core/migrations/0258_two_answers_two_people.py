"""Whose rule a clause is, and how its share is rounded: each answer keeps its own person and moment (direction 325, finding 44).

One pair, chosen_by and chosen_at, stood for both answers, so a later answer took the name and the date of the
earlier. Each answer now has its own pair, and a check that an answer is never without its person and moment. Plain data on
core_votingrulechoice, as 0206 and 0220 made it: no guard, no function and no trigger. Forward only (practice item 340).

It touches every row of that one table, one for each answered clause. Where a row holds both answers, only the later person
and moment were kept, and which answer they belong to cannot be known. The pair stays, as what the row held, and both answers
are marked as unnamed: the page credits neither to a person until it is answered again (direction 333, finding 56).
"""
import django.db.models.deletion
from django.db import migrations, models

PAIRS = """
UPDATE public.core_votingrulechoice SET
 whose_unnamed=(whose<>'' AND rounding<>''), rounding_unnamed=(whose<>'' AND rounding<>''),
 whose_by_id=CASE WHEN whose<>'' THEN chosen_by_id END, whose_at=CASE WHEN whose<>'' THEN chosen_at END,
 rounding_by_id=CASE WHEN rounding<>'' THEN chosen_by_id END, rounding_at=CASE WHEN rounding<>'' THEN chosen_at END;
"""


def person():
    """The column for who gave an answer. It may be empty, and it keeps that person from being deleted."""
    return models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name="+", to="core.identity")


def unnamed():
    """The column that marks an old answer whose person is not known. False unless this migration sets it."""
    return models.BooleanField(default=False, db_default=False)


def said(answer):
    """The check for one answer, "whose" or "rounding": it has a person and a moment exactly when it has been given."""
    empty = models.Q((answer, ""), (f"{answer}_at__isnull", True), (f"{answer}_by__isnull", True))
    whole = models.Q(models.Q((answer, ""), _negated=True), (f"{answer}_at__isnull", False), (f"{answer}_by__isnull", False))
    return migrations.AddConstraint(model_name="votingrulechoice", constraint=models.CheckConstraint(
        condition=empty | whole, name=f"voting_rule_choice_{answer}_said"))


class Migration(migrations.Migration):
    """Gives each of the two answers on a clause its own person and moment, in place of one pair for both. An old row
    with both answers keeps that pair on each, and both are marked as unnamed. Forward only."""
    dependencies = [("core", "0257_one_boards_coordinator_and_one_election")]
    operations = [
        migrations.AddField(model_name="votingrulechoice", name="whose_by", field=person()),
        migrations.AddField(model_name="votingrulechoice", name="whose_at", field=models.DateTimeField(blank=True, null=True)),
        migrations.AddField(model_name="votingrulechoice", name="rounding_by", field=person()),
        migrations.AddField(model_name="votingrulechoice", name="rounding_at", field=models.DateTimeField(blank=True, null=True)),
        migrations.AddField(model_name="votingrulechoice", name="whose_unnamed", field=unnamed()),
        migrations.AddField(model_name="votingrulechoice", name="rounding_unnamed", field=unnamed()),
        migrations.RunSQL(PAIRS),
        migrations.RemoveField(model_name="votingrulechoice", name="chosen_by"),
        migrations.RemoveField(model_name="votingrulechoice", name="chosen_at"),
        said("whose"), said("rounding"),
    ]

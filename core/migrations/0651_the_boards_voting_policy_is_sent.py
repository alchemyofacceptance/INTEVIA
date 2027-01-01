from django.db import migrations, models

from core.migrations._c500_rule_edits import edit_rules

# The Board's voting Policy is sent to the Board (direction 830). A draft keeps the rules that stood beside each step when it
# was saved, so that a rule that has changed since stops the send. The number that a vote names is the law's own version
# number, the one on the law's page: a text that the Board never adopted takes no number there.
RULES = ((
    "public.board_voting_policy_at(bigint,timestamptz)",
    "d0a086c951e6d40ddbc7dc2beadbcdfce55bdaac023c98e7ecf6d7dea1c9d7b9",
    "SELECT b AS binding, kept.text_uuid, kept.version, kept.policy_values",
    "SELECT b AS binding, kept.text_uuid, words.version_number AS version, kept.policy_values"),)


def install(apps, editor):
    edit_rules(editor, RULES, forward=True)


class Migration(migrations.Migration):
    dependencies = [("core", "0650_the_boards_voting_policy_counts")]
    operations = [
        migrations.AddField("votingpolicydraft", "began_with", models.JSONField(default=dict)),
        migrations.RunPython(install),
    ]

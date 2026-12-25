"""One vote, one change (direction 140, box 2).

A Board's carried vote about a seat gives one offer or one renewal, ever. The database holds it, so two
presses at once, or a decline followed by a second offer, cannot use one result twice.

Forward only (practice item 340). If a database already holds two offers or two terms on one vote, this
migration stops and changes nothing: those rows are a person's to look at, not this migration's to remove.
"""

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("core", "0196_service_projects")]
    operations = [
        migrations.AddConstraint(
            model_name="boardseatoffer",
            constraint=models.UniqueConstraint(condition=models.Q(("board_result_uuid__isnull", False)),
                                               fields=("board_result_uuid",), name="board_seat_offer_one_per_vote")),
        migrations.AddConstraint(
            model_name="boardseatterm",
            constraint=models.UniqueConstraint(condition=models.Q(("board_result_uuid__isnull", False)),
                                               fields=("board_result_uuid",), name="board_seat_term_one_per_vote")),
    ]

"""Every Circle's discussion opens with the Circle, and only the Circle's members read and post in it."""
from io import StringIO
from unittest.mock import patch
from uuid import uuid4, uuid5

from django.core.management import call_command
from django.test import TransactionTestCase

from core import models
from src.intevia.services import circle_commands
from src.intevia.services import discussion as disc
from src.intevia.services import discussion_posts as posts
from tests import discussion_support
from tests import test_law_acts as fixtures
from tests.test_special_circle_opening import opening


def boards(circle):
    return disc._rows("""SELECT b.creation_act, a.operation, a.actor_id FROM public.core_discboard b
        JOIN public.core_discact a ON a.act_uuid=b.creation_act WHERE b.circle_id=%s""", [circle.pk])


def acts(circle):
    return disc._rows("""SELECT count(*) AS n FROM public.core_discact a
        JOIN public.core_discboard b USING(board_uuid) WHERE b.circle_id=%s""", [circle.pk])[0]["n"]


def scope(lo, person, circle):
    return {"credential": person.credential, "organism_uuid": lo.organism_id, "circle_uuid": circle.circle_uuid}


def run_step():
    out = StringIO()
    call_command("open_board_discussions", stdout=out)
    return out.getvalue()


class CircleDiscussionOpeningTests(TransactionTestCase):
    def test_an_ordinary_circle_opens_its_discussion_and_only_its_members_use_it(self):
        """A Circle member starts a Topic and replies; a member of the organisation outside the Circle can do neither."""
        lo, owner = fixtures.ordinary_birth()
        # The owner births the Circle, a second member joins and takes its office, and the owner leaves it.
        circle, member = discussion_support.independent_circle(lo, owner)
        activation = models.CircleStateEvent.objects.get(circle=circle, action="ACTIVATE", resulting_state="ACTIVE")
        row, = boards(circle)
        self.assertEqual((row["creation_act"], row["operation"], row["actor_id"]),
                         (uuid5(activation.event_uuid, "board"), "PROVISION", owner.pk),
                         "The birth must open the discussion as its own act, by the person who gave birth.")
        args = scope(lo, member, circle)
        category = next(c for c in disc.board_categories(**args)["categories"] if c["functional_code"] == "DISCUSSION")
        args["category_uuid"] = category["category_uuid"]
        topic = posts.start_topic(**args, thread_uuid=uuid4(), post_uuid=uuid4(), request_uuid=uuid4(),
                                  title="A topic", markdown="First body")
        posts.reply(**args, thread_uuid=topic["thread"], post_uuid=uuid4(), request_uuid=uuid4(), markdown="Reply")
        outsider = fixtures.add_member(lo)
        for person in (outsider, owner):
            with self.assertRaises(disc.DiscussionUnavailable, msg="Only the Circle's members read its discussion."):
                disc.board_categories(**scope(lo, person, circle))
            with self.assertRaises((disc.DiscussionRefused, disc.DiscussionUnavailable),
                                   msg="Only the Circle's members post in its discussion."):
                posts.start_topic(**(args | {"credential": person.credential}), thread_uuid=uuid4(),
                                  post_uuid=uuid4(), request_uuid=uuid4(), title="Outside", markdown="No")
        # Asking again opens nothing twice, by the service or by the one-off command.
        disc.ensure_board(**scope(lo, member, circle), request_uuid=uuid4())
        report = run_step()
        self.assertEqual((boards(circle), acts(circle)), ([row], 1))
        self.assertIn("Active Circles without a discussion: 0. Opened: 0. Skipped: 0.", report)

    def test_a_special_circle_opens_its_discussion_with_its_opening(self):
        """Opening a special Circle opens its discussion in the same act, by the person who opened it."""
        lo, owner = fixtures.ordinary_birth()
        circle = circle_commands.form(**opening(lo, owner))
        row, = boards(circle)
        self.assertEqual((row["operation"], row["actor_id"]), ("PROVISION", owner.pk))
        disc.board_categories(**scope(lo, owner, circle))

    def test_a_refused_opening_rolls_the_birth_back(self):
        """If the discussion cannot open, the Circle is not born, and the refusal says what to do."""
        lo, owner = fixtures.ordinary_birth()
        before = models.Circle.objects.count()
        with patch.object(disc, "ensure_board", side_effect=disc.DiscussionRefused()):
            with self.assertRaises(circle_commands.CircleAccessRefused) as refused:
                circle_commands.form(credential=owner.credential, organism_uuid=lo.organism_id, circle_uuid=uuid4(),
                                     kind="GENERIC", purpose="Refused opening witness", request_uuid=uuid4())
        self.assertEqual(str(refused.exception), circle_commands._CIRCLE_DISCUSSION_REFUSAL)
        self.assertEqual(models.Circle.objects.count(), before)

    def test_the_step_opens_an_existing_circle_once_and_says_first_what_it_will_do(self):
        """A Circle born before this rule gets its discussion from the one-off step; a second run opens nothing."""
        lo, owner = fixtures.ordinary_birth()
        with patch.object(circle_commands, "_open_circle_discussion"):
            circle, member = discussion_support.independent_circle(lo, owner)
        self.assertEqual(boards(circle), [], "The fixture must be an active Circle with no discussion.")
        activation = models.CircleStateEvent.objects.get(circle=circle, action="ACTIVATE", resulting_state="ACTIVE")
        report = run_step()
        would = f"WOULD OPEN organisation {lo.organism_id} Circle {circle.circle_uuid}."
        done = f"OPENED organisation {lo.organism_id} Circle {circle.circle_uuid}."
        self.assertIn(would, report)
        self.assertIn(done, report)
        self.assertLess(report.index(would), report.index(done), "It must say what it would do before it does it.")
        self.assertIn("Active Circles without a discussion: 1. Opened: 1. Skipped: 0.", report)
        # The owner who activated it has left the Circle, so the step asked the member who holds a place.
        row, = boards(circle)
        self.assertEqual((row["creation_act"], row["actor_id"]), (uuid5(activation.event_uuid, "board"), member.pk))
        self.assertIn("Active Circles without a discussion: 0. Opened: 0. Skipped: 0.", run_step())
        self.assertEqual((boards(circle), acts(circle)), ([row], 1))

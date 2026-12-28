"""Any trustee marks prepared an election rule that a Coordinator without a seat asked for, and the trustees' right lasts only
while the question asks what INTEVIA wrote (direction 347, findings 69 and 70; ruling ABH1)."""
from uuid import UUID, uuid4

from django.test import TransactionTestCase, override_settings
from django.urls import reverse

from core import board_confirmation, board_offices, board_seats, models
from src.intevia.services import cq, cq_reads, discussion, discussion_posts as posts, first_laws
from src.intevia.services.clock import database_now
from tests import cq_settings_support as ballots
from tests.test_a_vote_fills_the_seat_it_was_asked_about import entered
from tests.test_any_trustee_marks_it_prepared import BUTTON, by, form, prepared
from tests.test_the_board_votes_on_what_it_reads import ELECTION
from tests.test_the_clerk_opens_the_board import Clerk, seat, text
from tests.test_the_coordinator_asks_the_board import category, opened, place
from tests.test_uc1_office_page import signed_in

ANY = "Any trustee can mark it prepared."
# The Board has no Chair here, and the Coordinator has a seat, so the Coordinator does the Chair's part (0259).
ORDINARY = "Its author or {0} can mark it prepared"
INSTEAD = "Until the Board has a Chair, {0} does the Chair's part."
EDIT = "can still edit the wording"
CHANGE = "The wording can still change until voting opens."


def about(clerk, thread):
    clerk.thread = UUID(str(thread))
    clerk.topic = reverse("discussion_topic", args=[clerk.org, clerk.board.circle_uuid, clerk.thread])
    return clerk


def stated(clerk, **answers):
    """An election rule for the Chair, checked and sent by the page. Returns the clerk, at its Topic."""
    page = reverse("election_rule", args=[clerk.org])
    answers = {"office": "CHAIR", "clause": "12.3", "win": "MAJORITY", "base": "VOTES_CAST", "abstention": "yes", "quorum": "MAJORITY",
               "term_unit": "years", "second": "no", "nomination_days": "7", "vacancy": "BY_ELECTION", "key": str(uuid4())} | answers
    shown = clerk.client.post(page, answers | {"do": "check"})
    clerk.client.post(page, answers | {"do": "vote", "shown": shown.context["shown"]})
    row, = first_laws.proposed(clerk.org)
    return about(clerk, row["vote"]["thread"])


def chair(lo, person):
    board_offices.add_office(person.credential, lo.organism_id, uuid4(), "CHAIR", "12.3", "1")


@override_settings(ALLOWED_HOSTS=["testserver"])
class WhoMarksAnElectionRulePreparedTests(TransactionTestCase):
    def confirmation(self, **more):
        """The Board is asked to confirm a document by a Coordinator who has no seat, and who takes one afterwards."""
        clerk = opened(first=lambda lo, person: entered(self, lo, person), **more)
        about(clerk, board_confirmation.open_vote(clerk.person.credential, clerk.org, (clerk.board.circle_uuid, category(clerk))))
        self.assertIn(ANY, text(signed_in(clerk.trustees[0]).get(clerk.topic)))
        mine = place(clerk, clerk.person)
        clerk.client.post(reverse("board_seat_offer_make", args=[clerk.org]),
                          {"member": mine, "no_term": "yes", "members_chose_on": database_now().date().isoformat()})
        offer = models.BoardSeatOffer.objects.get(membership_id=mine)
        clerk.client.post(reverse("board_seat_offer", args=[clerk.org, offer.offer_uuid]), {"answer": "accept"})
        clerk.client.post(reverse("board_seat_confirm", args=[clerk.org, offer.offer_uuid]))
        self.assertIn(place(clerk, clerk.person), [member for _, member in board_seats._board(clerk.lo)["held"]])
        return clerk

    def reworded(self, clerk, words="Please defer this until the next meeting."):
        first, = discussion._rows("SELECT post_uuid AS post,version_uuid AS version FROM public.discp_posts WHERE thread_uuid=%s AND post_number=1",
                                  [clerk.thread])
        posts.edit_post(**by(clerk, clerk.person), category_uuid=category(clerk), post_uuid=first["post"], predecessor=first["version"],
                        request_uuid=uuid4(), markdown=words)

    def test_every_trustee_gets_the_button_for_an_election_rule(self):
        """Finding 69. The page that promises it to any trustee shows it to each of the three. One presses, and the rule comes into force."""
        clerk = stated(opened(first=chair))
        for person in clerk.trustees:
            shown = text(signed_in(person).get(clerk.topic))
            self.assertIn(ANY, shown)
            self.assertIn(BUTTON, shown)
            self.assertNotIn(CHANGE, shown)
        self.assertNotIn(BUTTON, text(clerk.client.get(clerk.topic)), "The Coordinator has no seat.")
        me = clerk.trustees[1]
        client = signed_in(me)
        action, fields, prompt = form(client, clerk)
        self.assertNotIn(EDIT, prompt)
        self.assertEqual(client.post(action, fields).status_code, 303)
        self.assertEqual([(one["actor_id"], one["source"]["route"]) for one in prepared(clerk)], [(me.pk, "BOARD_TRUSTEE")])
        theirs = by(clerk, me)
        version = cq.phase(**theirs)["version"]
        for person in clerk.trustees:
            cq.confirm_clarity(**by(clerk, person), request_uuid=uuid4(), version_uuid=version)
        self.assertEqual(ballots.settle(theirs, cq_reads.vote_status(**theirs)["ballot"], clerk.trustees)["disposition"], "APPLIED")

    def test_a_coordinator_with_a_seat_gets_the_button_for_their_own_rule(self):
        """Finding 69, beside it. The author was promised it and had none. Another trustee is told who can, and has none, as for every vote."""
        clerk = Clerk(first=chair)
        seat(clerk.lo, clerk.client, clerk.person)
        clerk.press()
        clerk.org = clerk.lo.organism_id
        stated(clerk)
        self.assertIn(BUTTON, text(clerk.client.get(clerk.topic)))
        other = text(signed_in(clerk.trustees[0]).get(clerk.topic))
        self.assertIn(ORDINARY.format(clerk.person.display_name), other)
        self.assertIn(INSTEAD.format(clerk.person.display_name), other)
        self.assertNotIn(BUTTON, other)
        action, fields, prompt = form(clerk.client, clerk)
        self.assertNotIn(EDIT, prompt, "The words of a law's vote are INTEVIA's, and nobody edits them.")
        self.assertEqual(clerk.client.post(action, fields).status_code, 303)
        self.assertEqual(prepared(clerk)[0]["source"]["route"], "PREPARED")

    def test_another_law_still_has_no_button(self):
        """Finding 69. Only a rule for elections is let through. A Bylaw that is none keeps its page, for its author too."""
        clerk = Clerk()
        seat(clerk.lo, clerk.client, clerk.person)
        clerk.press()
        clerk.org = clerk.lo.organism_id
        about(clerk, first_laws.send(**clerk.scope(), category_uuid=category(clerk), key=uuid4(), **(
            ELECTION | {"content": '{"title": "Our Bylaw", "clause": "1"}', "heading": "Adopt: Our Bylaw"})))
        self.assertNotIn(BUTTON, text(clerk.client.get(clerk.topic)))

    def test_a_trustee_prepares_no_question_whose_words_were_changed(self):
        """Finding 70. The Coordinator takes a seat and rewrites the confirmation. The other trustees lose the button and the right, and
        the page says what it says of every vote. Who asked stays on the record. The author can prepare it."""
        clerk = self.confirmation()
        other = clerk.trustees[0]
        client = signed_in(other)
        action, fields, _ = form(client, clerk)
        self.reworded(clerk)
        shown = text(client.get(clerk.topic))
        self.assertNotIn(BUTTON, shown)
        self.assertNotIn("Any trustee can", shown)
        self.assertIn(ORDINARY.format(clerk.person.display_name), shown)
        self.assertIn(INSTEAD.format(clerk.person.display_name), shown)
        self.assertIn(CHANGE, shown)
        self.assertIn("They had no seat on the Board when they asked.", shown)
        self.assertNotEqual(client.post(action, fields).status_code, 303, "The page that was open before the change.")
        with self.assertRaises(cq.CQRefused) as said:
            cq.mark_prepared(**by(clerk, other), request_uuid=uuid4())
        self.assertEqual((said.exception.code, prepared(clerk)), ("CQ_PREPARE_SUGGESTION", []))
        self.assertIn(BUTTON, text(clerk.client.get(clerk.topic)))
        cq.mark_prepared(**by(clerk, clerk.person), request_uuid=uuid4())
        self.assertEqual(prepared(clerk)[0]["source"]["route"], "PREPARED")

    def test_a_seat_alone_changes_nothing(self):
        """Finding 70. The Coordinator has a seat now and has left the words alone, so any trustee may still prepare it."""
        clerk = self.confirmation()
        shown = text(signed_in(clerk.trustees[2]).get(clerk.topic))
        self.assertIn(ANY, shown)
        self.assertIn(BUTTON, shown)
        cq.mark_prepared(**by(clerk, clerk.trustees[2]), request_uuid=uuid4())
        self.assertEqual(prepared(clerk)[0]["source"]["route"], "BOARD_TRUSTEE")

"""A law comes into force only by a vote whose words say so (direction 209)."""
from uuid import UUID, uuid4

from django.test import TransactionTestCase, override_settings
from django.urls import reverse
from django.utils.html import strip_tags

from core import vote_words
from src.intevia.services import cq, discussion, discussion_posts, first_laws
from tests import cq_settings_support as motions
from tests import test_first_law as fixtures
from tests.test_uc1_office_page import signed_in

POSTPONE = "Let us postpone the election rule until the spring."


@override_settings(ALLOWED_HOSTS=["testserver"])
class LawVoteWordsTests(TransactionTestCase):
    open_board = fixtures.FirstLawTests.open_board

    def test_a_vote_to_postpone_never_puts_the_bylaw_in_force(self):
        """The Coordinator puts an election rule to the Board, then edits its Topic to postpone it. The edit is
        refused and says why, the page offers no edit, and what the trustees vote on is the rule itself."""
        lo, scope, people, officer, board, category = self.open_board()
        key = uuid4()
        thread = first_laws.send(**scope, circle_uuid=board["circle_uuid"], category_uuid=category, key=key, law_class="BYLAW",
                                 content='{"title": "Election of the Chair"}', heading="Adopt: Election of the Chair",
                                 markdown="The Board elects the Chair.")
        journey = board | {"thread_uuid": thread}
        opening = cq.phase(**journey)["version"]
        post, = discussion._rows("SELECT post_uuid FROM public.core_discpost WHERE thread_uuid=%s AND post_number=1", [thread])
        place = [lo.organism_id, board["circle_uuid"], thread]
        self.assertNotContains(signed_in(people[0]).get(reverse("discussion_topic", args=place)), "Edit wording")
        refused = ""
        try:
            discussion_posts.edit_post(**journey, category_uuid=category, post_uuid=post["post_uuid"], predecessor=opening,
                                       request_uuid=uuid4(), markdown=POSTPONE)
        except discussion.DiscussionRefused as answer:
            refused = answer.code
        ballot = motions.open_motion(journey | {"credential": officer.credential}, cq.phase(**journey)["version"], people)
        self.qualification(journey, ballot, people)
        words, = discussion._rows("SELECT b.markdown FROM public.discp_posts p JOIN public.core_discbody b USING(version_uuid)"
                                 " WHERE p.thread_uuid=%s AND p.post_number=1", [thread])
        in_force = first_laws.proposed(lo.organism_id) == []
        self.assertEqual((in_force, words["markdown"], refused), (True, "The Board elects the Chair.", "LAW_VOTE_WORDS"))

    def test_the_line_that_a_law_is_put_again_reads_in_order(self):
        """Direction 843: each way a first vote can end, and nothing where the words are not INTEVIA's own line."""
        again = " " + first_laws.AGAIN
        law = {"kind": "LAW", "spec": {"law_class": "POLICY"}, "before": 1}
        opens = "This Policy is put to the Board again, with the same words. The first Suggestion "
        for kept, read in (("Withdrawn on 1 January 2027. Not in force.", "was withdrawn on 1 January 2027."),
                           ("Not adopted on 1 January 2027.", "ended on 1 January 2027, and the Board did not adopt it."),
                           ("Closed without a vote on 1 January 2027. Not in force.", "was closed without a vote on 1 January 2027.")):
            self.assertEqual(vote_words.shown(law, kept + again + "\n\nOur words.", None, None), opens + read + "\n\nOur words.")
        for found, words in ((law, "Our words."), (law, "We say: Withdrawn on 1 January 2027." + again), (None, "Withdrawn on 1 January 2027." + again)):
            self.assertEqual(vote_words.shown(found, words, None, None), words)

    def test_a_lost_election_rule_goes_back_to_the_board_with_its_words(self):
        """A lost election rule is put to the Board again, twice. Each new Topic says the whole rule, so nobody
        brings a rule into force that the Topic does not show, and says once that it was put again."""
        lo, scope, people, officer, board, category = self.open_board()
        rule = "The Board elects the Chair.\n\nA term lasts three years."
        thread = first_laws.send(**scope, circle_uuid=board["circle_uuid"], category_uuid=category, key=uuid4(), law_class="BYLAW",
                                 content='{"title": "Election of the Chair"}', heading="Adopt: Election of the Chair",
                                 markdown=rule)
        client, seen = signed_in(people[0]), []
        for before in ("first Suggestion", "Suggestion before this one"):
            journey = board | {"thread_uuid": thread}
            ballot = motions.open_motion(journey | {"credential": officer.credential}, cq.phase(**journey)["version"], people)
            for person in people:
                self.cast(journey, ballot, person, "NOT_QUALIFIED")
            self.closed(journey, ballot)
            law, = first_laws.proposed(lo.organism_id)
            answer = client.post(reverse("law_propose_again", args=[lo.organism_id, law["reference"]]))
            self.assertEqual(answer.status_code, 303)
            law, = first_laws.proposed(lo.organism_id)
            thread = UUID(law["vote"]["thread"])
            said, = discussion._rows("SELECT b.markdown FROM public.discp_posts p JOIN public.core_discbody b USING(version_uuid)"
                                     " WHERE p.thread_uuid=%s AND p.post_number=1", [thread])
            seen.append((said["markdown"].count(first_laws.AGAIN), said["markdown"].endswith("\n\n" + rule)))
            # Read in the order that says what was lost; the kept words, which the database holds to their form, stay (direction 843).
            page = " ".join(strip_tags(client.get(reverse("discussion_topic", args=[lo.organism_id, board["circle_uuid"], thread])).content.decode()).split())
            self.assertRegex(page, r"This Bylaw is put to the Board again, with the same words\. The " + before
                             + r" ended on \d{1,2} \w+ \d{4}, and the Board did not adopt it\. The Board elects the Chair\.")
            self.assertNotIn(first_laws.AGAIN, page)
        self.assertEqual(seen, [(1, True), (1, True)])


for _name, _value in vars(fixtures.authority.CQAuthorityTests).items():
    if not _name.startswith(("test", "__")):
        setattr(LawVoteWordsTests, _name, _value)

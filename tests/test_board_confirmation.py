"""The Board confirms, by one ordinary vote, documents entered from before INTEVIA; no law changes either way."""
from datetime import date
from uuid import uuid4

from django.test import TransactionTestCase

from core import board_confirmation as confirmation
from src.intevia.services import circle_commands as circles
from src.intevia.services import cq
from src.intevia.services import discussion as disc
from src.intevia.services import law_acts, library_policy
from tests import cq_authority_support as board_support
from tests import cq_settings_support as motions
from tests import test_cq_authority as authority


class BoardConfirmsTests(TransactionTestCase):
    def entered_then_opened(self, also=()):
        # A Policy the organisation already had is entered by its Coordinator before the Board opens, as main
        # allows; then five trustees are seated, voting is on and the Board is open.
        lo, scope, people, circle = self.ordinary(5, board=True)
        founder, officer = people[:2]
        key = uuid4()
        version = library_policy.draft_own_document(
            **scope, route="COORDINATOR_ROUTE", request_uuid=key, resource_reference="policy-" + key.hex,
            content="Reserves\n\nWe keep three months of spending.", agreed_by="BOARD", agreed_on=date(2024, 3, 5))
        library_policy.publish_policy(**scope, route="COORDINATOR_ROUTE", version_id=version.pk, request_uuid=uuid4())
        binding = uuid4()
        receipt = law_acts.OrganismLawService().adopt_law(law_acts.AdoptLawCommand(
            credential=scope["credential"], idempotency_key=uuid4().hex, request_reference="law:" + uuid4().hex,
            proposal=law_acts.LawProposal(organism=lo.organism_id, resource=version.resource.resource_id,
                                          proposal=binding, law_class="POLICY", operation="ADOPT", intent="ADOPT",
                                          version=1)))
        self.assertEqual(receipt.status, "ADOPT")
        self.assertIsNone(confirmation.status(lo.organism_id, binding, lambda: True))
        self.also = [self.enter(lo, scope, words) for words in also]
        board_support.appoint_board_chairs(lo, founder, officer)
        self.configure(scope, {"enabled": True})
        board = scope | {"circle_uuid": circle.circle_uuid}
        circles.activate(**board, request_uuid=uuid4())
        board_support.appoint_board_coordinator(lo, circle, founder, officer)
        disc.ensure_board(**board, request_uuid=uuid4())
        category = next(c["category_uuid"] for c in disc.board_categories(**board)["categories"]
                        if c["functional_code"] == "DISCUSSION")
        return lo, scope, people, officer, board, category, binding

    def asked(self, open_the_vote=True):
        lo, scope, people, officer, board, category, binding = self.entered_then_opened()
        org = lo.organism_id
        waiting = confirmation.status(org, binding, lambda: True)
        self.assertTrue(waiting["line"].endswith(". Not yet confirmed by the Board."))
        self.assertTrue(waiting["line"].startswith("Entered by "))
        self.assertTrue(waiting["ask_url"])
        self.assertEqual(confirmation.status(org, binding, lambda: False)["ask_url"], "")
        thread = confirmation.open_vote(scope["credential"], org, (board["circle_uuid"], category))
        # A second press is led to the question that is there (direction 347).
        self.assertEqual(confirmation.open_vote(scope["credential"], org, (board["circle_uuid"], category)), thread)
        journey = board | {"thread_uuid": thread}
        self.assertIn("The Board has been asked to confirm it.", confirmation.status(org, binding, lambda: True)["line"])
        ballot = motions.open_motion(journey | {"credential": officer.credential}, cq.phase(**journey)["version"],
                                     people) if open_the_vote else None
        return org, binding, journey, ballot, people, thread

    def test_a_carried_vote_says_confirmed_with_its_date_and_changes_no_law(self):
        """The Coordinator asks once, the Board votes in favour: the page says "Confirmed by the Board on" a date, linked to the vote."""
        org, binding, journey, ballot, people, thread = self.asked()
        self.qualification(journey, ballot, people)
        said = confirmation.status(org, binding, lambda: True)
        self.assertRegex(said["line"], r"^Confirmed by the Board on \d{1,2} [A-Z][a-z]+ \d{4}\.$")
        self.assertIn(str(thread), said["url"])
        self.assertNotIn("ask_url", said)
        self.assertEqual(self.binding_count({"spec": {"proposal": binding}}), 1)

    def test_a_lost_vote_says_so_and_nothing_else_changes(self):
        """The Board votes against: the page says "The Board did not confirm this", linked to the vote, and the Policy is still in force."""
        org, binding, journey, ballot, people, thread = self.asked()
        for person in people:
            self.cast(journey, ballot, person, "NOT_QUALIFIED")
        self.closed(journey, ballot)
        said = confirmation.status(org, binding, lambda: True)
        self.assertEqual(said["line"], "The Board did not confirm this.")
        self.assertIn(str(thread), said["url"])
        self.assertEqual(self.binding_count({"spec": {"proposal": binding}}), 1)

    def enter(self, lo, scope, words, family=None):
        """A Policy the organisation already had, entered and in force, as the Coordinator's road does it."""
        key = uuid4()
        version = library_policy.draft_own_document(
            **scope, route="COORDINATOR_ROUTE", request_uuid=key, resource_reference="policy-" + key.hex,
            content=words, agreed_by="BOARD", agreed_on=date(2024, 3, 5))
        library_policy.publish_policy(**scope, route="COORDINATOR_ROUTE", version_id=version.pk, request_uuid=uuid4())
        binding = uuid4()
        receipt = law_acts.OrganismLawService().adopt_law(law_acts.AdoptLawCommand(
            credential=scope["credential"], idempotency_key=uuid4().hex, request_reference="law:" + uuid4().hex,
            proposal=law_acts.LawProposal(organism=lo.organism_id, resource=version.resource.resource_id,
                                          proposal=binding, law_class="POLICY", operation="ADOPT", intent="ADOPT",
                                          version=1)))
        self.assertEqual(receipt.status, "ADOPT")
        return binding

    def test_two_policies_called_reserves_are_two_lines_and_a_vote_confirms_what_it_listed(self):
        """Direction 201, box 1. Two Policies called "Reserves", three months and six. The Topic lists both, each
        with its day and its own link. A vote that listed one confirms that one and no other."""
        from unittest.mock import patch
        from core import models
        lo, scope, people, officer, board, category, three = self.entered_then_opened(
            also=["Reserves\n\nWe keep six months of spending."])
        org, six = lo.organism_id, self.also[0]
        both = confirmation.waiting(org)
        self.assertEqual([row["binding"] for row in both], [three, six])
        lines = confirmation._listed(both, "", org)
        self.assertEqual(len(lines), 2, "Two documents with one title are two lines.")
        for line in lines:
            self.assertIn("- Reserves, entered on ", line)
            self.assertNotIn("*", line, "A Topic's words are plain text.")

        # An asking that lists one of the two: as if the other had been entered after the Board was asked.
        with patch.object(confirmation, "waiting", lambda organisation: both[:1]):
            thread = confirmation.open_vote(scope["credential"], org, (board["circle_uuid"], category))
        self.assertEqual(list(models.BoardConfirmationItem.objects.filter(thread_uuid=thread).values_list(
            "version_id", flat=True)), [both[0]["version"]])
        journey = board | {"thread_uuid": thread}
        ballot = motions.open_motion(journey | {"credential": officer.credential}, cq.phase(**journey)["version"], people)
        self.qualification(journey, ballot, people)
        self.assertRegex(confirmation.status(org, three, lambda: True)["line"], r"^Confirmed by the Board on ")
        unlisted = confirmation.status(org, six, lambda: True)
        self.assertTrue(unlisted["line"].endswith("Not yet confirmed by the Board."),
                        "A vote that listed one Policy confirms one: the other still waits.")
        self.assertEqual([row["binding"] for row in confirmation.waiting(org)], [six])

        # Asked again, the Topic lists the one that waits, by its own link, and the first stays confirmed.
        again = confirmation.open_vote(scope["credential"], org, (board["circle_uuid"], category))
        words = disc._rows("""SELECT b.markdown FROM public.core_discpost p
            JOIN public.core_discpostversion v ON v.post_uuid=p.post_uuid JOIN public.core_discbody b ON b.version_uuid=v.version_uuid
            WHERE p.thread_uuid=%s AND p.post_number=1""", [again])[0]["markdown"]
        listed = [line for line in words.splitlines() if line.startswith("- ")]
        self.assertEqual(len(listed), 1)
        self.assertIn("and no other.", words)
        # A Topic's words carry no link, so the Topic's page draws the list with a link to each exact version.
        self.assertEqual([(one["title"], one["url"]) for one in confirmation.panel(org, again)],
                         [("Reserves", f"/intevia/{org}/laws/{six}/versions/1/")])
        self.assertEqual([one["url"] for one in confirmation.panel(org, thread)], [f"/intevia/{org}/laws/{three}/versions/1/"])
        # The Topic's page, as each person who may open it, and as one who may not.
        from django.urls import reverse
        from tests.test_law_acts import add_member
        from tests.test_uc1_office_page import signed_in
        page = reverse("discussion_topic", args=(org, board["circle_uuid"], again))
        opened = {}
        for who, person in (("the founder", people[0]), ("the Board's Coordinator", officer), ("a trustee", people[2]),
                            ("a member", add_member(lo))):
            got = signed_in(person).get(page)
            opened[who] = (got.status_code, b"The documents this vote confirms" in got.content,
                           f"/intevia/{org}/laws/{six}/versions/1/".encode() in got.content)
        for who in ("the founder", "the Board's Coordinator", "a trustee"):
            self.assertEqual(opened[who], (200, True, True), who)
        self.assertNotEqual(opened["a member"][0], 500)
        self.assertIn("The Board has been asked to confirm it.", confirmation.status(org, six, lambda: True)["line"])
        self.assertRegex(confirmation.status(org, three, lambda: True)["line"], r"^Confirmed by the Board on ")

    def test_a_vote_on_other_words_confirms_nothing_and_the_board_can_be_asked_again(self):
        """Direction 209, A1. The asking's words are changed to postpone the decision, and the Board votes for that.
        No document reads as confirmed: each says that the vote was not on the words INTEVIA sent. Asked again, and
        voted on as sent, it is confirmed."""
        from django.urls import reverse
        from src.intevia.services import discussion_posts
        from tests.test_uc1_office_page import signed_in
        lo, scope, people, officer, board, category, binding = self.entered_then_opened()
        org, me = lo.organism_id, signed_in(people[0])
        law = reverse("organisation_law_version", args=[org, binding, 1])
        thread = confirmation.open_vote(scope["credential"], org, (board["circle_uuid"], category))
        journey = board | {"thread_uuid": thread}
        topic = reverse("discussion_topic", args=(org, board["circle_uuid"], thread))
        self.assertContains(me.get(topic), "The documents this vote confirms")
        post, version = (disc._rows("""SELECT p.post_uuid, v.version_uuid FROM public.core_discpost p
            JOIN public.core_discpostversion v ON v.post_uuid=p.post_uuid WHERE p.thread_uuid=%s AND p.post_number=1""",
                                    [thread])[0][name] for name in ("post_uuid", "version_uuid"))
        discussion_posts.edit_post(**journey, category_uuid=category, post_uuid=post, predecessor=version,
                                   request_uuid=uuid4(), markdown="Let us postpone this until the spring.")
        shown = me.get(topic)
        self.assertNotContains(shown, "A vote in favour confirms these documents")
        self.assertContains(shown, "This vote confirms no document")
        ballot = motions.open_motion(journey | {"credential": officer.credential}, cq.phase(**journey)["version"], people)
        self.qualification(journey, ballot, people)

        said = confirmation.status(org, binding, lambda: True)
        self.assertNotIn("Confirmed by the Board", said["line"], "The Board voted to postpone.")
        self.assertIn("The Board's vote was not on the words INTEVIA sent, so nothing is confirmed.", said["line"])
        self.assertIn(str(thread), said["url"])
        self.assertContains(me.get(law), "Ask the Board to confirm")
        self.assertEqual([row["binding"] for row in confirmation.waiting(org)], [binding])

        again = confirmation.open_vote(scope["credential"], org, (board["circle_uuid"], category))
        self.assertNotIn(again, (None, thread))
        journey = board | {"thread_uuid": again}
        ballot = motions.open_motion(journey | {"credential": officer.credential}, cq.phase(**journey)["version"], people)
        self.qualification(journey, ballot, people)
        self.assertRegex(confirmation.status(org, binding, lambda: True)["line"], r"^Confirmed by the Board on ")

    def test_the_board_can_be_asked_again_however_often_the_words_were_changed(self):
        """Alpha-9's 210. Twenty-four askings had their words changed. The button is still offered, and its press
        still opens a vote. The twenty-four are told and not made, which takes a minute."""
        from unittest import mock
        from src.intevia.services.clock import database_now
        lo, scope, people, officer, board, category, binding = self.entered_then_opened()
        org, real = lo.organism_id, confirmation.rounds_of
        before = {confirmation._thread(org, number) for number in range(1, 25)}

        def told(threads):
            return [{"thread": thread, "asked": database_now(), "words": 2, "result": None, "altered": True}
                    for thread in threads if thread in before] + real([thread for thread in threads if thread not in before])
        with mock.patch.object(confirmation, "rounds_of", told):
            self.assertEqual(confirmation.status(org, binding, lambda: True)["button"], confirmation.BUTTON)
            thread = confirmation.open_vote(scope["credential"], org, (board["circle_uuid"], category))
            self.assertEqual(thread, confirmation._thread(org, 25))
            self.assertEqual(confirmation.waiting(org), [])

    def test_a_question_that_ends_without_a_yes_can_be_put_again(self):
        """Direction 213, box 1. The person who asked withdraws the question before voting opens: the page says so,
        and the Board can be asked again. That vote is lost: the page says so, and the Board can be asked a third time."""
        from django.urls import reverse
        from tests.test_uc1_office_page import signed_in
        org, binding, journey, _, people, thread = self.asked(open_the_vote=False)
        me, law = signed_in(people[0]), reverse("organisation_law_version", args=[org, binding, 1])
        topic = reverse("discussion_topic", args=(org, journey["circle_uuid"], thread))
        cq.withdraw(**journey, request_uuid=uuid4())
        said = confirmation.status(org, binding, lambda: True)
        self.assertNotIn("has been asked to confirm", said["line"], "Nobody is deciding: the question was withdrawn.")
        self.assertRegex(said["line"], r"The question was withdrawn on \d{1,2} [A-Z][a-z]+ \d{4}, before the Board voted\.$")
        self.assertIn(str(thread), said["url"])
        self.assertContains(me.get(law), "Ask the Board to confirm")
        # Direction 213, box 2: the page is headed with the Policy's name, and the label takes no side.
        self.assertContains(me.get(law), "Policy: Reserves")
        self.assertNotContains(me.get(law), "Copy confirmed")
        shown = me.get(topic)
        self.assertContains(shown, "This vote confirms no document")
        self.assertNotContains(shown, "A vote in favour confirms these documents")

        sent = me.post(reverse("board_confirmation_ask", args=[org]))
        self.assertEqual(sent.status_code, 303, "The Board can be asked again.")
        second = confirmation.askings(org)[1]["thread"]
        self.assertIn(str(second), sent["Location"])
        again = journey | {"thread_uuid": second}
        ballot = motions.open_motion(again | {"credential": people[1].credential}, cq.phase(**again)["version"], people)
        for person in people:
            self.cast(again, ballot, person, "NOT_QUALIFIED")
        self.closed(again, ballot)
        lost = confirmation.status(org, binding, lambda: True)
        self.assertEqual(lost["line"], "The Board did not confirm this.")
        self.assertContains(me.get(law), "Ask the Board to confirm")
        self.assertEqual(me.post(reverse("board_confirmation_ask", args=[org])).status_code, 303)
        self.assertEqual(len(confirmation.askings(org)), 3)


for _name, _value in vars(authority.CQAuthorityTests).items():
    if not _name.startswith(("test", "__")):
        setattr(BoardConfirmsTests, _name, _value)

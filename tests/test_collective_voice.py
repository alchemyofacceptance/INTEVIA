"""The Collective voice, part 1 (direction 585): the reasons of a Board decision, who writes them, and who reads them."""
from datetime import timedelta
from unittest.mock import patch
from uuid import uuid4

from django.db import IntegrityError, transaction
from django.test import TransactionTestCase, override_settings
from django.urls import reverse

from core import stamp_watch
from src.intevia.services.clock import database_now
from src.intevia.services import collective_voice, cq_reads, discussion
from tests.cq_settings_support import settle
from tests.test_f0_ui import Markup
from tests.test_uc1_office_page import signed_in
from tests.test_uc2_ballot_reads import open_board_vote
from tests.test_uc2_pages import FIXTURE_HASHERS

WORDS = {"decided": "We will hold six months of running costs in reserve.", "why": "Our two largest grants end in the same year."}


def decided():
    """A Board of three with one carried decision. The Board has no Chair, so its Coordinator does the Chair's part."""
    case = open_board_vote()
    ballot = cq_reads.vote_status(**case.scope)["ballot"]
    case.ballot = ballot
    case.result = settle(case.scope, ballot, case.people)["post_uuid"]
    args = (case.owner.organism_id, case.board.circle_uuid, case.thread, case.result)
    case.reasons_url, case.result_url = reverse("decision_reasons", args=args), reverse("discussion_result", args=args)
    case.writer = next(person for person in case.people
                       if collective_voice.standing(person.credential, case.result) is not None)
    case.others = [person for person in case.people if person is not case.writer]
    return case


def address(case, version):
    return reverse("voice_record_check", args=(case.owner.organism_id, case.board.circle_uuid,
                                               case.thread, case.result, version))


def listed(case):
    head, = discussion._rows("""SELECT e.sequence,e.l1_commitment FROM public.core_livingorganismevent e
        JOIN public.core_livingorganism o ON o.head_event_id=e.id WHERE o.organism_id=%s""", [case.owner.organism_id])
    return dict(at=database_now() + timedelta(hours=1), address="https://example.invalid/list",
                heads={head["l1_commitment"]: head["sequence"]})


def form(client, url):
    page = Markup(client.get(url).content.decode())
    posted, = page.select("form", method="post", action=url)
    return {node["attrs"]["name"]: node["attrs"]["value"] for node in page.select("input", within=posted, type="hidden")}


def count():
    return discussion._rows("SELECT count(*) AS n FROM public.core_decisionreasons")[0]["n"]


@override_settings(ALLOWED_HOSTS=["testserver"], PASSWORD_HASHERS=FIXTURE_HASHERS)
class CollectiveVoiceRecordTests(TransactionTestCase):

    def test_the_reasons_are_written_once_and_every_reader_of_the_decision_reads_them(self):
        """Whoever does the Chair's part records the reasons, and another trustee reads them on the decision's page."""
        case = decided()
        client = signed_in(case.writer)
        response = client.post(case.reasons_url, form(client, case.reasons_url) | WORDS)
        self.assertRedirects(response, case.result_url + "#collective-voice", fetch_redirect_response=False)
        page = Markup(signed_in(case.others[0]).get(case.result_url).content.decode())
        card, = page.select("article", id="collective-voice")
        said = [p["text"].strip() for p in page.select("p", within=card)]
        self.assertEqual(said[:2], [WORDS["decided"], WORDS["why"]], "A reader of the decision must read the Board's reasons.")
        self.assertEqual(page.select("a", within=card), [], "A reader who may not write the reasons is offered no way to.")

    def test_nobody_but_the_writer_gets_anything_from_the_draft_address(self):
        """A trustee who does not do the Chair's part can neither open the draft page nor record reasons through it."""
        case = decided()
        client = signed_in(case.others[0])
        self.assertEqual(client.get(case.reasons_url).status_code, 404, "The draft page must not exist for anybody else.")
        refused = client.post(case.reasons_url, {"request": str(uuid4()), "after": "0"} | WORDS)
        self.assertEqual((refused.status_code, count()), (404, 0), "Somebody else's post must record nothing.")

    def test_the_database_refuses_reasons_from_somebody_who_may_not_write_them(self):
        """The right to write is checked in the database, whatever a caller says of its standing."""
        case = decided()
        found = discussion._rows("SELECT * FROM public.cv_decided(%s)", [case.result])[0]
        outsider = discussion._rows("SELECT id FROM public.core_identity WHERE credential_id=%s", [case.others[0].credential.pk])[0]["id"]
        with self.assertRaises(IntegrityError), transaction.atomic():
            discussion._rows("""INSERT INTO public.core_decisionreasons (id, request_uuid, result_uuid, organism_id, circle_id,
                thread_uuid, version, writer_id, standing, tier, fingerprint, recorded_at)
                VALUES (%s,%s,%s,%s,%s,%s,1,%s,'CHAIR','NORMAL','x',public.intevia_clock_statement())""",
                             [uuid4(), uuid4(), case.result, found["organism"], found["circle"], found["thread"], outsider])
        self.assertEqual(count(), 0)

    def test_two_presses_make_one_record_and_a_stale_form_makes_none(self):
        """The same form sent twice records one version, and a form opened before another version records nothing."""
        case = decided()
        client = signed_in(case.writer)
        first = form(client, case.reasons_url) | WORDS
        other_tab = form(client, case.reasons_url) | WORDS
        client.post(case.reasons_url, first)
        client.post(case.reasons_url, first)
        self.assertEqual(count(), 1, "The same press twice must make one record.")
        late = client.post(case.reasons_url, other_tab)
        self.assertEqual((late.status_code, count()), (400, 1), "A form opened before the reasons were recorded must not add a version.")
        self.assertIn(WORDS["why"], late.content.decode(), "A refused form must keep what was typed.")

    def test_a_correction_is_a_new_version_and_the_first_cannot_be_changed(self):
        """A correction appends a version that the page shows, and no row of the record can be updated or deleted."""
        case = decided()
        client = signed_in(case.writer)
        client.post(case.reasons_url, form(client, case.reasons_url) | WORDS)
        client.post(case.reasons_url, form(client, case.reasons_url) | WORDS | {"why": "The lease is unsettled."})
        page = Markup(client.get(case.result_url).content.decode())
        card, = page.select("article", id="collective-voice")
        self.assertIn("The lease is unsettled.", [p["text"].strip() for p in page.select("p", within=card)])
        path, = page.select("section", id="path-here")
        told = [s["text"].strip() for s in page.select("strong", within=path)]
        self.assertEqual(told[:2], ["The reasons were corrected · Version 2", "The reasons were recorded"],
                         "The path must keep both versions, the newest first.")
        for change in ("UPDATE public.core_decisionreasons SET version=9", "DELETE FROM public.core_decisionreasons",
                       "UPDATE public.core_decisionreasonsline SET words='other'", "DELETE FROM public.core_decisionreasonsline"):
            with self.assertRaises(IntegrityError), transaction.atomic():
                discussion._rows(change)

    def test_home_asks_the_writer_until_the_reasons_are_recorded(self):
        """Home asks the person who may write the reasons, asks nobody else, and stops when they are recorded."""
        case = decided()
        client, home = signed_in(case.writer), reverse("shell")
        self.assertIn(case.reasons_url, client.get(home).content.decode(), "Home must ask whoever does the Chair's part.")
        self.assertNotIn(case.reasons_url, signed_in(case.others[0]).get(home).content.decode(), "Home must ask nobody else.")
        client.post(case.reasons_url, form(client, case.reasons_url) | WORDS)
        self.assertNotIn(case.reasons_url, client.get(home).content.decode(), "The request must go when it is answered.")

    def test_a_vote_that_decided_nothing_has_no_reasons(self):
        """An open vote, which has no result, offers no draft page to anybody."""
        case = open_board_vote()
        url = reverse("decision_reasons", args=(case.owner.organism_id, case.board.circle_uuid, case.thread, uuid4()))
        for person in case.people:
            self.assertEqual(signed_in(person).get(url).status_code, 404)


def acts():
    return discussion._rows("SELECT count(*) AS n, max(ordinal) AS last FROM public.core_cqact")[0]


def thoughts():
    return [row["words"] for row in discussion._rows("SELECT words FROM public.core_ballotthought ORDER BY words")]


@override_settings(ALLOWED_HOSTS=["testserver"], PASSWORD_HASHERS=FIXTURE_HASHERS)
class CollectiveVoiceThoughtTests(TransactionTestCase):

    def topic(self, case):
        return reverse("discussion_topic", args=(case.owner.organism_id, case.board.circle_uuid, case.thread))

    def send(self, case, person, words):
        url = reverse("discussion_thought", args=(case.owner.organism_id, case.board.circle_uuid, case.thread))
        return signed_in(person).post(url, {"thought": words})

    def test_a_thought_reaches_the_writer_without_a_name_and_nobody_else(self):
        """A trustee's thought is shown to the writer of the reasons as words alone, and its table holds nothing of a vote."""
        case = decided()
        voter = case.others[0]
        self.assertIn('id="thought"', signed_in(voter).get(self.topic(case)).content.decode(),
                      "Somebody whose answer closed the vote must still be offered a thought.")
        self.send(case, voter, "Three months felt too thin.")
        page = Markup(signed_in(case.writer).get(case.reasons_url).content.decode())
        gathered, = page.select("div", id="thoughts")
        self.assertEqual([li["text"].strip() for li in page.select("li", within=gathered)], ["Three months felt too thin."])
        shown = page.select("section", **{"aria-labelledby": "thoughts-heading"})[0]["text"]
        for person in case.people:
            self.assertNotIn(str(person.credential.username), shown, "The thoughts must be shown without a name.")
        self.assertEqual(signed_in(case.others[1]).get(case.reasons_url).status_code, 404, "Nobody else reads the thoughts.")
        columns = [row["column_name"] for row in discussion._rows(
            "SELECT column_name FROM information_schema.columns WHERE table_name='core_ballotthought' ORDER BY 1")]
        self.assertEqual(columns, ["again_if", "again_on", "ballot_uuid", "id", "set_aside", "words", "writer_id"],
                         "A thought's row must hold no answer, and no time at which it was written.")

    def test_a_refused_thought_changes_no_vote_and_keeps_what_was_typed(self):
        """A thought that is too long is not kept, is given back in the form, and leaves every act of the vote as it was."""
        case = decided()
        before, long = acts(), "x" * 1000
        url = reverse("discussion_thought", args=(case.owner.organism_id, case.board.circle_uuid, case.thread))
        client = signed_in(case.others[0])
        back = client.post(url, {"thought": long}, follow=True)
        self.assertEqual((thoughts(), acts()), ([], before), "A refused thought must keep nothing and change no vote.")
        self.assertIn(long, back.content.decode(), "A refused thought must still be in the form.")

    def test_the_thoughts_are_deleted_when_the_reasons_are_recorded(self):
        """Recording the reasons deletes every thought of that ballot, and no thought can be written afterwards."""
        case = decided()
        self.send(case, case.others[0], "Keep an eye on the lease.")
        client = signed_in(case.writer)
        client.post(case.reasons_url, form(client, case.reasons_url) | WORDS)
        self.assertEqual(thoughts(), [], "No thought may outlive the record it was written for.")
        self.send(case, case.others[1], "Too late.")
        self.assertEqual(thoughts(), [], "A thought must not be kept once the reasons are recorded.")
        self.assertNotIn('id="thought"', signed_in(case.others[1]).get(self.topic(case)).content.decode())

    def test_only_somebody_who_answered_may_write_a_thought(self):
        """The database refuses a thought from a trustee who has not answered that ballot."""
        case = open_board_vote()
        ballot = cq_reads.vote_status(**case.scope)["ballot"]
        self.send(case, case.people[2], "I have not voted.")
        person = discussion._rows("SELECT id FROM public.core_identity WHERE credential_id=%s", [case.people[2].credential.pk])[0]["id"]
        with self.assertRaises(IntegrityError), transaction.atomic():
            discussion._rows("INSERT INTO public.core_ballotthought (id, ballot_uuid, writer_id, words) VALUES (%s,%s,%s,'x')",
                             [uuid4(), ballot, person])
        self.assertEqual(thoughts(), [])

    def test_a_thought_nobody_used_is_deleted_after_thirty_days(self):
        """Where no reasons are written, the thoughts are gone from the writer's page and from the database after 30 days."""
        from datetime import timedelta
        from intevia.test_postgresql_backend import clock
        case = decided()
        self.send(case, case.others[0], "Nobody wrote the reasons.")
        clock.advance(timedelta(days=30, seconds=5))
        page = signed_in(case.writer).get(case.reasons_url).content.decode()
        self.assertEqual((thoughts(), "Nobody wrote the reasons." in page), ([], False))


class CollectiveVoiceRemovalTests(TransactionTestCase):
    from tests import test_removal_states as _states
    setUp = _states.RemovalStateTests.setUp

    @override_settings(ALLOWED_HOSTS=["testserver"], PASSWORD_HASHERS=FIXTURE_HASHERS)
    def test_the_words_go_only_beside_the_line_that_says_so_and_the_page_says_they_went(self):
        """A record's words can be emptied only in one act with its removal line, and the decision's page then says so."""
        from src.intevia.services.clock import database_now
        case = decided()
        client = signed_in(case.writer)
        client.post(case.reasons_url, form(client, case.reasons_url) | WORDS)
        version = discussion._rows("SELECT id FROM public.core_decisionreasons")[0]["id"]
        with self.assertRaises(IntegrityError), transaction.atomic():
            discussion._rows("UPDATE public.core_decisionreasonsline SET words='', fingerprint_key=NULL WHERE reasons_id=%s", [version])
        self.assertTrue(collective_voice.remove_words(version, request=self.request, at=database_now()))
        left = discussion._rows("SELECT words, fingerprint_key FROM public.core_decisionreasonsline WHERE reasons_id=%s", [version])
        self.assertEqual({(row["words"], row["fingerprint_key"]) for row in left}, {("", None)}, "Every line's words and key must be gone.")
        page = client.get(case.result_url).content.decode()
        self.assertFalse(discussion._rows("SELECT * FROM public.cv_stamp_faults()"))
        with patch.object(stamp_watch, "newest_list", return_value=listed(case)):
            check = client.get(address(case, version))
            self.assertContains(check, "This record matches the public list")
            self.assertContains(check, "Only the fingerprint that remains can be checked.")
        self.assertIn("These words were removed on a privacy request.", page)
        self.assertNotIn(WORDS["why"], page, "The removed words must not be shown anywhere on the decision's page.")


def seated_decision(*, conflicted=False, totals=False):
    from types import SimpleNamespace
    from core import models
    from src.intevia.services import circle_commands, cq
    from tests import cq_authority_support as boards, test_law_acts as laws
    from tests.cq_settings_support import record_outside_answer
    from tests.test_discussion_posts import DiscussionPostTests
    from tests.test_board_discussion_count import BoardDiscussionCountTests

    size = 4 if conflicted else 3
    owner, founder = laws.ordinary_birth(offering_choice="COMPLIMENTARY_BETA" if totals else "FREE",
                                        board_seats=size)
    board = models.Circle.objects.get(parent_organism=owner, kind="GOVERNANCE")
    people = [founder] + [boards.seat_trustee(owner, founder, board, n) for n in range(1, size)]
    chair = people[1]
    boards.appoint_board_chairs(owner, founder, chair)
    scope = {"credential": founder.credential, "organism_uuid": owner.organism_id}
    record_outside_answer(scope["organism_uuid"])
    cq.change_settings(**scope, predecessor=None, request_uuid=uuid4(),
                       changes={"enabled": True, "clarity_stage": False, **({"reporting": "TOTALS_ONLY"} if totals else {})})
    circle_commands.activate(**scope, circle_uuid=board.circle_uuid, request_uuid=uuid4())
    fixture = DiscussionPostTests()
    args = fixture.board(owner, chair, board)
    topic = fixture.start(args, topic_type="SUGGESTION", markdown="Approve one payment.")
    scope = fixture.read_args(args) | {"thread_uuid": topic["thread"]}
    cq.put_forward(**scope, request_uuid=uuid4(), version_uuid=topic["version"])
    cq.mark_prepared(**scope, request_uuid=uuid4())
    ballot = cq_reads.vote_status(**scope)["ballot"]
    if conflicted:
        cq.declare_conflict(**scope, request_uuid=uuid4(), basis="An interest in this decision.")
    voters = [person for person in people if not conflicted or person is not chair]
    result = settle(scope, ballot, voters)
    if result is None:
        helper = BoardDiscussionCountTests()
        helper.close(scope, ballot)
        result = cq_reads.vote_status(**scope, ballot_uuid=ballot)["result"]
    coordinates = (owner.organism_id, board.circle_uuid, topic["thread"], result["post_uuid"])
    return SimpleNamespace(owner=owner, board=board, people=people, chair=chair, scope=scope, ballot=ballot,
                           thread=topic["thread"], result=result["post_uuid"], facts=result,
                           reasons_url=reverse("decision_reasons", args=coordinates),
                           result_url=reverse("discussion_result", args=coordinates),
                           topic_url=reverse("discussion_topic", args=coordinates[:3]),
                           thought_url=reverse("discussion_thought", args=coordinates[:3]))


@override_settings(ALLOWED_HOSTS=["testserver"], PASSWORD_HASHERS=FIXTURE_HASHERS)
class CollectiveVoiceSeatedTrials(TransactionTestCase):

    def test_a_seated_chair_alone_writes_the_boards_reasons(self):
        """A Chair in office writes as Chair while another trustee cannot write."""
        case = seated_decision()
        chair, other = signed_in(case.chair), signed_in(case.people[2])
        self.assertEqual(collective_voice.standing(case.chair.credential, case.result), "CHAIR")
        self.assertIsNone(collective_voice.standing(case.people[2].credential, case.result))
        self.assertEqual(other.get(case.reasons_url).status_code, 404)
        self.assertRedirects(chair.post(case.reasons_url, form(chair, case.reasons_url) | WORDS),
                             case.result_url + "#collective-voice", fetch_redirect_response=False)
        self.assertContains(other.get(case.result_url), WORDS["why"])
        self.assertEqual(discussion._rows("SELECT standing FROM public.core_decisionreasons"), [{"standing": "CHAIR"}])

    def test_the_conflicted_chair_leaves_the_reasons_to_a_trustee_who_answered(self):
        """A Chair who declared a conflict cannot write, but an answering trustee writes as trustee."""
        case = seated_decision(conflicted=True)
        self.assertIsNone(collective_voice.standing(case.chair.credential, case.result))
        self.assertEqual(signed_in(case.chair).get(case.reasons_url).status_code, 404)
        trustee = case.people[2]
        self.assertEqual(collective_voice.standing(trustee.credential, case.result), "TRUSTEE")
        client = signed_in(trustee)
        self.assertRedirects(client.post(case.reasons_url, form(client, case.reasons_url) | WORDS),
                             case.result_url + "#collective-voice", fetch_redirect_response=False)
        self.assertEqual(discussion._rows("SELECT standing FROM public.core_decisionreasons"), [{"standing": "TRUSTEE"}])

    def test_totals_only_keeps_a_thought_apart_from_the_answer(self):
        """A totals-only vote accepts words with a caution and shows the Chair words alone without changing the vote."""
        case = seated_decision(totals=True)
        self.assertEqual(case.facts["reporting_rule"]["value"], "TOTALS_ONLY")
        voter = signed_in(case.people[2])
        self.assertContains(voter.get(case.topic_url), collective_voice.TOTALS_SENTENCE)
        before = acts()
        words = "Allow for the winter costs."
        response = voter.post(case.thought_url, {"thought": words, "ballot": str(case.ballot)})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(acts(), before)
        page = Markup(signed_in(case.chair).get(case.reasons_url).content.decode())
        gathered, = page.select("div", id="thoughts")
        self.assertEqual([li["text"].strip() for li in page.select("li", within=gathered)], [words])
        self.assertEqual(voter.get(case.reasons_url).status_code, 404)


@override_settings(ALLOWED_HOSTS=["testserver"], PASSWORD_HASHERS=FIXTURE_HASHERS)
class CollectiveVoicePressTests(TransactionTestCase):
    """Direction 592, box 1: the Privacy Coordinator removes the words of a Board's reasons with a person's removal."""

    def setUp(self):
        from unittest.mock import patch
        from core import models, support
        from tests.test_law_acts import add_member
        self.case = open_board_vote()
        self.organisation = self.case.owner
        self.asker = add_member(self.organisation)
        user = self.asker.credential
        user.set_password("a test value, not a secret")
        user.save(update_fields=["password"])
        self.privacy = models.Identity.objects.get(credential=self.case.people[0].credential)
        for name, stand_in in (("is_privacy_coordinator", lambda identity: identity.pk == self.privacy.pk),
                               ("tell_team", lambda *a, **k: None)):
            patched = patch.object(support, name, stand_in)
            patched.start()
            self.addCleanup(patched.stop)
        self.request = support.ask_removal(self.asker, key=uuid4())
        case = self.case
        case.result = settle(case.scope, cq_reads.vote_status(**case.scope)["ballot"], case.people)["post_uuid"]
        args = (case.owner.organism_id, case.board.circle_uuid, case.thread, case.result)
        case.reasons_url, case.result_url = reverse("decision_reasons", args=args), reverse("discussion_result", args=args)
        writer = next(person for person in case.people if collective_voice.standing(person.credential, case.result) is not None)
        self.reader = next(person for person in case.people if person is not writer)
        client = signed_in(writer)
        client.post(case.reasons_url, form(client, case.reasons_url) | WORDS | {"why": "Our treasurer asked for it after her illness."})
        self.version = discussion._rows("SELECT id FROM public.core_decisionreasons")[0]["id"]

    from tests.test_removal_press import RemovalPressTests as _press
    ready, granted, leave = _press.ready, _press.granted, _press.leave

    def test_the_coordinator_sees_reasons_from_the_persons_time_as_a_member_and_of_nobody_else(self):
        """The list holds the reasons of the person's own organisation, without a word, and none for somebody who was never there."""
        from core import removal
        from tests import test_circle_vacancy_episode as vacancy
        mine = removal.reasons(self.asker)
        self.assertEqual([(row["id"], row["already_gone"]) for row in mine], [(self.version, False)])
        self.assertNotIn("words", mine[0], "The list must hold no word of the reasons.")
        stranger = vacancy.form_with_members()[0].fx.founder_member.identity
        self.assertEqual(removal.reasons(stranger), [], "Somebody who was never a member there must be shown nothing.")

    def test_the_press_removes_the_ticked_words_everywhere_and_the_line_says_so(self):
        """One press empties the ticked version in the database and on the decision's page, and the removal's line names it."""
        from core import removal, removal_press
        checks = self.granted()
        removal.open_reasons(self.privacy, self.request, self.version)
        self.assertIn("Our treasurer asked for it after her illness.", removal.reasons_words(self.request)[str(self.version)])
        removal.tick_reasons(self.privacy, self.request, [self.version], shown=[self.version])
        self.leave()
        with self.assertRaises(removal_press.Refused):
            removal_press.carry_out(self.privacy, self.request, **checks)
        done = removal_press.carry_out(self.privacy, self.request, **checks, reasons=[self.version])
        self.assertEqual(done["reasons_emptied"], 1)
        left = discussion._rows("SELECT words, fingerprint_key FROM public.core_decisionreasonsline WHERE reasons_id=%s", [self.version])
        self.assertEqual({(row["words"], row["fingerprint_key"]) for row in left}, {("", None)}, "The words must be gone from the database.")
        page = signed_in(self.reader).get(self.case.result_url).content.decode()
        self.assertIn("These words were removed on a privacy request.", page)
        self.assertNotIn("her illness", page, "The removed words must be on no page.")
        line = discussion._rows("SELECT line FROM public.core_removalcount WHERE request_uuid=%s", [self.request.request_uuid])[0]["line"]
        self.assertEqual(line["reasons"], [str(self.version)], "The line for the backup must name the version whose words went.")
        self.assertTrue(discussion._rows("SELECT 1 FROM public.core_removedtext WHERE kind='VOICE' AND version_uuid=%s", [self.version]),
                        "The line that says the words went must stand.")


FOUR = WORDS | {"set_aside": "We set aside three months.", "again_if": "We would look again if the county grant is renewed."}


def identity_of(person):
    return discussion._rows("SELECT id FROM public.core_identity WHERE credential_id=%s", [person.credential.pk])[0]["id"]


def decided_with_ticks(tickers):
    """A carried decision on which the first ``tickers`` trustees marked it critical before they answered."""
    case = open_board_vote()
    case.ballot = cq_reads.vote_status(**case.scope)["ballot"]
    for person in case.people[:tickers]:
        collective_voice.tick(identity_of(person), case.ballot)
    case.result = settle(case.scope, case.ballot, case.people)["post_uuid"]
    args = (case.owner.organism_id, case.board.circle_uuid, case.thread, case.result)
    case.reasons_url, case.result_url = reverse("decision_reasons", args=args), reverse("discussion_result", args=args)
    case.writer = next(person for person in case.people if collective_voice.standing(person.credential, case.result) is not None)
    case.others = [person for person in case.people if person is not case.writer]
    return case


def ticks():
    return discussion._rows("SELECT count(*) AS n FROM public.core_ballottick")[0]["n"]


@override_settings(ALLOWED_HOSTS=["testserver"], PASSWORD_HASHERS=FIXTURE_HASHERS)
class CollectiveVoiceCriticalTests(TransactionTestCase):
    """Direction 592, box 2: a critical decision."""
    from tests.test_uc2_ballot_page import BallotPageTests as _ballot
    endpoint, vote_section, open_form = _ballot.endpoint, _ballot.vote_section, _ballot.open_form

    def test_a_tick_goes_with_the_answer_and_the_answer_is_recorded_all_the_same(self):
        """The ballot offers the tick, the answer is recorded with it, and a tick that cannot be kept stops no vote."""
        case = open_board_vote()
        client = signed_in(case.people[2])
        _, page, form_, fields = self.open_form(case, client)
        self.assertEqual(len(page.select("input", within=form_, type="checkbox", name="critical")), 1, "The ballot must offer the tick.")
        client.post(self.endpoint(case), fields | {"choice": "QUALIFIED", "critical": "yes"})
        answered = discussion._rows("SELECT count(*) AS n FROM public.core_cqact WHERE operation='ANSWER'")[0]["n"]
        self.assertEqual((answered, ticks()), (1, 1), "The answer and its tick must both be kept.")
        self.assertFalse(collective_voice.tick(identity_of(case.people[1]), uuid4()), "A tick on no ballot is refused, and raises nothing.")

    def test_most_of_those_who_voted_make_it_critical_and_then_nobody_can_say_who_ticked(self):
        """Two ticks of three votes make the decision critical, the ticks are deleted when counted, and it cannot be lowered."""
        case = decided_with_ticks(2)
        client = signed_in(case.writer)
        page = Markup(client.get(case.reasons_url).content.decode())
        self.assertEqual(ticks(), 0, "Once counted, no tick may remain.")
        count = discussion._rows("SELECT ticks, votes_cast FROM public.core_decisiontally WHERE result_uuid=%s", [case.result])[0]
        self.assertEqual((count["ticks"], count["votes_cast"]), (2, 3))
        names = [node["attrs"]["name"] for node in page.select("textarea")]
        self.assertEqual(names, ["decided", "why", "set_aside", "again_if"], "A critical decision asks for four lines.")
        self.assertEqual(client.post(case.reasons_url, form(client, case.reasons_url) | WORDS).status_code, 400,
                         "Two lines are not enough for a critical decision.")
        client.post(case.reasons_url, form(client, case.reasons_url) | FOUR)
        shown = signed_in(case.others[0]).get(case.result_url).content.decode()
        for said in ("Critical decision", FOUR["set_aside"], FOUR["again_if"], "Written for the Board while it had no Chair."):
            self.assertIn(said, shown)
        for change in ("DELETE FROM public.core_decisiontally", "UPDATE public.core_decisiontally SET ticks=0"):
            with self.assertRaises(IntegrityError), transaction.atomic():
                discussion._rows(change)

    def test_the_chair_raises_an_ordinary_decision_and_nobody_else_can(self):
        """With one tick of three the decision is ordinary; whoever does the Chair's part raises it, and the raise cannot be undone."""
        case = decided_with_ticks(1)
        client = signed_in(case.writer)
        page = client.get(case.reasons_url).content.decode()
        self.assertIn("1 of the 3 trustees who voted marked this decision critical, which is not most of them.", page)
        self.assertEqual(signed_in(case.others[0]).post(case.reasons_url, {"act": "raise"}).status_code, 404, "Nobody else may raise it.")
        self.assertEqual(collective_voice.tally(case.result)["how"], None)
        client.post(case.reasons_url, {"act": "raise"})
        self.assertEqual(collective_voice.tally(case.result)["how"], "RAISED")
        with self.assertRaises(IntegrityError), transaction.atomic():
            discussion._rows("DELETE FROM public.core_decisionraise")
        self.assertIn("The person doing the Chair’s part raised it.", client.get(case.reasons_url).content.decode())

    def test_a_tick_from_somebody_who_did_not_vote_is_not_counted(self):
        """Only the ticks of those who answered are counted, so a tick alone can never make a decision critical."""
        case = open_board_vote()
        ballot = cq_reads.vote_status(**case.scope)["ballot"]
        from tests.test_law_acts import add_member
        for outsider in (add_member(case.owner), add_member(case.owner)):
            collective_voice.tick(outsider.pk, ballot)
        result = settle(case.scope, ballot, case.people)["post_uuid"]
        self.assertEqual((collective_voice.tally(result)["how"], collective_voice.tally(result)["ticks"], ticks()), (None, 0, 0))

    def test_further_answers_on_an_ordinary_decision_are_returned(self):
        """A stale thought form gives its further words back rather than saying they were kept."""
        case = decided_with_ticks(1)
        client = signed_in(case.people[0])
        url = reverse("discussion_thought", args=(case.owner.organism_id, case.board.circle_uuid, case.thread))
        before = acts()
        page = client.post(url, {"thought": "My thought", "set_aside": "My further words", "ballot": str(case.ballot)})
        self.assertContains(page, "My further words", status_code=400)
        self.assertEqual((thoughts(), acts()), ([], before))

    def test_a_date_only_thought_is_kept(self):
        """A trustee can give just the optional date to look again without losing it."""
        case = decided_with_ticks(2)
        client = signed_in(case.others[0])
        url = reverse("discussion_thought", args=(case.owner.organism_id, case.board.circle_uuid, case.thread))
        from datetime import timedelta
        from src.intevia.services.clock import database_now
        day = (database_now() + timedelta(days=60)).date()
        client.post(url, {"again_on": day.isoformat(), "ballot": str(case.ballot)})
        self.assertEqual(discussion._rows("SELECT again_on FROM public.core_ballotthought"), [{"again_on": day}])

    def test_the_two_further_answers_reach_the_writer_of_a_critical_decision(self):
        """Somebody who ticked is asked the two further questions, and the writer reads the answers without a name."""
        case = decided_with_ticks(2)
        voter = next(person for person in case.others)
        url = reverse("discussion_thought", args=(case.owner.organism_id, case.board.circle_uuid, case.thread))
        topic = reverse("discussion_topic", args=(case.owner.organism_id, case.board.circle_uuid, case.thread))
        client = signed_in(voter)
        self.assertIn('name="set_aside"', client.get(topic).content.decode())
        client.post(url, {"thought": "", "set_aside": "A year, which would pause the hedgerow work.", "again_if": "", "again_on": ""})
        page = signed_in(case.writer).get(case.reasons_url).content.decode()
        self.assertIn("A year, which would pause the hedgerow work.", page)
        self.assertNotIn(str(voter.credential.username), page)


@override_settings(ALLOWED_HOSTS=["testserver"], PASSWORD_HASHERS=FIXTURE_HASHERS)
class CollectiveVoiceLookAgainTests(TransactionTestCase):
    """Direction 592, box 3: the date to look again."""

    def critical_with_a_date(self):
        from datetime import timedelta
        from src.intevia.services.clock import database_now
        case = decided_with_ticks(2)
        self.day = (database_now() + timedelta(days=30)).date()
        client = signed_in(case.writer)
        client.post(case.reasons_url, form(client, case.reasons_url) | FOUR | {"again_on": self.day.isoformat()})
        case.again_url = reverse("decision_look_again", args=(case.owner.organism_id, case.board.circle_uuid, case.thread, case.result))
        return case

    def later(self, days=31):
        from datetime import timedelta
        from intevia.test_postgresql_backend import clock
        clock.advance(timedelta(days=days))

    def test_the_date_brings_the_decision_back_to_the_chairs_part_and_to_nobody_before_it(self):
        """Before the date Home asks nobody; from the date it asks whoever does the Chair's part, and nobody else."""
        case = self.critical_with_a_date()
        home, link = reverse("shell"), case.result_url + "#look-again"
        self.assertNotIn(link, signed_in(case.writer).get(home).content.decode(), "Nothing is asked before the date.")
        self.later()
        self.assertIn(link, signed_in(case.writer).get(home).content.decode(), "From the date, Home asks the Chair's part.")
        self.assertNotIn(link, signed_in(case.others[0]).get(home).content.decode(), "Home asks nobody else.")
        self.assertEqual(signed_in(case.others[0]).post(case.again_url, {"answer": "NOTHING", "why": "x"}).status_code, 404,
                         "Nobody else may answer.")

    def test_nothing_to_change_is_answered_once_with_its_reason_and_the_request_goes(self):
        """The answer needs its sentence, is recorded once on the path, and Home stops asking."""
        case = self.critical_with_a_date()
        self.later()
        client = signed_in(case.writer)
        client.post(case.again_url, {"answer": "NOTHING", "why": ""})
        self.assertIn("look-again", client.get(reverse("shell")).content.decode(), "An answer without its reason records nothing.")
        client.post(case.again_url, {"answer": "NOTHING", "why": "The contractor's price did not change."})
        client.post(case.again_url, {"answer": "TOPIC"})
        row = discussion._rows("SELECT answer, why, topic_uuid FROM public.core_decisionlookagain")[0]
        self.assertEqual((row["answer"], row["why"], row["topic_uuid"]), ("NOTHING", "The contractor's price did not change.", None),
                         "The first answer stands, and a second changes nothing.")
        self.assertNotIn("look-again", client.get(reverse("shell")).content.decode(), "The request must go when it is answered.")
        client.post(case.reasons_url, form(client, case.reasons_url) | FOUR | {"why": "Corrected.", "again_on": self.day.replace(year=self.day.year + 1).isoformat()})
        self.assertEqual(discussion._rows("SELECT count(*) AS n FROM public.core_decisionlookagain")[0]["n"], 1,
                         "The date brings the decision back once: a correction cannot set another.")
        self.assertEqual(discussion._rows("SELECT count(*) AS n FROM public.core_decisionreasons")[0]["n"], 2, "The correction was recorded.")
        self.assertIn("The contractor&#x27;s price did not change.", client.get(case.result_url).content.decode())

    def test_refused_and_late_look_again_words_are_returned(self):
        """A refused or late look-again answer returns the submitted words without retaining them in the session."""
        case = self.critical_with_a_date()
        self.later()
        client = signed_in(case.writer)
        too_long = "x" * 4100
        refused = client.post(case.again_url, {"answer": "NOTHING", "why": too_long})
        self.assertContains(refused, too_long, status_code=400)
        self.assertNotIn("collective_voice_look_again_typed", client.session)
        client.post(case.again_url, {"answer": "NOTHING", "why": "First answer."})
        late = client.post(case.again_url, {"answer": "NOTHING", "why": "My late words."})
        self.assertContains(late, "My late words.", status_code=400)
        self.assertEqual(collective_voice.look_again(case.result)["why"], "First answer.")
        self.assertNotIn("collective_voice_look_again_typed", client.session)

    def test_a_new_topic_is_started_and_the_old_decision_is_not_reopened(self):
        """Starting a Topic to look again makes a new Topic that links back, and writes no act on the old vote."""
        case = self.critical_with_a_date()
        self.later()
        before = acts()
        client = signed_in(case.writer)
        went = client.post(case.again_url, {"answer": "TOPIC"})
        new = discussion._rows("SELECT topic_uuid FROM public.core_decisionlookagain")[0]["topic_uuid"]
        self.assertRedirects(went, reverse("discussion_topic", args=(case.owner.organism_id, case.board.circle_uuid, new)),
                             fetch_redirect_response=False)
        self.assertEqual(acts(), before, "Looking again must write nothing on the old vote.")
        self.assertIn(case.result_url, client.get(went["Location"]).content.decode(), "The new Topic must link to the old decision.")

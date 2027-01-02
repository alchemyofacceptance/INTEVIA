"""The Organisation Coordinator asks the Board without a seat on it, for one of five prepared votes and nothing else
(direction 334, his rulings AAY and AAZ)."""
import json
from datetime import date
from uuid import uuid4

from django.db import DatabaseError, connection, transaction
from django.test import TransactionTestCase, override_settings
from django.urls import reverse

from core import board_confirmation, board_seats, models
from src.intevia.services import cq, cq_reads, discussion, discussion_posts as posts, first_laws
from src.intevia.services.clock import database_now
from tests import cq_settings_support as ballots
from tests import test_board_confirmation as confirmations
from tests import test_law_acts as law
from tests.test_board_discussion_audience import fixture_membership_state
from tests.test_cq_clarity import elapsed_clarity
from tests.test_the_clerk_opens_the_board import Clerk, REFUSED, seat, text
from tests.test_uc1_office_page import signed_in

ASK, ENDS = board_seats.ASK, date(2031, 1, 5)
STARTED = "The Board's vote is started, with its words written."
POLICY = "A new Management Policy is put to the Board. Read it in the vote below."
OFFICE = {"type": "OFFICE", "place": "CHAIR"}
RULE = json.dumps({"title": "Election of the Chair", "clause": "9.1", "elections": {"9.1": OFFICE | {"body": "GOVERNANCE"}},
                   "recognitions": {"9.1": OFFICE | {"authority": "office:LO_COORDINATOR", "term": "APPOINTMENT_RECORD"}},
                   "vacancies": {"9.1": OFFICE | {"route": "BY_ELECTION", "authority": "GOVERNANCE"}}})
RULE_WORDS = "\n\n".join((
    "The Board elects the Chair.", "Read the office record.", "A nomination needs no second.",
    "Nominations stay open 7 days, unless they are closed sooner.", "The vote is counted by how your organisation votes.",
    "If the leading candidates tie, nobody is elected.", "Your constitution sets no end to the term.",
    "Your constitution asks for no notice of an election.", "If the office falls empty, the Board holds a new election.",
    "A holder appointed before INTEVIA is recorded by an Organisation Coordinator and confirmed by the holder, with the date the term ends."))
NOTHING = REFUSED + (DatabaseError,)


def opened(**more):
    clerk = Clerk(**more)
    clerk.press()
    clerk.org = clerk.lo.organism_id
    clerk.page = reverse("circle_page", args=[clerk.org, clerk.board.circle_uuid])
    return clerk


def place(clerk, person):
    return models.OrganismMembership.objects.get(living_organism=clerk.lo, identity=person).pk


def newcomer(clerk):
    return place(clerk, law.add_member(clerk.lo))


def category(clerk, code="DISCUSSION"):
    return next(row["category_uuid"] for row in discussion.board_categories(**clerk.scope())["categories"] if row["functional_code"] == code)


def ask(clerk, act, member, person=None, **said):
    person = person or clerk.person
    return board_seats.ask_board(person.credential, person, clerk.lo, board_seats._board(clerk.lo), act, member, **said)


def written(clerk):
    """Everything an asking writes: Topics, their acts, votes, subjects and events of the record."""
    return discussion._rows("""SELECT (SELECT count(*) FROM public.core_discthread) AS topics, (SELECT count(*) FROM public.core_discpostact) AS acts,
        (SELECT count(*) FROM public.core_cqact WHERE thread_uuid IS NOT NULL) AS votes, (SELECT count(*) FROM public.core_boardvotesubject) AS subjects,
        (SELECT count(*) FROM public.core_boardconfirmationitem) AS items,
        (SELECT count(*) FROM public.core_livingorganismevent WHERE living_organism_id=%s) AS events""", [clerk.lo.pk])[0]


class Asking:
    """One vote written step by step by the services the pages use, so that any one step can be left out or changed."""

    def __init__(self, clerk, member, person=None, act="fill"):
        self.clerk, self.member, self.person, self.act = clerk, member, person or clerk.person, act
        self.scope, self.thread = clerk.scope(self.person), uuid4()
        self.category = category(clerk)
        self.board = board_seats._board(clerk.lo)
        held = {holder: seat_ for seat_, holder in self.board["held"]}
        self.seat = held.get(member) or next(seat_ for seat_ in self.board["seats"] if seat_ not in held.values())
        self.words = self.say(act)

    def say(self, act):
        name = board_seats._names({self.member})[self.member]
        return board_seats.subject_words(act, name, self.board["seats"].index(self.seat) + 1, len(self.board["seats"]),
                                         ENDS, ENDS, False, "The record sets no term.")

    def topic(self, words=None, **more):
        title, body = words or self.words
        self.opening = posts.start_topic(**({**self.scope, "category_uuid": self.category, "thread_uuid": self.thread, "post_uuid": uuid4(),
                                             "request_uuid": uuid4(), "title": title, "markdown": body, "topic_type": "SUGGESTION"} | more))
        return self

    def subject(self, **more):
        models.BoardVoteSubject.objects.create(**({
            "thread_uuid": self.thread, "living_organism": self.clerk.lo, "act": self.act, "seat_rule_uuid": self.board["rule"].rule_uuid,
            "seat_id": self.seat, "membership_id": self.member, "term_ends_on": ENDS, "words": self.words[1], "started_by": self.person} | more))
        return self

    def forward(self, **more):
        cq.put_forward(**self.scope, thread_uuid=self.thread, version_uuid=self.opening["version"], request_uuid=uuid4(), **more)
        return self


@override_settings(ALLOWED_HOSTS=["testserver"])
class TheCoordinatorAsksTheBoardTests(TransactionTestCase):
    def nothing(self, clerk, act):
        """The act is refused, at once or as its transaction ends, and no row of it is left."""
        before = written(clerk)
        with self.assertRaises(NOTHING) as said:
            with transaction.atomic():
                act()
        self.assertEqual(written(clerk), before)
        return str(said.exception)

    def test_the_page_starts_a_vote_for_a_trustee_and_the_record_names_who_asked(self):
        """By the page's own button. The Topic and the record name the Coordinator and their office, and no seat."""
        clerk = opened()
        member = newcomer(clerk)
        self.assertIn(ASK["fill"], text(clerk.client.get(clerk.page)))
        said = clerk.client.post(reverse("board_seat_offer_make", args=[clerk.org]), {"member": member, "no_term": "yes", "start_vote": "yes"}, follow=True)
        self.assertIn(STARTED, text(said))
        subject = models.BoardVoteSubject.objects.get(living_organism=clerk.lo)
        self.assertEqual((subject.act, subject.membership_id, subject.started_by_id), ("fill", member, clerk.person.pk))
        office = models.ContextualRoleAssignment.objects.get(
            membership__identity=clerk.person, membership__living_organism=clerk.lo, circle__isnull=True, role_definition__code="COORDINATOR")
        source = {"kind": "OFFICE", "route": "BOARD_ASKING", "reference": str(office.assignment_uuid), "organism": str(clerk.org),
                  "circle": None, "thread": str(subject.thread_uuid)}
        acts = discussion._rows("""SELECT a.actor_id,a.authority_source,e.enterer_identity_id AS entered FROM (
              SELECT act_uuid,actor_id,authority_source FROM public.core_discpostact WHERE payload->>'thread'=%s UNION ALL
              SELECT act_uuid,actor_id,authority_source FROM public.core_cqact WHERE thread_uuid=%s) a
            JOIN public.core_livingorganismevent e ON e.event_uuid=a.act_uuid""", [str(subject.thread_uuid), subject.thread_uuid])
        self.assertEqual(acts, [{"actor_id": clerk.person.pk, "authority_source": source, "entered": clerk.person.pk}] * 2)
        name = board_seats.asked_without_a_seat(subject.thread_uuid)
        for reader in (clerk.client, signed_in(clerk.trustees[0])):
            page = text(reader.get(reverse("discussion_topic", args=[clerk.org, clerk.board.circle_uuid, subject.thread_uuid])))
            self.assertIn(f"Asked by {name} as Organisation Coordinator. They had no seat on the Board when they asked.", page)

    def test_the_pages_renew_a_seat_and_change_its_date(self):
        clerk = opened()
        first, second = (place(clerk, one) for one in clerk.trustees[:2])
        shown = text(clerk.client.get(clerk.page))
        self.assertIn(ASK["renew"], shown)
        self.assertIn(ASK["change"], shown)
        for member, act, more in ((first, "renew", {"renew": "yes"}), (second, "change", {})):
            url = reverse("board_seat_term", args=[clerk.org, member])
            page = clerk.client.get(url + ("?renew=yes" if more else ""))
            self.assertIn(ASK[act], text(page))
            said = clerk.client.post(url, {"ask_board": "yes", "term_ends_on": ENDS.isoformat(), "shown": page.context["shown"]} | more, follow=True)
            self.assertIn(STARTED, text(said))
            subject = models.BoardVoteSubject.objects.get(membership_id=member)
            self.assertEqual((subject.act, subject.words.startswith(board_seats.CHANGES)), ("renew", act == "change"))
            self.assertTrue(board_seats.asked_without_a_seat(subject.thread_uuid))

    def test_a_seat_is_not_ended_by_a_person_without_one(self):
        """Not by the page, whose button is not there, not by its address, not by the function, not in the database."""
        clerk = opened()
        member = place(clerk, clerk.trustees[0])
        self.assertNotIn(ASK["end"], text(clerk.client.get(clerk.page)))
        url = reverse("board_seat_end", args=[clerk.org, member])
        self.assertNotIn(ASK["end"], text(clerk.client.get(url)))
        before = written(clerk)
        clerk.client.post(url, {"start_vote": "yes", "last_day": ENDS.isoformat(), "reason": "decision"})
        self.assertIsNone(ask(clerk, "end", member, last_day=ENDS))
        self.assertEqual(written(clerk), before)
        ending = Asking(clerk, member, act="end")
        self.nothing(clerk, lambda: ending.topic().subject(last_day=ENDS, term_ends_on=None).forward())
        # Words that end a seat, under a subject that says it is renewed.
        again = Asking(clerk, member, act="renew")
        self.nothing(clerk, lambda: again.topic(again.say("end")).subject(words=again.say("end")[1]).forward())

    def test_the_whole_vote_by_the_trustees_once_the_deadline_has_passed(self):
        """Nobody marks it prepared. The deadline moves it on, and the trustees carry it."""
        clerk = opened()
        member = newcomer(clerk)
        thread = ask(clerk, "fill", member, no_term=True)
        mine, theirs = (clerk.scope(one) | {"thread_uuid": thread} for one in (clerk.person, clerk.trustees[0]))
        with self.assertRaises(REFUSED):
            cq.mark_prepared(**mine, request_uuid=uuid4())
        page = text(signed_in(clerk.trustees[0]).get(reverse("discussion_topic", args=[clerk.org, clerk.board.circle_uuid, thread])))
        self.assertIn("asked without a seat on the Board. Any trustee can mark it prepared. "
                      "If nobody does, it moves on by itself when the preparation deadline passes.", page)
        for unsaid in ("Its author", "The wording can still change"):
            self.assertNotIn(unsaid, page)
        window, = discussion._rows("SELECT act_uuid AS id FROM public.cq_phases WHERE thread_uuid=%s", [thread])
        with elapsed_clarity(window["id"], response_due=False):
            cq.catch_up(credential=theirs["credential"])
        due, = discussion._rows("SELECT authority_source->>'kind' AS kind FROM public.core_cqact WHERE thread_uuid=%s AND operation='PREPARATION_DUE'", [thread])
        self.assertEqual(due["kind"], "RULE")
        version = cq.phase(**theirs)["version"]
        with self.assertRaises(REFUSED):
            cq.confirm_clarity(**mine, request_uuid=uuid4(), version_uuid=version)
        for person in clerk.trustees:
            cq.confirm_clarity(**(theirs | clerk.scope(person)), request_uuid=uuid4(), version_uuid=version)
        ballot = cq_reads.vote_status(**theirs)["ballot"]
        with self.assertRaises(REFUSED):
            cq.answer(**mine, ballot_uuid=ballot, choice="QUALIFIED", request_uuid=uuid4())
        ballots.settle(theirs, ballot, clerk.trustees)
        carried, = board_seats.decisions(clerk.lo, board_seats._board(clerk.lo), clerk.person, "fill", member)
        self.assertEqual(carried["thread"], thread)
        offer = board_seats.offer_seat(clerk.person, clerk.lo, member, decision=str(carried["result"]), no_term=True)
        self.assertEqual(offer.board_result_uuid, carried["result"])

    def test_the_database_admits_a_policy_an_election_rule_and_the_confirmation(self):
        """The other kinds, by the services the pages call. A Policy's Topic that says something else is refused."""
        entered = []
        clerk = opened(first=lambda lo, person: entered.append(confirmations.BoardConfirmsTests.enter(
            self, lo, dict(credential=person.credential, organism_uuid=lo.organism_id), "Reserves\n\nWe keep three months of spending.")))
        send = dict(credential=clerk.person.credential, organism_uuid=clerk.org, circle_uuid=clerk.board.circle_uuid, category_uuid=category(clerk))
        place_ = (clerk.board.circle_uuid, send["category_uuid"])
        self.assertIn(str(entered[0]), [str(row["binding"]) for row in board_confirmation.waiting(clerk.org)])
        self.assertTrue(board_seats.asked_without_a_seat(board_confirmation.open_vote(clerk.person.credential, clerk.org, place_)))
        policy = dict(law_class="POLICY", content="Reserves\n\nWe keep three months of spending.", family="MANAGEMENT", heading="Adopt: Reserves", markdown=POLICY)
        self.assertTrue(board_seats.asked_without_a_seat(first_laws.send(**send, **policy, key=uuid4())))
        rule = dict(law_class="BYLAW", content=RULE, heading="Adopt: Election of the Chair", markdown=RULE_WORDS)
        self.assertTrue(board_seats.asked_without_a_seat(first_laws.send(**send, **rule, key=uuid4())))
        self.nothing(clerk, lambda: first_laws.send(**send, **(policy | {"markdown": "End Sam Reed's seat."}), key=uuid4()))
        self.nothing(clerk, lambda: first_laws.send(**send, **(policy | {"heading": "End Sam Reed's seat"}), key=uuid4()))
        self.nothing(clerk, lambda: first_laws.send(**send, **(rule | {"content": '{"title": "Our Bylaw", "clause": "1"}'}), key=uuid4()))

    def test_every_question_waits_on_home_for_each_trustee_until_one_has_prepared_it(self):
        """Direction 843: a seat, a renewal, a change of date, a law and the confirmation each stand once under "Waiting for you" for every trustee who may mark them prepared, and for nobody else, until one has."""
        entered = []
        clerk = opened(first=lambda lo, person: entered.append(confirmations.BoardConfirmsTests.enter(
            self, lo, dict(credential=person.credential, organism_uuid=lo.organism_id), "Reserves\n\nWe keep three months of spending.")))
        places = [place(clerk, one) for one in clerk.trustees]
        send = dict(credential=clerk.person.credential, organism_uuid=clerk.org, circle_uuid=clerk.board.circle_uuid, category_uuid=category(clerk))
        asked = [ask(clerk, "fill", newcomer(clerk), no_term=True), ask(clerk, "renew", places[0], no_term=True), ask(clerk, "change", places[1], term_ends_on=ENDS),
                 first_laws.send(**send, law_class="POLICY", content="Reserves\n\nWe keep three months of spending.", family="MANAGEMENT", heading="Adopt: Reserves", markdown=POLICY, key=uuid4()),
                 first_laws.send(**send, law_class="BYLAW", content=RULE, heading="Adopt: Election of the Chair", markdown=RULE_WORDS, key=uuid4()),
                 board_confirmation.open_vote(clerk.person.credential, clerk.org, (clerk.board.circle_uuid, send["category_uuid"]))]
        self.assertTrue(all(board_seats.asked_without_a_seat(one) for one in asked))

        def waits(person, stage="PREPARATION"):
            found = signed_in(person).get("/").context["discussions"]["waiting"]
            return [item["thread_uuid"] for group in found if group["stage"] == stage for item in group["items"]]
        for person in clerk.trustees:
            self.assertEqual(sorted(waits(person), key=str), sorted(asked, key=str), "Each once.")
        self.assertEqual(waits(clerk.person), [])
        self.assertEqual(waits(law.add_member(clerk.lo)), [])
        self.assertIn("Mark it prepared to start Clarity", text(signed_in(clerk.trustees[0]).get("/")))
        cq.mark_prepared(**clerk.scope(clerk.trustees[0]), thread_uuid=asked[0], request_uuid=uuid4())
        for person in clerk.trustees:
            self.assertEqual(sorted(waits(person), key=str), sorted(asked[1:], key=str))
            self.assertEqual(waits(person, "CLARITY"), [asked[0]])
        window, = discussion._rows("SELECT act_uuid AS id FROM public.cq_phases WHERE thread_uuid=%s", [asked[1]])
        with elapsed_clarity(window["id"], response_due=False):
            self.assertNotIn(asked[1], waits(clerk.trustees[0]), "Its Preparation has ended.")

    def listed(self, clerk, asking):
        binding = discussion._rows("SELECT resource_id,version_id FROM public.core_organismlawbinding WHERE organism_id=%s LIMIT 1", [clerk.lo.pk])[0]
        models.BoardConfirmationItem.objects.create(thread_uuid=asking.thread, living_organism=clerk.lo, at=database_now(), **binding)

    def test_the_kind_is_proved_and_not_said(self):
        """A subject that names one kind while the Topic is another, two subjects, somebody else's name, seat, organisation or words."""
        clerk, member = opened(), None
        member, trustee = newcomer(clerk), place(clerk, clerk.trustees[0])
        new = lambda act="fill", who=None: Asking(clerk, who or member, act=act)
        tried = {
            "a renewal's words on a new seat": lambda: (lambda a: a.topic(new("renew", trustee).words).subject().forward())(new()),
            "a new seat's subject with a renewal's words": lambda: (lambda a: a.topic(new("renew", trustee).words).subject(words=new("renew", trustee).words[1]).forward())(new()),
            "a renewal of a person with no seat": lambda: (lambda a: a.topic(a.say("renew")).subject(act="renew", words=a.say("renew")[1]).forward())(new()),
            "another term than the words": lambda: new().topic().subject(term_ends_on=date(2040, 1, 1)).forward(),
            "another person than the words": lambda: new().topic().subject(membership_id=newcomer(clerk)).forward(),
            "started by somebody else": lambda: new().topic().subject(started_by=clerk.trustees[0]).forward(),
            "a seat and a list to confirm in one": lambda: self.listed(clerk, new().topic().subject().forward()),
            "a word added": lambda: (lambda a: a.topic((a.words[0], a.words[1] + " And more.")).subject(words=a.words[1] + " And more.").forward())(new()),
        }
        for name, act in tried.items():
            with self.subTest(name):
                self.assertIn("DISC_COMPLETE", self.nothing(clerk, act), "Refused by the proof, as the transaction ends.")
        with transaction.atomic():
            new().topic().subject().forward()  # The same steps, unchanged, are admitted.

    def test_a_topic_alone_or_without_its_vote_writes_nothing(self):
        clerk = opened()
        member = newcomer(clerk)
        new = lambda: Asking(clerk, member)
        for name, act in {"an ordinary suggestion": lambda: new().topic(("Mine", "Mine")), "with no subject": lambda: new().topic().forward(),
                          "not put forward": lambda: new().topic().subject()}.items():
            with self.subTest(name):
                self.nothing(clerk, act)

        def two():
            new().topic().subject().forward()
            new().topic(("Mine", "Mine"))
        self.nothing(clerk, two)

        def two_forward():
            new().topic().subject().forward()
            new().topic(("Mine", "Mine")).forward()
        self.nothing(clerk, two_forward)

        def in_two_parts():
            left = new().topic()
            left.subject()
        self.nothing(clerk, in_two_parts)
        with transaction.atomic():
            new().topic().subject().forward()
        self.assertEqual(models.BoardVoteSubject.objects.filter(living_organism=clerk.lo).count(), 1, "The whole of it, in one act, is written.")

    def test_nothing_else_opens(self):
        """In the same transaction and after it, by the services and straight at the database's own two functions."""
        clerk = opened()
        member = newcomer(clerk)
        asking = Asking(clerk, member)
        with transaction.atomic():
            asking.topic().subject().forward()
        mine = asking.scope | {"thread_uuid": asking.thread}
        new = lambda: dict(category_uuid=asking.category, request_uuid=uuid4())
        version = asking.opening["version"]
        theirs = clerk.scope(clerk.trustees[0])
        ordinary = {"thread_uuid": uuid4()}
        with transaction.atomic():
            other = posts.start_topic(**theirs, **ordinary, **new(), post_uuid=uuid4(), title="Theirs", markdown="Theirs", topic_type="SUGGESTION")
        acts = {
            "answer it": lambda: posts.reply(**mine, **new(), post_uuid=uuid4(), markdown="Mine"),
            "answer another": lambda: posts.reply(**(mine | ordinary), **new(), post_uuid=uuid4(), markdown="Mine"),
            "edit it": lambda: posts.edit_post(**mine, **new(), post_uuid=asking.opening["post"], predecessor=version, markdown="Mine"),
            "hide it": lambda: posts.moderate_thread(**mine, **new(), operation="CLOSE"),
            "pin it": lambda: posts.moderate_thread(**mine, **new(), operation="PIN"),
            "put it forward again": lambda: cq.put_forward(**mine, version_uuid=version, request_uuid=uuid4()),
            "put another forward": lambda: cq.put_forward(**(mine | ordinary), version_uuid=other["version"], request_uuid=uuid4()),
            "mark it prepared": lambda: cq.mark_prepared(**mine, request_uuid=uuid4()),
            "withdraw it": lambda: cq.withdraw(**mine, request_uuid=uuid4()),
            "declare a conflict": lambda: cq.declare_conflict(**mine, basis="Mine", request_uuid=uuid4()),
            "a question for the Board": lambda: Asking(clerk, member).topic(topic_type="QUESTION").subject().forward(),
            "another category": lambda: Asking(clerk, member).topic(category_uuid=category(clerk, "ANNOUNCEMENTS")).subject().forward(),
            "a category of their own": lambda: discussion.create_category(**asking.scope, category_uuid=uuid4(), name="Ours", description="", order=5,
                                                                          access="MEMBERS", request_uuid=uuid4()),
        }
        for name, act in acts.items():
            with self.subTest(name):
                self.nothing(clerk, act)

            def after_a_vote():
                Asking(clerk, member).topic().subject().forward()
                act()
            with self.subTest(name + ", beside a vote of theirs"):
                self.nothing(clerk, after_a_vote)
        self.straight(clerk, asking)

    def straight(self, clerk, asking):
        """disc_board_asking is asked for every operation there is: it answers for a START and an INITIATE in its own act alone."""
        board, = discussion._rows("SELECT board_uuid AS id FROM public.core_discboard WHERE circle_id=%s", [clerk.board.pk])
        payload = lambda op: ('{"operation":"%s","type":"SUGGESTION","board":"%s","category":"%s","thread":"%s","post":"%s","request":"%s"}'
                              % (op, board["id"], asking.category, asking.thread, asking.opening["post"], asking.opening["act"]))
        source = "SELECT public.discp_source(%s::jsonb,%s,public.intevia_clock_statement()) AS said"
        for op in ("START", "REPLY", "EDIT", "HIDE", "RESTORE", "PIN", "UNPIN", "CLOSE", "REOPEN"):
            with self.subTest(op):
                self.assertIsNone(discussion._rows(source, [payload(op), clerk.person.pk])[0]["said"])
        for op in ("INITIATE", "PREPARED", "PROCEED", "EXTEND", "CLOSE", "WITHDRAW", "CONFIRM", "QUESTION", "CONFLICT", "ANSWER", "OPEN_VOTE"):
            with self.subTest(op), self.assertRaises(DatabaseError), transaction.atomic():
                discussion._rows("SELECT public.cq_source(%s,%s,%s,%s,%s,public.intevia_clock_statement()) AS said",
                                 [clerk.lo.pk, board["id"], asking.thread, op, clerk.person.pk])
        with self.assertRaises(DatabaseError), transaction.atomic(), connection.cursor() as cursor:
            cursor.execute("INSERT INTO public.core_discpostact(act_uuid,board_uuid,operation,actor_id,actor_epoch,authority_source,payload,fingerprint,received_at) "
                           "SELECT gen_random_uuid(),board_uuid,'REPLY',actor_id,actor_epoch,authority_source,payload,fingerprint,public.intevia_clock_statement() "
                           "FROM public.core_discpostact WHERE act_uuid=%s", [asking.opening["act"]])

    def test_only_the_coordinator_of_this_organisation_and_while_the_office_is_in_force(self):
        """An office that ended a moment before, another organisation's Coordinator on either Board, a member, a Board not open."""
        clerk, other = opened(second=True), opened()
        member = newcomer(clerk)
        clerk.end_first()
        self.assertFalse(board_seats.may_ask(clerk.lo, board_seats._board(clerk.lo), clerk.person, "fill"))
        self.assertNotIn(ASK["fill"], text(clerk.client.get(clerk.page)))
        for name, person in {"an office ended a moment before": clerk.person, "another organisation's": other.person,
                             "a member": law.add_member(clerk.lo)}.items():
            with self.subTest(name):
                self.assertIsNone(ask(clerk, "fill", member, person, no_term=True))
                scope = clerk.scope(person)

                def straight(person=person, scope=scope):
                    one = Asking(clerk, member)
                    one.person, one.scope = person, scope
                    one.topic().subject().forward()
                self.nothing(clerk, straight)
        self.assertTrue(ask(clerk, "fill", member, clerk.second, no_term=True), "The Coordinator in office asks.")
        closed = Clerk()
        self.assertIsNone(ask(closed, "fill", newcomer(closed), no_term=True))

    def test_a_suspended_or_restricted_coordinator_asks_nothing(self):
        for state in (models.OrganismMembership.State.SUSPENDED, models.OrganismMembership.State.RESTRICTED):
            with self.subTest(state):
                clerk = opened(second=True)
                asking = Asking(clerk, newcomer(clerk))
                fixture_membership_state(clerk.lo, clerk.person, clerk.second, state)
                asking.person, asking.scope = clerk.second, clerk.scope(clerk.second)
                self.assertFalse(board_seats.may_ask(clerk.lo, board_seats._board(clerk.lo), clerk.second, "fill"))
                self.nothing(clerk, lambda: asking.topic().subject().forward())

    def test_a_coordinator_with_a_seat_asks_as_before(self):
        """Their record reads as every trustee's does, the way to an ending is there, and the Topic adds no line."""
        seated = Clerk()
        newcomer(seated)
        seat(seated.lo, seated.client, seated.person)
        seated.press()
        seated.org = seated.lo.organism_id
        page = text(seated.client.get(reverse("circle_page", args=[seated.org, seated.board.circle_uuid])))
        for words in (ASK["fill"], ASK["renew"], ASK["change"], board_seats.HOW_IT_ENDS):
            self.assertIn(words, page)
        thread = ask(seated, "end", place(seated, seated.trustees[0]), last_day=ENDS)
        source, = discussion._rows("SELECT authority_source AS said FROM public.core_discpostact WHERE payload->>'thread'=%s", [str(thread)])
        self.assertEqual(source["said"], {"kind": "MEMBER", "reference": seated.person.pk, "state": "ACTIVE", "rule": "HG:DISC1:D2:20261106"})
        self.assertIsNone(board_seats.asked_without_a_seat(thread))

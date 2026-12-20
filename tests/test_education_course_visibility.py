"""Witness the Circle decision and the independent Course, subscription and Library gates."""

from unittest.mock import patch
from uuid import uuid4

from django.db import connection
from django.test import TransactionTestCase

from core import models
from src.intevia.services import circle_commands, cq, cq_reads, discussion
from src.intevia.services import education_release_reads as reader
from src.intevia.services.education_releases import Reading, revise_collection, seal_release
from src.intevia.services.education_sessions import SessionSource, record_session
from tests import cq_settings_support as motions
from tests import test_cq_clarity as clarity
from tests import test_cq_decisions as decisions
from tests import test_education_visibility_coordinator as coordinator
from tests import test_education_curriculum as curriculum
from tests import test_education_releases as releases
from tests import test_education_sessions as sessions
from tests import test_law_acts as fixtures
from tests import test_library_document_publication as publishing
from tests import test_library_document_reads as reads
from tests.circle_reason_support import REASON


class VisibilityTests(TransactionTestCase):
    topic = decisions.CQDecisionTests.topic
    configure = motions.configure
    facts = decisions.CQDecisionTests.facts
    refused = decisions.CQDecisionTests.refused
    cast = decisions.CQDecisionTests.cast
    command = sessions.SessionTests.command
    common = releases.ReleaseTests.common

    def prepare(self, beta, *, clarity_stage=False, restart=False):
        self.lo, self.actor, self.general = decisions.CQDecisionTests.owner(self, beta=beta)
        self.owner = curriculum.circle(self.lo, self.actor)
        self.teaching = curriculum.grant(self.lo, self.actor, self.owner)
        self.local = self.general | {"circle_uuid": self.owner.circle_uuid}
        settings = {"enabled": True} if clarity_stage else {"enabled": True, "clarity_stage": False}
        if restart:
            settings.update(low_turnout="NEW_CQ", quorum_form="ABSOLUTE", quorum_value=5)
        self.configure(self.general, settings)
        self.assertEqual(reader.entitlement_effective(self.lo.organism_id, "COURSE_MEMBER_VISIBILITY"),
                         beta, "The derived feature must distinguish free access from complimentary Beta.")
        self.assertEqual(cq.circle_course_visibility(**self.local), {"version": None, "choice": "OFF"},
                         "A Circle without a decision must start private.")

    def propose(self, scope, choice="ON", previous=None, outsider=None):
        proposal = cq.circle_course_visibility_attachment(
            organism_uuid=self.lo.organism_id, circle_uuid=self.owner.circle_uuid,
            predecessor=previous, choice=choice)
        journey, _, post = self.topic(scope, title="Choose Course visibility", markdown=proposal["text"])
        if outsider is not None:
            with self.assertRaises(discussion.DiscussionUnavailable, msg="A non-participant initiated the vote."):
                cq.put_forward(**(journey | {"credential": outsider.credential}), request_uuid=uuid4(),
                               version_uuid=post["version"], attachment=proposal)
        cq.put_forward(**journey, request_uuid=uuid4(), version_uuid=post["version"], attachment=proposal)
        return journey, post["version"]

    def test_refusals(self):
        """U7-VIS-01. Neither the organisation board nor an unentitled Circle may enable visibility."""
        self.prepare(False)
        for scope, code in ((self.general, "CQ_BODY"), (self.local, "CQ_COURSE_SUBSCRIBER")):
            with self.assertRaises(cq.CQRefused, msg="An invalid visibility motion advanced.") as error:
                self.propose(scope)
            self.assertEqual(error.exception.code, code, "An unrelated refusal masked the decision boundary.")
        self.assertIsNone(cq.circle_course_visibility(**self.local)["version"], "Refusal created a version.")

    def voters(self):
        voters = [self.actor, fixtures.add_member(self.lo), fixtures.add_member(self.lo)]
        for voter in voters[1:]:
            member = models.OrganismMembership.objects.get(living_organism=self.lo, identity=voter)
            request = circle_commands.request_place(
                **(self.local | {"credential": voter.credential}), membership_uuid=member.membership_uuid,
                request_uuid=uuid4(), join_message=REASON, consent="Serve on the study Circle")
            circle_commands.admit(**self.local, request_uuid=request.request_uuid)
        return voters

    def material(self, private):
        self.placement, definition = curriculum.placed_course(self.lo, self.actor, self.owner)
        self.identity = uuid4()
        self.words = SessionSource("Title", "Aim", "Words", "First", "Notes", "Sources", "none")
        save = record_session(**self.command())
        draft = record_session(**self.command(session_uuid=uuid4()))
        visible = reads._publish(publishing._args(self.lo, self.actor)).document_key
        revision = revise_collection(**self.common(), readings=(
            Reading(private, "REQUIRED"), Reading(visible, "RECOMMENDED")))
        # Seed an earlier release with an inaccessible source. Restore checks before any read.
        with patch("src.intevia.services.education_session_commands._check_readings"):
            seal = seal_release(**self.common(), definition_id=definition.pk,
                                collection=revision.reference, versions=(save.reference,))
        return dict(course=self.placement.course.course_id, release=seal.reference), draft.reference, visible

    def test_member_display(self):
        """U7-VIS-02. A carried Beta decision shows only the release and admitted readings until access lapses."""
        self.prepare(True)
        viewer = fixtures.add_member(self.lo)
        other, stranger = fixtures.ordinary_birth()
        private = reads._publish(publishing._args(other, stranger)).document_key
        lookup, draft, visible = self.material(private)
        member = dict(lookup, credential=viewer.credential)
        inside = dict(lookup, credential=self.actor.credential)
        self.assertIsNotNone(reader.read_release(**inside), "The owning Circle lost the Release.")
        self.assertIsNone(reader.read_release(**member), "The default exposed a Course outside its Circle.")
        initial = cq.decide_course_visibility(**self.local, request_uuid=uuid4(), predecessor=None,
                                              choice="ON", reason="Start with the Coordinator")
        baseline = cq.decide_course_visibility(**self.local, request_uuid=uuid4(), predecessor=initial,
                                               choice="OFF", reason="Return to private before expansion")
        voters = self.voters()
        with self.assertRaises(discussion.DiscussionUnavailable, msg="An outsider read the Circle decision."):
            cq.circle_course_visibility(**(self.local | {"credential": viewer.credential}))
        with self.assertRaises(cq.CQRefused, msg="A participant acted without office.") as denied:
            cq.decide_course_visibility(**(self.local | {"credential": voters[1].credential}),
                                        request_uuid=uuid4(), predecessor=baseline,
                                        choice="ON", reason="Share our teaching")
        self.assertEqual(denied.exception.code, "CQ_COURSE_OFFICE", "The office refusal was masked.")
        with self.assertRaises(cq.CQRefused, msg="The Coordinator bypassed three eligible voters.") as error:
            cq.decide_course_visibility(**self.local, request_uuid=uuid4(), predecessor=baseline,
                                        choice="ON", reason="Share our teaching")
        self.assertEqual(error.exception.code, "CQ_COURSE_VOTE", "The voter threshold did not decide.")
        journey, word = self.propose(self.local, previous=baseline, outsider=viewer)
        ballot = motions.open_motion(journey, word, voters)
        self.assertIsNone(reader.read_release(**member), "Opening the vote granted access.")
        result = motions.settle(journey, ballot, voters)
        self.assertEqual(result["disposition"], "APPLIED", "A carried vote did not take effect.")
        effect = cq_reads.implementation_record(**journey, result_uuid=result["post_uuid"])["effect"]
        self.assertEqual((effect["domain"], effect["authority_source"]["result_post"]),
                         ("CIRCLE_COURSE_VISIBILITY", str(result["post_uuid"])), "The deciding vote was lost.")
        current = cq.circle_course_visibility(**self.local)
        self.assertEqual(current["version"], effect["implementation"], "The implementation is the local version.")
        self.assertEqual(current["choice"], "ON", "The Circle choice was lost.")
        self.assertIsNone(cq.settings(**self.local)["local_version"], "The decision altered reporting.")
        shown = reader.read_release(**member)
        self.assertIsNotNone(shown, "An active member could not see a released Course.")
        self.assertEqual([item["document"] for item in shown["readings"]], [visible],
                         "The member must see only the admitted reading.")
        self.assertNotIn(str(private), repr(shown), "A private document key escaped.")
        with patch.object(reader, "admitted_document_links", return_value=set()) as denied:
            redacted = reader.read_release(**member)
            self.assertIsNotNone(redacted, "A Library refusal hid the Course.")
            self.assertEqual(redacted["readings"], (), "A local Library refusal was ignored.")
            denied.assert_called_once_with({(visible, None)}, credential=viewer.credential)
        self.assertIsNone(reader.read_session(**member, version=draft), "An unsealed Session escaped.")
        self.assertIsNone(reader.read_release(**lookup, credential=stranger.credential),
                          "Membership of a different organisation granted access.")
        # As in DISC1-04, project a lapse, leaving the stored grant and decision intact.
        with patch.object(reader, "entitlement_effective", return_value=False) as entitlement:
            self.assertIsNone(reader.read_release(**member), "Lapse left the Course visible to members.")
            self.assertEqual(entitlement.call_args.args, (self.lo.organism_id, "COURSE_MEMBER_VISIBILITY"),
                             "The display gate used another organisation or capability.")
            self.assertIsNotNone(reader.read_release(**inside), "Lapse locked out the owning Circle.")
        self.assertEqual(reader.read_release(**member), shown, "Restored entitlement lost the decision.")
        with self.assertRaises(cq.CQRefused, msg="A stale decision displaced the current one.") as error:
            self.propose(self.local, "OFF")
        self.assertEqual(error.exception.code, "CQ_COURSE_STALE", "The wrong rule refused the stale change.")
        self.assertEqual(str(error.exception), "Course visibility has changed. Check the current setting and try again.",
                         "The refusal described a different setting.")

        change, wording = self.propose(self.local, "OFF", current["version"])
        closing = motions.open_motion(change, wording, voters)
        decision = motions.settle(change, closing, voters)
        self.assertEqual(decision["disposition"], "APPLIED", "The carried Off decision was not applied.")
        self.assertEqual(cq.circle_course_visibility(**self.local)["choice"], "OFF", "Off was not recorded.")
        self.assertIsNone(reader.read_release(**member), "Off left the Course visible to other members.")
        self.assertIsNotNone(reader.read_release(**inside), "Off hid the Course from its owning Circle.")

    test_member_display.ISOLATION_FULL_CAPTURE = True

    def attempt(self, people, *, decide=False, conflict=1):
        journey, wording = self.propose(self.local)
        ballot = motions.open_motion(journey, wording, people)
        if decide:
            result = motions.settle(journey, ballot, people, ["QUALIFIED", "NOT_QUALIFIED", "NOT_QUALIFIED"])
            self.assertEqual(result["count"]["kind"], "NOT_QUALIFIED_VOTE", "A real defeat was needed.")
        else:
            cq.declare_conflict(**(journey | {"credential": people[conflict].credential}),
                                request_uuid=uuid4(), basis="I supply the proposed materials.")
            result = cq_reads.vote_status(**journey, ballot_uuid=ballot)["result"]
            self.assertEqual((result["count"]["kind"], result["count"]["eligible"]),
                             ("NO_DECISION_FEWER_THAN_THREE", 2), "The conflict must leave two voters.")
        return result["post_uuid"]

    def fallback(self, first, second, **changes):
        args = dict(self.local, request_uuid=uuid4(), predecessor=None, choice="ON",
                    reason="Share this term with our members", first_result=first, repeat_result=second)
        return cq.decide_course_visibility(**(args | changes))

    def test_two_shortfalls(self):
        """U7-VIS-06. A conflict twice leaves two of three, so only the Coordinator can cite both results and decide."""
        self.prepare(True)
        people = self.voters()
        first = self.attempt(people)
        self.assertEqual(self.facts(first)["facts"]["visibility_next"], "REPEAT_VOTE", "Repeat the motion first.")
        with self.assertRaises(cq.CQRefused, msg="One shortfall authorised a decision.") as premature:
            self.fallback(first, first)
        self.assertEqual(premature.exception.code, "CQ_COURSE_RESULTS", "Missing second result was overlooked.")
        second = self.attempt(people)
        self.assertEqual(self.facts(second)["facts"]["visibility_next"], "CIRCLE_COORDINATOR",
                         "A second shortfall did not pass the decision to the Coordinator.")
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT i.facts->>'repeat_of' FROM public.core_cqact i
                JOIN public.core_cqact r ON r.thread_uuid=i.thread_uuid
                WHERE i.operation='INITIATE' AND r.act_uuid=%s
            """, [second])
            self.assertEqual(cursor.fetchone(), (str(first),), "The repeat lost the original vote.")
        with self.assertRaises(cq.CQRefused, msg="A third motion displaced the handover.") as third:
            self.propose(self.local)
        self.assertEqual(third.exception.code, "CQ_COURSE_HANDOVER", "The handover must block another motion.")
        with self.assertRaises(cq.CQRefused, msg="A member acted without office.") as denied:
            self.fallback(first, second, credential=people[2].credential)
        self.assertEqual(denied.exception.code, "CQ_COURSE_OFFICE", "Office must be checked.")
        with self.assertRaises(cq.CQRefused, msg="Swapped votes gave authority.") as wrong:
            self.fallback(second, first)
        self.assertEqual(wrong.exception.code, "CQ_COURSE_RESULTS", "Check the order of the votes.")
        key = uuid4()
        act = self.fallback(first, second, request_uuid=key)
        self.assertEqual(self.fallback(first, second, request_uuid=key), act, "A retry created a second decision.")
        self.assertEqual(cq.circle_course_visibility(**self.local), {"version": act, "choice": "ON"},
                         "The decision did not join the Circle chain.")
        facts = self.facts(act)["facts"]
        basis = facts["authority"]
        self.assertEqual((basis["basis"], basis["first_result"], basis["repeat_result"],
                          facts["domain_plan"]["reason"]),
                         ("TWO_UNDECIDED", str(first), str(second), "Share this term with our members"),
                         "The decision lost its basis, votes or reason.")

    def test_decided_repeat(self):
        """U7-VIS-07. A lost repeat resolves the question even though the visibility version did not move."""
        self.prepare(True)
        people = self.voters()
        first = self.attempt(people)
        second = self.attempt(people, decide=True)
        with self.assertRaises(cq.CQRefused, msg="The Coordinator overrode a lost vote.") as refused:
            self.fallback(first, second)
        self.assertEqual(refused.exception.code, "CQ_COURSE_RESULTS", "A defeat is a decision.")
        self.assertEqual(cq.circle_course_visibility(**self.local), {"version": None, "choice": "OFF"},
                         "A defeated change created a version.")

    test_two_shortfalls.ISOLATION_FULL_CAPTURE = True
    test_decided_repeat.ISOLATION_FULL_CAPTURE = True

    def test_conflict_and_vacancy(self):
        """U7-VIS-08. Neither a conflicted Coordinator nor a participant during a vacancy may take the handover."""
        self.prepare(True)
        people = self.voters()
        first = self.attempt(people, conflict=0)
        second = self.attempt(people)
        with self.assertRaises(cq.CQRefused, msg="The Coordinator ignored their own conflict.") as blocked:
            self.fallback(first, second)
        self.assertEqual(blocked.exception.code, "CQ_COURSE_RESULTS", "The first vote's conflict was ignored.")
        place = models.CircleParticipation.objects.get(circle=self.owner, membership__identity=self.actor)
        circle_commands.leave(**self.local, participation_uuid=place.participation_uuid,
                              request_uuid=uuid4(), confirmed=True)
        remaining = self.local | {"credential": people[2].credential}
        self.assertEqual(circle_commands.operating_status(**remaining), "WITHOUT_COORDINATOR",
                         "The Circle must actually have a vacant office.")
        with self.assertRaises(cq.CQRefused, msg="A member decided during vacancy.") as vacant:
            self.fallback(first, second, credential=people[2].credential)
        self.assertEqual(vacant.exception.code, "CQ_COURSE_OFFICE", "Vacancy must pause the decision.")
        self.assertIsNone(cq.circle_course_visibility(**remaining)["version"], "A refused act moved the setting.")

    def test_abandoned_repeat(self):
        """U7-VIS-09. A withdrawn repeat preserves the first shortfall and the Coordinator may keep Off after lapse."""
        self.prepare(True)
        people = self.voters()
        first = self.attempt(people)
        abandoned, _ = self.propose(self.local)
        with self.assertRaises(cq.CQRefused, msg="Two votes on the same setting were open.") as pending:
            self.propose(self.local)
        self.assertEqual(pending.exception.code, "CQ_COURSE_PENDING", "The live motion was overlooked.")
        cq.withdraw(**abandoned, request_uuid=uuid4())
        second = self.attempt(people)
        with coordinator.without_visibility():
            with self.assertRaises(cq.CQRefused, msg="Fallback bypassed the lapsed grant.") as blocked:
                self.fallback(first, second)
            self.assertEqual(blocked.exception.code, "CQ_COURSE_SUBSCRIBER", "The original shortfall was lost.")
            reason = "Keep the current audience while we review the materials."
            act = self.fallback(first, second, choice="OFF", reason=reason)
        facts = self.facts(act)["facts"]
        self.assertEqual((facts["authority"]["first_result"], facts["authority"]["repeat_result"]),
                         (str(first), str(second)), "The handover did not cite the two actual results.")
        self.assertEqual((facts["domain_plan"]["previous_choice"], facts["domain_plan"]["reason"]),
                         ("OFF", reason), "The decision to stay private lost its reason.")
        self.assertEqual(cq.circle_course_visibility(**self.local), {"version": act, "choice": "OFF"},
                         "Keeping the current setting did not record the decision.")

    def test_insufficient_participation(self):
        """U7-VIS-10. An unanswered ballot counts once even after the next motion closes without a vote."""
        self.prepare(True, clarity_stage=True)
        people = self.voters()
        journey, wording = self.propose(self.local)
        cq.mark_prepared(**journey, request_uuid=uuid4())
        for member in motions.response_members(journey["thread_uuid"], people[:-1]):
            cq.confirm_clarity(**(journey | {"credential": member.credential}),
                               request_uuid=uuid4(), version_uuid=wording)
        with clarity.due_at_phase_start():
            ballot = motions.confirm_last(journey, people[-1])
        cq.catch_up(credential=self.actor.credential)
        result = cq_reads.vote_status(**journey, ballot_uuid=ballot)["result"]
        self.assertEqual(result["count"]["kind"], "NOT_QUALIFIED_INSUFFICIENT_PARTICIPATION",
                         "The ballot must close for insufficient participation.")
        first = result["post_uuid"]
        self.assertEqual(self.facts(first)["facts"]["visibility_next"], "REPEAT_VOTE",
                         "No participation must lead to a repeat.")
        repeat, _ = self.propose(self.local)
        with connection.cursor() as cursor:
            cursor.execute("SELECT facts->>'repeat_of' FROM public.core_cqact "
                           "WHERE operation='INITIATE' AND thread_uuid=%s", [repeat["thread_uuid"]])
            self.assertEqual(cursor.fetchone(), (str(first),), "The repeat did not cite the expired ballot result.")

        window = cq.mark_prepared(**repeat, request_uuid=uuid4())
        with clarity.elapsed_clarity(window, response_due=False):
            cq.close_without_vote(**repeat, request_uuid=uuid4())
        successor, _ = self.propose(self.local)
        with connection.cursor() as cursor:
            cursor.execute("SELECT facts->>'repeat_of' FROM public.core_cqact "
                           "WHERE operation='INITIATE' AND thread_uuid=%s", [successor["thread_uuid"]])
            self.assertEqual(cursor.fetchone(), (str(first),), "Closing the repeat erased the first shortfall.")

    def test_restart(self):
        """U7-VIS-12. Neither withdrawal nor closure can interrupt a restart or displace either handover result."""
        self.prepare(True, restart=True)
        people = self.voters()
        journey, wording = self.propose(self.local)
        ballot = motions.open_motion(journey, wording, people)
        for person in people:
            self.cast(journey, ballot, person)
        prior = cq_reads.vote_status(**journey, ballot_uuid=ballot)["result"]
        self.assertTrue(prior["restarted"], "A floor of five with three voters must trigger a second ballot.")
        first = prior["post_uuid"]
        second = cq_reads.vote_status(**journey)["ballot"]
        self.assertNotEqual(second, ballot, "The first ballot remained open.")
        self.assertEqual(self.facts(second)["facts"]["previous_result"], str(first),
                         "The automatic restart did not cite the first ballot's result.")
        for command, code in ((cq.withdraw, "CQ_WITHDRAW_PHASE"), (cq.close_without_vote, "CQ_CLARITY_PERIOD")):
            with self.assertRaises(cq.CQRefused, msg="A live second ballot was abandoned.") as blocked:
                command(**journey, request_uuid=uuid4())
            self.assertEqual(blocked.exception.code, code, "An unrelated refusal masked the voting phase.")
            self.assertEqual(cq_reads.vote_status(**journey)["ballot"], second,
                             "The refused act changed the live restart.")
        for person in people:
            self.cast(journey, second, person)
        last = cq_reads.vote_status(**journey, ballot_uuid=second)["result"]["post_uuid"]
        self.assertEqual(self.facts(last)["facts"]["visibility_next"], "CIRCLE_COORDINATOR",
                         "The second shortfall did not complete the same-thread pair.")
        decision = self.fallback(first, last)
        basis = self.facts(decision)["facts"]["authority"]
        self.assertEqual((basis["basis"], basis["first_result"], basis["repeat_result"]),
                         ("TWO_UNDECIDED", str(first), str(last)), "The restart lost its ordered handover pair.")
        self.assertEqual(cq.circle_course_visibility(**self.local)["version"], decision,
                         "The Coordinator could not cite both results from one thread.")

    test_restart.ISOLATION_FULL_CAPTURE = True
    test_conflict_and_vacancy.ISOLATION_FULL_CAPTURE = True
    test_abandoned_repeat.ISOLATION_FULL_CAPTURE = True
    test_insufficient_participation.ISOLATION_FULL_CAPTURE = True

    def test_close_after_repeat(self):
        """U7-VIS-13. CLOSE after SETTLE or NO_BALLOT is refused and the Coordinator retains both results."""
        self.prepare(True, clarity_stage=True)
        people = self.voters()
        previous = None
        for choice, terminal in (("ON", "SETTLE"), ("OFF", "NO_BALLOT")):
            with self.subTest(repeat=terminal):
                results = []
                for operation in ("SETTLE", terminal):
                    journey, wording = self.propose(self.local, choice, previous)
                    window = cq.mark_prepared(**journey, request_uuid=uuid4())
                    if operation == "NO_BALLOT":
                        cq.declare_conflict(**(journey | {"credential": people[-1].credential}),
                                            basis="I supply these materials.", request_uuid=uuid4())
                    for member in motions.response_members(journey["thread_uuid"], people[:-1]):
                        cq.confirm_clarity(**(journey | {"credential": member.credential}),
                                           version_uuid=wording, request_uuid=uuid4())
                    if operation == "SETTLE":
                        with clarity.due_at_phase_start():
                            motions.confirm_last(journey, people[-1])
                        cq.catch_up(credential=self.actor.credential)
                        kind = "NOT_QUALIFIED_INSUFFICIENT_PARTICIPATION"
                    else:
                        with clarity.elapsed_clarity(window, response_due=True):
                            cq.catch_up(credential=self.actor.credential)
                        kind = "NO_DECISION_FEWER_THAN_THREE"
                    with connection.cursor() as cursor:
                        cursor.execute("""
                            SELECT a.act_uuid, a.operation, a.facts#>>'{count,kind}', a.facts->>'visibility_next'
                            FROM public.cq_phases h JOIN public.core_cqact a ON a.act_uuid=h.act_uuid
                            WHERE h.thread_uuid=%s AND h.phase='RESULT'
                        """, [journey["thread_uuid"]])
                        row = cursor.fetchone()
                    self.assertIsNotNone(row, "The motion must have reached a result before testing CLOSE.")
                    step = "CIRCLE_COORDINATOR" if results else "REPEAT_VOTE"
                    self.assertEqual(row[1:], (operation, kind, step), "The wrong result led to the handover.")
                    results.append(row[0])
                with self.assertRaises(cq.CQRefused, msg="The Coordinator closed a completed repeat.") as error:
                    cq.close_without_vote(**journey, request_uuid=uuid4())
                self.assertEqual(error.exception.code, "CQ_CLARITY_PERIOD",
                                 "An unrelated refusal masked the completed phase.")
                previous = self.fallback(*results, predecessor=previous, choice=choice,
                                         reason="Record the audience after two shortfalls.")
                authority = self.facts(previous)["facts"]["authority"]
                self.assertEqual((authority["basis"], authority["first_result"], authority["repeat_result"]),
                                 ("TWO_UNDECIDED", str(results[0]), str(results[1])),
                                 "The refused CLOSE changed the Coordinator's handover pair.")

    test_close_after_repeat.ISOLATION_FULL_CAPTURE = True

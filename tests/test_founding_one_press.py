"""Birthing takes one press at a time for one organisation: two real sessions, each on its own connection."""

import threading
from datetime import date
from html import unescape
from unittest import mock
from uuid import uuid4

from django.db import connections
from django.test import TransactionTestCase, override_settings
from django.urls import reverse

from core import models, one_press
from core.founding import answers, birth, drafts, germinate, press, progress
from tests import second_step_support
from tests.test_founding_birth import joining, plan_terms
from tests.test_founding_conceive import PASSWORD, founder_with_terms
from tests.test_founding_germinate import germinating
from tests.test_uc1_office_page import signed_in

WITH_BOARD = dict(act="germinate", constitution="yes", agreed="BOARD", title="Trust deed", date="2019-03-04", board="yes", on_board="yes",
                  smallest="3", seats="5")
WITHOUT = dict(act="germinate", constitution="no", votes="no")


class Pause:
    """Stops one thread at a patched call, after its press has taken the hold and made its checks."""

    def __init__(self, target):
        self.target, self.thread = target, None
        self.reached, self.go = threading.Event(), threading.Event()

    def __call__(self, *args, **kwargs):
        if threading.current_thread() is self.thread:
            self.reached.set()
            if not self.go.wait(30):
                raise AssertionError("The paused press was never released.")
        return self.target(*args, **kwargs)


def in_thread(work, pause=None):
    """Run a press on its own database connection, as a second browser's request has."""
    box = {}

    def run():
        if pause is not None:
            pause.thread = threading.current_thread()
        try:
            box["result"] = work()
        except BaseException as exc:
            box["error"] = exc
        finally:
            connections.close_all()

    thread = threading.Thread(target=run)
    thread.start()
    return thread, box


@override_settings(ALLOWED_HOSTS=["testserver"])
class OnePressTests(TransactionTestCase):
    def setUp(self):
        self.person, terms = founder_with_terms()
        self.lo = germinating(self.person, terms)
        _, _, self.tag = second_step_support.turn_on(self, self.person, PASSWORD)
        self.a, self.b = self.browser(), self.browser()
        self.terms = plan_terms()
        org = [self.lo.organism_id]
        self.germinate, self.url, self.back = (reverse(name, args=org) for name in (
            "founding-germinate", "founding-birth", "founding-continue"))
        self.events = models.LivingOrganismEvent.objects.filter(living_organism=self.lo)

    def browser(self):
        client = signed_in(self.person)
        second_step_support.pass_session(client, self.tag)
        return client

    def counts(self):
        return tuple(self.events.filter(action=action).count() for action in (
            "EFFECT_APPLICATION_SETTINGS", "EFFECT_APPLICATION_QUESTION", "SET_CARE_ASSISTANCE", "BIRTHING"))

    def form(self, client, **choices):
        return {"command": client.get(self.url).context["command"], "accept": "on", **choices}

    def germinated(self):
        command = self.a.get(self.germinate).context["command"]
        self.assertRedirects(self.a.post(self.germinate, {"command": command, **WITHOUT}), self.back,
                             fetch_redirect_response=False)

    def plan(self):
        return models.LOApplicationSettingsVersion.objects.filter(
            living_organism=self.lo, entitlement_choice__isnull=False).values_list("entitlement_choice", flat=True)

    def refused_as_busy(self, reply):
        words = unescape(reply.content.decode())
        self.assertEqual(reply.status_code, 409)
        self.assertIn(press.BUSY, words)
        self.assertNotIn("Nothing has changed", words)

    def record(self):
        versions = models.LOGovernanceConfigurationVersion.objects.filter(living_organism=self.lo)
        kept = models.FoundingAnswers.objects.filter(living_organism=self.lo)
        return (self.events.count(), list(versions.values_list("pk", "governance_enabled")),
                list(kept.values_list("smallest_board", "board_seats")),
                models.GovernedRule.objects.filter(scope_organism=self.lo).count(),
                models.Circle.objects.filter(parent_organism=self.lo, kind="GOVERNANCE").count())

    def stopped_with_its_choice_saved(self, pressed):
        """A press that saved its choice of governance, kept no answers, and stopped before putting it in force."""
        command = self.a.get(self.germinate).context["command"]
        with mock.patch.object(answers, "keep"), mock.patch.object(
                drafts.applications.OrganismApplicationService, "effect_gateway_version",
                side_effect=RuntimeError("stopped")):
            self.a.post(self.germinate, {"command": command, **pressed})
        saved = models.LOGovernanceConfigurationVersion.objects.get(living_organism=self.lo)
        self.assertEqual(saved.governance_enabled, pressed is WITH_BOARD)
        self.assertIsNone(drafts.in_force(self.lo, germinate.Action.EFFECT_GOVERNANCE_CONFIGURATION))
        return command

    def nothing_can_finish_it(self, pressed, command, earlier=None):
        """The help card with no Continue and no stale message; no press writes; both records stay."""
        before = self.record()
        page = self.a.get(self.back)
        words = unescape(page.content.decode())
        self.assertIn("do not agree, so step 2 cannot be finished from this page.", words)
        self.assertIsNone(page.context["command"])
        self.assertNotIn("Choose Continue", words)
        if earlier:
            self.assertRedirects(self.a.post(self.back, {"command": earlier}), self.back, fetch_redirect_response=False)
        with self.assertRaises(germinate.OppositeChoice):
            germinate.finish(None, self.lo, uuid4().hex)
        self.assertRedirects(self.a.post(self.germinate, {"command": command, **pressed}), self.back,
                             fetch_redirect_response=False)
        self.assertNotIn("Choose Continue", unescape(self.a.get(self.back).content.decode()))
        self.assertEqual(self.record(), before)

    def test_board_answers_with_a_saved_choice_of_no_board_offer_no_continue_and_write_nothing(self):
        """Continue offered before the answers were saved is pressed after: No is not put in force, no Board is made."""
        command = self.stopped_with_its_choice_saved(WITHOUT)
        earlier = self.a.get(self.back).context["command"]
        self.assertTrue(earlier)
        answers.keep(self.person, self.lo, title="Trust deed", adopted_on=date(2019, 3, 4), smallest_board=3,
                     board_seats=5)
        self.nothing_can_finish_it(WITHOUT, command, earlier)

    def test_answers_with_no_board_and_a_saved_choice_of_a_board_offer_no_continue_and_write_nothing(self):
        """The opposite disagreement is said the same way: help, no Continue, and the record as it was."""
        command = self.stopped_with_its_choice_saved(WITH_BOARD)
        answers.keep(self.person, self.lo, title="Trust deed", adopted_on=date(2019, 3, 4))
        self.nothing_can_finish_it(WITH_BOARD, command)

    def settings_presses(self):
        """A second session's two settings changes: how people join, and CARE assistance."""
        org = [self.lo.organism_id]
        joining_form = {"intent": "kept-from-an-open-page", "opened_off": "0", "listed_off": "0", "opened": "1"}
        care_form = {"enabled": "on", "predecessor": "", "request_uuid": str(uuid4())}
        return ((reverse("application_settings", args=org), joining_form),
                (reverse("organisation_assistance_change", args=org), care_form))

    def kept_out_of_birth(self, pause, patched, name, stand_in=None):
        """Birth is paused inside its hold; each settings change answers 409 on its own page and writes nothing."""
        self.germinated()
        one = self.form(self.a, applications="on", care="off", plan="free")
        with mock.patch.object(patched, name, stand_in or pause):
            thread, box = in_thread(lambda: self.a.post(self.url, one), pause)
            self.assertTrue(pause.reached.wait(30), box)
            before = self.events.count(), models.LOApplicationSettingsVersion.objects.filter(
                living_organism=self.lo).count()
            for address, form in self.settings_presses():
                reply = self.b.post(address, form)
                words = unescape(reply.content.decode())
                self.assertEqual(reply.status_code, 409, address)
                for sentence in ("INTEVIA is still working on another change for this organisation.",
                                 "Your change was not saved.", "Go back to see what was saved, then try again."):
                    self.assertIn(sentence, words, address)
                self.assertNotIn(press.BUSY, words)
            self.assertEqual((self.events.count(), models.LOApplicationSettingsVersion.objects.filter(
                living_organism=self.lo).count()), before)
            pause.go.set()
            thread.join(60)
        self.assertNotIn("error", box)
        self.assertEqual(self.counts(), (1, 1, 1, 1))
        self.assertEqual((joining(self.lo).applications_open, birth.record_state(self.lo)["care"], list(self.plan())),
                         (True, False, ["FREE"]))

    def test_settings_changes_are_kept_out_while_birth_is_paused_before_its_first_draft(self):
        """Joining and CARE, from a second session, change nothing while Birth has checked the record and not yet written."""
        self.kept_out_of_birth(Pause(drafts.put_in_force), drafts, "put_in_force")

    def test_settings_changes_are_kept_out_while_birth_is_paused_just_before_its_last_call(self):
        """Joining and CARE, from a second session, change nothing between Birth's recorded choices and the birth itself."""
        service = birth.formation.OrganismBirthingService
        pause = Pause(service.birth_living_organism)

        def forward(this, command):
            # A function on the class is bound to the service, and the real command reaches the real call.
            return pause(this, command)

        self.kept_out_of_birth(pause, service, "birth_living_organism", forward)

    def test_a_person_with_no_office_is_refused_alike_and_never_holds_the_organisation(self):
        """With the hold free and with it taken, each settings change gives them the same refusal, and no hold is tried."""
        outsider, _ = founder_with_terms()
        client, before = signed_in(outsider), self.events.count()

        def refusals():
            return [(reply.status_code, reply.content) for reply in (
                client.post(address, form) for address, form in self.settings_presses())]

        with mock.patch.object(press, "hold_by_id", wraps=press.hold_by_id) as tried:
            free = refusals()
            # Taken by its key, so that the watched name counts only what the pages try.
            with one_press.hold("founding:" + str(self.lo.organism_id)):
                thread, box = in_thread(refusals)
                thread.join(60)
            self.assertFalse(tried.called)
        self.assertNotIn("error", box)
        self.assertEqual([status for status, _ in free], [403, 404])
        self.assertEqual([status for status, _ in box["result"]], [403, 404])
        self.assertEqual(self.events.count(), before)

    def test_germinate_with_a_board_is_kept_out_while_germinate_without_one_is_recorded(self):
        """No is paused after its checks; Yes then records nothing, and the record holds No's choice whole."""
        no = self.a.get(self.germinate).context["command"]
        yes = self.b.get(self.germinate).context["command"]
        pause = Pause(germinate.governance_in_force)
        with mock.patch.object(germinate, "governance_in_force", pause):
            thread, box = in_thread(lambda: self.a.post(self.germinate, {"command": no, **WITHOUT}), pause)
            self.assertTrue(pause.reached.wait(30), box)
            with self.assertLogs("core.founding.press", "WARNING") as heard:
                self.refused_as_busy(self.b.post(self.germinate, {"command": yes, **WITH_BOARD}))
            self.assertIn("Another press holds this organisation", heard.output[0])
            self.assertFalse(models.FoundingAnswers.objects.filter(living_organism=self.lo).exists())
            self.assertFalse(models.LOGovernanceConfigurationVersion.objects.filter(living_organism=self.lo).exists())
            pause.go.set()
            thread.join(60)
        self.assertNotIn("error", box)
        setting = models.LOGovernanceConfigurationVersion.objects.get(living_organism=self.lo)
        self.assertFalse(setting.governance_enabled)
        self.assertEqual(progress.read(self.lo)["next"], progress.BIRTH)
        # Yes pressed again finds the step done. Nothing of a Board is on the record.
        self.assertRedirects(self.b.post(self.germinate, {"command": yes, **WITH_BOARD}), self.back,
                             fetch_redirect_response=False)
        self.assertFalse(models.FoundingAnswers.objects.filter(living_organism=self.lo).exists())
        self.assertFalse(models.GovernedRule.objects.filter(scope_organism=self.lo).exists())
        self.assertFalse(models.Circle.objects.filter(parent_organism=self.lo, kind="GOVERNANCE").exists())
        self.assertEqual(models.LOGovernanceConfigurationVersion.objects.filter(living_organism=self.lo).count(), 1)

    def test_a_second_birth_press_is_kept_out_and_the_record_holds_the_first_founders_choices(self):
        """A is paused after validation; B then records nothing, and the organisation is born with A's choices only."""
        self.germinated()
        one = self.form(self.a, applications="on", care="off", plan="free")
        two = self.form(self.b, care="on", plan="beta")
        pause = Pause(birth.acts)
        with mock.patch.object(birth, "acts", pause):
            thread, box = in_thread(lambda: self.a.post(self.url, one), pause)
            self.assertTrue(pause.reached.wait(30), box)
            self.refused_as_busy(self.b.post(self.url, two))
            self.assertEqual(self.counts(), (0, 0, 0, 0))
            pause.go.set()
            thread.join(60)
        self.assertNotIn("error", box)
        self.assertEqual(self.counts(), (1, 1, 1, 1))
        self.assertEqual((joining(self.lo).applications_open, birth.record_state(self.lo)["care"], list(self.plan())),
                         (True, False, ["FREE"]))
        self.assertRedirects(self.b.post(self.url, two), self.back, fetch_redirect_response=False)
        self.assertEqual(self.counts(), (1, 1, 1, 1))

    def test_continue_does_not_finish_one_founders_birth_with_anothers_recorded_choices(self):
        """A stopped before its first act, B stopped before Birth: A's Continue records nothing and A is asked again."""
        self.germinated()
        with mock.patch.object(birth, "acts", side_effect=RuntimeError("stopped")):
            self.a.post(self.url, self.form(self.a, applications="on", care="off", plan="free"))
        self.assertEqual(self.counts(), (0, 0, 0, 0))
        with mock.patch.object(birth.formation.OrganismBirthingService, "birth_living_organism",
                               side_effect=RuntimeError("stopped")):
            self.b.post(self.url, self.form(self.b, care="on", plan="beta"))
        self.assertEqual(self.counts(), (1, 1, 1, 0))
        command = self.a.get(self.back).context["command"]
        with self.assertLogs("core.founding.birth", "WARNING") as heard:
            asked = self.a.post(self.back, {"command": command}, follow=True)
        self.assertIn("The record holds another choice of how people join", heard.output[0])
        self.assertEqual(asked.redirect_chain[-1], (self.url, 302))
        self.assertEqual(self.counts(), (1, 1, 1, 0))
        # The message names every recorded choice that differs and does not say when it changed.
        self.assertRegex(unescape(asked.content.decode()),
                         r"What is recorded for how people join(, CARE assistance and the plan| and CARE assistance) "
                         r"differs from what you confirmed\.")
        self.assertNotIn("while this page was open", unescape(asked.content.decode()))
        self.assertEqual((asked.context["recorded"]["joining"], asked.context["recorded"]["care"]), ((False, False), True))
        self.assertFalse(asked.context["choices"]["accept"])
        self.assertNotIn("offering", self.a.session[birth._session_key(self.lo)])
        self.assertIsNone(self.a.get(self.back).context["command"])
        # A reads what is recorded, chooses a plan and agrees afresh: one whole set of choices is born.
        landed = self.a.post(self.url, self.form(self.a, plan="free"), follow=True)
        self.assertContains(landed, " is born.")
        self.assertEqual(self.counts(), (1, 1, 1, 1))
        self.assertEqual((joining(self.lo).applications_open, birth.record_state(self.lo)["care"], list(self.plan())),
                         (False, True, ["FREE"]))

    def test_the_hold_is_free_again_after_a_failure_inside_it(self):
        """A press that fails inside the hold releases it: another connection takes it at once, and the next press is heard."""
        self.germinated()
        with mock.patch.object(birth, "acts", side_effect=RuntimeError("stopped")):
            self.a.post(self.url, self.form(self.a, plan="free"))

        def take():
            with press.hold(self.lo):
                return "held"

        thread, box = in_thread(take)
        thread.join(30)
        self.assertEqual(box, {"result": "held"})
        landed = self.b.post(self.url, self.form(self.b, plan="beta"), follow=True)
        self.assertContains(landed, " is born.")
        self.assertEqual(list(self.plan()), ["COMPLIMENTARY_BETA"])
        # An unanswered try for the hold may have taken it: the connection is closed and the failure passed on.
        with mock.patch.object(one_press.connection, "cursor", side_effect=RuntimeError("answer lost")), \
                mock.patch.object(one_press.connection, "close") as closed, \
                self.assertLogs("core.one_press", "ERROR"), self.assertRaises(RuntimeError):
            with press.hold(self.lo):
                self.fail("The hold was entered without an answer.")
        closed.assert_called_once_with()

    def test_a_board_asked_for_with_governance_off_is_said_truthfully_and_nothing_is_tried(self):
        """A stranded organisation shows no Continue; it says the answers and the record disagree, and whom to write to."""
        command = self.a.get(self.germinate).context["command"]
        with mock.patch.object(germinate, "_other_route_saved", return_value=False), \
                mock.patch.object(germinate, "board_in_place", side_effect=RuntimeError("stopped")), \
                mock.patch.object(germinate.presets, "for_answers",
                                  return_value=germinate.presets.for_answers(board=False)):
            self.a.post(self.germinate, {"command": command, **WITH_BOARD})
        self.assertTrue(germinate.stranded(self.lo))
        # The stopped press left its own one-time message; it is read once here and is not this page's claim.
        self.a.get(self.back)
        before = self.events.count()
        page = self.a.get(self.back)
        words = unescape(page.content.decode())
        self.assertIn("do not agree, so step 2 cannot be finished from this page.", words)
        self.assertIsNone(page.context["command"])
        self.assertNotIn("Choose Continue to finish it", words)
        self.assertRedirects(self.a.get(self.germinate), self.back, fetch_redirect_response=False)
        self.assertRedirects(self.a.post(self.germinate, {"command": command, **WITH_BOARD}), self.back,
                             fetch_redirect_response=False)
        self.assertEqual(self.events.count(), before)
        self.assertEqual(models.FoundingAnswers.objects.get(living_organism=self.lo).board_seats, 5)

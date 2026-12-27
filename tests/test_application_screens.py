"""Protect application screen authority, private evidence and the command boundary."""

from unittest.mock import patch
from uuid import uuid4

from core import application_actions as actions
from core import application_entry as entry
from django.db import DatabaseError
from django.test import TransactionTestCase, override_settings
from django.urls import reverse

from tests.s015_0021_support import register_test_learner
from tests.test_uc1_office_page import assert_private, signed_in


@override_settings(ALLOWED_HOSTS=["testserver"])
class ApplicationScreenTests(TransactionTestCase):
    def _person(self):
        return register_test_learner(username="screen-" + uuid4().hex)

    def test_question_pin(self):
        """U4C-S01. A changed question or session cannot inherit a reason or send a command."""
        person = self._person()
        client = signed_in(person)
        owner = uuid4()
        token = entry.reads._apply_signer("selection", person).sign(str(owner))
        url = reverse("organisation_apply", args=[token])
        row = [owner, "Group", uuid4(), "Original?", 999, "READY"]
        with (patch.object(entry.reads.OrganismApplicationReader, "_discover", return_value=[row]),
              patch.object(actions, "gateway") as gateway):
            form = client.get(url)
            data = {"intent": form.context["intent"], "reason": "private value " * 15}
            other = signed_in(person).post(url, data)
            self.assertEqual(other.status_code, 409, "The form must belong to the same session.")
            version = row[2]
            row[2] = uuid4()
            stale = client.post(url, data)
            self.assertNotIn("private value", stale.content.decode(), "Never transfer text to a different question.")
            self.assertFalse(gateway.called, "Neither rejected form may reach the command.")
            row[2] = version
            client.post(url, data)
            sent = gateway.return_value.submit_application.call_args.args[0]
            self.assertEqual((sent.question_version_uuid, sent.living_organism_id, sent.credential.pk),
                             (version, owner, person.credential_id), "All three pins must reach the service.")

    def test_reason_boundary(self):
        """U4C-S02. Enforce canonical code points, escaping and no reason disclosure on uncertain writes."""
        person = self._person()
        client = signed_in(person)
        owner = uuid4()
        url = reverse("organisation_apply", args=[entry.reads._apply_signer("selection", person).sign(str(owner))])
        row = [owner, "Group", uuid4(), "Question?", 999, "READY"]
        with (patch.object(entry.reads.OrganismApplicationReader, "_discover", return_value=[row]),
              patch.object(actions, "gateway") as gateway):
            key = client.get(url).context["intent"]
            for text in ("e\u0301" * 179, "</textarea>" * 100):
                bad = client.post(url, {"intent": key, "reason": text})
                self.assertEqual(bad.status_code, 422, "Out-of-range text must stop before submission.")
                self.assertNotIn("</textarea></textarea>", bad.content.decode(), "Edited text cannot escape its field.")
                assert_private(self, bad)
            self.assertFalse(gateway.called, "The server must count independently of the browser.")
            send = gateway.return_value.submit_application
            send.side_effect = DatabaseError("fixture-only")
            unsure = client.post(url, {"intent": key, "reason": "  " + "e\u0301" * 180 + "\r\n"})
            self.assertEqual(send.call_args.args[0].answer, "é" * 180, "Use the service's normalised reason.")
            self.assertEqual(unsure.status_code, 503, "An uncertain commit cannot be reported as success.")
            self.assertNotIn("é" * 10, unsure.content.decode(), "No reason may appear in a receipt.")

    def test_own_detail_boundary(self):
        """U4C-S03. Only the personal reader can supply detail and a suppressed reason stays absent."""
        from types import SimpleNamespace

        from core import application_personal as personal

        person = self._person()
        client = signed_in(person)
        case = uuid4()
        url = reverse("my_application", args=[case])
        item = entry.reads.MyApplication(case, uuid4(), "Private owner", actions.database_now(),
                                         "CLAIMED", None, False, False)
        with patch.object(personal, "attempt", return_value=item), patch.object(personal, "reader") as reader:
            source = reader.return_value
            source.read_my_application.side_effect = [entry.reads.S015ApplicationNotFound("absent"),
                                                       SimpleNamespace(answer=None, question_text="PRIVATE-PROMPT")]
            missing = client.get(url)
            self.assertEqual(missing.status_code, 404, "An unavailable personal detail cannot be opened.")
            self.assertNotIn("Private owner", missing.content.decode(), "An unavailable attempt must have no label.")
            suppressed = client.get(url)
            self.assertFalse(source.read_application.called, "Never substitute an office-audience read for ownership.")
            self.assertNotIn("PRIVATE-PROMPT", suppressed.content.decode(), "Do not expose suppressed question material.")
            self.assertFalse(suppressed.context["can_withdraw"], "A suppressed attempt must lose its withdrawal offer.")
            assert_private(self, suppressed)

    def test_personal_notice_audience(self):
        """U4C-S04. A delivered office withdrawal cannot appear as the Coordinator's personal withdrawal."""
        from core import application_personal as personal
        from src.intevia.services.application_notices import PresentedNotice

        client = signed_in(self._person())
        office = PresentedNotice(uuid4(), uuid4(), "WITHDRAWN", actions.database_now(), "Hidden organisation")
        with (patch.object(personal.application_notices, "reserve_notice", return_value=office) as reserve,
              patch.object(personal, "withdrawn_at", return_value=actions.database_now()) as lookup):
            response = client.get(reverse("my_applications"))
        self.assertEqual(reserve.call_count, 1, "The first personal page must check for a decision.")
        self.assertNotIn("office", reserve.call_args.kwargs, "Personal history must not take an office notice.")
        self.assertFalse(lookup.called, "An office event cannot authorise an applicant receipt lookup.")
        self.assertIsNone(response.context["notice"], "No foreign notice can enter personal history.")
        self.assertNotIn("Hidden organisation", response.content.decode(), "Keep office labels off the personal page.")

    def test_withdrawal_boundary(self):
        """U4C-S05. Withdrawal follows the confirmed attempt only and never repeats a terminal write."""
        from dataclasses import replace

        from core import application_personal as personal

        client = signed_in(self._person())
        case = uuid4()
        url = reverse("withdraw_application", args=[case])
        item = entry.reads.MyApplication(case, uuid4(), "Group", actions.database_now(), "WAITING", None, False, False)
        with (patch.object(personal, "attempt", return_value=item) as latest,
              patch.object(actions, "gateway") as gateway,
              patch.object(personal, "withdrawn_at", return_value=actions.database_now())):
            confirmation = client.get(url)
            html = confirmation.content.decode()
            self.assertIn('<h1 class="record-heading page-title">Withdraw your application to Group?</h1>', html,
                          "The withdrawal title must use the teal page heading.")
            self.assertIn('<form method="post" class="notice refusal">', html,
                          "The withdrawal confirmation must use the red card.")
            self.assertIn('<button class="button danger" type="submit">Withdraw application</button>', html,
                          "The withdrawal action must be red.")
            cancel = reverse("my_application", args=[case])
            self.assertIn(f'<a class="button secondary" href="{cancel}">Cancel</a>', html,
                          "Cancel must remain secondary and return to the application.")
            data = {"intent": confirmation.context["intent"]}
            client.post(reverse("withdraw_application", args=[uuid4()]), data)
            latest.return_value = replace(item, status="DECLINE")
            client.post(url, data)
            self.assertFalse(gateway.called, "Neither another attempt nor a decided case can be withdrawn.")
            latest.return_value = item
            result = client.post(url, data)
            self.assertEqual(result.status_code, 302, "Successful withdrawal must reload the current receipt by GET.")
            latest.return_value = replace(item, status="WITHDRAWN")
            receipt = client.post(url, data)
            self.assertEqual(gateway.return_value.withdraw_application.call_count, 1, "Never repeat the write.")
            self.assertNotIn("intent", receipt.context, "The completed receipt cannot issue a new withdrawal command.")
            assert_private(self, receipt)

    def test_readiness_parity(self):
        """U4C-S06. Seat capacity cannot override a missing applicant prerequisite."""
        from types import SimpleNamespace

        from src.intevia.services import organism_application_authority as authority

        person = self._person()
        source = entry.reads.OrganismApplicationReader(authority=None, clock=None)
        org = uuid4()
        settings = SimpleNamespace(applications_open=True, automatic_acceptance=False, processing_responsibility="LO")
        observed = actions.database_now()
        with (patch.object(source, "_coordinator_settings", return_value=(SimpleNamespace(pk=1), settings, observed)),
              patch.object(source, "_require_queue"), patch.object(source, "_discovery_account"),
              patch.object(authority, "_manual_application_status", return_value="READY"),
              patch.object(source, "_discover", return_value=[]) as lookup):
            self.assertEqual(source.read_application_availability(org, person), "INCOMPLETE",
                             "An organisation missing a gateway prerequisite cannot be advertised as ready.")
            self.assertEqual(lookup.call_args.args, (person, None, org, False, 1),
                             "Check the same organisation without imposing directory listing.")
            self.assertEqual(lookup.call_args.kwargs["at"], observed, "The two predicates must share an instant.")

    def test_office_loss(self):
        """U4C-S07. Loss of processing authority before presentation suppresses the queue and its notices."""
        from core import application_office as office

        client = signed_in(self._person())
        org = uuid4()
        with (patch.object(office, "reader") as factory, patch.object(office, "org_name", return_value="Hidden org"),
              patch.object(office, "_notices", return_value={"kind": "warning", "message": "PRIVATE-EVENT"})):
            source = factory.return_value
            source.read_application_queue.return_value = entry.reads.ApplicationQueuePage((), None)
            source._coordinator_settings.side_effect = [None, entry.reads.S015ApplicationRefused("lost")]
            response = client.get(reverse("application_queue", args=[org]))
        self.assertEqual(response.status_code, 403, "Recheck the office after preparing the private page.")
        self.assertNotIn("PRIVATE-EVENT", response.content.decode(), "Office loss must hide the notice.")
        self.assertNotIn("Hidden org", response.content.decode(), "Office loss must suppress the organisation label.")
        assert_private(self, response)

    def test_office_case_binding(self):
        """U4C-S08. Only a current scoped case can reveal a reason, including after a withdrawal race."""
        from types import SimpleNamespace

        from core import application_office as office

        client = signed_in(self._person())
        org, case = uuid4(), uuid4()
        url = reverse("office_application", args=[org, case])
        with patch.object(office, "reader") as factory, patch.object(office, "org_name", return_value="Group"):
            source = factory.return_value
            source._coordinator_settings.return_value = (SimpleNamespace(pk=1), None, None)
            empty = entry.reads.ApplicationQueuePage((), None)
            active = entry.reads.ApplicationQueuePage((SimpleNamespace(application_uuid=case),), None)
            source.read_application_queue.side_effect = [empty, active, empty]
            source.read_application.return_value = SimpleNamespace(living_organism_id=1, answer="PRIVATE-REASON")
            missing = client.get(url)
            self.assertFalse(source.read_application.called, "Check the selected organisation before loading detail.")
            raced = client.get(url)
            self.assertEqual((missing.status_code, raced.status_code), (404, 404),
                             "A withdrawn case must look like a case outside the queue.")
            self.assertNotIn("PRIVATE-REASON", raced.content.decode(), "Drop the reason after concurrent withdrawal.")

    def test_office_exception_notices(self):
        """C1-929 capture T. Ended, held and claimed cases show the amber warning card and log no refusal."""
        from types import SimpleNamespace

        from core import application_case as review

        client = signed_in(self._person())
        org, case = uuid4(), uuid4()
        url = reverse("office_application", args=[org, case])
        expected = (("ended", 404, "This application is no longer waiting for a decision."),
                    ("HELD", 409, "This application is on hold. You can’t decide it now."),
                    ("CLAIMED", 409, "This application has already been claimed."))
        for status, code, text in expected:
            with self.subTest(case=status), patch.object(review.office, "reader") as factory, \
                    patch.object(review.office, "org_name", return_value="Group"):
                source = factory.return_value
                source._coordinator_settings.return_value = (SimpleNamespace(pk=1), None, None)
                row = SimpleNamespace(application_uuid=case, status=status, held_by_me=False, due_at=None)
                if status == "ended":
                    source.read_application_queue.return_value = entry.reads.ApplicationQueuePage((), None)
                else:
                    source.read_application_queue.return_value = entry.reads.ApplicationQueuePage((row,), None)
                    source.read_application.return_value = SimpleNamespace(living_organism_id=1, answer="A")
                with self.assertNoLogs(actions.log, level="WARNING"):
                    response = client.get(url)
                html = response.content.decode()
                self.assertEqual(response.status_code, code, "Keep each case's status code.")
                self.assertIn('<aside class="notice warning" role="status">', html,
                              "An exception notice uses the amber warning card, not a refusal.")
                self.assertIn(text, html, "Say why the case cannot be decided.")

    def _ordinary_confirmation(self, response):
        html = response.content.decode()
        self.assertIn('<form method="post" class="card">', html, "Keep the ordinary confirmation card.")
        self.assertIn('<button class="button command primary" type="submit">', html,
                      "Claim and decision actions must keep the primary button.")

    def test_claim_binding(self):
        """U4C-S09. Replacing a case or losing the race invalidates a waiting claim form."""
        from types import SimpleNamespace

        from core import application_case as review

        client = signed_in(self._person())
        org, case = uuid4(), uuid4()
        url = reverse("claim_application", args=[org, case])
        item = SimpleNamespace(status="WAITING", held_by_me=False)
        with (patch.object(review.office, "reader"), patch.object(review.office, "org_name", return_value="Group"),
              patch.object(review, "live", return_value=item), patch.object(actions, "gateway") as gateway):
            confirmation = client.get(url)
            self._ordinary_confirmation(confirmation)
            data = {"intent": confirmation.context["intent"]}
            client.post(reverse("claim_application", args=[org, uuid4()]), data)
            item.status = "CLAIMED"
            client.post(url, data)
            self.assertFalse(gateway.called, "A stale or displaced form cannot claim someone else's work.")
            item.status = "WAITING"
            client.post(url, data)
            sent = gateway.return_value.claim_application.call_args.args[0]
            self.assertEqual(sent.application_uuid, case, "Claim only the confirmed application.")

    def test_decision_pin(self):
        """U4C-S10. Only the live holder can act, with the original claim and confirmed outcome."""
        from types import SimpleNamespace

        from core import application_decision as decision

        client = signed_in(self._person())
        org, case = uuid4(), uuid4()
        accept = reverse("accept_application", args=[org, case])
        decline = reverse("decline_application", args=[org, case])
        row = SimpleNamespace(status="CLAIMED", held_by_me=True, due_at=actions.database_now())
        pin = str(uuid4())
        with (patch.object(decision.office, "reader"), patch.object(decision.office, "org_name", return_value="Group"),
              patch.object(decision.review, "live", return_value=row), patch.object(decision, "_pin", return_value=pin) as live,
              patch.object(decision, "_recorded", return_value=False), patch.object(actions, "gateway") as gateway):
            confirmation = client.get(accept)
            self._ordinary_confirmation(confirmation)
            self._ordinary_confirmation(client.get(decline))
            data = {"intent": confirmation.context["intent"]}
            client.post(decline, data)
            row.held_by_me = False
            client.post(accept, data)
            row.held_by_me = True
            live.return_value = str(uuid4())
            client.post(accept, data)
            self.assertFalse(gateway.called, "Switching outcomes, losing the claim or replacing it must block the act.")
            live.return_value = pin
            unsure = client.post(accept, data)
            self.assertEqual(gateway.return_value.decide_application.call_count, 1, "The bound holder may act once.")
            self.assertEqual(unsure.status_code, 503, "A missing admission receipt cannot report acceptance.")

    @override_settings(APPLICATION_LINK_SIGNING_KEY="fixture-apply-only")
    def test_link_evidence(self):
        """U4C-S11. Reject fallback-only or blank signing evidence and recheck office on both link paths."""
        from django.core.signing import Signer

        from tests.test_law_acts import ordinary_birth

        lo, owner = ordinary_birth(offering_choice="FREE")
        org = lo.organism_id
        source = entry.reads.OrganismApplicationReader(authority=None, clock=None)
        original = source.application_link(org, owner)
        self.assertTrue(bool(original), "A current authorised opening needs a working link.")
        with self.settings(SECRET_KEY_FALLBACKS=["fixture-fallback-only"]):
            old = Signer(key="fixture-fallback-only", salt="intevia.application.shared." + str(org))
            self.assertIsNone(entry.reads._decode_shared_link(old.sign(str(org))),
                              "A site fallback must never establish shared-link authority.")
        with self.settings(APPLICATION_LINK_SIGNING_KEY="  "):
            blank = Signer(key="  ", salt="intevia.application.shared." + str(org))
            with self.assertRaises(entry.reads.S015ApplicationRefused, msg="Whitespace must prevent link issue."):
                source.application_link(org, owner)
            self.assertIsNone(entry.reads._decode_shared_link(blank.sign(str(org))),
                              "Whitespace must also prevent redemption.")
        client = signed_in(owner)
        url = reverse("application_settings", args=[org])
        form = client.get(url)
        data = {"intent": form.context["intent"], "opened_off": "0", "listed_off": "0", "listed": "1"}
        for opened in (True, False):
            original_check = source._require_queue
            seen = []

            def lose_office(*args):
                original_check(*args)
                seen.append(True)
                if len(seen) == 2:
                    raise entry.reads.S015ApplicationRefused("lost office")

            with patch.object(source, "_require_queue", side_effect=lose_office):
                with self.assertRaises(entry.reads.S015ApplicationRefused,
                                       msg="Office loss must suppress both the closed result and the issued link."):
                    source.application_link(org, owner)
            if opened:
                saved = client.post(url, data)
                self.assertEqual((saved.context["opened"], saved.context["listed"]), (False, True),
                                 "Listing a closed organisation must not open it.")
                self.assertIsNone(source.application_link(org, owner), "A closed organisation issues no Apply link.")
                self.assertEqual(client.post(url, data).status_code, 409, "Never reuse a superseded predecessor.")

    def test_settings_vote_and_pair(self):
        """U4C-S12. A settings vote blocks saving and missing choices cannot silently switch a setting off."""
        from types import SimpleNamespace

        from core import application_settings as settings

        org = uuid4()
        client = signed_in(self._person())
        url = reverse("application_settings", args=[org])
        basis = (uuid4(), True, False)
        config = SimpleNamespace(inherit_portal_cq_settings=False, require_cq_to_change_lo_settings=True)
        with (patch.object(settings, "_effective_version", return_value=config),
              patch.object(settings, "voting_enabled", return_value=True)):
            rule = settings._rule(SimpleNamespace(pk=1), actions.database_now())
        self.assertTrue(rule, "Settings requiring a vote cannot be directly edited.")
        with (patch.object(settings, "_snapshot", return_value=(basis, "VOTE_REQUIRED", "", "Group")) as facts,
              patch.object(actions, "gateway") as gateway):
            form = client.get(url)
            self.assertContains(form, "A change usually takes effect when you save it.")
            self.assertContains(form, "Wait until people can apply before sharing the link.")
            self.assertNotContains(form, "Share this link with people")
            self.assertNotContains(form, "People can apply with your Apply link even")
            data = {"intent": form.context["intent"], "opened_off": "0"}
            invalid = client.post(url, data)
            self.assertEqual(invalid.status_code, 409, "An absent choice is not an instruction to turn it off.")
            data["listed_off"] = "0"
            facts.return_value = (basis, "READY", rule, "Group")
            client.post(url, data)
            self.assertFalse(gateway.called, "Neither an incomplete pair nor a read-only vote can start a draft.")

    @override_settings(APPLICATION_LINK_SIGNING_KEY="fixture-apply-only")
    def test_a_save_that_leaves_only_a_draft_says_so(self):
        """Ruling ADT. The page says that a change usually takes effect when saved, and that it says so if not."""
        from tests.test_law_acts import ordinary_birth

        lo, owner = ordinary_birth(offering_choice="FREE")
        client = signed_in(owner)
        url = reverse("application_settings", args=[lo.organism_id])
        form = client.get(url)
        self.assertContains(form, "<p>A change usually takes effect when you save it.</p>", html=True)
        self.assertContains(form, "<p>If it does not, this page says so.</p>", html=True)
        self.assertNotContains(form, "A saved draft does not change how people apply.")
        before = (form.context["opened"], form.context["listed"])
        data = {"intent": form.context["intent"], "opened_off": "0", "listed_off": "0", "opened": "1", "listed": "1"}
        refused = actions.service.S015ApplicationError("The draft was kept and could not take effect.")
        with patch.object(actions.service.OrganismApplicationService, "effect_gateway_version", side_effect=refused) as effect:
            page = client.post(url, data)
        self.assertTrue(effect.called, "The draft must have been saved before the effect was refused.")
        self.assertContains(page, "Your choices were saved as a draft. They haven’t changed how people apply.")
        self.assertNotContains(page, "Application settings saved.")
        self.assertEqual((page.context["opened"], page.context["listed"]), before, "Only the draft was kept.")

    @override_settings(APPLICATION_LINK_SIGNING_KEY="fixture-apply-only")
    def test_copy_apply_link(self):
        """U4CF-F1-01. The live copy form serves both response formats and stops issuing links on closure."""
        import re
        from html import unescape
        from urllib.parse import urlencode

        from tests.test_law_acts import ordinary_birth

        lo, owner = ordinary_birth(offering_choice="FREE")
        org = lo.organism_id
        client = signed_in(owner)
        settings = reverse("application_settings", args=[org])
        link = reverse("application_link", args=[org])
        share = "Share this link with people you want to invite to apply."
        expected = entry.reads.OrganismApplicationReader(authority=None, clock=None).application_link(org, owner)
        self.assertTrue(expected, "The open organisation must have a link to share.")

        def copy_form():
            page = client.get(settings)
            self.assertEqual(page.status_code, 200, "The Coordinator must reach the live settings page.")
            html = page.content.decode()
            self.assertIn('<legend class="sr-only">Applications to join</legend>', html,
                          "The legend must remain available to screen readers.")
            self.assertIn(share, html, "Every open organisation must have the invitation sentence.")
            form = re.search(r'<form [^>]*id="application-link"[^>]*action="([^"]+)"[^>]*>(.*?)</form>', html, re.S)
            self.assertIsNotNone(form, "The settings page must contain the copy form and its destination.")
            action = unescape(form[1])
            self.assertEqual(action, link, "Post the copy form to this organisation’s link address.")
            fields = {name: unescape(value) for name, value in re.findall(r'name="([^"]+)" value="([^"]*)"', form[2])}
            self.assertEqual(set(fields), {"intent", "csrfmiddlewaretoken"}, "Use the two rendered hidden fields.")
            return page, action, fields

        page, action, fields = copy_form()
        self.assertFalse(page.context["listed"], "The first opening must be unlisted.")
        url = page.wsgi_request.build_absolute_uri(reverse("organisation_apply", args=[expected]))
        response = client.post(action, fields, HTTP_ACCEPT="application/json")
        self.assertEqual(response.status_code, 200, "The script must receive the current invitation.")
        self.assertTrue(response.json().get("link") == url, "Copy the exact Apply address for this organisation.")
        self.assertEqual(response.json().get("message"), "Apply link copied.", "Supply the copy success message.")
        switches = {"opened_off": "0", "listed_off": "0", "listed": "1"}
        wrong = client.post(settings, dict(switches, opened="1", **fields))
        self.assertEqual(wrong.status_code, 409, "A link intent cannot save a valid settings pair.")
        self.assertEqual(wrong.context["banner"][1], actions.service._SETTINGS_CHANGED,
                         "Reject the wrong intent even when the choices are valid.")
        wrong = client.post(action, dict(fields, intent=page.context["intent"]), HTTP_ACCEPT="application/json")
        self.assertEqual(wrong.status_code, 409, "A settings intent cannot issue an Apply link.")
        self.assertEqual(wrong.json().get("message"), actions.service._SETTINGS_CHANGED,
                         "Refuse the settings intent while the Apply link is open.")
        self.assertNotIn("link", wrong.json(), "A refusal must not include an invitation.")
        saved = client.post(settings, dict(switches, opened="1", intent=page.context["intent"]))
        self.assertEqual(saved.status_code, 200, "Listing the opening must succeed.")
        page, action, fields = copy_form()
        self.assertTrue(page.context["listed"], "The second opening must be listed.")
        plain = client.post(action, fields)
        self.assertEqual(plain.status_code, 200, "A plain form must reach the share action.")
        html = plain.content.decode()
        self.assertNotIn("Apply link copied.", html, "The browser has not copied anything.")
        self.assertIn('<aside class="notice success"', html, "Use the green success card.")
        ready = "<p>Your Apply link is ready. Use “Share Apply link” to send it by email.</p>"
        retry = "<p>To copy the link instead, turn on scripts in your browser and try again.</p>"
        self.assertIn(ready, html, "Explain what is ready and how to send it.")
        self.assertIn(retry, html, "Give the copying instruction in its own paragraph.")
        self.assertIn(">Share Apply link</a>", html, "Offer the email action.")
        self.assertLess(html.index(ready), html.index(retry), "Explain sharing before copying.")
        self.assertLess(html.index(retry), html.index(">Share Apply link</a>"), "Place the button after the guidance.")
        self.assertTrue(plain.context["url"] == "mailto:?" + urlencode({"body": url}),
                        "The plain share action must carry the same invitation.")
        closed = client.post(settings, dict(switches, intent=page.context["intent"]))
        self.assertFalse(closed.context["opened"], "Applications must now be closed.")
        self.assertNotIn(share, closed.content.decode(), "Closed applications cannot invite sharing.")
        for accept in ("application/json", "text/html"):
            refused = client.post(action, fields, HTTP_ACCEPT=accept)
            self.assertEqual(refused.status_code, 409, "A previously rendered form cannot copy after closure.")
            self.assertIn("Applications are now closed.", refused.content.decode(), "Explain why copying stopped.")

    def test_waiting_card_across_pages(self):
        """U4CF-F2-01. A single waiting case beyond the displayed page uses the queue name fallback."""
        from core import application_office as office
        from src.intevia.services.application_notices import ApplicationNotice

        person = self._person()
        client = signed_in(person)
        org, held, waiting = uuid4(), uuid4(), uuid4()
        at = actions.database_now()
        hidden = entry.reads.QueueName("SEVERED", "Hidden applicant")
        first = entry.reads.QueuedApplication(held, at, "HELD", hidden, None, False, None, False)
        last = entry.reads.QueuedApplication(waiting, at, "WAITING", hidden, None, False, None, False)
        event = ApplicationNotice(uuid4(), org, waiting, "NEW_APPLICATION", "SUBMITTED", at)
        queue = reverse("application_queue", args=[org])
        with (patch.object(office, "reader") as factory, patch.object(office, "org_name", return_value="Group"),
              patch.object(office.application_notices, "read_notices", return_value=(event,)),
              patch.object(office.application_notices, "reserve_notice", return_value=None) as reserve):
            factory.return_value.read_application_queue.side_effect = [
                entry.reads.ApplicationQueuePage((first,), held), entry.reads.ApplicationQueuePage((last,), None),
                entry.reads.ApplicationQueuePage((last,), None),
            ]
            response = client.get(queue)
            more = client.get(queue, {"after": str(held)})
        html = response.content.decode()
        self.assertIn("There’s a new application to join Group: Former member.", html,
                      "Follow the queue's name rule even for a case on another page.")
        self.assertNotIn("Hidden applicant", html, "A severed name must stay hidden.")
        link = reverse("office_application", args=[org, waiting])
        self.assertIn(f'href="{link}">Open application</a>', html, "Open the waiting case, never the held one.")
        self.assertIsNone(more.context["notice"], "A continuation page must not repeat a card.")
        self.assertEqual(reserve.call_count, 1, "Only the first page can take a withdrawal.")

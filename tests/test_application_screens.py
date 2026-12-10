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
        from src.intevia.services.application_notices import ApplicationNotice

        client = signed_in(self._person())
        office = ApplicationNotice(uuid4(), uuid4(), uuid4(), "WITHDRAWAL", "WITHDRAWN", actions.database_now())
        with (patch.object(personal.application_notices, "read_notices", return_value=[office]),
              patch.object(personal, "withdrawn_at", return_value=actions.database_now()) as lookup):
            response = client.get(reverse("my_applications"))
        self.assertFalse(lookup.called, "An office event cannot authorise an applicant receipt lookup.")
        self.assertEqual(response.context["notices"], [], "No foreign notice can enter personal history.")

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
            data = {"intent": client.get(url).context["intent"]}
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
              patch.object(office, "_notices", return_value=["PRIVATE-EVENT"])):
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
            data = {"intent": client.get(url).context["intent"]}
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
            data = {"intent": client.get(accept).context["intent"]}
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
            data = {"intent": form.context["intent"], "opened_off": "0"}
            invalid = client.post(url, data)
            self.assertEqual(invalid.status_code, 409, "An absent choice is not an instruction to turn it off.")
            data["listed_off"] = "0"
            facts.return_value = (basis, "READY", rule, "Group")
            client.post(url, data)
            self.assertFalse(gateway.called, "Neither an incomplete pair nor a read-only vote can start a draft.")

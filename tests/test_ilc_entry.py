"""Exercise office lineage entry release, disclosure and read purity through HTTP."""
from unittest.mock import patch
from uuid import uuid4

from django.conf import settings
from django.db import OperationalError
from django.test import SimpleTestCase, TransactionTestCase, override_settings
from django.urls import reverse

from core.management.commands import setup_alpha_trustee as alpha
from src.intevia.services import circle_commands, discussion, discussion_posts, ilc_sources
from tests.glossary_read import main_words
from tests.test_uc1_render import declarations
from tests import test_discussion_office_links as pins
from tests import test_law_acts as laws
from tests.office_record_support import (
    a1_adopt_policy, a1_definition, approved_office, observation_footprint, read_source_candidate,
)
from tests.ilc_entry_support import joint_office
from tests.test_ilc_sources import adoption_event
from tests.test_office_record_services import fixture_membership_state, set_choice
from tests.test_timed_events import _ended_terms, _engine_facts
from tests.test_uc1_office_page import signed_in
from tests.test_uc2_pages import FIXTURE_HASHERS


def entry_url(owner, office, kind, key):
    return reverse("ilc_office_entry", args=(owner.organism_id, office, kind, key))


def welcome_pin(owner, founder, office):
    reader = laws.add_member(owner)
    scope = dict(credential=founder.credential, organism_uuid=owner.organism_id)
    circle = circle_commands.form(**scope, circle_uuid=uuid4(), kind="GENERIC",
                                  purpose="Welcome new members", request_uuid=uuid4())
    category = pins.discussion_category(owner, founder, circle.circle_uuid)
    local = scope | {"circle_uuid": circle.circle_uuid}
    fixture_membership_state(owner, founder, reader, "PROBATIONARY")
    discussion.set_probation_access(**scope, enabled=True, request_uuid=uuid4())
    discussion.open_circle_welcome(**local, request_uuid=uuid4())
    welcome = next(c for c in discussion.board_categories(**local)["categories"] if c["functional_code"] == "WELCOME")
    args = pins.public_start_args(owner, founder, circle, category) | {"category_uuid": welcome["category_uuid"]}
    opening = discussion_posts.start_topic(**args, office_definition_uuid=office)
    return reader, opening


def pinned_reader(owner, founder, office):
    reader, _ = welcome_pin(owner, founder, office)
    return reader


@override_settings(ALLOWED_HOSTS=["testserver"], PASSWORD_HASHERS=FIXTURE_HASHERS)
class EntryTests(TransactionTestCase):
    def test_known_only(self):
        """I11. An independently admitted office reference releases only the kind when the source grant is withheld."""
        owner, founder, office, _, _, _ = approved_office(board_seats=0)
        key = uuid4()
        set_choice(owner, founder, False, key=key)
        reader = pinned_reader(owner, founder, office)
        url = entry_url(owner, office, "setting_change", key)
        response = signed_in(reader).get(url)
        actual = (response.status_code, response.context.get("entry"), b"Record exists" in response.content,
                  b"Its details are restricted" in response.content, b"<time" in response.content,
                  str(key).encode() in response.content, b"Back to office" in response.content)
        expected = (200, {"state": "known", "kind": "CARE assistance setting change"}, True, True, False, False, True)
        self.assertEqual(actual, expected, f"Following the probationary office pin should release {expected!r}; got {actual!r}.")

    def test_foreign_missing_same_response(self):
        """I12. A genuine adoption opens for its reader. Foreign, missing (different office and kind) and malformed organisation addresses give identical private 404 bodies, a way home and Cache-Control no-store."""
        owner, founder, office, _, _, binding = approved_office(board_seats=0)
        event = adoption_event(owner, binding)
        url = entry_url(owner, office, "law_adoption", event.event_uuid)
        positive = signed_in(founder).get(url)
        _, outsider = laws.ordinary_birth(board_seats=0)
        client = signed_in(outsider)
        concealed = client.get(url)
        missing = client.get(entry_url(owner, uuid4(), "topic", uuid4()))
        malformed = client.get(reverse("ilc_office_entry", args=("invalid", office, "law_adoption", event.event_uuid)))
        actual = (positive.status_code, concealed.status_code, missing.status_code, malformed.status_code,
                  concealed.content == missing.content == malformed.content,
                  b"Back to home" in concealed.content, all("no-store" in r.get("Cache-Control", "") for r in (concealed, missing, malformed)))
        expected = (200, 404, 404, 404, True, True, True)
        self.assertEqual(actual, expected, f"Opening genuine and missing records without office standing should give {expected}; got {actual}.")

    def test_return_grant_database_outage(self):
        """A genuine office link opens a released entry. When its return grant cannot read the database, the entry serves its private 503 outage page."""
        from urllib.parse import urlsplit
        from core import office_journey
        from tests.test_f0_ui import Markup

        owner, founder, office, _, _, binding = approved_office(board_seats=0)
        client = signed_in(founder)
        path = entry_url(owner, office, "law_adoption", adoption_event(owner, binding).event_uuid)
        home = client.get(reverse("office_page", args=(owner.organism_id, office)))
        markup = Markup(home.content.decode())
        history, = markup.select("ol", classes=("office-timeline",))
        href, = [a["attrs"]["href"] for a in markup.select("a", within=history)
                 if urlsplit(a["attrs"]["href"]).path == path]
        self.assertContains(client.get(href), "Back to office")
        client.raise_request_exception = False
        with patch.object(office_journey.care_assistance, "read_assistance", side_effect=OperationalError) as failed:
            response = client.get(href)
        self.assertEqual(response.status_code, 503, "A database failure in the office return must use the entry outage.")
        failed.assert_called_once_with(credential=founder.credential, organism_uuid=owner.organism_id,
                                       office_definition_uuid=office)
        self.assertTemplateUsed(response, "core/ilc_office_entry.html")
        self.assertContains(response, "INTEVIA could not check this record just now.", status_code=503)
        self.assertIn("no-store", response["Cache-Control"])

    def test_canonical_entry_address(self):
        """An admitted adoption opens at its canonical address. Uppercase, compact, braced and URN spellings of each UUID give the missing entry's whole 404 body."""
        owner, founder, office, _, _, binding = approved_office(board_seats=0)
        event = adoption_event(owner, binding)
        segments = [str(owner.organism_id), str(office), "law_adoption", str(event.event_uuid)]
        client = signed_in(founder)
        self.assertEqual(client.get(reverse("ilc_office_entry", args=segments)).status_code, 200,
                         "Opening the canonical adoption should succeed for its founder.")
        missing = client.get(entry_url(owner, office, "law_adoption", uuid4()))
        for index in (0, 1, 3):
            value = segments[index]
            for alternate in (value.upper(), value.replace("-", ""), "{" + value + "}", "urn:uuid:" + value):
                if alternate == value:
                    continue
                with self.subTest(segment=index, spelling=alternate):
                    parts = segments.copy()
                    parts[index] = alternate
                    response = client.get(reverse("ilc_office_entry", args=parts))
                    actual = (response.status_code, response.content == missing.content)
                    self.assertEqual(actual, (404, True), f"Opening a noncanonical segment {index} should give the missing adoption's entire 404. Got {actual}.")

    def test_future_entry_kind_is_private(self):
        """A future kind returned as released or existence-only gives the same whole private response as a missing entry."""
        owner, founder, office, _, _, _ = approved_office(board_seats=0)
        client = signed_in(founder)
        key = uuid4()
        missing = client.get(entry_url(owner, office, "topic", key))
        for state in ("released", "known"):
            with self.subTest(state=state), patch(
                    "src.intevia.services.ilc_entry_read.resolve_office_source",
                    return_value={"state": state, "kind_name": "Future kind"}):
                response = client.get(entry_url(owner, office, "future_kind", key))
                actual = (response.status_code, response.content == missing.content)
                self.assertEqual(actual, (404, True), f"Projecting a future {state} kind should return the entire private 404. Got {actual}.")

    def test_restricted_law_adoption(self):
        """An admitted adoption releases its full entry until the version reader withholds the destination, then only its kind."""
        owner, founder, office, _, _, binding = approved_office(board_seats=0)
        event = adoption_event(owner, binding)
        url = entry_url(owner, office, "law_adoption", event.event_uuid)
        client = signed_in(founder)
        before = client.get(url)
        law_reader = ilc_sources.office_record.library_laws
        with patch.object(law_reader, "our_law_version", side_effect=law_reader.LawReadUnavailable):
            after = client.get(url)
        actual = (before.status_code, before.context["entry"]["state"], after.status_code, after.context["entry"],
                  b"Its details are restricted" in after.content, b"<time" in after.content)
        expected = (200, "released", 200, {"state": "known", "kind": "Policy adoption"}, True, False)
        self.assertEqual(actual, expected, f"Withholding the cited law version should reveal only the adoption kind in the admitted office. Got {actual!r}.")

    def test_joint_result_under_adoption_kind(self):
        """F12. The real decision names the carried vote and preserves its vote and law routes; the adoption opens only under its own key, with a common private refusal for the wrong or missing key."""
        owner, _, office, child = joint_office(self)
        client = signed_in(owner.founder_identity)
        result = child["result"]
        decision = client.get(entry_url(owner, office, "decision", result))
        adoption = client.get(entry_url(owner, office, "law_adoption", child["implementation"]))
        mixed = client.get(entry_url(owner, office, "law_adoption", result))
        missing = client.get(entry_url(owner, office, "law_adoption", uuid4()))
        actual = (result == child["binding_id"], decision.status_code, adoption.status_code, mixed.status_code,
                  mixed.content == missing.content)
        self.assertContains(decision, "The Board voted to adopt version 2 of the Policy cited for this office.")
        source = ilc_sources.resolve_office_source(credential=owner.founder_identity.credential,
            address=ilc_sources.OfficeSourceAddress(owner.organism_id, office, "decision", result))
        vote_route = source["row"].get("result_address")
        law_route = source["row"].get("law_address")
        self.assertEqual((vote_route and vote_route[-1], law_route and law_route[1]),
                         (result, child["binding_id"]),
                         f"Resolving the joint vote should retain the admitted vote and law addresses for {result}; "
                         f"got {source['row'].get('result_address')}, {source['row'].get('law_address')}.")
        expected = (True, 200, 200, 404, True)
        self.assertEqual(actual, expected, f"Opening the shared joint key under the wrong kind should give {expected}; got {actual}.")

    def test_released_entry_times_and_return(self):
        """One office read releases the adoption kind, account, both stored instants and return; HEAD succeeds and POST is refused."""
        owner, founder, office, _, _, binding = approved_office(board_seats=0)
        event = adoption_event(owner, binding)
        url = entry_url(owner, office, "law_adoption", event.event_uuid)
        client = signed_in(founder)
        with patch.object(ilc_sources.office_record, "_human_office_page",
                          wraps=ilc_sources.office_record._human_office_page) as office_read:
            reply = client.get(url)
        self.assertEqual(office_read.call_count, 1,
                         f"Opening one adoption should derive its office audience once; got {office_read.call_count} reads.")
        record = reply.context["entry"]
        actual = (reply.status_code, record["kind"], record["effective_at"], record["recorded_at"],
                  reply.content.count(b"<time "), b"The organisation adopted version 1 of the Policy" in reply.content,
                  reverse("office_page", args=(owner.organism_id, office)).encode() in reply.content,
                  client.head(url).status_code, client.post(url).status_code)
        expected = (200, "Policy adoption recorded", event.effective_at, event.recorded_at, 2, True, True, 200, 405)
        self.assertEqual(actual, expected, f"Following the adoption should return its stored facts with a safe office exit: expected {expected!r}, got {actual!r}.")

    def test_unproved_row_remains_distinct(self):
        """An admitted row missing native evidence or its stored lineage reference remains unproved internally and gives the missing entry’s entire 404 body."""
        owner, founder, office, _, _, binding = approved_office(board_seats=0)
        event = adoption_event(owner, binding)
        address = ilc_sources.OfficeSourceAddress(owner.organism_id, office, "law_adoption", event.event_uuid)
        client = signed_in(founder)
        missing = client.get(entry_url(owner, office, "law_adoption", uuid4()))
        for case, without_proof in (
            ("native event", patch.dict(ilc_sources._NATIVE_SOURCES, law_adoption=ilc_sources._NATIVE_SOURCES["law_adoption"] + " AND false")),
            ("stored reference", patch.object(ilc_sources, "_stored_reference", return_value=None)),
        ):
            with self.subTest(missing=case), without_proof:
                source = ilc_sources.resolve_office_source(credential=founder.credential, address=address)
                response = client.get(entry_url(owner, office, address.kind, address.key))
                actual = (source["state"], source["owner_id"], source["row"]["source_link"],
                          response.status_code, b"Record exists" in response.content, response.content == missing.content)
                expected = ("unproved", owner.pk, binding, 404, False, True)
                self.assertEqual(actual, expected, f"Removing the {case} should preserve internal evidence and give the missing adoption's entire 404. Got {actual!r}.")

    def test_source_outage(self):
        """A general database outage produces the service refusal with a neutral way home."""
        owner, founder, office, _, _, binding = approved_office(board_seats=0)
        event = adoption_event(owner, binding)
        client = signed_in(founder)
        with patch("core.ilc_pages.ilc_entry_read", side_effect=OperationalError("test source outage")):
            reply = client.get(entry_url(owner, office, "law_adoption", event.event_uuid))
        actual = (reply.status_code, b"could not check this record just now" in reply.content,
                  b"Back to home" in reply.content, b"test source outage" in reply.content)
        expected = (503, True, True, False)
        self.assertEqual(actual, expected, f"Opening an entry during a general source outage should give {expected}; got {actual}.")

    @override_settings(INTEVIA_TIMED_EVENTS_WAKE=True)
    def test_closing_response_leaves_due_work_and_observation_untouched(self):
        """Close the entry and exact adoption act while a term and CARE observation are due; both reads leave them unclaimed."""
        owner, founder, _, _, _ = _ended_terms(("Secretary",))
        resource = "duties-" + uuid4().hex
        version, binding, _ = a1_adopt_policy(owner, founder, resource, alpha.DUTIES_TEXT)
        office = pins.record_office(owner, founder, a1_definition(resource, version.version_number))
        set_choice(owner, founder, True, key=uuid4())
        qualified = read_source_candidate(owner, founder, office)
        due = discussion._rows("SELECT source_ref FROM public.te_elect_term_due(%s,public.intevia_clock_statement())", [owner.pk])
        self.assertTrue(qualified and due, f"Setting up the ILC read should leave both CARE and the term eligible; got qualified={bool(qualified)}, due={due}.")
        event = adoption_event(owner, binding)
        client = signed_in(founder)
        before = (observation_footprint(owner), _engine_facts(owner.organism_id))
        for url in (entry_url(owner, office, "law_adoption", event.event_uuid),
                    reverse("office_adoption_act", args=(owner.organism_id, office, binding, version.version_number))):
            with self.subTest(url=url):
                response = client.get(url)
                response.close()
                actual = (response.status_code, observation_footprint(owner), _engine_facts(owner.organism_id))
                self.assertEqual(actual, (200, *before), "Closing a lineage read must preserve CARE and due-work footprints.")


class ButtonSpacingTests(SimpleTestCase):
    def test_button_row_after_a_card(self):
        """Standalone command rows supply two 22px insets and clear the adjacent elements’ facing margins."""
        css = (settings.BASE_DIR / "core/static/core/f0.css").read_text(encoding="utf-8")
        selector = ":is(main,.record-section)>:is(.link-row,.discussion-actions,.button-row):has(>.button)"
        start = css.find(selector + "{")
        block = css[start:].split("}", 1)[0]
        self.assertTrue(start >= 0 and "padding-block:22px" in block and "margin-block:0" in block,
                        f"Reading the served CSS should give every standalone button row two additive 22px gaps. Found {block!r}.")
        for neighbor, prop in ((":is(main,.record-section)>:has(+:is(.link-row,.discussion-actions,.button-row)>.button)", "margin-block-end"),
                               (selector+"+*", "margin-block-start")):
            actual = declarations(css, neighbor).get(prop)
            self.assertEqual(actual, "0", f"Reading the adjacent element for {neighbor} should clear {prop}. Got {actual!r}.")


@override_settings(ALLOWED_HOSTS=["testserver"], PASSWORD_HASHERS=FIXTURE_HASHERS)
class EntryAccountTests(TransactionTestCase):
    def test_historical_setting_accounts(self):
        """Each setting entry describes the change at its own act after the setting changes again."""
        owner, founder, office, _, _, _ = approved_office(board_seats=0)
        off, on = uuid4(), uuid4()
        set_choice(owner, founder, False, key=off)
        set_choice(owner, founder, True, prior=off, key=on)
        client = signed_in(founder)
        for key, word in ((off, "off"), (on, "on")):
            with self.subTest(change=word):
                response = client.get(entry_url(owner, office, "setting_change", key))
                words = main_words(response)
                sentence = f"The organisation turned CARE (AI assistance) {word}."
                actual = (response.status_code, sentence.encode() in response.content and f"CARE assistance turned {word}" in words)
                self.assertEqual(actual, (200, True), f"Opening the {word} act after the later On choice should show its own account; got {actual}.")

    def test_topic_opening_account(self):
        """An office-linked Topic opens a readable entry for its original opening."""
        owner, founder, office, _, _, _ = approved_office(board_seats=0)
        scope = dict(credential=founder.credential, organism_uuid=owner.organism_id)
        circle = circle_commands.form(**scope, circle_uuid=uuid4(), kind="GENERIC",
                                      purpose="Office discussion", request_uuid=uuid4())
        category = pins.discussion_category(owner, founder, circle.circle_uuid)
        request = pins.public_start_args(owner, founder, circle, category)
        opened = discussion_posts.start_topic(**request, office_definition_uuid=office)
        response = signed_in(founder).get(entry_url(owner, office, "topic", opened["act"]))
        actual = (response.status_code, b"Topic started" in response.content,
                  b"A member started a Topic about this office." in response.content)
        self.assertEqual(actual, (200, True, True), f"Opening the admitted Topic's founding act should show its heading and account; got {actual}.")

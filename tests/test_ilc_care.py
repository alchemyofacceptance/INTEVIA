"""Exercise the historical CARE observation through its admitted office entry."""
from contextlib import ExitStack
from importlib import import_module
from html import unescape
from unittest.mock import patch
from urllib.parse import urlsplit
from uuid import uuid4

from django.db import DatabaseError, connection
from django.test import TransactionTestCase, override_settings
from django.urls import reverse

from src.intevia.services import library_laws, office_record
from tests.glossary_read import record_links
from tests import test_office_record_guards as guards
from tests.office_record_support import approved_office, a1_adopt_policy
from tests.test_f0_ui import Markup
from tests.test_ilc_entry import entry_url
from tests.test_office_record_services import display_args, set_choice
from tests.test_uc1_office_page import signed_in
from tests.test_uc2_pages import FIXTURE_HASHERS


def observed_office():
    owner, reader, office, _, version, binding = approved_office(board_seats=0)
    page = office_record.office_record(**display_args(owner, reader, office))
    row, = (r for r in page["history"] if r["kind"] == "care_observation")
    return owner, reader, office, version, binding, row


def apply_writer(operation):
    with connection.schema_editor(atomic=True) as editor:
        operation(None, editor)


@override_settings(ALLOWED_HOSTS=["testserver"], PASSWORD_HASHERS=FIXTURE_HASHERS)
class CareEntryTests(TransactionTestCase):
    ISOLATION_FULL_CAPTURE = True

    def test_system_roles(self):
        """I19. Opening a real post-0113 observation attributes both recorded roles to CARE and no role to the requester. Pinned office views with assistance On or Off must withhold the CARE words, history label, summary and link."""
        owner, reader, office, _, _, row = observed_office()
        client = signed_in(reader)
        url = entry_url(owner, office, row["kind"], row["ilc_link"])
        response = client.get(url)
        self.assertEqual(response.status_code, 200, "An admitted observation must open.")
        roles = response.context["entry"]["roles"]
        self.assertEqual(roles, {"Actor": "No actor", "Composer": "CARE", "Enterer": "CARE"})
        self.assertContains(response, "<dt>Enterer</dt><dd>CARE</dd>", html=True)
        with connection.cursor() as cur:
            cur.execute("SELECT display_name FROM public.core_identityresolution WHERE identity_id=%s", [reader.pk])
            name, = cur.fetchone()
        card, = Markup(response.content.decode()).select("article", classes=("office-observation",))
        self.assertNotIn(name, card["text"], "The opener has no place in the post-0113 observation card.")
        missing = client.get(entry_url(owner, uuid4(), row["kind"], row["ilc_link"]))
        with patch.object(library_laws, "our_law_version", side_effect=library_laws.LawReadUnavailable):
            denied = client.get(url)
        self.assertEqual(missing.status_code, 404)
        self.assertEqual((denied.status_code, denied.content), (404, missing.content))
        self.assertNotIn(row["words"].encode(), denied.content)
        from tests.test_ilc_entry import pinned_reader
        member = signed_in(pinned_reader(owner, reader, office))
        for enabled in (True, False):
            if not enabled:
                set_choice(owner, reader, False)
            with self.subTest(enabled=enabled):
                restricted = member.get(url)
                unknown = member.get(entry_url(owner, office, row["kind"], uuid4()))
                self.assertEqual(unknown.status_code, 404)
                self.assertEqual((restricted.status_code, restricted.content), (404, unknown.content))
                limited = member.get(reverse("office_page", args=(owner.organism_id, office)))
                self.assertEqual(limited.status_code, 200)
                self.assertNotIn(row["words"], unescape(limited.content.decode()))
                self.assertNotContains(limited, 'CARE recorded an observation here. You can read it in the ILC while assistance is off.')
                self.assertFalse(Markup(limited.content.decode()).select("span", classes=("office-care-label",)))
                self.assertNotContains(limited, "Observation recorded")
                self.assertNotContains(limited, url)

    def test_on_keeps_history_without_exact_destination(self):
        """F1. A real observation on an admitted office stays readable On when the exact LAW version refuses or mismatches. The row keeps its words and citation, offers the ruled unavailable wording and releases neither a direct entry nor an Off summary."""
        owner, reader, office, version, binding, stored = observed_office()
        client = signed_in(reader)
        home = reverse("office_page", args=(owner.organism_id, office))
        link = entry_url(owner, office, stored["kind"], stored["ilc_link"])
        good = Markup(client.get(home).content.decode())
        self.assertEqual(sum(urlsplit(a["attrs"]["href"]).path == link for a in good.select("a")), 1, "The ordinary admitted destination must first be live.")
        target, status = library_laws.our_law_version(credential=reader.credential, organism_uuid=owner.organism_id,
                                                      binding=binding, version_number=version.version_number)
        faults = [("refusal", {"side_effect": library_laws.LawReadUnavailable})]
        for field in ("act", "version", "library_reference"):
            faults.append((field, {"return_value": (dict(target, **{field: uuid4()}), status)}))
        for name, fault in faults:
            with self.subTest(fault=name), patch.object(library_laws, "our_law_version", **fault):
                response = client.get(home)
                self.assertEqual(response.status_code, 200)
                dom = Markup(response.content.decode())
                receipts = [item for item in dom.select("li") if dom.select("span", within=item, classes=("office-care-label",))]
                self.assertEqual(len(receipts), 1, "The original admitted CARE row must stay visible with On.")
                receipt, = receipts
                self.assertIn(stored["words"], receipt["text"])
                source = f'Source: clause “{stored["source_locator"]}”, version {stored["source_version"]}'
                self.assertIn(source, receipt["text"])
                self.assertIn("This ILC entry is unavailable to you.", receipt["text"])
                self.assertFalse(record_links(dom, within=receipt), "An unproved observation must offer no record link.")
                self.assertEqual(client.get(link).status_code, 404)
        set_choice(owner, reader, False)
        with patch.object(library_laws, "our_law_version", side_effect=library_laws.LawReadUnavailable):
            off = client.get(home)
            self.assertEqual(off.status_code, 200)
            self.assertNotContains(off, "Observation recorded")
            self.assertNotContains(off, link)

    def test_off_history_fault_preserves_human_facts(self):
        """F2. A non-retryable database fault in an admitted Off history read yields the facts-only office page. The trustee retains the human history and office facts and sees neither a CARE row nor its stored words."""
        owner, reader, office, _, _, stored = observed_office()
        set_choice(owner, reader, False)
        client = signed_in(reader)
        client.raise_request_exception = False
        home = reverse("office_page", args=(owner.organism_id, office))
        admitted = client.get(home)
        self.assertContains(admitted, 'CARE recorded an observation here. You can read it in the ILC while assistance is off.')
        reference = admitted.context["record"]
        human = [r for r in reference["history"] if r["kind"] != "care_observation"]
        self.assertTrue(reference["tenure"] and human)
        with patch.object(office_record, "_observation_history", side_effect=DatabaseError("history unavailable")) as failed:
            response = client.get(home)
        self.assertEqual(response.status_code, 200, "An Off CARE history failure must deliver the human office page.")
        self.assertEqual(failed.call_count, 1, "The facts-only fallback must not retry the failed optional query.")
        retained = response.context["record"]
        self.assertEqual(retained["history"], human)
        for key in ("office", "tenure", "decisions", "provisions", "topics"):
            self.assertEqual(retained[key], reference[key])
        self.assertContains(response, "The organisation turned CARE (AI assistance) off.",
                            msg_prefix="The human choice must survive the failed history read in plain text")
        self.assertNotContains(response, "Observation recorded")
        self.assertNotIn(stored["words"], unescape(response.content.decode()))

    def test_legacy_roles(self):
        """I20. An actual human-entered observation survives the 0113 upgrade. Its entry preserves the unestablished Composer and uses the fallback after the Enterer’s name is severed. The full rendered page withholds that name."""
        edge = guards.CareRequesterMigrationTests()
        with ExitStack() as restore:
            for module in ("0139_care_offer_uptake", "0138_care_discussion_guidance"):
                writer = import_module("core.migrations." + module)
                apply_writer(writer.uninstall)
                restore.callback(apply_writer, writer.install)
            edge.step(False)
            restore.callback(edge.restore_head)
            owner, reader, key = guards.committed_observation(legacy=True)
        with connection.cursor() as cur:
            cur.execute("""SELECT o.definition_uuid,r.display_name
                           FROM public.core_careofficeobservation o
                           JOIN public.core_identityresolution r ON r.identity_id=o.requester_id
                           WHERE o.event_uuid=%s""", [key])
            office, name = cur.fetchone()
        response = signed_in(reader).get(entry_url(owner, office, "care_observation", key))
        self.assertEqual(response.status_code, 200)
        roles = response.context["entry"]["roles"]
        self.assertEqual(roles, {"Actor": "No actor", "Composer": "Not established in this record", "Enterer": name})
        self.assertContains(response, name)
        from tests.test_law_acts import add_member
        other = signed_in(add_member(owner))
        url = entry_url(owner, office, "care_observation", key)
        self.assertEqual(other.get(url).context["entry"]["roles"]["Enterer"], name)
        with connection.cursor() as cursor:
            cursor.execute("DELETE FROM public.core_identityresolution WHERE identity_id=%s", [reader.pk])
            cursor.execute("SELECT EXISTS (SELECT FROM public.core_identityresolutionsevered WHERE identity_id=%s)",
                           [reader.pk])
            severed, = cursor.fetchone()
        self.assertTrue(severed)
        after = other.get(url)
        self.assertEqual(after.status_code, 200)
        self.assertEqual(after.context["entry"]["roles"], {"Actor": "No actor",
                         "Composer": "Not established in this record", "Enterer": "Name not available to you"})
        self.assertNotIn(name, after.context["entry"]["roles"].values())
        self.assertNotContains(after, name)


    def test_historical_clause(self):
        """I22. After a changed successor takes effect, the receipt quotes the exact old sentence and clause and the anchor opens the old version."""
        owner, reader, office, version, binding, row = observed_office()
        with connection.cursor() as cur:
            cur.execute("SELECT clause_text FROM public.core_careofficeobservation WHERE event_uuid=%s", [row["ilc_link"]])
            clause, = cur.fetchone()
        extra = " The Board approves payments during a vacancy."
        _, _, result = a1_adopt_policy(owner, reader, version.resource.resource_id, version.content + extra,
                                      prior_version=version, prior_binding=binding)
        self.assertEqual(result.status, "ADOPT")
        client = signed_in(reader)
        response = client.get(entry_url(owner, office, row["kind"], row["ilc_link"]))
        self.assertEqual(response.status_code, 200)
        entry = response.context["entry"]
        self.assertEqual((entry["clause"], entry["words"]), (clause, row["words"]))
        quote, = Markup(response.content.decode()).select("blockquote")
        self.assertEqual(quote["text"], clause.lstrip(), "Display omits leading whitespace while the stored clause remains exact.")
        path = reverse("organisation_law_version", args=(owner.organism_id, binding, version.version_number))
        self.assertContains(response, path + "#clause-" + row["source_locator"])
        target = client.get(path)
        self.assertContains(target, 'id="clause-' + row["source_locator"] + '"')
        self.assertIn(clause.strip(), unescape(target.content.decode()))
        self.assertNotContains(target, extra.strip())

    def test_openable_while_off(self):
        """I21. With assistance On and Off the signed office link opens the same admitted historical path. With Off, its entry initially encloses all words, times, roles and source in one closed native disclosure."""
        from tests.test_f0_ui import Markup

        owner, reader, office, _, _, row = observed_office()
        url = entry_url(owner, office, row["kind"], row["ilc_link"])
        client = signed_in(reader)
        home = reverse("office_page", args=(owner.organism_id, office))
        for enabled in (True, False):
            if not enabled:
                set_choice(owner, reader, False)
            history = Markup(client.get(home).content.decode())
            links = [n for n in history.select("a") if n["text"] == "View in ILC" and urlsplit(n["attrs"]["href"]).path == url]
            self.assertEqual(len(links), 1, "The history must supply one exact observation link with either setting.")
            link, = links
            receipt = client.get(link["attrs"]["href"])
            self.assertEqual(receipt.status_code, 200)
            dom = Markup(receipt.content.decode())
            card, = dom.select("article", classes=("office-observation",))
            details = dom.select("details", within=card)
            if enabled:
                self.assertFalse(details)
                self.assertIn(row["words"], card["text"])
            else:
                box, = details
                self.assertNotIn("open", box["attrs"], "Off must initially keep the observation closed.")
                self.assertEqual([s["text"] for s in dom.select("summary", within=box)], ["Show CARE observation"])
                for field in ("words", "clause"):
                    self.assertIn(receipt.context["entry"][field].strip(), box["text"])
                self.assertEqual(len(dom.select("time", within=box)), 2)
                self.assertEqual([d["text"] for d in dom.select("dt", within=box)],
                                 ["Effective", "Recorded", "Actor", "Composer", "Enterer"])
                self.assertEqual(dom.select("a", within=card), dom.select("a", within=box))

    def test_no_off_live_advice(self):
        """I24. The same reader sees live CARE On and only its history summary Off. An Off history read must never enter the live claim branch."""
        from tests.test_f0_ui import Markup

        owner, reader, office, _, _, row = observed_office()
        client = signed_in(reader)
        home = reverse("office_page", args=(owner.organism_id, office))
        on = client.get(home)
        self.assertTrue(Markup(on.content.decode()).select("aside", classes=("office-observation",)))
        set_choice(owner, reader, False)
        with patch.object(office_record, "_attach_observation", wraps=office_record._attach_observation) as live:
            response = client.get(home)
        self.assertEqual(live.call_count, 0, "An admitted historical observation must not activate live guidance.")
        self.assertNotIn("observation", response.context["record"]["care"])
        self.assertFalse(Markup(response.content.decode()).select("aside", classes=("office-observation",)))
        self.assertNotIn(row["words"], unescape(response.content.decode()))
        summary, = [r for r in response.context["record"]["history"] if r["kind"] == row["kind"]]
        self.assertTrue(summary["summary_only"])
        self.assertFalse({"words", "source_locator", "source_version", "clause_text"}.intersection(summary))

    def due_observation(self):
        from core.management.commands.setup_alpha_trustee import DUTIES_TEXT
        from tests.office_record_support import a1_definition, record_office
        from tests.test_timed_events import _ended_terms

        owner, reader, _, _, _ = _ended_terms(("Secretary",))
        resource = "duties-" + uuid4().hex
        version, _, _ = a1_adopt_policy(owner, reader, resource, DUTIES_TEXT)
        office = record_office(owner, reader, a1_definition(resource, version.version_number))
        page = office_record.office_record(**display_args(owner, reader, office))
        key = page["care"]["observation"]["event_ref"]
        set_choice(owner, reader, False)
        with connection.cursor() as cur:
            cur.execute("SELECT count(*) FROM public.te_elect_term_due(%s,public.intevia_clock_statement())", [owner.pk])
            self.assertGreater(cur.fetchone()[0], 0, "This office needs actual outstanding term work.")
        return owner, signed_in(reader), entry_url(owner, office, "care_observation", key)

    @override_settings(INTEVIA_TIMED_EVENTS_WAKE=True)
    def test_read_is_inert(self):
        """I23a. With a real term due, repeat GET and HEAD, close each response and compare the chain head, events, observation details, CARE guidance receipts and engine state. The entry never calls office presentation."""
        from tests.office_record_support import observation_footprint
        from tests.test_timed_events import _engine_facts

        owner, client, url = self.due_observation()

        def footprint():
            with connection.cursor() as cur:
                cur.execute("""SELECT ARRAY(SELECT event_uuid FROM public.core_livingorganismevent
                                            WHERE living_organism_id=%s ORDER BY event_uuid),
                                      ARRAY(SELECT receipt FROM public.core_c500guidance ORDER BY receipt)""", [owner.pk])
                return cur.fetchone(), observation_footprint(owner), _engine_facts(owner.organism_id)

        baseline = footprint()
        with patch.object(office_record, "_attempt", wraps=office_record._attempt) as attempt:
            for visit in (client.get, client.head, client.get, client.head):
                response = visit(url)
                self.assertEqual(response.status_code, 200)
                response.close()
                self.assertEqual(footprint(), baseline, "Closing an Off observation read must preserve due work and records.")
        self.assertEqual(attempt.call_count, 0, "ILC entry reads never call office presentation.")

    @override_settings(INTEVIA_TIMED_EVENTS_WAKE=True)
    def test_no_wake_bound(self):
        """I23b. A CARE entry with assistance Off and actual due work binds no engine callback on GET or HEAD."""
        from src.intevia.services import timed_events_handoff as handoff

        _, client, url = self.due_observation()
        with patch.object(handoff, "bind", wraps=handoff.bind) as bound:
            for visit in (client.get, client.head):
                response = visit(url)
                self.assertEqual(response.status_code, 200)
                response.close()
                self.assertEqual(bound.call_count, 0, "No timed wake may be bound to the CARE history response.")

"""Witness the roles and names released to the reader of an office lineage entry."""
import json
from unittest.mock import patch
from uuid import uuid4

from django.core.exceptions import ObjectDoesNotExist
from django.db import connection
from django.test import SimpleTestCase, TransactionTestCase, override_settings

from core import models
from src.intevia.services import care_assistance, cq, discussion, ilc_roles, ilc_sources
from src.intevia.services.library_laws import LawReadUnavailable
from src.intevia.services.member_navigation import NavigationUnavailable
from tests import cq_settings_support as motions, s015_0021_support as support, test_cq_clarity as clarity
from tests.ilc_entry_support import appoint_coordinator, joint_office
from tests.office_record_support import approved_office
from tests.test_ilc_entry import entry_url
from tests.test_law_acts import add_member
from tests.test_office_record_services import set_choice
from tests.test_uc1_office_page import signed_in
from tests.test_uc2_pages import FIXTURE_HASHERS


class StateTests(SimpleTestCase):
    def test_states_are_distinct(self):
        """I08. Absence, uncertainty, transport and an admitted but unnamed person have separate role labels."""
        event = dict(actor_state="NONE", actor_id=None, composer_state="NOT_ESTABLISHED", composer_identity_id=None,
                     enterer_identity_id=None, coordinator_choice=False)
        cases = [
            ({}, ("No actor", "Not established in this record", "Not established in this record")),
            ({"actor_state": "NOT_ESTABLISHED", "composer_state": "NA_TRANSPORT", "enterer_identity_id": 3},
             ("Not established in this record", "Does not apply to this entry", "Name not available to you")),
            ({"actor_state": "PARTY", "actor_id": 1, "composer_state": "REFERENCE", "composer_identity_id": 2,
              "enterer_identity_id": 3}, ("Mira Alder", "Rowan Fell", "Name not available to you")),
            ({"actor_state": "LIVING_ORGANISM"}, ("Alder Beck", "Not established in this record", "Not established in this record")),
        ]
        for fields, expected in cases:
            with self.subTest(fields=fields):
                roles = ilc_roles._role_labels(event | fields, "Alder Beck", {1: "Mira Alder", 2: "Rowan Fell"})
                actual = tuple(roles[key] for key in ("Actor", "Composer", "Enterer"))
                self.assertEqual(actual, expected, f"Reading the recorded states {fields} should give {expected}; got {actual}.")

    def test_result_name_requires_exact_grant(self):
        """F3. Only named reporting and an admitted address for this exact result permit its Enterer to be named."""
        result, other = uuid4(), uuid4()
        for address, reporting, expected in (
            ((), "NAMED", False), ((other,), "NAMED", False), ((result,), None, False),
            ((result,), "TOTALS_ONLY", False), ((result,), "NAMED", True),
        ):
            with self.subTest(address=address, reporting=reporting):
                event = {"action": "RECORD_CQ", "result_uuid": result, "reporting": reporting}
                actual = ilc_roles._may_name_enterer(event, {"result_address": address})
                self.assertEqual(actual, expected, f"Resolving a name with grant {address} and reporting {reporting} should give {expected}; got {actual}.")

    def test_setting_name_grant_is_boolean(self):
        """Q2. An exact Coordinator choice returns True. A mismatched or missing receipt returns False."""
        for choice in (True, False, None):
            with self.subTest(choice=choice):
                grant = ilc_roles._may_name_enterer({"action": "SET_CARE_ASSISTANCE", "coordinator_choice": choice}, {})
                self.assertIs(grant, choice is True, f"Resolving the setting grant with receipt match {choice!r} should return {choice is True!r}; got {grant!r}.")


@override_settings(ALLOWED_HOSTS=["testserver"], PASSWORD_HASHERS=FIXTURE_HASHERS)
class RoleTests(TransactionTestCase):
    topic = clarity.CQClarityTests.topic

    def check_result_roles(self, reporting, *, change_to_named=False):
        owner, carrier, office, child = joint_office(self, reporting)
        publication = discussion._rows("""
            SELECT fact.version_id FROM public.core_libpublicationfact fact
              JOIN public.core_cqact impl ON impl.organism_id=fact.organism_id AND impl.operation='IMPLEMENT'
                   AND impl.request->>'result'=fact.operation_uuid::text
             WHERE fact.organism_id=%s AND fact.kind='PUBLICATION' AND fact.operation_uuid=%s AND impl.act_uuid=%s
        """, [owner.pk, child["result"], child["implementation"]])
        self.assertEqual(publication, [{"version_id": child["adopted_version"]}],
                         f"The {reporting} vote should publish the adopted version in the same implementation; got {publication}.")
        reader = add_member(owner)
        client = signed_in(reader)
        organisation = models.LOFoundingContentVersion.objects.get(living_organism=owner, version=1).name
        expected_name = carrier.display_name if reporting == "NAMED" else "Name not available to you"
        for later_read in ((False, True) if change_to_named else (False,)):
            if later_read:
                scope = {"credential": carrier.credential, "organism_uuid": owner.organism_id}
                before = cq.settings(**scope)
                motions.configure(self, scope, {"reporting": "NAMED"}, before["version"])
                board = models.Circle.objects.get(parent_organism=owner, kind="GOVERNANCE")
                states = (before["settings"]["reporting"], cq.settings(**scope)["settings"]["reporting"],
                          cq.settings(**scope, circle_uuid=board.circle_uuid)["settings"]["reporting"])
                self.assertEqual(states, ("TOTALS_ONLY", "NAMED", "NAMED"),
                                 f"Changing reporting after settlement should move the organisation and Board to named reporting; got {states}.")
            for kind, key in (("decision", child["result"]), ("law_adoption", child["implementation"])):
                with self.subTest(later_read=later_read, kind=kind):
                    response = client.get(entry_url(owner, office, kind, key))
                    entry = response.context.get("entry") or {}
                    actual = (response.status_code, entry.get("roles"), carrier.display_name.encode() in response.content)
                    expected = (200, {"Actor": organisation, "Composer": "Does not apply to this entry",
                                      "Enterer": expected_name}, reporting == "NAMED")
                    self.assertEqual(actual, expected, f"Opening the {kind} under {reporting} should give {expected}; got {actual}.")
                    if reporting == "TOTALS_ONLY":
                        private = {"display name": carrier.display_name, "canonical username": carrier.canonical_username,
                                   "credential username": carrier.credential.username, "identity key": str(carrier.identity_id)}
                        self.assertEqual(len(set(private.values())), 4, "Preparing the totals-only witness should give four distinct fixture identifiers.")
                        exposed = [field for field, value in private.items() if value.encode() in response.content]
                        self.assertEqual(exposed, [], f"Reading the historic totals-only {kind} should reveal none of the Enterer's identifiers; found {exposed}.")
                    for role, value in expected[1].items():
                        self.assertContains(response, f"<dt>{role}</dt><dd>{value}</dd>", html=True,
                                            msg_prefix=f"The released {kind} under {reporting} must display {role} as {value}")

    def test_actual_roles(self):
        """I07/F3. A named joint vote and its publishing/adopting implementation distinguish the organisation from the human carrier."""
        self.check_result_roles("NAMED")

    def test_totals_only(self):
        """F3. At totals-only settlement and after the organisation switches to named reporting, the decision and its implementation keep the Enterer role and withhold the display name, canonical username, credential username and identity key."""
        register = support.register_test_learner

        def register_fixture(**fields):
            if fields["username"].startswith("law-founder-"):
                fields.update(username="ILC-F3-Test-Carrier", display_name="Historic vote carrier")
            return register(**fields)

        with patch.object(support, "register_test_learner", side_effect=register_fixture):
            self.check_result_roles("TOTALS_ONLY", change_to_named=True)

    def test_setting_authority(self):
        """I09. Another member sees the recorded organisation acting through its Organisation Coordinator and the chooser as Enterer."""
        owner, founder, office, _, _, _ = approved_office(board_seats=0)
        key = uuid4()
        set_choice(owner, founder, False, key=key)
        reader = add_member(owner)
        response = signed_in(reader).get(entry_url(owner, office, "setting_change", key))
        organisation = models.LOFoundingContentVersion.objects.get(living_organism=owner, version=1).name
        expected = {"Actor": organisation + ", acting through its Organisation Coordinator",
                    "Composer": "Does not apply to this entry", "Enterer": founder.display_name}
        actual = response.context["entry"]["roles"]
        self.assertEqual(actual, expected, f"Reading the Coordinator's switch as another member should give {expected}; got {actual}.")

    def test_setting_capacity_requires_receipt(self):
        """I09. Without its own office receipt the setting envelope identifies the organisation alone and cannot release the chooser's name."""
        owner, founder, office, _, _, _ = approved_office(board_seats=0)
        key = uuid4()
        set_choice(owner, founder, False, key=key)
        client = signed_in(add_member(owner))

        def remove_receipt(execute, sql, params, many, context):
            return execute(sql.replace("AND s.act_uuid=e.event_uuid", "AND false"), params, many, context)

        with connection.execute_wrapper(remove_receipt):
            response = client.get(entry_url(owner, office, "setting_change", key))
        roles = response.context["entry"]["roles"]
        organisation = models.LOFoundingContentVersion.objects.get(living_organism=owner, version=1).name
        actual = (roles["Actor"], roles["Enterer"])
        expected = (organisation, "Name not available to you")
        self.assertEqual(actual, expected, f"Reading the admitted envelope without its receipt should give {expected}; got {actual}.")

    def test_coordinator_receipt_matches_each_part_of_the_event(self):
        """Q2. An exact receipt releases the suffix and name. A wrong kind, route, office, Circle, authority or receipt organisation, event, actor, enterer or decision reference withholds both."""
        owner, founder, office, _, _, _ = approved_office(board_seats=0)
        other = add_member(owner)
        key = uuid4()
        set_choice(owner, founder, False, key=key)
        client = signed_in(other)
        url = entry_url(owner, office, "setting_change", key)
        organisation = models.LOFoundingContentVersion.objects.get(living_organism=owner, version=1).name
        original, = discussion._rows("SELECT authority_source FROM public.core_careassistancesettingact WHERE act_uuid=%s", [key])
        authority = original["authority_source"]
        cases = (
            ("exact", {}, {}),
            ("office kind", {"kind": "CIRCLE"}, {}),
            ("Coordinator route", {"route": "OTHER"}, {}),
            ("office reference", {"reference": str(uuid4())}, {}),
            ("Circle scope", {"circle": str(uuid4())}, {}),
            ("authority organisation", {"organism": str(uuid4())}, {}),
            ("receipt organisation", {}, {"organism_id": owner.pk + 1}),
            ("receipt event", {}, {"act_uuid": str(uuid4())}),
            ("actor versus enterer", {}, {"actor_id": other.pk}),
            ("event enterer", {}, {"actor_id": other.pk, "enterer_id": other.pk}),
            ("decision reference", {}, {}),
        )
        for case, authority_changes, receipt_changes in cases:
            with self.subTest(case=case):
                # Project just the role query's inputs. Native write guards and the office grant still run normally.
                # For an altered authority, keep its digest coherent to isolate the individual comparison.
                def project_receipt(execute, sql, params, many, context):
                    if "AS coordinator_choice" not in sql:
                        return execute(sql, params, many, context)
                    projection = """
                        WITH sample_receipt AS (
                            SELECT (jsonb_populate_record(original, %s::jsonb)).*
                              FROM public.core_careassistancesettingact original WHERE original.act_uuid=%s
                        ), sample_event AS (
                            SELECT (jsonb_populate_record(original, jsonb_build_object('authority_decision_reference',
                                CASE WHEN %s THEN 'different decision' ELSE
                                    public.care_setting_decision(sample.authority_source,sample.fingerprint) END))).*
                              FROM public.core_livingorganismevent original CROSS JOIN sample_receipt sample
                             WHERE original.event_uuid=%s
                        )
                    """
                    sql = sql.replace("public.core_livingorganismevent e", "sample_event e").replace(
                        "public.core_careassistancesettingact s", "sample_receipt s")
                    overrides = {"authority_source": authority | authority_changes, **receipt_changes}
                    return execute(projection + sql, [json.dumps(overrides), key, case == "decision reference", key, *params], many, context)

                with connection.execute_wrapper(project_receipt):
                    response = client.get(url)
                roles = response.context["entry"]["roles"]
                actual = (response.status_code, roles["Actor"], roles["Enterer"])
                expected = ((200, organisation + ", acting through its Organisation Coordinator", founder.display_name)
                            if case == "exact" else (200, organisation, "Name not available to you"))
                self.assertEqual(actual, expected, f"Reading a setting with {case} should yield {expected}; got {actual}.")

    def test_blank_resolution_has_no_display_name(self):
        """A space-only resolution for the recorded Coordinator leaves the Enterer label visible with the withheld-name wording."""
        owner, founder, office, _, _, _ = approved_office(board_seats=0)
        key = uuid4()
        set_choice(owner, founder, False, key=key)
        client = signed_in(add_member(owner))
        with connection.cursor() as cursor:
            cursor.execute("UPDATE public.core_identityresolution SET display_name=%s WHERE identity_id=%s", ["   ", founder.pk])
        response = client.get(entry_url(owner, office, "setting_change", key))
        self.assertContains(response, "<dt>Enterer</dt><dd>Name not available to you</dd>", html=True,
                            msg_prefix="Reading a receipt with a space-only display name should retain the Enterer and show the withheld-name wording")

    def test_historical_chooser(self):
        """F7. After a second Coordinator changes CARE, both entries name the person who made that particular choice."""
        owner, first, office, _, _, _ = approved_office(board_seats=0)
        second = add_member(owner)
        appoint_coordinator(owner, first, second)
        off, on = uuid4(), uuid4()
        set_choice(owner, first, False, key=off)
        set_choice(owner, second, True, prior=off, key=on)
        client = signed_in(second)
        for key, chooser in ((off, first), (on, second)):
            response = client.get(entry_url(owner, office, "setting_change", key))
            actual = response.context["entry"]["roles"]["Enterer"]
            self.assertEqual(actual, chooser.display_name, f"Reopening the {'old' if key == off else 'latest'} choice should name its own chooser {chooser.display_name}; got {actual}.")

    def test_severed_person(self):
        """I10. Severing the chooser's resolution retains the Enterer role without revealing an old name, login or identity reference."""
        owner, founder, office, _, _, _ = approved_office(board_seats=0)
        key = uuid4()
        set_choice(owner, founder, False, key=key)
        client = signed_in(add_member(owner))
        url = entry_url(owner, office, "setting_change", key)
        before = client.get(url).context["entry"]["roles"]["Enterer"]
        with connection.cursor() as cursor:
            cursor.execute("DELETE FROM public.core_identityresolution WHERE identity_id=%s", [founder.pk])
            cursor.execute("SELECT EXISTS (SELECT FROM public.core_identityresolutionsevered WHERE identity_id=%s)", [founder.pk])
            severed, = cursor.fetchone()
        response = client.get(url)
        actual = (before, severed, response.context["entry"]["roles"]["Enterer"],
                  any(value.encode() in response.content for value in
                      (founder.display_name, founder.canonical_username, founder.credential.username, str(founder.identity_id))))
        expected = (founder.display_name, True, "Former member", False)  # Direction 180: every reader of a removed person says so.
        self.assertEqual(actual, expected, f"Opening the switch after severance should show {expected}; got {actual}.")

    def test_read_refusals(self):
        """H3. An absent source object or a denied source read yields the same private page as an unknown key."""
        owner, founder, office, _, _, _ = approved_office(board_seats=0)
        client = signed_in(founder)
        url = entry_url(owner, office, "setting_change", uuid4())
        missing = client.get(url)
        errors = (discussion.DiscussionUnavailable(), LawReadUnavailable(), NavigationUnavailable(),
                  care_assistance.SettingRefused("CARE_SETTING_UNAVAILABLE"), ObjectDoesNotExist())
        for error in errors:
            with self.subTest(error=type(error).__name__), patch("core.ilc_pages.ilc_entry_read", side_effect=error):
                response = client.get(url)
                actual = (response.status_code, response.content == missing.content)
                self.assertEqual(actual, (404, True), f"Opening a record refused by {type(error).__name__} should give the same private 404; got {actual}.")

    def test_missing_decision_detail(self):
        """H3. Without matching decision detail, the unproved source retains its row, owner and address, has no event or lineage reference and returns HTTP 404."""
        owner, founder, office, _, _, _ = approved_office(board_seats=0)
        key = uuid4()
        address = ilc_sources.OfficeSourceAddress(owner.organism_id, office, "decision", key)
        admitted_row = {"kind": "decision", "source_link": key, "ilc_link": key}
        page = {"history": [admitted_row.copy()], "decisions": []}
        with patch.object(ilc_sources.office_record, "_human_office_page", return_value=(page, {})):
            source = ilc_sources.resolve_office_source(credential=founder.credential, address=address)
            response = signed_in(founder).get(entry_url(owner, office, "decision", key))
        actual = (source.get("row"), source.get("owner_id"), source.get("address"),
                  source["state"], source["event_uuid"], source["lineage_reference"])
        expected = (admitted_row, owner.pk, address, "unproved", None, None)
        self.assertEqual(actual, expected, f"Resolving an unmatched history row should give {expected}; got {actual}.")
        self.assertEqual(response.status_code, 404, f"Opening the unproved decision address should return HTTP 404; got {response.status_code}.")

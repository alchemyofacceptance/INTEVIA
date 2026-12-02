"""The office Decisions and history links preserve their independently admitted return."""
from urllib.parse import urlsplit
from unittest.mock import patch

from django.test import RequestFactory, SimpleTestCase, TransactionTestCase, override_settings
from django.urls import reverse

from core import office_journey
from src.intevia.services import care_assistance
from tests import test_uc2_law_pages as law_pages
from tests.test_f0_ui import Markup
from tests.test_law_acts import add_member
from tests.test_uc1_office_page import office_path, signed_in
from tests.test_uc2_pages import FIXTURE_HASHERS


def area_links(response, section):
    page = Markup(response.content.decode())
    area, = page.select("section", **{"aria-labelledby": section})
    return [(a["text"].strip(), a["attrs"]["href"]) for a in page.select("a", within=area)]


@override_settings(ALLOWED_HOSTS=["testserver"], PASSWORD_HASHERS=FIXTURE_HASHERS, INTEVIA_TIMED_EVENTS_WAKE=False)
class OfficeJourneyTests(TransactionTestCase):
    def test_vote_and_law_return_to_the_section_that_opened_them(self):
        owner, reader, office, version, _ = law_pages.AdoptionBodyPageTests().board_adoption()
        client = signed_in(reader)
        path = office_path(owner, office)
        home = client.get(path, {"show": "20", "page": "1"})
        # In the path, a sentence that names the version carries the law link (HG capture G of 2 Dec 2026).
        names = {"office-decisions": ("View version 2",),
                 "office-history": ("Version 2 of the office provision", "version 2 of the Policy")}
        for section in ("office-decisions", "office-history"):
            links = area_links(home, section)
            law = next((url for name, url in links if name in names[section]), "")
            self.assertEqual(urlsplit(law).path, version,
                             f"Opening {section} should offer its exact v2 law {version}; got {law!r}.")
            vote = next((url for name, url in links if name == "View vote result"), "")
            self.assertTrue(vote, f"Opening {section} should offer the Board vote; got {links!r}.")
            back = path + ("?show=20&page=1" if section == "office-history" else "") + "#" + section
            for url in (law, vote):
                opened = client.get(url)
                actual = (opened.status_code, opened.context["office_return"])
                self.assertEqual((actual[0], (actual[1] or {}).get("url")), (200, back),
                                 f"Opening {urlsplit(url).path} from {section} should return to {back}; got {actual!r}.")
            if section == "office-decisions":
                other = signed_in(add_member(owner)).get(law)
                self.assertIsNone(other.context["office_return"],
                                  f"Reusing another reader's office link should omit its return; got {other.context['office_return']!r}.")
                with patch.object(care_assistance, "read_assistance",
                                  side_effect=care_assistance.SettingRefused("CARE_SETTING_UNAVAILABLE")):
                    denied = client.get(law)
                self.assertIsNone(denied.context["office_return"],
                                  f"Reopening a law after losing the office grant should omit the return; got {denied.context['office_return']!r}.")


class OfficeReturnTests(SimpleTestCase):
    def test_return_capability_is_bound_to_its_destination(self):
        from types import SimpleNamespace
        from uuid import uuid4

        org, office, law = uuid4(), uuid4(), uuid4()
        rf = RequestFactory()
        source = rf.get("/")
        source.user = SimpleNamespace(pk=9)
        url = office_journey.office_destination(source, office, "office-history",
                                               "organisation_law_version", (org, law, 2))
        wrong = rf.get(reverse("organisation_law_version", args=(org, uuid4(), 2)) + "?" + urlsplit(url).query)
        wrong.user = source.user
        with patch.object(care_assistance, "read_assistance", return_value={}):
            back = office_journey.office_return(wrong, org)
        self.assertIsNone(back, f"Copying an office return to a different law should discard it; got {back!r}.")

    def test_history_return_requires_the_same_reader_and_current_office_grant(self):
        from types import SimpleNamespace
        from uuid import uuid4

        org, office, law = uuid4(), uuid4(), uuid4()
        source = RequestFactory().get("/", {"show": "20", "page": "2"})
        source.user = SimpleNamespace(pk=7)
        link = office_journey.office_destination(source, office, "office-history",
                                                 "organisation_law_version", (org, law, 2))
        target = RequestFactory().get(link)
        target.user = source.user
        with patch.object(care_assistance, "read_assistance", return_value={}):
            actual = office_journey.office_return(target, org)
            expected = reverse("office_page", args=(org, office)) + "?show=20&page=2#office-history"
            self.assertEqual(actual["url"], expected, f"Returning to a paged history should restore {expected}; got {actual!r}.")
            target.user = SimpleNamespace(pk=8)
            foreign = office_journey.office_return(target, org)
            self.assertIsNone(foreign, f"A different member following the link should receive no office return; got {foreign!r}.")
        target.user = source.user
        with patch.object(care_assistance, "read_assistance",
                          side_effect=care_assistance.SettingRefused("CARE_SETTING_UNAVAILABLE")):
            denied = office_journey.office_return(target, org)
        self.assertIsNone(denied, f"Returning after current office access is lost must discard the link; got {denied!r}.")

    def test_superseded_binding_and_its_credits_reach_decisions_and_history(self):
        from datetime import datetime, timezone
        from uuid import uuid4
        from django.template.loader import render_to_string
        from src.intevia.services import office_policy_history
        from core.templatetags.f0_ui import office_timeline

        org, circle, thread, first, second, third = (uuid4() for _ in range(6))
        cut = datetime(2026, 11, 28, tzinfo=timezone.utc)
        origin = dict(relationship="OFFICE_BASIS", class_name="POLICY", binding=first,
                      adoption_record=uuid4(), version=1, status="cited_at_definition")
        page = dict(office={"board_full_name": "Board of Trustees"}, provisions=[origin], decisions=[], history=[])
        records = [dict(binding=b, version_number=n, act=uuid4(), at=cut, status=status,
                        adoption=dict(body="Board of Trustees · Trust", contributors=[writer], enterer="You",
                                      result_address=(org, circle, thread, b), vote_effective_at=cut, vote_recorded_at=cut))
                   for b, n, status, writer in [(third, 3, "In force now", "Rowan"), (second, 2, "Superseded", "Mira")]]
        with patch.object(office_policy_history, "cited_policy_records", return_value=records):
            office_policy_history.attach_to_office(None, org, page, owner_id=1)
        decision, = [d for d in page["decisions"] if d["result_uuid"] == second]
        history = [r for r in office_timeline(page)["rows"] if r.get("result_address", (None,))[-1] == second]
        addresses = [decision["law_address"], *(r["law_address"] for r in history)]
        self.assertEqual(addresses, [(org, second, 2)] * 3,
                         f"Opening the v2 vote, adoption and history after v3 must keep the v2 binding; got {addresses!r}.")
        projections = [decision["attribution"], *(r["attribution"] for r in history)]
        for facts in projections:
            html = render_to_string("core/components/policy_people.html", {"facts": facts})
            self.assertIn("<dd>Mira</dd>", html, f"Reading v2 after Rowan's successor must credit Mira; got {html!r}.")
            self.assertIn("<dd>You</dd>", html, f"Reading the entry as its authenticated enterer should show You; got {html!r}.")

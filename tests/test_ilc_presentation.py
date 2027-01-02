"""Exercise the shared header, causal history and exact adoption presentation."""
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch
from uuid import UUID, uuid4

from django.conf import settings
from django.template.loader import render_to_string
from django.test import TransactionTestCase, override_settings
from django.urls import reverse

from core import models
from src.intevia.services import office_record
from tests.ilc_entry_support import inherited_office, joint_office
from tests.office_record_support import approved_office
from tests.test_f0_ui import Markup
from tests.test_ilc_adoption import act_url
from tests.test_ilc_entry import entry_url
from tests.test_ilc_sources import adoption_event
from tests.test_law_acts import ordinary_birth
from tests.test_uc1_office_page import signed_in
from tests.test_uc2_pages import FIXTURE_HASHERS


@override_settings(ALLOWED_HOSTS=["testserver"], PASSWORD_HASHERS=FIXTURE_HASHERS)
class PresentationTests(TransactionTestCase):
    def test_shared_taglines(self):
        """W1. The sign-in welcome precedes its heading. The header tagline is universal brand: every page, the restricted one included, carries it once beside the brand, outside any link, with the brand and profile controls kept."""
        owner, reader = ordinary_birth(board_seats=0)
        login = self.client.get(reverse("login"))
        self.assertContains(login, '<p class="welcome-line">Find your people.</p>', html=True)
        self.assertLess(login.content.index(b"Find your people."), login.content.index(b"<h1>Sign in"))
        client = signed_in(reader)
        pages = (login, client.get(reverse("organisation_home", args=(owner.organism_id,))),
                 client.get(reverse("organisation_laws", args=(owner.organism_id,))))
        for response in pages:
            self.assertEqual(response.status_code, 200)
            dom = Markup(response.content.decode())
            bar, = dom.select("header", classes=("identity-bar",))
            self.assertEqual([n["text"].strip() for n in dom.select("a", within=bar, classes=("brand",))], ["INTEVIA"])
            tags = dom.select("span", within=bar, classes=("brand-tagline",))
            self.assertEqual([t["text"].strip() for t in tags], ["Decide together. Remember why."])
            self.assertFalse(any(p["tag"] == "a" for p in tags[0]["parents"]))
            self.assertEqual(len(dom.select("a", within=bar, classes=("profile-link",))), 1)
        models.Identity.objects.filter(pk=reader.pk).update(access_state=models.Identity.AccessState.RESTRICTED)
        response = client.get(reverse("restricted"))
        self.assertEqual(response.status_code, 200)
        restricted = Markup(response.content.decode())
        bar, = restricted.select("header", classes=("identity-bar",))
        brand, = restricted.select("span", within=bar, classes=("brand",))
        self.assertEqual(brand["text"].strip(), "INTEVIA")
        self.assertFalse(any(parent["tag"] == "a" for parent in brand["parents"]))
        self.assertEqual(len(restricted.select("a", within=bar, classes=("profile-link",))), 1)
        self.assertFalse(restricted.select("a", within=bar, classes=("brand",)))
        tags = restricted.select("span", within=bar, classes=("brand-tagline",))
        self.assertEqual([t["text"].strip() for t in tags], ["Decide together. Remember why."])
        templates = Path(settings.BASE_DIR)
        sources = {p.relative_to(templates).as_posix(): p.read_text(encoding="utf-8")
                   for p in templates.glob("*/templates/**/*.html")}
        self.assertEqual({name for name, text in sources.items() if "brand-tagline" in text},
                         {"core/templates/core/base.html", "core/templates/core/guest_page.html",
                          "core/templates/core/waiting_email_stop.html"},
                         "Only the shared header, and the two pages read without an account, may carry the tagline.")
        self.assertFalse([name for name, text in sources.items() if "identity_tagline" in text],
                         "No page may replace or remove the header tagline.")

    def test_marked_and_unmarked_law_text(self):
        """Render identical indented words with and without a clause marker. Only the marked quotation loses its initial whitespace."""
        words = "  First line.\n  Second line.  "
        markup = Markup(render_to_string("core/components/law_text.html",
                                        {"parts": [("approval", words), ("", words)]}))
        clauses = markup.select("div", classes=("office-clause",))
        self.assertEqual([node["text"] for node in clauses], [words.lstrip(), words])

    def test_joint_history_order(self):
        """IA. On a shared instant the joint adoption precedes publication and vote. A tied observation comes first, an unranked Topic last, and a later instant wins."""
        owner, reader, office, child = joint_office(self)
        response = signed_in(reader).get(reverse("office_page", args=(owner.organism_id, office)))
        self.assertEqual(response.status_code, 200)
        history = response.context["record"]["history"]
        adoption, = [r for r in history if r["kind"] == "law_adoption" and r["source_link"] == child["binding_id"]]
        tied = [r["kind"] for r in history if r["at"] == adoption["at"] and r["kind"] in ("decision", "publication", "law_adoption")]
        self.assertEqual(tied, ["law_adoption", "publication", "decision"])
        kinds = ["care_observation", "law_adoption", "publication", "decision", "topic"]
        rows = [dict(at=adoption["at"], kind=kind, ilc_link=UUID(int=i+1)) for i,kind in enumerate(kinds)]
        later = dict(rows[-1], at=adoption["at"] + timedelta(seconds=1))
        self.assertEqual(sorted([*reversed(rows), later], key=office_record._history_order, reverse=True), [later, *rows])

    def test_local_in_force_dates(self):
        """W3. The inherited office provision shows the locally readable force period without issuer roles. The shared disclosure renders both endpoints when the local grant has ended."""
        owner, reader, office, _, law = inherited_office()
        response = signed_in(reader).get(reverse("office_page", args=(owner.organism_id, office)))
        self.assertEqual(response.status_code, 200)
        dom = Markup(response.content.decode())
        box, = [n for n in dom.select("details", classes=("office-adoption",)) if "Inherited from INTEVIA" in n["text"]]
        self.assertIn("In force from", box["text"])
        self.assertNotIn("Adoption route", box["text"])
        start = law["in_force_from"]
        end = start + timedelta(days=1)
        facts = office_record.adoption_disclosure(reader.credential, owner.organism_id, law, board_name_allowed=False, end_at=end)
        self.assertEqual(facts, {"body": "Inherited from INTEVIA", "in_force_from": start, "end_at": end})
        ended = Markup(render_to_string("core/components/adoption_record.html", {"adoption": facts}))
        self.assertEqual([n["text"] for n in ended.select("dt")], ["Adopting body", "In force from", "In force until"])

    def test_stub_return_order(self):
        """W4. A local-only reader sees the issuer and the exact local version before the return to the originating office."""
        owner, reader, office, _, law = inherited_office()
        response = signed_in(reader).get(entry_url(owner, office, "law_adoption", law["act"]))
        self.assertEqual(response.status_code, 200)
        dom = Markup(response.content.decode())
        main, = dom.select("main")
        links = [(n["text"].strip(), n["attrs"]["href"]) for n in dom.select("a", within=main)]
        version = law["version_number"]
        self.assertEqual(links, [("ILC", reverse("glossary") + "#ilc"),
                                 (f"View version {version}", reverse("organisation_law_version", args=(owner.organism_id, law["binding"], version))),
                                 ("Back to office", reverse("office_page", args=(owner.organism_id, office)))])
        self.assertLess(main["text"].index("Adopted by INTEVIA."), main["text"].index("View version"))

    def test_recorded_coordinator_and_vote_links(self):
        """W5. The recorded Coordinator route survives a change to its display label, the act returns to the same office, and separate publication and adoption votes have distinct labels."""
        owner, reader, office, _, version, binding = approved_office(board_seats=0)
        client = signed_in(reader)
        with patch.dict(office_record._ADOPTIONS, {"COORDINATOR_ROUTE": "Renamed route", "SOLE_MEMBER_COORDINATOR": "Renamed route"}):
            response = client.get(act_url(owner, office, binding, version.version_number))
        self.assertContains(response, "Renamed route")
        self.assertContains(response, ", acting through its Organisation Coordinator")
        dom = Markup(response.content.decode())
        self.assertEqual([n["text"].strip() for n in dom.select("a", href=reverse("office_page", args=(owner.organism_id, office)))], ["Back to office"])
        act = dict(response.context["act"])
        publication = (owner.organism_id, uuid4(), uuid4(), uuid4())
        adoption = (*publication[:3], uuid4())
        act.update(publication={"subject": "The Board", "version": 2, "result_address": publication}, result_address=adoption)
        combined = Markup(render_to_string("core/ilc_adoption_act.html", dict(org=owner.organism_id, office=office,
                          key=adoption_event(owner, binding).event_uuid, act=act, event=response.context["event"]),
                                          request=response.wsgi_request))
        result = combined.select("a", href=reverse("discussion_result", args=adoption))
        self.assertEqual([n["text"] for n in result], ["Adoption vote"])
        self.assertEqual(len(combined.select("a", href=reverse("discussion_result", args=publication))), 1)

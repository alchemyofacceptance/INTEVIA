"""An organisation's laws pages keep the laws it inherits from INTEVIA in one card and say when each began to apply to it."""

from dataclasses import replace
from datetime import datetime, timezone
from types import SimpleNamespace
from uuid import uuid4

from django.db import connection
from django.template.loader import render_to_string
from django.test import RequestFactory, SimpleTestCase, TransactionTestCase, override_settings
from django.urls import reverse

from core import models
from src.intevia.services import law_acts, root_genesis
from tests import root_genesis_support, test_law_acts as law
from tests.test_law_records import Document
from tests.test_uc1_office_page import signed_in

HEADING = '<h2 id="inherited-laws" class="record-heading">Inherited from INTEVIA</h2>'
CLOSED_CARD = '<details class="card inherited-laws">'
EVERYONE = "<p>These laws apply to every organisation on INTEVIA.</p>"
NONE_OF_ITS_OWN = "This organisation has no laws of its own in force."
LOCAL = "<dt>In force from</dt>"


def found_intevia():
    return root_genesis.execute(root_genesis_support.command())


def platform_law(test, root):
    steward = root.founder_identity
    proposal = replace(law.adoption(root, Document(steward), "ARTICLE"), scope="PLATFORM")
    receipt = law_acts.OrganismLawService().adopt_law(law.command(steward, proposal))
    test.assertEqual((receipt.status, receipt.route), ("ADOPT", "FOUNDER_STEWARD"), receipt.message)
    return proposal.proposal


def own_law(test, lo, founder):
    proposal = law.adoption(lo, Document(founder))
    receipt = law_acts.OrganismLawService().adopt_law(law.command(founder, proposal))
    test.assertEqual(receipt.status, "ADOPT", receipt.message)
    return proposal.proposal


def first_instant(lo):
    return (models.LivingOrganismEvent.objects.filter(living_organism=lo)
            .order_by("effective_at").values_list("effective_at", flat=True).first())


def law_date(binding):
    with connection.cursor() as cursor:
        cursor.execute("SELECT in_force_from FROM public.core_organismlawbinding WHERE binding_uuid=%s", [binding])
        return cursor.fetchone()[0]


def day(stamp):
    stamp = stamp.astimezone(timezone.utc)
    return f"{stamp.day} {stamp:%B %Y}"


def both_pages(lo, reader, binding):
    client = signed_in(reader)
    listing = client.get(reverse("organisation_laws", args=[lo.organism_id]))
    version = client.get(reverse("organisation_law_version", args=[lo.organism_id, binding, 1]))
    return listing, version


def bindings(rows):
    return [row["binding"] for row in rows]


@override_settings(ALLOWED_HOSTS=["testserver"], PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class InheritedLawsShownTests(TransactionTestCase):
    def test_inherited_alone_for_an_organisation_born_after_the_adoption(self):
        """An organisation born after the adoption, with no law of its own, sees the inherited law in one closed card and, on the law's page, its own first day as the day the law began to apply."""
        binding = platform_law(self, found_intevia())
        lo, founder = law.ordinary_birth()
        listing, version = both_pages(lo, founder, binding)
        self.assertEqual((listing.status_code, version.status_code), (200, 200),
                         "Both laws pages must open for a member; an inherited law must be in the member's register.")
        self.assertEqual((listing.context["groups"], bindings(listing.context["inherited"])), ([], [binding]),
                         "The inherited law belongs in the card and not among the organisation's own laws.")
        for words in (NONE_OF_ITS_OWN, HEADING, CLOSED_CARD, "<summary>1 law from INTEVIA</summary>", EVERYONE,
                      reverse("organisation_law_version", args=[lo.organism_id, binding, 1])):
            self.assertContains(listing, words, msg_prefix="The list must show the one card, closed, with its law.")
        born = first_instant(lo)
        self.assertEqual(version.context["applies_from"], born,
                         "The law began to apply to this organisation at its first instant, not at INTEVIA's adoption.")
        self.assertLess(law_date(binding), born,
                        "The setup must make the law the older.")
        self.assertContains(version, f"Inherited from INTEVIA. Applies to this organisation from {day(born)}.",
                            msg_prefix="One line under the reference must name the origin and the organisation's date.")
        self.assertEqual(version.context["adoption"]["in_force_from"], born,
                         "The record on this page must not give INTEVIA's date as this organisation's.")

    def test_inherited_and_own_for_an_organisation_born_before_the_adoption(self):
        """An older organisation with a law of its own sees its own law in the first section, the inherited law in the card, and the law's own date as the day it began to apply."""
        lo, founder = law.ordinary_birth()
        own = own_law(self, lo, founder)
        binding = platform_law(self, found_intevia())
        listing, version = both_pages(lo, founder, binding)
        self.assertEqual((listing.status_code, version.status_code), (200, 200),
                         "Both laws pages must open for a member; an inherited law must be in the member's register.")
        self.assertEqual(([bindings(group["rows"]) for group in listing.context["groups"]],
                          bindings(listing.context["inherited"])), ([[own]], [binding]),
                         "Each law must stand in its own section, and in one only.")
        self.assertContains(listing, "<summary>1 law from INTEVIA</summary>")
        self.assertNotContains(listing, NONE_OF_ITS_OWN)
        began = law_date(binding)
        self.assertLess(first_instant(lo), began, "The setup must make the organisation the older.")
        self.assertEqual(version.context["applies_from"], began,
                         "A law adopted after the organisation was born began to apply to it on the law's own date.")
        self.assertContains(version, f"Inherited from INTEVIA. Applies to this organisation from {day(began)}.")

    def test_own_alone_shows_no_inherited_section(self):
        """An organisation with only its own law sees no inherited section, and its law's page keeps its one date."""
        lo, founder = law.ordinary_birth()
        own = own_law(self, lo, founder)
        listing, version = both_pages(lo, founder, own)
        self.assertEqual(listing.context["inherited"], [], "Nothing is inherited where INTEVIA has adopted nothing.")
        for words in ("Inherited from INTEVIA", "inherited-laws", NONE_OF_ITS_OWN):
            self.assertNotContains(listing, words, msg_prefix="The inherited section must be absent.")
        self.assertIsNone(version.context["applies_from"])
        self.assertContains(version, LOCAL)
        self.assertNotContains(version, "Inherited from INTEVIA", msg_prefix="A local law is not presented as inherited.")


class InheritedLawLineTests(SimpleTestCase):
    def test_the_line_is_true_for_a_version_no_longer_in_force(self):
        """A version in force says "Applies ... from"; a version that has ended says "Applied ... from ... to", with both days."""
        request = RequestFactory().get("/")
        request.user = SimpleNamespace(is_authenticated=True, get_full_name=lambda: "Reader")
        request.resolver_match = None
        start = datetime(2026, 12, 20, 9, 30, tzinfo=timezone.utc)
        end = datetime(2026, 12, 22, 9, 30, tzinfo=timezone.utc)
        base = {"organisation": dict(organism_uuid=uuid4(), short_label="River"), "parts": [], "title": "Article",
                "version": 1, "applies_from": start}
        now = render_to_string("core/organisation_law_version.html",
                               dict(base, status="In force now", is_current=True, applied_until=None), request=request)
        self.assertIn("Inherited from INTEVIA. Applies to this organisation from 20 December 2026.</p>", now)
        for status in ("Superseded", "No longer in force"):
            with self.subTest(status=status):
                past = render_to_string("core/organisation_law_version.html",
                                        dict(base, status=status, is_current=False, applied_until=end), request=request)
                self.assertIn("Inherited from INTEVIA. Applied to this organisation from 20 December 2026 "
                              "to 22 December 2026.</p>", past, "An ended version must not say the law still applies.")
                self.assertNotIn("Applies to this organisation", past)


def office_citing_a_charter_in_an_organisation_born_after_it():
    from src.intevia.services import charter_entry, library_laws
    from src.intevia.services.contribution_authority import ContributionAuthority
    from src.intevia.services.organism_role_definition_service import DefinitionContent, DefinitionProvision
    from tests.ilc_entry_support import record_office
    from tests.test_law_records import LibraryFixtureCapability

    root = found_intevia()
    author = root.founder_identity
    role, _ = models.Role.objects.get_or_create(name="LAW library fixture role")
    models.ProfileRole.objects.get_or_create(identity=author, role=role)
    charter_entry.enter_constitutional_charters(credential=author.credential,
        library_authority=ContributionAuthority(LibraryFixtureCapability()), request_id=uuid4())
    owner, reader = law.ordinary_birth(board_seats=0)
    charter = charter_entry.CHARTERS[0]
    cited = next(row for row in library_laws.our_laws(credential=reader.credential, organism_uuid=owner.organism_id)["laws"]
                 if row["library_reference"] == charter.resource)
    definition = DefinitionContent(code="TREASURER", provisions=(DefinitionProvision(
        "OFFICE_BASIS", "law-ref:" + charter.resource, str(cited["version_number"])),))
    return owner, reader, record_office(owner, reader, definition), cited


@override_settings(ALLOWED_HOSTS=["testserver"], PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class InheritedLawOnTheOfficePageTests(TransactionTestCase):
    def shown(self, owner, reader, office, began):
        from tests.test_f0_ui import Markup

        response = signed_in(reader).get(reverse("office_page", args=(owner.organism_id, office)))
        self.assertEqual(response.status_code, 200, "The office page must open for a member.")
        self.assertContains(response, f"Inherited from INTEVIA. Applies to this organisation from {day(began)}.",
                            msg_prefix="The office page must say when the cited law began to apply to this organisation.")
        dom = Markup(response.content.decode())
        box, = [node for node in dom.select("details", classes=("office-adoption",))
                if "Inherited from INTEVIA" in node["text"]]
        self.assertEqual([node["attrs"]["datetime"] for node in dom.select("time", within=box)], [began.isoformat()],
                         "The record's one date must be this organisation's, never INTEVIA's shown as its own.")

    def test_office_in_an_organisation_born_after_the_adoption(self):
        """An office that cites an inherited law, in an organisation born after the law, shows the organisation's first day and not INTEVIA's adoption date."""
        from src.intevia.services import office_record

        owner, reader, office, cited = office_citing_a_charter_in_an_organisation_born_after_it()
        born = first_instant(owner)
        self.assertLess(cited["in_force_from"], born, "The setup must make the law the older.")
        self.shown(owner, reader, office, born)
        self.assertEqual(office_record.adoption_disclosure(reader.credential, owner.organism_id, cited,
                                                           board_name_allowed=False),
                         {"body": "Inherited from INTEVIA", "in_force_from": born, "end_at": None},
                         "Every caller of the shared reader must receive the organisation's date.")

    def test_office_in_an_organisation_born_before_the_adoption(self):
        """An office that cites an inherited law, in an older organisation, shows the law's own date."""
        from tests.ilc_entry_support import inherited_office

        owner, reader, office, _, cited = inherited_office()
        self.assertLess(first_instant(owner), cited["in_force_from"], "The setup must make the organisation the older.")
        self.shown(owner, reader, office, cited["in_force_from"])

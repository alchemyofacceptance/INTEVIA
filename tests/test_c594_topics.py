"""Check the Policy and child destinations on the signed-in film Topics."""
from unittest.mock import patch
from uuid import uuid4

from django.test import SimpleTestCase, TransactionTestCase, override_settings
from django.urls import reverse

from core.discussion_pages import _current_policy_link
from src.intevia.services import bundled_ballots, library_laws
from tests.ilc_entry_support import joint_office
from tests.test_c500_bundle import payment
from tests.test_c500_independent import parts
from tests.test_f0_ui import Markup
from tests.test_uc1_office_page import signed_in
from tests.test_uc2_pages import FIXTURE_HASHERS


POLICY_LINK = "Read this Policy and its earlier versions"
PARENT_LINK = "Read the original joint Suggestion"


def named_links(page, label, within=None):
    return [a for a in page.select("a", within=within) if a["text"].strip() == label]


def topic_url(scope, thread):
    return reverse("discussion_topic", args=(scope["organism_uuid"], scope["circle_uuid"], thread))


class LawGrantTests(SimpleTestCase):
    def test_current_link_requires_the_released_local_policy(self):
        """Only the current local Policy for the bundle's exact resource can supply a link."""
        org, binding = uuid4(), uuid4()
        law = dict(resource=10, issuer=org, scope_kind="LIVING_ORGANISM", class_name="POLICY",
                   binding=binding, version_number=3)
        with patch.object(library_laws, "our_laws") as release:
            for difference in ({"resource": 20}, {"issuer": uuid4()}, {"scope_kind": "CIRCLE"}, {"class_name": "BYLAW"}):
                with self.subTest(difference=difference):
                    release.return_value = {"laws": [law | difference]}
                    actual = _current_policy_link("reader", org, 10)
                    self.assertIsNone(actual, f"Reading with only {difference!r} in the law register should withhold the link. Got {actual!r}.")
            release.side_effect = library_laws.LawReadUnavailable()
            actual = _current_policy_link("reader", org, 10)
            self.assertIsNone(actual, f"Opening a Topic without a law grant should omit the Policy link. Got {actual!r}.")
            release.assert_called_with(credential="reader", organism_uuid=org)


@override_settings(ALLOWED_HOSTS=["testserver"], PASSWORD_HASHERS=FIXTURE_HASHERS, INTEVIA_TIMED_EVENTS_WAKE=False)
class TopicPolishTests(TransactionTestCase):
    def test_joint_policy_links_precede_edit(self):
        """A live joint Topic puts its governing Policy link in the Policy card immediately above Edit."""
        signed, scope, opening = payment(self)
        thread = bundled_ballots.form(payment_opening=opening, **signed)
        response = signed_in(scope["credential"].intevia_identity).get(topic_url(scope, thread))
        page = Markup(response.content.decode())
        card, = [c for c in page.select("article", classes=["card"])
                 if any(h["text"] == "Policy change" for h in page.select("h3", within=c))]
        actual = [(a["text"].strip(), a["attrs"]["href"]) for a in page.select("a", within=card)]
        expected = [(POLICY_LINK, reverse("organisation_law_version", args=(scope["organism_uuid"], signed["binding"], 1))),
                    ("Edit the Policy change", reverse("bundle_edit", args=(scope["organism_uuid"], scope["circle_uuid"], thread, "policy")))]
        self.assertEqual(actual, expected, f"Opening the joint Topic as its author should show the current law then Edit within one card. Got {actual!r}.")

    def test_successor_link_after_real_joint_settlement(self):
        """After adoption, the Topic opens the successor in force instead of the proposal's old basis."""
        owner, reader, _, child = joint_office(self)
        from core.models import Circle
        board = Circle.objects.get(parent_organism=owner, kind="GOVERNANCE")
        org = owner.organism_id
        client = signed_in(reader)
        page = Markup(client.get(reverse("discussion_topic", args=(org, board.circle_uuid, child["intent"]))).content.decode())
        actual = [a["attrs"]["href"] for a in named_links(page, POLICY_LINK)]
        expected = reverse("organisation_law_version", args=(org, child["result"], 2))
        self.assertEqual(actual, [expected], f"Reading the settled Topic should link to version 2 at {expected}. Got {actual!r}.")
        self.assertContains(client.get(actual[0]), "In force now",
                            msg_prefix="Following the settled Topic's link should open the law currently in force")

    def test_ended_parent_and_both_children(self):
        """Parent and children omit the division heading. The parent explains the split and links the children in order. Each child links back, credits its wording and offers its vote command. The Policy child shows its clause as metadata."""
        writer, _, scope, children = parts(self, put_parent_forward=False)
        client = signed_in(writer)
        parent = topic_url(scope, scope["thread_uuid"])
        page = Markup(client.get(parent).content.decode())
        headings = [h["text"].strip() for h in page.select("h2")]
        self.assertNotIn("Created by division", headings, f"Opening the ended parent should omit the division heading. Got {headings!r}.")
        self.assertIn("This joint Suggestion has ended. Each part can be considered separately.", [n["text"].strip() for n in page.select("p")],
                      "Opening the ended parent should explain that the parts continue separately. Its explanation was absent.")
        destinations = [("Policy change", topic_url(scope, children["policy_child"])),
                        ("Payment decision", topic_url(scope, children["payment_child"]))]
        actual = [(a["text"].strip(), a["attrs"].get("href")) for a in page.select("a", classes=["button", "primary"])
                  if a["attrs"].get("href") in {u for _, u in destinations}]
        self.assertEqual(actual, destinations, f"Opening the ended Topic should show Policy then payment as primary buttons. Got {actual!r}.")
        for label, address in destinations:
            with self.subTest(child=label):
                child = Markup(client.get(address).content.decode())
                headings = [n["text"].strip() for n in child.select("h2")]
                self.assertNotIn("Created by division", headings, f"Opening {label} should omit the division heading. Found {headings!r}.")
                opening, = [c for c in child.select("article") if any(h["text"] == "Opening post" for h in child.select("h2", within=c))]
                actual = [a["attrs"]["href"] for a in named_links(child, PARENT_LINK, opening)]
                self.assertEqual(actual, [parent], f"Opening {label} should return to {parent} from inside the opening post. Got {actual!r}.")
                meta = [p["text"].strip() for p in child.select("p", classes=["meta"])]
                self.assertTrue(any(s.startswith("Wording by ") and s.endswith(".") for s in meta),
                                f"Opening {label} should credit the wording as metadata. Got {meta!r}.")
                if label == "Policy change":
                    self.assertIn("Clause “approval”", meta, f"Reading the Policy child should identify its clause as metadata. Got {meta!r}.")
                commands = [e["text"].strip() for e in child.select("button", classes=["button", "command", "primary"], type="submit")]
                expected = "Put the " + ("Policy change" if label == "Policy change" else "payment") + " to a Board vote"
                self.assertIn(expected, commands, f"Opening {label} as the contributor should offer {expected!r} with the shared glass styling. Got {commands!r}.")

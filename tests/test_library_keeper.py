"""Direction 788, box 1: who looks after a document."""
from datetime import timedelta

from django.db import DatabaseError, transaction
from django.test import override_settings
from django.urls import reverse

from core import models
from src.intevia.services import library_documents as docs
from src.intevia.services.clock import database_now
from tests import library_new_version_support as support
from tests import test_law_acts as laws
from tests.ilc_entry_support import appoint_coordinator
from tests.test_f0_ui import Markup
from tests.test_uc1_office_page import signed_in


@override_settings(ALLOWED_HOSTS=["testserver"])
class LibraryKeeperTests(support.NewVersionCase):
    def setUp(self):
        super().setUp()
        self.office = laws.add_member(self.home)
        appoint_coordinator(self.home, self.author, self.office)
        self.other = signed_in(self.office)
        self.choose = reverse("library_document_keeper", args=[self.key])

    def write(self, client, words, number=1):
        state = client.get(self.address(number)).context_data["authoring_state"]
        return client.post(self.address(number), dict(support.WORDS, content=words, authoring_state=state))

    def end_office(self):
        from tests import cq_authority_support as board_support
        from tests import test_sr_office_actions
        sample = test_sr_office_actions.SROfficeActionTests()
        sample.actor, sample.organism = self.author, self.home
        held = models.ContextualRoleAssignment.objects.get(membership__living_organism=self.home, membership__identity=self.office,
                                                           role_definition__code="COORDINATOR", circle=None, state="ACTIVE")
        board_support.OrganismRoleService(authority=board_support.authority(), clock=board_support.support.database_now) \
            .transition_assignment(sample._transition_command(held, "END", self.office))

    def test_whoever_holds_the_office_writes_the_next_version_and_only_then(self):
        """Another Coordinator writes and publishes Version 2 once the author lets the organisation look after the document, and the right ends with the office."""
        self.assertEqual(self.other.get(self.address()).status_code, 404)
        self.assertRedirects(self.writer.post(self.choose, {"keeper": "ORGANISATION"}), self.page)
        self.assertEqual(self.write(self.other, "Ben's words.").status_code, 303)
        state = self.other.get(self.review).context["review_state"]
        self.assertEqual(self.other.post(self.review, {"action": "publish", "review_state": state, "what_changed": "New fees."}).status_code, 200)
        version = models.LibraryDocument.objects.get(document_key=self.key).resource.current_version
        self.assertEqual((version.created_by, docs._claim(version.pk)[2]), (self.office, docs.FOLLOWING_DECLARATION))
        first = version.predecessor
        self.assertEqual((first.created_by, docs._claim(first.pk)[2]), (self.author, docs.AUTHOR_DECLARATION))
        self.assertContains(self.reader.get(self.page), "Ben&#x27;s words.")
        self.end_office()
        self.assertEqual(self.other.get(self.address(2)).status_code, 404)

    def test_the_database_holds_the_rule_as_well(self):
        """With the page and the service out of the way, the database refuses another writer, another chooser and a changed choice."""
        def refused(cause, act):
            with self.assertRaises(DatabaseError) as caught, transaction.atomic():
                act()
            self.assertIn(cause, str(caught.exception))
        home = models.LibraryDocument.objects.get(document_key=self.key)
        now = database_now() - timedelta(days=9)
        make = models.LibraryDocumentKeeper.objects.create
        refused("KEEPER_AUTHOR", lambda: make(document=home, keeper="ORGANISATION", chosen_by=self.office, chosen_at=now))
        kept = make(document=home, keeper="ORGANISATION", chosen_by=self.author, chosen_at=now)
        kept.refresh_from_db()
        self.assertGreater(kept.chosen_at, now + timedelta(days=8), "The database says when.")
        refused("", lambda: models.LibraryDocumentKeeper.objects.filter(pk=kept.pk).update(keeper="AUTHOR"))
        make(document=home, keeper="AUTHOR", chosen_by=self.author, chosen_at=now)
        from unittest.mock import patch
        real = docs._query
        def pretend(sql, *args, **kwargs):
            return [("ORGANISATION",)] if sql.startswith("SELECT public.lib_document_keeper(") else real(sql, *args, **kwargs)
        from tests.test_library_document_publication import _args
        draft = docs.Draft(title="Fees", content="Mine now.", declaration=docs.FOLLOWING_DECLARATION)
        with patch.object(docs, "_query", pretend), self.assertRaises(docs.DocumentRefused) as caught:
            docs.document(**_args(self.home, self.office), action="add", draft=draft, document_key=self.key, version_id=home.resource.current_version_id)
        self.assertEqual(caught.exception.code, "LIBRARY_DOCUMENT_PREDECESSOR_AUTHOR_REQUIRED")
        self.assertEqual(home.resource.versions.count(), 1)

    def test_the_author_is_asked_once_and_may_change_it_until_somebody_else_has_written(self):
        """The author of an older document is asked on its page once, changes the choice both ways, and cannot take it back after another member's version."""
        def card(client):
            return Markup(client.get(self.page).content.decode()).select("form", action=self.choose)
        self.assertEqual((len(card(self.writer)), card(self.reader), card(self.other)), (1, [], []))
        self.assertContains(self.reader.get(self.page), "Who looks after it")
        self.assertRedirects(self.reader.post(self.choose, {"keeper": "ORGANISATION"}), self.page)
        self.assertFalse(models.LibraryDocumentKeeper.objects.exists())
        for choice in ("ORGANISATION", "AUTHOR", "ORGANISATION"):
            self.writer.post(self.choose, {"keeper": choice})
            self.assertEqual(docs.keeping(self.key)["keeper"], choice)
        self.assertEqual(list(models.LibraryDocumentKeeper.objects.order_by("pk").values_list("keeper", "chosen_by")),
                         [(choice, self.author.pk) for choice in ("ORGANISATION", "AUTHOR", "ORGANISATION")])
        self.write(self.other, "Ben's draft.")
        self.assertNotContains(self.writer.get(self.address()), "Ben&#x27;s draft.")
        self.writer.post(self.choose, {"keeper": "AUTHOR"})
        self.assertEqual((docs.keeping(self.key)["keeper"], card(self.writer)), ("ORGANISATION", []))

    def test_adding_asks_for_the_choice_of_ones_own_work_alone(self):
        """The form for one's own work asks who looks after it, with nothing chosen; somebody else's work stays with whoever adds it."""
        add = reverse("library_document_add", args=[self.home.organism_id])
        page = Markup(self.writer.get(add).content.decode())
        self.assertEqual([box["attrs"]["value"] for box in page.select("input", name="keeper")], ["ORGANISATION", "AUTHOR"])
        self.assertFalse([box for box in page.select("input", name="keeper") if "checked" in box["attrs"]])
        told = self.writer.post(add, dict(support.WORDS, content="Mine."))
        self.assertContains(told, "Choose who looks after this document.", status_code=400)
        before = models.LibraryDocumentKeeper.objects.count()
        self.assertEqual(self.writer.post(add, dict(support.WORDS, content="Mine.", keeper="ORGANISATION")).status_code, 303)
        self.assertEqual(models.LibraryDocumentKeeper.objects.count(), before + 1)
        shared = {"action": "add", "title": "Shared", "content": "Theirs.", "author_credit": "Jo Henley", "source": "Handbook",
                  "may_share": "on", "keeper": "ORGANISATION"}
        self.assertEqual(self.writer.post(add, shared).status_code, 303)
        self.assertEqual(models.LibraryDocumentKeeper.objects.count(), before + 1)

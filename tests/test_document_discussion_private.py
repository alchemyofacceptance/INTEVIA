"""Direction 789: who sees the discussion about a document, and what stands when it cannot be read."""
from unittest.mock import patch
from uuid import uuid4

from django.db import DatabaseError
from django.test import TransactionTestCase, override_settings
from django.urls import reverse

from core import models
from src.intevia.services import discussion, discussion_posts, topic_subjects
from tests import discussion_support, test_board_discussion_opening as opening
from tests.test_law_acts import add_member
from tests.test_library_document_publication import _args
from tests.test_library_document_reads import _publish
from tests.test_uc1_office_page import signed_in


@override_settings(ALLOWED_HOSTS=["testserver"], INTEVIA_TIMED_EVENTS_WAKE=False)
class PrivateDocumentDiscussionTests(TransactionTestCase):
    def test_only_who_may_open_the_discussion_sees_it_on_the_document(self):
        """A Circle's document is discussed in that Circle: who is outside sees no heading, title or number, a hidden Topic is gone, and neither page fails with the other."""
        home, scope, trustees, board = opening.seated()
        opening.activate(scope, board)
        founder = models.Identity.objects.get(credential=scope["credential"])
        circle, lead = discussion_support.independent_circle(home, founder, name="River stewards", short_label="River")
        saved = _publish(_args(home, founder), circle_id=circle.pk)
        page = reverse("library_document", args=[saved.document_key])
        inside, outside = signed_in(lead), signed_in(add_member(home))
        form = reverse("discussion_start_form", args=[home.organism_id, circle.circle_uuid]) + f"?document={saved.document_key}&version=1"
        self.assertEqual(inside.get(page).context["talk"]["start"], form)
        wrong = form.replace(str(circle.circle_uuid), str(board.circle_uuid))
        self.assertEqual(signed_in(trustees[0]).get(wrong).status_code, 404, "Its Topics never go to another discussion.")

        opened = inside.get(form)
        sent = inside.post(reverse("discussion_start", args=[home.organism_id, circle.circle_uuid]), dict(
            command=opened.context["command"], category=str(opened.context["category"]["category_uuid"]), type="QUESTION",
            title="Is the weir named?", markdown="Words."))
        self.assertEqual(sent.status_code, 303)
        thread = models.TopicSubject.objects.get().pk
        self.assertContains(inside.get(page), "Is the weir named?")
        for client in (outside, self.client):
            shown = client.get(page)
            for words in ("Is the weir named?", ">Discussion</h2>", "Start a Topic about this document"):
                self.assertNotIn(words.encode(), shown.content)
        self.assertContains(outside.get(page), saved.draft.title)

        topic = reverse("discussion_topic", args=[home.organism_id, circle.circle_uuid, thread])
        self.assertContains(inside.get(topic), "About: ")
        with patch.object(topic_subjects.library, "read_document", return_value=None):
            withheld = inside.get(topic)
            self.assertContains(withheld, "Is the weir named?")
            self.assertNotContains(withheld, saved.draft.title)
        with patch.object(topic_subjects, "topics", side_effect=DatabaseError()):
            failed = inside.get(page)
            self.assertContains(failed, "Second line.")
            self.assertContains(failed, "The discussion about this document could not be read just now.")

        lead_scope = dict(credential=lead.credential, organism_uuid=home.organism_id, circle_uuid=circle.circle_uuid)
        post = discussion._rows("SELECT post_uuid FROM public.core_discpost WHERE thread_uuid=%s", [thread])[0]["post_uuid"]
        discussion_posts.set_post_hidden(**lead_scope, category_uuid=opened.context["category"]["category_uuid"], thread_uuid=thread,
                                         post_uuid=post, request_uuid=uuid4(), hidden=True, as_coordinator=True)
        self.assertNotContains(inside.get(page), "Is the weir named?")

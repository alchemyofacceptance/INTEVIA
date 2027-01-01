"""Direction 789: the Topics about an organisation's document stand on its page and in the members’ discussion."""
from uuid import uuid4

from django.test import TransactionTestCase, override_settings
from django.urls import reverse

from core import models
from src.intevia.services import discussion_posts, library_documents as docs
from tests import test_board_discussion_opening as opening
from tests.test_law_acts import add_member
from tests.test_library_document_publication import _args
from tests.test_library_document_reads import _publish
from tests.test_uc1_office_page import signed_in


@override_settings(ALLOWED_HOSTS=["testserver"], INTEVIA_TIMED_EVENTS_WAKE=False)
class DocumentDiscussionTests(TransactionTestCase):
    def test_a_topic_about_a_document_stands_on_both_pages_with_its_version(self):
        """A member can start versioned document Topics and earlier Board links keep their own destination."""
        home, scope, trustees, board = opening.seated()
        opening.activate(scope, board)
        args = _args(home, models.Identity.objects.get(credential=scope["credential"]))
        saved = _publish(args)
        page = reverse("library_document", args=[saved.document_key])
        trustee, member = signed_in(trustees[0]), signed_in(add_member(home))
        start = f'{reverse("discussion_start_form", args=[home.organism_id, None])}?document={saved.document_key}&version='

        first = trustee.get(page)
        self.assertContains(first, "Nobody has started a Topic about this document yet.")
        self.assertEqual(first.context["talk"]["start"], start + "1")
        self.assertNotContains(member.get(page), "the Board’s members write there")
        self.assertContains(member.get(page), "Start a Topic about this document")

        # A correctable refusal still belongs to this document and edition,
        # never to the ordinary Start a Topic page in the same Circle.
        from intevia import fly_drafts
        opened = trustee.get(start + "1")
        sent = dict(command=opened.context["command"], category=str(opened.context["category"]["category_uuid"]),
                    type="TOPIC", title="Fees", markdown="")
        retry = trustee.post(reverse("discussion_start", args=[home.organism_id, None]), sent)
        self.assertContains(retry, "data-discussion-start", status_code=400)
        location = fly_drafts.scope(opened.wsgi_request, "reader")
        self.assertTrue(location and fly_drafts.scope(retry.wsgi_request, "reader") == location,
                        "The form after a correction must keep the original document and version.")

        def begin(title, kind):
            form = member.get(start + "1")
            self.assertContains(form, saved.draft.title)
            self.assertNotIn("SUGGESTION", dict(form.context["types"]))
            sent = dict(command=form.context["command"], category=str(form.context["category"]["category_uuid"]),
                        type=kind, title=title, markdown="Words.")
            answers = [member.post(reverse("discussion_start", args=[home.organism_id, None]), sent) for _ in range(2)]
            self.assertEqual([a.status_code for a in answers], [303, 303])
            return models.TopicSubject.objects.exclude(thread_uuid__in=seen).get()

        seen = []
        older = begin("Is ten days too long?", "TOPIC")
        self.assertEqual((older.kind, older.key, older.version), ("DOCUMENT", str(saved.document_key), 1))
        seen.append(older.pk)
        begin("Who answers in August?", "QUESTION")

        def listed(client):
            return [(row["title"], row["replies"]) for row in client.get(page).context["talk"]["rows"]]

        self.assertEqual(listed(member), [("Who answers in August?", 0), ("Is ten days too long?", 0)])
        scope = dict(credential=trustees[1].credential, organism_uuid=home.organism_id, circle_uuid=None)
        category = trustee.get(start + "1").context["category"]["category_uuid"]
        discussion_posts.reply(**scope, category_uuid=category, thread_uuid=older.pk, post_uuid=uuid4(), request_uuid=uuid4(),
                               markdown="It is.")
        self.assertEqual(listed(member), [("Is ten days too long?", 1), ("Who answers in August?", 0)])

        topic = reverse("discussion_topic", args=[home.organism_id, None, older.pk])
        line = f'About: <a href="%s">{saved.draft.title}</a>'
        self.assertContains(member.get(topic), line % page + "</p>")
        prior = dict(document_key=saved.document_key, version_id=saved.version_id)
        draft = docs.document(**args, action="add", draft=saved.draft, **prior)
        self.assertEqual(trustee.get(start + "2").status_code, 404, "A draft has no discussion.")
        docs.document(**args, action="publish", preview=draft, operation_uuid=uuid4(), accept=True, what_changed="Shorter.")
        self.assertContains(member.get(topic), line % reverse("library_document_version", args=[saved.document_key, 1]) + " · Version 1</p>")
        self.assertContains(member.get(page), "On Version 1", count=2)

        from src.intevia.services import discussion, topic_subjects
        old = dict(scope, circle_uuid=board.circle_uuid)
        category = next(c for c in discussion.board_categories(**old)["categories"] if c["functional_code"] == "DISCUSSION")
        earlier = discussion_posts.start_topic(**old, category_uuid=category["category_uuid"], thread_uuid=uuid4(),
                                                post_uuid=uuid4(), request_uuid=uuid4(), title="Before the move", markdown="Earlier.")
        topic_subjects.keep(earlier["thread"], dict(kind="DOCUMENT", key=saved.document_key, version=1))
        original = reverse("discussion_topic", args=[home.organism_id, board.circle_uuid, earlier["thread"]])
        self.assertContains(member.get(page), original)
        self.assertContains(member.get(original), "Before the move")

"""A shared-field submission transports the exact source; old plain clients remain plain."""
import json
from types import SimpleNamespace
from uuid import uuid4

from django.http import QueryDict
from django.template import Context, Template
from django.test import Client, SimpleTestCase, override_settings

from core import discussion_editor
from core.text_editor_field import UnusableEditorText
from src.intevia.services import discussion

from django.test import TransactionTestCase
from django.urls import resolve, reverse
from src.intevia.services import discussion_posts
from tests import test_discussion_posts as post_fixtures
from tests.test_f0_ui import Markup
from tests.test_uc1_office_page import signed_in
from tests.test_uc2_pages import FIXTURE_HASHERS, seated_board

class DiscussionEditorTests(SimpleTestCase):
    def test_exact_transport_and_no_script(self):
        """The shared JSON transport preserves line endings and untrimmed source; native fields also work."""
        words = "  # Heading\r\n\n**Words**  "
        plain = QueryDict(mutable=True)
        plain["markdown"] = words
        self.assertEqual(discussion_editor.source(plain), words)
        self.assertEqual(discussion_editor.grammar(plain), "plain")
        plain["grammar"] = discussion_editor.MARKDOWN
        plain["markdown"] = json.dumps(words)
        plain["markdown__encoding"] = "json-string"
        self.assertEqual(discussion_editor.source(plain), words)
        self.assertEqual(discussion_editor.recovery(plain)["markdown"], words)
        self.assertEqual(discussion_editor.grammar(plain), discussion_editor.MARKDOWN)

    def test_failed_transport_remains_recoverable(self):
        """A broken transfer cannot become a contribution; all received characters remain available."""
        data = QueryDict(mutable=True)
        data.update({"markdown": "broken **words", "markdown__encoding": "json-string"})
        recovered = discussion_editor.recovery(data)
        self.assertIsInstance(recovered["editor_value"], UnusableEditorText)
        self.assertEqual(recovered["markdown"], "broken **words")
        with self.assertRaises(discussion.DiscussionRefused):
            discussion_editor.source(data)

    def test_plain_form_keeps_marks_and_rich_form_uses_shared_field(self):
        """The same real author component gives old literal marks back and offers a rich field for new text."""
        template = Template('{% include "core/components/discussion_author_field.html" %}')
        words = "# Literal\n**Literal**"
        request = SimpleNamespace(user=SimpleNamespace(is_authenticated=True))
        for grammar in ("plain", discussion_editor.MARKDOWN):
            rendered = template.render(Context({"request": request, "grammar": grammar,
                                                "entered": {"markdown": words}, "rows": 5, "field_label": "Text"}))
            self.assertIn('data-text-editor', rendered)
            self.assertIn('name="markdown"', rendered)
            self.assertIn(words, rendered)
            self.assertIn(f'name="grammar" value="{grammar}"', rendered)
            self.assertIn('"grammar": null' if grammar == "plain" else '"grammar": "simple Markdown 1"', rendered)

    def test_duplicate_transport_refuses(self):
        """Never choose one of two posted source strings or format markers."""
        data = QueryDict("markdown=first&markdown=second&grammar=plain&grammar=plain")
        with self.assertRaises(discussion.DiscussionRefused):
            discussion_editor.source(data)
        with self.assertRaises(discussion.DiscussionRefused):
            discussion_editor.grammar(data)


@override_settings(ALLOWED_HOSTS=["testserver"], PASSWORD_HASHERS=FIXTURE_HASHERS)
class DiscussionEditorRoadTests(TransactionTestCase):
    def setUp(self):
        self.owner, self.board, self.author, self.reader, _ = seated_board()
        self.args = post_fixtures.DiscussionPostTests().board(self.owner, self.author, self.board)
        self.org_circle = (self.owner.organism_id, self.board.circle_uuid)
        self.client = signed_in(self.author)

    def test_start_topic_names_the_boards_wider_audience(self):
        """Only the Board's Start a Topic form and its correction show the audience notice once."""
        from tests import discussion_support

        circle, member = discussion_support.independent_circle(self.owner, self.author, name="River stewards",
                                                               short_label="River")
        sentences = ("The Board's discussion can be read by members of your organisation who are not trustees.",
                     "Please keep confidential matters out of it.")
        for client, scope, count in (
            (self.client, self.org_circle, 1),
            (signed_in(member), (self.owner.organism_id, circle.circle_uuid), 0),
        ):
            with self.subTest(board=bool(count)):
                form = client.get(reverse("discussion_start_form", args=scope))
                self.assertEqual(form.status_code, 200)
                action = reverse("discussion_start", args=scope)
                category = form.context["categories"][0]["category_uuid"]
                fields = self.hidden(form, action)
                refused = client.post(action, fields | {"category": str(category), "type": "TOPIC",
                                                        "title": "Community room", "markdown": ""})
                self.assertEqual(refused.status_code, 400)
                for page in (form, refused):
                    markup = Markup(page.content.decode())
                    paragraphs = [p["text"].strip() for p in markup.select("p")]
                    for sentence in sentences:
                        self.assertEqual(paragraphs.count(sentence), count)
                    if count:
                        notice, = [n for n in markup.select("aside", classes=("notice", "info"))
                                   if sentences[0] in n["text"]]
                        self.assertEqual([p["text"].strip() for p in markup.select("p", within=notice)],
                                         list(sentences))

    def hidden(self, response, action):
        self.assertEqual(response.status_code, 200)
        markup = Markup(response.content.decode())
        form, = markup.select("form", action=action)
        return {node["attrs"]["name"]: node["attrs"]["value"]
                for node in markup.select("input", within=form, type="hidden")}

    def start(self, kind, words, *, encoded=False):
        page = self.client.get(reverse("discussion_start_form", args=self.org_circle))
        url = reverse("discussion_start", args=self.org_circle)
        data = self.hidden(page, url) | {"category": str(self.args["category_uuid"]), "type": kind,
                                        "title": "Fennimere Meadow Trust", "markdown": words}
        if encoded:
            data.update(markdown=json.dumps(words), markdown__encoding="json-string")
        response = self.client.post(url, data)
        self.assertEqual(response.status_code, 303)
        topic_url = response["Location"].split("#")[0]
        thread = resolve(topic_url).kwargs["thread"]
        return topic_url, thread

    def records(self, thread):
        return discussion_posts.read_thread(credential=self.reader.credential, organism_uuid=self.org_circle[0],
                                            circle_uuid=self.org_circle[1], thread_uuid=thread)["posts"]

    def test_start_reply_refused_reply_and_edit(self):
        """One Topic carries a no-script start, a recovered JSON reply, and a rich edit via signed forms."""
        words = "# Plan\n**Open** on Saturdays"
        topic_url, thread = self.start("TOPIC", words)
        self.assertEqual((self.records(thread)[0]["markdown"], self.records(thread)[0]["grammar"]),
                         (words, discussion_editor.MARKDOWN))
        other = signed_in(self.reader)
        reply = reverse("discussion_reply", args=(*self.org_circle, thread))
        fields = self.hidden(other.get(topic_url), reply)
        rich = "  **I agree**\n- I can help  "
        refused = other.post(reply, fields | {"markdown": json.dumps(rich), "markdown__encoding": "json-string",
                                              "quote": str(uuid4())})
        self.assertEqual(refused.status_code, 400)
        self.assertEqual(refused.context["entered"]["markdown"], rich)
        saved = other.post(reply, fields | {"markdown": json.dumps(rich), "markdown__encoding": "json-string", "quote": ""})
        self.assertEqual(saved.status_code, 303)
        rows = self.records(thread)
        self.assertEqual((rows[-1]["markdown"], rows[-1]["grammar"]), (rich, discussion_editor.MARKDOWN))
        post = rows[0]["post_uuid"]
        edit_url = reverse("discussion_edit", args=(*self.org_circle, thread, post))
        edit_form = reverse("discussion_edit_form", args=(*self.org_circle, thread, post))
        fields = self.hidden(self.client.get(edit_form), edit_url)
        updated = "**Open** on Sundays."
        self.assertEqual(self.client.post(edit_url, fields | {"markdown": json.dumps(updated),
                         "markdown__encoding": "json-string"}).status_code, 303)
        self.assertEqual((self.records(thread)[0]["markdown"], self.records(thread)[0]["grammar"]),
                         (updated, discussion_editor.MARKDOWN))

    def test_suggestion_and_legacy_edit_stay_plain(self):
        """A native Suggestion stays literal; an ordinary legacy edit retains hashes and stars."""
        literal = "# Literal\n**Literal**"
        _, thread = self.start("SUGGESTION", literal)
        self.assertEqual((self.records(thread)[0]["markdown"], self.records(thread)[0]["grammar"]),
                         (literal, "plain"))
        old = post_fixtures.DiscussionPostTests().start(self.args, markdown=literal)
        edit_url = reverse("discussion_edit", args=(*self.org_circle, old["thread"], old["post"]))
        edit_form = reverse("discussion_edit_form", args=(*self.org_circle, old["thread"], old["post"]))
        fields = self.hidden(self.client.get(edit_form), edit_url)
        self.assertEqual(fields["grammar"], "plain")
        self.assertEqual(self.client.post(edit_url, fields | {"markdown": literal + " changed"}).status_code, 303)
        self.assertEqual((self.records(old["thread"])[0]["markdown"], self.records(old["thread"])[0]["grammar"]),
                         (literal + " changed", "plain"))

    def test_discussion_picker_all_forms(self):
        """Each authoring form uses the shared document and website picker in its own context."""
        from tests.test_library_document_picker import _publish
        local = _publish(self.owner, self.author, "Fennimere handbook")
        address = reverse("library_document", args=(local.document_key,))
        topic_url, thread = self.start("TOPIC", "A new discussion")
        post = self.records(thread)[0]["post_uuid"]
        routes = (
            (reverse("discussion_start_form", args=self.org_circle), "discussion_start_picker", self.org_circle),
            (topic_url, "discussion_reply_picker", (*self.org_circle, thread)),
            (reverse("discussion_edit_form", args=(*self.org_circle, thread, post)), "discussion_edit_picker",
             (*self.org_circle, thread, post)),
        )
        for page, name, args in routes:
            with self.subTest(name=name):
                url = reverse(name, args=args)
                self.assertContains(self.client.get(page), f'"pickerUrl": "{url}"')
                result = self.client.post(url, {"intent": "search"}).json()
                self.assertIn(address, [row["address"] for row in result["rows"]])
                for fields, kind in (
                    ({"intent": "insert", "address": address}, "document"),
                    ({"intent": "insert", "address": reverse("glossary")}, "glossary"),
                    ({"intent": "website", "address": "https://example.org/", "label": "Guide"}, "website"),
                ):
                    response = self.client.post(url, fields | {"context": result["context"]})
                    self.assertEqual(response.status_code, 200)
                    self.assertEqual(response.json()["decision"]["kind"], kind)

    def test_discussion_picker_admitted_documents(self):
        """Only readable published documents of the host or public Library are offered."""
        from tests.test_library_document_picker import _publish
        from tests import test_law_acts as laws
        local = _publish(self.owner, self.author, "Fennimere handbook")
        foreign, founder = laws.ordinary_birth()
        hidden = _publish(foreign, founder, "Unrelated handbook")
        url = reverse("discussion_start_picker", args=self.org_circle)
        response = self.client.post(url, {"intent": "search"})
        self.assertEqual(response.status_code, 200)
        addresses = [row["address"] for row in response.json()["rows"]]
        self.assertIn(reverse("library_document", args=(local.document_key,)), addresses)
        self.assertNotIn(reverse("library_document", args=(hidden.document_key,)), addresses)
        self.assertNotContains(response, "Unrelated handbook")
        self.assertEqual(self.client.post(url, {"intent": "search", "search": "No matching text"}).json()["total"], 0)

    def test_discussion_picker_outside(self):
        """A person outside the discussion gets no document list."""
        from tests import test_law_acts as laws
        _, outsider = laws.ordinary_birth()
        response = signed_in(outsider).post(reverse("discussion_start_picker", args=self.org_circle), {"intent": "search"})
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.content, b"This document is unavailable.")

    def test_discussion_reader_unavailable_link(self):
        """A refused document link leaves neither its label, address nor an unavailable marker."""
        from tests.test_library_document_picker import _publish
        from tests import test_law_acts as laws
        foreign, founder = laws.ordinary_birth()
        hidden = _publish(foreign, founder, "Unrelated handbook")
        address = reverse("library_document", args=(hidden.document_key,))
        topic_url, _ = self.start("TOPIC", f"Before [Unrelated handbook]({address}) after.")
        response = signed_in(self.reader).get(topic_url)
        self.assertContains(response, "Before  after.")
        for fragment in ("Unrelated handbook", address, "document unavailable"):
            self.assertNotContains(response, fragment)

    def test_start_default_and_category_audience(self):
        """The coordinator starts in Discussion unless an explicit category is selected, with each category's audience."""
        from tests import discussion_support
        circle, coordinator = discussion_support.independent_circle(self.owner, self.author, name="River stewards",
                                                                    short_label="River")
        discussion_support.private_category(dict(credential=coordinator.credential,
            organism_uuid=self.owner.organism_id, circle_uuid=circle.circle_uuid))
        client = signed_in(coordinator)
        url = reverse("discussion_start_form", args=(self.owner.organism_id, circle.circle_uuid))
        page = client.get(url)
        self.assertEqual(page.status_code, 200)
        self.assertEqual(page.context["category"]["functional_code"], "DISCUSSION")
        coordination = next(row for row in page.context["categories"] if row["access_level"] == "COORDINATORS")
        self.assertContains(page, "Members of this Circle who are not probationary can read this.")
        self.assertContains(page, "Only current Circle Coordinators can read this.")
        self.assertContains(page, "<noscript>")
        explicit = client.get(url, {"category": coordination["category_uuid"]})
        self.assertEqual(explicit.context["category"]["category_uuid"], coordination["category_uuid"])

    def test_board_coordination_names_who_reads_it(self):
        """The Board's private category names the Chair, who reads it, and not the Board's Coordinator, who does not."""
        owner, board, _, chair, coordinator = seated_board(chair_indices=(1,), coordinator_index=2)
        url = reverse("discussion_start_form", args=(owner.organism_id, board.circle_uuid))
        from tests.discussion_support import private_category
        private_category(dict(credential=chair.credential, organism_uuid=owner.organism_id, circle_uuid=board.circle_uuid))
        self.assertNotContains(signed_in(chair).get(url), "Coordination")
        words = "Only the Board&#x27;s Chair can read this or, where there is no Chair, whoever stands in."
        self.assertContains(signed_in(chair).get(url), words)
        other = signed_in(coordinator).get(url)
        self.assertNotIn("COORDINATORS", [row["access_level"] for row in other.context["categories"]])
        self.assertNotContains(other, words)

    def test_picker_refusals_are_alike(self):
        """Whoever may not write here gets, from each picker, the answer of an address that does not exist."""
        from tests.test_board_discussion_audience import add_member
        _, thread = self.start("TOPIC", "A new discussion")
        post = self.records(thread)[0]["post_uuid"]
        member, stranger = signed_in(add_member(self.owner)), Client()
        places = (("discussion_start_picker", ()), ("discussion_reply_picker", (thread,)),
                  ("discussion_edit_picker", (thread, post)))
        nowhere = stranger.post(reverse("discussion_start_picker", args=(uuid4(), uuid4())), {"intent": "search"})
        self.assertEqual(nowhere.status_code, 404)
        for name, rest in places:
            for client in (member, stranger, *([signed_in(self.reader)] if len(rest) == 2 else [])):
                for fields in ({"intent": "search"}, {"intent": "insert", "address": reverse("glossary")}):
                    with self.subTest(name=name, fields=fields):
                        answer = client.post(reverse(name, args=(*self.org_circle, *rest)), fields)
                        self.assertEqual((answer.status_code, answer.content), (404, nowhere.content))
                        self.assertEqual(answer["Cache-Control"], nowhere["Cache-Control"])

    def test_quotation_hides_a_refused_document(self):
        """A quotation, folded or whole, leaves out a document that this reader may not open."""
        from tests.test_library_document_picker import _publish
        from tests import test_law_acts as laws
        foreign, founder = laws.ordinary_birth()
        hidden = _publish(foreign, founder, "Unrelated handbook")
        address = reverse("library_document", args=(hidden.document_key,))
        for tail in ("", " and more" * 40):
            topic_url, thread = self.start("TOPIC", f"Before [Unrelated handbook]({address}) after{tail}.")
            version = self.records(thread)[0]["version_uuid"]
            reply = reverse("discussion_reply", args=(*self.org_circle, thread))
            fields = self.hidden(self.client.get(topic_url), reply)
            self.assertEqual(self.client.post(reply, fields | {"markdown": "I agree.", "quote": str(version)}).status_code, 303)
            page = signed_in(self.reader).get(topic_url)
            self.assertContains(page, "Quoted text")
            for fragment in ("Unrelated handbook", address, "ocument unavailable"):
                self.assertNotContains(page, fragment)

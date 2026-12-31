"""Check the Library picker at its private POST boundary against the live named routes."""

import json
from dataclasses import replace
from datetime import UTC, datetime
from unittest.mock import Mock, patch
from uuid import uuid4

from django import forms
from django.db import connection
from django.http import HttpResponse
from django.middleware.csrf import get_token
from django.test import RequestFactory, SimpleTestCase, TransactionTestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import resolve, reverse
from django.utils import timezone

from core import library_pages, models
from core.text_editor_field import TextEditorField
from core.library_document_picker import document_picker
from core.library_picker_form import TURNING_SCRIPTS_ON_URL, document_form_post, document_text_form
from tests.test_f0_ui import Markup
from tests.test_uc1_office_page import signed_in
from src.intevia.services import library_documents as docs
from src.intevia.services.library_document_reads import document_link_choices
from src.intevia.services import root_genesis, root_publication
from tests import root_genesis_support, test_law_acts as laws
from tests import test_text_display
from tests import test_library_document_publication as publishing
from tests import test_sr_office_actions


def _post(actor, org, data, *, csrf=True, view=document_picker, accept_json=False, **host):
    request = RequestFactory().post("/compose/picker/", data)
    request.user = actor.credential
    if accept_json:
        request.META["HTTP_ACCEPT"] = "application/json"
    if csrf:
        request.META["HTTP_X_CSRFTOKEN"] = get_token(request)
        request.COOKIES["csrftoken"] = request.META["CSRF_COOKIE"]
    return view(request, org=org.organism_id, **host)


def _publish(org, actor, title, prior=None):
    args = publishing._args(org, actor)
    version = {"document_key": prior.document_key, "version_id": prior.version_id} if prior else {}
    saved = docs.document(action="add", **args, draft=replace(publishing._draft(), title=title), **version)
    publishing._confirm(args, saved, uuid4())
    return saved


def _choices_on_december_11(**kwargs):
    page = document_link_choices(**kwargs)
    for row in page["rows"]:
        row["published_at"] = datetime(2026, 12, 11, 0, 15, tzinfo=UTC)
    return page


@override_settings(ROOT_URLCONF="intevia.urls", ALLOWED_HOSTS=["intevia.test", "testserver"])
class PickerTests(TransactionTestCase):
    def payload(self, response):
        self.assertEqual(response.status_code, 200, "The admitted request should succeed.")
        self.assertPrivate(response)
        return json.loads(response.content)

    def assertPrivate(self, response):
        self.assertTrue({"private", "no-store"} <= set(response["Cache-Control"].split(", ")),
                        "Every picker response must be private and non-storable.")

    def refusal(self, response):
        self.assertPrivate(response)
        self.assertEqual(response.status_code, 404, "The unavailable selection needs the neutral status.")
        self.assertEqual(response.content, b"This document is unavailable.", "The refusal disclosed a difference.")
        return response.status_code, response.content, sorted(response.items())

    def test_private_paging(self):
        """U5-PICK-01. A private POST preserves the exact search on page two and rejects altered form state."""
        org, owner = laws.ordinary_birth()
        for n in range(11):
            _publish(org, owner, f"Lesson {n}")
        with patch("core.library_document_picker.reads.document_link_choices", side_effect=_choices_on_december_11):
            page = self.payload(_post(owner, org, {"intent": "search", "search": "  LeSSon "}))
        self.assertEqual(page["rows"][0]["published_date"], "11 Dec 2026",
                         "The picker must show the publication day with its three-letter English month.")
        self.assertEqual((page["total"], len(page["rows"])), (11, 10), "The first page must contain ten matches.")
        fields = {"intent": "page", "context": page["context"], "page": 2,
                  "paging_state": page["paging_state"], "search": "different"}
        second = self.payload(_post(owner, org, fields))
        self.assertEqual((second["page"], second["search"], len(second["rows"])), (2, "  LeSSon ", 1),
                         "Paging must retain the search from private form state.")
        self.assertNotIn(second["rows"][0]["address"], [row["address"] for row in page["rows"]],
                         "Page two must advance to the remaining choice.")
        self.refusal(_post(owner, org, fields | {"paging_state": fields["paging_state"] + "!"}))
        boundary = "📖" * 255
        self.assertEqual(self.payload(_post(owner, org, {"intent": "search", "search": boundary}))["search"],
                         boundary, "A search of 255 Unicode characters must fit, including supplementary characters.")
        too_long = _post(owner, org, {"intent": "search", "search": boundary + " "})
        self.assertEqual(too_long.status_code, 400, "The full search, including a trailing space, has a 255-character limit.")
        self.assertEqual(json.loads(too_long.content), {"error": "Use 255 characters or fewer to search by title."},
                         "The refusal must explain the search limit without reflecting the overlong text.")
        self.assertPrivate(too_long)
        denied = _post(owner, org, {"intent": "search"}, csrf=False)
        self.assertEqual(denied.status_code, 403, "A private lookup requires CSRF protection.")
        self.assertPrivate(denied)

    def test_current_publication_and_routes(self):
        """U5-PICK-02. Insertion refreshes the latest title, checks exact named routes and writes nothing."""
        org, owner = laws.ordinary_birth()
        saved = _publish(org, owner, "Before")
        page = self.payload(_post(owner, org, {"intent": "search"}))
        address = page["rows"][0]["address"]
        _publish(org, owner, "New [name]", saved)
        fields = {"intent": "insert", "context": page["context"], "address": address}
        with CaptureQueriesContext(connection) as captured:
            chosen = self.payload(_post(owner, org, fields))
        self.assertEqual(chosen["markdown"], r"[New \[name\]](" + address + ")",
                         "Insertion must use the freshly admitted title and escape the label.")
        self.assertEqual(chosen["decision"], {"source": address, "address": address, "kind": "document"},
                         "The editor needs a checked latest-document decision.")
        self.assertFalse(any(q["sql"].lstrip().upper().startswith(("INSERT ", "UPDATE ", "DELETE "))
                             for q in captured), "Insertion must not change the draft or count a view.")
        fixed = reverse("library_document_version", kwargs={"document_key": saved.document_key, "version_number": 1})
        for href, name in ((address, "library_document"), (fixed, "library_document_version")):
            match = resolve(href)
            self.assertIs(match.func, library_pages.document, "The picker address must reach the live reader.")
            self.assertEqual((match.view_name, match.kwargs["document_key"]), (name, saved.document_key))
            self.assertEqual(reverse(name, kwargs=match.kwargs), href)
        for target in (fixed, address + "edit/", address + "?page=2", "/missing/"):
            with self.subTest(target=target):
                self.refusal(_post(owner, org, fields | {"address": target}))
        with self.settings(ROOT_URLCONF=tuple(test_text_display.urlpatterns[:1])):
            self.refusal(_post(owner, org, fields))
            self.refusal(_post(owner, org, {"intent": "search"}))

    def test_audience_and_authoring_host(self):
        """U5-PICK-03. A public audience loses private choices and the Glossary even with forged form fields."""
        org, owner = laws.ordinary_birth()
        # One real writer holds office in both hosts. Only fixture registration is reused.
        with patch.object(laws.support, "register_test_learner", return_value=owner):
            foreign, other = laws.ordinary_birth()
        local = _publish(org, owner, "Host minutes")
        other_doc = _publish(foreign, other, "Foreign minutes")
        fields = {"intent": "search", "org": str(foreign.organism_id), "public": "false", "glossary_available": "yes"}
        member = self.payload(_post(owner, org, fields))
        self.assertEqual([row["title"] for row in member["rows"]], ["Host minutes"],
                         "Only the host's own private Library should be listed.")
        root_page = self.payload(_post(owner, org, fields | {"library": "root"}, view=document_form_post, accept_json=True))
        self.assertEqual(root_page["rows"], [], "Choosing the root Library must exclude the host's private publication.")
        glossary = {"intent": "insert", "context": member["context"], "address": reverse("glossary")}
        self.assertEqual(self.payload(_post(owner, org, glossary))["decision"]["kind"], "glossary",
                         "The signed-in members' audience can use the named Glossary.")
        private = glossary | {"address": reverse("library_document", kwargs={"document_key": local.document_key})}
        self.refusal(_post(owner, org, private, public_text=True))
        public = self.payload(_post(owner, org, fields, public_text=True))
        self.assertEqual((public["rows"], public["glossary"]), ([], None),
                         "A public form must use the signed-out reader's grants.")
        self.refusal(_post(owner, org, {"intent": "page", "context": public["context"],
                                        "paging_state": member["paging_state"]}, public_text=True))
        other_page = self.payload(_post(other, foreign, fields))
        website = {"intent": "website", "address": "https://example.org/", "label": "Guide"}
        self.payload(_post(other, foreign, website | {"context": other_page["context"]}))
        self.refusal(_post(other, foreign, website | {"context": member["context"]}))
        for selection in (private, glossary):
            self.refusal(_post(owner, org, selection | {"context": public["context"]}, public_text=True))
        self.refusal(_post(owner, org, private | {"address": reverse("library_document",
                                                                      kwargs={"document_key": other_doc.document_key})}))
        self.refusal(_post(laws.add_member(org), org, fields))
        self.refusal(_post(owner, org, fields, document_key=other_doc.document_key, version_id=other_doc.version_id))

    def test_root_writer_public_destination(self):
        """U5-PICK-06. The Founder can insert a public latest document under the visitor's audience."""
        root = root_genesis.execute(root_genesis_support.command())
        founder = root.founder_identity
        root_publication.declare(credential=founder.credential, organism_uuid=root.organism_id,
                                 request_uuid=uuid4(), accept_declaration=True,
                                 access_posture="PRIVATE_DECLARING_ACTOR")
        saved = _publish(root, founder, "Public guide")
        from tests.test_library_document_reads import _share_root
        _share_root(dict(root=True, credential=founder.credential, organism_uuid=root.organism_id), saved)
        page = self.payload(_post(founder, root, {"intent": "search", "public": "false"}))
        self.assertIsNone(page["glossary"], "A signed-in Founder cannot lend Glossary access to visitors.")
        expected = reverse("library_document", kwargs={"document_key": saved.document_key})
        self.assertEqual([r["address"] for r in page["rows"]], [expected], "Visitors need the latest public address.")
        choice = {"intent": "insert", "address": expected, "context": page["context"]}
        self.assertEqual(self.payload(_post(founder, root, choice))["label"], "Public guide",
                         "A public target must be insertable after a fresh check.")

    def test_standing_lost_while_open(self):
        """U5-PICK-04. Ending the Coordinator's office makes an open choice indistinguishable from an absent one."""
        fx = test_sr_office_actions.SROfficeActionTests()
        fx.setUp()
        _publish(fx.organism, fx.actor, "Office handover")
        page = self.payload(_post(fx.actor, fx.organism, {"intent": "search"}))
        choice = {"intent": "insert", "context": page["context"], "address": page["rows"][0]["address"]}
        absent = reverse("library_document", kwargs={"document_key": uuid4()})
        baseline = self.refusal(_post(fx.actor, fx.organism, choice | {"address": absent}))
        self.payload(_post(fx.actor, fx.organism, choice))
        office = models.ContextualRoleAssignment.objects.get(
            membership=fx.founder_member, role_definition__code="COORDINATOR", circle__isnull=True)
        second, _ = fx._appoint(office.role_definition, fx._member())
        current = self.payload(_post(second.identity, fx.organism, {"intent": "search"}))
        self.payload(_post(second.identity, fx.organism, choice | {"context": current["context"]}))
        self.refusal(_post(second.identity, fx.organism, choice))
        fx.roles.transition_assignment(fx._transition_command(office, "END", fx.actor))
        self.assertEqual(self.refusal(_post(fx.actor, fx.organism, choice)), baseline,
                         "Loss of office must produce the same answer as an absent target.")

    def test_website_and_label(self):
        """U5-PICK-05. Website insertion rebuilds HTTPS, measures the escaped label and keeps site aliases internal."""
        org, owner = laws.ordinary_birth()
        page = self.payload(_post(owner, org, {"intent": "search"}))
        form = {"intent": "website", "context": page["context"], "address": "https://EXAMPLE.org:443/a%20b",
                "label": "Read [here]"}
        self.assertEqual(self.payload(_post(owner, org, form))["markdown"],
                         r"[Read \[here\]](https://example.org/a%20b)", "The writer and server must agree on escapes.")
        with self.settings(ALLOWED_HOSTS=["*"]):
            self.refusal(_post(owner, org, form))
        invalid = _post(owner, org, form | {"label": "[" * 81})
        self.assertEqual(invalid.status_code, 400, "The limit includes the generated escapes.")
        self.assertPrivate(invalid)
        with self.settings(LIBRARY_SITE_ORIGINS=("https://alias.test:8443",)):
            self.refusal(_post(owner, org, form | {"address": "https://alias.test:8443/glossary/"}))

    def test_authoring_help_and_picker_date(self):
        """U5-PICK-07. The add form shows one external Preview hint and its enhanced picker uses the UTC day."""
        org, owner = laws.ordinary_birth()
        _publish(org, owner, "Reading list")
        request = RequestFactory().get("/compose/")
        request.user = owner.credential
        page = document_text_form(request, {"content": ""}, org=org.organism_id)
        markup = Markup(page.render().content.decode())
        form, = markup.select("form")
        editor, = markup.select("div", within=form, classes=("text-editor",))
        hint = "Choose Preview to check document text before publishing."
        self.assertEqual(form["text"].count(hint), 1, "Show the Preview sentence exactly once on the add form.")
        self.assertNotIn(hint, editor["text"], "The Preview sentence belongs outside the editable box.")
        with timezone.override("America/Los_Angeles"), patch(
            "core.library_document_picker.reads.document_link_choices", side_effect=_choices_on_december_11
        ):
            result = self.payload(_post(owner, org, {"intent": "search", "search": "Reading list"},
                                        view=document_form_post, accept_json=True))
        self.assertEqual(result["rows"][0]["published_date"], "11 Dec 2026",
                         "The enhanced picker must keep the UTC day even when the local day is earlier.")

    def test_authoring_form_preview(self):
        """U5-PICK-10. The add form submits the writer's exact draft to Preview with or without the editor."""
        org, owner = laws.ordinary_birth()
        request = RequestFactory().get("/compose/")
        request.user = owner.credential
        draft = {"title": "Minutes", "content": "  First line\nNext", "author_credit": "Board",
                 "source": "Minutes book", "may_share": "on"}
        initial = document_text_form(request, draft, org=org.organism_id, cancel_url="/back/")
        self.assertPrivate(initial)
        markup = Markup(initial.render().content.decode())
        form, = markup.select("form", classes=("field-stack",))
        entry, = markup.select("textarea", name="content", within=form)
        self.assertEqual(entry["text"].removeprefix("\n"), draft["content"], "The ordinary field must show the draft.")
        controls = [n["attrs"] for n in markup.nodes if any(p is form for p in n["parents"]) and "name" in n["attrs"]]
        self.assertEqual({a["name"] for a in controls}, {"csrfmiddlewaretoken", "authoring_state", "title", "content", "own_work",
                                                           "author_credit", "source", "may_share", "action"},
                         "The add form must submit authoring controls alone.")
        submit, = markup.select("button", within=form, name="action", type="submit")
        self.assertEqual((submit["text"], submit["attrs"]["value"]), ("Preview", "add"),
                         "Preview must send the action that saves the exact edited version.")
        self.assertTrue(markup.select("a", href="/back/", within=form), "Cancel must navigate to the host's return page.")
        no_scripts = markup.select("noscript", within=form)[0]
        notice, = markup.select("div", within=no_scripts, classes=("notice", "warning"))
        self.assertIn("Scripts are turned off in your browser, so the formatting toolbar isn't shown.", notice["text"],
                      "The scripts-off warning must explain why the toolbar is absent.")
        help_link, = markup.select("a", within=notice, href=TURNING_SCRIPTS_ON_URL, target="_blank")
        self.assertTrue(markup.select("svg", within=help_link, classes=("pop-out-icon",)),
                        "The root help link must include the house pop-out icon.")

        guidance, = markup.select("details", classes=("field-guidance",), within=form)
        summary, = markup.select("summary", within=guidance)
        self.assertEqual(summary["text"], "Read more", "The disclosure must be named Read more.")
        self.assertEqual([row["text"] for row in markup.select("li", within=guidance)],
                         ["a heading with #", "a list item with -", "a quotation with >"],
                         "Read more must show the three line starts in the ruled order.")
        self.assertEqual([row["text"] for row in markup.select("p", within=guidance)],
                         ["Start:", "Write **words** for bold.", "Write a link as [link text](address)."],
                         "Read more must give the ruled examples exactly as the writer can type them.")
        self.assertEqual([node["text"] for node in markup.select("strong", within=guidance)], ["bold"],
                         "The guidance must show how the bold example looks.")
        state, = markup.select("input", name="authoring_state", within=form)
        signed = state["attrs"]["value"]
        self.assertFalse(markup.select("div", id="document-refusal"), "The initial form must not focus a refusal.")

        callback = Mock(return_value=HttpResponse(status=204))
        def post(data, **kwargs):
            return _post(owner, org, data, view=document_form_post, publication_handler=callback, **kwargs)

        with CaptureQueriesContext(connection) as queries:
            for bad in ({"intent": "search"}, {"action": "add", "intent": "search"}, {"action": ["add", "add"]},
                        {"action": "publish"}, {"action": "add", "accept": "yes"}):
                refused = post(draft | bad)
                self.assertEqual(refused.status_code, 400, "A mixed or unrelated action cannot submit the draft.")
                self.assertPrivate(refused)
                self.assertEqual(refused.context_data["text_field"].value(), draft["content"],
                                 "An action refusal must preserve the writer's words.")
            for case, token, scope in (("damaged signature", signed + "!", False),
                                       ("different audience", signed, True)):
                with self.subTest(state=case):
                    refused = post(draft | {"action": "add", "authoring_state": token}, public_text=scope)
                    self.assertEqual(refused.status_code, 400, "An invalid or foreign signed draft must stop Preview.")
                    self.assertPrivate(refused)
                    page = Markup(refused.render().content.decode())
                    card, = page.select("div", classes=("notice", "refusal"), role="alert", tabindex="-1", autofocus=None)
                    self.assertEqual(form["attrs"]["action"], "#" + card["attrs"]["id"],
                                     "A refused native POST must put focus on its own notice.")
                    self.assertEqual(card["text"], "The draft form could not be checked. Review your text.",
                                     "Both rejected states must explain why the draft needs checking.")
                    self.assertEqual(refused.context_data["text_field"].value(), draft["content"],
                                     "A refused state must keep the submitted text available.")
            for damaged in ({}, {"content": ""}, {"content__encoding": "json-string", "content": '"unfinished'},
                            {"content__encoding": "not-ready", "content": "Still typing"}):
                refused = post({"action": "add"} | damaged)
                self.assertEqual(refused.status_code, 400, "Missing or unfinished text must stop the hand-off.")
                self.assertTrue(refused.context_data["text_field"].errors, "The bound text field must explain the refusal.")
            self.assertEqual(post(draft | {"action": "add"}, csrf=False).status_code, 403,
                             "A document submission requires CSRF.")
        callback.assert_not_called()
        self.assertFalse(any(q["sql"].lstrip().upper().startswith(("INSERT ", "UPDATE ", "DELETE ")) for q in queries),
                         "A refused form must not write.")
        for content, transport in ((draft["content"], {"content": "  First line\r\nNext"}),
                                   ("Plain text", {"content": "Plain text"}),
                                   ("  mixed\r\nend\r", {"content": json.dumps("  mixed\r\nend\r"),
                                                       "content__encoding": "json-string"})):
            with self.subTest(content=content):
                callback.reset_mock()
                response = post(draft | transport | {"action": submit["attrs"]["value"], "authoring_state": signed})
                self.assertEqual(response.status_code, 204, "Preview must reach the host.")
                callback.assert_called_once()
                expected = docs.Draft(title=draft["title"], content=content, author_credit=draft["author_credit"],
                                      source=draft["source"], declaration_kind="SHARED", declaration=docs.SHARING_DECLARATION)
                self.assertEqual(callback.call_args.kwargs["draft"], expected,
                                 "The host must receive the exact cleaned text, title and attribution.")

        callback.reset_mock()
        cleared = draft | {"author_credit": ""}
        response = post(cleared | {"action": "add", "authoring_state": signed})
        self.assertEqual(response.status_code, 400)
        self.assertIn("author_credit", response.context_data["form"].errors)
        callback.assert_not_called()
        response = post(cleared | {"action": "add", "own_work": "on"})
        self.assertEqual(response.status_code, 204)
        self.assertEqual(callback.call_args.kwargs["draft"], docs.Draft(title=draft["title"], content=draft["content"],
                                                                       declaration=docs.AUTHOR_DECLARATION))

    def test_routed_add_and_field_refusals(self):
        """U5-ADD-01. The add page keeps the native fields in order and previews only an authorised, complete draft."""
        lo, actor = laws.ordinary_birth()
        address = reverse("library_document_add", args=[lo.organism_id])
        client = signed_in(actor)
        response = client.get(address)
        self.assertEqual(response.status_code, 200)
        page = Markup(response.content.decode())
        form, = page.select("form", classes=("library-add-form",))
        names = [n["attrs"]["name"] for n in page.nodes if any(p is form for p in n["parents"]) and
                 n["tag"] in ("input", "textarea") and n["attrs"].get("type") != "hidden" and "name" in n["attrs"]]
        self.assertEqual(names, ["title", "own_work", "author_credit", "source", "may_share", "content"])
        for name, label in (("title", "Title"), ("content", "Document text")):
            field_label, = page.select("label", **{"for": "document-" + name})
            self.assertEqual(field_label["text"], label)
        own, = page.select("input", name="own_work")
        self.assertIn("checked", own["attrs"])
        shared, = page.select("div", **{"data-shared-work": None})
        self.assertNotIn("hidden", shared["attrs"], "With scripts off the complete sharing block must be accessible.")
        self.assertIn("Leave blank if you wrote it.", shared["text"])
        self.assertIn("A book, a website or a person, so readers can find the original.", shared["text"])
        self.assertIn(f"I may share this document with members of {response.context_data['organisation_name']}.", shared["text"])
        cancel, = page.select("a", within=form, classes=("button", "secondary"))
        self.assertEqual(cancel["attrs"]["href"], reverse("organisation_library", args=[lo.organism_id]))
        self.assertEqual(self.client.get(address).status_code, 404)
        post = {"action": "add", "content": "[Site](https://example.org/)", "title": " "}
        before = models.LibraryDocument.objects.count()
        refused = client.post(address, post)
        self.assertEqual(refused.status_code, 400)
        self.assertEqual(set(refused.context_data["form"].errors), {"title", "author_credit", "source", "may_share"})
        bound = Markup(refused.content.decode())
        for field in refused.context_data["form"].errors:
            control, = bound.select("input", name=field)
            message = control["attrs"]["id"] + "_errors"
            self.assertIn(message, control["attrs"]["aria-describedby"].split())
            self.assertTrue(bound.select("div", id=message))
        self.assertEqual(refused.context_data["text_field"].value(), post["content"])
        self.assertEqual(refused.context_data["text_field"].field.widget.decisions, [
            {"source": "https://example.org/", "address": "https://example.org/", "kind": "website"}])
        outsider = signed_in(laws.add_member(lo))
        self.assertEqual(outsider.post(address, post | {"title": "Unknown", "own_work": "on"}).status_code, 404)
        self.assertEqual(models.LibraryDocument.objects.count(), before)
        for own_work in (False, True):
            with self.subTest(own_work=own_work):
                data = post | {"title": "Notes", "author_credit": "Jo Henley", "source": "Handbook", "may_share": "on"}
                if own_work:
                    data["own_work"] = "on"
                    data.pop("source")
                preview = client.post(address, data, follow=True)
                self.assertEqual(preview.status_code, 200)
                page = Markup(preview.content.decode())
                warnings = page.select("aside", classes=("notice", "warning"))
                self.assertEqual(bool(warnings), own_work, "Typing an author alone must trigger the set-aside note on own work.")
                facts, = page.select("dl", classes=("record-facts",))
                labels = [n["text"] for n in page.select("dt", within=facts)]
                self.assertEqual("Source" in labels, not own_work)
                self.assertEqual("Added by" in labels, not own_work)
                self.assertIn(actor.display_name + (" (you)" if own_work else " (you), who may share it with members"), facts["text"])
                self.assertEqual("Handbook" in facts["text"], not own_work)
                self.assertEqual(preview.context["preview"].draft.author_credit, actor.display_name if own_work else "Jo Henley")
                self.assertEqual(models.LibraryResource.objects.get(current_version_id=preview.context["preview"].version_id).state,
                                 "draft", "Preview may save the version but cannot publish it.")

    def test_root_add_sharing(self):
        """U5-ADD-02. Permission to share publicly does not itself publish to visitors."""
        root = root_genesis.execute(root_genesis_support.command())
        person = root.founder_identity
        client = signed_in(person)
        url = reverse("library_document_add", args=[root.organism_id])
        self.assertContains(client.get(url), "I may share this document publicly.")
        reviewed = client.post(url, {"title": "A public text", "content": "Text", "may_share": "on",
                                     "author_credit": "Jo Henley", "source": "Handbook", "action": "add"}, follow=True)
        self.assertContains(reviewed, person.display_name + " (you), who may share it with members")
        self.assertEqual(docs._claim(reviewed.context["preview"].version_id)[2:],
                         ("I confirm I may share this exact version publicly.", "SHARED"))

        root_note = "You are publishing to INTEVIA’s members. Public sharing is a separate choice."
        self.assertContains(reviewed, root_note)
        page = Markup(reviewed.content.decode())
        form, = page.select("form", classes=("library-actions",))
        review_url = form["attrs"]["action"]
        refused = client.post(review_url, {"action": "publish", "review_state": reviewed.context["review_state"]})
        self.assertEqual(refused.status_code, 409, "The screen must enforce the standing root declaration.")
        self.assertNotContains(refused, "The version changed while you were reviewing it.", status_code=409)
        root_publication.declare(credential=person.credential, organism_uuid=root.organism_id, request_uuid=uuid4(),
                                 accept_declaration=True, access_posture="PRIVATE_DECLARING_ACTOR")
        fresh = client.get(review_url)
        published = client.post(review_url, {"action": "publish", "review_state": fresh.context["review_state"]})
        self.assertContains(published, "Members of INTEVIA can now read it.")
        success = Markup(published.content.decode())
        open_link, = success.select("a", within=success.select("div", classes=("library-actions",))[0], classes=("primary",))
        self.assertEqual(self.client.get(open_link["attrs"]["href"]).status_code, 404)
        preview = reviewed.context["preview"]
        share = reverse("library_public_request", args=[root.organism_id, preview.document_key, 1])
        self.assertContains(client.get(share), "Make this version public")
        self.assertEqual(client.post(share, {"action": "make_public", "digest": preview.digest,
                                            "declare1": "yes", "declare2": "yes", "declare3": "yes"}).status_code, 302)
        self.assertContains(self.client.get(open_link["attrs"]["href"]), "Jo Henley", msg_prefix="A visitor can read the published root version.")


class TextEditorFieldTests(SimpleTestCase):
    def test_add_form_spacing(self):
        """U5-ADD-03. The compiled add form uses the house block and button gaps with no extra checkbox margin."""
        from pathlib import Path
        from django.contrib.staticfiles import finders
        from tests.test_f0_ui import DesignLanguageStyleTests
        from tests.test_uc1_render import declarations

        css = Path(finders.find("core/f0.css")).read_text(encoding="utf-8")
        self.assertEqual(declarations(css, ".field-stack")["gap"], "var(--space-lg)")
        shared_fields = DesignLanguageStyleTests().rules_naming(".library-add-form>.library-shared-fields")
        self.assertEqual(shared_fields.get("margin"), "0")
        self.assertEqual(declarations(css, ".field-stack label:has(>input[type=checkbox])")["margin-block"], "0")
        self.assertEqual(declarations(css, ".button-row:has(>.button)")["gap"], "2rem")

    def test_bound_text_transport(self):
        """U5-PICK-12. The shared field preserves exact text and makes a failed or unfinished transfer a field error."""
        class Notes(forms.Form):
            notes = TextEditorField(required=False)

        empty = Markup(str(Notes()["notes"]))
        pager, = empty.select("nav", classes=("list-pages",), **{"data-pages": None})
        controls = [n for n in empty.nodes if n["parents"] and n["parents"][-1] is pager]
        self.assertEqual([(n["tag"], n["text"], n["attrs"].get("aria-label")) for n in controls],
                         [("button", "‹", "Previous page"), ("span", "", None), ("button", "›", "Next page")],
                         "OG places two named chevrons either side of the live page count.")
        library, = empty.select("select", **{"data-library": None})
        empty_options = empty.select("option", within=library, value="")
        self.assertEqual([option["text"] for option in empty_options], ["Choose a Library"],
                         "The empty option in the Library chooser must read Choose a Library.")
        self.assertFalse(empty.select("p", **{"data-hint": None}), "A field with no supplied hint must have no inline hint.")

        source = "  first 📖\rsecond\nthird\r\nlast  "
        for posted in ({"notes": source}, {"notes": json.dumps(source), "notes__encoding": "json-string"}):
            with self.subTest(encoded="notes__encoding" in posted):
                form = Notes(posted)
                self.assertTrue(form.is_valid(), "Both plain and encoded text should bind.")
                self.assertEqual(form.cleaned_data["notes"], source, "Every space and line ending must survive.")
        for marker, value in (("json-string", "42"), ("json-string", '"unfinished'),
                              ("json-string", r'"left\ud800right"'), ("json-string", None),
                              ("not-ready", "Still typing"), ("unknown", "Words")):
            with self.subTest(marker=marker, value=value):
                data = {"notes__encoding": marker}
                if value is not None:
                    data["notes"] = value
                form = Notes(data)
                self.assertFalse(form.is_valid(), "An incomplete or malformed transfer must be refused even on an optional field.")
                self.assertTrue(form.has_error("notes", "editor_transport"), "The refusal must be shown on the text field.")
                self.assertNotIn("notes", form.cleaned_data, "A refused transfer must have no saveable field value.")
                markup = Markup(str(form["notes"]))
                editable = markup.select("textarea", name="notes")[0]["text"].removeprefix("\n")
                if value == r'"left\ud800right"':
                    self.assertEqual(editable, r"left\ud800right", "The incomplete character must leave its surrounding words editable.")
                elif marker == "not-ready":
                    self.assertEqual(editable, value, "The writer must be able to recover the unfinished words.")
                elif value is not None:
                    self.assertEqual(editable, "", "An encoded envelope must never become the editable draft.")
                    self.assertTrue(any(n["text"] == value for n in markup.select("pre")),
                                    "Unrecognised bytes must be available as separate, escaped recovery text.")

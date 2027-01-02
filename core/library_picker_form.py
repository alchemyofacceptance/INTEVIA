"""Bind the Library authoring form and dispatch enhanced picker requests separately."""

import copy
import json
from dataclasses import replace

from django import forms
from django.core import signing
from django.http import HttpResponseBadRequest
from django.template.response import TemplateResponse
from django.urls import reverse_lazy
from django.views.decorators.csrf import csrf_protect

from core import models
from core.cache import personal_response
from core.library_document_picker import PICKER_REFUSALS, document_picker, picker_scope
from core.text_editor_field import TextEditor, TextEditorField
from src.intevia.services import _record_names, library_documents as documents, library_how_pages, text_display
from src.intevia.services.library_document_reads import unavailable_response


TURNING_SCRIPTS_ON_URL = reverse_lazy("library_document", args=[library_how_pages.SCRIPTS])
_TEMPLATE = "core/components/library_picker_form.html"
_EXACT_FIELDS = ("content", "title", "author_credit", "source")
KEEPERS = ((documents.ORGANISATION, "The organisation"), (documents.AUTHOR, "Only me"))
_OTHER_ACTION_FIELDS = {
    "intent", "context", "paging_state", "search", "page", "size", "library",
    "address", "label", "website_address", "position", "draft_state",
    "accept", "operation_uuid", "publish", "preview", "declaration", "declaration_kind", "owning_circle_id", "root",
}


class DocumentTextForm(forms.Form):
    title = forms.CharField(label="Title", required=False, strip=False)
    own_work = forms.BooleanField(label="I wrote this document.", required=False, initial=True)
    author_credit = forms.CharField(label="Who wrote this?", required=False, strip=False,
                                   help_text="Leave blank if you wrote it.")
    source = forms.CharField(label="Where did it come from?", required=False, strip=False,
                             help_text="A book, a website or a person, so readers can find the original.")
    may_share = forms.BooleanField(required=False)
    keeper = forms.ChoiceField(label="Who looks after this document?", required=False, choices=KEEPERS, widget=forms.RadioSelect)
    content = TextEditorField(label="Document text", required=False)

    def __init__(self, data=None, *, widget, act, public, document_key=None, **kwargs):
        self.attribution_set_aside = False
        self.document_key, self.person = document_key, act.actor.pk
        kept = documents.keeping(document_key, act.actor.pk) if document_key else None
        # The author alone is asked, and only while no other member has written a version.
        self.asks_keeper = kept is None or kept["chooses"]
        self.keeper_needed = kept is None
        self.follows = documents.own_declaration(document_key, act.actor.pk) == documents.FOLLOWING_DECLARATION
        if kept and kept["asked"]:
            kwargs["initial"] = {"keeper": kept["keeper"], **(kwargs.get("initial") or {})}
        if data is not None and data.get("own_work") == "on":
            self.attribution_set_aside = any(data.get(key, "").strip() for key in ("author_credit", "source"))
            data = data.copy()
            for key in ("author_credit", "source", "may_share"):
                data.pop(key, None)
        super().__init__(data, auto_id="document-%s", label_suffix="", **kwargs)
        self.publisher = act.actor.display_name
        self.root = act.home.platform_root
        self.founder_route = json.loads(act.source).get("route") == "ROOT_EXCEPTION"
        self.public = public
        self.organisation, self.organisation_short_label = _record_names.full_name_and_short_label(owner_id=act.home.pk, cut=act.received)
        if not self.asks_keeper:
            del self.fields["keeper"]
        if self.follows:
            self.fields["own_work"].label = "I wrote this version, from the version before it."
        self.fields["may_share"].label = ("I may share this document publicly." if self.founder_route else
                                          f"I may share this document with members of {self.organisation}.")
        widget = copy.copy(widget)
        widget.attrs = widget.attrs.copy()
        widget.hint = "Choose Preview to check document text before publishing."
        widget.inline_hint = False
        self.fields["title"].widget.attrs["aria-required"] = "true"
        widget.attrs["aria-required"] = "true"
        self.fields["content"].help_text = widget.hint
        widget.required_message = "The document needs some text."
        widget.load_message = "The formatting controls couldn’t load. You can still write and preview your document."
        widget.limit_message = "This document already links to 100 different INTEVIA destinations. Choose one already used or replace a link."
        widget.removed_message = "Link removed. The words are still in the document."
        self.fields["content"].widget = widget

    def clean(self):
        cleaned = super().clean()
        for key in ("own_work", "may_share"):
            if key in self.data and self.data[key] != "on":
                self.add_error(key, "Check this box to confirm, or leave it unticked.")
        if not cleaned.get("title", "").strip() and "title" not in self.errors:
            self.add_error("title", "Enter a title.")
        if not cleaned.get("content", "").replace("\ufeff", "").strip() and "content" not in self.errors:
            self.add_error("content", "The document needs some text.")
        if not self.publisher.strip():
            self.add_error("own_work" if cleaned.get("own_work") else "may_share",
                           "Set your display name before reviewing this document.")
        if cleaned.get("own_work") and self.keeper_needed and not cleaned.get("keeper") and "keeper" not in self.errors:
            self.add_error("keeper", "Choose who looks after this document.")
        if not cleaned.get("own_work"):
            cleaned["keeper"] = ""
            for key, message in (("author_credit", "Say who wrote the document."), ("source", "Say where it came from."),
                                 ("may_share", "Confirm that you may share this document.")):
                value = cleaned.get(key)
                if key not in self.errors and not (value.strip() if isinstance(value, str) else value):
                    self.add_error(key, message)
        return cleaned

    def document_draft(self):
        data = self.cleaned_data
        own = data["own_work"]
        return documents.Draft(title=data["title"], content=data["content"], author_credit=data["author_credit"],
                               source=data["source"], declaration_kind="OWN" if own else "SHARED",
                               declaration=documents.own_declaration(self.document_key, self.person) if own else documents.sharing_declaration(self.founder_route))


def _widget(supplied, document_key, version_id):
    if supplied is not None:
        return supplied
    grammar = None
    if document_key is None and version_id is None:
        grammar = models.LibraryDocumentVersion._meta.get_field("grammar").get_default()
    return TextEditor(grammar=grammar)


def _authoring_data(post, receipt):
    token = post.get("authoring_state")
    if token is None:
        return post, False
    context, originals = signing.Signer(salt="library-document-authoring").unsign_object(token)
    if context != receipt or not isinstance(originals, dict):
        raise signing.BadSignature

    # Native textareas normalise CR/LF on submit. Enhanced posts carry the exact source.
    def canonical(text):
        return text.replace("\r\n", "\n").replace("\r", "\n")

    data = post.copy()
    for key, previous in originals.items():
        if key not in _EXACT_FIELDS:
            continue
        if key == "content" and "content__encoding" in post:
            continue
        value = post.get(key)
        if value and canonical(value) == canonical(previous):
            data[key] = previous
    return data, bool(originals.get("set_aside") and data.get("own_work") == "on")


def _render(request, form, *, org, template, cancel_url, receipt, notice="", status=200, kept=None):
    if form.is_bound:
        form.is_valid()
        source = form.cleaned_data
    else:
        source = form.initial
    originals = {key: source[key] for key in _EXACT_FIELDS if isinstance(source.get(key), str)}
    if form.attribution_set_aside:
        originals["set_aside"] = True
    state = signing.Signer(salt="library-document-authoring").sign_object([receipt, originals], compress=True)
    widget = form.fields["content"].widget
    if widget.grammar == text_display.SIMPLE_MARKDOWN_1 and "content" in originals:
        widget.decisions = text_display.editor_link_decisions(originals["content"], public=form.public, credential=request.user)
    return TemplateResponse(request, template, {
        "form": form, "text_field": form["content"], "authoring_state": state, "cancel_url": cancel_url,
        "library_org": org, "organisation_name": form.organisation,
        "organisation_short_label": form.organisation_short_label,
        "form_heading": {"library_document_edit": "Edit document", "library_document_new_version": "Write a new version"}.get(
            getattr(request.resolver_match, "url_name", None), "Add a document"),
        "kept": kept, "new_version": getattr(request, "library_next_version", None),
        "scripts_help_url": TURNING_SCRIPTS_ON_URL, "notice": notice,
    }, status=status)


@personal_response
def document_text_form(request, draft, *, org, document_key=None, version_id=None, public_text=False,
                       template=_TEMPLATE, editor_widget=None, cancel_url="../"):
    try:
        with picker_scope(request, org=org, document_key=document_key, version_id=version_id,
                          public_text=public_text) as (scope, receipt, act):
            form = DocumentTextForm(initial=draft, act=act, public=scope["public"], document_key=document_key, widget=_widget(editor_widget, document_key, version_id))
            return _render(request, form, org=org, receipt=receipt, template=template, cancel_url=cancel_url)
    except PICKER_REFUSALS:
        return unavailable_response(request)


@personal_response
def words_kept(request, *, org, document_key, version_id, kept, template, editor_widget, cancel_url):
    # Somebody saved another version while this one was written. These words are not saved, and none of them is lost.
    try:
        with picker_scope(request, org=org, document_key=document_key, version_id=version_id, public_text=False) as (scope, receipt, act):
            form = DocumentTextForm(request.POST, act=act, public=scope["public"], document_key=document_key, widget=editor_widget)
            return _render(request, form, org=org, receipt=receipt, template=template, cancel_url=cancel_url, kept=kept, status=409)
    except PICKER_REFUSALS:
        return unavailable_response(request)


@personal_response
@csrf_protect
def document_form_post(request, *, org, document_key=None, version_id=None, public_text=False,
                       publication_handler=None, editor_template=_TEMPLATE,
                       editor_widget=None, cancel_url="../"):
    if request.method != "POST":
        return HttpResponseBadRequest("Submit the form again.")
    if request.headers.get("Accept") == "application/json":
        return document_picker(request, org=org, document_key=document_key, version_id=version_id,
                               public_text=public_text)

    post = request.POST
    widget = _widget(editor_widget, document_key, version_id)
    try:
        with picker_scope(request, org=org, document_key=document_key, version_id=version_id,
                          public_text=public_text) as (scope, receipt, act):
            try:
                data, earlier_set_aside = _authoring_data(post, receipt)
            except signing.BadSignature:
                form = DocumentTextForm(post, act=act, public=scope["public"], document_key=document_key, widget=widget)
                return _render(request, form, org=org, receipt=receipt, template=editor_template, cancel_url=cancel_url,
                               notice="The draft form could not be checked. Review your text.", status=400)
            form = DocumentTextForm(data, act=act, public=scope["public"], document_key=document_key, widget=widget)
            form.attribution_set_aside |= earlier_set_aside
            if (_OTHER_ACTION_FIELDS.intersection(post) or any(len(post.getlist(key)) != 1 for key in post)
                    or post.get("action") != "add" or publication_handler is None):
                return _render(request, form, org=org, receipt=receipt, template=editor_template, cancel_url=cancel_url,
                               notice="Choose one form action.", status=400)
            if "content" not in post:
                form.add_error("content", "The text field was missing. Review your text and submit again.")
            if not form.is_valid():
                return _render(request, form, org=org, receipt=receipt, template=editor_template, cancel_url=cancel_url, status=400)
            draft = form.document_draft()
            if document_key is not None:
                circle = models.LibraryDocument.objects.values_list("owning_circle_id", flat=True).get(
                    document_key=document_key, organisation=act.home)
                draft = replace(draft, owning_circle_id=circle)
    except PICKER_REFUSALS:
        return unavailable_response(request)
    try:
        return publication_handler(request, draft=draft, org=org, root=form.root, publisher=form.publisher,
                                   organisation=form.organisation, organisation_short_label=form.organisation_short_label,
                                   document_key=document_key, version_id=version_id,
                                   set_aside=form.attribution_set_aside,
                                   **({"keeper": form.cleaned_data["keeper"]} if form.cleaned_data.get("keeper") else {}))
    except documents.DocumentRefused as error:
        if error.code in ("AUTHORITY", "UNAVAILABLE"):
            return unavailable_response(request)
        fields = {"EMPTY_TEXT": "content", "LIBRARY_DOCUMENT_TITLE_REQUIRED": "title",
                  "LIBRARY_DOCUMENT_CREDIT_REQUIRED": "author_credit", "LIBRARY_DOCUMENT_SOURCE_REQUIRED": "source",
                  "LIBRARY_DOCUMENT_AUTHOR_DECLARATION_REQUIRED": "own_work" if draft.declaration_kind == "OWN" else "may_share"}
        key = fields.get(error.code)
        if key:
            form.add_error(key, error.cause)
        return _render(request, form, org=org, receipt=receipt, template=editor_template, cancel_url=cancel_url,
                       notice="" if key else str(error), status=400)

"""Owner-only Study Note pages with a signed, unsaved preview."""

import json
import logging
from hashlib import sha256
from uuid import UUID, uuid4

from django.contrib.auth.decorators import login_required
from django.core import signing
from django.shortcuts import render
from django.urls import reverse
from django.utils.crypto import constant_time_compare
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.http import require_http_methods, require_safe

from core import reading_list_pages as feedback
from core.cache import personal_response
from core.text_editor_field import TextEditorField, UnusableEditorText
from src.intevia.services import personal_library as commands
from src.intevia.services import personal_library_reads as reads
from src.intevia.services.text_display import SIMPLE_MARKDOWN_1, render_text

_log = logging.getLogger(__name__)


@personal_response
def source_missing(request):
    _log.warning("Study Notes refused. No admitted document at this address.")
    return render(request, "core/note_missing.html", {"source_missing": True, "hide_membership_navigation": True},
                  status=404)


@personal_response
def item_missing(request):
    _log.warning("Study Notes refused. No available personal note.")
    return render(request, "core/note_missing.html", {"hide_membership_navigation": True}, status=404)


def _failure(request, error, *, source=False, removing=False):
    if error.code == "LOGIN" and request.method == "POST":
        return feedback.sign_in(request)
    if error.code == "DATABASE" or error.uncertain:
        return render(request, "core/note_missing.html",
                      {"database": True, "uncertain": error.uncertain, "removing": removing}, status=503)
    return source_missing(request) if source else item_missing(request)


def _result_page(request, template, **data):
    response = render(request, template, dict(data, result=feedback._result(request)))
    if request.method == "GET":
        feedback.clear_result(request, response)
    return response


@personal_response
@login_required(login_url="login")
@require_safe
def index(request):
    try:
        page = reads.my_study_notes(request)
    except commands.PersonalLibraryRefused as error:
        return _failure(request, error)
    page["last"] = page["start"] + len(page["rows"])
    return _result_page(request, "core/study_notes.html", paging=page, query=feedback._paging(request, page))


@personal_response
@require_safe
def grouped(request, key):
    try:
        source = reads.admitted_source(request, document_key=key, own_notes=True)
        result = reads.notes_on_document(request, document_key=key)
    except commands.PersonalLibraryRefused as error:
        return _failure(request, error, source=True)
    for group in result["groups"]:
        seen = set()
        for ordinal, row in enumerate(group["notes"], start=1):
            minute = row["created_at"].replace(second=0, microsecond=0)
            if minute in seen:
                row["ordinal"] = ordinal
            seen.add(minute)
    return render(request, "core/document_study_notes.html", dict(
        result, source=source, heading="My notes on this document", crumb="My notes on this document",
        earlier=bool(result["total"] and not any(g["open"] for g in result["groups"])),
        may_write=not any(g.get("off_list") for g in result["groups"]),
    ))


@personal_response
@require_safe
def detail(request, note):
    try:
        row = reads.read_note(request, note_key=note)
    except commands.PersonalLibraryRefused as error:
        return _failure(request, error)
    back = reverse("my_study_notes") + feedback._paging(request) + "#note-" + str(note)
    return _result_page(request, "core/study_note.html", note=row, source=row["source"], back=back,
                        heading="Study Note", crumb="Study Note")


@personal_response
@csrf_protect
@require_http_methods(["GET", "HEAD", "POST"])
def remove(request, note):
    try:
        if request.method == "POST":
            if request.POST.get("confirm") != "remove":
                return item_missing(request)
            commands.remove_note(request, note_key=note)
            return feedback._success(request, reverse("my_study_notes"), "removed")
        row = reads.read_note(request, note_key=note)
    except commands.PersonalLibraryRefused as error:
        return _failure(request, error, removing=True)
    return render(request, "core/study_note_remove.html", dict(
        note=row, source=row["source"], heading="Remove this Study Note?", crumb="Remove Study Note",
    ))


def _digest(words):
    return sha256(words.encode("utf-8")).hexdigest()


def _signer(request):
    identity = request.intevia_identity
    return signing.Signer(salt=f"study-note:{request.user.pk}:{identity.pk}:{identity.access_epoch}:{request.path}")


def _editor(request, context, value, state, *, reason="", field_error="", locked=False):
    heading = "Edit Study Note" if context["editing"] else "Write a Study Note"
    if reason:
        _log.warning("Study Note form refused. %s", reason)
    attrs = {"id": "note-text"}
    if field_error:
        attrs.update({"aria-invalid": "true", "aria-describedby": "note-errors"})
    # No autofocus: the toolbar editor waits for a focused plain field to blur before it replaces it,
    # so autofocus left the page without its toolbar until the field lost focus (C1-929, capture AD).
    field = TextEditorField()
    field.widget.required_message = "Enter your Study Note."
    field.widget.removed_message = "Link removed. The words are still in the note."
    widget = field.widget.render("content", value, attrs=attrs)
    return render(request, "core/study_note_form.html", dict(
        context, heading=heading, crumb=heading, widget=widget, state=state, reason=reason, field_error=field_error, locked=locked,
    ), status=400 if reason else 200)


def _posted(request):
    data = request.POST
    return TextEditorField().widget.value_from_datadict(data, request.FILES, "content")


@personal_response
@csrf_protect
@require_http_methods(["GET", "HEAD", "POST"])
def write(request, key=None, number=None, note=None):
    editing = note is not None
    post = request.method == "POST"
    try:
        if editing:
            row = reads.read_note(request, note_key=note)
            source = row["source"]
            cancel = reverse("study_note", args=[note]) + "#edit-note"
        else:
            source = reads.admitted_source(request, document_key=key, version_number=number)
            cancel = source["address"] + "#write-note"
    except commands.PersonalLibraryRefused as error:
        # Only a form issued to this login may recover its own submitted words.
        if not post or error.code not in ("SOURCE", "UNAVAILABLE") or not request.user.is_authenticated:
            return _failure(request, error, source=not editing)
        try:
            operation, _, fingerprint = _signer(request).unsign_object(request.POST.get("state", ""))
        except signing.BadSignature:
            return _failure(request, error, source=not editing)
        value = _posted(request)
        reason = "REMOVED" if editing else "SOURCE"
        # An exact retry may already have a receipt from before departure.
        if (not editing and request.POST.get("action") == "save" and isinstance(value, str)
                and fingerprint and constant_time_compare(fingerprint, _digest(value))):
            try:
                saved = commands.create_note(request, note_key=UUID(operation), document_key=key,
                                             version_number=number, words=value)
            except commands.PersonalLibraryRefused as refused:
                if refused.code in ("OWNER", "LOGIN"):
                    return _failure(request, refused)
                reason = "UNCERTAIN" if refused.uncertain else refused.code
            else:
                return feedback._success(request, reverse("study_note", args=[saved]), "saved")
        return _editor(request, dict(editing=editing, source=None, cancel=reverse("my_study_notes")),
                       value, "", reason=reason, locked=True)

    context = dict(editing=editing, source=source, cancel=cancel)
    signer = _signer(request)
    if not post:
        request._draft_revision = row["revision"] if editing else 0
        binding = [str(note or uuid4()), row["revision"] if editing else 0, ""]
        return _editor(request, context, row["words"] if editing else "", signer.sign_object(binding))

    value = _posted(request)
    action = request.POST.get("action")
    try:
        operation, revision, fingerprint = signer.unsign_object(request.POST.get("state", ""))
    except signing.BadSignature:
        _log.warning("Study Note form refused. Invalid personal form signature.")
        return render(request, "core/note_missing.html", {"invalid": True}, status=400)
    state = signer.sign_object([operation, revision, ""])
    if isinstance(value, UnusableEditorText):
        return _editor(request, context, value, state, reason="TEXT", field_error=value.message)
    if not isinstance(value, str) or not value.replace("\ufeff", "").strip():
        return _editor(request, context, value or "", state, reason="EMPTY", field_error="Enter your Study Note.")
    try:
        words = commands._words(value, request.user)
        if action in ("edit", "save") and fingerprint and constant_time_compare(fingerprint, _digest(words)):
            if action == "edit":
                return _editor(request, context, words, state)
            if editing:
                saved = commands.edit_note(request, note_key=note, words=words, expected_revision=revision)
            else:
                saved = commands.create_note(request, note_key=UUID(operation), document_key=key,
                                             version_number=number, words=words)
            response = feedback._success(request, reverse("study_note", args=[saved]), "edited" if editing else "saved")
            response._draft_saved = True
            return response
        if action != "preview":
            return _editor(request, context, words, state, reason="INVALID")
        preview = render_text(words, grammar=SIMPLE_MARKDOWN_1, public=False, credential=request.user)
        return render(request, "core/study_note_preview.html", dict(
            context, heading="Preview Study Note", crumb="Edit Study Note" if editing else "Write a Study Note",
            preview=preview, encoded=json.dumps(words, ensure_ascii=False),
            state=signer.sign_object([operation, revision, _digest(words)]),
        ))
    except commands.PersonalLibraryRefused as error:
        if error.code in ("LOGIN", "OWNER"):
            return _failure(request, error)
        reason = "UNCERTAIN" if error.uncertain else error.code
        if reason in ("SOURCE", "UNAVAILABLE"):
            context.update(source=None, cancel=reverse("my_study_notes"))
        message = {"WORDS": "A Study Note can be up to 25,000 words.",
                   "TEXT": "Check your Study Note for invalid text."}.get(reason, "")
        return _editor(request, context, value, state, reason=reason, field_error=message,
                       locked=reason in ("SOURCE", "UNAVAILABLE", "CONFLICT", "STALE"))

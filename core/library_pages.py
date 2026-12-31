"""Display the admitted organisation Library and its published documents."""

import json
import logging
from hashlib import sha256
from urllib.parse import urlencode
from uuid import UUID, uuid4

from django.core import signing
from django.db import Error, transaction
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.crypto import constant_time_compare
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.http import require_http_methods, require_safe

from core import library_picker_form, models, organisation_chips, organisation_pages, reading_list_pages
from core.cache import personal_response
from core.text_editor_field import TextEditor
from core.ui_views import is_prefetch
from src.intevia.services import _record_names
from src.intevia.services import library_document_reads as reads
from src.intevia.services import library_documents as documents
from src.intevia.services.text_display import render_document

log = logging.getLogger(__name__)


@personal_response
@require_safe
def home(request, org):
    context = reads.library_home(credential=request.user, organism_uuid=org, query=request.GET)
    if context is None:
        return reads.unavailable_response(request)
    context["library_org"] = org
    from src.intevia.services import library_public
    try:
        context["public_library_open"] = library_public.enabled()
    except Error:
        context["public_library_open"] = False
    if context["may_add"]:
        context["add_url"] = reverse("library_document_add", args=[org])
    for row in context["paging"]["rows"]:
        row["address"] = reverse("library_document", args=[row["document_key"]])
    if context.get("member") and not context.get("public_root"):
        from core.founding import constitution_words
        try:
            context["constitution"] = constitution_words.library_entry(
                request.user, org, context["organisation"]["full_name"])
            if context["constitution"]:
                from core import service_project_review
                context["constitution_right"] = service_project_review.right_words(org)
        except Exception as exc:
            # The Library stands without the row. Driver errors can contain private parameters.
            log.error("Library could not list the constitution. %s", type(exc).__name__)
    return render(request, "core/organisation_library.html", context)


def _review_address(org, key):
    return reverse("library_document_review", args=[org, key])


def _aside_signature(preview):
    return signing.Signer(salt="library-review-attribution").signature(
        f"{preview.organism_uuid}:{preview.document_key}:{preview.version_id}:{preview.actor_uuid}")


def _fingerprint(preview):
    # The stored digest covers the exact text, source, grammar, credit and version.
    binding = [preview.digest, str(preview.actor_uuid), preview.actor_epoch, preview.authority,
               preview.audience, preview.root_declaration_id, preview.draft.declaration_kind,
               preview.draft.declaration]
    return sha256(json.dumps(binding, separators=(",", ":")).encode("utf-8")).hexdigest()


def _result(request, org, key, *, organisation_names, preview=None, refusal=None):
    return render(request, "core/library_publication_result.html", {
        "library_org": org, "review_url": _review_address(org, key), "preview": preview,
        "organisation_name": organisation_names[0], "organisation_short_label": organisation_names[1],
        "refusal": refusal,
        "heading": "Document published" if preview else "Review and publish",
        "publication_number": reads.publication_number(preview.version_id) if preview else None,
        "stale": refusal is not None and refusal.code == "STALE",
    }, status=409 if refusal else 200)


def _review(request, *, draft, org, root, publisher, organisation, organisation_short_label, document_key, version_id, set_aside):
    try:
        preview = documents.document(action="edit" if document_key else "add", credential=request.user,
                                     organism_uuid=org, root=root, draft=draft,
                                     document_key=document_key, version_id=version_id)
    except documents.DocumentRefused as error:
        if document_key and error.code == "STALE":
            return _result(request, org, document_key, organisation_names=(organisation, organisation_short_label), refusal=error)
        raise
    query = {"version": preview.version_number}
    if set_aside:
        query["aside"] = _aside_signature(preview)
    response = redirect(_review_address(org, preview.document_key) + "?" + urlencode(query))
    response.status_code = 303
    return response


def _saved_review(request, org, document_key, version_id=None):
    with transaction.atomic():
        root = models.LivingOrganism.objects.values_list("platform_root", flat=True).get(organism_id=org)
        act = documents._begin(request.user, org, root)
        if version_id is None:
            version_id = models.LibraryDocument.objects.values_list("resource__current_version_id", flat=True).get(
                document_key=document_key, organisation=act.home)
        resource, doc, version, detail, draft = documents._load(act, document_key, version_id)
        preview = documents._preview(act, doc, version, detail, draft)
        organisation_names = _record_names.full_name_and_short_label(owner_id=act.home.pk, cut=act.received)
        return preview, resource.state, act.actor.display_name, organisation_names, root


@personal_response
@csrf_protect
@require_http_methods(["GET", "HEAD", "POST"])
def review(request, org, document_key):
    organisation_names = None
    signer = signing.Signer(salt="library-confirm-publication")
    try:
        if request.method == "POST":
            fields = request.POST
            if (fields.get("action") != "publish" or set(fields) - {"action", "review_state", "csrfmiddlewaretoken"}
                    or any(len(fields.getlist(key)) != 1 for key in fields)):
                return reads.unavailable_response(request)
            home, key, version_id, fingerprint, operation = signer.unsign_object(fields.get("review_state", ""))
            if (home, key) != (str(org), str(document_key)):
                return reads.unavailable_response(request)
            preview, _, _, organisation_names, root = _saved_review(request, org, document_key, version_id)
            if not constant_time_compare(fingerprint, _fingerprint(preview)):
                raise documents.DocumentRefused("STALE", "The reviewed version or its publishing details changed.")
            documents.document(action="publish", credential=request.user, organism_uuid=org,
                               root=root, preview=preview, accept=True,
                               operation_uuid=UUID(operation))
            return _result(request, org, document_key, preview=preview, organisation_names=organisation_names)

        preview, state, publisher, organisation_names, root = _saved_review(request, org, document_key)
        if state == "published":
            return redirect("library_document_version", document_key=document_key, version_number=reads.publication_number(preview.version_id))
        if state != "draft":
            return reads.unavailable_response(request)
        if request.GET.get("version", str(preview.version_number)) != str(preview.version_number):
            raise documents.DocumentRefused("STALE", "The reviewed version changed.")
        body = render_document({"document_key": preview.document_key, "content": preview.draft.content,
                                "grammar": preview.grammar, "audience": preview.audience},
                               credential=request.user, glossary_available=not root)
        review_state = signer.sign_object([str(org), str(document_key), preview.version_id, _fingerprint(preview), str(uuid4())])
        return render(request, "core/library_document_preview.html", {
            "preview": preview, "body": body, "public_root": root, "publisher": publisher,
            "organisation_name": organisation_names[0], "organisation_short_label": organisation_names[1],
            "library_org": org, "review_state": review_state,
            "set_aside": preview.draft.declaration_kind == "OWN" and
                         constant_time_compare(request.GET.get("aside", ""), _aside_signature(preview)),
        })
    except documents.DocumentRefused as error:
        if organisation_names is None or error.code in ("UNAVAILABLE", "AUTHORITY", "AUTHOR_ONLY"):
            return reads.unavailable_response(request)
        return _result(request, org, document_key, organisation_names=organisation_names, refusal=error)
    except library_picker_form.PICKER_REFUSALS:
        return reads.unavailable_response(request)


@personal_response
@csrf_protect
@require_http_methods(["GET", "HEAD", "POST"])
def edit(request, org, document_key, version_number):
    try:
        preview, state, _, organisation_names, root = _saved_review(request, org, document_key)
    except library_picker_form.PICKER_REFUSALS:
        return reads.unavailable_response(request)
    if state != "draft" or preview.version_number != version_number:
        if request.headers.get("Accept") == "application/json":
            return reads.unavailable_response(request)
        return _result(request, org, document_key, organisation_names=organisation_names, refusal=documents.DocumentRefused("STALE", "The draft changed."))
    options = dict(org=org, document_key=document_key, version_id=preview.version_id, editor_widget=TextEditor(grammar=preview.grammar),
                   cancel_url=reverse("organisation_library", args=[org]))
    template = "core/library_document_add.html"
    if request.method == "POST":
        return library_picker_form.document_form_post(request, **options, editor_template=template, publication_handler=_review)
    draft = preview.draft
    shared = draft.declaration_kind == "SHARED"
    initial = {"title": draft.title, "content": draft.content, "own_work": not shared, "may_share": shared,
               "author_credit": draft.author_credit if shared else "", "source": draft.source if shared else ""}
    return library_picker_form.document_text_form(request, initial, **options, template=template)


@personal_response
@require_http_methods(["GET", "HEAD", "POST"])
def add(request, org):
    cancel = reverse("organisation_library", args=[org])
    template = "core/library_document_add.html"
    if request.method == "POST":
        return library_picker_form.document_form_post(request, org=org, editor_template=template, cancel_url=cancel,
                                                      publication_handler=_review)
    return library_picker_form.document_text_form(request, {}, org=org, template=template, cancel_url=cancel)


@personal_response
@require_safe
def entry(request):
    try:
        if request.user.is_authenticated:
            memberships = organisation_pages._memberships(request)
            if len(memberships) == 1:
                return redirect("organisation_library", org=memberships[0])
            if memberships:
                # A member of several organisations chooses a Library, not an organisation home (capture X).
                chips, unread = organisation_chips.read(request.intevia_identity, memberships, route="organisation_library")
                if len(chips) == 1 and not unread:
                    return redirect("organisation_library", org=chips[0]["organism_uuid"])
                if not chips:
                    return redirect("f0-organisation")
                return render(request, "core/library_chooser.html", {"organisation_chips": chips, "chips_unread": organisation_chips.UNREAD if unread else ""})
        root = models.LivingOrganism.objects.filter(platform_root=True).values_list("organism_id", flat=True).first()
    except Error:
        root = None
    return redirect("organisation_library", org=root) if root else redirect("f0-organisation")


def _finish(request, response):
    response["Content-Length"] = str(len(response.content))
    if request.method == "HEAD":
        response.content = b""
    return response


@personal_response
@require_safe
def document(request, document_key=None, version_number=None):
    row = reads.read_document(credential=request.user, document_key=document_key, version_number=version_number,
                              for_page=True)
    if row is None:
        return _finish(request, render(request, "core/library_unavailable.html",
                                       {"hide_membership_navigation": True}, status=404))

    # Somebody who is signed in keeps the page with their Reading List and Study Notes.
    if not request.user.is_authenticated and row["audience"] == "Public":
        from core.library_public_pages import public_document_response
        return _finish(request, public_document_response(request, row))

    source = (row["source_key"], row["source_number"])
    if row["shared_work"] and all(source):
        credential = request.user if row["audience"] == "Members only" else None
        if source in reads.admitted_document_links([source], credential=credential):
            row["source_address"] = reverse("library_document_version", args=source)
    body = render_document(row, credential=request.user,
                           glossary_available=row["audience"] == "Members only" and row["member"])
    reading = reading_list_pages.document_actions(request, document_key, version_number)
    from src.intevia.services import library_public
    try:
        sharing = library_public.member_sharing(request, row)
        # A member reads the same true answer as the visitor: is this exact version public now?
        everybody = (getattr(request, "intevia_identity", None) is not None
                     and library_public.public_now(document_key, row["version_number"]))
    except Error:
        sharing, everybody = None, None
    response = render(request, "core/library_document.html", {
        "document": row, "body": body, "library_org": row["organisation_uuid"],
        "reading": reading, "sharing": sharing, "everybody": everybody, "sharing_unknown": everybody is None,
    })
    if request.method == "GET" and not is_prefetch(request):
        reading_list_pages.clear_result(request, response)
        if not (reading and reading.get("added")):
            reads.count_completed_view(document_key)
    return _finish(request, response)

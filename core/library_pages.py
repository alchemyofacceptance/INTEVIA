"""Display the admitted organisation Library and its published documents."""

import json
import logging
from hashlib import sha256
from urllib.parse import urlencode
from uuid import UUID, uuid4

from django.contrib import messages
from django.core import signing
from django.db import Error, transaction
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.crypto import constant_time_compare
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.http import require_http_methods, require_safe

from core import library_picker_form, models, organisation_chips, organisation_pages, reading_list_pages
from core.cache import personal_response
from core.paging import page_list
from core.text_editor_field import TextEditor
from core.ui_views import is_prefetch
from src.intevia.services import _record_names, discussion, topic_subjects
from src.intevia.services import library_document_reads as reads
from src.intevia.services import library_documents as documents
from src.intevia.services import information_requests, library_public, library_document_listing
from src.intevia.services.text_display import render_document

log = logging.getLogger(__name__)


@personal_response
@require_safe
def home(request, org):
    context = reads.library_home(credential=request.user, organism_uuid=org, query=request.GET)
    if context is None:
        return reads.unavailable_response(request)
    context["library_org"] = org
    try:
        context["public_library_open"] = library_public.enabled()
    except Error:
        context["public_library_open"] = False
    if context["may_add"]:
        context["add_url"] = reverse("library_document_add", args=[org])
    for row in context["paging"]["rows"]:
        row["address"] = reverse("library_document", args=[row["document_key"]])
    context["marks_failed"] = reading_list_pages.list_marks(request, context["paging"]["rows"])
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
        "public_number": library_public.public_number(preview.document_key) if preview else None,
    }, status=409 if refusal else 200)


def _review(request, *, draft, org, root, publisher, organisation, organisation_short_label, document_key, version_id, set_aside, keeper=""):
    try:
        editing = document_key and request.resolver_match.url_name == "library_document_edit"
        preview = documents.document(action="edit" if editing else "add", credential=request.user,
                                     organism_uuid=org, root=root, draft=draft,
                                     document_key=document_key, version_id=version_id, keeper=keeper)
    except documents.DocumentRefused as error:
        if document_key and error.code in ("STALE", "CONFLICT"):
            return _words_kept(request, org, document_key)
        raise
    query = {"version": preview.version_number}
    if set_aside:
        query["aside"] = _aside_signature(preview)
    response = redirect(_review_address(org, preview.document_key) + "?" + urlencode(query))
    response.status_code = 303
    return response


def _saved_review(request, org, document_key, version_id=None, *, following=False):
    with transaction.atomic():
        root = models.LivingOrganism.objects.values_list("platform_root", flat=True).get(organism_id=org)
        act = documents._begin(request.user, org, root)
        if version_id is None:
            version_id = models.LibraryDocument.objects.values_list("resource__current_version_id", flat=True).get(
                document_key=document_key, organisation=act.home)
        resource, doc, version, detail, draft = documents._load(act, document_key, version_id, following=following)
        preview = documents._preview(act, doc, version, detail, draft)
        organisation_names = _record_names.full_name_and_short_label(owner_id=act.home.pk, cut=act.received)
        # Another writer's draft is not this person's to read, publish or go on with. They write from the version in force.
        state = "theirs" if version.created_by_id != act.actor.pk and resource.state == "draft" else resource.state
        return preview, state, act.actor.display_name, organisation_names, root


def _review_page(request, org, preview, publisher, organisation_names, root, *, review_state, changed=None):
    body = render_document({"document_key": preview.document_key, "content": preview.draft.content,
                            "grammar": preview.grammar, "audience": preview.audience},
                           credential=request.user, glossary_available=not root, title=preview.draft.title)
    problem = None if changed is None else (
        "Say in one short line what changed." if not changed
        else f"Use {models.LibraryDocumentChange.LONGEST} characters or fewer.")
    return render(request, "core/library_document_preview.html", {
        "preview": preview, "following": documents.FOLLOWING_DECLARATION, "body": body, "public_root": root, "publisher": publisher,
        "organisation_name": organisation_names[0], "organisation_short_label": organisation_names[1],
        "library_org": org, "review_state": review_state,
        "asks_what_changed": documents.published_before(preview.document_key),
        "public_number": library_public.public_number(preview.document_key), "next_number": documents.editions(preview.document_key) + 1,
        "what_changed": changed or "", "what_changed_problem": problem, "longest": models.LibraryDocumentChange.LONGEST,
        "set_aside": preview.draft.declaration_kind == "OWN" and
                     constant_time_compare(request.GET.get("aside", ""), _aside_signature(preview)),
    }, status=400 if problem else 200)


@personal_response
@csrf_protect
@require_http_methods(["GET", "HEAD", "POST"])
def review(request, org, document_key):
    organisation_names = None
    signer = signing.Signer(salt="library-confirm-publication")
    try:
        if request.method == "POST":
            fields = request.POST
            again = documents.published_before(document_key)
            allowed = {"action", "review_state", "csrfmiddlewaretoken"} | ({"what_changed"} if again else set())
            if (fields.get("action") != "publish" or set(fields) - allowed
                    or any(len(fields.getlist(key)) != 1 for key in fields)):
                return reads.unavailable_response(request)
            home, key, version_id, fingerprint, operation = signer.unsign_object(fields.get("review_state", ""))
            if (home, key) != (str(org), str(document_key)):
                return reads.unavailable_response(request)
            preview, _, publisher, organisation_names, root = _saved_review(request, org, document_key, version_id)
            if not constant_time_compare(fingerprint, _fingerprint(preview)):
                raise documents.DocumentRefused("STALE", "The reviewed version or its publishing details changed.")
            changed = " ".join(fields.get("what_changed", "").split())
            # A press sent twice finds its version published already, and is asked nothing.
            if (again and not 0 < len(changed) <= models.LibraryDocumentChange.LONGEST
                    and reads.publication_number(preview.version_id) is None):
                return _review_page(request, org, preview, publisher, organisation_names, root,
                                    changed=changed, review_state=fields["review_state"])
            documents.document(action="publish", credential=request.user, organism_uuid=org, what_changed=changed,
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
        review_state = signer.sign_object([str(org), str(document_key), preview.version_id, _fingerprint(preview), str(uuid4())])
        return _review_page(request, org, preview, publisher, organisation_names, root, review_state=review_state)
    except documents.DocumentRefused as error:
        if organisation_names is None or error.code in ("UNAVAILABLE", "AUTHORITY", "AUTHOR_ONLY"):
            return reads.unavailable_response(request)
        return _result(request, org, document_key, organisation_names=organisation_names, refusal=error)
    except library_picker_form.PICKER_REFUSALS:
        return reads.unavailable_response(request)


def _words_kept(request, org, document_key):
    try:
        preview, state, _, _, _ = _saved_review(request, org, document_key, following=True)
    except library_picker_form.PICKER_REFUSALS:
        return reads.unavailable_response(request)
    draft, theirs = state == "draft", state == "theirs"
    in_force = documents.editions(document_key)
    if not draft and (state not in ("published", "theirs") or document_key in documents.GUIDES):
        return reads.unavailable_response(request)
    kept = dict(draft=draft, begun_by=documents.begun_by(document_key) if theirs else None, number=in_force + 1 if draft else in_force, first=not in_force,
                read=_review_address(org, document_key) if draft else reverse("library_document_version", args=[document_key, in_force]),
                action=reverse("library_document_edit", args=[org, document_key, preview.version_number]) if draft
                else reverse("library_document_new_version", args=[org, document_key, in_force]))
    return library_picker_form.words_kept(
        request, org=org, document_key=document_key, version_id=preview.version_id, kept=kept,
        template="core/library_document_add.html", cancel_url=reverse("organisation_library", args=[org]),
        editor_widget=TextEditor(grammar=preview.grammar) if draft else _new_editor())


def _new_editor():
    return TextEditor(grammar=models.LibraryDocumentVersion._meta.get_field("grammar").get_default())


def _form_words(draft):
    shared = draft.declaration_kind == "SHARED"
    return {"title": draft.title, "content": draft.content, "own_work": not shared, "may_share": shared,
            "author_credit": draft.author_credit if shared else "", "source": draft.source if shared else ""}


@personal_response
@csrf_protect
@require_http_methods(["GET", "HEAD", "POST"])
def new_version(request, org, document_key, number):
    try:
        preview, state, _, _, _ = _saved_review(request, org, document_key, following=True)
    except library_picker_form.PICKER_REFUSALS:
        return reads.unavailable_response(request)
    in_force = documents.editions(document_key)
    if not in_force or state not in ("draft", "published", "theirs") or document_key in documents.GUIDES:
        return reads.unavailable_response(request)
    if state == "draft" or number != in_force:
        if request.headers.get("Accept") == "application/json":
            return reads.unavailable_response(request)
        if request.method == "POST":
            return _words_kept(request, org, document_key)
        if state == "draft":  # One next version at a time: the draft of it is already there.
            return redirect("library_document_edit", org=org, document_key=document_key, version_number=preview.version_number)
        return redirect("library_document_new_version", org=org, document_key=document_key, number=in_force)
    request.library_next_version = dict(number=in_force + 1, in_force=in_force, public=library_public.public_number(document_key),
                                        begun_by=documents.begun_by(document_key) if state == "theirs" else None)
    options = dict(org=org, document_key=document_key, version_id=preview.version_id, editor_widget=_new_editor(),
                   cancel_url=reverse("library_document", args=[document_key]))
    template = "core/library_document_add.html"
    if request.method == "POST":
        return library_picker_form.document_form_post(request, **options, editor_template=template, publication_handler=_review)
    # The right to share is confirmed afresh for each version.
    return library_picker_form.document_text_form(request, dict(_form_words(preview.draft), may_share=False), **options, template=template)


@personal_response
@csrf_protect
@require_http_methods(["GET", "HEAD", "POST"])
def edit(request, org, document_key, version_number):
    try:
        preview, state, _, organisation_names, root = _saved_review(request, org, document_key, following=True)
    except library_picker_form.PICKER_REFUSALS:
        return reads.unavailable_response(request)
    if state != "draft" or preview.version_number != version_number:
        if request.headers.get("Accept") == "application/json":
            return reads.unavailable_response(request)
        if request.method == "POST":
            return _words_kept(request, org, document_key)
        return _result(request, org, document_key, organisation_names=organisation_names, refusal=documents.DocumentRefused("STALE", "The draft changed."))
    options = dict(org=org, document_key=document_key, version_id=preview.version_id, editor_widget=TextEditor(grammar=preview.grammar),
                   cancel_url=reverse("organisation_library", args=[org]))
    template = "core/library_document_add.html"
    if request.method == "POST":
        return library_picker_form.document_form_post(request, **options, editor_template=template, publication_handler=_review)
    return library_picker_form.document_text_form(request, _form_words(preview.draft), **options, template=template)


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


def _discussion(request, row, key):
    # Whoever may not open the discussion where the Topics live gets no heading, and no word of it.
    from core import vote_words
    try:
        with transaction.atomic():
            home = topic_subjects.document_home(key)
            if home is None:
                return None
            org, circle = home
            places = [circle]
            if circle is None:
                # Existing Board Topics stay where they were written, with their original audience.
                places.extend(models.Circle.objects.filter(parent_organism__organism_id=org, kind="GOVERNANCE")
                              .values_list("circle_uuid", flat=True))
            talk = None
            for place in places:
                try:
                    part = topic_subjects.topics(credential=request.user, organism_uuid=org, circle_uuid=place,
                                                 kind=topic_subjects.DOCUMENT, key=key)
                except discussion.DiscussionUnavailable:
                    continue
                legacy = place != circle
                if legacy and not part["rows"]:
                    continue
                for topic in part["rows"]:
                    topic["board_record"] = legacy
                    topic["url"] = reverse("discussion_topic", args=[org, place, topic["thread_uuid"]])
                if talk is None:
                    talk = part
                    if legacy:
                        talk["may_start"] = False
                else:
                    talk["rows"].extend(part["rows"])
            if talk is None:
                return None
            talk["rows"].sort(key=lambda t: (t["last_at"], t["created_sequence"]), reverse=True)
            vote_words.retitle(talk["rows"])
    except discussion.DiscussionUnavailable:
        return None
    except Error as exc:
        log.error("The Topics about a document could not be read. %s", type(exc).__name__)
        return dict(failed=True)
    talk["paging"] = page_list(talk["rows"], request.GET, page_key="topics", size_key="topics_size", anchor="discussion", label="Topics")
    if talk["may_start"]:
        talk["start"] = reverse("discussion_start_form", args=[org, circle]) + f"?document={key}&version={row['version_number']}"
    return talk


@personal_response
@csrf_protect
@require_http_methods(["POST"])
def keeper(request, document_key):
    page = redirect("library_document", document_key=document_key)
    row = reads.read_document(credential=request.user, document_key=document_key, for_page=True)
    if row is None or row.get("off_list") or not row["member"]:
        return reads.unavailable_response(request)
    choice = request.POST.get("keeper", "")
    if choice not in (documents.ORGANISATION, documents.AUTHOR):
        messages.warning(request, "Choose who looks after this document. Nothing was changed.")
        return page
    try:
        documents.choose_keeper(credential=request.user, document_key=document_key, keeper=choice)
    except documents.DocumentRefused as error:
        if error.code == "UNAVAILABLE":
            return reads.unavailable_response(request)
        messages.warning(request, error.cause + " Nothing was changed.")
        return page
    messages.success(request, f"{row['organisation_name']} looks after this document now." if choice == documents.ORGANISATION
                     else "Only you look after this document now.")
    return page


@personal_response
@require_safe
def document(request, document_key=None, version_number=None):
    row = reads.read_document(credential=request.user, document_key=document_key, version_number=version_number,
                              for_page=True)
    if row is None:
        return _finish(request, render(request, "core/library_unavailable.html",
                                       {"hide_membership_navigation": True}, status=404))

    if row.get("off_list"):
        return _finish(request, render(request, "core/library_document_off_list.html",
                                      {"member": row["member"], "hide_membership_navigation": not row["member"]}, status=404))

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
                           glossary_available=row["audience"] == "Members only" and row["member"], title=row["title"])
    reading = reading_list_pages.document_actions(request, document_key, version_number)
    try:
        sharing = library_public.member_sharing(request, row)
        # A member reads the same true answer as the visitor: is this exact version public now?
        everybody = (getattr(request, "intevia_identity", None) is not None
                     and library_public.public_now(document_key, row["version_number"]))
    except Error:
        sharing, everybody = None, None
    keeping = documents.keeping(document_key, getattr(getattr(request, "intevia_identity", None), "pk", None)) if row["member"] else None
    if keeping and keeping["keeper"] == documents.ORGANISATION:
        keeping["office_holders"] = documents.office_names(row["organisation_uuid"])
    elif keeping:
        keeping["asking"] = information_requests.asking(document_key, getattr(getattr(request, "intevia_identity", None), "pk", None))
    latest = not row["editions"] or row["version_number"] == row["editions"][0]["number"]
    publisher = (documents.next_version(credential=request.user, organism_uuid=row["organisation_uuid"], root=row.get("public_root", False), document_key=document_key)
                 if latest and row["member"] else None)
    path = reads.path_rows(row["editions"], row["version_number"],
                           lambda number: reverse("library_document_version", args=[document_key, number]))
    if row.get("listing", {}).get("holder"):
        path = sorted(path + row["listing"]["history"], key=lambda step: step["at"], reverse=True)
    response = render(request, "core/library_document.html", {
        "next_version": publisher, "keeping": keeping,
        "talk": _discussion(request, row, document_key) if row["member"] else None,
        "document": row, "body": body, "library_org": row["organisation_uuid"],
        "path": path,
        "reading": reading, "sharing": sharing, "everybody": everybody, "sharing_unknown": everybody is None,
    })
    if request.method == "GET" and not is_prefetch(request):
        reading_list_pages.clear_result(request, response)
        if not (reading and reading.get("added")):
            reads.count_completed_view(document_key)
    return _finish(request, response)


@personal_response
@csrf_protect
@require_http_methods(["GET", "HEAD", "POST"])
def listing(request, document_key):
    row = reads.read_document(credential=request.user, document_key=document_key, for_page=True)
    if not row or not row.get("listing", {}).get("holder"):
        return reads.unavailable_response(request)
    current = row["listing"]
    refusal = None
    if request.method == "POST":
        try:
            action = request.POST.get("action")
            if action not in ("unlist", "restore"):
                raise ValueError()
            library_document_listing.change(credential=request.user, document_key=document_key,
                                            listed=action == "restore", predecessor=int(request.POST.get("predecessor", "")),
                                            reason=request.POST.get("reason", ""))
        except ValueError as error:
            refusal = error.cause if isinstance(error, documents.DocumentRefused) else "Open the document and try again."
        else:
            return redirect("library_document", document_key=document_key)
    return render(request, "core/library_document_listing.html",
                  {"document": row, "listing": current, "refusal": refusal, "reason": request.POST.get("reason", "")},
                  status=409 if refusal else 200)

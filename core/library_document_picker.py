"""Check Library link-picker requests in the current authoring context."""

import json
from contextlib import contextmanager
from uuid import UUID

from django.core import signing
from django.core.exceptions import BadRequest, ObjectDoesNotExist
from django.db import Error, transaction
from django.http import JsonResponse
from django.urls import NoReverseMatch, Resolver404
from django.utils.crypto import constant_time_compare, salted_hmac
from django.views.decorators.csrf import csrf_protect

from core import models
from core.cache import personal_response
from src.intevia.services import library_document_reads as reads
from src.intevia.services import library_documents as docs
from src.intevia.services import text_display as display


MAX_SEARCH_CHARACTERS = 255
_MONTH_ABBREVIATIONS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def _writer(user, org, document_key, version_id):
    root = models.LivingOrganism.objects.values_list("platform_root", flat=True).get(organism_id=org)
    act = docs._begin(user, org, root)
    if document_key is not None or version_id is not None:
        resource, _, version, _, _ = docs._load(act, document_key, version_id, following=True)
        if resource.current_version_id != version.pk or resource.state not in ("draft", "published"):
            raise ValueError
    return act


def _insertion(kind, source, address, words):
    message = {"error": "Use a plain link label of 1 to 160 source characters."}
    if not 1 <= len(words) <= 160 or words != words.strip() or display._LABEL_CONTROL.search(words):
        return JsonResponse(message, status=400)
    pieces = []
    for index, char in enumerate(words):
        if char in "\\*[]()|<" or (index == 0 and char in "#^"):
            pieces.append("\\")
        pieces.append(char)
    encoded = "".join(pieces)
    if len(encoded) > 160:
        return JsonResponse(message, status=400)
    return JsonResponse({"decision": {"kind": kind, "source": source, "address": address},
                         "label": words, "markdown": f"[{encoded}]({address})"})


def _page(form, scope, receipt, intent):
    search = form.get("search", "")
    library = form.get("library", "")
    signer = signing.Signer(salt="library-picker-page")
    if intent == "page":
        state = signer.unsign_object(form.get("paging_state", ""))
        if len(state) == 2:
            previous, search = state
            library = ""
        else:
            previous, search, library = state
        if not constant_time_compare(previous, receipt):
            raise ValueError
    if len(search) > MAX_SEARCH_CHARACTERS:
        return JsonResponse({"error": f"Use {MAX_SEARCH_CHARACTERS} characters or fewer to search by title."}, status=400)
    if library not in ("", "host", "root"):
        raise ValueError
    paging_state = signer.sign_object([receipt, search, library])
    paging = {"size": form.get("size", "10"), "page": form.get("page", "1") if intent == "page" else "1"}
    page = reads.document_link_choices(**scope, search=search, query=paging, library=library, include_libraries=True)
    if page is None:
        raise ValueError
    for row in page["rows"]:
        # Display the UTC day until C1-125 supplies the organisation’s time zone; the recorded instant stays UTC.
        stamp = row["published_at"]
        row["published_date"] = f"{stamp.day} {_MONTH_ABBREVIATIONS[stamp.month - 1]} {stamp.year}"
    return JsonResponse({"context": receipt, "paging_state": paging_state, "search": search, **{
        k: page[k] for k in ("rows", "glossary", "total", "page", "pages", "size", "sizes", "libraries")}})


def _choose(form, scope, receipt):
    intent = form.get("intent")
    if intent in ("page", "insert", "website") and not constant_time_compare(form.get("context", ""), receipt):
        raise ValueError
    if intent in ("search", "page"):
        return _page(form, scope, receipt, intent)
    address = form.get("address", "")
    if not 1 <= len(address) <= 2048:
        raise ValueError
    if intent == "website":
        links = display._Links(public=scope["public"])
        rebuilt, target = links.destination(address)
        rebuilt = rebuilt.replace("(", "%28").replace(")", "%29")
        if target is not None or len(rebuilt) > 2048 or any(c in rebuilt for c in "[]"):
            raise ValueError
        return _insertion("website", address, rebuilt, form.get("label", ""))
    if intent != "insert":
        raise ValueError
    rebuilt, (key, version) = display._internal(address)
    if version is not None or (key is None and not scope["glossary_available"]):
        raise ValueError
    if key is None:
        return _insertion("glossary", address, rebuilt, form.get("label", "Glossary"))
    page = reads.document_link_choices(**scope, selected_key=key)
    if page is None:
        raise ValueError
    for choice in page["rows"]:
        if choice["address"] == rebuilt:
            return _insertion("document", address, rebuilt,
                              form.get("label", choice["title"]))
    raise ValueError


PICKER_REFUSALS = (docs._Inactive, signing.BadSignature, ValueError, ObjectDoesNotExist, Error,
                   NoReverseMatch, Resolver404, BadRequest)


@contextmanager
def picker_scope(request, *, org, document_key, version_id, public_text):
    if type(org) is not UUID or type(public_text) is not bool:
        raise ValueError
    with transaction.atomic():
        act = _writer(request.user, org, document_key, version_id)
        public = act.home.platform_root or public_text
        binding = [str(org), str(document_key), version_id, str(act.actor.identity_id),
                   act.actor.access_epoch, act.source, public]
        receipt = salted_hmac("library-document-picker", json.dumps(binding), algorithm="sha256").hexdigest()
        yield dict(credential=request.user, organism_uuid=org, public=public, glossary_available=not public), receipt, act
        if docs._authority(act.actor, act.home, act.received) != act:
            raise ValueError


@personal_response
@csrf_protect
def document_picker(request, *, org, document_key=None, version_id=None, public_text=False):
    fields = request.POST
    if (request.method != "POST" or len(fields.getlist("intent")) != 1
            or any(key in fields for key in ("action", "publish", "accept", "operation_uuid", "preview"))):
        return reads.unavailable_response(request)
    try:
        with picker_scope(request, org=org, document_key=document_key, version_id=version_id,
                          public_text=public_text) as (scope, receipt, _):
            return _choose(fields, scope, receipt)
    except PICKER_REFUSALS:
        return reads.unavailable_response(request)

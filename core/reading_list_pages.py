"""Personal Reading List forms, document actions and private outcomes."""

import logging
import re
from urllib.parse import urlencode, urlsplit
from uuid import UUID

from django.contrib.auth.decorators import login_required
from django.core.signing import Signer
from django.core.exceptions import BadRequest, SuspiciousOperation
from django.http import HttpResponseRedirect, UnreadablePostError
from django.http.multipartparser import MultiPartParserError
from django.shortcuts import render
from django.urls import reverse
from django.utils.deprecation import MiddlewareMixin
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.http import require_POST, require_http_methods, require_safe

from core.cache import personal_response
from core.models import ReadingListEntry
from src.intevia.services import personal_library as commands
from src.intevia.services import personal_library_reads as reads

_log = logging.getLogger(__name__)
_COOKIE = "reading_result"
_ROUTES = {"my_reading_list", "reading_list_add", "reading_status", "reading_list_remove",
           "reading_list_unavailable"}


_NOTE_ROUTES = {"my_study_notes", "document_study_notes", "study_note", "study_note_write",
                "study_note_edit", "study_note_remove", "notes_source_missing", "note_missing"}


class ReadingListInput(MiddlewareMixin):
    """Force parsing for these routes before CSRF middleware can trigger a parser failure."""

    def process_view(self, request, view_func, view_args, view_kwargs):
        route = request.resolver_match.url_name
        if route not in _ROUTES | _NOTE_ROUTES:
            return None
        try:
            _ = request.GET
            if request.method == "POST":
                if request.content_type not in ("multipart/form-data", "application/x-www-form-urlencoded"):
                    raise BadRequest
                _ = request.body
                if request.FILES or any(len(values) != 1 for _, values in request.POST.lists()):
                    raise BadRequest
        except (BadRequest, SuspiciousOperation, UnreadablePostError, MultiPartParserError, UnicodeError):
            _log.warning("Study Notes refused. The request could not be parsed." if route in _NOTE_ROUTES
                         else "Reading List refused. The request could not be parsed.")
            # No request context processors or personal lookup on a parser failure.
            mode = getattr(getattr(request, "intevia_identity", None), "colour_mode", "device")
            response = render(None, "core/reading_input_error.html",
                              {"mode": mode, "notes": route in _NOTE_ROUTES}, status=400)
            response["Cache-Control"] = "private, no-store"
            return response
        if request.method == "POST" and not request.user.is_authenticated:
            return sign_in(request)
        return None


@personal_response
def sign_in(request):
    _log.warning("Personal Library refused. An active sign-in is required.")
    return render(request, "core/reading_refusal.html", {"ended": True}, status=403)


def _paging(request, page=None):
    if page is not None:
        if page["page"] == 1 and page["size"] == 10:
            return ""
        return "?" + urlencode({"page": page["page"], "size": page["size"]})
    fields = {k: request.GET[k] for k in ("page", "size")
              if re.fullmatch(r"[0-9]{1,10}|all", request.GET.get(k, ""))}
    return "?" + urlencode(fields) if fields else ""


def _result(request):
    return request.get_signed_cookie(_COOKIE, default="", salt=f"reading:{request.user.pk}:{request.path}",
                                     max_age=120)


def clear_result(request, response):
    if _COOKIE in request.COOKIES:
        response.delete_cookie(_COOKIE, path=request.path, samesite="Lax")


def _success(request, address, value):
    # A short, path- and login-bound result. No message text or personal address in the value.
    path = urlsplit(address).path
    response = HttpResponseRedirect(address + "#reading-result")
    response.set_signed_cookie(_COOKIE, value, salt=f"reading:{request.user.pk}:{path}", path=path,
                               httponly=True, secure=request.is_secure(), samesite="Lax", max_age=120)
    return response


def list_marks(request, rows):
    # Put this person's own marks on a page of documents. Say so when they could not be read.
    if not rows or not request.user.is_authenticated:
        return False
    try:
        found = reads.marks(request, document_keys=[row["document_key"] for row in rows])
    except commands.PersonalLibraryRefused:
        return True
    for row in rows:
        row["mark"] = found.get(row["document_key"])
    return False


def document_actions(request, key, number):
    """The caller has already admitted this exact document to the reader."""
    if not request.user.is_authenticated:
        return None
    try:
        found = reads.on_document(request, document_key=key)
    except commands.PersonalLibraryRefused:
        return {"failed": True}
    present = bool(found["status"])
    if present:
        page = f"?page={found['page']}&size={reads.PAGE}" if found["page"] > 1 else ""
        found["status_address"] = f"{reverse('my_reading_list')}{page}#entry-{found['entry_key']}"
    return dict(found, present=present, added=present and _result(request) == "added",
                address="latest" if number is None else "exact")


@personal_response
def unavailable(request, **kwargs):
    _log.warning("Reading List refused. No available personal item at this address.")
    return render(request, "core/reading_refusal.html", {"missing": True}, status=404)


def _failure(request, error):
    if error.code == "LOGIN" and request.method == "POST":
        return sign_in(request)
    if error.code == "LOGIN" or (error.code == "UNAVAILABLE" and request.method != "POST"):
        return unavailable(request)
    return render(request, "core/reading_refusal.html",
                  {"cause": error.code, "uncertain": error.uncertain},
                  status=503 if error.uncertain else 404 if error.code == "UNAVAILABLE" else 400)


@personal_response
@login_required(login_url="login")
@require_safe
def index(request):
    result = _result(request)
    try:
        page = reads.reading_list(request, after_removal=result == "removed")
    except commands.PersonalLibraryRefused as error:
        return _failure(request, error)
    if result and result != "removed":
        for row in page["rows"]:
            if result == _status_result(row["entry_key"], row["status"]):
                row["saved"] = reads.STATUS[row["status"]]
                break
        else:
            result = ""
    response = render(request, "core/reading_list.html", dict(
        paging=page, result=result, choices=reads.STATUS.items(), query=_paging(request, page),
    ))
    if request.method == "GET":
        clear_result(request, response)
    return response


@personal_response
@csrf_protect
@require_POST
def add(request):
    data = request.POST
    number = data.get("publication", "")
    address = data.get("address", "")
    if not re.fullmatch("[1-9][0-9]{0,9}", number) or address not in ("latest", "exact"):
        return unavailable(request)
    try:
        key = UUID(data.get("document", ""))
    except ValueError:
        return unavailable(request)
    try:
        commands.add_to_list(request, document_key=key, version_number=int(number))
    except commands.PersonalLibraryRefused as error:
        return _failure(request, error)
    target = (reverse("library_document_version", args=[key, int(number)]) if address == "exact"
              else reverse("library_document", args=[key]))
    return _success(request, target, "added")


def _status_result(entry, value):
    return Signer(salt="reading-status").signature(f"{entry}:{value}")


@personal_response
@csrf_protect
@require_POST
def status(request, entry):
    value = request.POST.get("status", "")
    try:
        if value not in ReadingListEntry.Status.values:
            reads.reading_entry(request, entry_key=entry)
            _log.warning("Reading List refused. Invalid manual status.")
            page = reads.reading_list(request)
            return render(request, "core/reading_list.html", dict(
                paging=page, invalid=entry, choices=reads.STATUS.items(), query=_paging(request, page),
            ), status=400)
        commands.set_reading_status(request, entry_key=entry, status=value)
    except commands.PersonalLibraryRefused as error:
        return _failure(request, error)
    return _success(request, reverse("my_reading_list") + _paging(request), _status_result(entry, value))


@personal_response
@csrf_protect
@require_http_methods(["GET", "HEAD", "POST"])
def remove(request, entry):
    target = reverse("my_reading_list") + _paging(request)
    try:
        if request.method == "POST":
            if request.POST.get("confirm") != "remove":
                return unavailable(request)
            commands.remove_from_list(request, entry_key=entry)
            return _success(request, target, "removed")
        row = reads.reading_entry(request, entry_key=entry)
    except commands.PersonalLibraryRefused as error:
        return _failure(request, error)
    return render(request, "core/reading_remove.html", dict(
        row=row, target=target, cancel=target + "#remove-" + str(entry),
    ))

"""Private URL configuration for the local, single-threaded Library editor walk."""
import hashlib
import json
from pathlib import Path
from unittest.mock import patch
from uuid import UUID

from django.conf import settings
from django.http import Http404, HttpResponse, HttpResponseBadRequest, JsonResponse
from django.middleware.csrf import get_token
from django.test.utils import override_settings
from django.urls import path
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST

HERE = Path(__file__).resolve().parent
FILES = HERE / "editor_walk_files"
CORE = HERE.parent / "core" / "static" / "core"
CONTRACT = HERE.parent / "tests" / "fixtures" / "text_display" / "editor_contract_p2d6.json"
PREFIX = "__walk__/editor/"


def enabled():
    return getattr(settings, "INTEVIA_EDITOR_WALK", False) is True


def require_walk(request):
    if not enabled():
        raise Http404
    request.get_host()


def read_json(source):
    return json.loads(source.read_text(encoding="utf-8"))


@never_cache
@require_GET
def page(request):
    require_walk(request)
    html = (FILES / "check.html").read_text(encoding="utf-8")
    response = HttpResponse(html.replace("{{csrf}}", get_token(request)))
    response.headers["Content-Security-Policy"] = (
        "default-src 'none'; script-src 'self'; connect-src 'self'; style-src 'self'; "
        "img-src 'none'; object-src 'none'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
    )
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["X-DNS-Prefetch-Control"] = "off"
    return response


@never_cache
@require_GET
def file_response(request, *, content, mime):
    require_walk(request)
    response = HttpResponse(content, content_type=mime)
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


@never_cache
@require_POST
def render_export(request, *, public_targets):
    require_walk(request)
    if request.content_type != "application/json" or len(request.body) > 1024 * 1024:
        return HttpResponseBadRequest()
    try:
        data = json.loads(request.body)
    except (ValueError, UnicodeError):
        return HttpResponseBadRequest()
    if not isinstance(data, dict) or not isinstance(data.get("source"), str):
        return HttpResponseBadRequest()
    grammar = data.get("grammar")
    if grammar is not None and not isinstance(grammar, str):
        return HttpResponseBadRequest()
    from src.intevia.services import text_display

    def public_grants(targets, *, credential):
        if credential is not None:
            raise ValueError("The public walk received a credential.")
        return targets & public_targets

    # Single-request loopback process. The local resolver below matches the
    # display fixture. No call is made to an organisation or membership service.
    with (override_settings(ALLOWED_HOSTS=["intevia.test"]),
          patch.object(text_display, "admitted_document_links", public_grants)):
        html = text_display.render_text(data["source"], grammar=grammar, public=True, glossary_available=True,
                                        site_origins=("https://intevia.test",))
    return JsonResponse({"html": str(html)})


def no_destination(request, **kwargs):
    raise Http404


def walk_patterns():
    if not enabled():
        return []
    pins = read_json(HERE / "text_editor_pins.json")
    vendor = "vendor/prosemirror/" + pins["set_id"] + "/"
    assets = {
        "run.js": FILES / "run.js",
        "cases.js": FILES / "cases.js",
        "walk.css": FILES / "walk.css",
        "engine/text_editor.js": CORE / "text_editor.js",
        "engine/text_editor_dialogs.js": CORE / "text_editor_dialogs.js",
        "engine/f0.css": CORE / "f0.css",
        "line.json": FILES / "SOURCE_PAIRS_P2D4.json",
        "writer.json": FILES / "WRITER_PAIRS_P2D5.json",
        "additional.json": FILES / "ADDITIONAL_PAIRS_P2D6.json",
        "display.json": CONTRACT,
    }
    for name in [*(package + ".js" for package in pins["packages"]), "prosemirror.css"]:
        assets["engine/" + vendor + name] = CORE / vendor / name
    mime = {".json": "application/json", ".js": "text/javascript", ".css": "text/css"}
    contents = {url: source.read_bytes() for url, source in assets.items()}
    identity = {"set_id": pins["set_id"], "sha256": {
        source.name: hashlib.sha256(contents[url]).hexdigest() for url, source in assets.items()
    }}
    public_targets = frozenset((UUID(key), None) for key in json.loads(contents["display.json"])["publicDocumentKeys"])
    return [
        path(PREFIX, page), path(PREFIX + "render/", render_export, {"public_targets": public_targets}),
        path(PREFIX + "identity.json", file_response,
             {"content": json.dumps(identity).encode("utf-8"), "mime": "application/json"}),
        *(path(PREFIX + url, file_response, {"content": contents[url], "mime": mime[source.suffix]})
          for url, source in assets.items()),
        path("glossary/", no_destination, name="glossary"),
        path("documents/<str:document_key>/", no_destination, name="library_document"),
        path("documents/<str:document_key>/v/<int:version_number>/", no_destination, name="library_document_version"),
    ]


urlpatterns = walk_patterns()

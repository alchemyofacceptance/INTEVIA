"""Intercept control and polling before Django session middleware, only on Fly."""
from importlib import import_module
import os
import re
from django.template.loader import render_to_string
from django.utils.crypto import salted_hmac
from types import SimpleNamespace

from django.conf import settings
from django.contrib.auth import BACKEND_SESSION_KEY, HASH_SESSION_KEY, SESSION_KEY, load_backend
from django.http import HttpResponse, JsonResponse
from django.utils.crypto import constant_time_compare
from django.utils.cache import patch_cache_control, patch_vary_headers

from .fly_notice import CONTROL, NOTICE


def authenticated(request):
    # The default database store filters expired sessions on load. Never call
    # auth.get_user here: its key fallback can cycle or flush a session.
    from core.session import IdentityAccessMiddleware

    cookie = request.COOKIES.get(settings.SESSION_COOKIE_NAME)
    if not cookie:
        return None
    if settings.SESSION_ENGINE != "django.contrib.sessions.backends.db":
        raise RuntimeError("Review read-only session storage.")
    session = import_module(settings.SESSION_ENGINE).SessionStore(session_key=cookie)
    backend = session.get(BACKEND_SESSION_KEY)
    if backend not in settings.AUTHENTICATION_BACKENDS or not session.get(SESSION_KEY):
        return None
    user = load_backend(backend).get_user(session[SESSION_KEY])
    if not user or not constant_time_compare(session.get(HASH_SESSION_KEY, ""), user.get_session_auth_hash()):
        return None
    binding = SimpleNamespace(user=user, session=session)
    identity = IdentityAccessMiddleware._valid_identity(binding)
    if identity is None:
        return None
    binding.intevia_identity = identity
    return binding


def private(response):
    patch_cache_control(response, private=True, no_store=True)
    patch_vary_headers(response, ("Cookie",))
    return response


def maintenance():
    return private(HttpResponse(status=503, headers={"Retry-After": "60"}))


class Warning:
    def __init__(self, get_response):
        self.next = get_response

    def __call__(self, request):
        path = request.path_info
        if path not in (CONTROL, "/_update-status", "/_draft-scope"):
            response = self.next(request)
            if getattr(request, "intevia_identity", None) and response.get("Content-Type", "").startswith("text/html"):
                # The parser-error shell intentionally renders with no request.
                # Also cover standalone authenticated HTML (e.g. admin).
                if (not response.streaming and not response.has_header("Content-Encoding")
                        and request.method != "HEAD" and b'id="intevia-maintenance"' not in response.content
                        and re.search(rb"<body\b[^>]*>", response.content, re.I)):
                    data = presentation(request)
                    if data:
                        markup = render_to_string("core/components/release_warning.html", data).encode(response.charset)
                        response.content = re.sub(rb"<body\b[^>]*>", lambda m: m[0] + markup,
                                                  response.content, count=1, flags=re.I)
                        for header in ("ETag", "Content-Length", "Last-Modified"):
                            response.headers.pop(header, None)
                from .fly_drafts import attach_baseline
                attach_baseline(request, response)
                return private(response)
            return response
        if os.getenv("INTEVIA_MODE") != "live":
            return maintenance()
        try:
            host = request.get_host()
            if not request.is_secure() or request.META.get("QUERY_STRING"):
                return private(HttpResponse(status=400))
            if path == CONTROL:
                if (request.method != "POST" or request.content_type != "application/json" or
                        not 0 < int(request.META.get("CONTENT_LENGTH") or 0) <= 1024):
                    return private(HttpResponse(status=400))
                data = NOTICE.control(request.body, request.headers.get("X-Notice-Proof", ""),
                                      os.environ["INTEVIA_FLY_STAGE"], host, os.environ["WARNING_VERIFY_KEY"])
                return private(JsonResponse(data))
            if request.method != "GET" or request.headers.get("Sec-Fetch-Site", "same-origin") != "same-origin":
                return private(HttpResponse(status=403))
            member = authenticated(request)
            if member is None:
                return private(HttpResponse(status=401))
            if path == "/_update-status":
                return private(JsonResponse(NOTICE.display()))
            from .fly_drafts import permission
            return private(JsonResponse(permission(request, member)))
        except Exception:
            # No echo, exception logging of payloads, cookie clearing or fallback to Django.
            return private(HttpResponse(status=403)) if path == CONTROL else private(HttpResponse(status=502))


def presentation(request):
    if (not getattr(request, "intevia_identity", None) or not request.user.is_authenticated
            or os.getenv("INTEVIA_MODE") != "live" or getattr(request, "_scope_probe", False)
            or request.path_info in ("/login/", "/admin/login/")):
        return {}
    import time

    try:
        status = NOTICE.display()
    except Exception:
        status = {}
    target = status.get("target")
    text = time.strftime("%H:%M", time.gmtime(target)) if target and status["now"] >= target - 900 else ""
    from .fly_drafts import scope
    member = member_key(request.intevia_identity)
    scope_error = False
    try:
        request._draft_locator = scope(request, member)
    except Exception:
        # Recovery metadata is optional. The product still owns this response.
        request._draft_locator = ""
        scope_error = True
    return {"fly_scope_error": scope_error, "fly_member": member, "warning_time": text,
            "fly_scope": request._draft_locator, "fly_post": request.method == "POST",
            "warning_target": status.get("target", ""), "warning_until": status.get("expiry", ""),
            "warning_now": str(status["now"]) if status else ""}


def member_key(identity):
    return salted_hmac("fly.tab.member", str(identity.identity_id), algorithm="sha256").hexdigest()

"""Fly trial only. Validate before importing the shared settings or opening a connection."""

from copy import deepcopy
import os
import re
from pathlib import Path

from django.core.exceptions import ImproperlyConfigured


def _check(key, valid, remedy):
    if not valid:
        raise ImproperlyConfigured(
            f"Fly Alpha did not start. Check {key}. No connection was opened. "
            f"{remedy} The Vision Chamber can help."
        )


def _need(key):
    value = os.environ.get(key, "")
    _check(key, value.strip(), "Supply this app's own value.")
    return value


def _dns(name):
    return (len(name) <= 253 and "." in name and not name.replace(".", "").isdigit()
            and all(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", x)
                    for x in name.split(".")))


# Base settings otherwise echo the rejected engine. Reject overrides before that import.
_check("INTEVIA_DATABASE_ENGINE", _need("INTEVIA_DATABASE_ENGINE") == "postgresql",
       "Select postgresql.")
for _key in ("PGHOSTADDR", "PGSERVICE", "PGSERVICEFILE", "PGOPTIONS", "PGHOST",
             "PGSSLMODE", "PGSSLROOTCERT", "INTEVIA_POSTGRES_TEST_DB", "DATABASE_URL"):
    _check(_key, _key not in os.environ, "Remove the connection override.")
for _key in ("DJANGO_SECRET_KEY", "INTEVIA_APPLICATION_LINK_SIGNING_KEY"):
    _check(_key, len(_need(_key)) >= 50, "Supply an independent, random secret of at least 50 characters.")
_check("INTEVIA_APPLICATION_LINK_SIGNING_KEY",
       _need("DJANGO_SECRET_KEY") != _need("INTEVIA_APPLICATION_LINK_SIGNING_KEY"),
       "Use different signing secrets.")
for _key in ("INTEVIA_POSTGRES_USER", "INTEVIA_POSTGRES_PASSWORD"):
    _need(_key)
_db = _need("INTEVIA_POSTGRES_DB")
_stage = _need("INTEVIA_FLY_STAGE")
_check("INTEVIA_FLY_STAGE", _stage in ("test", "production"), "Select test or production.")
_test = _stage == "test"
_release = _need("FLY_APP_NAME") == "intevia-alpha-release-" + _stage
_check("FLY_APP_NAME", _release or _need("FLY_APP_NAME") == "intevia-alpha-" + _stage,
       "Match the app to its stage.")
_user = _need("INTEVIA_POSTGRES_USER")
_check("INTEVIA_POSTGRES_USER", re.fullmatch(r"migrate_[0-9]+", _user) if _release
       else _user == "intevia_web", "Use the login for this process.")
_check("INTEVIA_POSTGRES_DB", _db == "intevia", "Select intevia.")
_host = "intevia-test-db.internal" if _test else "direct.3x9jv028vzp06qp7.flympg.net"
_check("INTEVIA_POSTGRES_HOST", _need("INTEVIA_POSTGRES_HOST") == _host
       and _need("INTEVIA_POSTGRES_PORT") == "5432", "Use the exact private direct endpoint.")
_mode = "disable" if _test else "verify-full"
_check("INTEVIA_POSTGRES_SSLMODE", _need("INTEVIA_POSTGRES_SSLMODE") == _mode,
       "Check the transport policy for this stage.")
_ca = "/etc/ssl/certs/ca-certificates.crt"
if not _test:
    _check("INTEVIA_POSTGRES_SSLROOTCERT", _need("INTEVIA_POSTGRES_SSLROOTCERT") == _ca
           and Path(_ca).is_file() and os.access(_ca, os.R_OK), "Use the system CA bundle.")

from .settings import *  # noqa: E402,F403

# T1 exact HTTPS origins, including this app's direct health hostname.
DEBUG = False
ALLOWED_HOSTS = [x.strip() for x in _need("ALLOWED_HOSTS").split(",")]
CSRF_TRUSTED_ORIGINS = [x.strip() for x in _need("CSRF_TRUSTED_ORIGINS").split(",")]
_check("ALLOWED_HOSTS", all(map(_dns, ALLOWED_HOSTS)) and
       _need("FLY_APP_NAME") + ".fly.dev" in ALLOWED_HOSTS, "List only exact hostnames for this app.")
_check("CSRF_TRUSTED_ORIGINS", set(CSRF_TRUSTED_ORIGINS) == {"https://" + h for h in ALLOWED_HOSTS},
       "Give one HTTPS origin per host without a trailing slash.")
LIBRARY_SITE_ORIGINS = tuple(CSRF_TRUSTED_ORIGINS)
INTEVIA_EMAIL_BASE_URL = CSRF_TRUSTED_ORIGINS[0]

# Fly Proxy always supplies the original edge port. Only 80 (redirect) and 443 are exposed.
SECURE_PROXY_SSL_HEADER = ("HTTP_FLY_FORWARDED_PORT", "443")
SECURE_SSL_REDIRECT = True
SECURE_HSTS_SECONDS = 3600  # short trial, no parent policy or preload
SESSION_COOKIE_SECURE = CSRF_COOKIE_SECURE = True
# Explicit direct libpq settings for every web, worker and management connection.
_options = {"sslmode": _mode, "connect_timeout": 5, "gssencmode": "disable"}
if not _test:
    _options["sslrootcert"] = _ca
DATABASES["default"].update(NAME=_db, USER=_user, PASSWORD=_need("INTEVIA_POSTGRES_PASSWORD"),
                            HOST=_host, PORT="5432", OPTIONS=_options)
# T1 serves the same collected assets from both deployments after SecurityMiddleware.
STATIC_ROOT = BASE_DIR / "static-collected"
MIDDLEWARE = [MIDDLEWARE[0], "intevia.fly_warning.Warning", "intevia.fly_health.Readiness",
              "whitenoise.middleware.WhiteNoiseMiddleware", *MIDDLEWARE[1:]]
# DA4, no external transport or operator outbox page until a separate release.
EMAIL_BACKEND = "email_foundation.backend.CaptureBackend"
INTEVIA_EMAIL_ALLOW_EXTERNAL = False
INTEVIA_EMAIL_OUTBOX_PAGE = False
# Same host-specific rehearsal marker as local Alpha. Absent means off.
INTEVIA_TIMED_EVENTS_WAKE = os.environ.get("INTEVIA_ALPHA_TIMED_EVENTS_WAKE") == "rehearsed"

MIDDLEWARE.insert(MIDDLEWARE.index("django.middleware.csrf.CsrfViewMiddleware") + 1,
                  "intevia.fly_drafts.Submission")
TEMPLATES = deepcopy(TEMPLATES)
TEMPLATES[0]["OPTIONS"]["context_processors"].append("intevia.fly_warning.presentation")

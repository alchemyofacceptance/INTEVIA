"""Fly trial only. Validate before importing the shared settings or opening a connection."""

from copy import deepcopy
import os
import re
from pathlib import Path

from django.core.exceptions import ImproperlyConfigured

from core.accounts.second_step.vault import check_keys as _check_second_step_keys
from . import fly_database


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
for _key in fly_database.OVERRIDES:
    _check(_key, _key not in os.environ, "Remove the connection override.")
for _key in ("DJANGO_SECRET_KEY", "INTEVIA_APPLICATION_LINK_SIGNING_KEY"):
    _check(_key, len(_need(_key)) >= 50, "Supply an independent, random secret of at least 50 characters.")
_check("INTEVIA_APPLICATION_LINK_SIGNING_KEY",
       _need("DJANGO_SECRET_KEY") != _need("INTEVIA_APPLICATION_LINK_SIGNING_KEY"),
       "Use different signing secrets.")
_check_second_step_keys()
for _key in ("INTEVIA_POSTGRES_USER", "INTEVIA_POSTGRES_PASSWORD"):
    _need(_key)
_db = _need("INTEVIA_POSTGRES_DB")
_stage = _need("INTEVIA_FLY_STAGE")
_check("INTEVIA_FLY_STAGE", _stage in ("test", "production"), "Select test or production.")
_release = _need("FLY_APP_NAME") == "intevia-alpha-release-" + _stage
_check("FLY_APP_NAME", _release or _need("FLY_APP_NAME") == "intevia-alpha-" + _stage,
       "Match the app to its stage.")
_user = _need("INTEVIA_POSTGRES_USER")
_check("INTEVIA_POSTGRES_USER", re.fullmatch(r"migrate_[0-9]+", _user) if _release
       else _user == "intevia_web", "Use the login for this process.")
_check("INTEVIA_POSTGRES_DB", _db == "intevia", "Select intevia.")
try:
    _target = fly_database.checked(os.environ)
except ValueError as _error:
    raise ImproperlyConfigured(f"Fly Alpha did not start. {_error} No connection was opened.") from None
_host = _target.host
_mode = _target.connection["INTEVIA_POSTGRES_SSLMODE"]
_ca = fly_database.CA
if _target.cluster:
    _check("INTEVIA_POSTGRES_SSLROOTCERT", Path(_ca).is_file() and os.access(_ca, os.R_OK),
           "Use the system CA bundle.")

from .settings import *  # noqa: E402,F403

# T1 exact HTTPS origins, including this app's direct health hostname.
DEBUG = False
# A live site does not start with a release number the footer could not show as ruled (IL2), or a source link that is not https.
_check("INTEVIA_RELEASE", valid_release(INTEVIA_RELEASE), "Name the release v1.x.y, as in v1.0.0, in core/WHAT_CHANGED.md.")  # noqa: F405
_check("INTEVIA_SOURCE_URL", valid_source_address(INTEVIA_SOURCE_URL), "Give the source code's https address.")  # noqa: F405
_check("INTEVIA_PRIVACY_NOTICE_URL", not INTEVIA_PRIVACY_NOTICE_URL or valid_source_address(INTEVIA_PRIVACY_NOTICE_URL), "Leave it empty, or give the privacy notice's https address.")  # noqa: F405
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
# Explicit direct libpq settings for every web and management connection.
_options = {"sslmode": _mode, "connect_timeout": 5, "gssencmode": "disable"}
if _target.cluster:
    _options["sslrootcert"] = _ca
DATABASES["default"].update(NAME=_db, USER=_user, PASSWORD=_need("INTEVIA_POSTGRES_PASSWORD"),
                            HOST=_host, PORT="5432", OPTIONS=_options)
# T1 serves the same collected assets from both deployments after SecurityMiddleware.
STATIC_ROOT = BASE_DIR / "static-collected"
# Readiness is first: nothing that reads the database answers from a restored copy.
MIDDLEWARE = [MIDDLEWARE[0], "intevia.fly_health.Readiness", "intevia.fly_warning.Warning",
              "whitenoise.middleware.WhiteNoiseMiddleware", "core.clearing.AfterThePage", *MIDDLEWARE[1:]]
# Same host-specific rehearsal marker as local Alpha. Absent means off.
INTEVIA_TIMED_EVENTS_WAKE = os.environ.get("INTEVIA_ALPHA_TIMED_EVENTS_WAKE") == "rehearsed"
# Reading a constitution from its file is shut unless INTEVIA_CONSTITUTION_IMPORT names this very stage (captures ZT and AQP).
# The test site opens with "test". A value copied from it opens nothing on Production, which waits for Carmian's own yes.
INTEVIA_CONSTITUTION_IMPORT_OPEN = os.environ.get("INTEVIA_CONSTITUTION_IMPORT", "off") == _stage
# Board meetings are shut unless INTEVIA_BOARD_MEETINGS names this very stage. A value copied from the test site opens nothing on Production.
INTEVIA_BOARD_MEETINGS = os.environ.get("INTEVIA_BOARD_MEETINGS", "off") == _stage

MIDDLEWARE.insert(MIDDLEWARE.index("django.middleware.csrf.CsrfViewMiddleware") + 1,
                  "intevia.fly_drafts.Submission")
TEMPLATES = deepcopy(TEMPLATES)
TEMPLATES[0]["OPTIONS"]["context_processors"].append("intevia.fly_warning.presentation")

# Email is Django's own SMTP backend, pointed at AWS in London and filled from this stage's secrets.
# Nothing here stops the site: with a value missing or wrong, a send fails and is one line in the log.
# INTEVIA_ACCOUNT_MAIL names the stage to switch sending on; anything else sends nothing.
_mail_on = os.environ.get("INTEVIA_ACCOUNT_MAIL", "off") == _stage and not _release
_mail = "INTEVIA_SES_" + _stage.upper() + "_"
EMAIL_BACKEND = ("django.core.mail.backends.smtp.EmailBackend" if _mail_on
                 else "django.core.mail.backends.dummy.EmailBackend")
EMAIL_HOST = "email-smtp.eu-west-2.amazonaws.com"
EMAIL_PORT = 587
EMAIL_USE_TLS = True
EMAIL_HOST_USER = os.environ.get(_mail + "USERNAME", "")
EMAIL_HOST_PASSWORD = os.environ.get(_mail + "PASSWORD", "")
EMAIL_TIMEOUT = 5
DEFAULT_FROM_EMAIL = os.environ.get(_mail + "FROM", "") or DEFAULT_FROM_EMAIL
# The email when work waits has a switch of its own. It names the stage, as the one for account mail does, and is off without it.
INTEVIA_WAITING_EMAIL = _mail_on and os.environ.get("INTEVIA_WAITING_EMAIL", "off") == _stage

from .account_settings import switches as _account_switches

INTEVIA_ACCOUNT_FLY = True
INTEVIA_TEST_SITE = _stage == "test"
INTEVIA_ACCOUNT_PAGES_ENABLED, INTEVIA_ACCOUNT_JOIN_ENABLED = _account_switches(sending=_mail_on)

"""A second home: INTEVIA's settings on any provider that runs a container and a PostgreSQL 17.

No image starts with this file today. "python -m intevia.home_process" does: it starts the site with these settings
and reads each visitor's own address from the home's proxy.
Where the database is, is said in one more setting that nobody types. From release 3 on, INTEVIA opens a database only where
it was made: a restored copy stays shut here, and no command opens it.
It makes the checks intevia/fly_settings.py makes, without that file's ties to one provider: an application's
name, a provider's own host name, a region and the form of the database's address.
Validate before importing the shared settings or opening a connection."""
import os
import re
from hashlib import sha256
from pathlib import Path

from django.core.exceptions import ImproperlyConfigured

from core.accounts.second_step.vault import check_keys as _check_second_step_keys
from .fly_database import OVERRIDES as _OVERRIDES

_LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"


def _check(key, valid, remedy):
    if not valid:
        raise ImproperlyConfigured(f"INTEVIA did not start. Check {key}. No connection was opened. {remedy}")


def _need(key):
    value = os.environ.get(key, "")
    _check(key, value.strip(), "Supply this home's own value.")
    return value


def _dns(name):
    return (len(name) <= 253 and not name.replace(".", "").isdigit()
            and re.fullmatch(rf"{_LABEL}(?:\.{_LABEL})+", name))


_check("INTEVIA_DATABASE_ENGINE", _need("INTEVIA_DATABASE_ENGINE") == "postgresql", "Select postgresql.")
for _key in _OVERRIDES:
    _check(_key, _key not in os.environ, "Remove the connection override.")
for _key in ("DJANGO_SECRET_KEY", "INTEVIA_APPLICATION_LINK_SIGNING_KEY"):
    _check(_key, len(_need(_key)) >= 50, "Supply an independent, random secret of at least 50 characters.")
_check("INTEVIA_APPLICATION_LINK_SIGNING_KEY",
       os.environ["DJANGO_SECRET_KEY"] != os.environ["INTEVIA_APPLICATION_LINK_SIGNING_KEY"],
       "Use different signing secrets.")
# Check mode is reserved for the first home's release process. It reports ready
# while returning the maintenance response on every member page.
_check("INTEVIA_MODE", os.environ.get("INTEVIA_MODE") != "check", "Leave this setting out at the second home.")
try:
    _check_second_step_keys()
except ImproperlyConfigured as error:
    raise ImproperlyConfigured("INTEVIA did not start. " + str(error).partition(". ")[2]) from None
_check("INTEVIA_POSTGRES_USER", _need("INTEVIA_POSTGRES_USER") == "intevia_web",
       "The website signs in as intevia_web, which owns nothing.")
_check("INTEVIA_POSTGRES_DB", _need("INTEVIA_POSTGRES_DB") == "intevia", "Select intevia.")
_need("INTEVIA_POSTGRES_PASSWORD")
_host = _need("INTEVIA_POSTGRES_HOST")
_check("INTEVIA_POSTGRES_HOST", _dns(_host), "Give the database's own host name: no address, pool or URL.")
# This place, in the words in which readiness asks where a database is (from release 3 on). It is never the first home's, so a copy
# stays shut here. A name the first home's cluster cannot have: it holds a dot.
_place = "production:" + (_host if len(_host) <= 49 else sha256(_host.encode()).hexdigest()[:40] + ".home")
_check("INTEVIA_DATABASE_TARGET", os.environ.get("INTEVIA_DATABASE_TARGET", _place) == _place, "Leave it out: it is made from the host name.")
os.environ["INTEVIA_DATABASE_TARGET"] = _place
_port = os.environ.get("INTEVIA_POSTGRES_PORT", "5432")
_check("INTEVIA_POSTGRES_PORT", re.fullmatch("[1-9][0-9]{0,4}", _port) and int(_port) <= 65535,
       "Give a port from 1 to 65535.")
# The database's certificate is always checked in full. There is no setting that turns this off.
_ca = _need("INTEVIA_POSTGRES_SSLROOTCERT")
_check("INTEVIA_POSTGRES_SSLROOTCERT", Path(_ca).is_file() and os.access(_ca, os.R_OK),
       "Name a certificate file that can be read.")

from .settings import *  # noqa: E402,F403

DEBUG = False
# As in the first home: a release number the footer can show as ruled (IL2), and a source link that is https.
_check("INTEVIA_RELEASE", re.fullmatch(r"v1\.0(\.[1-9][0-9]*)?", INTEVIA_RELEASE), "Name the release v1.0 or v1.0.n in intevia/settings.py.")  # noqa: F405
_check("INTEVIA_SOURCE_URL", valid_source_address(INTEVIA_SOURCE_URL), "Give the source code's https address.")  # noqa: F405
_check("INTEVIA_PRIVACY_NOTICE_URL", not INTEVIA_PRIVACY_NOTICE_URL or valid_source_address(INTEVIA_PRIVACY_NOTICE_URL), "Leave it empty, or give the privacy notice's https address.")  # noqa: F405
ALLOWED_HOSTS = [x.strip() for x in _need("ALLOWED_HOSTS").split(",")]
_check("ALLOWED_HOSTS", all(map(_dns, ALLOWED_HOSTS)), "List only exact host names.")
CSRF_TRUSTED_ORIGINS = ["https://" + host for host in ALLOWED_HOSTS]
LIBRARY_SITE_ORIGINS = tuple(CSRF_TRUSTED_ORIGINS)
INTEVIA_EMAIL_BASE_URL = CSRF_TRUSTED_ORIGINS[0]
# The home's own proxy must set this header itself and remove one a visitor sends. Waitress takes it away unless
# it is told of the proxy, as intevia/home_process.py tells it: without that, every page answers with a redirect.
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
SECURE_SSL_REDIRECT = True
SECURE_HSTS_SECONDS = 3600
SESSION_COOKIE_SECURE = CSRF_COOKIE_SECURE = True
DATABASES["default"].update(
    NAME="intevia", USER="intevia_web", PASSWORD=os.environ["INTEVIA_POSTGRES_PASSWORD"], HOST=_host, PORT=_port,
    OPTIONS={"sslmode": "verify-full", "sslrootcert": _ca, "connect_timeout": 5, "gssencmode": "disable"})
STATIC_ROOT = BASE_DIR / "static-collected"
MIDDLEWARE = [MIDDLEWARE[0], "intevia.fly_health.Readiness", "whitenoise.middleware.WhiteNoiseMiddleware", "core.clearing.AfterThePage", *MIDDLEWARE[1:]]
# Mail is Django's own SMTP backend, pointed where INTEVIA_MAIL_HOST says. With a value missing or wrong a
# send fails and is one line in the log; nothing here stops the site.
_mail_on = os.environ.get("INTEVIA_ACCOUNT_MAIL", "off") == "on"
EMAIL_BACKEND = "django.core.mail.backends." + ("smtp" if _mail_on else "dummy") + ".EmailBackend"
EMAIL_HOST = os.environ.get("INTEVIA_MAIL_HOST", "")
EMAIL_PORT, EMAIL_USE_TLS, EMAIL_TIMEOUT = 587, True, 5
EMAIL_HOST_USER = os.environ.get("INTEVIA_MAIL_USERNAME", "")
EMAIL_HOST_PASSWORD = os.environ.get("INTEVIA_MAIL_PASSWORD", "")
DEFAULT_FROM_EMAIL = os.environ.get("INTEVIA_MAIL_FROM", "") or DEFAULT_FROM_EMAIL
from .account_settings import switches as _account_switches  # noqa: E402

INTEVIA_ACCOUNT_PAGES_ENABLED, INTEVIA_ACCOUNT_JOIN_ENABLED = _account_switches(sending=_mail_on)

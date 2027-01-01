"""Settings used only by the Django test command."""

import os
import secrets


os.environ.setdefault("DJANGO_SECRET_KEY", secrets.token_urlsafe(50))

from .settings import *  # noqa: E402,F403


S015_TEST_ROUTE = "LIVING_ORGANISM_TEST_LIFECYCLE"
S015_DATABASE_PREFIX = "test_intevia_living_organism_"
INTEVIA_FIXTURE_SUBSTITUTES_PERMITTED = True
INTEVIA_TEST_CONTEXT = True
# The tests of the import need it open. Those of the lock shut it themselves.
INTEVIA_CONSTITUTION_IMPORT_OPEN = True
INTEVIA_BOARD_MEETINGS = False  # A test that needs it opens it by name.
# The Board's first business (direction 751) holds a Board's other motions. Tests of other things build a Board with an imported
# constitution and vote at once, so it is off here; tests/test_first_business.py switches it on. No site can set it apart.
INTEVIA_FIRST_BUSINESS = False
# Older tests of the vote engine use organisations without a Board. The tests of the lock set it themselves.
INTEVIA_VOTING_NEEDS_A_BOARD = False
APPLICATION_LINK_SIGNING_KEY = "test-only-application-links"

requested_s015_route = os.environ.get("INTEVIA_S015_TEST_ROUTE")
configured_database = DATABASES["default"]
test_database = configured_database.get("TEST", {}).get("NAME", "")
if (
	requested_s015_route != S015_TEST_ROUTE
	or configured_database["ENGINE"] != "django.db.backends.postgresql"
	or not test_database.startswith(S015_DATABASE_PREFIX)
	or test_database == S015_DATABASE_PREFIX
):
	from django.core.exceptions import ImproperlyConfigured

	raise ImproperlyConfigured(
		"S015 test lifecycle backend requires the exact attempt route and "
		"an attempt-owned disposable PostgreSQL test database"
	)
configured_database["ENGINE"] = "intevia.test_postgresql_backend"
configured_database["S015_TEST_ROUTE"] = requested_s015_route
# The INTEVIA Clock's moving part lives only in databases built under these settings.
INSTALLED_APPS = [*INSTALLED_APPS, "intevia_test_clock"]  # noqa: F405

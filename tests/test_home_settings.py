"""A second home's settings and its start: no provider's names, what must be refused, and each visitor's own address."""
import os
import runpy
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from django.core.exceptions import ImproperlyConfigured
from django.test import RequestFactory, SimpleTestCase, override_settings

from core.accounts.common import _source
from intevia import fly_health, home_process
from intevia.fly_process import schema_evidence
from tests import test_fly_database_binding as binding

ROOT = Path(__file__).resolve().parents[1]


def load(env):
    # Load the carried module from disk without changing the test runner's own Django connection.
    with patch.dict(os.environ, env, clear=True), patch.dict(sys.modules):
        sys.modules["intevia.settings"] = binding.separate_settings()
        return runpy.run_module("intevia.home_settings")


class ASecondHome(SimpleTestCase):
    def test_it_starts_with_plain_settings_and_refuses_a_weak_or_open_one(self):
        """With only what any provider can give (host names, a database's address, its certificate and the
        site's own secrets) the settings load: the database's certificate is checked in full and the site
        signs in as the login that owns nothing. Each weakened value stops the start before a connection."""
        with tempfile.NamedTemporaryFile() as certificate:
            good = dict(INTEVIA_DATABASE_ENGINE="postgresql", INTEVIA_POSTGRES_DB="intevia",
                        INTEVIA_POSTGRES_USER="intevia_web", INTEVIA_POSTGRES_PASSWORD="synthetic",
                        INTEVIA_POSTGRES_HOST="db.second-home.example", INTEVIA_POSTGRES_SSLROOTCERT=certificate.name,
                        DJANGO_SECRET_KEY="x"*52, INTEVIA_APPLICATION_LINK_SIGNING_KEY="y"*52,
                        INTEVIA_SECOND_STEP_KEY="1:" + "ab"*32, ALLOWED_HOSTS="openintevia.app,www.openintevia.app")
            self.assertFalse([key for key in good if key.startswith("FLY")], "A second home is given no Fly setting.")
            loaded = load(good)
            for port in ("1", "5432", "65535"):
                self.assertEqual(load(dict(good, INTEVIA_POSTGRES_PORT=port))["DATABASES"]["default"]["PORT"], port)
            with self.assertRaisesRegex(ImproperlyConfigured, "INTEVIA_SECOND_STEP_KEY_PREVIOUS") as refused:
                load(dict(good, INTEVIA_SECOND_STEP_KEY_PREVIOUS="invalid"))
            self.assertNotIn("Fly Alpha", str(refused.exception))
            database = loaded["DATABASES"]["default"]
            self.assertEqual((database["HOST"], database["PORT"], database["NAME"], database["USER"]),
                             ("db.second-home.example", "5432", "intevia", "intevia_web"))
            self.assertEqual((database["OPTIONS"]["sslmode"], database["OPTIONS"]["sslrootcert"]),
                             ("verify-full", certificate.name))
            self.assertEqual(loaded["ALLOWED_HOSTS"], ["openintevia.app", "www.openintevia.app"])
            self.assertEqual(loaded["CSRF_TRUSTED_ORIGINS"], ["https://openintevia.app", "https://www.openintevia.app"])
            self.assertEqual(loaded["SECURE_PROXY_SSL_HEADER"], ("HTTP_X_FORWARDED_PROTO", "https"))
            self.assertTrue(loaded["SECURE_SSL_REDIRECT"] and loaded["SESSION_COOKIE_SECURE"] and not loaded["DEBUG"])
            self.assertTrue(loaded["EMAIL_BACKEND"].endswith("dummy.EmailBackend"), "Mail is off until it is switched on.")
            self.assertIn("intevia.fly_health.Readiness", loaded["MIDDLEWARE"], "The site answers /_ready as the first home does.")
            opened = binding.separate_settings()
            opened.INTEVIA_RELEASE = "v1.0.0"
            with patch.object(binding, "separate_settings", return_value=opened):
                self.assertEqual(load(good)["INTEVIA_RELEASE"], "v1.0.0")
            wrong = binding.separate_settings()
            wrong.INTEVIA_RELEASE = "v2"
            with patch.object(binding, "separate_settings", return_value=wrong), \
                    self.assertRaisesRegex(ImproperlyConfigured, "INTEVIA_RELEASE"):
                load(good)
            for key, value in (("DJANGO_SECRET_KEY", "short"), ("INTEVIA_APPLICATION_LINK_SIGNING_KEY", "x"*52),
                               ("INTEVIA_SECOND_STEP_KEY", None), ("INTEVIA_POSTGRES_USER", "postgres"),
                               ("INTEVIA_POSTGRES_DB", "other"), ("INTEVIA_POSTGRES_HOST", "10.0.0.7"),
                               ("INTEVIA_POSTGRES_HOST", "postgres://db.second-home.example/intevia"),
                               ("INTEVIA_POSTGRES_SSLROOTCERT", None),
                               ("INTEVIA_POSTGRES_SSLROOTCERT", certificate.name + ".missing"),
                               ("DATABASE_URL", "postgres://elsewhere"), ("PGSSLMODE", "disable"),
                               ("ALLOWED_HOSTS", "*"), ("ALLOWED_HOSTS", None), ("INTEVIA_DATABASE_ENGINE", "sqlite"),
                               ("INTEVIA_SOURCE_URL", "http://example.org/source"),
                               ("INTEVIA_SOURCE_URL", "https://"), ("INTEVIA_SOURCE_URL", "https://example.org:65536"),
                               ("INTEVIA_MODE", "check"), ("INTEVIA_POSTGRES_PORT", "65536"),
                               ("INTEVIA_POSTGRES_PORT", "0"),
                               ("INTEVIA_DATABASE_TARGET", "production:somewhere-else")):
                with self.subTest(key=key, value=value):
                    env = dict(good)
                    env.pop(key, None) if value is None else env.update({key: value})
                    with self.assertRaisesRegex(ImproperlyConfigured, key) as stop:
                        load(env)
                    self.assertNotIn("synthetic", str(stop.exception))
        source = "".join((ROOT / "intevia" / name).read_text(encoding="utf-8") for name in ("home_settings.py", "home_process.py"))
        named = [word for word in ("FLY_", "fly.dev", "flympg", "amazonaws", "lhr") if word in source]
        self.assertEqual(named, [], "The settings for a second home name no provider.")


class BeforeTheFirstPage(SimpleTestCase):
    def test_a_recorded_tip_does_not_excuse_a_missing_dependency(self):
        """A plan with no pending work can still have a gap in the recorded history."""
        from django.db.migrations.exceptions import InconsistentMigrationHistory
        from unittest.mock import Mock

        executor, db = Mock(), object()
        leaves = [("core", "tip")]
        executor.loader.graph.leaf_nodes.return_value = leaves
        executor.migration_plan.return_value = []
        executor.loader.check_consistent_history.side_effect = InconsistentMigrationHistory("fixture")
        with self.assertRaisesRegex(SystemExit, "history is inconsistent"):
            home_process.checked_leaves(executor, db)
        executor.loader.check_consistent_history.assert_called_once_with(db)
        executor.loader.check_consistent_history.side_effect = None
        executor.loader.disk_migrations = {leaves[0]: object()}
        executor.loader.applied_migrations = {leaves[0]: object(), ("core", "other"): object()}
        executor.loader.replacements = {}
        with self.assertRaisesRegex(SystemExit, "outside this image"):
            home_process.checked_leaves(executor, db)
        executor.loader.replacements = {leaves[0]: SimpleNamespace(replaces=[("core", "other")])}
        self.assertEqual(home_process.checked_leaves(executor, db), leaves)
        executor.migration_plan.return_value = ["pending"]
        with self.assertRaisesRegex(SystemExit, "behind this image"):
            home_process.checked_leaves(executor, db)

    def test_it_starts_only_where_the_first_homes_readiness_says_ready(self):
        """The second home asks the first home's own readiness before it serves: the login's rights, the tables, the migrations, and the gate for a restored copy, which stands in the same place. A refusal stops the start in plain words."""
        asked = []

        def readiness(status):
            def answer(request):
                asked.append((request.path, request.get_host(), os.environ["T1_SCHEMA"]))
                return SimpleNamespace(status_code=status)
            return lambda get_response: answer
        leaves = [("core", "0289_x"), ("auth", "0012_y")]
        with patch.dict(os.environ), override_settings(ALLOWED_HOSTS=["openintevia.app"]):
            with patch.object(fly_health, "Readiness", readiness(200)):
                home_process.ready(leaves)
            with patch.object(fly_health, "Readiness", readiness(503)), self.assertRaisesRegex(SystemExit, "did not pass its checks"):
                home_process.ready(leaves)
        self.assertEqual(asked, [("/_ready", "openintevia.app", schema_evidence(leaves))] * 2)

    def test_a_second_home_is_never_taken_for_the_first(self):
        """The place the restored copy's gate reads is made from the database's host name, so it is always given and never the first home's."""
        with tempfile.NamedTemporaryFile() as certificate:
            for host in ("db.second-home.example", "a" * 60 + ".example"):
                with patch.dict(os.environ), self.subTest(host=host):
                    seen = {}
                    env = dict(INTEVIA_DATABASE_ENGINE="postgresql", INTEVIA_POSTGRES_DB="intevia", INTEVIA_POSTGRES_USER="intevia_web",
                               INTEVIA_POSTGRES_PASSWORD="synthetic", INTEVIA_POSTGRES_HOST=host, INTEVIA_POSTGRES_SSLROOTCERT=certificate.name,
                               DJANGO_SECRET_KEY="x"*52, INTEVIA_APPLICATION_LINK_SIGNING_KEY="y"*52,
                               INTEVIA_SECOND_STEP_KEY="1:" + "ab"*32, ALLOWED_HOSTS="openintevia.app")
                    with patch.dict(os.environ, env, clear=True), patch.dict(sys.modules):
                        sys.modules["intevia.settings"] = binding.separate_settings()
                        runpy.run_module("intevia.home_settings")
                        seen = os.environ["INTEVIA_DATABASE_TARGET"]
                    self.assertTrue(seen.startswith("production:") and "." in seen and len(seen) <= 60, seen)


class EachVisitorsOwnAddress(SimpleTestCase):
    def ask(self, proxies="1", path="/", host=None, outer="10.0.0.0/8, 2001:db8:9::/48", **headers):
        # One request as waitress hands it on: its own reading of the proxy's headers, then ours, then the site.
        # Imported here, not above: GitHub's price check loads every test module with main's own packages.
        from waitress.adjustments import Adjustments
        from waitress.proxy_headers import proxy_headers_middleware
        seen = []

        def site(environ, start_response):
            request = RequestFactory().get("/")
            request.META.update(REMOTE_ADDR=environ["REMOTE_ADDR"])
            seen.append((_source(request), environ.get("HTTP_X_FORWARDED_PROTO")) + ((environ["HTTP_HOST"],) if host else ()))
            start_response("200 OK", [])
            return [b"the page"]
        with patch.dict(os.environ, INTEVIA_PROXIES=proxies, INTEVIA_OUTER_PROXIES="" if proxies == "1" else outer):
            asked = Adjustments(**home_process.serving())
            chain = proxy_headers_middleware(
                home_process.named(site, host), trusted_proxy=asked.trusted_proxy, trusted_proxy_count=asked.trusted_proxy_count,
                trusted_proxy_headers=asked.trusted_proxy_headers, clear_untrusted=asked.clear_untrusted_proxy_headers)
        environ = {"REMOTE_ADDR": "10.0.0.2", "REMOTE_HOST": "10.0.0.2", "wsgi.url_scheme": "http", "SERVER_PORT": "8080", "PATH_INFO": path,
                   "HTTP_HOST": "10.0.0.3:8080" if host else "openintevia.app"} | {"HTTP_" + name: value for name, value in headers.items()}
        answer = []
        body = b"".join(chain(environ, lambda status, sent: answer.append(status)))
        return answer[0], body, seen

    def test_two_visitors_behind_the_homes_proxy_are_two_addresses(self):
        """The sign-in limits see each visitor's own address, not the proxy's. What a visitor writes in the header is not counted, where the request came through every proxy."""
        for proxies, sent, address in (("1", "198.51.100.7", "198.51.100.7"), ("1", "198.51.100.8", "198.51.100.8"),
                                       ("1", "203.0.113.9, 198.51.100.7", "198.51.100.7"),
                                       ("2", "203.0.113.9, 198.51.100.7, 10.0.0.9", "198.51.100.7"),
                                       ("1", "2001:db8:1:2:3:4:5:6", "2001:db8:1:2::/64")):
            with self.subTest(proxies=proxies, sent=sent):
                status, _, seen = self.ask(proxies, X_FORWARDED_FOR=sent, X_FORWARDED_PROTO="https")
                self.assertEqual((status, seen), ("200 OK", [(address, "https")]))

    def test_a_proxy_that_does_not_name_the_visitor_shows_no_page(self):
        """Where the proxy names nobody, or fewer than it should, the site answers 503 in plain words and is not asked. A request that did not come through the proxy goes on to the site."""
        for proxies, headers in (("1", {}), ("1", {"X_FORWARDED_FOR": " "}), ("2", {"X_FORWARDED_FOR": "198.51.100.7"})):
            with self.subTest(proxies=proxies, headers=headers), self.assertLogs("intevia.home", "ERROR"):
                status, body, seen = self.ask(proxies, X_FORWARDED_PROTO="https", **headers)
                self.assertEqual((status, seen), ("503 Service Unavailable", []))
                self.assertIn(b"does not say who is asking", body)
        self.assertEqual(self.ask()[2], [("10.0.0.2", None)])

    def test_a_visitor_who_went_past_the_outer_proxy_is_shown_nothing(self):
        """With two or three proxies, whoever came to the home's own proxy last must be the outer service. A stranger who goes straight there may write any address before his own, and is refused all the same."""
        for proxies, sent, let_in in (("2", "198.51.100.1, 203.0.113.9", False), ("2", "10.0.0.9, 203.0.113.9", False), ("2", "198.51.100.7, 10.0.0.9", True),
                                      ("2", "198.51.100.7, 10.0.0.9:4711", True), ("2", "198.51.100.7, [2001:db8:9::1]:443", True),
                                      ("2", "198.51.100.7, ::ffff:10.0.0.9", True), ("2", "198.51.100.7, unknown", False),
                                      ("3", "198.51.100.7, 10.0.0.8, 10.0.0.9", True), ("3", "198.51.100.7, 203.0.113.9, 10.0.0.9", False)):
            with self.subTest(proxies=proxies, sent=sent):
                if let_in:
                    status, _, seen = self.ask(proxies, X_FORWARDED_FOR=sent, X_FORWARDED_PROTO="https")
                    self.assertEqual((status, seen), ("200 OK", [("198.51.100.7", "https")]))
                else:
                    with self.assertLogs("intevia.home", "WARNING"):
                        status, body, seen = self.ask(proxies, X_FORWARDED_FOR=sent, X_FORWARDED_PROTO="https")
                    self.assertEqual((status, seen), ("403 Forbidden", []))
                    self.assertIn(b"This is not the way in to INTEVIA.", body)

    def test_a_door_that_cannot_be_watched_stops_the_start(self):
        """With two or three proxies the outer service's addresses must be given, and must not be nearly everybody's. With one they have no use, and one of the two settings is wrong."""
        for proxies, given in (("2", ""), ("3", " , "), ("2", "0.0.0.0/0"), ("2", "::/0"), ("2", "10.0.0.9/8"), ("2", "cloud"), ("1", "10.0.0.0/8")):
            with self.subTest(proxies=proxies, given=given), patch.dict(os.environ, INTEVIA_PROXIES=proxies, INTEVIA_OUTER_PROXIES=given), \
                    self.assertRaisesRegex(SystemExit, "Check INTEVIA_OUTER_PROXIES"):
                home_process.outer()

    def test_a_plain_health_check_is_answered(self):
        """A provider's own check may send no header and only an address as the host. /_ready alone is answered for it, however many proxies there are. No other page is."""
        for proxies in ("1", "2"):
            with self.subTest(proxies=proxies):
                self.assertEqual(self.ask(proxies, path="/_ready", host="openintevia.app")[2], [("10.0.0.2", "https", "openintevia.app")])
                self.assertEqual(self.ask(proxies, path="/_ready/x", host="openintevia.app")[2], [("10.0.0.2", None, "10.0.0.3:8080")])

    def test_a_wrong_number_of_proxies_stops_the_start(self):
        """The number of proxies is 1, 2 or 3. Anything else stops the start and names the setting."""
        for wrong in ("0", "4", "", "two"):
            with self.subTest(wrong=wrong), patch.dict(os.environ, INTEVIA_PROXIES=wrong), \
                    self.assertRaisesRegex(SystemExit, "Check INTEVIA_PROXIES"):
                home_process.serving()

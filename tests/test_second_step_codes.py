"""Authenticator interoperability and the Fly startup boundary. Synthetic values only."""
import os
import runpy
import sys
from unittest.mock import patch
from uuid import uuid4

from django.test import SimpleTestCase

from core.accounts.second_step import codes, vault
from intevia import fly_database
from tests.test_fly_database_binding import web


class AuthenticatorTests(SimpleTestCase):
    def test_published_values(self):
        """Match all six SHA-1 rows of RFC 6238 Appendix B and their six-digit suffixes."""
        secret = b"12345678901234567890"
        for seconds, expected in (
            (59, "94287082"), (1111111109, "07081804"), (1111111111, "14050471"),
            (1234567890, "89005924"), (2000000000, "69279037"), (20000000000, "65353130"),
        ):
            counter = seconds // 30
            self.assertEqual(f"{codes._value(secret, counter) % 100000000:08d}", expected)
            self.assertEqual(codes.code(secret, counter), expected[-6:])

    def test_bound_secret(self):
        """Bind each sealed value to its Identity and version through a key change."""
        person, secret = uuid4(), codes.new_secret()
        first = "1:" + "ab"*32
        with patch.dict(os.environ, {vault.CURRENT: first}, clear=True):
            sealed = vault.seal(person, secret)
            self.assertNotEqual(vault.seal(person, secret), sealed)
            with self.assertRaises(vault.CannotOpen):
                vault.open_secret(uuid4(), sealed)
            os.environ.update({vault.CURRENT: "2:" + "cd"*32, vault.PREVIOUS: first})
            self.assertEqual(vault.open_secret(person, sealed), secret)
            self.assertEqual(vault.seal(person, secret).version, 2)
            with self.assertRaises(vault.CannotOpen):
                vault.open_secret(person, vault.Sealed(2, sealed.payload))
            del os.environ[vault.PREVIOUS]
            with self.assertRaises(vault.CannotOpen):
                vault.open_secret(person, sealed)

    def test_fly_key(self):
        """Fly stops before launch on absent, malformed, shared or ambiguous key material."""
        initial = dict(web(fly_database.target("test")), INTEVIA_MODE="live")
        for name, value in ((vault.CURRENT, None), (vault.CURRENT, "bad-test-input"),
                            (vault.CURRENT, "1:" + "a"*64), (vault.PREVIOUS, "1:" + "cd"*32),
                            (vault.PREVIOUS, "2:" + "ab"*32)):
            env = dict(initial, DJANGO_SECRET_KEY="a"*64)
            if value is None:
                del env[name]
            else:
                env[name] = value
            with patch.dict(os.environ, env, clear=True), patch.object(sys, "argv", ["website", "start"]), \
                    patch("subprocess.Popen") as child, self.assertRaisesRegex(SystemExit, name) as error:
                runpy.run_module("intevia.fly_process", run_name="__main__")
            child.assert_not_called()
            if value:
                self.assertNotIn(value, str(error.exception))

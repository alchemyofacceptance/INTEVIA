"""Turn two-factor authentication on for a test person, and answer for their app."""
import os
from unittest.mock import patch

from core.accounts.second_step import codes, service, vault
from core.session import SESSION_SECOND_STEP_KEY
from email_foundation.models import AddressRecord
from src.intevia.services.clock import database_now


def test_key(case):
    """A fixed test key for the vault. It mimics a credential and is not one."""
    keys = patch.dict(os.environ, {vault.CURRENT: "1:" + "ab" * 32})
    keys.start()
    case.addCleanup(keys.stop)
    os.environ.pop(vault.PREVIOUS, None)


def code(secret, delta=0):
    return codes.code(secret, int(database_now().timestamp()) // 30 + delta)


def turn_on(case, person, password):
    """Return the app's secret, the ten recovery codes and the tag a passed session carries."""
    test_key(case)
    if not AddressRecord.objects.filter(identity=person).exists():
        AddressRecord.objects.create(identity=person, verified_address=f"holder-{person.pk}@example.invalid",
                                     verified_at=database_now())
    setup = service.begin(person, password)
    case.assertTrue(setup, setup.reason)
    shown = service.confirm(person, setup.handle, code(setup.secret))
    case.assertTrue(shown, shown.reason)
    done = service.finish(person, setup.handle, saved=True)
    case.assertTrue(done, done.reason)
    return setup.secret, shown.recovery_codes, done.session_tag


def pass_session(client, tag):
    """Mark this client's session as one that passed, as the code page does."""
    session = client.session
    session[SESSION_SECOND_STEP_KEY] = str(tag)
    session.save()

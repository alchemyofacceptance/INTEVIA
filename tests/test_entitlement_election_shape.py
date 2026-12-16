"""Witness the stored entitlement election boundary before any gateway effect."""

from importlib import import_module
from types import SimpleNamespace
from unittest.mock import patch

from django.db import IntegrityError, connection, transaction
from django.test import TransactionTestCase

from core.models import LOApplicationSettingsVersion
from core.organism_contract import OrganismAction
from src.intevia.services import organism_application_service as gateway
from tests import s015_0021_support as support
from tests import test_law_acts as fixtures


class ElectionShapeTests(TransactionTestCase):
    def test_complete_or_absent(self):
        """U7-ELECT-01. Detect historical partial elections and refuse new partial or invalid ones at the named database check."""
        migration = import_module("core.migrations.0158_se_entitlement_election_shape")
        editor = SimpleNamespace(connection=connection)
        samples = """
            (SELECT CASE WHEN n >= 1 THEN 'FREE' END AS entitlement_choice,
                    CASE WHEN n >= 2 THEN 'BIRTHING' END AS entitlement_election_route,
                    CASE WHEN n >= 3 THEN 1 END AS entitlement_policy_version,
                    CASE WHEN n >= 4 THEN repeat('a', 64) END AS entitlement_policy_text_sha256,
                    CASE WHEN n >= 5 THEN 'fixture' END AS entitlement_authority_source,
                    CASE WHEN n >= 6 THEN '1' END AS entitlement_authority_version
             FROM generate_series(0, 6) AS shapes(n)) AS sample_versions
        """
        query = migration.PARTIAL_COUNT.replace("public.core_loapplicationsettingsversion", samples)
        with transaction.atomic(), patch.object(migration, "PARTIAL_COUNT", query):
            with self.assertRaisesRegex(RuntimeError, r"Partial entitlement elections in 5 settings version",
                                        msg="Count exactly the five partial shapes before replacing the check."):
                migration.check_elections(None, editor)

        lo, owner = fixtures.ordinary_birth(offering_choice="FREE")
        versions = LOApplicationSettingsVersion.objects
        at = support.database_now()
        current = gateway._effective_gateway_version(
            connection.alias, lo, OrganismAction.EFFECT_APPLICATION_SETTINGS, at
        )
        self.assertIsNotNone(current, "The ordinary settings control needs its effective predecessor.")
        common = dict(living_organism=lo, actor=owner, enterer=owner, occurred_at=at,
                      effective_at=at, received_at=at, directory_listed=False)
        settings = dict(supersedes=current, applications_open=True, automatic_acceptance=False,
                        processing_responsibility="LO")
        election = dict(entitlement_choice="FREE", entitlement_election_route="BIRTHING",
                        entitlement_policy_version=1, entitlement_policy_text_sha256="a" * 64,
                        entitlement_authority_source="fixture", entitlement_authority_version="1")
        absent = dict.fromkeys(election)
        with transaction.atomic():
            for label, values in (("absent", absent), ("complete", election)):
                with self.subTest(control=label):
                    saved = versions.create(**common, **values, **(settings if label == "absent" else {}))
                    self.assertEqual(versions.values(*election).get(pk=saved.pk), values,
                                     "Both permitted election shapes must survive a database read.")
            partials = [("choice alone", absent | {"entitlement_choice": "FREE"})]
            partials.extend((field, election | {field: None}) for field in election)
            partials.append(("complete with an invalid choice", election | {"entitlement_choice": "PAID"}))
            for label, values in partials:
                with self.subTest(partial=label):
                    with self.assertRaises(IntegrityError, msg="A partial or invalid election must fail on insert.") as refused:
                        with transaction.atomic():
                            versions.create(**common, **values)
                    diag = refused.exception.__cause__.diag
                    self.assertEqual((diag.sqlstate, diag.constraint_name),
                                     ("23514", "se_entitlement_election_shape_ck"),
                                     "Only the named election check can establish this refusal.")
            migration.check_elections(None, editor)

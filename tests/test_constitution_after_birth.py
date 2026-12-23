"""A sole founder records the governing document using the existing post-Birth offices."""
import json
from uuid import uuid4

from django.db import connection
from django.test import TransactionTestCase
from django.urls import reverse

from core import models
from src.intevia.services import law_acts, library_laws, library_policy
from tests import test_law_acts as laws
from tests.test_board_floor import makeup
from tests.test_uc1_office_page import signed_in


class ConstitutionAfterBirthTests(TransactionTestCase):
    def test_founder_records_article_once(self):
        """Immediately after Birth the sole member can publish and adopt an Article once, with the register's own attribution."""
        self.record(board=False)

    def test_interrupted_board_constitution(self):
        """After a break before adoption, the same publication resumes once and supplies the Board minimum of three."""
        self.record(board=True)

    def record(self, *, board):
        # Do not let the usual Board fixture adopt any law before Birth.
        lo, founder = laws.ordinary_birth(
            offering_choice="FREE", board_seats=3 if board else 0, board_minimum=None,
        )
        scope = dict(credential=founder.credential, organism_uuid=lo.organism_id)
        snapshot = models.LOBirthingSnapshot.objects.get(living_organism=lo)
        if board:
            # The caller can stop immediately after Birth and resume with the same inputs.
            connection.close()
        birth = models.LivingOrganismEvent.objects.get(living_organism=lo, action="BIRTHING")
        self.assertEqual(list(models.OrganismMembership.objects.filter(
            living_organism=lo, state="ACTIVE").values_list("identity_id", flat=True)), [founder.pk])
        self.assertEqual(models.Circle.objects.filter(parent_organism=lo, kind="GOVERNANCE").exists(), board)
        title, date = "Alder Beck Constitution", "2026-12-01"
        content = (json.dumps({"title": title, "date": date, "board_makeup": {"minimum": 3}})
                   if board else f"# {title}\n\nDated {date}.")
        reference = "constitution-" + uuid4().hex
        draft_id, publication_id, binding = uuid4(), uuid4(), uuid4()
        command = laws.command(founder, law_acts.LawProposal(
            organism=lo.organism_id, resource=reference, proposal=binding,
            law_class="ARTICLE", operation="ADOPT", intent="ADOPT", version=1,
        ))

        def publish():
            version = library_policy.draft_policy(
                **scope, route="COORDINATOR_ROUTE", request_uuid=draft_id,
                resource_reference=reference, content=content,
                authors=[founder.identity_id], declare_own_authorship=True,
            )
            result = library_policy.publish_policy(
                **scope, route="COORDINATOR_ROUTE", version_id=version.pk, request_uuid=publication_id,
            )
            return version.pk, result["publication"]

        def local_laws():
            return [row for row in library_laws.our_laws(**scope)["laws"] if not row["inherited"]]

        self.assertEqual(local_laws(), [])
        if board:
            # Stop after a committed publication. A fresh connection must see Birth but no adopted law.
            first = publish()
            connection.close()
            self.assertTrue(models.LivingOrganismEvent.objects.filter(pk=birth.pk, action="BIRTHING").exists())
            self.assertEqual(local_laws(), [])
            self.assertEqual(makeup(lo)["problem"], "CIRCLE_G4_MAKEUP_MISSING")
            self.assertEqual(publish(), first)
        else:
            first = publish()
        service = law_acts.OrganismLawService()
        receipt = service.adopt_law(command)
        self.assertEqual(receipt.status, "ADOPT", receipt.message)
        self.assertEqual(receipt.route, "SOLE_MEMBER_COORDINATOR")
        self.assertEqual(publish(), first)
        self.assertEqual(service.adopt_law(command), receipt)
        self.assertEqual(laws.query_one(
            "SELECT count(*) FROM public.core_lawact WHERE proposal=%s AND kind='ADOPT'", [binding]), 1)
        self.assertEqual(models.LOBirthingSnapshot.objects.get(living_organism=lo).body, snapshot.body)
        row, = local_laws()
        self.assertEqual((row["binding"], row["version"], row["version_number"], row["class_name"],
                          row["decision_route"], row["content"]),
                         (binding, first[0], 1, "ARTICLE", receipt.route, content))
        self.assertGreaterEqual(row["adoption_recorded_at"], birth.recorded_at)
        self.assertEqual(laws.query_one(
            "SELECT count(*) FROM public.core_libpublicationfact WHERE organism_id=%s AND version_id=%s "
            "AND actor_id=%s AND kind='PUBLICATION' AND authority_source->>'route'='COORDINATOR_ROUTE'",
            [lo.pk, first[0], founder.pk]), 1)
        if board:
            rule = makeup(lo)
            self.assertEqual((rule["minimum"], rule["problem"]), (3, None))
            source, = rule["minimum_sources"]
            self.assertEqual((source["binding"], source["version"], source["class"]),
                             (str(binding), first[0], "ARTICLE"))
        page = signed_in(founder).get(reverse("organisation_law_version", args=[lo.organism_id, binding, 1]))
        self.assertContains(page, title)
        self.assertContains(page, date)
        self.assertContains(page, "Sole-member Organisation Coordinator decision")
        name = models.LOFoundingContentVersion.objects.get(living_organism=lo, version=1).name
        self.assertEqual(page.context["adoption"]["body"], name)
        self.assertNotContains(page, "Entered by")

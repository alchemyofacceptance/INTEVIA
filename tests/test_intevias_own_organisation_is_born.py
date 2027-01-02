"""Direction 164: INTEVIA's own organisation is founded by its command, born by the ordinary Birthing pages, and then opens its ten Circles."""

from unittest.mock import patch

from django.db import connection
from django.test import TransactionTestCase, override_settings
from django.urls import reverse

from core import models, voting_rules
from core.founding import birth, conceive, progress
from core.management.commands import open_intevia_circles as opening
from src.intevia.services import inherited_laws
from tests import root_genesis_support as support
from tests import s015_0021_support as fixtures
from tests import second_step_support
from tests import test_founding_birth as births
from tests import test_root_organism as roots
from tests import test_uc1_office_page as offices


@override_settings(ALLOWED_HOSTS=["testserver"])
class InteviasOwnOrganisationIsBornTests(TransactionTestCase):
    successful = roots.RootOrganismTests.successful

    def test_found_then_birth_by_the_pages_then_open_and_he_is_coordinator_of_support_and_of_technology(self):
        """TAR-1: WN3, C1-1819. On a real site INTEVIA's own organisation was founded and could never be born, so its Circles could not open. Its founder now finds it on Home, walks Germinate and Birth as every founder does, and opens the ten."""
        command = support.command()
        lo = self.successful(command)
        founder = models.RootGenesis.objects.get(organism_uuid=lo.organism_id).founder
        org = [lo.organism_id]
        back, germinate, born = (reverse(name, args=org) for name in (
            "founding-continue", "founding-germinate", "founding-birth"))
        # Home offers it to its founder, though no page conceived it.
        self.assertEqual([(row["url"], row["waits"]) for row in progress.unfinished(founder)],
                         [(back, "It is founded. Choose Continue to go on to step 2 of 3, Germinate.")])
        # Its two charters are its own law, and no constitution.
        inherited_laws.enter_charters(founder.credential, lo)
        self.assertEqual(voting_rules.constitution(lo), voting_rules.NO_CONSTITUTION)
        self.assertEqual(progress.read(lo)["next"], progress.FINISH_CONCEIVE)
        _, _, tag = second_step_support.turn_on(self, founder, command.founder.password)
        client = offices.signed_in(founder)
        second_step_support.pass_session(client, tag)
        # Step 1 is finished with one press, then Germinate: no Board, and no votes, for one Coordinator.
        # Nothing has failed when he first comes here, and the page says so. After a press that failed, it warns.
        first, stopped = client.get(back), "We couldn&#x27;t finish that step."
        self.assertContains(first, "INTEVIA is founded. Choose Continue to go on to step 2.")
        self.assertNotContains(first, stopped)
        with patch.object(conceive, "germinating", side_effect=RuntimeError("stopped")):
            client.post(back, {"command": first.context["command"]})
        self.assertContains(client.get(back), stopped)
        step = client.get(back).context["command"]
        self.assertRedirects(client.post(back, {"command": step}), back, fetch_redirect_response=False)
        self.assertEqual(progress.read(lo)["next"], progress.GERMINATE)
        step = client.get(germinate).context["command"]
        self.assertRedirects(client.post(germinate, {"command": step, "constitution": "no", "votes": "no",
                                                     "act": "germinate"}), back, fetch_redirect_response=False)
        self.assertEqual(progress.read(lo)["next"], progress.BIRTH)
        # Birth: Free is refused in plain words and records nothing. Complimentary Beta births it.
        terms = births.plan_terms()
        chosen = {"plan": "free", "accept": "on", "care": "on", "terms_version": str(terms.policy_version)}
        refused = client.post(born, dict(chosen, command=client.get(born).context["command"]))
        self.assertEqual(refused.status_code, 400)
        self.assertIn(birth.ROOT_PLAN, births.shown(refused))
        self.assertFalse(models.LivingOrganismEvent.objects.filter(living_organism=lo, action="BIRTHING").exists())
        landed = client.post(born, dict(chosen, plan="beta", command=client.get(born).context["command"]),
                             follow=True)
        self.assertContains(landed, " is born.")
        self.assertEqual((progress.read(lo)["next"], progress.unfinished(founder)), (progress.BORN, []))
        # The ten open, and he is the one Coordinator of Support and of Technology.
        opening.open_circles(founder, lo)
        circles = models.Circle.objects.filter(parent_organism=lo)
        self.assertEqual(circles.count(), 10)
        cut = fixtures.database_now()
        with connection.cursor() as cur:
            for name in ("INTEVIA Support", "INTEVIA Technology"):
                circle = models.CircleBirthDescription.objects.get(circle__parent_organism=lo, name=name).circle
                cur.execute("SELECT ARRAY(SELECT person FROM public.circle_holders(%s,%s,%s))", [circle.pk, cut, cut])
                self.assertEqual(cur.fetchone()[0], [founder.pk], name)

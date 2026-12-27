"""A flag about a law (direction 197, boxes 5 and 6; question 54 accepted)."""
from unittest.mock import patch
from uuid import uuid4

from django.test import TransactionTestCase
from django.urls import reverse

from core import law_flag, models, support, support_look_pages
from tests import test_circle_vacancy_episode as vacancy
from tests import test_law_acts as fixtures
from tests.test_uc1_office_page import signed_in


class LawFlagTests(TransactionTestCase):
    def setUp(self):
        """An organisation with a law of its own and a member who is no Coordinator. Another organisation holds the
        Circle that stands in for INTEVIA Support, and Devi is on it."""
        first, self.support_circle = vacancy.form_with_members()
        self.intevia, self.devi = first.lo, first.fx.founder_member.identity
        self.organisation, self.founder = fixtures.ordinary_birth(board_seats=3)
        self.member = fixtures.add_member(self.organisation)
        stand_in = patch.object(support, "team_circles", lambda: {support.SUPPORT_CIRCLE: self.support_circle,
                                                                  support.TECHNOLOGY_CIRCLE: None})
        stand_in.start()
        self.addCleanup(stand_in.stop)
        self.told = []
        heard = patch.object(support, "_tell", lambda person, subject, lines, path: self.told.append((person.pk, subject, lines))
                             if "flagged" in subject else None)
        heard.start()
        self.addCleanup(heard.stop)
        found = support_look_pages.laws(self.organisation, support._now())["laws"]
        self.law = next(row for row in found if not row["inherited"])

    def test_a_member_flags_a_law_and_support_reads_that_one_law_and_not_who_flagged(self):
        """Boxes 5 and 6. The member needs nobody's leave. Support reads the one law, in the version flagged, until the flag is
        closed. It is not shown who flagged, and it can open nothing else of the organisation."""
        from src.intevia.services.person_names import shown
        org, binding, version = self.organisation.organism_id, self.law["binding"], self.law["version_number"]
        me, page = signed_in(self.member), reverse("law_flag", args=[org, binding, version])
        self.assertContains(me.get(reverse("organisation_law_version", args=[org, binding, version])), page)
        self.assertEqual(signed_in(self.devi).get(page).status_code, 404, "Only a member of the organisation flags its law.")
        self.assertContains(me.get(page), "Send this law's words to INTEVIA with my flag")
        self.assertContains(me.post(page, {"key": str(uuid4()), "words": ""}), "Say what you think is wrong", status_code=400)
        sent = me.post(page, {"key": str(uuid4()), "words": "Clause 2 lets the Board bar a member for their faith."})
        flag = models.LawFlag.objects.get()
        self.assertEqual(sent["Location"], reverse("support_request", args=[flag.request.request_uuid]) + "?flagged=1")
        self.assertContains(me.get(sent["Location"]), "Your flag and this law&#x27;s words have been sent to INTEVIA Support.")
        self.assertEqual((flag.version_number, flag.first_read_at), (version, None))

        devi = signed_in(self.devi)
        team = [self.intevia.organism_id, self.support_circle.circle_uuid, flag.request.request_uuid]
        name = shown(self.member)
        for address in (reverse("support_team", args=team[:2]), reverse("support_team_request", args=team)):
            listed = devi.get(address)
            self.assertContains(listed, "A flag about a law")
            self.assertNotContains(listed, name, msg_prefix="Support is not shown who flagged.")
        read = devi.get(reverse("law_flag_team", args=team))
        self.assertContains(read, "The flagged law")
        self.assertContains(read, "You are not shown who.")
        self.assertNotContains(read, name)
        flag.refresh_from_db()
        self.assertEqual(flag.first_read_by, self.devi)
        first = flag.first_read_at
        devi.get(reverse("law_flag_team", args=team))
        flag.refresh_from_db()
        self.assertEqual(flag.first_read_at, first, "The first reading is recorded once.")
        # Box 6. The Organisation Coordinators are told at the first reading, once, and never who flagged. The
        # organisation's own record says INTEVIA read the law, for every member to read, and not who flagged.
        self.assertEqual(len(self.told), 1, "Told once, at the first reading and not the second.")
        who, subject, lines = self.told[0]
        self.assertEqual(who, self.founder.pk)
        self.assertIn("a member flagged", subject)
        self.assertNotIn(name, subject + " ".join(lines))
        record = reverse("organisation_support_looks", args=[org])
        home = reverse("organisation_home", args=[org])
        for reader in (me, signed_in(self.founder)):
            shown_record = reader.get(record)
            self.assertContains(shown_record, "because a member flagged it")
            self.assertContains(shown_record, reverse("organisation_law_version", args=[org, binding, version]))
            self.assertNotContains(shown_record, name)
            self.assertContains(reader.get(home), record, msg_prefix="The standing link is on the organisation's page.")
        self.assertContains(signed_in(self.founder).get(home), "INTEVIA has read one of this organisation's laws")
        self.assertNotContains(me.get(home), "INTEVIA has read one of this organisation")
        # Nothing else of the organisation opens by a flag: Support's pages of a look stay shut.
        self.assertEqual(devi.get(reverse("support_look_page", args=team + ["board"])).status_code, 404)
        self.assertEqual(signed_in(self.founder).get(reverse("law_flag_team", args=team)).status_code, 404)

        support.close(self.devi, flag.request, why="Answered")
        closed = devi.get(reverse("law_flag_team", args=team))
        self.assertContains(closed, "This flag is closed.", status_code=403)
        self.assertContains(me.get(record), "INTEVIA can no longer read")
        self.assertNotContains(signed_in(self.founder).get(home), "INTEVIA has read one of this organisation")
        self.assertContains(me.get(home), record, msg_prefix="It is lineage: the link stays after the flag is closed.")

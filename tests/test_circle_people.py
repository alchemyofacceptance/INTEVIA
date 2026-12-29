"""Exercise the admitted Circle people projection and its disclosure boundary."""

from unittest.mock import patch
from uuid import uuid4

from django.db import DatabaseError, connection
from django.test import TransactionTestCase, override_settings
from django.urls import reverse

from core import models
from src.intevia.services import circle_commands, discussion
from src.intevia.services import member_navigation as navigation
from tests import test_circle_vacancy_episode as vacancy
from tests.circle_reason_support import REASON
from tests.test_discussion_office_links import discussion_category
from tests.test_f0_ui import Markup
from tests.test_law_acts import add_member, ordinary_birth
from tests.test_office_record_services import fixture_membership_state
from tests.test_uc1_office_page import assert_private, signed_in
from tests.test_uc1_record_names import form_generic


def url(owner, circle):
    return reverse("circle_page", args=[owner.organism_id, circle.circle_uuid])


def rename(person, name):
    with connection.cursor() as cursor:
        cursor.execute("UPDATE public.core_identityresolution SET display_name=%s WHERE identity_id=%s",
                       [name, person.pk])


@override_settings(ALLOWED_HOSTS=["testserver"])
class CirclePeopleTests(TransactionTestCase):
    def people(self, client, owner, circle):
        response = client.get(url(owner, circle))
        self.assertEqual(response.status_code, 200, "An admitted reader must reach the Circle.")
        assert_private(self, response)
        page = Markup(response.content.decode())
        blocks = page.select("section", **{"aria-labelledby": "people-heading"})
        self.assertEqual(len(blocks), 1, "There must be one people section for this Circle.")
        block = blocks[0]
        self.assertFalse(page.select("a", within=block), "A name must not reveal a profile address.")
        return response, block["text"], [d["text"] for d in page.select("dd", within=block)]

    def test_admission_boundary(self):
        """K01: an outside member sees a name only once the request gives the person a live place."""
        fx, circle = vacancy.form_with_members()
        reader = signed_in(add_member(fx.lo))
        applicant = fx.fx._bystander()
        rename(fx.actor, "Tamsin")
        rename(applicant.identity, "Livia")
        key = uuid4()
        circle_commands.request_place(
            credential=applicant.identity.credential, organism_uuid=fx.lo.organism_id,
            circle_uuid=circle.circle_uuid, membership_uuid=applicant.membership_uuid,
            request_uuid=key, consent="test-application", join_message="Private reason for joining. " + REASON,
        )
        pending, _, before = self.people(reader, fx.lo, circle)
        self.assertEqual(before, ["Tamsin"], "A waiting request must not be counted as a place.")
        self.assertNotContains(pending, "Requests to join", msg_prefix="An outside member cannot read the queue.")
        circle_commands.admit(**fx.args, circle_uuid=circle.circle_uuid, request_uuid=key)
        admitted, _, after = self.people(reader, fx.lo, circle)
        self.assertEqual(after, ["Tamsin", "Livia"], "The admitted person now holds a place.")
        for response in (pending, admitted):
            for hidden in ("Private reason for joining", "Operating status", str(key), str(applicant.membership_uuid)):
                self.assertNotContains(response, hidden, msg_prefix="People must grant no additional record access.")

    def test_selected_circle_only(self):
        """K02: the opt-in read projects only names and office groups in the selected Circle."""
        fx, first = vacancy.form_with_members()
        second = form_generic(fx.lo, fx.actor, "Other group", short_label="Other")
        member = fx.fx._bystander()
        fx.seat(first, member)
        rename(fx.actor, "Tamsin")
        rename(member.identity, "Oren")
        reader = add_member(fx.lo)
        args = {"credential": reader.credential, "organism_uuid": fx.lo.organism_id}
        self.assertNotIn("people", navigation.member_navigation(**args, include_people=True),
                         "A directory cannot ask for a combined list.")
        self.assertNotIn("people", navigation.member_navigation(**args, circle_uuid=first.circle_uuid),
                         "Existing navigation callers must not acquire a new reader.")
        for circle, names in ((first, ["Oren"]), (second, [])):
            target = navigation.member_navigation(**args, circle_uuid=circle.circle_uuid, include_people=True)
            self.assertEqual(target["people"], {"coordinators": ["Tamsin"], "members": names},
                             "Only display names from the chosen Circle may leave the reader.")
        self.assertEqual(self.people(signed_in(reader), fx.lo, second)[2], ["Tamsin"],
                         "A place elsewhere must not appear on the chosen page.")

    def test_name_resolution(self):
        """K03: severance removes a display name without revealing a substitute identifier or losing the place."""
        fx, circle = vacancy.form_with_members()
        member = fx.fx._bystander()
        fx.seat(circle, member)
        client = signed_in(add_member(fx.lo))
        rename(member.identity, "Withdrawn display name")
        self.assertEqual(self.people(client, fx.lo, circle)[2][-1], "Withdrawn display name",
                         "The visible name must come from the current resolution.")
        with connection.cursor() as cursor:
            cursor.execute("DELETE FROM public.core_identityresolution WHERE identity_id=%s", [member.identity_id])
            cursor.execute("SELECT EXISTS (SELECT FROM public.core_identityresolutionsevered WHERE identity_id=%s)",
                           [member.identity_id])
            self.assertTrue(cursor.fetchone()[0], "The name link must actually have been severed.")
        response, _, groups = self.people(client, fx.lo, circle)
        self.assertEqual(groups.count("Former member"), 1, "Keep the place, and say that the person's name is gone (direction 180).")
        for value in ("Withdrawn display name", str(member.identity.identity_id), str(member.membership_uuid)):
            self.assertNotContains(response, value, msg_prefix="No private reference may replace a severed name.")

    def test_equal_names(self):
        """K04: equal display names remain separate escaped entries, even when they contain markup."""
        fx, circle = vacancy.form_with_members()
        members = []
        for _ in range(2):
            member = fx.fx._bystander()
            fx.seat(circle, member)
            rename(member.identity, "Sam <em>West</em> & Co")
            members.append(member.pk)
        response, _, groups = self.people(signed_in(add_member(fx.lo)), fx.lo, circle)
        with connection.cursor() as cursor:
            cursor.execute("SELECT public.disc_member_apart(id) FROM public.core_organismmembership WHERE id=ANY(%s)", [members])
            names = sorted(f"Sam <em>West</em> & Co ({apart})" for apart, in cursor.fetchall())
        self.assertEqual(groups[-1], ", ".join(names), "A shared name must not merge two places.")
        self.assertContains(response, "Sam &lt;em&gt;West&lt;/em&gt; &amp; Co", count=2,
                            msg_prefix="Both names must remain text when grouped.")

    def test_office_change(self):
        """K05: only continuing exact Circle office holders appear in the Coordinator group."""
        fx, circle = vacancy.form_with_members()
        successor = fx.fx._bystander()
        place = fx.seat(circle, successor)
        rename(fx.actor, "Tamsin")
        rename(successor.identity, "Joss")
        reader = signed_in(add_member(fx.lo))
        self.assertEqual(self.people(reader, fx.lo, circle)[2], ["Tamsin", "Joss"],
                         "An ordinary place is not an appointment.")
        founder = fx.fx.founder_member
        fx.appoint(circle, founder, place)
        _, both, groups = self.people(reader, fx.lo, circle)
        self.assertIn("Circle Coordinators", both, "Mark both qualified holders.")
        self.assertEqual(groups, ["Joss, Tamsin"], "Both office holders belong in one group, once each.")
        vacancy.leave(fx, circle, models.CircleParticipation.objects.get(circle=circle, membership=founder))
        _, current, names = self.people(reader, fx.lo, circle)
        self.assertIn("Circle Coordinator", current, "The continuing office must stay marked.")
        self.assertEqual(names, ["Joss"], "The ended place and its former office must both disappear.")

    def test_probation(self):
        """K06: a probationary member gains no people read even where a Welcome opens the introduction."""
        owner, founder = ordinary_birth()
        circle = form_generic(owner, founder, "Welcome group", short_label="Welcome")
        person = add_member(owner)
        fixture_membership_state(owner, founder, person, "PROBATIONARY")
        client = signed_in(person)
        author = {"credential": founder.credential, "organism_uuid": owner.organism_id}
        with patch.object(navigation, "_circle_people", wraps=navigation._circle_people) as read:
            self.assertEqual(client.get(url(owner, circle)).status_code, 404,
                             "The hidden Circle must remain unreachable.")
            discussion_category(owner, founder, circle.circle_uuid)
            discussion.set_probation_access(**author, enabled=True, request_uuid=uuid4())
            discussion.open_circle_welcome(**author, circle_uuid=circle.circle_uuid, request_uuid=uuid4())
            visible = client.get(url(owner, circle))
            self.assertContains(visible, "Care for the local river", msg_prefix="Keep the admitted introduction.")
            self.assertNotContains(visible, "People in this Circle", msg_prefix="Welcome grants no roster.")
            self.assertFalse(read.called, "Probation must be excluded before names are read.")

    def test_scope_refusal(self):
        """K07: an outsider or a substituted parent cannot cause a people lookup."""
        owner, founder = ordinary_birth()
        elsewhere, other = ordinary_birth()
        circle = form_generic(owner, founder, "River group", short_label="River")
        client = signed_in(other)
        with patch.object(navigation, "_circle_people", wraps=navigation._circle_people) as read:
            missing = client.get(reverse("circle_page", args=[elsewhere.organism_id, uuid4()]))
            for parent in (owner, elsewhere):
                response = client.get(url(parent, circle))
                self.assertEqual((response.status_code, response.content), (404, missing.content),
                                 "Neither the parent nor the Circle may be confirmed by the refusal.")
                assert_private(self, response)
            self.assertFalse(read.called, "The reader must not fetch names outside its admitted scope.")

    def test_missing_evidence(self):
        """K08: a failed people query cannot be reported as an empty Circle or leak driver text."""
        owner, founder = ordinary_birth()
        circle = form_generic(owner, founder, "River group", short_label="River")
        client = signed_in(add_member(owner))
        with patch.object(navigation, "_circle_people", side_effect=DatabaseError("fixture lookup failure")):
            response, notice, names = self.people(client, owner, circle)
        self.assertIn("The membership records are unavailable.", notice, "Explain the missing evidence.")
        self.assertFalse(names, "An unavailable read must issue no name groups.")
        for text in ("No one is in this Circle", "fixture lookup failure"):
            self.assertNotContains(response, text, msg_prefix="Do not claim an empty Circle or expose a raw error.")

    def test_board_place(self):
        """K09: the founding Board place does not turn the organisation office into a Circle office."""
        owner, founder = ordinary_birth(board_seats=1)
        board = models.Circle.objects.get(parent_organism=owner, kind="GOVERNANCE")
        rename(founder, "Tamsin")
        _, block, names = self.people(signed_in(add_member(owner)), owner, board)
        self.assertEqual(names, ["Tamsin"], "The recorded founding seat must be visible once.")
        self.assertNotIn("Circle Coordinator", block, "An organisation office cannot confer a Board Circle office.")

    def test_read_boundary(self):
        """K10: only an active reader may obtain the People list on an admitted Circle page."""
        from src.intevia.services import organism_membership_service
        from tests import test_c1b_departure
        from tests.cq_authority_support import authority
        from tests.s015_0021_support import database_now

        owner, founder = ordinary_birth()
        circle = form_generic(owner, founder, "River group", short_label="River")
        rename(founder, "Tamsin")
        for state in ("SUSPENDED", "RESTRICTED"):
            person = add_member(owner)
            fixture_membership_state(owner, founder, person, state)
            with patch.object(navigation, "_circle_people", wraps=navigation._circle_people) as read:
                response = signed_in(person).get(url(owner, circle))
            self.assertContains(response, "River group", msg_prefix="Keep the existing Circle page.")
            self.assertFalse(read.called, "A read-only member must not trigger a People lookup.")
            for text in ("people-heading", "Tamsin", "Ask to join"):
                self.assertNotContains(response, text, msg_prefix="Withhold names and actions on a read-only visit.")
        leaver = add_member(owner)
        client = signed_in(leaver)
        self.assertEqual(self.people(client, owner, circle)[2], ["Tamsin"], "Establish the prior read.")
        membership = models.OrganismMembership.objects.get(living_organism=owner, identity=leaver)
        service = organism_membership_service.OrganismMembershipService(authority=authority(), clock=database_now)
        service.leave_organism(test_c1b_departure.DepartureTests().command(membership))
        with patch.object(navigation, "_circle_people", wraps=navigation._circle_people) as read:
            denied = client.get(url(owner, circle))
            self.assertNotContains(denied, "Tamsin", status_code=404, msg_prefix="No names after departure.")
            self.assertFalse(read.called, "A previous visit cannot admit a new people lookup.")

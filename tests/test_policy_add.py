"""Add a Policy you already have: the family suggested, the words recorded, and the Coordinator's record before the Board opens."""
from datetime import date
from uuid import uuid4

from django.db import connection
from django.test import SimpleTestCase, TransactionTestCase

from core import policy_add
from tests import test_law_acts as law


class PolicyWordsTests(SimpleTestCase):
    def test_a_reserves_policy_is_suggested_as_management(self):
        """TAR-1: direction 114 box 1. One clear family is suggested alone."""
        self.assertEqual(policy_add.suggest("Reserves", "We keep three months of spending in reserves."), ["MANAGEMENT"])

    def test_two_close_families_are_both_shown(self):
        """TAR-1: capture VP. Where two families are close the person sees both and picks one."""
        self.assertEqual(policy_add.suggest("How we work", "The board sets our mission."), ["CORE", "GOVERNANCE"])



class PolicyRecordTests(TransactionTestCase):
    def test_the_coordinator_records_a_policy_before_the_board_opens(self):
        """TAR-1: direction 117. The Policy is in force with its words exactly as given; family and date sit beside it."""
        lo, founder = law.ordinary_birth(offering_choice="FREE", board_seats=3, elected=(), board_minimum=None)
        self.assertEqual(policy_add.standing(founder.credential, lo.organism_id), {"board": True, "open": False})
        binding = policy_add.record(founder.credential, lo.organism_id, {
            "key": uuid4(), "title": "Reserves", "family": "MANAGEMENT", "agreed_by": "BOARD",
            "agreed_on": date(2024, 3, 5), "wording": "We keep three months of spending."}, "Amara Mensah")
        with connection.cursor() as cursor:
            cursor.execute("SELECT law_class FROM public.core_organismlawbinding WHERE binding_uuid=%s", [binding])
            self.assertEqual(cursor.fetchall(), [("POLICY",)])
            cursor.execute("""SELECT v.content, p.family FROM public.core_organismlawbinding b
                JOIN public.core_libraryresourceversion v ON v.id=b.version_id
                JOIN public.core_lawparticulars p ON p.resource_id=b.resource_id WHERE b.binding_uuid=%s""", [binding])
            self.assertEqual(cursor.fetchall(), [("Reserves\n\nWe keep three months of spending.", "MANAGEMENT")])

    FORM = {"title": "Reserves", "family": "MANAGEMENT", "agreed_by": "BOARD", "agreed_on": "2024-03-05",
            "wording": "We keep three months of spending."}

    def test_the_road_the_person_checked_is_the_road_taken(self):
        """Direction 201, box 2. The Coordinator checks a Policy as already agreed. The Board opens before the press.
        Nothing is recorded: the page says so, keeps every word with who agreed it and when, and the Policy is never
        recorded as newly written by the person who typed it in."""
        from unittest.mock import patch
        from django.urls import reverse
        from core import models
        from tests.test_uc1_office_page import signed_in
        lo, founder = law.ordinary_birth(offering_choice="FREE", board_seats=3, elected=(), board_minimum=None)
        me, page = signed_in(founder), reverse("policy_add", args=[lo.organism_id])
        key = str(uuid4())
        check = me.post(page, self.FORM | {"key": key, "do": "check"})
        self.assertContains(check, 'name="road" value="ALREADY_AGREED"')
        self.assertContains(check, "Record this Policy")
        before = (models.LibraryResource.objects.count(), models.LawParticulars.objects.count())
        sent = []
        with patch.object(policy_add, "standing", return_value={"board": True, "open": True}), \
                patch.object(policy_add, "board_place", return_value=(uuid4(), uuid4())), \
                patch.object(policy_add.first_laws, "send", side_effect=lambda **kwargs: sent.append(kwargs)):
            back = me.post(page, self.FORM | {"key": key, "do": "record", "road": "ALREADY_AGREED"})
            unmarked = me.post(page, self.FORM | {"key": key, "do": "record"})
        self.assertEqual(sent, [], "It is never sent to the Board as a new Policy written by the person who typed it.")
        self.assertEqual((models.LibraryResource.objects.count(), models.LawParticulars.objects.count()), before)
        self.assertContains(back, "Your Board opened while you were on this page.", status_code=409)
        self.assertContains(back, "Nothing was recorded.", status_code=409)
        self.assertContains(back, "agreed by the Board", status_code=409)
        self.assertContains(back, "5 March 2024", status_code=409)
        for kept in ('name="agreed_by" value="BOARD"', 'name="agreed_on" value="2024-03-05"', "We keep three months of spending."):
            self.assertContains(back, kept, status_code=409, msg_prefix="Every word the person typed comes back.")
        self.assertNotContains(back, 'value="record"', status_code=409)
        self.assertContains(unmarked, "Your Board opened while you were on this page.", status_code=409,
                            msg_prefix="A check page drawn before it carried its road is not sent on the other road.")
        # With no change of road, the same press records it as already agreed.
        done = me.post(page, self.FORM | {"key": key, "do": "record", "road": "ALREADY_AGREED"})
        self.assertEqual(done.status_code, 303)

    def test_a_press_that_stopped_half_way_is_finished_and_never_called_nothing(self):
        """Direction 201, box 2. The adoption fails after the words are kept. The page does not say nothing was
        saved. An unchanged second press finishes it. A family changed first is the family on the record. Changed
        words bring the two ways: finish it as it was, or start a new one."""
        from unittest.mock import patch
        from django.urls import reverse
        from core import models
        from src.intevia.services import law_acts
        from tests.test_uc1_office_page import signed_in
        lo, founder = law.ordinary_birth(offering_choice="FREE", board_seats=3, elected=(), board_minimum=None)
        me, page = signed_in(founder), reverse("policy_add", args=[lo.organism_id])
        key = str(uuid4())
        press = self.FORM | {"key": key, "do": "record", "road": "ALREADY_AGREED"}
        with patch.object(law_acts.OrganismLawService, "adopt_law", side_effect=law_acts.LawUnavailable("stopped")):
            stopped = me.post(page, press)
        self.assertContains(stopped, "Its first words are kept, and it is not yet in force.", status_code=409)
        self.assertNotContains(stopped, "Nothing was recorded", status_code=409)
        kept = policy_add.first_laws.kept(credential=founder.credential, organism_uuid=lo.organism_id, key=uuid4().__class__(key), law_class="POLICY")
        self.assertEqual((kept["adopted"], kept["family"]), (False, "MANAGEMENT"))

        # The Board opens after a press that stopped: the page still never says that nothing was kept.
        with patch.object(policy_add, "standing", return_value={"board": True, "open": True}), \
                patch.object(policy_add, "board_place", return_value=(uuid4(), uuid4())):
            opened = me.post(page, press)
        self.assertContains(opened, "Your Board opened while you were on this page.", status_code=409)
        self.assertContains(opened, "had already kept this Policy's first words", status_code=409)
        self.assertNotContains(opened, "Nothing was recorded.", status_code=409)
        self.assertNotContains(opened, key, status_code=409, msg_prefix="A new Policy is not joined to the words kept.")

        changed = me.post(page, press | {"wording": "We keep six months of spending."})
        self.assertContains(changed, "This Policy's first words are already kept", status_code=409)
        self.assertContains(changed, "Finish it as it was", status_code=409)
        self.assertContains(changed, "Start a new one", status_code=409)
        self.assertContains(changed, "We keep three months of spending.", status_code=409)

        # Only the family changed: it is the family on the record, and the press finishes the Policy.
        finished = me.post(page, press | {"family": "GOVERNANCE"})
        self.assertEqual(finished.status_code, 303)
        with connection.cursor() as cursor:
            cursor.execute("""SELECT v.content, p.family FROM public.core_organismlawbinding b
                JOIN public.core_libraryresourceversion v ON v.id=b.version_id
                JOIN public.core_lawparticulars p ON p.resource_id=b.resource_id""")
            self.assertEqual(cursor.fetchall(), [("Reserves\n\nWe keep three months of spending.", "GOVERNANCE")])
        self.assertEqual(me.post(page, press | {"family": "GOVERNANCE"}).status_code, 303, "Pressed again, it records nothing more.")
        self.assertEqual(models.LawParticulars.objects.count(), 1)

        # The two ways, each pressed. "Finish it as it was" brings the kept words into force and not the changed ones.
        def stopped_then(way, title):
            again = self.FORM | {"key": str(uuid4()), "do": "record", "road": "ALREADY_AGREED", "title": title}
            with patch.object(law_acts.OrganismLawService, "adopt_law", side_effect=law_acts.LawUnavailable("stopped")):
                me.post(page, again)
            went = me.post(page, again | {"wording": "Changed words.", "do": way})
            self.assertEqual(went.status_code, 303, way)
            with connection.cursor() as cursor:
                cursor.execute("""SELECT v.content FROM public.core_organismlawbinding b
                    JOIN public.core_libraryresourceversion v ON v.id=b.version_id WHERE v.content LIKE %s""", [title + "%"])
                return [row[0] for row in cursor.fetchall()]
        self.assertEqual(stopped_then("finish", "Travel"), ["Travel\n\nWe keep three months of spending."])
        self.assertEqual(stopped_then("fresh", "Expenses"), ["Expenses\n\nChanged words."])

    def recorded(self):
        """Every Policy in force: its first words and its family."""
        with connection.cursor() as cursor:
            cursor.execute("""SELECT v.content, p.family FROM public.core_organismlawbinding b
                JOIN public.core_libraryresourceversion v ON v.id=b.version_id
                JOIN public.core_lawparticulars p ON p.resource_id=b.resource_id ORDER BY b.resource_id""")
            return cursor.fetchall()

    def stopped_half_way(self):
        """A Coordinator at the page, whose press kept the first words and stopped before they were adopted."""
        from unittest.mock import patch
        from django.urls import reverse
        from src.intevia.services import law_acts
        from tests.test_uc1_office_page import signed_in
        lo, founder = law.ordinary_birth(offering_choice="FREE", board_seats=3, elected=(), board_minimum=None)
        me, page = signed_in(founder), reverse("policy_add", args=[lo.organism_id])
        press = self.FORM | {"key": str(uuid4()), "do": "record", "road": "ALREADY_AGREED"}
        with patch.object(law_acts.OrganismLawService, "adopt_law", side_effect=law_acts.LawUnavailable("stopped")):
            me.post(page, press)
        return lo, founder, me, page, press

    def test_a_policy_finished_twice_is_one_policy(self):
        """Direction 206, A1 part 1. "Finish it as it was", pressed twice, opens the Policy that stands: the words
        typed since never come into force. "Start a new one", and nothing else, makes a new one, and makes it once."""
        from unittest.mock import patch
        lo, founder, me, page, press = self.stopped_half_way()
        changed = press | {"wording": "We keep nine months of spending."}
        first, second = me.post(page, changed | {"do": "finish"}), me.post(page, changed | {"do": "finish"})
        as_kept = ("Reserves\n\nWe keep three months of spending.", "MANAGEMENT")
        self.assertEqual(self.recorded(), [as_kept], "The second press put a Policy in force that nobody meant.")
        self.assertEqual((first.status_code, second.status_code, second["Location"]), (303, 303, first["Location"]))

        # The Board opens, and the first press is repeated: it still opens the Policy that stands, already recorded.
        with patch.object(policy_add, "standing", return_value={"board": True, "open": True}), \
                patch.object(policy_add, "board_place", return_value=(uuid4(), uuid4())):
            self.assertEqual(me.post(page, press)["Location"], first["Location"])

        # The first form pressed again with other words, or another family, says that the Policy stands as it was recorded.
        for other in ({"wording": "We keep nine months of spending."}, {"family": "CORE"}):
            told = me.post(page, press | other)
            self.assertContains(told, "This Policy is already recorded", status_code=409)
            self.assertContains(told, first["Location"], status_code=409)
        self.assertEqual(self.recorded(), [as_kept])

        fresh = [me.post(page, changed | {"do": "fresh"}) for _ in range(2)]
        self.assertEqual([one.status_code for one in fresh], [303, 303])
        self.assertEqual(fresh[0]["Location"], fresh[1]["Location"])
        self.assertEqual(self.recorded(), [as_kept, ("Reserves\n\nWe keep nine months of spending.", "MANAGEMENT")])

    def test_a_second_press_that_loses_the_race_opens_the_policy_the_first_recorded(self):
        """Direction 213, box 2. Two presses of "Record this Policy" arrive together. The first records it. The
        second opens that Policy, and never says that nothing was recorded."""
        from unittest.mock import patch
        from django.urls import reverse
        from tests.test_uc1_office_page import signed_in
        lo, founder = law.ordinary_birth(offering_choice="FREE", board_seats=3, elected=(), board_minimum=None)
        me, page = signed_in(founder), reverse("policy_add", args=[lo.organism_id])
        for wording, answer in (("We keep three months of spending.", 303), ("We keep nine months of spending.", 409)):
            press, real, first = self.FORM | {"key": str(uuid4()), "do": "record", "road": "ALREADY_AGREED"}, policy_add.record, []

            def beaten(*given):
                if not first:
                    first.append(None)
                    first[0] = me.post(page, press)
                    raise policy_add.library_policy.PolicyRefused("This Policy has changed. Read it again.")
                return real(*given)
            with self.subTest(wording=wording), patch.object(policy_add, "record", side_effect=beaten):
                second = me.post(page, press | {"wording": wording})
                self.assertEqual((first[0].status_code, second.status_code), (303, answer))
                if answer == 303:
                    self.assertEqual(second["Location"], first[0]["Location"])
                else:
                    self.assertContains(second, "This Policy is already recorded", status_code=409)
                self.assertNotContains(second, "Nothing was recorded", status_code=answer)

    def test_a_policy_added_here_is_called_by_its_name(self):
        """Direction 213, box 2. Once it is in force, the list of laws and the Policy's own page call it "Reserves",
        and no page shows the code it is kept under. Its recorded words are as they were typed."""
        import re
        from django.urls import reverse
        from django.utils.html import strip_tags
        from tests.test_uc1_office_page import signed_in
        lo, founder = law.ordinary_birth(offering_choice="FREE", board_seats=3, elected=(), board_minimum=None)
        me = signed_in(founder)
        done = me.post(reverse("policy_add", args=[lo.organism_id]),
                       self.FORM | {"key": str(uuid4()), "do": "record", "road": "ALREADY_AGREED"})
        listed, own = me.get(reverse("organisation_laws", args=[lo.organism_id])), me.get(done["Location"])
        self.assertContains(listed, "<strong>Reserves</strong>", html=True)
        self.assertRegex(strip_tags(re.search(r"<h1.*?</h1>", own.content.decode(), re.S)[0]), r"Policy: Reserves")
        for page in (listed, own):
            self.assertNotRegex(strip_tags(page.content.decode()), r"policy-[0-9a-f]{8}")
        self.assertNotContains(own, "Copy confirmed")
        self.assertEqual(self.recorded(), [("Reserves\n\nWe keep three months of spending.", "MANAGEMENT")])

    def test_another_coordinator_changes_nothing_in_a_policy_somebody_else_began(self):
        """Direction 206, A1 part 2. The page's key is not a permission. Another Organisation Coordinator who holds
        it is told plainly that somebody else began the Policy, and neither its family nor its words change."""
        from tests.ilc_entry_support import appoint_coordinator
        from tests.test_uc1_office_page import signed_in
        lo, founder, me, page, press = self.stopped_half_way()
        other = law.add_member(lo)
        appoint_coordinator(lo, founder, other)
        them, key = signed_in(other), uuid4().__class__(press["key"])
        self.assertEqual(them.get(page).status_code, 200, "The second Coordinator may add a Policy of their own.")
        for do in ("record", "finish"):
            told = them.post(page, press | {"family": "GOVERNANCE", "do": do})
            now = policy_add.first_laws.kept(credential=founder.credential, organism_uuid=lo.organism_id, key=key, law_class="POLICY")
            self.assertEqual(now["family"], "MANAGEMENT", "Another Coordinator changed the family.")
            self.assertContains(told, "Somebody else began this Policy", status_code=409)
            self.assertNotContains(told, "Finish it as it was", status_code=409)
        kept = policy_add.first_laws.kept(credential=founder.credential, organism_uuid=lo.organism_id, key=key, law_class="POLICY")
        self.assertEqual((kept["family"], kept["adopted"], self.recorded()), ("MANAGEMENT", False, []))
        self.assertEqual(me.post(page, press).status_code, 303, "The person who began it still finishes it.")
        self.assertEqual(self.recorded(), [("Reserves\n\nWe keep three months of spending.", "MANAGEMENT")])

    def test_a_policy_in_force_keeps_its_family_whenever_the_press_arrives(self):
        """Direction 206, A1 part 2. The Policy comes into force between the page's reading and its writing: the
        family of a Policy in force does not change, and the page says that the Policy is already recorded."""
        from unittest.mock import patch
        lo, founder, me, page, press = self.stopped_half_way()
        read, late = policy_add.first_laws.kept, []

        def read_then_adopted(**names):
            found = read(**names)
            if not late:
                late.append(True)
                self.assertEqual(me.post(page, press).status_code, 303)
            return found
        with patch.object(policy_add.first_laws, "kept", side_effect=read_then_adopted):
            told = me.post(page, press | {"family": "CORE"})
        self.assertEqual(self.recorded(), [("Reserves\n\nWe keep three months of spending.", "MANAGEMENT")])
        self.assertContains(told, "This Policy is already recorded", status_code=409)

    def test_the_members_close_the_board_between_the_check_and_the_press(self):
        """Direction 206, A1 part 4. The Coordinator checks a new Policy for the Board. The members vote to stand the
        Board down before the press. Nothing is sent, and the page comes back with every word and says so."""
        from django.urls import reverse
        from core import models
        from src.intevia.services import cq, discussion, law_acts
        from tests import committee_support, test_board_floor
        from tests.test_uc1_office_page import signed_in
        from types import MethodType
        self.topic_category_ids, self.topic = {}, MethodType(test_board_floor.mandates.ElectionMandateTests.topic, self)
        lo, founder = law.ordinary_birth(offering_choice="FREE", board_seats=3, board_minimum=None)
        voters = discussion._board_id(lo.organism_id, None)
        document, _ = committee_support.first_version(founder, {
            "board_makeup": {"minimum": 3}, "board_restoration": {"Restore": {"body": str(voters)}},
            "committees": {"chair_board_member": False}})
        self.assertEqual(law_acts.OrganismLawService().adopt_law(
            law.command(founder, law.adoption(lo, document, "ARTICLE"))).status, "ADOPT")
        _, scope, local, people = test_board_floor.mandates.ElectionMandateTests.activate_board(self, lo, founder)
        me, page = signed_in(founder), reverse("policy_add", args=[lo.organism_id])
        press = {"title": "Reserves", "family": "MANAGEMENT", "wording": "We keep three months of spending.", "key": str(uuid4())}
        check = me.post(page, press | {"do": "check"})
        self.assertContains(check, 'name="road" value="TO_THE_BOARD"')
        board = models.Circle.objects.get(circle_uuid=local["circle_uuid"])
        committee_support.decide_instrument(self, scope, cq.stand_down_attachment(
            organism_uuid=lo.organism_id, circle_uuid=board.circle_uuid, lifecycle_uuid=board.head_event.event_uuid,
            board_uuid=voters), people)
        before = models.LibraryResource.objects.count()
        back = me.post(page, press | {"do": "record", "road": "TO_THE_BOARD"})
        self.assertEqual(models.LibraryResource.objects.count(), before)
        self.assertContains(back, "Your Board closed while you were on this page.", status_code=409)
        self.assertContains(back, "Nothing was recorded.", status_code=409)
        self.assertContains(back, "We keep three months of spending.", status_code=409)
        self.assertNotContains(back, 'value="record"', status_code=409)

"""The private page with the decision (direction 304; part 8, finding 5). Every person is made up."""
import re
from datetime import timedelta
from unittest.mock import patch
from uuid import uuid4

from django.core import mail
from django.db import connection, transaction
from django.test import Client, RequestFactory, SimpleTestCase, TransactionTestCase, override_settings
from django.urls import reverse
from django.utils.html import escape

from core import home_notices, models, removal, removal_pages, removal_press, support
from tests import test_removal_press as press, test_removal_states as states
from tests.test_uc1_office_page import signed_in

KEPT = "The letter you sent to Support."
REASON = "A court has asked INTEVIA to keep one letter."  # Invented, like every word of these tests.


@override_settings(ALLOWED_HOSTS=["testserver"])
class DecisionPageTests(TransactionTestCase):
    setUp = states.RemovalStateTests.setUp
    ready = press.RemovalPressTests.ready
    leave = press.RemovalPressTests.leave

    def with_address(self):
        from email_foundation.models import AddressRecord
        AddressRecord.objects.update_or_create(identity=self.asker, defaults={
            "verified_address": "sam@example.invalid", "verified_at": support._now()})

    def decided(self, outcome=removal.GRANTED):
        checks = self.ready()
        mail.outbox.clear()
        removal.decide(self.privacy, self.request, outcome,
                       [] if outcome == removal.GRANTED else [(removal.Ground.OTHER, None, REASON)],
                       **{} if outcome == removal.GRANTED else {"kept": KEPT})
        return checks

    def link(self, message):
        """The one address in an email, and what a browser does with it: the part after # is never sent in an address."""
        found, = re.findall(r"https?://[^\s/]+(/\S+)", message.body)
        return found.partition("#")[::2]

    def read(self, secret, number=None):
        """Somebody who is not signed in opens the link and types a number."""
        return Client().post("/removal-decision/", {"link": secret, "number": number or self.request.number})

    def granted(self, *grounds, outcome=removal.GRANTED):
        checks = self.ready()
        mail.outbox.clear()
        removal.decide(self.privacy, self.request, outcome, grounds)
        return checks

    def test_a_person_reads_what_was_kept_and_why_after_their_account_is_closed(self):
        """Finding 5. The email carries a link and not the decision. The link opens after the account is closed, with no sign-in."""
        self.with_address()
        checks = self.decided()
        self.assertEqual(self.read(self.link(mail.outbox[0])[1]).status_code, 200)  # They have read it, so the press does not wait.
        self.leave()
        removal_press.carry_out(self.privacy, self.request, **checks)
        self.assertEqual([message.to for message in mail.outbox], [["sam@example.invalid"]] * 2)
        for message in mail.outbox:
            with self.subTest(email=message.subject):
                self.assertNotIn("granted", message.subject + message.body)
                self.assertIn("You can open it until the end of", message.body)
                address, secret = self.link(message)
                self.assertEqual(Client().get(address).status_code, 200, "The link opens with no sign-in.")
                page = self.read(secret)
                for words in (self.request.number, "Your request was granted.", "Your personal data was removed on",
                              "What was removed", "What was kept", "What you can do next", "Information Commission"):
                    self.assertContains(page, words)
                self.assertNotContains(page, "Information Commissioner")
                self.assertNotContains(page, "sam@example.invalid")

    def test_an_ended_link_a_wrong_link_and_a_wrong_number_say_one_thing(self):
        """2. The three answers are the same page, letter for letter, and the first page is the same for everybody."""
        self.with_address()
        self.decided()
        address, secret = self.link(mail.outbox[0])
        plain = lambda page: re.sub(rb'name="(csrfmiddlewaretoken|link)" value="[^"]+"', b"", page.content)  # The link is as it was sent.
        first = Client().get(address)
        self.assertNotIn(self.request.number.encode(), first.content)
        wrong_link, wrong_number = self.read("A" * 43), self.read(secret, "ZZZZ-9999")
        later = models.RemovalDecisionLink.objects.get().ends_at
        with patch.object(support, "_now", lambda: later - timedelta(seconds=1)):
            self.assertContains(self.read(secret), "Your request was granted.")
        with patch.object(support, "_now", lambda: later):
            ended = self.read(secret)
        self.assertEqual([page.status_code for page in (wrong_link, wrong_number, ended)], [404, 404, 404])
        self.assertEqual(plain(wrong_link), plain(wrong_number))
        self.assertEqual(plain(wrong_link), plain(ended))
        self.assertIn(b"There is nothing to read here.", ended.content)
        for page in (first, wrong_link, ended):
            self.assertEqual(page["Referrer-Policy"], "same-origin", "To no other site. A real browser refuses the form under no-referrer.")
            self.assertIn("noindex", page["X-Robots-Tag"])
            self.assertIn("no-store", page["Cache-Control"])

    def test_the_link_ends_thirty_days_after_the_removal_and_its_row_goes(self):
        """2 and 5. What is stored is a fingerprint and two times. When the link has ended the row is deleted."""
        self.with_address()
        checks = self.decided()
        row = models.RemovalDecisionLink.objects.get()
        self.assertEqual({field.name for field in row._meta.fields}, {"id", "request", "digest", "ends_at", "seen_at"})
        self.assertNotIn(self.link(mail.outbox[0])[1], row.digest)
        first = row.ends_at
        self.leave()
        at = first + timedelta(days=40)  # The person left late: the link had ended, and the press opens it again.
        from core import removal_decision
        with patch.object(support, "_now", lambda: at):
            self.assertEqual(self.read(self.link(mail.outbox[0])[1]).status_code, 404)
            self.assertFalse(models.RemovalDecisionLink.objects.exists())
        removal_press.carry_out(self.privacy, self.request, **checks)
        row = models.RemovalDecisionLink.objects.get()
        done = removal.dates(self.request)["done"]
        self.assertEqual((row.ends_at - timedelta(seconds=1)).date(), done.date() + timedelta(days=30))
        self.assertIn(f"until the end of {removal_decision.last_day(row)}.", mail.outbox[1].body)
        self.assertContains(self.read(self.link(mail.outbox[1])[1]), f"until the end of {removal_decision.last_day(row)}.")

    def test_without_an_address_the_person_is_shown_it_first_and_the_removal_never_waits_for_ever(self):
        """3, row C1-2114. The page asks them to keep the number and the link. The press waits for that, and two days at most."""
        checks = self.decided()
        self.assertEqual(mail.outbox, [])
        self.leave()
        with self.assertRaisesMessage(support.Refused, "This person has not opened the decision"):
            removal_press.carry_out(self.privacy, self.request, **checks)
        from core import removal_decision
        decided = removal.dates(self.request)["decided"]
        self.assertIsNotNone(removal_decision.wait_until(self.request, decided + timedelta(days=2, seconds=-1)))
        self.assertIsNone(removal_decision.wait_until(self.request, decided + timedelta(days=2)), "It ends by itself.")
        self.assertLess(removal_decision.WAIT_DAYS, removal.CARRY_OUT_DAYS)
        page = signed_in(self.asker).get(reverse("support_request", args=[self.request.request_uuid]))
        for words in ("Keep these two", self.request.number, "Your request is granted.", "Write them down or save them now."):
            self.assertContains(page, words)
        secret = re.search(r'href="[^"]*/removal-decision/#([^"]+)"', page.content.decode())[1]
        removal_press.carry_out(self.privacy, self.request, **checks)
        self.assertContains(self.read(secret), "Your personal data was removed on")

    def test_a_refused_request_and_one_taken_back_are_read_too(self):
        """The page says each outcome in its own words, and nothing was removed."""
        self.with_address()
        self.decided(removal.REFUSED)
        for words in (KEPT, REASON):
            self.assertNotIn(words, mail.outbox[0].subject + mail.outbox[0].body, "The email says neither what nor why.")
        page = self.read(self.link(mail.outbox[0])[1])
        for words in ("INTEVIA cannot remove your data now.", "Nothing was removed.", "What INTEVIA must keep, and why", KEPT, REASON):
            self.assertContains(page, words)
        self.assertNotContains(page, "What goes")

    def test_a_name_that_came_off_for_safety_is_said_and_names_no_board(self):
        """Return 315, box 2, owed 1. They hear that it came off. No Board is named, and no line says that a Board keeps a vote of theirs."""
        self.with_address()
        named = removal.named(self.organisation)
        with patch.object(removal, "boards", lambda person: [{"organisation": self.organisation}]), \
                patch.object(removal, "held", lambda person, keys: dict.fromkeys(keys, 1), create=True):
            checks = self.granted((removal.Ground.NAME_OFF_DANGER, self.organisation, ""))
            secret = self.link(mail.outbox[0])[1]
            before = self.read(secret)
            self.leave()
            removal_press.carry_out(self.privacy, self.request, **checks)
            after = self.read(secret)
        self.assertContains(before, "Your name also comes off a record that would have kept it.")
        self.assertContains(after, "Your name also came off a record that would have kept it.")
        for page in (before, after):
            self.assertContains(page, "without your name.")
            for wrong in (named, "danger", "a vote of a Board"):
                self.assertNotContains(page, wrong)

    def test_the_press_waits_for_everybody_who_has_not_seen_the_decision(self):
        """Owed 2. The email may have failed, and nobody can know. Reading the private page ends the wait too."""
        self.with_address()
        checks = self.decided()
        self.leave()
        with self.assertRaisesMessage(support.Refused, "This person has not opened the decision"):
            removal_press.carry_out(self.privacy, self.request, **checks)
        self.read(self.link(mail.outbox[0])[1], "ZZZZ-9999")
        self.assertIsNone(models.RemovalDecisionLink.objects.get().seen_at, "A wrong number shows nothing, so nothing was seen.")
        self.read(self.link(mail.outbox[0])[1])
        removal_press.carry_out(self.privacy, self.request, **checks)
        self.assertEqual(removal.state(self.request), removal.CARRIED_OUT)

    def test_a_wrong_number_keeps_the_link_and_the_letters_and_digits_alone_are_compared(self):
        """Owed 3 and 4. What this browser sent comes back in the form, for a right link and a wrong one alike."""
        self.with_address()
        self.decided()
        secret, number = self.link(mail.outbox[0])[1], self.request.number
        for sent in (secret, "B" * 43):
            page = self.read(sent, "ZZZZ-9999")
            self.assertContains(page, f'name="link" value="{sent}"', status_code=404)
            self.assertContains(page, "Check the number in the email", status_code=404)
        self.assertNotContains(self.read("<b>no link</b>"), "no link", status_code=404)
        bare = number.replace("-", "")
        for typed in (bare, bare.lower(), f"{bare[:4]} {bare[4:]}", f"{bare[:4]}\u2013{bare[4:]}", f"Request {number}", f"  {number}. "):
            with self.subTest(typed=typed):
                self.assertEqual(self.read(secret, typed).status_code, 200)
        for wrong in (bare[:-1], bare + "A", "-", "Request"):
            self.assertEqual(self.read(secret, wrong).status_code, 404, wrong)

    def test_the_page_says_only_what_is_true_of_this_person_and_whom_they_can_turn_to(self):
        """Owed 5, and the pictures read as somebody who is upset."""
        from core import removal_decision
        self.with_address()
        checks = self.decided()
        secret = self.link(mail.outbox[0])[1]
        page = self.read(secret)
        for never in ("Posts you wrote", "Votes you gave", "Library document", "join a Circle stay", "constitution file"):
            self.assertNotContains(page, never)
        for words in ("We cannot promise that every trace is gone.", "INTEVIA makes its best effort", 'href="https://ico.org.uk/"', "You can also go to a court."):
            self.assertContains(page, words)
        self.assertContains(page, 'href="mailto:privacy@openintevia.org"', msg_prefix="The address he gave (AAR1).")
        with patch.object(removal_decision, "COMPLAINTS_ADDRESS", ""):
            self.assertNotContains(self.read(secret), "complain to INTEVIA itself", msg_prefix="No address, so none is promised.")
        with patch.object(removal_decision, "COMPLAINTS_ADDRESS", "somebody@example.invalid"):
            self.assertContains(self.read(secret), 'href="mailto:somebody@example.invalid"')
        self.leave()
        removal_press.carry_out(self.privacy, self.request, **checks)
        with patch.object(removal, "held", lambda person, keys: dict.fromkeys(keys, 1)):
            done = self.read(secret)
        for words in ("Posts you wrote were kept", "Your request was kept, with its number"):
            self.assertContains(done, words)
        self.assertNotContains(done, " stay")

    def test_service_projects_laws_and_voting_rules_are_said_to_stay_to_somebody_who_has_any(self):
        """Direction 335, box 2, point 4 (C1-2203). The private page and their own page say it, and only of what they have."""
        said = ("Service Projects you led or worked on stay", "What you did in a Service Project stays", "Laws you entered in INTEVIA stay",
                "Voting rules you checked or chose stay")
        self.with_address()
        self.decided()
        secret = self.link(mail.outbox[0])[1]
        own = reverse("support_request", args=[self.request.request_uuid])
        for page in (self.read(secret), signed_in(self.asker).get(own)):
            for words in said:
                self.assertNotContains(page, words)
        real = removal.held
        with patch.object(removal, "held", lambda person, keys: real(person, keys) | dict.fromkeys(
                {"projects", "activities", "laws", "rules"} & set(keys), 1)):
            for page in (self.read(secret), signed_in(self.asker).get(own)):
                for words in said:
                    self.assertContains(page, words + " with ")
                    self.assertContains(page, "without your name.")

    # Direction 345: a request is granted or refused, and a refusal says what is kept, and why.

    def test_after_a_refusal_the_person_reads_what_is_kept_and_why_on_both_pages(self):
        """Point 3. Each of the three reasons, on their own page and on the private one. What they can do next stands there too."""
        from core import removal_decision
        self.with_address()
        self.ready()
        own = reverse("support_request", args=[self.request.request_uuid])
        for why, said in ((removal.Ground.LEGAL_CLAIM, "The reason is a legal claim."),
                          (removal.Ground.LAW_ASKS, "The reason is that the law asks INTEVIA to keep it."),
                          (removal.Ground.OTHER, f"INTEVIA gave this reason: {REASON}")):
            with self.subTest(why), transaction.atomic():
                removal.decide(self.privacy, self.request, removal.REFUSED, [(why, None, REASON)], kept=KEPT)
                mine, private = signed_in(self.asker).get(own), self.read(removal_decision.path(self.request).partition("#")[2])
                told, = home_notices.read(self.asker, include_news=False)
                self.assertEqual((told["kind"], told["url"]), ("removal", own))
                for page in (mine, private):
                    for words in ("INTEVIA cannot remove your data now.", f"It must keep this: {KEPT}", said, "Nothing was removed.",
                                  "You can ask again.", "answer", "complain to INTEVIA itself", "privacy@openintevia.org",
                                  "Information Commission", "You can also go to a court."):
                        self.assertContains(page, words)
                    self.assertNotContains(page, "Information Commissioner")
                transaction.set_rollback(True)

    def test_after_a_refusal_the_person_can_ask_again_from_the_same_form(self):
        """Point 3. The words "You can ask again." are true: the form opens, and makes a new request."""
        self.decided(removal.REFUSED)
        me = signed_in(self.asker)
        self.assertContains(me.get(reverse("support_request", args=[self.request.request_uuid])), "You can ask again.")
        self.assertContains(me.get(reverse("support_removal")), "Send my request")
        sent = me.post(reverse("support_removal"), {"key": str(uuid4())})
        again = models.SupportRequest.objects.exclude(pk=self.request.pk).get(kind="REMOVAL")
        self.assertIn(str(again.request_uuid), sent["Location"])
        self.assertEqual((removal.state(again), removal.state(self.request)), (removal.THINKING, removal.REFUSED))

    def test_a_refusal_read_after_a_later_removal_does_not_say_that_they_can_ask_again(self):
        """Point 3. Their account is closed by then: they can neither sign in nor ask. What was kept and why still stands."""
        from core import removal_decision
        self.decided(removal.REFUSED)
        secret, number = removal_decision.path(self.request).partition("#")[2], self.request.number
        self.assertContains(self.read(secret), "You can ask again.")
        self.request = support.ask_removal(self.asker, key=uuid4())
        checks = self.granted()
        self.leave()
        removal_decision.seen(self.request)
        removal_press.carry_out(self.privacy, self.request, **checks)
        page = self.read(secret, number)
        self.assertContains(page, f"It must keep this: {KEPT}")
        for words in ("You can ask again.", "You can still sign in"):
            self.assertNotContains(page, words)

    def rows(self):
        """A fingerprint of every row of every table."""
        found = {}
        with connection.cursor() as cursor:
            for table in connection.introspection.table_names(cursor):
                name = connection.ops.quote_name(table)
                cursor.execute(f"SELECT md5(coalesce(string_agg(t::text, '|' ORDER BY t::text), '')) FROM {name} t")
                found[table], = cursor.fetchone()
        return found

    def test_nothing_is_erased_after_a_refusal_by_any_road(self):
        """Point 4. The refusal writes itself and its notice to the asker, and nothing else. After it every act of a removal is refused, and no row changes."""
        from tests import test_discussion_posts as posts
        self.with_address()
        writer, post = posts.DiscussionPostTests(), uuid4()
        writer.start(writer.board(self.organisation, self.asker), post_uuid=post, title="A report", markdown="The words of a post.")
        checks = self.ready()
        removal.open_post(self.privacy, self.request, post)
        removal.tick_posts(self.privacy, self.request, [post], shown=[post])
        before = self.rows()
        removal.decide(self.privacy, self.request, removal.REFUSED, [(removal.Ground.LEGAL_CLAIM, None, "")], kept=KEPT)
        refused = self.rows()
        self.assertEqual({table for table in before if before[table] != refused[table]} - {"email_foundation_outbox", "email_foundation_localcapture"},
                         {"core_removalground", "core_removalstep", "core_removaldecisionlink", "core_supportrequest", "core_homenotice"})
        for road in (lambda: removal_press.carry_out(self.privacy, self.request, **checks, texts=[post]),
                     lambda: removal_press.first_half(self.privacy, self.request, **checks),
                     lambda: removal.decide(self.privacy, self.request, removal.GRANTED),
                     lambda: removal.open_post(self.privacy, self.request, post),
                     lambda: removal.tick_posts(self.privacy, self.request, [post], shown=[post]),
                     lambda: removal.waive(self.asker, self.request, password=press.PASSWORD),
                     lambda: removal.withdraw(self.asker, self.request),
                     lambda: removal.not_them(self.privacy, self.request)):
            with self.assertRaises(support.Refused), transaction.atomic():
                road()
        after = self.rows()
        self.assertEqual([table for table in refused if refused[table] != after[table]], [])

    # Direction 339, point 2 (return 338): each sentence is said to those of whom it is true.

    def test_somebody_who_stopped_anothers_service_project_is_not_told_that_they_led_it(self):
        """O2. They led none, and what they did there stays."""
        models.ServiceProject.objects.create(
            living_organism=self.organisation, circle=self.circle, template_key="a", template_version=1, name="A gate",
            status="STOPPED", leader=self.privacy, created_by=self.privacy, stopped_by=self.asker)
        page = signed_in(self.asker).get(reverse("support_request", args=[self.request.request_uuid]))
        self.assertNotContains(page, "Service Projects you led stay")
        self.assertContains(page, "Service Projects you led or worked on stay with their Circle, without your name.")

    def test_of_a_place_that_cannot_be_read_nothing_is_said_as_a_fact(self):
        """O6. One place, and then every place: the same two sentences, once, and no sentence about what was not read."""
        own, real = reverse("support_request", args=[self.request.request_uuid]), removal._count
        with patch.object(removal, "_count", lambda source, person: 1 / 0 if "core_lawparticulars" in source else real(source, person)):
            page = signed_in(self.asker).get(own)
            self.assertNotContains(page, "Laws you entered")
            self.assertContains(page, "INTEVIA could not read just now which records stay.", count=1)
            self.assertContains(page, "The Privacy Coordinator will tell you.", count=1)
        with patch.object(removal, "_count", side_effect=RuntimeError):
            lines = removal_pages.stays(self.asker, boards=False)
        self.assertEqual(lines, [*removal.STAYS_UNREAD, "Your request stays, with its number and its dates, so that INTEVIA can show what it did."])

    def test_where_no_board_can_be_read_nobody_is_told_that_they_were_a_trustee(self):
        """O6. On the form and on their own page. Nor is it said that every vote loses their name: a Board may keep it."""
        with patch.object(removal, "boards", side_effect=RuntimeError):
            for address in (reverse("support_removal"), reverse("support_request", args=[self.request.request_uuid])):
                page = signed_in(self.asker).get(address, follow=True)
                self.assertNotContains(page, "such as what you did as a trustee")
                self.assertContains(page, "INTEVIA could not read just now which records stay.", count=1)
                self.assertNotContains(page, "Votes you gave stay")

    def test_the_sentence_about_a_trustee_is_said_only_to_somebody_who_sat_on_a_board(self):
        """Direction 335, box 2, point 4 (C1-2203). On the form, on their own page, and where a request is granted."""
        words = "Some records stay, such as what you did as a trustee."
        own = reverse("support_request", args=[self.request.request_uuid])
        self.assertNotContains(signed_in(self.asker).get(own), words)
        self.assertNotContains(signed_in(self.privacy).get(reverse("support_removal")), words, msg_prefix="He sat on no Board either.")
        self.decided()
        self.assertNotIn(words, removal.for_the_person(self.request))
        with patch.object(removal, "boards", lambda person: [{"organisation": self.organisation}]):
            self.assertContains(signed_in(self.asker).get(own), words)
            self.assertContains(signed_in(self.privacy).get(reverse("support_removal")), words)
            self.assertIn(words, removal.for_the_person(self.request))

    def test_no_day_to_come_stands_above_the_decision_as_if_it_were_past(self):
        """Picture 05. They gave up their days to think again: the path has the day they did, and not the day the rest would have ended."""
        self.decided()
        for me in (True, False):
            now = support._now()
            rows = removal.path(self.request, now, for_person=me)
            self.assertEqual([row["strong"] for row in rows if not row["ahead"] and row["day"] > now.date()], [])
            self.assertTrue(any("gave up" in row["strong"] for row in rows))

    def test_no_subject_gives_away_the_number_or_the_outcome(self):
        """Owed 6. A locked telephone shows a subject. The number is in the body, where the page's words send them."""
        self.with_address()
        checks = self.ready()
        mail.outbox.clear()
        with patch.object(support, "may_work", lambda *a: True):
            support.reply(self.privacy, self.request, key=uuid4(), words="We are looking.")
        removal.decide(self.privacy, self.request, removal.GRANTED)
        self.read(self.link(mail.outbox[1])[1])
        self.leave()
        removal_press.carry_out(self.privacy, self.request, **checks)
        self.assertEqual([message.subject for message in mail.outbox], ["About your request to INTEVIA"] * 3)
        for message in mail.outbox[1:]:
            self.assertIn(self.request.number, message.body)

    def test_the_form_asks_for_no_name_illness_or_place_in_another_reason(self):
        """The coordinator page tells the person writing another reason not to include a name, illness or place."""
        self.ready()
        request = RequestFactory().get("/here")
        request.intevia_identity, request.user = self.privacy, self.privacy.credential
        page = removal_pages.coordinator(request, self.request, "/here", "/up", [], lambda said, now: said)
        self.assertContains(page, "Write no name, no illness and no place in it.")

    # Direction 351 (ruling ABW): four lines, each said to somebody who has the record, and to nobody else.

    def test_the_four_lines_are_read_before_and_after_a_removal_by_somebody_who_has_each_record(self):
        """Their own page before, and the private page after. The records are still there after the removal, as the lines say."""
        before, after = four_lines()
        own = reverse("support_request", args=[self.request.request_uuid])
        self.with_address()
        earlier, offer, title = with_the_four_records(self)
        page = signed_in(self.asker).get(own)
        for line in [*before, "What you wrote to INTEVIA Support."]:
            self.assertContains(page, escape(line), count=1)
        checks = self.decided()
        secret = self.link(mail.outbox[0])[1]
        self.assertEqual(self.read(secret).status_code, 200)
        self.leave()
        removal_press.carry_out(self.privacy, self.request, **checks)
        page = self.read(secret)
        for line in after:
            self.assertContains(page, escape(line), count=1)
        earlier.refresh_from_db()
        self.assertEqual([(row.from_support, row.words) for row in models.SupportMessage.objects.filter(request=earlier).order_by("pk")],
                         [(False, "This text was removed."), (True, "Made-up reply.")])
        self.assertEqual((earlier.about, bool(earlier.number)), ("Subject removed", True))
        self.assertTrue(models.BoardSeatOffer.objects.filter(pk=offer.pk).exists())
        self.assertEqual(title_of(title), "A made-up title")
        self.assertEqual(models.OrganismMembership.objects.filter(identity=self.asker).count(), 1)

    def test_the_report_says_that_a_name_stays_only_on_a_board_they_sat_on(self):
        """Ruling ADW, finding 305. Somebody offered a seat, who never took it, was no trustee, and no Board keeps their name."""
        with_the_four_records(self)
        said = {row["key"]: (row["count"], row["why"]) for row in removal.report(self.asker)["places"]}
        line = "On the record of a Board they sat on, their name, offices and dates stay, by rule. Anywhere else, the entry shows Former member."
        self.assertEqual((said["seats"], said["holder"]), ((1, line), (0, line)))
        self.assertEqual((said["posts"][1], said["topics"][1]), (  # Ruling ADZ.
            "The words stay and show Former member. Tick a post that still identifies them, and its words go. "
            "Words that were put forward for a vote always stay.",
            "The title of a newer Topic can go with its post, unless its question was put forward for a vote. "
            "An older title is in the permanent record and stays."))
        self.assertEqual(removal.kept_boards(self.request), [])

    def test_the_four_lines_are_not_said_to_somebody_who_has_no_such_record(self):
        """Somebody who belongs nowhere reads none of them, before or after."""
        from tests.s015_0021_support import create_test_identity
        requests, offers, member, titles = map(escape, four_lines()[0])
        page = signed_in(self.asker).get(reverse("support_request", args=[self.request.request_uuid]))
        self.assertContains(page, member, count=1)  # A member with nothing else reads this one, and no other of the four.
        for line in (requests, offers, titles):
            self.assertNotContains(page, line)
        nobody = create_test_identity(username="belongs.nowhere")
        request = support.ask_removal(nobody, key=uuid4())
        only = "Your request stays, with its number and its dates, so that INTEVIA can show what it did."
        self.assertEqual(removal_pages.stays(nobody, boards=False, request=request), [only])
        self.assertEqual(removal_pages.stays(nobody, boards=False, done=True, request=request), [only.replace("stays", "was kept")])

    def test_a_title_that_goes_with_its_ticked_post_is_not_said_to_stay(self):
        """A title goes only where the post that opened its Topic is ticked. With one of two ticked, one title still stays."""
        line = four_lines()[0][3]
        topics = [start_topic(self, title) for title in ("The first title", "The second title")]
        posts = [str(topic["post"]) for topic in topics]
        own = reverse("support_request", args=[self.request.request_uuid])
        said = lambda: line in signed_in(self.asker).get(own).content.decode()
        for post in posts:
            removal.open_post(self.privacy, self.request, post)
        self.assertTrue(said(), "A post that is opened and not ticked keeps its title.")
        removal.tick_posts(self.privacy, self.request, posts[:1], shown=posts)
        self.assertTrue(said())
        removal.tick_posts(self.privacy, self.request, posts, shown=posts)
        self.assertFalse(said())
        checks = self.decided()
        self.leave()
        from core import removal_decision
        removal_decision.seen(self.request)
        removal_press.carry_out(self.privacy, self.request, texts=posts, **checks)
        self.assertEqual([title_of(topic) for topic in topics], ["Title removed"] * 2)
        self.assertNotIn(four_lines()[1][3], removal_pages.stays(self.asker, boards=False, done=True, emptied=2, request=self.request))

    def test_a_record_that_could_not_be_read_is_not_said_as_a_fact(self):
        """Each of the four alone. INTEVIA says once that it could not read, and does not say the line."""
        with_the_four_records(self)
        real = removal._count
        for key, line in zip(("requests", "offers", "member", "titles"), four_lines()[0]):
            source = dict(removal.PAGE_PLACES)[key].replace("{request}", str(self.request.pk))
            with self.subTest(key), patch.object(removal, "_count", lambda sql, person: 1 / 0 if sql == source else real(sql, person)):
                lines = removal_pages.stays(self.asker, boards=False, request=self.request)
                self.assertNotIn(line, lines)
                self.assertEqual(lines.count(removal.STAYS_UNREAD[0]), 1)


def four_lines():
    return (["Your other requests to Support stay, with their numbers, their dates and Support's replies.",
             "If a Board offered you a seat and you did not take it, the offer stays with that Board.",
             "A record that you were a member stays with each organisation you have left, without your name.",
             "The title of a Topic you started stays as you wrote it."],
            ["Your other requests to Support were kept, with their numbers, their dates and Support's replies.",
             "If a Board offered you a seat and you did not take it, the offer was kept with that Board.",
             "A record that you were a member was kept with each organisation you have left, without your name.",
             "The title of a Topic you started was kept as you wrote it."])


def start_topic(test, title):
    from src.intevia.services import discussion_posts
    from tests import test_discussion_posts
    args = test_discussion_posts.DiscussionPostTests.board(test, test.organisation, test.asker)
    return discussion_posts.start_topic(**args, thread_uuid=uuid4(), post_uuid=uuid4(), request_uuid=uuid4(), title=title, markdown="Made-up words.")


def title_of(topic):
    from src.intevia.services import discussion
    return discussion._rows("SELECT title FROM public.core_discthread WHERE thread_uuid=%s", [topic["thread"]])[0]["title"]


def with_the_four_records(test):
    earlier = support.ask(test.asker, key=uuid4(), kind="QUESTION", about="Made up", words="Made-up question.")
    with patch.object(support, "may_work", lambda *a: True):
        support.reply(test.privacy, earlier, key=uuid4(), words="Made-up reply.")
    offer = models.BoardSeatOffer.objects.create(
        living_organism=test.organisation, membership=models.OrganismMembership.objects.get(identity=test.asker),
        seat_rule_uuid=uuid4(), seat_id="trustee-3", offered_at=support._now(), declined_at=support._now(), offered_by=test.privacy)
    return earlier, offer, start_topic(test, "A made-up title")


@override_settings(ALLOWED_HOSTS=["testserver"])
class APastTrusteesMembershipTests(TransactionTestCase):
    ready = press.RemovalPressTests.ready
    leave = press.RemovalPressTests.leave

    def test_the_record_that_a_past_trustee_was_a_member_has_no_name_and_their_board_keeps_it(self):
        """Direction 351, the third line. A real seat, a notice, a leaving and a removal: the organisation reads "Former member left",
        and the name is on the Board's own record alone, which the page says above. They took their seat, so no offer is spoken of."""
        from core import board_seats
        from src.intevia.services.clock import database_now
        from tests import test_board_chooses
        self.organisation, self.privacy, _, _, _, _ = test_board_chooses.BoardChoosesTests.open_board_with_a_carried_decision(self)
        for name, stand_in in (("is_privacy_coordinator", lambda identity: identity.pk == self.privacy.pk), ("tell_team", lambda *a, **k: None)):
            patched = patch.object(support, name, stand_in)
            patched.start()
            self.addCleanup(patched.stop)
        board = board_seats._board(self.organisation)
        seat = models.CircleParticipation.objects.filter(circle=board["circle"], seat_id__isnull=False).exclude(
            membership__identity=self.privacy).select_related("membership__identity").order_by("pk").last()
        self.asker, name = seat.membership.identity, "Perpetua Oddfellow"
        models.Identity.objects.filter(pk=self.asker.pk).update(display_name=name)
        with connection.cursor() as cursor:
            cursor.execute("UPDATE public.core_identityresolution SET display_name=%s WHERE identity_id=%s", [name, self.asker.pk])
        self.asker.refresh_from_db()
        models.BoardSeatOffer.objects.create(
            living_organism=self.organisation, membership=seat.membership, seat_rule_uuid=board["rule"].rule_uuid,
            seat_id=seat.seat_id, offered_at=seat.received_at, offered_by=self.privacy)
        self.asker.credential.set_password(press.PASSWORD)
        self.asker.credential.save(update_fields=["password"])
        board_seats.end_seat(self.asker.credential, self.organisation, board, seat.membership_id, "notice", database_now().date())
        self.request = support.ask_removal(self.asker, key=uuid4())
        page = signed_in(self.asker).get(reverse("support_request", args=[self.request.request_uuid]))
        self.assertContains(page, four_lines()[0][2], count=1)
        self.assertNotContains(page, four_lines()[0][1])
        checks = self.ready()
        self.leave()
        removal.decide(self.privacy, self.request, removal.GRANTED)
        press.read_it(self.request)
        removal_press.carry_out(self.privacy, self.request, **checks)
        me = signed_in(self.privacy)
        home = me.get(reverse("organisation_home", args=[self.organisation.organism_id]))
        self.assertNotContains(home, name)
        self.assertContains(home, "Former member")
        self.assertContains(me.get(reverse("circle_page", args=[self.organisation.organism_id, board["circle"].circle_uuid])), name)
        self.assertIn(four_lines()[1][2], removal_pages.stays(self.asker, boards=True, done=True, request=self.request))

    def test_a_past_trustee_keeps_their_name_in_the_boards_vote_on_their_seat(self):
        """Direction 357, point 1 (ruling TL). They took the seat, so the vote to end it still says who it was. Where showing a name
        puts them in danger no name was kept, and the same vote says "Former member"."""
        from core import board_seats
        from src.intevia.services import discussion
        from src.intevia.services.clock import database_now
        from tests import test_board_chooses
        owner, founder, _, _, _, _ = test_board_chooses.BoardChoosesTests.open_board_with_a_carried_decision(self)
        patched = patch.object(support, "tell_team", lambda *a, **k: None)
        patched.start()
        self.addCleanup(patched.stop)
        board, today = board_seats._board(owner), database_now().date()
        seat = models.CircleParticipation.objects.filter(circle=board["circle"], seat_id__isnull=False).exclude(
            membership__identity=founder).select_related("membership__identity").order_by("pk").last()
        person = seat.membership.identity
        named(person, "Perpetua Oddfellow")
        thread = board_seats.ask_board(founder.credential, founder, owner, board, "end", seat.membership_id, last_day=today)
        address = reverse("discussion_topic", args=[owner.organism_id, board["circle"].circle_uuid, thread])
        request, at = support.ask_removal(person, key=uuid4()), support._now()
        with connection.cursor() as cursor:  # The press's own two steps for a name: it is cut, and kept for the Board.
            cursor.execute("DELETE FROM public.core_identityresolution WHERE identity_id=%s", [person.pk])
        models.Identity.objects.filter(pk=person.pk).update(display_name="")
        page = signed_in(founder).get(address)
        self.assertContains(page, "End a trustee&#x27;s seat: Former member")
        self.assertNotContains(page, "Perpetua Oddfellow")
        models.KeptName.objects.create(identity=person, living_organism=owner, name="Perpetua Oddfellow", request=request, at=at)
        page = signed_in(founder).get(address)
        self.assertContains(page, "End a trustee&#x27;s seat: Perpetua Oddfellow")
        self.assertContains(page, "The Board ends Perpetua Oddfellow&#x27;s seat as a trustee")
        self.assertEqual(discussion._rows("SELECT title FROM public.core_discthread WHERE thread_uuid=%s", [thread])[0]["title"],
                         "End a trustee's seat: Perpetua Oddfellow")


def named(person, name):
    models.Identity.objects.filter(pk=person.pk).update(display_name=name)
    with connection.cursor() as cursor:
        cursor.execute("UPDATE public.core_identityresolution SET display_name=%s WHERE identity_id=%s", [name, person.pk])
    person.refresh_from_db()


@override_settings(ALLOWED_HOSTS=["testserver"])
class ANameLeavesAVoteTests(TransactionTestCase):
    ready = press.RemovalPressTests.ready
    leave = press.RemovalPressTests.leave

    def privacy_is(self, person):
        self.privacy = person
        for name, stand_in in (("is_privacy_coordinator", lambda identity: identity.pk == person.pk), ("tell_team", lambda *a, **k: None)):
            patched = patch.object(support, name, stand_in)
            patched.start()
            self.addCleanup(patched.stop)

    def removed(self):
        self.asker.credential.set_password(press.PASSWORD)
        self.asker.credential.save(update_fields=["password"])
        self.request = support.ask_removal(self.asker, key=uuid4())
        self.before = removal_pages.stays(self.asker, boards=False, request=self.request)
        checks = self.ready()
        self.leave()
        removal.decide(self.privacy, self.request, removal.GRANTED)
        press.read_it(self.request)
        removal_press.carry_out(self.privacy, self.request, **checks)
        self.after = removal_pages.stays(self.asker, boards=False, done=True, request=self.request)

    def test_the_name_of_somebody_who_never_took_the_seat_leaves_every_page_of_the_vote(self):
        """Direction 357, point 1 (ruling ABZ1). The Board chooses them, they decline, and they are removed. The Topic, its result, the
        Board's list, the home page and the Board's decisions say "Former member". The stored Topic, its words and every act of the
        vote are what they were, and each fingerprint still holds."""
        from core import board_seats
        from src.intevia.services import discussion
        from tests import cq_settings_support as ballots, test_board_chooses
        name = "Quillon Marchbanks"
        self.organisation, founder, self.asker, member, _, _ = test_board_chooses.BoardChoosesTests.open_board_with_a_carried_decision(self)
        self.privacy_is(founder)
        named(self.asker, name)
        owner, board = self.organisation, board_seats._board(self.organisation)
        circle = board["circle"].circle_uuid
        people = [row.membership.identity for row in models.CircleParticipation.objects.filter(
            circle=board["circle"], seat_id__isnull=False).select_related("membership__identity").order_by("pk")]
        thread = board_seats.ask_board(founder.credential, founder, owner, board, "fill", member.pk, no_term=True)
        scope = dict(credential=founder.credential, organism_uuid=owner.organism_id, circle_uuid=circle, thread_uuid=thread)
        version = discussion._rows("SELECT version_uuid FROM public.discp_posts WHERE thread_uuid=%s", [thread])[0]["version_uuid"]
        result = ballots.settle(scope, ballots.open_motion(scope, version, people), people)
        offer = board_seats.offer_seat(founder, owner, member.pk, decision=str(result["post_uuid"]), no_term=True)
        models.BoardSeatOffer.objects.filter(pk=offer.pk).update(declined_at=support._now())
        pages = ["/", reverse("circle_page", args=[owner.organism_id, circle]),
                 reverse("discussion_topic", args=[owner.organism_id, circle, thread]),
                 reverse("discussion_result", args=[owner.organism_id, circle, thread, result["post_uuid"]])]
        me = signed_in(founder)
        for page in pages:
            self.assertContains(me.get(page), name)
        stored = lambda: [discussion._rows(sql, [thread]) for sql in (
            "SELECT to_jsonb(t)::text AS kept FROM public.core_discthread t WHERE thread_uuid=%s",
            "SELECT to_jsonb(b)::text AS kept FROM public.core_discbody b JOIN public.discp_posts p USING(version_uuid) WHERE p.thread_uuid=%s",
            "SELECT to_jsonb(a)::text AS kept FROM public.core_cqact a WHERE thread_uuid=%s ORDER BY act_uuid",
            "SELECT to_jsonb(s)::text AS kept FROM public.core_boardvotesubject s WHERE thread_uuid=%s")]
        kept = stored()
        self.removed()
        me = signed_in(founder)
        for page in pages:
            with self.subTest(page):
                read = me.get(page)
                self.assertNotContains(read, name)
                self.assertContains(read, "Former member")
        vote = "If a Board voted on giving you a seat, that vote stays with that Board, without your name."
        self.assertIn(vote, self.before)
        self.assertIn(vote.replace("stays", "was kept"), self.after)
        self.assertContains(me.get(pages[2]), "Appoint a trustee: Former member")
        self.assertContains(me.get(pages[2]), "The Board chooses Former member as a trustee, in seat 4 of 4.")
        self.assertContains(me.get(pages[3]), "The Board chooses Former member as a trustee, in seat 4 of 4.")
        self.assertIn("Appoint a trustee: Former member", [row["title"] for row in board_seats.decisions(owner, board, founder)])
        self.assertEqual(stored(), kept)
        self.assertEqual(discussion._rows("""
            SELECT public.discp_body_fingerprint(t.title_key,t.title)=a.payload->>'title_fingerprint' AS title,
                   public.discp_body_fingerprint(b.fingerprint_key,b.markdown)=v.body_fingerprint AS words
              FROM public.core_discthread t JOIN public.core_discpostact a ON a.act_uuid=t.creation_act
              JOIN public.discp_posts p ON p.thread_uuid=t.thread_uuid AND p.post_number=1
              JOIN public.core_discpostversion v ON v.version_uuid=p.version_uuid JOIN public.core_discbody b ON b.version_uuid=v.version_uuid
             WHERE t.thread_uuid=%s""", [thread]), [{"title": True, "words": True}])

    def test_circles_and_offices_stay_on_record_without_the_name(self):
        """Direction 357, point 2. A member of a Circle who was its Coordinator. The Circle's own page names them before and not after."""
        from tests import test_circle_vacancy_episode as vacancy
        from tests.test_law_acts import add_member
        formed, circle = vacancy.form_with_members()
        self.organisation = formed.lo
        self.privacy_is(formed.fx.founder_member.identity)
        self.asker, name = add_member(formed.lo), "Quillon Marchbanks"
        named(self.asker, name)
        place = formed.seat(circle, models.OrganismMembership.objects.get(identity=self.asker))
        line = "Circles you belonged to stay on record, without your name."
        self.assertIn(line, removal_pages.stays(self.asker, boards=False))
        formed.appoint(circle, formed.fx.founder_member, place)
        address = reverse("circle_page", args=[formed.lo.organism_id, circle.circle_uuid])
        self.assertContains(signed_in(self.privacy).get(address), name)
        self.removed()
        self.assertIn("Circles you belonged to and offices you held stay on record, without your name.", self.before)
        self.assertIn("Circles you belonged to and offices you held were kept on record, without your name.", self.after)
        page = signed_in(self.privacy).get(address)
        self.assertNotContains(page, name)
        self.assertContains(page, "Former member")

    def test_a_policy_somebody_wrote_stays_without_their_name(self):
        """Direction 360, point 1 (ruling ACD1). A member wrote a Policy that governs. Its page names them before a removal, and
        "Former member" after it. The Policy itself is what it was."""
        from src.intevia.services import law_acts, library_policy
        from tests import test_law_acts as laws
        name, reference = "Quillon Marchbanks", "keys-" + uuid4().hex
        self.organisation, founder = laws.ordinary_birth()
        self.privacy_is(founder)
        self.asker = laws.add_member(self.organisation)
        named(self.asker, name)
        self.assertEqual([line for line in removal_pages.stays(self.asker, boards=False) if "Policies" in line], [])
        scope = dict(credential=founder.credential, organism_uuid=self.organisation.organism_id)
        version = library_policy.draft_policy(**scope, resource_reference=reference, content="Two people hold the keys.",
                                              authors=[self.asker.identity_id], request_uuid=uuid4())
        library_policy.declare_authorship(credential=self.asker.credential, version_id=version.pk, affirm=True, authors=[self.asker.identity_id],
                                          content_sha256=library_policy._meta(version.pk)["content_sha256"])
        library_policy.publish_policy(**scope, version_id=version.pk, request_uuid=uuid4())
        proposal = law_acts.LawProposal(organism=self.organisation.organism_id, resource=reference, proposal=uuid4(), operation="ADOPT",
                                        intent="ADOPT", law_class="POLICY", version=1)
        self.assertEqual(law_acts.OrganismLawService().adopt_law(laws.command(founder, proposal)).status, "ADOPT")
        address = reverse("organisation_law_version", args=[self.organisation.organism_id, proposal.proposal, 1])
        self.assertContains(signed_in(founder).get(address), name)
        self.removed()
        line = "Policies you wrote stay with their organisation, without your name."
        self.assertIn(line, self.before)
        self.assertIn(line.replace("stay", "were kept", 1), self.after)
        page = signed_in(founder).get(address)
        self.assertNotContains(page, name)
        self.assertContains(page, "Former member")
        self.assertContains(page, "Two people hold the keys.")

    def test_a_policy_somebody_wrote_and_one_they_suggested_are_named_together(self):
        """Direction 360, point 1 (ruling ACD1). A trustee who wrote a Policy signs a change to it, as the Board's page does."""
        from src.intevia.services import policy_proposals
        from tests import test_c500_signature
        fields = test_c500_signature.reviewed(self)
        writer = models.Identity.objects.get(pk=fields["author_ids"][0])
        said = lambda: [line for line in removal_pages.stays(writer, boards=True) if line.startswith("Policies")]
        self.assertEqual(said(), ["Policies you wrote stay with their organisation, without your name."])
        policy_proposals.sign_revision(**fields)
        self.assertEqual(said(), ["Policies you wrote or suggested stay with their organisation, without your name."])


class TheWordsOfTheRecordTests(SimpleTestCase):
    def test_the_line_names_those_alone_that_are_true(self):
        """Rulings ABZ1 and ACD1, and "took, taught or wrote" (direction 369). Courses, Circles and offices in one line, Policies in another, and each names what is true alone."""
        end, policies = " stay on record, without your name.", " stay with their organisation, without your name."
        said = {"courses taught circles offices": ["Courses you enrolled on or were named to teach, Circles you belonged to and offices you held" + end],
                "courses circles offices": ["Courses you enrolled on, Circles you belonged to and offices you held" + end],
                "courses circles": ["Courses you enrolled on and Circles you belonged to" + end], "taught offices": ["Courses you were named to teach and offices you held" + end],
                "circles offices": ["Circles you belonged to and offices you held" + end], "courses": ["Courses you enrolled on" + end],
                "taught": ["Courses you were named to teach" + end], "circles": ["Circles you belonged to" + end], "offices": ["Offices you held" + end],
                "wrote suggested": ["Policies you wrote or suggested" + policies], "wrote": ["Policies you wrote" + policies],
                "suggested": ["Policies you suggested" + policies], "": [],
                "wrote_course": ["Courses you wrote" + end], "courses wrote_course": ["Courses you enrolled on or wrote" + end],
                "taught wrote_course": ["Courses you were named to teach or wrote" + end],
                "courses taught wrote_course": ["Courses you enrolled on, were named to teach or wrote" + end],
                "courses taught wrote_course circles offices": [
                    "Courses you enrolled on, were named to teach or wrote, Circles you belonged to and offices you held" + end],
                "circles wrote": ["Circles you belonged to" + end, "Policies you wrote" + policies]}
        for keys, words in said.items():
            with self.subTest(keys):
                held = {key: int(key in keys.split()) for key in ("courses", "taught", "wrote_course", "circles", "offices", "wrote", "suggested")}
                self.assertEqual(removal_pages.on_record(held), words)

    def test_the_words_of_a_vote_on_a_seat_are_the_ones_its_readers_look_for(self):
        """Direction 357, point 1. If the words of such a vote change and the readers are not told, a removed person's name comes back."""
        from datetime import date
        from core import board_seats
        from src.intevia.services import person_names
        name, forms = "Quillon O'Marchbanks", {}
        for act in ("fill", "end", "renew", "change"):
            title, words = board_seats.subject_words(act, name, 2, 4, last_day=date(2027, 1, 1), term_ends_on=date(2028, 1, 1), was="It ended.")
            form, = [form for form in person_names._SEAT_VOTES if words.startswith(form[1] + name + form[2])]
            self.assertEqual((form[0], form[3] + name), ("renew" if act == "change" else act, title))
            forms[act] = form
        self.assertEqual(len(set(forms.values())), len(person_names._SEAT_VOTES))


class TheAddressOnProductionTests(SimpleTestCase):
    def test_the_address_for_a_complaint_to_intevia_itself_is_given(self):
        """C1-2144. THIS FAILS UNTIL CARMIAN OWEN GIVES THE ADDRESS, and it is meant to: every organisation must give people a way
        to complain to itself, and somebody whose account is closed has no other. Put it in core/removal_decision.py."""
        from core import removal_decision
        self.assertRegex(removal_decision.COMPLAINTS_ADDRESS, r"^[^@\s]+@[^@\s]+\.[^@\s]+$", "Production has no address for a complaint yet (C1-2144).")


class LawsAreNoDocumentsTests(TransactionTestCase):
    def test_somebody_who_entered_a_law_is_not_told_that_a_document_keeps_their_name(self):
        """Return 338, O3. A law is kept as a kind of Library resource. The Privacy Coordinator's report counts the same way.
        A document that they did publish is still counted."""
        from core import policy_add
        from tests import test_law_acts as law
        from tests.test_library_document_picker import _publish
        organisation, person = law.ordinary_birth(offering_choice="FREE")

        def counted():
            return next(row["count"] for row in removal.report(person)["places"] if row["key"] == "documents")
        policy_add.record(person.credential, organisation.organism_id, dict(
            key=uuid4(), title="Opening hours", wording="We open on Saturdays.", family="", agreed_by="BOARD", agreed_on=None), person)
        stays = removal_pages.stays(person, boards=False)
        self.assertNotIn("A Library document you published keeps your name as its author.", stays)
        self.assertIn("Laws you entered in INTEVIA stay with their organisation, without your name.", stays)
        self.assertEqual(counted(), 0)
        _publish(organisation, person, "How we greet people")
        self.assertEqual(counted(), 1)

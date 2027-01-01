"""Check whose application work personal Home may release across offices."""

import re
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import call, patch
from uuid import UUID

from django.db import connection
from django.test import RequestFactory, TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from core import application_office as office
from core.models import LivingOrganism
from src.intevia.services import organism_application_reads as reads
from src.intevia.services import organism_role_service as roles
from tests import test_seed_o24_application_terminal_finality as queue_cases


def request_for(number):
    person = reads.Identity(pk=number, identity_id=UUID(int=number), credential_id=number)
    return SimpleNamespace(user=SimpleNamespace(pk=number), intevia_identity=person)


def address(org, number):
    return reverse("office_application", args=[org, UUID(int=number)])


class WaitingAccessTests(TestCase):
    def source_for(self, at):
        source = office.reader()
        self.enterContext(patch.object(office, "reader", return_value=source))
        self.enterContext(patch.object(reads.OrganismApplicationReader, "_discovery_account"))
        self.enterContext(patch.object(source, "_database_time", return_value=at))
        self.enterContext(patch.object(source, "_coordinator_settings"))
        return source

    def test_queue_work(self):
        """W01. The collection keeps waiting rows and my claims, including overdue ones, but drops holds and others’ claims."""
        at = datetime(2026, 12, 13, 9, tzinfo=timezone.utc)
        org = UUID(int=101)
        first, second = request_for(1), request_for(2)
        source = self.source_for(at)
        self.enterContext(patch.object(source, "read_candidate_offices", return_value=(org,)))
        self.enterContext(patch.object(source, "_require_queue"))
        lookup = self.enterContext(patch.object(LivingOrganism.objects, "using"))
        lookup.return_value.filter.return_value.values_list.return_value.first.return_value = 101
        self.enterContext(patch.object(office, "org_name", return_value="River House"))

        # This fixture supplies the queue exclusions. ApplicationQueueTests.test_queue_work
        # checks withdrawal and decision exclusion against the database.
        applicants = {11: 1, 12: 2, 13: 3, 14: 4}
        claims = {14: 1}
        decided, withdrawn = set(), set()

        def records(owner, viewer, cut, boundary, take):
            self.assertEqual((owner, cut, boundary, take), (101, at, (None, None), 21),
                             "The office must read the first batch at the queue cut.")
            result = []
            for key, applicant in applicants.items():
                if applicant == viewer.int or key in decided or key in withdrawn:
                    continue
                holder = claims.get(key)
                status = "HELD" if key == 14 else "CLAIMED" if holder else "WAITING"
                result.append((UUID(int=key), at, status, False, str(key), bool(holder),
                               holder == viewer.int, False, "Officer", at if holder else None))
            return result

        self.enterContext(patch.object(source, "_queue_records", side_effect=records))

        def work(request, expected):
            rows, error = office.waiting_for_you(request)
            self.assertIsNone(error, "The queue read should complete.")
            self.assertEqual([row["url"] for row in rows], [address(org, n) for n in expected],
                             "Only open work belonging to this reader should remain.")
            return rows

        work(first, [12, 13])
        work(second, [11, 13])
        claims[13] = 2
        work(first, [12])
        mine = work(second, [13, 11])
        self.assertIn("Overdue since", mine[0]["waiting"], "Equality with the deadline is overdue.")
        claims[12] = 1
        self.assertIn("Claimed by you", work(first, [12])[0]["waiting"],
                      "The first officer must retain their own claim.")
        decided.add(13)
        work(second, [11])
        withdrawn.add(11)
        work(second, [])

    def test_office_authority(self):
        """W02. The collection drops an office’s buffered rows when its second access check refuses the reader."""
        at = datetime(2026, 12, 13, 9, tzinfo=timezone.utc)
        request = request_for(1)
        source = self.source_for(at)
        roles_query = self.enterContext(patch.object(reads.ContextualRoleAssignment.objects, "using"))
        request.user.pk = 2
        self.assertEqual(office.waiting_for_you(request), ([], None),
                         "An account mismatch must disclose no office.")
        self.assertFalse(roles_query.called, "Account binding must precede office discovery.")
        request.user.pk = 1
        source._discovery_account.side_effect = reads.S015ApplicationRefused("Registration lost.")
        self.assertEqual(office.waiting_for_you(request), ([], None),
                         "An unregistered reader must not discover offices.")
        self.assertFalse(roles_query.called, "Registration must precede office discovery.")
        source._discovery_account.side_effect = None
        self.enterContext(patch.object(reads, "_identity_states")).return_value.first.return_value = (
            reads.Identity.AccessState.ACTIVE)
        self.enterContext(patch.object(roles, "assignment_in_effect", side_effect=lambda row, *a, **kw: row.live))
        # No Board, directory or selected organisation on the request.
        seats = []
        for n in range(1, 8):
            seats.append(SimpleNamespace(
                owner=n, live=n != 7, membership__identity__identity_id=UUID(int=2 if n == 6 else 1),
                membership__state="ACTIVE" if n != 5 else "INACTIVE",
                role_definition__code="COORDINATOR" if n != 4 else "MEMBER",
                role_definition__scope="CIRCLE" if n == 3 else "LIVING_ORGANISM",
                membership__living_organism_id=n,
            ))

        def matching(*work, **criteria):
            found = [s for s in seats if all(getattr(s, k) == v for k, v in criteria.items())]
            if "membership__living_organism_id" in criteria:
                return found
            query = SimpleNamespace()
            query.order_by = lambda: query
            query.values_list = lambda *fields: query
            query.distinct = lambda: [(s.owner, UUID(int=s.owner)) for s in found]
            return query

        roles_query.return_value.filter.side_effect = matching
        valid, lost = UUID(int=1), UUID(int=2)
        self.enterContext(patch.object(office, "org_name", side_effect=lambda org: f"Office {org.int}"))
        events = []

        def check(org, person):
            events.append(("check", org))
            if org == lost and ("read", org) in events:
                raise reads.S015ApplicationRefused("Office expired.")

        def page(org, person, **kwargs):
            events.append(("read", org))
            name = reads.QueueName("RESOLVED", f"Person {org.int}")
            item = reads.QueuedApplication(UUID(int=10), at, "WAITING", name, None, False, None, False)
            return reads.ApplicationQueuePage((item,), None)

        source._coordinator_settings.side_effect = check
        self.enterContext(patch.object(source, "read_application_queue", side_effect=page))
        with self.assertLogs(office.actions.log, level="WARNING") as log:
            rows, error = office.waiting_for_you(request)
        self.assertEqual(events, [(action, org) for org in (valid, lost) for action in ("check", "read", "check")],
                         "Only current offices may be read and each needs both access checks.")
        self.assertIsNone(error, "An expired office must disappear quietly.")
        self.assertEqual([r["url"] for r in rows], [address(valid, 10)],
                         "A refused office must lose even the rows already buffered.")
        for private in ("Office 2", "Person 2", str(lost)):
            self.assertNotIn(private, repr((rows, log.output)), "Private office details must not escape.")

    def test_pages_and_order(self):
        """W03. Paged cases retain exact deadline order, stable ties, unique links and safe name and label fallbacks."""
        at = datetime(2026, 12, 13, 9, tzinfo=timezone.utc)
        source = self.source_for(at)
        request = request_for(1)
        org, other = UUID(int=102), UUID(int=101)
        self.enterContext(patch.object(source, "read_candidate_offices", return_value=(org, other)))
        labels = self.enterContext(patch.object(office.LOFoundingContentVersion.objects, "filter"))
        labels.return_value.values_list.return_value.first.side_effect = [None, "alder"]
        soon = at + timedelta(minutes=1)
        later = soon + timedelta(seconds=1)

        def item(n, due=None, name=None, submitted=at):
            status = "CLAIMED" if due or n == 20 else "WAITING"
            mine = status == "CLAIMED"
            return reads.QueuedApplication(UUID(int=n), submitted, status, name or reads.QueueName("RESOLVED", str(n)),
                                           reads.QueueName("RESOLVED", "Me") if mine else None, mine, due, False)

        batch = [item(1, later), item(21, soon), item(3, name=reads.QueueName("SEVERED", None)),
                 item(4, name=reads.QueueName("NO_RESOLUTION", None))]
        batch.extend(item(n) for n in range(5, 21))
        pages = self.enterContext(patch.object(source, "read_application_queue", side_effect=[
            reads.ApplicationQueuePage(tuple(batch), UUID(int=20)),
            reads.ApplicationQueuePage((item(20), item(2, soon)), None),
            reads.ApplicationQueuePage((item(22, soon, submitted=at - timedelta(minutes=1)), item(23, soon)), None),
        ]))
        rows, error = office.waiting_for_you(request)
        self.assertIsNone(error, "All pages should have been available.")
        self.assertEqual(pages.call_args_list, [
            call(o, request.intevia_identity, after=c, limit=20)
            for o, c in ((org, None), (org, UUID(int=20)), (other, None))
        ], "The cursor must follow the last case and reset for the next office.")
        expected = [address(other, 22), address(other, 23)] + [
            address(org, n) for n in (2, 21, 1, *range(3, 21))]
        self.assertEqual([r["url"] for r in rows], expected,
                         "Compare exact instants before stable ties and count each office case once.")
        self.assertEqual([r["title"] for r in rows[5:7]], ["Former member", "Name unavailable"],
                         "A removed person reads as every page names them, and an unresolved name stays unavailable.")
        self.assertEqual(rows[-1]["organisation"], "Organisation name unavailable",
                         "An absent label must not expose a key.")
        self.assertIn("Applied", rows[-1]["waiting"], "An undated claim has no inferred deadline.")


class WaitingDatabaseTests(queue_cases._ApplicationReaderCase):
    def test_office_read(self):
        """W07. Only the responsible Coordinator sees the waiting case and two Home reads leave receipts intact."""
        from core import home_discussions
        from core.models import OrganismMembership
        from src.intevia.services import application_notices
        from tests.test_law_acts import ordinary_birth

        # A registered plain member, admitted by the real route (claim, then accept), so that the
        # registration check passes and only the office comparison decides (C1-929 run c929e1).
        member = self._new_person()
        admitted = self.service.submit_application(self._submission(member)).application_uuid
        self._claim(admitted)
        self._decide(admitted, "ACCEPT")
        other, outsider = ordinary_birth()
        org = self.owner.organism_id
        self.assertTrue(OrganismMembership.objects.filter(
            identity=member, living_organism=self.owner, state="ACTIVE").exists(),
            "The member control needs active membership in the receiving organisation.")

        def request_for_person(person):
            request = RequestFactory().get(reverse("shell"))
            request.user = person.credential
            request.intevia_identity = person
            self.assertEqual(office.entry.access_status(request), 200,
                             "Every reader must pass registration before the office comparison.")
            return request

        lead = request_for_person(self.founder)
        plain = request_for_person(member)
        foreign = request_for_person(outsider)
        self.assertIn(other.organism_id, self.reader.read_candidate_offices(outsider),
                      "The other Coordinator must have a real office elsewhere.")
        self.assertEqual((self.reader.read_candidate_offices(self.founder, with_open_work=True),
                          self.reader.read_candidate_offices(outsider, with_open_work=True)), ((org,), ()),
                         "Home reads the queue of an office only where somebody else's application is open.")
        self.assertEqual(office.waiting_for_you(plain), ([], None),
                         "Membership alone must not disclose application work.")
        self.assertEqual(office.waiting_for_you(foreign), ([], None),
                         "An office elsewhere must not disclose this organisation's work.")

        def receipts():
            return application_notices.read_notices(lead.user)

        before = receipts()
        self.assertTrue(any(n.application_uuid == self.key and n.kind == "NEW_APPLICATION" for n in before),
                        "A delivered receipt for this case must exist before Home is read.")
        expected = reverse("office_application", args=[org, self.key])
        with CaptureQueriesContext(connection) as queries:
            rows, failure = office.waiting_for_you(lead)
            self.assertIsNone(failure, "The receiving office must be readable.")
            self.assertEqual([row["url"] for row in rows], [expected],
                             "The receiving Coordinator must see exactly the submitted case.")
            for visit in (1, 2):
                cards = home_discussions.home_cards(lead)
                self.assertIsNone(cards["applications_failure"], "Home must complete the office read.")
                self.assertEqual([g["items"] for g in cards["waiting"] if g.get("applications")], [rows],
                                 f"Home visit {visit} must still show exactly the same case.")
                self.assertEqual(receipts(), before, f"Home visit {visit} must leave delivered notices unchanged.")
        self.assertTrue(queries.captured_queries, "The write check must observe real database reads.")
        # A write is a statement that begins with a writing verb (or a CTE that writes); words such as
        # 'DELETE' inside a read's literal or a FOR UPDATE lock are not writes (C1-929 run c929e2).
        writes = re.compile(r"^\s*(?:WITH\b.*\b(?:INSERT|UPDATE|DELETE)\b|INSERT|UPDATE|DELETE|MERGE|TRUNCATE|CALL)\b",
                            re.I | re.S)
        written = [q["sql"][:300] for q in queries if writes.search(q["sql"])]
        self.assertEqual(written, [], "Reading the office and Home must not write records or reserve a notice.")

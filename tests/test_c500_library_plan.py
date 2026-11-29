"""Evaluate the publication without minting a version or consuming the vote result."""
from uuid import uuid4

from django.db import IntegrityError, transaction
from django.test import TransactionTestCase

from core.models import Identity, LibraryResourceVersion
from src.intevia.services import cq, discussion, library_policy
from tests.test_c500_pair_clarity import initiated


def opened(case):
    fields, scope = initiated(case, clarity=False)
    cq.mark_prepared(**scope, request_uuid=uuid4())
    ballot, = discussion._rows("""SELECT act_uuid FROM public.core_cqact
        WHERE thread_uuid=%s AND operation='OPEN_VOTE'""", [scope["thread_uuid"]])
    actor = Identity.objects.get(credential=fields["credential"])
    return fields, ballot["act_uuid"], actor


def projection(ballot, result, actor, *, own=None, epoch=None):
    row, = discussion._rows("""SELECT public.c500_library_plan(%s,%s,%s,%s,
        public.intevia_clock_statement(),public.intevia_clock_statement(),%s) AS plan""",
        [ballot, result, actor.pk, actor.access_epoch if epoch is None else epoch, own])
    return row["plan"]


class LibraryPlanTests(TransactionTestCase):
    def test_repeatable_projection_and_colliding_request(self):
        fields, ballot, actor = opened(self)
        key = uuid4()
        count = LibraryResourceVersion.objects.count()
        predicted = projection(ballot, key, actor)
        self.assertEqual(predicted, projection(ballot, key, actor))
        self.assertEqual(predicted.get("predecessor"), fields["head"], predicted)
        self.assertEqual(predicted["ordinal"], 2)
        self.assertEqual(predicted["permission"], str(key))
        self.assertEqual(predicted["result_authority"]["reference"], str(key))
        existing, = discussion._rows("SELECT request_uuid FROM public.core_libpolicyversion WHERE version_id=%s",
                                     [fields["head"]])
        collision = projection(ballot, existing["request_uuid"], actor)
        self.assertEqual(collision.get("row"), "04", collision)
        self.assertEqual(projection(ballot, key, actor, own=fields["head"])["row"], "06")
        with self.assertRaisesMessage(IntegrityError, "CQ_COMPLETE"), transaction.atomic():
            projection(ballot, key, actor, epoch=actor.access_epoch+1)
        self.assertEqual(LibraryResourceVersion.objects.count(), count)

    def test_real_intervening_draft_prevents_mint(self):
        fields, ballot, actor = opened(self)
        first = LibraryResourceVersion.objects.select_related("resource").get(pk=fields["head"])
        draft = library_policy.draft_policy(credential=actor.credential, organism_uuid=fields["organism_uuid"],
            resource_reference=first.resource.resource_id, content="A competing, unadopted draft.",
            authors=[actor.identity_id], predecessor_version_id=first.pk, request_uuid=uuid4())
        predicted = projection(ballot, uuid4(), actor)
        self.assertEqual(predicted.get("row"), "03", predicted)
        first.resource.refresh_from_db()
        self.assertEqual(first.resource.current_version_id, draft.pk)

"""Personal assertions stay bound to the reviewed basis, complete roster and exact bytes."""
from hashlib import sha256
from uuid import uuid4

from django.db import IntegrityError, connection, transaction
from django.test import TransactionTestCase

from core.models import Circle, LibraryResourceVersion
from src.intevia.services import discussion, policy_proposals
from tests import cq_authority_support as seats
from tests.office_record_support import a1_adopt_policy
from tests.test_board_discussion_audience import topic_at
from tests.test_policy_revision_pages import board_result
from tests.test_uc2_pages import activate_trustees


def reviewed(case, *, prepared_board=None):
    owner, writer, version, binding, _, _, _ = board_result(case, prepared_board=prepared_board)
    board = Circle.objects.get(parent_organism=owner, kind="GOVERNANCE")
    return dict(credential=writer.credential, organism_uuid=owner.organism_id,
                circle_uuid=board.circle_uuid, binding=binding, head=version.pk, text_basis=version.pk,
                origin_kind="POLICY", request_uuid=uuid4(), wording="[#approval] The Board approves repairs.",
                author_ids=[writer.pk], affirm=True)


class SignatureTests(TransactionTestCase):
    def test_exact_signature_replay_without_a_library_version(self):
        fields = reviewed(self)
        before = LibraryResourceVersion.objects.count()
        receipt = policy_proposals.sign_revision(**fields)
        self.assertEqual(policy_proposals.sign_revision(**fields), receipt)
        row, = discussion._rows("SELECT * FROM public.core_heldpolicyproposal WHERE request_uuid=%s", [receipt])
        self.assertEqual(row["content_sha256"], sha256(fields["wording"].encode()).hexdigest())
        self.assertEqual(row["declaration"], policy_proposals.DECLARATION)
        self.assertEqual(row["author_ids"], fields["author_ids"])
        self.assertEqual(LibraryResourceVersion.objects.count(), before)
        with self.assertRaises(policy_proposals.ProposalRefused):
            policy_proposals.sign_revision(**(fields | {"wording": fields["wording"] + "!"}))

    def test_unchecked_or_incomplete_roster_records_nothing(self):
        fields = reviewed(self)
        with self.assertRaisesMessage(policy_proposals.ProposalRefused, "confirm your declaration"):
            policy_proposals.sign_revision(**(fields | {"affirm": False}))
        with self.assertRaisesMessage(policy_proposals.ProposalRefused, "contributors"):
            policy_proposals.sign_revision(**(fields | {"author_ids": []}))
        self.assertFalse(discussion._rows("SELECT 1 FROM public.core_heldpolicyproposal WHERE request_uuid=%s",
                                          [fields["request_uuid"]]))

    def test_signing_checks_the_origin_category_for_this_trustee(self):
        """A Board seat admits Discussion. A private origin also requires its office."""
        owner, scope, trustees, board = seats.ordinary(3, board=True)
        founder, coordinator = trustees[:2]
        version, binding, _ = a1_adopt_policy(
            owner, founder, "repairs-" + uuid4().hex, "[#approval] The Board approves repairs."
        )
        # The person seated acts for the Board once they are its Chair, not before (ruling XC3).
        seats.appoint_board_chairs(owner, founder, coordinator)
        activate_trustees(scope, board)
        seats.appoint_board_coordinator(owner, board, founder, coordinator)
        _, _, ordinary = topic_at(owner, board, coordinator, kind="SUGGESTION")
        from tests.discussion_support import private_category
        from src.intevia.services import discussion_posts
        place = dict(credential=coordinator.credential, organism_uuid=owner.organism_id, circle_uuid=board.circle_uuid)
        private = discussion_posts.start_topic(**place, category_uuid=private_category(place), thread_uuid=uuid4(),
            post_uuid=uuid4(), request_uuid=uuid4(), topic_type="SUGGESTION", title="Repairs", markdown="Repair.")
        fields = dict(
            organism_uuid=owner.organism_id, circle_uuid=board.circle_uuid,
            binding=binding, head=version.pk, text_basis=version.pk, origin_kind="LIVE_PAYMENT",
            wording="The Board approves repairs when the office is vacant.", affirm=True,
        )
        receipt = policy_proposals.sign_revision(
            **fields, credential=founder.credential, author_ids=[founder.pk],
            origin_thread=ordinary["thread"], request_uuid=uuid4(),
        )
        private_receipt = uuid4()
        self.assertEqual(policy_proposals.sign_revision(
            **fields, credential=coordinator.credential, author_ids=sorted([founder.pk, coordinator.pk]),
            origin_thread=private["thread"], request_uuid=private_receipt,
        ), private_receipt)

        # Repeat the ordinary trustee's valid insert against the private origin.
        # Using the stored row exercises the trigger itself, below the page and service.
        refused = uuid4()
        with self.assertRaisesMessage(IntegrityError, "C500_UNAVAILABLE"):
            with transaction.atomic(), connection.cursor() as cursor:
                cursor.execute("""
                    INSERT INTO public.core_heldpolicyproposal
                    SELECT (jsonb_populate_record(h, jsonb_build_object(
                        'request_uuid', %s::uuid, 'origin_thread', %s::uuid))).*
                    FROM public.core_heldpolicyproposal h WHERE h.request_uuid=%s
                """, [refused, private["thread"], receipt])
        self.assertFalse(discussion._rows(
            "SELECT 1 FROM public.core_heldpolicyproposal WHERE request_uuid=%s", [refused]
        ))

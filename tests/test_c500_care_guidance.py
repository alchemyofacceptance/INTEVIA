"""A CARE reply requires its real evidence, and leaves one matching Discussion and ILC record."""

from functools import partial
from uuid import uuid4

from django.db import IntegrityError, connection, transaction
from django.test import TransactionTestCase

from core.models import Circle, Identity
from src.intevia.services import (
    care_discussion,
    cq,
    discussion,
    discussion_posts,
    policy_proposals,
)
from tests import test_cq_clarity as clarity
from tests.test_policy_revision_pages import board_result


def started_from_decision(case):
    owner, trustee, version, binding, _, _, decision = board_result(case)
    board = Circle.objects.get(parent_organism=owner, kind="GOVERNANCE")
    (origin,) = discussion._rows("SELECT thread_uuid FROM public.core_cqact WHERE act_uuid=%s", [decision])
    scope = {
        "organism_uuid": owner.organism_id,
        "circle_uuid": board.circle_uuid,
        "credential": trustee.credential,
    }
    cause = uuid4()
    source = start_before_delivery(
        **scope,
        title="Consider the repair rule",
        binding=binding,
        head=version.pk,
        text_basis=version.pk,
        origin_kind="RESULT",
        origin_result=decision,
        origin_thread=origin["thread_uuid"],
        request_uuid=cause,
        wording="[#approval] Two quotations.",
        author_ids=[trustee.pk],
        affirm=True,
    )
    return (
        scope,
        source,
        {"kind": "POLICY_SUGGESTED", "cause_uuid": cause, "thread_uuid": origin["thread_uuid"]},
    )


def footprint():
    (row,) = discussion._rows(
        """SELECT (SELECT count(*) FROM public.core_c500guidance) AS receipts,
        (SELECT count(*) FROM public.core_discpostact) AS acts,(SELECT count(*) FROM public.core_discpost) AS posts,
        (SELECT count(*) FROM public.core_discpostversion) AS versions,(SELECT count(*) FROM public.core_discbody) AS bodies,
        (SELECT count(*) FROM public.core_livingorganismevent) AS events,(SELECT count(*) FROM public.core_cqact) AS votes""",
        [],
    )
    return row


class GuidanceTests(TransactionTestCase):
    ISOLATION_FULL_CAPTURE = True

    def test_real_proposal_yields_one_native_reply_with_its_composed_event(self):
        scope, source, cause = started_from_decision(self)
        before = footprint()
        discussion_posts.read_thread(**scope, thread_uuid=source)
        discussion_posts.read_thread(**scope, thread_uuid=cause["thread_uuid"])
        self.assertEqual(footprint(), before)
        receipt = care_discussion.record_guidance(**cause)
        delivered = footprint()
        self.assertEqual(
            {k: delivered[k] - v for k, v in before.items()},
            {"receipts": 1, "acts": 1, "posts": 1, "versions": 1, "bodies": 1, "events": 1, "votes": 0},
        )
        (row,) = discussion._rows(
            """SELECT g.cause,g.thread_uuid,g.cause_at,g.recorded_at,v.version_number,
          h.signed_at,p.author_id,e.composer_identity_id,e.enterer_identity_id,e.actor_state,e.actor_id,
          e.entry_mode,e.composing_rule_reference,e.action,
          g.execution_xid=a.execution_xid AS same_tx,i.canonical_username
          FROM public.core_c500guidance g JOIN public.core_heldpolicyproposal h ON h.request_uuid=g.cause
          JOIN public.core_discpostact a ON a.act_uuid=g.receipt JOIN public.core_discpost p ON p.creation_act=g.receipt
          JOIN public.core_discpostversion v ON v.post_uuid=p.post_uuid JOIN public.core_identity i ON i.id=p.author_id
          JOIN public.core_livingorganismevent e ON e.event_uuid=g.receipt WHERE g.receipt=%s""",
            [receipt],
        )
        self.assertEqual(
            (row["cause"], row["thread_uuid"], row["version_number"]),
            (cause["cause_uuid"], cause["thread_uuid"], 1),
        )
        self.assertTrue(row["same_tx"])
        self.assertLessEqual(row["signed_at"], row["cause_at"])
        self.assertLessEqual(row["cause_at"], row["recorded_at"])
        self.assertEqual(
            (row["canonical_username"], row["composer_identity_id"], row["enterer_identity_id"]),
            ("care", row["author_id"], row["author_id"]),
        )
        self.assertEqual(
            (
                row["action"],
                row["entry_mode"],
                row["actor_state"],
                row["actor_id"],
                row["composing_rule_reference"],
            ),
            ("RECORD_DISCUSSION_POST", "COMPOSED", "NONE", None, "C1-500:CARE:GUIDANCE"),
        )
        posts = discussion_posts.read_thread(**scope, thread_uuid=cause["thread_uuid"])["posts"]
        self.assertTrue(
            any(
                post.get("author_name") == "CARE"
                and post["markdown"] == "A Policy revision was suggested following this decision."
                for post in posts
            )
        )
        self.assertEqual(care_discussion.record_guidance(**cause), receipt)
        self.assertEqual(footprint(), delivered)

    def test_genuine_cause_cannot_be_redirected_to_another_topic(self):
        scope, _, cause = started_from_decision(self)
        other, _, _ = clarity.CQClarityTests.topic(self, scope, markdown="A second repair question.")
        before = footprint()
        with self.assertRaisesMessage(IntegrityError, "C500_GUIDANCE_SOURCE"):
            care_discussion.record_guidance(**(cause | {"thread_uuid": other["thread_uuid"]}))
        self.assertEqual(footprint(), before)

    def test_unknown_cause_type_and_reserved_account_commands_are_refused(self):
        scope, _, cause = started_from_decision(self)
        before = footprint()
        for change, code in [
            ({"cause_uuid": uuid4()}, "C500_GUIDANCE_SOURCE"),
            ({"kind": "VOTE"}, "C500_GUIDANCE_INPUT"),
        ]:
            with self.subTest(change=change), self.assertRaisesMessage(IntegrityError, code):
                care_discussion.record_guidance(**(cause | change))
        system = Identity.objects.get(identity_id="b79c7d99-67b3-4dd0-8ab7-ee1328d1e183")
        thread = cause["thread_uuid"]
        human = discussion_posts.read_thread(**scope, thread_uuid=thread)
        (target,) = discussion._rows(
            "SELECT post_uuid,version_uuid FROM public.discp_posts WHERE thread_uuid=%s AND post_number=1",
            [thread],
        )
        coords = scope | {
            "credential": system.credential,
            "thread_uuid": thread,
            "category_uuid": human["topic"]["category_uuid"],
        }
        commands = [
            partial(
                discussion_posts.reply,
                **coords,
                post_uuid=uuid4(),
                request_uuid=uuid4(),
                markdown="Human wording.",
            ),
            partial(
                discussion_posts.edit_post,
                **coords,
                post_uuid=target["post_uuid"],
                predecessor=target["version_uuid"],
                request_uuid=uuid4(),
                markdown="Replacement words.",
            ),
            partial(
                cq.answer,
                **(scope | {"credential": system.credential}),
                thread_uuid=thread,
                request_uuid=uuid4(),
                ballot_uuid=uuid4(),
                choice="QUALIFIED",
            ),
        ]
        for command in commands:
            with self.subTest(command=command.func.__name__), self.assertRaises((PermissionError, ValueError)):
                command()
        self.assertEqual(footprint(), before)

    def test_effective_notice_requires_its_own_applied_binding(self):
        from src.intevia.services import cq_reads
        from tests.test_c500_mandates import read_mandate
        from tests.test_c500_policy_settlement import policy_trial, settle

        scope, source, cause = started_from_decision(self)
        instrument = scope | {"thread_uuid": source}
        (opening,) = discussion._rows(
            "SELECT version_uuid FROM public.discp_posts WHERE thread_uuid=%s AND post_number=1", [source]
        )
        with self.assertRaisesMessage(IntegrityError, "C500_GUIDANCE_SOURCE"):
            care_discussion.record_guidance(**(cause | {"kind": "POLICY_IN_FORCE"}))
        cq.put_forward(
            **instrument,
            request_uuid=uuid4(),
            version_uuid=opening["version_uuid"],
            attachment=read_mandate(instrument),
        )
        cq.mark_prepared(**instrument, request_uuid=uuid4())
        ballot = cq_reads.vote_status(**instrument)["ballot"]
        electors = discussion._rows(
            "SELECT person FROM public.cq_ballot_entries(%s,public.intevia_clock_statement()) ORDER BY person",
            [ballot],
        )
        with policy_trial():
            for voter in electors:
                cq.answer(
                    **(instrument | {"credential": Identity.objects.get(pk=voter["person"]).credential}),
                    request_uuid=uuid4(),
                    choice="QUALIFIED",
                    ballot_uuid=ballot,
                )
        (decision,) = settle(instrument)
        self.assertEqual(decision["facts"]["disposition"], "APPLIED")
        event = cause | {"kind": "POLICY_IN_FORCE", "cause_uuid": decision["act_uuid"]}
        receipt = care_discussion.record_guidance(**event)
        (row,) = discussion._rows(
            """SELECT binding.binding_uuid,body.markdown FROM public.core_c500guidance g
              JOIN public.core_organismlawbinding binding ON binding.binding_uuid=g.cause
              JOIN public.core_discbody body ON body.version_uuid=g.receipt WHERE g.receipt=%s""",
            [receipt],
        )
        self.assertEqual(row["binding_uuid"], decision["act_uuid"])
        self.assertEqual(
            row["markdown"], "The Policy revision suggested following this decision has been adopted."
        )
        self.assertEqual(care_discussion.record_guidance(**event), receipt)

    def test_simultaneous_delivery_has_one_receipt_and_one_post(self):
        _, _, cause = started_from_decision(self)
        command = partial(care_discussion.record_guidance, **cause)
        before = footprint()
        saved, contender = clarity.CQClarityTests.contended_commands(self, command, command)
        self.assertEqual(contender.result(timeout=15), saved)
        self.assertEqual(footprint()["receipts"], before["receipts"] + 1)
        self.assertEqual(footprint()["posts"], before["posts"] + 1)

    def test_missing_native_body_rolls_back_the_guidance_and_retries_once(self):
        _, _, cause = started_from_decision(self)
        before = footprint()
        with connection.cursor() as cursor:
            cursor.execute("""CREATE FUNCTION pg_temp.c500_skip_body() RETURNS trigger LANGUAGE plpgsql AS $$
                BEGIN RETURN NULL; END $$""")
            cursor.execute("""CREATE TRIGGER zzz_c500_skip_body BEFORE INSERT ON public.core_discbody
                FOR EACH ROW EXECUTE FUNCTION pg_temp.c500_skip_body()""")
        try:
            with self.assertRaises(IntegrityError) as refused:
                care_discussion.record_guidance(**cause)
            self.assertIn(
                refused.exception.__cause__.diag.message_primary, ("DISC_COMPLETE", "C500_GUIDANCE_PAIR")
            )
        finally:
            with connection.cursor() as cursor:
                cursor.execute("DROP TRIGGER zzz_c500_skip_body ON public.core_discbody")
                cursor.execute("DROP FUNCTION pg_temp.c500_skip_body()")
        self.assertEqual(footprint(), before)
        saved = care_discussion.record_guidance(**cause)
        self.assertEqual(care_discussion.record_guidance(**cause), saved)
        self.assertEqual(footprint()["events"], before["events"] + 1)

    def test_native_authority_is_only_for_the_complete_care_reply(self):
        import json

        scope, _, cause = started_from_decision(self)
        human = scope["credential"].intevia_identity
        with transaction.atomic():
            receipt = care_discussion.record_guidance(**cause)
            (row,) = discussion._rows(
                """SELECT payload,author,body FROM public.c500_guidance_reply WHERE receipt=%s""", [receipt]
            )

            def source(args, actor):
                (answer,) = discussion._rows(
                    "SELECT public.c500_guidance_source(%s::jsonb,%s) AS authority", [json.dumps(args), actor]
                )
                return answer["authority"]

            self.assertEqual(source(row["payload"], row["author"])["cause"], str(cause["cause_uuid"]))
            self.assertIsNone(source(row["payload"], human.pk))
            for change in (
                {"operation": "EDIT"},
                {"operation": "ANSWER"},
                {"body_fingerprint": "0" * 64},
                {"quote": str(uuid4())},
            ):
                with self.subTest(change=change):
                    self.assertIsNone(source(row["payload"] | change, row["author"]))
            with self.assertRaisesMessage(IntegrityError, "DISC_UNAVAILABLE"), transaction.atomic():
                discussion._rows(
                    """SELECT public.discp_execute(%s::jsonb,%s,%s,%s,public.intevia_clock_statement())""",
                    [json.dumps(row["payload"]), row["body"], human.pk, human.access_epoch],
                )
        (row,) = discussion._rows(
            "SELECT public.c500_guidance_principal(%s,%s) AS allowed", [receipt, row["author"]]
        )
        self.assertFalse(row["allowed"], "A committed receipt must not grant another write.")

    def test_off_and_closed_destinations_do_not_receive_guidance(self):
        from src.intevia.services.care_assistance import set_assistance

        scope, _, cause = started_from_decision(self)
        coords = scope | {"thread_uuid": cause["thread_uuid"]}
        category = discussion_posts.read_thread(**coords)["topic"]["category_uuid"]
        (opening,) = discussion._rows(
            "SELECT author_id FROM public.discp_posts WHERE thread_uuid=%s AND post_number=1",
            [cause["thread_uuid"]],
        )
        # The fixture's Board Coordinator opened the payment, while the founder signed the revision.
        moderator = coords | {"credential": Identity.objects.get(pk=opening["author_id"]).credential}
        discussion_posts.moderate_thread(
            **moderator, category_uuid=category, operation="CLOSE", request_uuid=uuid4()
        )
        before = footprint()
        with self.assertRaisesMessage(IntegrityError, "C500_GUIDANCE_SOURCE"):
            care_discussion.record_guidance(**cause)
        self.assertEqual(footprint(), before)
        discussion_posts.moderate_thread(
            **moderator, category_uuid=category, operation="REOPEN", request_uuid=uuid4()
        )
        # Use a fresh unmoderated cause so the restored Topic cannot mask the independent Off control.
        scope, _, cause = started_from_decision(self)
        set_assistance(
            credential=scope["credential"], organism_uuid=scope["organism_uuid"],
            request_uuid=uuid4(), enabled=False, predecessor=None,
        )

        before = footprint()
        with self.assertRaisesMessage(IntegrityError, "C500_GUIDANCE_SOURCE"):
            care_discussion.record_guidance(**cause)
        self.assertEqual(footprint(), before)

    def test_care_cannot_answer_an_open_ballot_even_after_a_guidance_receipt(self):
        from src.intevia.services import cq_reads
        from tests.test_c500_mandates import read_mandate

        scope, proposal, cause = started_from_decision(self)
        care_discussion.record_guidance(**cause)
        journey = scope | {"thread_uuid": proposal}
        (opening,) = discussion._rows(
            "SELECT version_uuid FROM public.discp_posts WHERE thread_uuid=%s AND post_number=1",
            [proposal],
        )
        cq.put_forward(
            **journey,
            request_uuid=uuid4(),
            version_uuid=opening["version_uuid"],
            attachment=read_mandate(journey),
        )
        cq.mark_prepared(**journey, request_uuid=uuid4())
        ballot = cq_reads.vote_status(**journey)["ballot"]
        reserved = Identity.objects.get(identity_id="b79c7d99-67b3-4dd0-8ab7-ee1328d1e183")
        electors = discussion._rows(
            "SELECT person FROM public.cq_ballot_entries(%s,public.intevia_clock_statement())", [ballot]
        )
        voter = scope["credential"].intevia_identity
        self.assertIn(voter.pk, [entry["person"] for entry in electors])
        self.assertNotIn(reserved.pk, [entry["person"] for entry in electors])
        before = footprint()
        with self.assertRaises((PermissionError, ValueError)):
            cq.answer(
                **(journey | {"credential": reserved.credential}),
                request_uuid=uuid4(),
                choice="QUALIFIED",
                ballot_uuid=ballot,
            )
        self.assertEqual(footprint(), before)
        cq.answer(**journey, request_uuid=uuid4(), choice="QUALIFIED", ballot_uuid=ballot)
        self.assertEqual(footprint()["votes"], before["votes"] + 1)

    def test_committed_receipt_survives_mutation_and_populated_reversal(self):
        from importlib import import_module

        _, _, cause = started_from_decision(self)
        receipt = care_discussion.record_guidance(**cause)
        before = footprint()
        for operation in (
            "UPDATE public.core_c500guidance SET cause=cause",
            "DELETE FROM public.core_c500guidance",
        ):
            with (
                self.subTest(operation=operation),
                self.assertRaises(IntegrityError) as refused,
                transaction.atomic(),
                connection.cursor() as cursor,
            ):
                cursor.execute(operation + " WHERE receipt=%s", [receipt])
            self.assertEqual(
                refused.exception.__cause__.diag.message_primary,
                "S015 immutable or append-only row mutation refused",
            )
        migration = import_module("core.migrations.0138_care_discussion_guidance")
        with (
            self.assertRaisesMessage(
                RuntimeError, "Recorded CARE replies still need their cause and history proof."
            ),
            connection.schema_editor(atomic=True) as editor,
        ):
            migration.uninstall(None, editor)
        self.assertEqual(care_discussion.record_guidance(**cause), receipt)
        self.assertEqual(footprint(), before)

    def test_committed_care_event_matches_without_granting_a_second_write(self):
        _, _, cause = started_from_decision(self)
        receipt = care_discussion.record_guidance(**cause)
        with transaction.atomic():
            row, = discussion._rows(
                """SELECT public.discp_event_matches(e) AS matches,
                          public.c500_guidance_principal(g.receipt,g.author) AS may_write,
                          g.execution_xid<>pg_current_xact_id() AS later
                   FROM public.c500_guidance_reply g JOIN public.core_livingorganismevent e
                     ON e.event_uuid=g.receipt WHERE g.receipt=%s""", [receipt])
            self.assertEqual(row, {"later": True, "matches": True, "may_write": False})

    def test_followup_cards_read_stored_words_and_release_each_destination_again(self):
        from unittest.mock import patch
        from django.urls import reverse
        from src.intevia.services import cq_reads, library_laws
        from tests.test_c500_mandates import read_mandate
        from tests.test_c500_policy_settlement import policy_trial, settle
        from tests.test_f0_ui import Markup
        from tests.test_uc1_office_page import signed_in

        scope, source, cause = started_from_decision(self)
        org, circle, thread = scope["organism_uuid"], scope["circle_uuid"], cause["thread_uuid"]
        viewer = signed_in(scope["credential"].intevia_identity)
        topic_url = reverse("discussion_topic", args=(org, circle, thread))
        source_url = reverse("discussion_topic", args=(org, circle, source))
        original_words = "A Policy revision was suggested following this decision."
        recorded_words = "The Board has received a proposed revision for this decision."
        payment, = discussion._rows("SELECT origin_result FROM public.core_heldpolicyproposal WHERE request_uuid=%s",
                                   [cause["cause_uuid"]])
        def participation():
            result = cq_reads.result_post(**scope, thread_uuid=thread, result_uuid=payment["origin_result"],
                                          governance_only=True, tally=True)
            return result["count"]["eligible"], result["count"]["participated"], result["tally"]
        voters_before = participation()
        # Record under an earlier vocabulary, then restore the writer before either read.
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_get_viewdef('public.c500_guidance_reply'::regclass)")
            original, = cursor.fetchone()
            self.assertEqual(original.count(original_words), 1)
            try:
                cursor.execute("CREATE OR REPLACE VIEW public.c500_guidance_reply AS " +
                               original.replace(original_words, recorded_words))
                suggested = care_discussion.record_guidance(**cause)
            finally:
                cursor.execute("CREATE OR REPLACE VIEW public.c500_guidance_reply AS " + original)
        suggested_url = reverse("discussion_care_version", args=(org, circle, thread, suggested, 1))
        def card_at(url, post):
            response = viewer.get(url)
            self.assertEqual(response.status_code, 200)
            markup = Markup(response.content.decode())
            card, = markup.select("aside", id=f"post-{post}", classes=("notice", "care"))
            return card["text"], [a["attrs"]["href"] for a in markup.select("a", within=card)]
        for url in (topic_url, suggested_url):
            text, links = card_at(url, suggested)
            self.assertIn(recorded_words, text)
            self.assertNotIn(original_words, text)
            self.assertIn(source_url, links)
        journey = scope | {"thread_uuid": source}
        opening = discussion_posts.read_thread(**journey)["posts"][0]["version_uuid"]
        cq.put_forward(**journey, request_uuid=uuid4(), version_uuid=opening, attachment=read_mandate(journey))
        cq.mark_prepared(**journey, request_uuid=uuid4())
        ballot = cq_reads.vote_status(**journey)["ballot"]
        voters = discussion._rows("SELECT person FROM public.cq_ballot_entries(%s,public.intevia_clock_statement())",
                                  [ballot])
        with policy_trial():
            for row in voters:
                cq.answer(**(journey | {"credential": Identity.objects.get(pk=row["person"]).credential}),
                          request_uuid=uuid4(), choice="QUALIFIED", ballot_uuid=ballot)
        decision, = settle(journey)
        adopted = care_discussion.record_guidance(**(cause | {"kind": "POLICY_IN_FORCE", "cause_uuid": decision["act_uuid"]}))
        history = reverse("discussion_care_version", args=(org, circle, thread, adopted, 1))
        law = reverse("organisation_law_version", args=(org, decision["act_uuid"], 2))
        vote = reverse("discussion_result", args=(org, circle, source, decision["act_uuid"]))
        before = footprint()
        for url in (topic_url, history):
            text, links = card_at(url, adopted)
            self.assertIn("The Policy revision suggested following this decision has been adopted.", text)
            self.assertIn(law, links)
            self.assertIn(vote, links)
            self.assertEqual(viewer.get(law).status_code, 200)
            self.assertEqual(viewer.get(vote).status_code, 200)
            with patch.object(library_laws, "our_law_version", side_effect=library_laws.LawReadUnavailable), \
                    patch.object(cq_reads, "result_post", side_effect=discussion.DiscussionUnavailable):
                restricted, links = card_at(url, adopted)
            self.assertIn("has been adopted.", restricted)
            self.assertNotIn("The Board’s vote", restricted)
            self.assertNotIn("version 2", restricted)
            self.assertNotIn(law, links)
            self.assertNotIn(vote, links)
        self.assertEqual(participation(), voters_before, "Two CARE replies add nobody to the human tally.")
        self.assertEqual(footprint(), before)
        # Once the successor is adopted, the first card still cites the version used for its proposal.
        basis, = discussion._rows("SELECT binding_id FROM public.core_heldpolicyproposal WHERE request_uuid=%s",
                                   [cause["cause_uuid"]])
        old_law = reverse("organisation_law_version", args=(org, basis["binding_id"], 1))
        for url in (topic_url, suggested_url):
            _, earlier_sources = card_at(url, suggested)
            self.assertIn(old_law, earlier_sources)
            self.assertNotIn(law, earlier_sources)

        from core.models import LivingOrganism
        from tests.test_law_acts import add_member

        # This unseated organisation member independently receives the adopted law and the recorded vote.
        viewer = signed_in(add_member(LivingOrganism.objects.get(organism_id=org)))
        self.assertEqual(viewer.get(law).status_code, 200)
        self.assertEqual(viewer.get(vote).status_code, 200)
        for url in (topic_url, history):
            words, released = card_at(url, adopted)
            self.assertIn("has been adopted.", words)
            self.assertIn(law, released)
            self.assertIn(vote, released)
        self.assertEqual(care_discussion.followup_card(scope, source, adopted), {})


def start_before_delivery(**signature):
    """Leave the real cause undelivered so the writer controls can exercise its first insert."""
    from unittest.mock import patch

    with patch.object(care_discussion, "after_commit"):
        return policy_proposals.start_revision(**signature)

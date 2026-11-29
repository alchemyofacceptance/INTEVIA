"""Internal delivery from an immutable cause. No human session or editable body is accepted."""

import logging

from django.db import DatabaseError, IntegrityError, connection, connections, transaction


@transaction.atomic
def record_guidance(*, kind, cause_uuid, thread_uuid):
    """Return the single native DISCUSSION receipt for this kind, source and destination."""
    with connection.cursor() as cursor:
        cursor.execute("SELECT public.c500_record_guidance(%s,%s,%s)", [kind, cause_uuid, thread_uuid])
        (receipt,) = cursor.fetchone()
    return receipt


def deliver_followup(kind, cause, *, using="default"):
    """Resolve the actual cause to its own distinct origin. The caller cannot supply the destination."""
    with connections[using].cursor() as cursor:
        try:
            with transaction.atomic(using=using):
                cursor.execute("""
                    SELECT public.c500_record_guidance(event.kind,event.cause,held.origin_thread)
                    FROM public.c500_guidance_causes event
                    JOIN public.core_heldpolicyproposal held ON held.request_uuid=event.proposal_id
                    JOIN public.core_policyproposalstart started ON started.proposal_id=held.request_uuid
                    WHERE event.kind=%s AND event.cause=%s
                      AND held.origin_kind='RESULT' AND held.origin_thread<>started.thread_uuid
                """, [kind, cause])
                row = cursor.fetchone()
        except IntegrityError as exc:
            # Refusal by the existing writer is an ordinary outcome for an ineligible destination.
            reason = getattr(getattr(exc.__cause__, "diag", None), "message_primary", None)
            if reason not in {"C500_GUIDANCE_SOURCE", "C500_RECOVERY", "C500_ENDED"}:
                raise
            return None
    return row[0] if row else None


def retry_followup(owner, *, using="default"):
    """An inadmissible older cause never consumes the one successful delivery allowance."""
    with connections[using].cursor() as cursor:
        cursor.execute("""
            SELECT e.kind,e.cause FROM public.c500_followup_candidates e
            WHERE e.organism_id=%s AND public.c500_recovery_state(e.organism_id)='OPEN'
              AND NOT EXISTS (SELECT FROM public.core_c500guidance g
                              WHERE (g.kind,g.cause,g.thread_uuid)=(e.kind,e.cause,e.destination))
            ORDER BY e.cause_at,e.cause,e.kind
        """, [owner])
        candidates = cursor.fetchall()
    for kind, cause in candidates:
        try:
            receipt = deliver_followup(kind, cause, using=using)
        except DatabaseError as exc:
            # Each writer owns its transaction. A failed cause stays pending.
            logging.getLogger(__name__).warning("CARE follow-up retry deferred (%s).", type(exc).__name__)
            continue
        if receipt is not None:
            return receipt
    return None


def retry_after_catch_up(actor):
    """Only explicit catch-up drives pending notices. Complete due ballot work first."""
    with connection.cursor() as cursor:
        cursor.execute("""
            SELECT DISTINCT m.living_organism_id FROM public.core_organismmembership m
            WHERE m.identity_id=%s AND public.disc_member_state(
                m.living_organism_id,m.identity_id,public.intevia_clock_statement())='ACTIVE'
            ORDER BY m.living_organism_id
        """, [actor.pk])
        owners = cursor.fetchall()
    for owner, in owners:
        transaction.on_commit(lambda owner=owner: retry_followup(owner), robust=True)


def after_commit(kind, cause, *, using="default"):
    """Only committed causes may post. A notification failure cannot undo the human command."""
    def post_followup():
        deliver_followup(kind, cause, using=using)

    transaction.on_commit(post_followup, using=using, robust=True)


def _deliver_settled_in_write(xid, owner, using):
    """Deferred roster-loss triggers can generate more than one result at commit."""
    with connections[using].cursor() as cursor:
        cursor.execute("""
            SELECT settled.act_uuid FROM public.core_cqact settled
            JOIN public.core_policyproposalstart started ON started.thread_uuid=settled.thread_uuid
            JOIN public.core_heldpolicyproposal held ON held.request_uuid=started.proposal_id
            WHERE settled.organism_id=%s AND settled.execution_xid=%s::xid8
              AND settled.operation='SETTLE' AND settled.facts->>'disposition'='APPLIED'
              AND held.origin_kind='RESULT' ORDER BY settled.ordinal
        """, [owner, xid])
        causes = cursor.fetchall()
    for cause, in causes:
        deliver_followup("POLICY_IN_FORCE", cause, using=using)
    # A final answer, deadline command or deferred roster change can close a ballot.
    with connections[using].cursor() as cursor:
        cursor.execute("""SELECT EXISTS (SELECT FROM public.core_cqact WHERE organism_id=%s
                          AND execution_xid=%s::xid8 AND operation='SETTLE')""", [owner, xid])
        closed, = cursor.fetchone()
    if closed:
        retry_followup(owner, using=using)


def _after_settlement_commit(xid, owner, using):
    def post_settled_updates():
        _deliver_settled_in_write(xid, owner, using)

    transaction.on_commit(post_settled_updates, using=using, robust=True)


def after_roster_write(owner, *, using):
    """Check committed results of this transaction, including at a deferred loss of Board place."""
    with connections[using].cursor() as cursor:
        cursor.execute("SELECT pg_current_xact_id_if_assigned()::text")
        xid, = cursor.fetchone()
    if xid is not None:
        _after_settlement_commit(xid, owner, using)


def after_vote_write(operation, act, *, using="default"):
    """An answer, conflict or rule act can settle a vote and can also end a Board place."""
    if operation not in {"ANSWER", "CONFLICT", "SETTLE"} or act is None:
        return
    with connections[using].cursor() as cursor:
        cursor.execute("""
            SELECT execution_xid::text,organism_id FROM public.core_cqact
            WHERE act_uuid=%s AND execution_xid=pg_current_xact_id_if_assigned()
        """, [act])
        command = cursor.fetchone()
    if command:
        xid, owner = command
        _after_settlement_commit(xid, owner, using)


def payment_card(credential, owner, thread, receipt):
    """Release the recorded observation and its destinations under this reader's grants."""
    from src.intevia.services import care_assistance, discussion, discussion_posts, library_laws

    rows = discussion._rows("""
        SELECT o.definition_uuid,o.binding_uuid,o.library_version_number,o.locator,o.sentence,
               o.library_version_id,o.adoption_uuid,
               h.signed_at AS accepted_at,h.author_id,c.circle_uuid,
               EXISTS(SELECT FROM public.c500_payment_gap(g.thread_uuid,p.version_uuid) live
                      WHERE live.observation=o.event_uuid) AS still_current
        FROM public.core_c500guidance g
        JOIN public.core_careofficeobservation o ON o.event_uuid=g.office_observation
        JOIN public.core_livingorganism lo ON lo.id=o.organism_id
        JOIN public.discp_posts p ON p.thread_uuid=g.thread_uuid AND p.post_number=1
        JOIN public.discp_posts reply ON reply.post_uuid=g.receipt AND reply.thread_uuid=g.thread_uuid
        JOIN public.discp_threads t ON t.thread_uuid=g.thread_uuid
        JOIN public.core_discboard b ON b.board_uuid=t.board_uuid
        JOIN public.core_circle c ON c.id=b.circle_id
        LEFT JOIN public.core_c500bundle bundle ON bundle.care_offer=g.receipt
        LEFT JOIN public.core_heldpolicyproposal h ON h.request_uuid=bundle.policy_signature
        WHERE NOT reply.author_hidden AND NOT reply.coordinator_hidden
          AND NOT p.author_hidden AND NOT p.coordinator_hidden
          AND g.kind='PAYMENT_GAP' AND g.receipt=%s AND g.thread_uuid=%s AND lo.organism_id=%s
    """, [receipt, thread, owner])
    if not rows:
        return {}
    source = rows[0]
    try:
        history = discussion_posts.post_history(credential=credential, organism_uuid=owner,
            circle_uuid=source["circle_uuid"], post_uuid=receipt)
    except discussion.DiscussionUnavailable:
        return {}
    if not history or history[0]["hidden"] or history[0]["markdown"] is None:
        return {}
    # The original post has the Topic audience. Links to its evidence have their own grants.
    card = {}
    if source["accepted_at"]:
        author = {"author_id": source["author_id"], "markdown": history[0]["markdown"]}
        discussion_posts._name_authors([author])
        card.update(accepted_at=source["accepted_at"], author_name=author["author_name"],
                    original_words=history[0]["markdown"])
    try:
        choice = care_assistance.read_organisation_assistance(credential=credential, organism_uuid=owner)
        card["enabled"] = choice["enabled"]
        care_assistance.read_assistance(credential=credential, organism_uuid=owner,
                                        office_definition_uuid=source["definition_uuid"])
        law, _ = library_laws.our_law_version(
            credential=credential, organism_uuid=owner, binding=source["binding_uuid"],
            version_number=source["library_version_number"]
        )
    except (care_assistance.SettingRefused, library_laws.LawReadUnavailable):
        return card
    if (law["version"], law["act"]) != (source["library_version_id"], source["adoption_uuid"]):
        return card
    return {**source, **card, "enabled": choice["enabled"]}


def followup_card(scope, thread, post):
    """Resolve the recorded cause, including an adoption later superseded. Release each destination independently."""
    from src.intevia.services import care_assistance, cq_reads, discussion, discussion_posts, library_laws

    try:
        versions = discussion_posts.post_history(**scope, post_uuid=post)
    except discussion.DiscussionUnavailable:
        return {}
    if not versions:
        return {}
    original = versions[0]
    if original["thread_uuid"] != thread or original["hidden"] or original["markdown"] is None:
        return {}
    rows = discussion._rows("""
        SELECT g.kind, proposal.thread_uuid AS proposal_thread, settled.act_uuid AS decision,
               binding.binding_uuid, version.version_number
        FROM public.core_c500guidance g
        JOIN public.discp_threads destination ON destination.thread_uuid=g.thread_uuid
        JOIN public.core_discboard board ON board.board_uuid=destination.board_uuid
        JOIN public.core_livingorganism owner ON owner.id=board.organism_id
        JOIN public.core_circle circle ON circle.id=board.circle_id
        LEFT JOIN public.core_cqact settled ON g.kind='POLICY_IN_FORCE'
             AND settled.act_uuid=g.cause AND settled.operation='SETTLE' AND settled.board_uuid=board.board_uuid
        JOIN public.core_policyproposalstart proposal ON
             (g.kind='POLICY_SUGGESTED' AND proposal.proposal_id=g.cause)
          OR (g.kind='POLICY_IN_FORCE' AND proposal.thread_uuid=settled.thread_uuid)
        JOIN public.core_heldpolicyproposal held ON held.request_uuid=proposal.proposal_id
             AND held.board_uuid=board.board_uuid AND held.origin_thread=g.thread_uuid
        JOIN public.core_organismlawbinding binding ON binding.binding_uuid=
             CASE WHEN g.kind='POLICY_IN_FORCE' THEN settled.act_uuid ELSE held.binding_id END
        JOIN public.core_libraryresourceversion version ON version.id=binding.version_id
        WHERE g.receipt=%s AND g.thread_uuid=%s AND owner.organism_id=%s AND circle.circle_uuid=%s
    """, [post, thread, scope["organism_uuid"], scope["circle_uuid"]])
    card = {"label": "Update"}
    if not rows:
        return card
    row, = rows
    org_scope = {key: scope[key] for key in ("organism_uuid", "credential")}
    try:
        card["enabled"] = care_assistance.read_organisation_assistance(**org_scope)["enabled"]
    except care_assistance.SettingRefused:
        pass
    try:
        law, _ = library_laws.our_law_version(**org_scope, binding=row["binding_uuid"],
                                              version_number=row["version_number"])
    except library_laws.LawReadUnavailable:
        pass
    else:
        mark, = library_laws.law_display_rows(scope["organism_uuid"], [law])
        card["law"] = mark
    try:
        if row["decision"]:
            # A vote result can have a reader who cannot open its parent Topic.
            cq_reads.result_post(**scope, thread_uuid=row["proposal_thread"],
                                 result_uuid=row["decision"], governance_only=True)
            card["decision"] = row["decision"]
        else:
            source = discussion_posts.read_thread(**scope, thread_uuid=row["proposal_thread"])
            if not source["topic"]["title"] or not source["posts"] or source["posts"][0]["hidden"]:
                return card
        card["source_topic"] = row["proposal_thread"]
    except discussion.DiscussionUnavailable:
        pass
    return card

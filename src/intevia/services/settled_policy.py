"""What a particular Board result actually put on record, under the reader's existing grants."""
from django.db import transaction

from src.intevia.services import cq_reads, discussion, library_laws


def _released_law(credential, org, evidence):
    if not evidence:
        return None
    try:
        law, _ = library_laws.our_law_version(
            credential=credential, organism_uuid=org, binding=evidence["binding"],
            version_number=evidence["number"])
    except library_laws.LawReadUnavailable:
        return None
    mark, = library_laws.law_display_rows(org, [law])
    return {"binding": law["binding"], "number": law["version_number"], "title": mark["title"]}


def _adoption(result, kind):
    rows = discussion._rows("""
        SELECT b.binding_uuid AS binding, v.version_number AS number, child.wording
          FROM public.core_cqact r
          JOIN public.core_cqact i ON i.operation='IMPLEMENT' AND i.organism_id=r.organism_id
           AND i.board_uuid=r.board_uuid AND i.thread_uuid=r.thread_uuid AND i.request->>'result'=r.act_uuid::text
           AND i.facts->'domain_plan'=r.facts->'domain_plan' AND i.facts->>'disposition'='APPLIED'
          JOIN public.core_livingorganismevent e ON e.event_uuid=i.act_uuid AND e.living_organism_id=r.organism_id
          JOIN public.core_organismlawbinding b ON b.binding_uuid=r.act_uuid AND b.adoption_event_id=e.id
           AND b.organism_id=r.organism_id AND b.law_class='POLICY'
          JOIN public.core_libraryresourceversion v ON v.id=b.version_id AND v.resource_id=b.resource_id
           AND v.id::text=r.facts#>>'{domain_plan,version}'
          JOIN public.core_libpublicationfact f ON f.operation_uuid=r.act_uuid AND f.organism_id=r.organism_id
           AND f.version_id=v.id AND f.kind='PUBLICATION'
          LEFT JOIN public.core_c500paymentapproval child ON child.result=r.act_uuid
           AND child.implementation=i.act_uuid AND child.intent=r.thread_uuid AND child.binding_id=b.binding_uuid
           AND child.law_version=v.id AND child.ballot::text=r.facts->>'ballot'
         WHERE r.act_uuid=%s AND r.operation='SETTLE' AND r.facts->>'disposition'='APPLIED'
           AND r.facts#>>'{domain_plan,domain}'=%s
           AND (child.result IS NOT NULL)=(%s='BUNDLED_BALLOT')
        """, [result, kind, kind])
    return rows[0] if len(rows) == 1 else None


def _split_basis(thread, at, known):
    rows = discussion._rows("""
        SELECT b.binding_uuid AS binding, v.version_number AS number
          FROM public.c500_independent_words i
          JOIN public.core_organismlawbinding origin ON origin.binding_uuid=i.binding_id
          JOIN public.core_organismlawbinding b ON b.resource_id=origin.resource_id
           AND b.organism_id=i.organism_id AND b.scope_key=origin.scope_key AND b.law_class='POLICY'
          JOIN public.core_libraryresourceversion v ON v.id=b.version_id
         WHERE i.child=%s AND i.purpose='PAYMENT' AND public.l_visible_window(b,%s,%s)
        """, [thread, at, known])
    return rows[0] if len(rows) == 1 else None


@transaction.atomic
def read(*, credential, organism_uuid, circle_uuid, thread_uuid, result_uuid):
    """Release a joint, Policy-only or independent payment outcome for this exact admitted result."""
    record = cq_reads.result_post(credential=credential, organism_uuid=organism_uuid, circle_uuid=circle_uuid,
                                  thread_uuid=thread_uuid, result_uuid=result_uuid, governance_only=True)
    return _from_admitted_result(credential, organism_uuid, thread_uuid, record)


def _from_admitted_result(credential, organism_uuid, thread_uuid, record):
    """Use only after the registered result reader admitted this exact record."""
    result_uuid = record["post_uuid"]
    rows = discussion._rows("""
        SELECT public.c500_ballot_instrument(o.act_uuid)->>'kind' AS kind, r.board_uuid, r.recorded_at,
               r.facts->>'settlement_row' AS obstacle, r.facts->'independent_payment' AS receipt,
               o.facts->'independent_payment' AS voted
          FROM public.core_cqact r JOIN public.core_cqact o ON o.act_uuid::text=r.facts->>'ballot'
           AND o.board_uuid=r.board_uuid AND o.thread_uuid=r.thread_uuid
         WHERE r.act_uuid=%s AND r.operation='SETTLE'""", [result_uuid])
    if not rows:
        return None
    row = rows[0]
    kind = row["kind"]
    if kind in ("PUBLISH_AND_ADOPT_POLICY", "BUNDLED_BALLOT"):
        if record.get("disposition") != "APPLIED":
            return {"kind": kind, "applied": False, "late_nomination": (
                kind == "BUNDLED_BALLOT" and record.get("disposition") == "NO_EFFECT" and row["obstacle"] == "08")}
        evidence = _adoption(result_uuid, kind)
        if evidence is None:
            raise discussion.DiscussionUnavailable()
        effect = {"kind": kind, "applied": True, "law": _released_law(credential, organism_uuid, evidence)}
        if kind == "BUNDLED_BALLOT":
            effect["payment"] = evidence["wording"]
        return effect
    if not row["receipt"] or record["count"]["kind"] != "QUALIFIED" or record.get("restarted"):
        return None
    words = cq_reads._verified_payment_wording(row["board_uuid"], thread_uuid, row["receipt"], row["voted"])
    if words is None:
        return None
    basis = _split_basis(thread_uuid, record["effective_at"], row["recorded_at"])
    return {"kind": "INDEPENDENT_PAYMENT", "payment": words, "law": _released_law(credential, organism_uuid, basis)}


def voted_wording(credential, org, circle, thread, record, topic):
    """Resolve an admitted, unapplied result's frozen instrument without widening the Topic's draft grant."""
    from hashlib import sha256

    actor = discussion._actor(credential)

    rows = discussion._rows("""
        SELECT instrument.signature, instrument.family, instrument.mandate->>'policy_hash' AS policy_hash,
               pair.pair, pair.ordinal AS bundle_number, pair.payment_words,
               opening.version_number + (SELECT count(*) FROM public.core_c500edition prior
                   WHERE prior.thread_uuid=payment.thread_uuid AND prior.purpose='PAYMENT'
                     AND prior.ordinal<=payment.ordinal) AS payment_edition,
               1 + (SELECT count(*) FROM public.core_c500edition prior
                   WHERE prior.thread_uuid=policy.thread_uuid AND prior.purpose='POLICY'
                     AND prior.ordinal<=policy.ordinal) AS policy_edition
          FROM public.core_cqact ballot
          JOIN public.c500_policy_instruments instrument ON instrument.thread_uuid=ballot.thread_uuid
           AND instrument.mandate=public.c500_ballot_instrument(ballot.act_uuid)
          LEFT JOIN public.c500_version_words pair ON pair.thread_uuid=ballot.thread_uuid
           AND pair.pair=(instrument.mandate->>'pair')::uuid
          LEFT JOIN public.core_c500edition payment ON payment.edition_uuid=pair.payment_version
          LEFT JOIN public.core_c500bundle bundle ON bundle.thread_uuid=pair.thread_uuid
          LEFT JOIN public.core_discpostversion opening ON opening.version_uuid=bundle.payment_opening
          LEFT JOIN public.core_c500edition policy ON policy.edition_uuid=instrument.signature
         WHERE ballot.act_uuid=%s AND ballot.thread_uuid=%s
    """, [record["ballot"], thread])
    if len(rows) != 1:
        raise discussion.DiscussionUnavailable()
    edition = rows[0]
    display = {"payment": edition["payment_words"], "payment_edition": edition["payment_edition"],
               "version": edition["bundle_number"] or edition["policy_edition"],
               "policy_edition": edition["policy_edition"]}
    if not topic or not topic["posts"] or topic["posts"][0].get("hidden"):
        return display
    # board_topic_vote uses this private category grant before releasing held words.
    board = cq_reads._scope(actor, org, circle, thread)
    if not board["thread_audience"]:
        return display
    if edition["pair"]:
        # The live bundle is visible through the active trustee's editable category.
        from src.intevia.services import policy_proposals

        categories = discussion.board_categories(credential=credential, organism_uuid=org,
                                                circle_uuid=circle, governance_only=True)["categories"]
        if not any(row["category_uuid"] == topic["topic"]["category_uuid"] and row["can_start_topic"]
                   for row in categories):
            return display
        try:
            policy_proposals._admit(credential, org, circle, thread, None)
        except discussion.DiscussionUnavailable:
            return display
    # Bind the historical grant to this ballot and category. A later Board appointment
    # alone cannot release private words. A reader need not have cast an answer.
    admitted = discussion._rows("""
        SELECT public.disc_board_place_ok(b.organism_id,b.circle_id,%s,a.effective_at)
           AND public.disc_audience(b.organism_id,b.circle_id,%s,c.access_level,a.effective_at)
           AND public.disc_board_place_ok(b.organism_id,b.circle_id,%s,public.intevia_clock_statement()) AS permitted
          FROM public.core_cqact a JOIN public.core_discboard b USING(board_uuid)
          JOIN public.core_discthread t ON t.thread_uuid=a.thread_uuid
          JOIN public.disc_categories c ON c.category_uuid=t.category_uuid AND c.board_uuid=b.board_uuid
         WHERE a.act_uuid=%s AND a.board_uuid=%s AND a.thread_uuid=%s
    """, [actor.pk, actor.pk, actor.pk, record["ballot"], board["board_uuid"], thread])
    if not admitted or not admitted[0]["permitted"]:
        return display
    evidence = discussion._rows("""
        SELECT wording FROM public.c500_signature_evidence
         WHERE board_uuid=%s AND organism_id=%s AND family=%s AND signature=%s
    """, [board["board_uuid"], board["organism_id"], edition["family"], edition["signature"]])
    if len(evidence) != 1 or sha256(evidence[0]["wording"].encode("utf-8")).hexdigest() != edition["policy_hash"]:
        raise discussion.DiscussionUnavailable()
    display["policy"] = evidence[0]["wording"]
    return display

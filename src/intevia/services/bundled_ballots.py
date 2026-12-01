"""A human trustee pairs one live payment with one personally signed local Policy revision."""
from django.db import IntegrityError, transaction

from src.intevia.services import cq, discussion, policy_proposals


def payment_preview(board, thread):
    """Release the current, uninitiated opening to a caller already admitted to this Board Topic."""
    rows = discussion._rows("""SELECT p.version_uuid, p.post_uuid, p.author_id, body.markdown
        FROM public.discp_posts p JOIN public.core_discbody body USING(version_uuid)
        WHERE p.thread_uuid=%s AND p.post_number=1
          AND public.c500_origin_ok(%s,%s,ROW('LIVE_PAYMENT',p.thread_uuid,NULL)::public.c500_origin)
          AND NOT EXISTS(SELECT FROM public.c500_independent_words d WHERE d.child=p.thread_uuid)
          AND NOT EXISTS(SELECT FROM public.core_c500bundle b WHERE b.thread_uuid=p.thread_uuid)
          AND NOT EXISTS(SELECT FROM public.core_policyproposalstart s WHERE s.thread_uuid=p.thread_uuid)""",
        [thread, board["organism_id"], board["board_uuid"]])
    return rows[0] if rows else None


@transaction.atomic
def form(*, payment_opening, offer=None, **signature):
    """Bind the exact reviewed opening. A competing initiation, formation or edit invalidates the preview."""
    thread = signature["origin_thread"]
    scope = (signature["credential"], signature["organism_uuid"], signature["circle_uuid"])
    discussion._actor(scope[0])
    cq._lock(signature["request_uuid"], scope[1])
    _, board = policy_proposals._admit(*scope, thread, None)
    existing = discussion._rows("SELECT * FROM public.core_c500bundle WHERE thread_uuid=%s", [thread])
    if existing and existing[0]["policy_signature"] == signature["request_uuid"] and existing[0]["payment_opening"] == payment_opening:
        if existing[0]["care_offer"] != offer:
            raise policy_proposals.ProposalRefused("This request was already used for a different formation.")
        policy_proposals.sign_revision(**signature)
        return thread
    policy_proposals.require_open(board["organism_id"])
    preview = payment_preview(board, thread)
    if not preview or preview["version_uuid"] != payment_opening:
        raise policy_proposals.ProposalRefused("This payment changed or has already gone forward. Reopen its Topic.")
    receipt = policy_proposals.sign_revision(**signature)
    try:
        discussion._rows("""INSERT INTO public.core_c500bundle(thread_uuid,policy_signature,payment_opening,care_offer)
                            VALUES (%s,%s,%s,%s)""", [thread, receipt, payment_opening, offer])
    except IntegrityError as error:
        reason = getattr(getattr(error.__cause__, "diag", None), "message_primary", None)
        if reason == "C500_OFFER":
            raise policy_proposals.ProposalRefused("This offer has changed. Reopen the Topic.") from error
        if reason == "C500_NOMINATION":
            raise policy_proposals.ProposalRefused(cq.MESSAGES["C500_NOMINATION"]) from error
        raise
    return thread


def current(actor, board, thread, *, pair=None):
    """Return both version identities. An optional frozen pair uses the same draft grant."""
    rows = discussion._rows("""SELECT v.pair,v.ordinal,v.policy_version,v.payment_version,basis.resource_id AS policy_resource,
          v.policy_author=%s AS own_policy,v.payment_author=%s AS own_payment,v.payment_words,
          CASE WHEN v.policy_author=%s OR phase.phase IN ('PREPARATION','CLARITY','VOTING')
               THEN v.policy_words END AS policy_words,
          v.author_ids,public.c500_can_edit(v.thread_uuid,public.intevia_clock_statement()) AS editable
        FROM public.c500_version_words v
        JOIN public.core_organismlawbinding basis ON basis.binding_uuid=v.binding_id
        LEFT JOIN public.cq_phases phase USING(thread_uuid)
        WHERE v.thread_uuid=%s AND v.board_uuid=%s AND (%s::uuid IS NULL OR v.pair=%s)
        ORDER BY v.ordinal DESC LIMIT 1""",
        [actor.pk, actor.pk, actor.pk, thread, board["board_uuid"], pair, pair])
    return rows[0] if rows else None


@transaction.atomic
def edit(*, credential, organism_uuid, circle_uuid, thread_uuid, purpose, predecessor, request_uuid, wording, affirm):
    """Append an authorised change to the reviewed pair, retaining the unchanged part's identity."""
    discussion._actor(credential)
    cq._lock(request_uuid, organism_uuid)
    actor, board = policy_proposals._admit(credential, organism_uuid, circle_uuid, thread_uuid, None)
    row = current(actor, board, thread_uuid)
    if purpose not in ("POLICY", "PAYMENT") or not row or not row["own_" + purpose.lower()]:
        raise discussion.DiscussionUnavailable()
    if not isinstance(wording,str) or not wording.strip() or "\x00" in wording:
        raise policy_proposals.ProposalRefused("Enter the proposed wording.")
    declaration = policy_proposals.DECLARATION if purpose == "POLICY" and affirm is True else None
    prior = discussion._rows("""SELECT thread_uuid,actor_id,actor_epoch,purpose,predecessor,wording,declaration
        FROM public.core_c500edition WHERE edition_uuid=%s""", [request_uuid])
    facts = dict(thread_uuid=thread_uuid,actor_id=actor.pk,actor_epoch=actor.access_epoch,purpose=purpose,
                 predecessor=predecessor,wording=wording,declaration=declaration)
    if prior and prior[0] == facts:
        return request_uuid
    policy_proposals.require_open(board["organism_id"])
    if prior or row["pair"] != predecessor or not row["editable"]:
        raise policy_proposals.ProposalRefused("The pair has changed or editing has ended. Review it again.")
    if wording == row[purpose.lower() + "_words"]:
        return predecessor
    if purpose == "POLICY" and declaration is None:
        raise policy_proposals.ProposalRefused("Confirm your declaration for these changed words.")
    discussion._rows("""INSERT INTO public.core_c500edition(edition_uuid,thread_uuid,actor_id,actor_epoch,
        purpose,predecessor,wording,declaration) VALUES (%s,%s,%s,%s,%s,%s,%s,%s)""", [request_uuid,*facts.values()])
    return request_uuid


def mandate(board, thread):
    """Return the exact typed attachment after admission; neither kind carries plaintext."""
    rows = discussion._rows("""SELECT mandate::text AS document FROM public.c500_mandate_source
        WHERE thread_uuid=%s AND board_uuid=%s AND organism_id=%s""", [thread,board["board_uuid"],board["organism_id"]])
    if rows:
        import json
        return json.loads(rows[0]["document"])
    return None


def division(thread):
    rows=discussion._rows("""SELECT parent,policy_child,payment_child,request_uuid,creator,pair
        FROM public.core_c500division WHERE %s IN (parent,policy_child,payment_child)""",[thread])
    return rows[0] if rows else None


def can_split(thread,actor):
    return discussion._rows("SELECT public.c500_split_ok(%s,%s,public.intevia_clock_statement()) AS allowed",
                            [thread,actor.pk])[0]["allowed"]


@transaction.atomic
def divide(*, credential,organism_uuid,circle_uuid,thread_uuid,pair,request_uuid):
    """An eligible trustee creates both Suggestions by division. No vote is initiated."""
    from uuid import uuid5
    from src.intevia.services import discussion_posts

    discussion._actor(credential)
    cq._lock(request_uuid,organism_uuid)
    actor,board=policy_proposals._admit(credential,organism_uuid,circle_uuid,thread_uuid,None)
    prior=division(thread_uuid)
    if prior and (prior["parent"],prior["request_uuid"],prior["creator"],prior["pair"]) == (thread_uuid,request_uuid,actor.pk,pair):
        return prior
    snapshot=current(actor,board,thread_uuid)
    policy_proposals.require_open(board["organism_id"])
    if prior or not snapshot or snapshot["pair"]!=pair or not can_split(thread_uuid,actor):
        raise policy_proposals.ProposalRefused("The two parts can no longer be split from this form. Reopen the Topic.")
    category,=discussion._rows("SELECT category_uuid FROM public.core_discthread WHERE thread_uuid=%s",[thread_uuid])
    children=[]
    for role,title,note in (("policy","Policy change","The Policy change was brought here by division."),
                            ("payment","Payment decision","The payment was brought here by division.")):
        child=uuid5(request_uuid,role)
        discussion_posts.start_topic(credential=credential,organism_uuid=organism_uuid,circle_uuid=circle_uuid,
            category_uuid=category["category_uuid"],thread_uuid=child,post_uuid=uuid5(child,"opening"),
            request_uuid=uuid5(child,"division"),topic_type="SUGGESTION",title=title,markdown=note)
        children.append(child)
    discussion._rows("""INSERT INTO public.core_c500division(request_uuid,parent,pair,creator,actor_epoch,policy_child,payment_child)
        VALUES (%s,%s,%s,%s,%s,%s,%s)""",[request_uuid,thread_uuid,pair,actor.pk,actor.access_epoch,*children])
    return division(thread_uuid)

"""Continue one divided question, preserving personal responsibility and the source words."""
from uuid import uuid5

from django.db import transaction

from src.intevia.services import bundled_ballots, cq, discussion, discussion_posts, policy_proposals


def read(actor, board, thread):
    """Read only after admission to this Board Topic. A private draft never supplies a public opening."""
    rows = discussion._rows("""
        SELECT i.child,i.source_child,i.parent,i.pair,i.purpose,i.alternative,i.version,
               i.proposer=%s AS own,i.proposer,i.original_author,p.version_uuid AS opening,
               public.c500_independent_eligible(i.child,%s,public.intevia_clock_statement()) AS eligible,
               phase.phase, permitted.show_words, basis.is_current,
               CASE WHEN permitted.show_words THEN i.wording END AS wording,
               CASE WHEN permitted.show_words THEN i.credits END AS credits,
               CASE WHEN NOT permitted.show_words AND i.purpose='POLICY' AND basis.is_current THEN v.content END AS adopted_words,
               CASE WHEN NOT permitted.show_words AND i.purpose='POLICY' AND basis.is_current THEN m.author_ids END AS adopted_credits
          FROM public.c500_independent_words i JOIN public.discp_posts p ON p.thread_uuid=i.child AND p.post_number=1
          JOIN public.core_libraryresourceversion v ON v.id=i.text_basis_id
          JOIN public.core_libpolicyversion m ON m.version_id=i.text_basis_id
          LEFT JOIN public.cq_phases phase ON phase.thread_uuid=i.child
          CROSS JOIN LATERAL (SELECT i.purpose='PAYMENT' OR public.c500_revision_current(i.organism_id,
              ROW('REVISION',i.binding_id,i.head_id,i.text_basis_id)::public.c500_basis,public.intevia_clock_statement())
              AS is_current) basis
          CROSS JOIN LATERAL (SELECT i.purpose='PAYMENT' OR i.proposer=%s OR
              phase.phase IN ('PREPARATION','CLARITY','VOTING') IS TRUE OR
              (i.alternative IS NULL AND public.c500_original_released(i.child,%s)) AS show_words) permitted
         WHERE i.child=%s AND i.board_uuid=%s AND i.organism_id=%s AND NOT p.coordinator_hidden AND NOT p.author_hidden
    """, [actor.pk,actor.pk,actor.pk,actor.pk,thread,board["board_uuid"],board["organism_id"]])
    return rows[0] if rows else None


def _locked(credential, organism_uuid, circle_uuid, thread_uuid, request_uuid):
    discussion._actor(credential)
    cq._lock(request_uuid,organism_uuid)
    actor, board = policy_proposals._admit(credential,organism_uuid,circle_uuid,thread_uuid,None)
    item = read(actor,board,thread_uuid)
    if not item or not item["eligible"]:
        raise discussion.DiscussionUnavailable()
    if not item["is_current"]:
        raise policy_proposals.ProposalRefused("The Policy has changed. Open its current version to start a revision.")
    return actor,board,item


@transaction.atomic
def put_forward(*, credential, organism_uuid, circle_uuid, thread_uuid, version, request_uuid):
    """One explicit act by this Suggestion's proposer starts its own Preparation."""
    actor,board,item = _locked(credential,organism_uuid,circle_uuid,thread_uuid,request_uuid)
    if not item["own"]:
        raise discussion.DiscussionUnavailable()
    if item["version"]!=version:
        raise policy_proposals.ProposalRefused("The wording has changed. Read this Suggestion again.")
    return cq.put_forward(credential=credential,organism_uuid=organism_uuid,circle_uuid=circle_uuid,
        thread_uuid=thread_uuid,request_uuid=request_uuid,version_uuid=item["opening"],
        attachment=bundled_ballots.mandate(board,thread_uuid))


@transaction.atomic
def suggest(*, credential, organism_uuid, circle_uuid, thread_uuid, version, request_uuid,
            changed_words=None, affirm=False, from_law=False):
    """Create an independent personal Suggestion. A copy carries its writers; a change has its own declaration."""
    actor,board,item = _locked(credential,organism_uuid,circle_uuid,thread_uuid,request_uuid)
    if item["alternative"] is not None or item["version"]!=version:
        raise policy_proposals.ProposalRefused("Open the divided Suggestion to start from its recorded wording.")
    declaration = None
    if changed_words is not None:
        basis = item["adopted_words"] if from_law else item["wording"]
        if not basis or not isinstance(changed_words,str) or not changed_words.strip() or "\x00" in changed_words:
            raise policy_proposals.ProposalRefused("Enter the wording you want the Board to consider.")
        if changed_words == basis:
            raise policy_proposals.ProposalRefused("Change the wording before signing for changes.")
        if item["purpose"]=="POLICY":
            if affirm is not True:
                raise policy_proposals.ProposalRefused("Confirm your own declaration for the changed wording.")
            declaration = policy_proposals.DECLARATION
    elif from_law or not item["show_words"]:
        raise discussion.DiscussionUnavailable()

    child = uuid5(request_uuid,"independent")
    values = dict(source_child=thread_uuid,child=child,proposer=actor.pk,actor_epoch=actor.access_epoch,
                  changed_words=changed_words,declaration=declaration,base_is_law=from_law)
    return _start_personal(credential, organism_uuid, circle_uuid, thread_uuid, request_uuid, board, item["purpose"], values)


@transaction.atomic
def restart_available(credential, thread, result):
    actor = discussion._actor(credential)
    row, = discussion._rows("SELECT public.c500_can_restart_payment(%s,%s,%s) AS allowed", [result, thread, actor.pk])
    return row["allowed"]


@transaction.atomic
def restart_payment(*, credential, organism_uuid, circle_uuid, thread_uuid, result_uuid, request_uuid):
    """Start a separate personal Suggestion under the rules in force, from this specific result."""
    discussion._actor(credential)
    cq._lock(request_uuid, organism_uuid)
    actor, board = policy_proposals._admit(credential, organism_uuid, circle_uuid, thread_uuid, result_uuid)
    if not restart_available(credential, thread_uuid, result_uuid):
        raise discussion.DiscussionUnavailable()
    values = dict(source_child=thread_uuid, child=uuid5(request_uuid, "independent"), proposer=actor.pk,
                  actor_epoch=actor.access_epoch, changed_words=None, declaration=None, base_is_law=False)
    return _start_personal(credential, organism_uuid, circle_uuid, thread_uuid, request_uuid, board, "PAYMENT",
                           values, origin_result=result_uuid)


def _start_personal(credential, organism_uuid, circle_uuid, thread_uuid, request_uuid, board, purpose, values,
                    *, origin_result=None):
    child = values["child"]
    values["origin_result"] = origin_result
    prior = discussion._rows("""SELECT source_child,child,proposer,actor_epoch,changed_words,declaration,base_is_law,origin_result
                                 FROM public.core_c500alternative WHERE request_uuid=%s""",[request_uuid])
    if prior:
        if prior[0]==values:
            return child
        raise policy_proposals.ProposalRefused("That form has already been used for different words.")
    policy_proposals.require_open(board["organism_id"])
    category, = discussion._rows("SELECT category_uuid FROM public.core_discthread WHERE thread_uuid=%s",[thread_uuid])
    discussion_posts.start_topic(credential=credential,organism_uuid=organism_uuid,circle_uuid=circle_uuid,
        category_uuid=category["category_uuid"],thread_uuid=child,post_uuid=uuid5(child,"opening"),
        request_uuid=uuid5(child,"personal-start"),topic_type="SUGGESTION",
        title="Policy change" if purpose=="POLICY" else "Payment decision",
        markdown="I suggest that the Board considers this part separately.")
    discussion._rows("""INSERT INTO public.core_c500alternative
        (request_uuid,source_child,child,proposer,actor_epoch,changed_words,declaration,base_is_law,origin_result)
        VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)""",[request_uuid,*values.values()])
    return child

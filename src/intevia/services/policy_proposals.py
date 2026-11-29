"""A held Policy revision records a personal signature without minting a law version."""
from uuid import UUID

from django.db import IntegrityError, transaction

from src.intevia.services import care_discussion, cq_reads, discussion, discussion_posts


DECLARATION = "I wrote the changes shown here. The contributor list above is complete."


class ProposalRefused(ValueError):
    """A reviewed basis, request or declaration no longer matches."""


def _admit(credential, org, circle, thread, result):
    """Admit the writing trustee and, independently, any originating Topic and result."""
    actor = discussion._actor(credential)
    board = discussion._audience(actor, org, circle)
    if (board["circle_kind"] != "GOVERNANCE" or board["reads_without_board_place"]
            or board["member_state"] != "ACTIVE"):
        raise discussion.DiscussionUnavailable()
    if thread is not None:
        page = discussion_posts.read_thread(credential=credential, organism_uuid=org,
                                           circle_uuid=circle, thread_uuid=thread)
        if not page["posts"] or page["posts"][0].get("markdown") is None:
            raise discussion.DiscussionUnavailable()
    if result is not None:
        cq_reads.result_post(credential=credential, organism_uuid=org, circle_uuid=circle,
                             thread_uuid=thread, result_uuid=result, governance_only=True)
    return actor, board


def require_open(organism_pk):
    """Use the same locked decision as the database guard after admitting the trustee."""
    try:
        with transaction.atomic():
            discussion._rows("SELECT public.c500_require_open(%s)", [organism_pk])
    except IntegrityError as error:
        code = getattr(getattr(error.__cause__, "diag", None), "message_primary", None)
        if code in {"C500_RECOVERY", "C500_ENDED"}:
            raise ProposalRefused(discussion.MESSAGES[code]) from error
        raise


@transaction.atomic
def sign_revision(*, credential, organism_uuid, circle_uuid, binding, head, text_basis,
                  origin_kind, origin_thread=None, origin_result=None, request_uuid,
                  wording, author_ids, affirm):
    """Hold exactly the reviewed words and roster. Identical replay returns the same receipt."""
    if (affirm is not True or not isinstance(request_uuid, UUID) or not isinstance(wording, str)
            or not wording.strip() or "\x00" in wording):
        raise ProposalRefused("Review the wording and confirm your declaration.")
    actor, board = _admit(credential, organism_uuid, circle_uuid, origin_thread, origin_result)
    record = dict(request_uuid=request_uuid, organism_id=board["organism_id"], board_uuid=board["board_uuid"],
                  basis_kind="REVISION", binding_id=binding, head_id=head, text_basis_id=text_basis,
                  origin_kind=origin_kind, origin_thread=origin_thread, origin_result=origin_result,
                  author_id=actor.pk, author_epoch=actor.access_epoch, author_ids=list(author_ids),
                  wording=wording, declaration_code="C500_R4_1", declaration=DECLARATION)
    columns = ", ".join(record)
    prior = discussion._rows(f"SELECT {columns} FROM public.core_heldpolicyproposal WHERE request_uuid=%s",
                             [request_uuid])
    if prior:
        if prior[0] != record:
            raise ProposalRefused("This request already recorded different words or details.")
        return request_uuid
    require_open(board["organism_id"])
    try:
        with transaction.atomic():
            discussion._rows(f"INSERT INTO public.core_heldpolicyproposal ({columns}) VALUES ("
                             + ", ".join(["%s"] * len(record)) + ")", list(record.values()))
    except IntegrityError as exc:
        if "C500_UNAVAILABLE" in str(exc):
            raise discussion.DiscussionUnavailable() from None
        if "C500_STALE" in str(exc) or "C500_SIGNATURE" in str(exc):
            raise ProposalRefused("Review the current Policy and its contributors.") from None
        raise
    return request_uuid


@transaction.atomic
def start_revision(*, title, alternative_to=None, **signature):
    """Open an ordinary human Suggestion with private proposed wording held separately."""
    from uuid import uuid5

    if signature["origin_kind"] not in {"POLICY", "RESULT"}:
        raise ProposalRefused("Choose a Policy or a decided vote.")
    org = signature["organism_uuid"]
    circle = signature["circle_uuid"]
    credential = signature["credential"]
    receipt = sign_revision(**signature)
    prior = discussion._rows("""SELECT s.thread_uuid, s.alternative_to, t.title
        FROM public.core_policyproposalstart s JOIN public.core_discthread t USING(thread_uuid)
        WHERE s.proposal_id=%s""", [receipt])
    if prior:
        if prior[0]["title"] != title or prior[0]["alternative_to"] != alternative_to:
            raise ProposalRefused("The same form already started a different Suggestion.")
        return prior[0]["thread_uuid"]
    if alternative_to is not None:
        _admit(credential, org, circle, alternative_to, None)
    _, admitted_board = _admit(credential, org, circle, None, None)
    require_open(admitted_board["organism_id"])
    categories = discussion.board_categories(credential=credential, organism_uuid=org, circle_uuid=circle,
                                              governance_only=True)["categories"]
    destination = next((c for c in categories if c["functional_code"] == "DISCUSSION" and c["can_start_topic"]), None)
    if destination is None:
        raise discussion.DiscussionUnavailable()
    thread = uuid5(receipt, "policy-topic")
    discussion_posts.start_topic(credential=credential, organism_uuid=org, circle_uuid=circle,
        category_uuid=destination["category_uuid"], thread_uuid=thread, post_uuid=uuid5(receipt, "opening"),
        request_uuid=uuid5(receipt, "start"), title=title, topic_type="SUGGESTION",
        markdown="The Board is asked to consider a change to its Policy.")
    discussion._rows("""INSERT INTO public.core_policyproposalstart(proposal_id,thread_uuid,alternative_to)
                        VALUES (%s,%s,%s)""", [receipt, thread, alternative_to])
    if signature["origin_kind"] == "RESULT":
        care_discussion.after_commit("POLICY_SUGGESTED", receipt)
    return thread


@transaction.atomic
def withdraw_revision(*, credential, organism_uuid, circle_uuid, thread_uuid, request_uuid):
    """The author can withdraw an uninitiated revision once. Preserve the held signature."""
    actor, board = _admit(credential, organism_uuid, circle_uuid, thread_uuid, None)
    rows = discussion._rows("""SELECT h.author_id FROM public.core_policyproposalstart s
        JOIN public.core_heldpolicyproposal h ON h.request_uuid=s.proposal_id
        WHERE s.thread_uuid=%s AND h.board_uuid=%s FOR UPDATE OF s""", [thread_uuid, board["board_uuid"]])
    if not rows or rows[0]["author_id"] != actor.pk:
        raise discussion.DiscussionUnavailable()
    prior = discussion._rows("SELECT request_uuid,reason FROM public.core_policyproposalend WHERE thread_uuid=%s",
                             [thread_uuid])
    if prior:
        if prior[0] != {"request_uuid": request_uuid, "reason": "WITHDRAW"}:
            raise ProposalRefused("This Suggestion has already ended.")
        return request_uuid
    require_open(board["organism_id"])
    discussion._rows("""INSERT INTO public.core_policyproposalend(thread_uuid,request_uuid,reason,actor_id,actor_epoch)
                        VALUES (%s,%s,'WITHDRAW',%s,%s)""", [thread_uuid, request_uuid, actor.pk, actor.access_epoch])
    return request_uuid


def destination(credential, org, *, circle=None, thread=None, result=None):
    """Release the actual Board destination only to a trustee who can start there."""
    rows = discussion._rows("""SELECT c.circle_uuid FROM public.core_circle c
        JOIN public.core_livingorganism o ON o.id=c.parent_organism_id
        JOIN public.core_discboard b ON b.circle_id=c.id AND b.organism_id=o.id
        WHERE o.organism_id=%s AND NOT o.platform_root AND c.kind='GOVERNANCE'
        AND (%s::uuid IS NULL OR c.circle_uuid=%s)""", [org, circle, circle])
    if len(rows) != 1:
        raise discussion.DiscussionUnavailable()
    circle = rows[0]["circle_uuid"]
    actor, board = _admit(credential, org, circle, thread, result)
    listed = discussion.board_categories(credential=credential, organism_uuid=org, circle_uuid=circle,
                                         governance_only=True)
    if not any(c["can_start_topic"] and c["functional_code"] == "DISCUSSION" for c in listed["categories"]):
        raise discussion.DiscussionUnavailable()
    if result and not discussion._rows("""SELECT 1 WHERE public.c500_origin_ok(%s,%s,
        ROW('RESULT',%s,%s)::public.c500_origin)""", [board["organism_id"], board["board_uuid"], thread, result]):
        raise discussion.DiscussionUnavailable()
    return actor, board


def current_basis(org_id, law):
    """Compare released law to both the current binding and physical head, at the read cut."""
    return bool(discussion._rows("""SELECT 1 WHERE public.c500_revision_current(%s,
        ROW('REVISION',%s,%s,%s)::public.c500_basis,public.intevia_clock_statement())""",
        [org_id, law["binding"], law["version"], law["version"]]))


def topic_instrument(credential, org, circle, thread):
    """Called after the Topic read. Expose held wording only to its own admitted writer."""
    rows = discussion._rows("""SELECT h.binding_id, v.version_number, e.reason,
        i.credential_id=%s AS own,
        CASE WHEN i.credential_id=%s THEN h.wording END AS own_wording
        FROM public.core_policyproposalstart s JOIN public.core_heldpolicyproposal h ON h.request_uuid=s.proposal_id
        JOIN public.core_identity i ON i.id=h.author_id
        JOIN public.core_libraryresourceversion v ON v.id=h.text_basis_id
        JOIN public.core_discboard b ON b.board_uuid=h.board_uuid
        JOIN public.core_circle c ON c.id=b.circle_id JOIN public.core_livingorganism o ON o.id=b.organism_id
        LEFT JOIN public.core_policyproposalend e USING(thread_uuid)
        WHERE s.thread_uuid=%s AND c.circle_uuid=%s AND o.organism_id=%s""",
        [credential.pk, credential.pk, thread, circle, org])
    return rows[0] if rows else None

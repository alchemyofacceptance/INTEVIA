"""Direction 501: one current root appointment, with exact, dated commands."""
from uuid import UUID
from django.db import DatabaseError, connection, transaction
from core import models, support
from src.intevia.services.discussion import _rows

CHANGED = "The Privacy Coordinator's office has changed since you opened this page. Open it again. Nothing was changed."
AUTHORITY = "You cannot make this change to the Privacy Coordinator's office. Nothing was changed."
NOMINEE = "Choose a current member of INTEVIA's own organisation. Nothing was changed."
CONFLICT = "A person with an open request to remove their data cannot take this office. Nothing was changed."
NO_FOUNDER = "The office of Founder & Steward has no holder to take this office back. Nothing was changed."
OWN_REQUEST = "You cannot decide or carry out your own request. Another Privacy Coordinator does that. Nothing was changed."
REFUSALS = {"PRIVACY_501_CHANGED": CHANGED, "PRIVACY_501_AUTHORITY": AUTHORITY,
            "PRIVACY_501_NOMINEE": NOMINEE, "PRIVACY_501_CONFLICT": CONFLICT,
            "PRIVACY_501_NO_FOUNDER": NO_FOUNDER}


def lock_root():
    """Use the same root lock as the writer before a privacy-team mutation."""
    if not connection.in_atomic_block:
        return  # Read-only callers consult the current holder; mutation callers are atomic.
    root = models.LivingOrganism.objects.filter(platform_root=True).first()
    if root is not None:
        with connection.cursor() as cursor:
            cursor.execute("SELECT public.s015_lock_organisms(ARRAY[%s]::uuid[])", [root.organism_id])


def snapshot():
    """Current qualified holder, Founder & Steward, pending nominee, and exact revision."""
    rows = _rows("""
      SELECT lo.id AS root_id,lo.organism_id,
        h.assignment_id AS holder,h.head_id AS head,h.identity_id AS holder_identity,
        f.identity_id AS founder_identity, f.membership_id AS founder_member,
        p.act_uuid AS proposal,p.nominee_id AS nominee_member,m.identity_id AS nominee_identity,
        (SELECT act_uuid FROM public.core_privacyofficeact WHERE root_id=lo.id ORDER BY ordinal DESC LIMIT 1) AS revision
      FROM public.core_livingorganism lo
      LEFT JOIN LATERAL public.privacy_501_seats(lo.id,'INTEVIA_PRIVACY_COORDINATOR',public.intevia_clock_statement()) h ON true
      LEFT JOIN LATERAL public.privacy_501_seats(lo.id,'INTEVIA_FOUNDER_STEWARD',public.intevia_clock_statement()) f ON true
      LEFT JOIN public.core_privacyofficeact p ON p.act_uuid=public.privacy_501_pending(lo.id)
      LEFT JOIN public.core_organismmembership m ON m.id=p.nominee_id
      WHERE lo.platform_root
    """)
    return rows[0] if len(rows) == 1 else None


def command(identity, operation, *, key, holder, head, revision=None, proposal=None, nominee=None, epoch=None):
    """Transport a checked actor's press; only the database can write the office."""
    if identity is None or operation not in {"PROPOSE", "ACCEPT", "DECLINE", "TAKE_BACK", "RESIGN"}:
        raise support.Refused(AUTHORITY)
    try:
        key = UUID(str(key))
        revision = UUID(str(revision)) if revision else None
        proposal = UUID(str(proposal)) if proposal else None
        holder, head = int(holder), int(head)
        nominee = int(nominee) if nominee else None
        epoch = int(epoch) if epoch is not None else identity.access_epoch
    except (TypeError, ValueError, OverflowError):
        raise support.Refused(CHANGED)
    if epoch != identity.access_epoch:
        raise support.Refused(CHANGED)
    try:
        with transaction.atomic(), connection.cursor() as cursor:
            lock_root()  # In a statement of its own: the act then reads the time after any wait, not before it.
            cursor.execute("SELECT public.privacy_501_command(%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                           [key, identity.pk, epoch, operation, holder, head, revision, proposal, nominee])
            result = cursor.fetchone()[0]
            if operation == "DECLINE" and result == "RECORDED":
                from core.home_notices import tell
                tell("privacy", key)
            return result
    except DatabaseError as exc:
        cause = getattr(exc, "__cause__", None)
        marker = getattr(getattr(cause, "diag", None), "message_primary", None)
        raise support.Refused(REFUSALS.get(marker, CHANGED)) from exc

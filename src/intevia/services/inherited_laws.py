"""Enter INTEVIA's inherited laws on a site: both charters, and the platform's Board minimum of three."""
import json
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from uuid import uuid5

from django.db import connection, transaction

from core import models
from src.intevia.services import charter_entry
from src.intevia.services.contribution_authority import ContributionAuthority
from src.intevia.services.law_acts import AdoptLawCommand, LawProposal, OrganismLawService
from src.intevia.services.library_service import LibraryService


class InheritedLawRefused(RuntimeError):
    pass


@dataclass(frozen=True)
class ApprovedLaw:
    # What the Human Governor approved: the law's Library name, its text's file under
    # docs/constitution with its size and SHA-256, its class, and the SHA-256 of his approval.
    resource: str
    filename: str
    size: int
    digest: str
    law_class: str
    approval: str


# The platform's Board minimum of three. He approved its words on 24 December 2026 (capture WV, ruling WV2:
# "Approved."); the approval pinned here is that capture's SHA-256. The Library name and the class were set
# with the pin (direction 184): the class is the charters' own.
PLATFORM_MINIMUM = ApprovedLaw(
    "intevia:law:minimum-of-three", "BOARD_MINIMUM_OF_THREE.json", 219,
    "cc6b98a0be3928333007227701453711625ec13e4d42def55d6d521e60109545", "ARTICLE",
    "64c0dbf39ea5697dedd5f37d6eb17c83cefe83279f9940761580afcfd208310d")
# The one provision the Board rule (public.c108_board_makeup) reads as a platform minimum of three.
PROVISION = {"board_makeup": {"minimum": 3}}
NOT_APPROVED = ("No text for the Board minimum of three is approved. Missing: its Library name, its file, "
                "size and SHA-256, its class, and the Human Governor's approval.")
_TEXTS = Path(__file__).resolve().parents[3] / "docs" / "constitution"
_ACTIONS = ("create_library_resource", "publish_library_resource")


def root():
    return models.LivingOrganism.objects.filter(platform_root=True).first()


def founder_office(lo, person):
    with connection.cursor() as cursor:
        cursor.execute("SELECT public.r_founder_office(%s,%s,public.intevia_clock_statement(),"
                       "public.intevia_clock_statement())", [lo.pk, person.pk])
        return cursor.fetchone()[0]


class FounderStewardLibraryAuthority(ContributionAuthority):
    # Real office facts in place of a role row: only the effective Founder Steward, and only for
    # the named inherited laws, may create and publish their Library text.
    def __init__(self, references):
        self.references = frozenset(references)

    def evaluate(self, *, identity, action, target, timestamp):
        reference = target if isinstance(target, str) else target.resource_id
        if action not in _ACTIONS or reference not in self.references:
            raise InheritedLawRefused("This authority covers only the publication of INTEVIA's inherited laws.")
        with transaction.atomic():
            actor = models.Identity.objects.select_for_update().select_related("credential").filter(
                credential=identity).first()
            lo = root()
            if (actor is None or lo is None or actor.access_state != models.Identity.AccessState.ACTIVE
                    or not actor.credential.is_active or actor.pk != lo.founder_identity_id):
                raise InheritedLawRefused("Only the effective Founder Steward may enter INTEVIA's inherited laws.")
            office = founder_office(lo, actor)
            if office is None:
                raise InheritedLawRefused("Only the effective Founder Steward may enter INTEVIA's inherited laws.")
        return actor, f"founder-steward-office:{office}"


def _sets_minimum(content):
    # True where the Board rule would count this text as declaring a minimum, usable or not.
    try:
        document = json.loads(content)
    except ValueError:
        return False
    makeup = document.get("board_makeup") if isinstance(document, dict) else None
    return isinstance(makeup, dict) and "minimum" in makeup


def inherited(lo):
    # Every inherited law in force now, as the law register itself reads it.
    with connection.cursor() as cursor:
        cursor.execute("""
            SELECT r.resource_id, law.version_number, law.class_name, v.content
              FROM public.l_laws_at(%s,public.intevia_clock_statement(),public.intevia_clock_statement()) law
              JOIN public.core_libraryresource r ON r.id=law.resource
              JOIN public.core_libraryresourceversion v ON v.id=law.version
             WHERE law.inherited ORDER BY r.resource_id, law.version_number
        """, [lo.organism_id])
        return [dict(resource=name, version=number, law_class=class_name,
                     digest=sha256(content.encode("utf-8")).hexdigest(), sets_minimum=_sets_minimum(content))
                for name, number, class_name, content in cursor.fetchall()]


def board_rule_sample():
    # The Board rule as one organisation reads it, where one exists besides INTEVIA's own.
    from core.demonstration import private_ids
    lo = models.LivingOrganism.objects.filter(platform_root=False).exclude(pk__in=private_ids()).order_by("pk").first()
    if lo is None:
        return None
    with connection.cursor() as cursor:
        cursor.execute("SELECT p->>'minimum', p->>'problem' FROM public.c108_board_makeup(%s,"
                       "public.intevia_clock_statement(),public.intevia_clock_statement()) p", [lo.pk])
        return cursor.fetchone()


def enter_charters(credential, lo):
    # One request id for a site, so an interrupted entry finishes and a repeat returns the same receipts.
    return charter_entry.enter_constitutional_charters(
        credential=credential,
        library_authority=FounderStewardLibraryAuthority(c.resource for c in charter_entry.CHARTERS),
        request_id=uuid5(lo.organism_id, "inherited-laws:charters"))


def _approved_text(slot):
    try:
        data = (_TEXTS / slot.filename).read_bytes()
        text = data.decode("utf-8")
    except (OSError, UnicodeDecodeError):
        raise InheritedLawRefused("The approved text of the Board minimum is missing or unreadable.") from None
    if len(data) != slot.size or sha256(data).hexdigest() != slot.digest:
        raise InheritedLawRefused("The bytes of the Board minimum differ from the approved text.")
    try:
        document = json.loads(text)
    except ValueError:
        document = None
    # The provision alone, or the provision with a title and the words a person reads beside it. The Board
    # rule reads the provision from either; nothing else may be in the text.
    readable = (isinstance(document, dict) and set(document) == {"board_makeup", "title", "words"}
                and all(isinstance(document[key], str) and document[key].strip() for key in ("title", "words")))
    if document != PROVISION and not (readable and document["board_makeup"] == PROVISION["board_makeup"]):
        raise InheritedLawRefused("The approved text does not set a Board minimum of exactly three in the form "
                                  "the Board rule reads.")
    return text


NOT_OPEN = ("INTEVIA is not open for new organisations yet. It opens once INTEVIA's own organisation is founded "
            "and its first laws are in force. Nothing has changed.")


class NotOpenYet(InheritedLawRefused):
    """Refuses the founding of an organisation before the site is open for one."""
    # No organisation but INTEVIA's own is founded before the opening.
    pass


def opening(terms):
    """Lists, a plain line each, what still stands between this site and its first ordinary founding; an empty list
    means it is open. Disposable test terms are never held back."""
    # What still stands between this site and its first ordinary founding, each in a plain line. Empty when open.
    #
    # INTEVIA's own organisation comes first, then both charters and the minimum of three (captures BS3, WU3 to
    # WU5). The rule binds where the terms are real: a disposable test database founds under disposable terms and
    # has no such laws.
    if terms is not None and terms.is_fixture:
        return []
    lo = root()
    if lo is None:
        return ["INTEVIA's own organisation is not founded on this site."]
    laws = inherited(lo)
    names = {law["resource"] for law in laws}
    waiting = [f"The charter {charter.resource} is not in force." for charter in charter_entry.CHARTERS
               if charter.resource not in names]
    if not any(law["sets_minimum"] for law in laws):
        waiting.append("The minimum of three is not in force.")
    return waiting


def require_open(terms_version_uuid):
    """Refuses a founding with NotOpenYet while the site is not yet open under these terms."""
    # Refuse a founding before the opening. Read outside any transaction, before the founding begins.
    terms = models.PlatformTermsVersion.objects.filter(terms_version_uuid=terms_version_uuid).first()
    if opening(terms):
        raise NotOpenYet(NOT_OPEN)


def _published(credential, lo, slot, text):
    evidence = "human-governor:sha256:" + slot.approval
    library = LibraryService(authority=FounderStewardLibraryAuthority([slot.resource]))
    with transaction.atomic():
        models.LivingOrganism.objects.select_for_update().get(pk=lo.pk)
        resource = models.LibraryResource.objects.select_for_update().filter(resource_id=slot.resource).first()
        if resource is None:
            resource = library.create_resource(identity=credential, resource_id=slot.resource, content=text,
                                               exact_content=True, evidence_reference=evidence)
            library.transition_resource(identity=credential, resource_id=slot.resource,
                                        command="publish_library_resource",
                                        evidence_reference=evidence + ":publication")
        version = models.LibraryResourceVersion.objects.filter(resource=resource, version_number=1).first()
        if (version is None or sha256(version.content.encode("utf-8")).hexdigest() != slot.digest
                or not version.evidence_references.filter(reference=evidence, reference_type="creation").exists()
                or not resource.transitions.filter(version=version, command="publish_library_resource",
                                                   to_state="published").exists()):
            raise InheritedLawRefused("Cannot establish the publication of the approved Board minimum.")
        return version.version_number


def adopt_minimum(credential, lo):
    slot = PLATFORM_MINIMUM
    if slot is None:
        raise InheritedLawRefused(NOT_APPROVED)
    text = _approved_text(slot)
    others = [law["resource"] for law in inherited(lo) if law["sets_minimum"] and law["resource"] != slot.resource]
    if others:
        # Two platform minimums make the Board rule unusable for every organisation.
        raise InheritedLawRefused(f"Another inherited law already sets a Board minimum ({others[0]}). "
                                  "A second would close every Board. Nothing was adopted.")
    if connection.in_atomic_block or not connection.get_autocommit():
        raise InheritedLawRefused("Start the adoption outside a transaction so LAW intake can commit.")
    version = _published(credential, lo, slot, text)
    coordinate = f"{slot.resource}:PLATFORM"
    key = "platform-board-minimum:" + str(uuid5(lo.organism_id, coordinate))
    proposal = LawProposal(organism=lo.organism_id, resource=slot.resource, proposal=uuid5(lo.organism_id, coordinate),
                           scope="PLATFORM", operation="ADOPT", intent="ADOPT", law_class=slot.law_class,
                           version=version, requested_route="FOUNDER_STEWARD")
    result = OrganismLawService().adopt_law(AdoptLawCommand(
        credential=credential, proposal=proposal, request_reference=key, idempotency_key=key))
    if result.status != "ADOPT" or result.route != "FOUNDER_STEWARD":
        raise InheritedLawRefused(result.message or "The Founder Steward's adoption of the Board minimum was refused.")
    return result

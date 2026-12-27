"""A law's first version: its particulars, its publication for the Board's vote, and how it is labelled until adopted.

Publishing makes no law. A first version published here is in force only when the Board's
adoption vote is won (migration 0191); until then every reader is told "Proposed. Not in force."
"""
import json
from uuid import uuid5

from django.db import transaction

from core import models
from src.intevia.services import cq, discussion, discussion_posts, law_acts, library_policy
from src.intevia.services.law_acts import LawProposal

FAMILIES = {"CORE": "Core", "GOVERNANCE": "Governance", "MANAGEMENT": "Management"}
CLASSES = {"POLICY": "Policy", "BYLAW": "Bylaw"}
PROPOSED = "Proposed. Not in force."
# Kept on the result by the database (migration 0304), and read back on the Topic word for word.
WORDS_MOVED = "The words the Board voted on no longer say what this law says, so it is not in force. Ask the Board again."
AGAIN = "It is put to the Board again, with the same words."


def reference(law_class, key):
    """The name a first version is kept by, the same on every press of one page."""
    return law_class.lower() + "-" + uuid5(key, "reference").hex


def draft(*, credential, organism_uuid, key, law_class, content, family="", agreed_by=None, agreed_on=None):
    """Draft version 1 with exactly the words given, and record its particulars beside it.

    With ``agreed_by`` it is a document the organisation already has: the person records it and
    claims no authorship (library_policy.draft_own_document keeps who agreed it and when).
    """
    identity = models.Identity.objects.get(credential=credential)
    names = dict(credential=credential, organism_uuid=organism_uuid, request_uuid=uuid5(key, "draft"),
                 resource_reference=reference(law_class, key), content=content)
    if agreed_by:
        version = library_policy.draft_own_document(**names, agreed_by=agreed_by, agreed_on=agreed_on,
                                                    route="COORDINATOR_ROUTE")
    else:
        version = library_policy.draft_policy(**names, route="COORDINATOR_ROUTE", authors=[identity.identity_id],
                                              declare_own_authorship=True)
    models.LawParticulars.objects.get_or_create(
        resource_id=version.resource_id,
        defaults=dict(organism=models.LivingOrganism.objects.get(organism_id=organism_uuid), law_class=law_class,
                      family=family, entered_by=identity))
    return version


def publish(*, credential, organism_uuid, key, version):
    return library_policy.publish_policy(credential=credential, organism_uuid=organism_uuid, route="COORDINATOR_ROUTE",
                                         version_id=version.pk, request_uuid=uuid5(key, "publication"))


def record(*, credential, organism_uuid, key, law_class, content, family="", agreed_by=None, agreed_on=None):
    """Draft, publish and adopt a first version by the person main lets adopt alone. Returns the law's binding.

    Main decides who that is: the Organisation Coordinator before the Board opens, or the one
    member of a new organisation (route SOLE_MEMBER_COORDINATOR). Anyone else is refused by main.
    """
    scope = dict(credential=credential, organism_uuid=organism_uuid)
    version = draft(**scope, key=key, law_class=law_class, content=content, family=family, agreed_by=agreed_by,
                    agreed_on=agreed_on)
    publish(**scope, key=key, version=version)
    binding = uuid5(key, "binding")
    receipt = law_acts.OrganismLawService().adopt_law(law_acts.AdoptLawCommand(
        credential=credential, idempotency_key=uuid5(key, "adoption").hex,
        request_reference="law:" + uuid5(key, "adoption").hex,
        proposal=LawProposal(organism=organism_uuid, resource=version.resource.resource_id, proposal=binding,
                             law_class=law_class, operation="ADOPT", intent="ADOPT", version=1)))
    if receipt.status != "ADOPT":
        raise library_policy.PolicyRefused(receipt.message or "This could not be adopted.")
    return binding


def kept(*, credential, organism_uuid, key, law_class):
    """What a press with this key has already kept, or None: the first version's words, who agreed them and when,
    its family, whether this person began it, and the law it became, if it has. A press can stop after the words
    are kept and before they are adopted, because the adoption is one of main's top-level commands."""
    rows = discussion._rows("""
        SELECT r.id AS resource, v.id AS version, v.content, m.agreed_by, m.agreed_on, p.family,
               i.credential_id IS NOT DISTINCT FROM %s AS mine, b.binding_uuid AS binding, b.binding_uuid IS NOT NULL AS adopted
          FROM public.core_libraryresource r
          JOIN public.core_libraryresourceversion v ON v.resource_id=r.id AND v.version_number=1
          JOIN public.core_libpolicyversion m ON m.version_id=v.id
          JOIN public.core_identity i ON i.id=m.actor_id
          JOIN public.core_livingorganism lo ON lo.id=m.organism_id
          LEFT JOIN public.core_lawparticulars p ON p.resource_id=r.id
          LEFT JOIN public.core_organismlawbinding b ON b.version_id=v.id AND b.organism_id=lo.id
         WHERE r.resource_id=%s AND lo.organism_id=%s ORDER BY b.adoption_event_id""",
                           [credential.pk, reference(law_class, key), organism_uuid])
    return rows[0] if rows else None


def set_family(*, credential, resource_pk, family):
    """Change the family of a Policy that is not yet in force, for the person who began it. True where it was changed.

    The page's key is no permission. Who began it, and whether it is law, are read together after the resource's
    lock is held. The adoption takes the same lock (law_acts), so neither can pass between the reading and the writing."""
    with transaction.atomic():
        models.LibraryResource.objects.select_for_update().get(pk=resource_pk)
        allowed = discussion._rows("""
            SELECT EXISTS(SELECT FROM public.core_libpolicyversion m
                            JOIN public.core_libraryresourceversion v ON v.id=m.version_id AND v.version_number=1
                            JOIN public.core_identity i ON i.id=m.actor_id
                           WHERE v.resource_id=%s AND i.credential_id=%s)
               AND NOT EXISTS(SELECT FROM public.core_organismlawbinding b WHERE b.resource_id=%s) AS yes""",
                                   [resource_pk, credential.pk, resource_pk])[0]["yes"]
        if allowed:
            models.LawParticulars.objects.filter(resource_id=resource_pk).update(family=family)
        return allowed


def attachment(*, organism_uuid, reference, law_class, text, proposal):
    """The adoption the Board votes on: this exact published text, as a law with no earlier version."""
    spec = LawProposal(organism=organism_uuid, resource=reference, version=1, proposal=proposal, law_class=law_class,
                       operation="ADOPT", intent="ADOPT", scope="LIVING_ORGANISM")
    return {"kind": "LAW", "spec": spec.content(), "text": text}


def _day(value):
    return f"{value.day} {value:%B %Y}"


def line(resource_pk):
    """The line shown beneath a law's text, or nothing where no particulars were recorded."""
    row = models.LawParticulars.objects.filter(resource_id=resource_pk).first()
    if row is None:
        return ""
    from src.intevia.services import person_names
    name = person_names.shown(row.entered_by)
    parts = [f"{FAMILIES[row.family]} {CLASSES[row.law_class]}." if row.family in FAMILIES else CLASSES[row.law_class] + "."]
    parts.append(f"Entered in INTEVIA by {name} on {_day(row.entered_at)}.")
    return " ".join(parts)


def line_for_binding(binding):
    rows = discussion._rows("SELECT resource_id FROM public.core_organismlawbinding WHERE binding_uuid=%s", [binding])
    return line(rows[0]["resource_id"]) if rows else ""


def proposed(organism_uuid, reference=None):
    """Published first versions that are not law, each with the state of its latest vote."""
    rows = discussion._rows("""
        SELECT r.id, r.resource_id AS reference, p.law_class, p.family, v.content,
               (SELECT jsonb_build_object('thread', i.thread_uuid, 'circle', c.circle_uuid,
                    'lost', (SELECT min(x.effective_at) FROM public.core_cqact x WHERE x.thread_uuid=i.thread_uuid
                              AND x.facts->'count'->>'kind' IS NOT NULL
                              AND (NOT public.cq3_qualified(x.facts->'count'->>'kind') OR x.facts->>'reason'=%s)),
                    'stopped', (SELECT jsonb_build_object('at', x.effective_at, 'how', x.operation) FROM public.core_cqact x
                                 WHERE x.thread_uuid=i.thread_uuid AND x.operation IN ('WITHDRAW','CLOSE')
                                 ORDER BY x.effective_at LIMIT 1))
                  FROM public.core_cqact i JOIN public.core_discboard b ON b.board_uuid=i.board_uuid
                  JOIN public.core_circle c ON c.id=b.circle_id
                 WHERE i.operation='INITIATE' AND i.organism_id=lo.id AND i.request#>>'{attachment,kind}'='LAW'
                   AND i.request#>>'{attachment,spec,resource}'=r.resource_id
                 ORDER BY i.ordinal DESC LIMIT 1) AS vote
          FROM public.core_lawparticulars p JOIN public.core_libraryresource r ON r.id=p.resource_id
          JOIN public.core_livingorganism lo ON lo.id=p.organism_id
          JOIN public.core_libraryresourceversion v ON v.id=r.current_version_id
         WHERE lo.organism_id=%s AND r.state='published' AND (%s::text IS NULL OR r.resource_id=%s)
           AND NOT EXISTS (SELECT FROM public.core_organismlawbinding b WHERE b.resource_id=r.id)
         ORDER BY r.id""", [WORDS_MOVED, organism_uuid, reference, reference])
    for row in rows:
        vote = row["vote"] if isinstance(row["vote"], dict) else None
        # A question withdrawn by its author, or closed by the Board's Coordinator, ends with no vote and no count
        # (direction 213). Nobody is deciding then, and the Board can be asked again, as after a vote it lost.
        lost, stopped = vote and vote.get("lost"), vote and vote.get("stopped")
        label = (f"Not adopted on {_day_text(lost)}." if lost else
                 f"{'Withdrawn' if stopped['how'] == 'WITHDRAW' else 'Closed without a vote'} on "
                 f"{_day_text(stopped['at'])}. Not in force." if stopped else PROPOSED)
        lost = lost or (stopped and stopped["at"])
        row.update(title=title(row["content"]), class_label=CLASSES[row["law_class"]],
                   vote=vote, lost=lost, stopped=stopped["how"] if stopped else "", at_vote=bool(vote and not lost), label=label)
    return rows


def title(content):
    """A law's title: the first line of its words, or the title a recorded rule carries."""
    try:
        return json.loads(content)["title"]
    except (ValueError, KeyError, TypeError):
        return content.split("\n", 1)[0]


def question(organism_uuid, reference):
    """The title and words the Board is asked with, made by the database from version 1 (public.disc_law_question).
    None for a law whose words INTEVIA does not write, such as a Bylaw that is no election rule."""
    rows = discussion._rows("SELECT public.disc_law_question(lo.id,%s,'1') AS made FROM public.core_livingorganism lo"
                            " WHERE lo.organism_id=%s", [reference, organism_uuid])
    made = rows[0]["made"] if rows else None
    return json.loads(made) if isinstance(made, str) else made


def says_it(organism_uuid, reference, heading, markdown):
    """Whether a title and words say this published version. None where INTEVIA does not write them."""
    rows = discussion._rows("SELECT public.disc_law_said(lo.id,%s,'1',%s,%s) AS said FROM public.core_livingorganism lo"
                            " WHERE lo.organism_id=%s", [reference, heading, markdown, organism_uuid])
    return rows[0]["said"] if rows else None


def not_in_force(thread):
    """For the Topic's page: why a carried vote on a first law put nothing in force, or None (migration 0304)."""
    rows = discussion._rows("""SELECT 1 AS found FROM public.core_cqact r
        JOIN public.core_cqact i ON i.thread_uuid=r.thread_uuid AND i.operation='INITIATE'
         AND i.request#>>'{attachment,kind}'='LAW' AND i.request#>>'{attachment,spec,version}'='1'
        WHERE r.thread_uuid=%s AND r.operation='SETTLE' AND r.facts->>'disposition'='NO_EFFECT' AND r.facts->>'reason'=%s LIMIT 1""",
                            [thread, WORDS_MOVED])
    return ["The vote carried.", *WORDS_MOVED.replace(". ", ".|").split("|")] if rows else None


def put(*, credential, organism_uuid, circle_uuid, category_uuid, key, reference, law_class, content, heading, markdown):
    """Open main's own Topic in the Board's discussion with the adoption of this published text attached.

    A title or words that say something else than the published version are refused, whoever asks (direction 347)."""
    if says_it(organism_uuid, reference, heading, markdown) is False:
        raise discussion.DiscussionRefused(code="DISC_POST_INPUT")
    thread = uuid5(key, "thread")
    scope = dict(credential=credential, organism_uuid=organism_uuid, circle_uuid=circle_uuid, thread_uuid=thread)
    topic = discussion_posts.start_topic(**scope, category_uuid=category_uuid, post_uuid=uuid5(key, "post"),
                                         request_uuid=uuid5(key, "topic"), title=heading, markdown=markdown,
                                         topic_type="SUGGESTION")
    cq.put_forward(**scope, version_uuid=topic["version"], request_uuid=uuid5(key, "vote"),
                   attachment=attachment(organism_uuid=organism_uuid, reference=reference, law_class=law_class,
                                         text=content, proposal=uuid5(key, "binding")))
    return thread


def put_words(thread):
    """The words an earlier vote on a law put to the Board, without the line that says it was put again."""
    rows = discussion._rows("""SELECT b.markdown FROM public.discp_posts p JOIN public.core_discbody b USING(version_uuid)
                                WHERE p.thread_uuid=%s AND p.post_number=1""", [thread])
    parts = rows[0]["markdown"].split("\n\n") if rows else []
    return "\n\n".join(part for part in parts if not part.endswith(AGAIN))


def can_put_again(row):
    """Whether this proposed law's last question has ended without adopting it, and its words can be put again."""
    return bool(row["lost"]) and (row["law_class"] != "BYLAW" or bool(put_words(row["vote"]["thread"])))


def send(*, credential, organism_uuid, circle_uuid, category_uuid, key, law_class, content, heading, markdown,
         family=""):
    """One press: draft and publish version 1, and put its adoption to the Board. A failure leaves nothing."""
    with transaction.atomic():
        scope = dict(credential=credential, organism_uuid=organism_uuid)
        version = draft(**scope, key=key, law_class=law_class, content=content, family=family)
        publish(**scope, key=key, version=version)
        return put(**scope, circle_uuid=circle_uuid, category_uuid=category_uuid, key=key,
                   reference=version.resource.resource_id, law_class=law_class, content=content, heading=heading,
                   markdown=markdown)


def _day_text(stamp):
    from datetime import datetime
    return _day(datetime.fromisoformat(str(stamp).replace("Z", "+00:00")))

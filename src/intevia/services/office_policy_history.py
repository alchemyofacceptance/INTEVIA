"""Exact adopted Policy records for an admitted office citation or law page."""
from django.db import transaction

from src.intevia.services import discussion, library_laws
from src.intevia.services._record_names import adopting_body_name, full_name_and_short_label
from src.intevia.services.office_record import _publication_row, adoption_disclosure
from src.intevia.services.policy_provenance import board_publication


@transaction.atomic
def cited_policy_records(credential, org, citation, *, board_name_allowed):
    """Walk successors of a released office basis. Every law and vote has its own destination grant."""
    if citation["relationship"] != "OFFICE_BASIS" or citation["class_name"] != "POLICY":
        return []
    scope = dict(credential=credential, organism_uuid=org)
    candidates = discussion._rows("""
        WITH RECURSIVE family AS (
            SELECT b.binding_uuid,b.resource_id,b.organism_id,b.scope_key,b.version_id,b.in_force_from
              FROM public.core_organismlawbinding b JOIN public.core_livingorganism lo ON lo.id=b.organism_id
              JOIN public.core_livingorganismevent e ON e.id=b.adoption_event_id
             WHERE lo.organism_id=%s AND b.binding_uuid=%s AND e.event_uuid=%s
               AND b.scope_kind='LIVING_ORGANISM' AND b.law_class='POLICY'
            UNION ALL
            SELECT b.binding_uuid,b.resource_id,b.organism_id,b.scope_key,b.version_id,b.in_force_from
              FROM family f JOIN public.core_organismlawbinding b ON b.predecessor_id=f.binding_uuid
               AND b.resource_id=f.resource_id AND b.organism_id=f.organism_id AND b.scope_key=f.scope_key
               AND b.law_class='POLICY'
        )
        SELECT f.binding_uuid AS binding,v.version_number FROM family f
          JOIN public.core_libraryresourceversion v ON v.id=f.version_id
         ORDER BY f.in_force_from DESC, f.binding_uuid
    """, [org, citation["binding"], citation["adoption_record"]])
    records = []
    for address in candidates:
        try:
            law, status = library_laws.our_law_version(**scope, **address)
        except library_laws.LawReadUnavailable:
            continue
        if law["library_reference"] != citation["library_reference"]:
            continue
        if citation.get("locator") and not discussion._rows(
                "SELECT 1 FROM public.l_clauses(%s) WHERE locator=%s", [law["content"], citation["locator"]]):
            continue
        end_at = None if status == "In force now" else law["effective_until"]
        facts = adoption_disclosure(credential, org, law, board_name_allowed=board_name_allowed, end_at=end_at,
                                    include_people=True)
        records.append(dict(**address, adoption=facts, act=law["act"], at=law["in_force_from"], status=status,
                            publication=board_publication(credential, org, law)))
    return records


def attach_to_office(credential, org, page, *, owner_id):
    """Join admitted facts to the page's decisions and chronological rows by their immutable identities."""
    origins = [p for p in page["provisions"] if p["relationship"] == "OFFICE_BASIS"
               and p["class_name"] == "POLICY" and p["status"] in ("cited_at_definition", "cited_and_in_force")]
    if not origins or not page["office"].get("board_full_name"):
        return
    records = {}
    # Each admitted version's binding, by the Policy it is a version of (the cited basis's stable Library reference):
    # a successor is adopted under a new binding, so the page needs this to know two versions as one Policy.
    families = page.setdefault("law_families", {})
    for origin in origins:
        for row in cited_policy_records(credential, org, origin, board_name_allowed=True):
            records[row["binding"]] = row
            if origin.get("library_reference"):
                families[row["binding"]] = origin["library_reference"]
    for provision in page["provisions"]:
        row = records.get(provision["binding"])
        if row and row["act"] == provision["adoption_record"]:
            provision["adoption"] = row["adoption"]
    decisions = {d["result_uuid"]: d for d in page["decisions"]}
    timeline = {(e["kind"], e["ilc_link"]): e for e in page["history"]}
    for row in records.values():
        facts = row["adoption"]
        law = (org, row["binding"], row["version_number"])
        publication = row.get("publication")
        if publication:
            key = ("publication", publication["fact"])
            if key not in timeline:
                timeline[key] = _publication_row(publication)
                page["history"].append(timeline[key])
            timeline[key]["law_address"] = law
        vote = facts.get("result_address")
        entry = timeline.get(("law_adoption", row["act"]))
        if entry is None:
            entry = dict(kind="law_adoption", label="Office provision adopted", at=row["at"],
                         source_link=row["binding"], ilc_link=row["act"], ilc_label="View in ILC")
            page["history"].append(entry)
        entry.update(law_address=law, attribution=facts, result_address=vote)
        if not vote:
            continue
        result = vote[-1]
        decision = decisions.get(result)
        if decision is None:
            decision = dict(purpose="standing_adoption", outcome="Carried.", label="adopted the Policy",
                            result_uuid=result, result_link=result, result_address=vote, body=vote[1],
                            effective_at=facts["vote_effective_at"], recorded_at=facts["vote_recorded_at"],
                            adopted_binding=row["binding"], adopted_version=row["version_number"])
            decisions[result] = decision
            page["decisions"].append(decision)
            page["history"].append(dict(kind="decision", at=decision["effective_at"], label="Board vote carried",
                                        source_link=result, ilc_link=result, ilc_label="View in ILC"))
        decision.update(law_address=law, attribution=facts)
    for payment in page["decisions"]:
        source = records.get(payment.get("citing_binding"))
        if source:
            payment["law_address"] = (org, source["binding"], source["version_number"])
            cut = payment["effective_at"]
            board, _ = library_laws.governance_board_names(org, cut)
            organisation, _ = full_name_and_short_label(owner_id=owner_id, cut=cut)
            payment["deciding_body_name"] = adopting_body_name(org, org, organisation, "Board vote", board)
    page["decisions"].sort(key=lambda d: d["effective_at"], reverse=True)

"""Reader-specific destinations for an adopted Policy's recorded Board publication."""

from src.intevia.services import cq_reads, discussion, library_policy, settled_policy


def result_address(scope):
    """Return the four named route coordinates of an independently released result."""
    return (scope["organism_uuid"], scope["circle_uuid"], scope["thread_uuid"], scope["result_uuid"])


def admitted_publication(credential, org, law):
    rows = library_policy._rows("""
        SELECT f.fact_uuid, f.operation_uuid, tr.id AS transition, m.author_ids,
               e.enterer_identity_id=reader.id AS own_entry
          FROM public.core_organismlawbinding b
          JOIN public.core_livingorganism lo ON lo.id=b.organism_id
          JOIN public.core_livingorganismevent e ON e.id=b.adoption_event_id AND e.living_organism_id=lo.id
          JOIN public.core_libpolicyversion m ON m.version_id=b.version_id AND m.organism_id=lo.id
          JOIN public.core_libpublicationfact f ON f.version_id=m.version_id AND f.organism_id=lo.id
               AND f.kind='PUBLICATION'
          JOIN public.core_libraryresourcetransition tr ON tr.id=f.transition_id AND tr.version_id=b.version_id
               AND tr.resource_id=b.resource_id AND tr.command='publish_library_resource' AND tr.to_state='published'
          JOIN public.core_identity reader ON reader.credential_id=%s
         WHERE lo.organism_id=%s AND b.binding_uuid=%s AND e.event_uuid=%s AND b.version_id=%s
    """, [credential.pk, org, law["binding"], law["act"], law["version"]])
    if len(rows) != 1:
        return None
    row = rows[0]
    try:
        fact = library_policy.policy_act_record(credential=credential, organism_uuid=org, act_uuid=row["fact_uuid"],
                                               at=law["in_force_from"], known_at=law["adoption_recorded_at"])
    except discussion.DiscussionUnavailable:
        return None
    if (fact["operation"], fact["act"], fact["version_id"]) != ("PUBLICATION", row["fact_uuid"], law["version"]):
        return None
    return {**row, **fact}


def _publication_result(fact, law):
    rows = library_policy._rows("""
        SELECT r.act_uuid AS result, r.thread_uuid, c.circle_uuid, i.act_uuid AS implementation,
               i.facts#>>'{domain_plan,domain}' AS domain
          FROM public.core_cqact r
          JOIN public.core_cqact i ON i.request->>'result'=r.act_uuid::text AND i.organism_id=r.organism_id
               AND i.board_uuid=r.board_uuid AND i.thread_uuid=r.thread_uuid AND i.operation='IMPLEMENT'
               AND i.facts->>'disposition'='APPLIED' AND i.facts->'domain_plan'=r.facts->'domain_plan'
          JOIN public.core_libpublicationfact f ON f.fact_uuid=%s AND f.operation_uuid=r.act_uuid
               AND f.organism_id=r.organism_id AND i.facts->'result_authority'=f.authority_source
          JOIN public.core_discboard b ON b.board_uuid=r.board_uuid AND b.organism_id=r.organism_id
          JOIN public.core_circle c ON c.id=b.circle_id AND c.parent_organism_id=r.organism_id AND c.kind='GOVERNANCE'
         WHERE r.operation='SETTLE' AND r.facts->>'disposition'='APPLIED'
           AND i.facts#>>'{domain_plan,domain}' IN ('PUBLISH_POLICY','PUBLISH_AND_ADOPT_POLICY','BUNDLED_BALLOT')
           AND i.facts#>>'{domain_plan,version}'=%s AND i.facts#>>'{domain_plan,resource}'=%s
    """, [fact["act"], str(law["version"]), str(law["resource"])])
    return rows[0] if len(rows) == 1 else None


def board_publication(credential, org, law):
    """Read this version's Board publication at adoption, then admit its result separately today."""
    if (law.get("scope_kind") != "LIVING_ORGANISM" or law["class_name"] != "POLICY"
            or law["issuer"] != org or law["inherited"]):
        return None
    fact = admitted_publication(credential, org, law)
    if fact is None:
        return None
    publication = dict(fact=fact["act"], transition=fact["transition"], version=law["version_number"],
                       at=fact["effective_at"], recorded_at=fact["recorded_at"])
    authority = fact["authority_source"]
    if authority["kind"] == "OFFICE" and authority["route"] == "COORDINATOR_ROUTE":
        return dict(publication, subject="The organisation", authority="Organisation Coordinator decision")
    if authority["kind"] != "CQ_RESULT":
        return None
    target = _publication_result(fact, law)
    if target is None:
        return None
    if target["domain"] != "PUBLISH_POLICY":
        evidence = settled_policy._adoption(target["result"], target["domain"])
        if not evidence or evidence["binding"] != law["binding"] or target["implementation"] != law["act"]:
            return None
    publication.update(subject="The Board", authority="Board vote")
    scope = dict(credential=credential, organism_uuid=org, circle_uuid=target["circle_uuid"],
                 thread_uuid=target["thread_uuid"], result_uuid=target["result"])
    try:
        result = cq_reads.result_post(**scope, governance_only=True)
    except discussion.DiscussionUnavailable:
        return publication
    if result["post_uuid"] == target["result"]:
        publication["result_address"] = result_address(scope)
        try:
            effect = cq_reads.implementation_record(**scope)["effect"]
        except discussion.DiscussionUnavailable:
            effect = None
        if effect and effect.get("implementation") == target["implementation"] and effect.get("publication") == fact["act"]:
            publication["implementation"] = target["implementation"]
    return publication

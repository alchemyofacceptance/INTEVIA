from src.intevia.services.organism_membership_service import OrganismMembershipReader


def candidate_organisations(request, person):
    # One list of candidate IDs for this Home render only. No office, admission
    # or authority travels with it. A failed read never populates the cache.
    home = getattr(getattr(request, "resolver_match", None), "url_name", None) == "shell"
    key = (person.pk, person.identity_id)
    cached = getattr(request, "_home_candidates", None) if home else None
    if cached is not None and cached[0] == key:
        return cached[1]
    ids = OrganismMembershipReader().own_organisation_ids(person)
    if home:
        request._home_candidates = (key, ids)
    return ids

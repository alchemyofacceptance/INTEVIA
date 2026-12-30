"""Resolve the six office history sources to their owning lineage records."""
from collections import Counter, defaultdict
from dataclasses import dataclass
from uuid import UUID

from django.db import transaction

from core import models
from src.intevia.services import care_assistance as care
from src.intevia.services import discussion, office_record


@dataclass(frozen=True)
class OfficeSourceAddress:
    """Identify an office history entry by four coordinates.

    organism_uuid and office_definition_uuid locate the office;
    kind names the source; key is the row's ilc_link UUID. A
    frozen dataclass compared on all four fields. Construction
    checks none of them and grants no access: each read decides
    access again.
    """
    organism_uuid: UUID
    office_definition_uuid: UUID
    kind: str
    key: UUID


# Read only the native source paired with the already admitted office row.
_NATIVE_SOURCES = {
    "law_adoption": """
        SELECT wanted.owner AS source_owner,wanted.source AS source_key,e.lineage_reference, e.event_uuid, b.version_id, b.resource_id
          FROM wanted CROSS JOIN public.core_organismlawbinding b
          JOIN public.core_livingorganismevent e ON e.id=b.adoption_event_id
               AND e.living_organism_id=b.organism_id
          LEFT JOIN public.core_cqact i ON i.act_uuid=e.event_uuid AND i.organism_id=b.organism_id
         WHERE b.organism_id=wanted.owner AND b.binding_uuid=wanted.source
           AND (e.action='ADOPT_LAW' OR (e.action='RECORD_CQ' AND i.operation='IMPLEMENT'))
    """,
    "care_observation": f"""
        SELECT wanted.owner AS source_owner,wanted.source AS source_key,e.lineage_reference, e.event_uuid, e.effective_at, e.recorded_at,
               e.composer_state='REFERENCE' AND composer.identity_id=%(care)s
                   AND e.enterer_identity_id=e.composer_identity_id AS care_entered,
               CASE WHEN e.composer_state='NOT_ESTABLISHED' AND e.composer_identity_id IS NULL
                         AND e.enterer_identity_id=o.requester_id THEN e.enterer_identity_id END AS legacy_enterer
          FROM wanted CROSS JOIN {office_record._PAIR}
          LEFT JOIN public.core_identity composer ON composer.id=e.composer_identity_id
         WHERE o.organism_id=wanted.owner AND o.provision_uuid=wanted.source AND o.event_uuid=wanted.key
           AND e.actor_state='NONE' AND e.actor_id IS NULL AND e.entry_mode='COMPOSED'
           AND e.composing_rule_reference=o.rule_reference
    """,
    "decision": """
        SELECT wanted.owner AS source_owner,wanted.source AS source_key,e.lineage_reference, a.act_uuid AS event_uuid
          FROM wanted CROSS JOIN public.core_cqact a JOIN public.core_discboard b
            ON b.board_uuid=a.board_uuid AND b.organism_id=a.organism_id
          JOIN public.core_livingorganismevent e ON e.event_uuid=a.act_uuid
            AND e.living_organism_id=b.organism_id AND e.action='RECORD_CQ'
         WHERE a.organism_id=wanted.owner AND a.act_uuid=wanted.source AND a.operation='SETTLE'
    """,
    "topic": """
        SELECT wanted.owner AS source_owner,wanted.source AS source_key,e.lineage_reference, t.creation_act AS event_uuid
          FROM wanted CROSS JOIN public.core_discthread t JOIN public.core_discpostact a ON a.act_uuid=t.creation_act
          JOIN public.core_discboard b ON b.board_uuid=a.board_uuid
          JOIN public.core_livingorganismevent e ON e.event_uuid=a.act_uuid
            AND e.living_organism_id=b.organism_id AND e.action='RECORD_DISCUSSION_POST'
         WHERE b.organism_id=wanted.owner AND t.thread_uuid=wanted.source AND a.operation='START'
    """,
    "setting_change": """
        SELECT wanted.owner AS source_owner,wanted.source AS source_key,e.lineage_reference, a.act_uuid AS event_uuid, a.enabled
          FROM wanted CROSS JOIN public.core_careassistancesettingact a
          JOIN public.core_livingorganismevent e ON e.event_uuid=a.act_uuid
            AND e.living_organism_id=a.organism_id AND e.action='SET_CARE_ASSISTANCE'
         WHERE a.organism_id=wanted.owner AND a.act_uuid=wanted.source
    """,
}


_OFFICE_KINDS = frozenset(_NATIVE_SOURCES) | {"publication"}


def address_for_row(organism_uuid, office_definition_uuid, row):
    """Return the OfficeSourceAddress of an office history row.

    None when the row's kind is not an office kind or its
    ilc_link is not a UUID. Nothing is read and no access is
    checked.
    """
    key = row["ilc_link"]
    if row["kind"] in _OFFICE_KINDS and isinstance(key, UUID):
        return OfficeSourceAddress(organism_uuid, office_definition_uuid, row["kind"], key)
    return None


def _native_rows(kind, coordinates):
    """Read one kind's native lineage rows in one query.

    coordinates are (owner id, source UUID, event UUID) triples;
    an empty list returns [] before the kind is looked up. Each
    triple is joined to its kind's native source in
    _NATIVE_SOURCES (the adoption, CARE observation pair, Board
    settlement, opening Topic post or assistance act), keeping
    rows whose event UUID is the key. A row carries
    source_owner, source_key, lineage_reference and event_uuid,
    plus the kind's own fields; for care_observation,
    care_entered and legacy_enterer.

    It checks no access and rejects nothing; the callers apply
    their own tests to the rows. A kind with no native source
    (publication) raises KeyError.
    """
    if not coordinates:
        return []
    owners, sources, keys = zip(*coordinates)
    return discussion._rows(
        "WITH wanted(owner,source,key) AS (SELECT * FROM unnest(%(owners)s::bigint[], "
        "%(sources)s::uuid[], %(keys)s::uuid[])) " + _NATIVE_SOURCES[kind]
        + " AND e.event_uuid=wanted.key",
        {"owners": list(owners), "sources": list(sources), "keys": list(keys), "care": office_record.CARE_ID},
    )


def attach_entry_addresses(credential, org, page, owner_id):
    """Give admitted history rows their ILC address, in place.

    page is the reader's office page; nothing is returned. A row
    is skipped without a mappable address. A publication gets
    its address when it has a law address or a publication
    result. Other kinds need their own gate first: a setting
    change, the organisation setting read (made once;
    SettingRefused makes those rows ineligible); a decision, its
    (ilc_link, source link) among the page's (result_uuid,
    result_link) pairs; a CARE observation, ilc_available True;
    a law adoption with a provision on the page, a version
    match, no withheld act and a known owner for its adopting
    body (the given owner_id locally, else that body's
    organisation row); a history-only law adoption, a law
    address. A Topic has no gate.

    Then one _native_rows query per kind: native rows with a
    null lineage_reference (and, for CARE, rows neither
    CARE-entered nor with a legacy enterer) are discarded, and
    exactly one remaining match sets ilc_address. If two history
    rows share a coordinate, only the last can get it. Last,
    summary-only rows (CARE Off) without an address are dropped
    from page["history"].

    An address offers the entry; opening it decides what is
    released, which may be only a known view (see
    _adoption_source).
    """
    office = page["office"]["requested_definition"]
    provisions = {(p["binding"], p["adoption_record"]): p for p in page["provisions"]}
    issuers = {p["adopting_body"] for p in provisions.values() if p["adopting_body"] != org}
    owners = {org: owner_id}
    if issuers:
        owners.update(models.LivingOrganism.objects.filter(organism_id__in=issuers)
                      .values_list("organism_id", "id"))
    setting_allowed = False
    if any(row["kind"] == "setting_change" for row in page["history"]):
        try:
            care.read_organisation_assistance(credential=credential, organism_uuid=org)
        except care.SettingRefused:
            pass
        else:
            setting_allowed = True
    decisions = {(d["result_uuid"], d["result_link"]) for d in page["decisions"]}
    coordinates = defaultdict(dict)
    for row in page["history"]:
        kind, key, source = row["kind"], row["ilc_link"], row["source_link"]
        address = address_for_row(org, office, row)
        if address is None:
            continue
        if kind == "publication":
            if row.get("law_address") or row["publication"].get("result_address"):
                row["ilc_address"] = address
            continue
        if kind == "setting_change" and not setting_allowed:
            continue
        if kind == "decision" and (key, source) not in decisions:
            continue
        if kind == "care_observation" and row.get("ilc_available") is not True:
            continue
        owner = owner_id
        if kind == "law_adoption":
            provision = provisions.get((source, key))
            if provision is None:
                if not row.get("law_address"):
                    continue
            else:
                if not provision.get("ilc_version_matches") or provision.get("ilc_act_withheld"):
                    continue
                owner = owners.get(provision["adopting_body"])
                if owner is None:
                    continue
        coordinates[kind][(owner, source, key)] = (row, address)
    for kind, candidates in coordinates.items():
        counts = Counter()
        for native in _native_rows(kind, candidates):
            if native["lineage_reference"] is None:
                continue
            if kind == "care_observation" and not native["care_entered"] and native["legacy_enterer"] is None:
                continue
            counts[(native["source_owner"], native["source_key"], native["event_uuid"])] += 1
        for coordinate, (row, address) in candidates.items():
            if counts[coordinate] == 1:
                row["ilc_address"] = address
                # The entry that this organisation's own line of records holds can be checked against its fingerprint.
                row["ilc_check"] = coordinate[0] == owner_id
    # While Off the summary itself is conditional on a readable historical entry.
    page["history"] = [row for row in page["history"] if not row.get("summary_only") or row.get("ilc_address")]


def _stored_reference(owner_id, event_uuid):
    """Return the lineage reference stored on an event.

    The LivingOrganismEvent of owner_id with event_uuid gives
    its lineage_reference. None both when there is no such event
    and when its reference is null. No access is checked.
    """
    return models.LivingOrganismEvent.objects.filter(
        living_organism_id=owner_id, event_uuid=event_uuid,
    ).values_list("lineage_reference", flat=True).first()


def lock_adoption_owners(actor, org, key):
    # An inherited reference can require two registered locks. Acquire them together
    # after the identity lock. The candidate coordinates below grant no disclosure.
    """Take the two locks an inherited adoption read needs.

    If key names a platform-scope binding of the platform root
    (or that binding's adoption event), and actor is in an
    admitted member state (_MEMBER_STATES) of org, a different
    organisation, at the statement clock: lock org and the root
    together with s015_lock_organisms, in UUID order. Otherwise
    nothing is locked. Returns None.

    Called after the identity lock and before the reader's scope
    lock. A match grants no right to see the issuer's record.
    """
    rows = discussion._rows("""
        SELECT issuer.organism_id
          FROM public.core_organismlawbinding b
          JOIN public.core_livingorganism issuer ON issuer.id=b.organism_id AND issuer.platform_root
          JOIN public.core_livingorganismevent e ON e.id=b.adoption_event_id AND e.living_organism_id=issuer.id
          JOIN public.core_livingorganism local ON local.organism_id=%s AND local.id<>issuer.id
         WHERE b.scope_kind='PLATFORM' AND (b.binding_uuid=%s OR e.event_uuid=%s)
           AND public.disc_member_state(local.id,%s,public.intevia_clock_statement())=ANY(%s::text[])
    """, [org, key, key, actor.pk, list(care._MEMBER_STATES)])
    if rows:
        discussion._rows("SELECT public.s015_lock_organisms(%s::uuid[])", [sorted({org, rows[0]["organism_id"]})])


@transaction.atomic
def resolve_office_source(*, credential, address):
    """Resolve an office address to its source.

    One transaction. None for a wrong address type or kind, or a
    non-UUID organisation, office or key; when the actor lookup,
    the scope lock or office access refuses credential
    (SettingRefused); or when no row of the reader's office
    history (with adoption facts; for a CARE observation, that
    observation's history) maps to this address. For
    law_adoption, lock_adoption_owners runs before the scope
    lock.

    Otherwise a dict with address, owner_id, row and a state. A
    publication is known ("Policy publication") with no law
    link, no publication result and no provision linking it with
    a version link; else released. A law adoption goes to
    _adoption_source. A decision whose result UUID is not among
    the page's decisions is unproved; a found decision's row
    copy gains its result and law links (and, for a standing
    adoption with a law link, adopted_version, the version
    number), then it is proved like the other kinds.

    Decision, Topic, CARE observation and setting change:
    unproved (with null event_uuid and lineage_reference) unless
    exactly one native row matches the row's link and
    _stored_reference finds its reference; a CARE observation is
    also unproved, without event fields, unless CARE-entered or
    legacy-entered, and otherwise carries the page's enabled
    flag; a setting change is known ("CARE assistance setting
    change") if the organisation setting read is refused. Else
    released, with the native fields and the reference. Other
    errors propagate.
    """
    if not isinstance(address, OfficeSourceAddress) or address.kind not in _OFFICE_KINDS:
        return None
    org, office = address.organism_uuid, address.office_definition_uuid
    if not all(isinstance(key, UUID) for key in (org, office, address.key)):
        return None
    try:
        actor = care._actor(credential)
        if address.kind == "law_adoption":
            lock_adoption_owners(actor, org, address.key)
        owner_id = care._lock_scope(org, actor)
        access = care._office_access_locked(credential, org, office, actor, owner_id)
    except care.SettingRefused:
        return None
    page, params = office_record._human_office_page(credential, org, office, actor, owner_id, access,
                                               include_adoption=True)
    rows = page["history"]
    if address.kind == "care_observation":
        rows = office_record._observation_history(credential, page, params, event_key=address.key)
    row = next((item for item in rows if address_for_row(org, office, item) == address), None)
    if row is None:
        return None
    if address.kind == "decision":
        decision = next((item for item in page["decisions"] if item["result_uuid"] == address.key), None)
        if decision is None:
            return {"address": address, "owner_id": owner_id, "row": row, "state": "unproved",
                    "event_uuid": None, "lineage_reference": None}
        row = {**row, **{field: decision[field] for field in ("result_address", "law_address") if decision.get(field)}}
        if decision.get("purpose") == "standing_adoption" and row.get("law_address"):
            row["adopted_version"] = row["law_address"][2]
    admitted = {"address": address, "owner_id": owner_id, "row": row}
    if address.kind == "publication":
        publication = row["publication"]
        if not row.get("law_address") and not publication.get("result_address"):
            if not any(p.get("publication", {}).get("fact") == address.key and p["version_link"]
                       for p in page["provisions"]):
                return {**admitted, "state": "known", "kind_name": "Policy publication"}
        return {**admitted, "state": "released", "publication": publication}
    if address.kind == "law_adoption":
        return _adoption_source(credential, admitted, page)
    native = _native_rows(address.kind, [(owner_id, row["source_link"], address.key)])
    if len(native) != 1 or native[0]["event_uuid"] != row["ilc_link"]:
        return {**admitted, "state": "unproved", "event_uuid": None, "lineage_reference": None}
    reference = _stored_reference(owner_id, native[0]["event_uuid"])
    if reference is None:
        return {**admitted, "state": "unproved", "event_uuid": None, "lineage_reference": None}

    if address.kind == "care_observation":
        if not native[0]["care_entered"] and native[0]["legacy_enterer"] is None:
            return {**admitted, "state": "unproved"}
        admitted["enabled"] = page["care"]["enabled"]
    if address.kind == "setting_change":
        try:
            care.read_organisation_assistance(credential=credential, organism_uuid=org)
        except care.SettingRefused:
            return {**admitted, "state": "known", "kind_name": "CARE assistance setting change"}
    return {**admitted, **native[0], "state": "released", "kind_name": None, "lineage_reference": reference}


def _adoption_source(credential, admitted, page):
    """Decide what an admitted law adoption entry may show.

    The page's provision with this binding and act, if any,
    gives the kind ("<tier> adoption", else "Policy adoption")
    and the issuer (its adopting body, else org). In order:

    Unproved: an issuer other than org with no organisation row
    or no provision version link; not exactly one native
    adoption event matching the key (read under the issuer's
    id); no stored reference. Known: a local provision without a
    version link; a version address missing or not (org,
    binding). Unproved: the reader's read of that version number
    differs from the native record in binding, act, version id,
    resource or issuer (or, with a provision, library
    reference); an inherited law not marked inherited.

    For an inherited law the known result gains issuer_name
    (INTEVIA for the platform root, else its name at the law's
    in-force time) and the local version address, and is
    returned when the issuer's own read raises
    LawReadUnavailable or differs; otherwise the issuer's law
    and its adoption disclosure are used from here. A local law
    takes its facts from the provision, else the row's
    attribution.

    Known, with the act (binding, version, result address), for
    a CQ_GOVERNANCE_CIRCLE law without its exact Board effect,
    local or inherited. Otherwise released: the act with body,
    route, publication and coordinator flag, the event key, its
    reference, the issuer's owner id and issuer_name (None
    locally). The local law read's refusal propagates.
    """
    address, row = admitted["address"], admitted["row"]
    org, binding = address.organism_uuid, row["source_link"]
    provision = next((p for p in page["provisions"] if p["binding"] == binding and p["adoption_record"] == address.key), None)
    kind = (provision["tier"] if provision else "Policy") + " adoption"
    owner_id = admitted["owner_id"]
    issuer = provision["adopting_body"] if provision else org
    unproved = {**admitted, "state": "unproved", "event_uuid": None, "lineage_reference": None}
    known = {**admitted, "kind_name": kind, "state": "known"}
    if issuer != org:
        issuer_row = models.LivingOrganism.objects.filter(organism_id=issuer).values("id", "platform_root").first()
        if not issuer_row or not provision["version_link"]:
            return unproved
        owner_id = issuer_row["id"]
    native = _native_rows("law_adoption", [(owner_id, binding, address.key)])
    if len(native) != 1 or native[0]["event_uuid"] != address.key:
        return unproved
    reference = _stored_reference(owner_id, address.key)
    if reference is None:
        return unproved
    version_address = row.get("law_address")
    if provision:
        if not provision["version_link"]:
            return known
        version_address = (org, binding, provision["version"])
    if not version_address or version_address[:2] != (org, binding):
        return known
    coordinates = dict(credential=credential, binding=binding, version_number=version_address[2])
    law, _ = office_record.library_laws.our_law_version(organism_uuid=org, **coordinates)
    expected = (binding, address.key, native[0]["version_id"], native[0]["resource_id"], issuer)
    fields = ("binding", "act", "version", "resource", "issuer")
    if tuple(law[k] for k in fields) != expected or (provision and law["library_reference"] != provision["library_reference"]):
        return unproved
    if issuer != org:
        if not law["inherited"]:
            return unproved
        name = ("INTEVIA" if issuer_row["platform_root"] else
                office_record.full_name_and_short_label(owner_id=owner_id, cut=law["in_force_from"])[0])
        known.update(issuer_name=name, version_address=version_address)
        try:
            issuer_law, _ = office_record.library_laws.our_law_version(organism_uuid=issuer, **coordinates)
        except office_record.library_laws.LawReadUnavailable:
            return known
        if tuple(issuer_law[k] for k in fields) != expected:
            return known
        law = issuer_law
        facts = office_record.adoption_disclosure(credential, issuer, law, board_name_allowed=True)
    else:
        facts = provision["adoption"] if provision else row["attribution"]
    act = {"binding": binding, "version": version_address[2], "result_address": facts.get("result_address")}
    if law["decision_route"] == "CQ_GOVERNANCE_CIRCLE":
        _, _, exact_effect = office_record._board_adoption(credential, issuer, law)
        if not exact_effect:
            return {**known, "act": act}
    publication = next((item["publication"] for item in page["history"]
                        if item["kind"] == "publication" and item.get("law_address") == version_address), None)
    act.update(body=facts["body"], route=facts["route"], publication=publication,
               through_coordinator=law["decision_route"] in ("COORDINATOR_ROUTE", "SOLE_MEMBER_COORDINATOR"))
    return {**admitted, "issuer_name": known.get("issuer_name"), "owner_id": owner_id,
            "row": {**row, "result_address": act["result_address"]},
            "state": "released", "kind_name": kind, "event_uuid": address.key, "lineage_reference": reference, "act": act}

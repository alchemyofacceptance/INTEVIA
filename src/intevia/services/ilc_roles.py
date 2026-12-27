"""Read the recorded roles of an independently admitted organisation event."""
from src.intevia.services.person_names import former_or_sql
from src.intevia.services import discussion
from src.intevia.services._record_names import full_name_and_short_label


_UNESTABLISHED = "Not established in this record"
_WITHHELD = "Name not available to you"
_NO_ACTOR = "No actor"


def _role_labels(event, organisation, names):
    def person(key):
        return names.get(key, _WITHHELD) if key is not None else _UNESTABLISHED

    state = event["actor_state"]
    if state == "LIVING_ORGANISM":
        actor = organisation
        if event["coordinator_choice"]:
            actor += ", acting through its Organisation Coordinator"
    elif state == "PARTY":
        actor = person(event["actor_id"])
    elif state == "NONE":
        actor = _NO_ACTOR
    else:
        actor = _UNESTABLISHED

    composer = _UNESTABLISHED
    if event["composer_state"] == "NA_TRANSPORT":
        composer = "Does not apply to this entry"
    elif event["composer_state"] == "REFERENCE":
        composer = person(event["composer_identity_id"])
    return {"Actor": actor, "Composer": composer, "Enterer": person(event["enterer_identity_id"])}


def _may_name_enterer(event, row):
    if event["action"] == "SET_CARE_ASSISTANCE":
        return bool(event["coordinator_choice"])
    if event["action"] == "RECORD_CQ":
        address = row.get("result_address")
        return bool(address and address[-1] == event["result_uuid"] and event["reporting"] == "NAMED")
    return True


def _current_names(identities):
    """Give back the names to show, by the person's key, with "Former member" for a removed person. Somebody
    with no name, or who is not found, is left out."""
    if not identities:
        return {}
    rows = discussion._rows("""
        SELECT i.id AS identity_id, __NAME__ AS display_name FROM public.core_identity i
          LEFT JOIN public.core_identityresolution r ON r.identity_id=i.id
         WHERE i.id=ANY(%s)
    """.replace("__NAME__", former_or_sql("i.id", "r.display_name")), [list(identities)])
    return {row["identity_id"]: row["display_name"] for row in rows if (row["display_name"] or "").strip()}


def observation_roles(source):
    if source["care_entered"]:
        return {"Actor": _NO_ACTOR, "Composer": "CARE", "Enterer": "CARE"}
    person = source["legacy_enterer"]
    return {"Actor": _NO_ACTOR, "Composer": _UNESTABLISHED,
            "Enterer": _current_names({person}).get(person, _WITHHELD)}


def released_event(source):
    rows = discussion._rows("""
        SELECT e.effective_at,e.recorded_at,e.actor_state,e.actor_id,e.composer_state,
               e.composer_identity_id,e.enterer_identity_id,e.action,
               (s.authority_source->>'kind'='OFFICE' AND s.authority_source->>'route'='COORDINATOR_ROUTE'
                AND s.authority_source->>'organism'=lo.organism_id::text AND s.authority_source->>'circle' IS NULL
                AND s.authority_source->>'reference'=s.office_uuid::text AND s.actor_id=s.enterer_id
                AND s.enterer_id=e.enterer_identity_id
                AND e.authority_decision_reference=public.care_setting_decision(s.authority_source,s.fingerprint))
                 AS coordinator_choice,
               r.act_uuid AS result_uuid,r.facts#>>'{reporting_rule,value}' AS reporting
          FROM public.core_livingorganismevent e
          JOIN public.core_livingorganism lo ON lo.id=e.living_organism_id
          LEFT JOIN public.core_careassistancesettingact s ON e.action='SET_CARE_ASSISTANCE'
               AND s.organism_id=lo.id AND s.act_uuid=e.event_uuid
          LEFT JOIN public.core_cqact a ON e.action='RECORD_CQ' AND a.organism_id=lo.id AND a.act_uuid=e.event_uuid
          LEFT JOIN public.core_cqact r ON r.operation='SETTLE' AND r.organism_id=a.organism_id
               AND r.board_uuid=a.board_uuid AND r.thread_uuid=a.thread_uuid
               AND ((a.operation='SETTLE' AND r.act_uuid=a.act_uuid)
                    OR (a.operation='IMPLEMENT' AND r.act_uuid::text=a.request->>'result'))
         WHERE e.living_organism_id=%s AND e.event_uuid=%s AND e.lineage_reference=%s
    """, [source["owner_id"], source["event_uuid"], source["lineage_reference"]])
    if len(rows) != 1:
        return None
    event = rows[0]
    identities = {event["actor_id"], event["composer_identity_id"], event["enterer_identity_id"]} - {None}
    if not _may_name_enterer(event, source["row"]):
        identities.discard(event["enterer_identity_id"])
    organisation, _ = full_name_and_short_label(owner_id=source["owner_id"], cut=event["effective_at"])
    return {"effective_at": event["effective_at"], "recorded_at": event["recorded_at"],
            "roles": _role_labels(event, organisation, _current_names(identities))}

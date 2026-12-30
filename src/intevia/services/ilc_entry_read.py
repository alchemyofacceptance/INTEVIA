"""Project a direct office lineage entry under the viewer's present source grant."""
from django.db import transaction

from src.intevia.services.ilc_roles import observation_roles, released_event
from src.intevia.services.ilc_sources import _stored_reference, resolve_office_source


def known_entry(source):
    entry = {"state": "known", "kind": source["kind_name"]}
    if source.get("issuer_name"):
        entry.update(issuer_name=source["issuer_name"], version_address=source["version_address"])
    return entry


@transaction.atomic
def ilc_entry_read(*, credential, address):
    source = resolve_office_source(credential=credential, address=address)
    if source is None or source["state"] == "unproved":
        return None
    if source["state"] == "known":
        if address.kind in ("law_adoption", "setting_change", "publication"):
            return known_entry(source)
        return None
    if address.kind == "care_observation":
        row = source["row"]
        return dict(state="released", kind="CARE · Observation", observation=True, enabled=source["enabled"],
                    words=row["words"], clause=row["clause_text"], locator=row["source_locator"],
                    binding=row["law_binding"], version=row["source_version"], effective_at=source["effective_at"],
                    recorded_at=source["recorded_at"], roles=observation_roles(source))
    if address.kind == "publication":
        publication = source["publication"]
        entry = dict(state="released", kind="Policy publication recorded", operation="PUBLICATION",
                     sentence=f'{publication["subject"]} published version {publication["version"]} of the Policy cited for this office.',
                     authority=publication["authority"], effective_at=publication["at"], recorded_at=publication["recorded_at"],
                     result_address=publication.get("result_address"), roles={})
        implementation = publication.get("implementation")
        if implementation:
            reference = _stored_reference(source["owner_id"], implementation)
            if reference:
                event = released_event(dict(source, event_uuid=implementation, lineage_reference=reference))
                if event:
                    entry["roles"] = event["roles"]
                    entry["role_heading"] = "Implementation details"
        return entry
    if address.kind == "law_adoption":
        law = source["kind_name"].removesuffix(" adoption")
        kind = f"{law} adoption recorded"
        subject = source.get("issuer_name") or "The organisation"
        sentence = f"{subject} adopted version {source['act']['version']} of the {law} cited for this office."
    elif address.kind == "decision":
        kind = "Board vote recorded"
        version = source["row"].get("adopted_version")
        sentence = (f"The Board voted to adopt version {version} of the Policy cited for this office."
                    if version is not None else "The Board carried a vote about this office.")
    elif address.kind == "topic":
        kind = "Topic started"
        sentence = "A member started a Topic about this office."
    elif address.kind == "setting_change":
        setting = "on" if source["enabled"] else "off"
        kind = f"CARE assistance turned {setting}"
        sentence = f"The organisation turned CARE (AI assistance) {setting}."
    else:
        return None
    event = released_event(source)
    if event is None:
        return None
    entry = {"state": "released", "kind": kind, "sentence": sentence, **event}
    if address.kind == "decision" and source["row"].get("result_address"):
        entry["result_address"] = source["row"]["result_address"]
    if address.kind == "law_adoption":
        entry["act"] = source["act"]
        if source.get("issuer_name"):
            entry["inherited"] = True
    return entry

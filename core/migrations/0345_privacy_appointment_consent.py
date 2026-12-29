"""Direction 501 part 2: use the existing nominee CONSENT/DECLINE record.

No existing rows are changed. An unlanded 0344 must be followed by this migration
before the first new appointment; the original founding does not need consent.
"""
from django.db import migrations

SQL = r"""
CREATE FUNCTION public.privacy_501_consent_ref(p_act uuid,p_payload text) RETURNS text
LANGUAGE sql IMMUTABLE STRICT AS $$
 SELECT public.disc_decision(jsonb_build_object('privacy_consent',p_act),p_payload)
$$;

CREATE FUNCTION public.privacy_501_consent_record()
RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public AS $$
DECLARE e public.core_privacyofficeevent; h public.core_contextualroleassignmentstateevent; member_id bigint; mark text;
BEGIN
 SELECT * INTO STRICT e FROM public.core_privacyofficeevent WHERE act_uuid=NEW.proposal_id AND action='PROPOSE';
 SELECT * INTO STRICT h FROM public.core_contextualroleassignmentstateevent WHERE event_uuid=e.event_uuid;
 SELECT membership_id INTO STRICT member_id FROM public.core_contextualroleassignment WHERE id=e.assignment_id;
 mark:='privacy-501-consent:'||NEW.act_uuid;
 INSERT INTO public.core_officeappointmentconsent(consent_uuid,assignment_id,proposal_event_id,nominee_membership_id,
  action,ordinal,actor_id,actor_state,actor_capacity,actor_access_epoch,enterer_id,authority_decision_reference,
  request_reference,idempotency_key,occurred_at,effective_at,received_at,recorded_at)
 VALUES(NEW.act_uuid,e.assignment_id,h.id,member_id,CASE WHEN NEW.operation='ACCEPT' THEN 'CONSENT' ELSE 'DECLINE' END,
  1,NEW.actor_id,'PARTY','STANDING',NEW.actor_epoch,NEW.actor_id,public.privacy_501_consent_ref(NEW.act_uuid,e.payload),
  mark,mark,NEW.occurred_at,NEW.effective_at,NEW.received_at,NULL);
 RETURN NULL;
END $$;
CREATE TRIGGER privacy_501_existing_consent AFTER INSERT ON public.core_privacyofficeact
 FOR EACH ROW WHEN (NEW.operation IN ('ACCEPT','DECLINE')) EXECUTE FUNCTION public.privacy_501_consent_record();
REVOKE ALL ON FUNCTION public.privacy_501_consent_record() FROM PUBLIC;
REVOKE ALL ON FUNCTION public.privacy_501_conflict(bigint) FROM PUBLIC;
"""

# This is deliberately before the old consent timestamp/attribution block.
# Unlike a normal nomination, the PROPOSE event is rule-composed and has no actor_id.
# The source act, not that nullable column, proves who named the successor.
ANCHOR = "    IF NEW.recorded_at IS NOT NULL THEN"
BRANCH = """    IF EXISTS(SELECT FROM public.core_contextualroleassignment a
      JOIN public.core_organismroledefinition d ON d.id=a.role_definition_id
      JOIN public.core_livingorganism lo ON lo.id=d.living_organism_id
      WHERE a.id=NEW.assignment_id AND a.circle_id IS NULL AND lo.platform_root
        AND d.code='INTEVIA_PRIVACY_COORDINATOR' AND d.scope='LIVING_ORGANISM') THEN
      IF NEW.recorded_at IS NOT NULL OR NEW.actor_state IS DISTINCT FROM 'PARTY'
        OR NEW.actor_capacity IS DISTINCT FROM 'STANDING' OR NEW.actor_id IS DISTINCT FROM NEW.enterer_id
        OR NEW.ordinal IS DISTINCT FROM 1 OR NEW.occurred_at>NEW.received_at
        OR NEW.received_at>public.intevia_clock_instant()
        OR NOT EXISTS(SELECT FROM public.core_privacyofficeact answer
         JOIN public.core_privacyofficeact nomination ON nomination.act_uuid=answer.proposal_id AND nomination.operation='PROPOSE'
         JOIN public.core_privacyofficeevent e ON e.act_uuid=nomination.act_uuid AND e.action='PROPOSE'
         JOIN public.core_contextualroleassignment a ON a.id=e.assignment_id
         JOIN public.core_contextualroleassignmentstateevent h ON h.event_uuid=e.event_uuid
           AND h.assignment_id=a.id AND a.head_state_event_id=h.id AND h.action='PROPOSE' AND h.sequence=1
         JOIN public.core_organismmembership m ON m.id=a.membership_id AND m.id=nomination.nominee_id
         JOIN public.core_identity i ON i.id=m.identity_id
         WHERE answer.act_uuid=NEW.consent_uuid AND answer.execution_xid=pg_current_xact_id()
           AND answer.operation IN ('ACCEPT','DECLINE') AND answer.root_id=m.living_organism_id
           AND (CASE WHEN answer.operation='ACCEPT' THEN 'CONSENT' ELSE 'DECLINE' END)=NEW.action
           AND answer.actor_id=NEW.actor_id AND m.identity_id=NEW.actor_id
           AND answer.actor_epoch=NEW.actor_access_epoch AND i.access_epoch=NEW.actor_access_epoch AND i.access_state='active'
           AND a.id=NEW.assignment_id AND h.id=NEW.proposal_event_id AND m.id=NEW.nominee_membership_id
           AND (answer.effective_at,answer.occurred_at,answer.received_at)=(NEW.effective_at,NEW.occurred_at,NEW.received_at)
           AND NEW.request_reference='privacy-501-consent:'||answer.act_uuid
           AND NEW.idempotency_key=NEW.request_reference
           AND NEW.authority_decision_reference=public.privacy_501_consent_ref(answer.act_uuid,e.payload))
      THEN RAISE EXCEPTION 'PRIVACY_501_SOURCE' USING ERRCODE='23514'; END IF;
      NEW.recorded_at:=public.intevia_clock_instant();
      RETURN NEW;
    END IF;
"""


def install(apps, schema_editor):
    schema_editor.execute(SQL)
    with schema_editor.connection.cursor() as cursor:
        cursor.execute("SELECT pg_get_functiondef('public.s2b_guard_office_consent()'::regprocedure)")
        definition = cursor.fetchone()[0]
        if definition.count(ANCHOR) != 1:
            raise RuntimeError("Direction 501: installed consent guard anchor differs")
        cursor.execute(definition.replace(ANCHOR, BRANCH + ANCHOR, 1))
        # The source for the actual ASSIGN also checks the ordinary consent
        # row, rather than trusting that the accepted act was merely inserted.
        cursor.execute("SELECT pg_get_functiondef('public.privacy_501_source(uuid,bigint,bigint,text,text,bigint,bigint,text,timestamptz,timestamptz,timestamptz,text)'::regprocedure)")
        definition = cursor.fetchone()[0]
        anchor = " AND d.code='INTEVIA_PRIVACY_COORDINATOR' AND d.scope='LIVING_ORGANISM'"
        if definition.count(anchor) != 1:
            raise RuntimeError("Direction 501: installed appointment source differs")
        check = """ AND (c.operation<>'ACCEPT' OR e.action<>'ASSIGN' OR EXISTS(
           SELECT FROM public.core_officeappointmentconsent consent
           WHERE consent.consent_uuid=c.act_uuid AND consent.assignment_id=e.assignment_id
             AND consent.proposal_event_id=e.predecessor_id AND consent.action='CONSENT'
             AND consent.actor_id=c.actor_id AND consent.actor_access_epoch=c.actor_epoch))
"""
        cursor.execute(definition.replace(anchor, check + anchor, 1))


class Migration(migrations.Migration):
    dependencies = [("core", "0344_privacy_coordinator_office")]
    operations = [migrations.RunPython(install)]

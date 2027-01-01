"""Permanent demonstration boundaries. No privileges or test roles are installed."""
from django.db import migrations

SQL = """
CREATE TABLE demo_room (
 org bigint PRIMARY KEY REFERENCES core_livingorganism,
 founder bigint NOT NULL REFERENCES core_identity,
 closed timestamptz
);
CREATE UNIQUE INDEX demo_one_open ON demo_room(founder) WHERE closed IS NULL;
CREATE TABLE demo_subject (
 person bigint PRIMARY KEY REFERENCES core_identity,
 account integer UNIQUE NOT NULL REFERENCES auth_user,
 org bigint NOT NULL REFERENCES demo_room,
 slot integer NOT NULL CHECK(slot BETWEEN 1 AND 8), UNIQUE(org,slot)
);
CREATE TABLE demo_press (
 k uuid PRIMARY KEY REFERENCES core_cqact(act_uuid) DEFERRABLE INITIALLY DEFERRED,
 org bigint NOT NULL REFERENCES demo_room,
 principal bigint NOT NULL REFERENCES core_identity,
 person bigint NOT NULL REFERENCES demo_subject,
 board uuid NOT NULL, thread uuid NOT NULL, op text NOT NULL, tx xid8 NOT NULL,
 at timestamptz NOT NULL
);

CREATE FUNCTION demo_reject(why text) RETURNS void LANGUAGE plpgsql AS $$
BEGIN RAISE EXCEPTION '%',why USING ERRCODE='23514'; END $$;
CREATE FUNCTION demo_fixed() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN PERFORM demo_reject('demonstration record fixed'); RETURN NULL; END $$;
CREATE TRIGGER s015_demo_room_fixed BEFORE DELETE OR TRUNCATE ON demo_room
 FOR EACH STATEMENT EXECUTE FUNCTION demo_fixed();
CREATE TRIGGER s015_demo_subject_fixed BEFORE UPDATE OR DELETE OR TRUNCATE ON demo_subject
 FOR EACH STATEMENT EXECUTE FUNCTION demo_fixed();
CREATE TRIGGER s015_demo_press_fixed BEFORE UPDATE OR DELETE OR TRUNCATE ON demo_press
 FOR EACH STATEMENT EXECUTE FUNCTION demo_fixed();

CREATE FUNCTION demo_birth() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 IF TG_OP='UPDATE' THEN
   IF OLD.closed IS NOT NULL OR NEW.closed IS NULL OR (NEW.org,NEW.founder) IS DISTINCT FROM (OLD.org,OLD.founder)
    THEN PERFORM demo_reject('demonstration record fixed'); END IF;
   NEW.closed:=intevia_clock_statement();
 ELSIF NEW.closed IS NOT NULL OR NOT EXISTS(SELECT FROM core_livingorganism l
   WHERE l.id=NEW.org AND NOT l.platform_root AND l.founding_insert_xid=pg_current_xact_id()
    AND l.founder_identity_id IS NULL)
   OR EXISTS(SELECT FROM core_lofoundingcontentversion WHERE living_organism_id=NEW.org)
   OR EXISTS(SELECT FROM core_organismmembership WHERE living_organism_id=NEW.org)
   OR EXISTS(SELECT FROM demo_subject WHERE person=NEW.founder)
 THEN PERFORM demo_reject('only at founding'); END IF;
 RETURN NEW;
END $$;
CREATE TRIGGER demo_birth BEFORE INSERT OR UPDATE ON demo_room FOR EACH ROW EXECUTE FUNCTION demo_birth();
CREATE FUNCTION demo_founder() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 IF EXISTS(SELECT FROM demo_subject WHERE person=NEW.founder_identity_id)
  OR EXISTS(SELECT FROM demo_room WHERE org=NEW.id AND founder IS DISTINCT FROM NEW.founder_identity_id)
 THEN PERFORM demo_reject('wrong founder'); END IF;
 RETURN NEW;
END $$;
CREATE TRIGGER demo_founder BEFORE UPDATE OF founder_identity_id ON core_livingorganism
 FOR EACH ROW EXECUTE FUNCTION demo_founder();

CREATE FUNCTION demo_names() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 IF TG_TABLE_NAME='core_circlebirthdescription' THEN
   IF NEW.name ILIKE '%[demo]%' OR NEW.short_label ILIKE '%[demo]%' THEN PERFORM demo_reject('reserved name'); END IF;
 ELSIF EXISTS(SELECT FROM demo_room WHERE org=NEW.living_organism_id) THEN
   IF right(NEW.name,7)<>' [DEMO]' OR btrim(left(NEW.name,-7))='' OR left(NEW.name,-7) ILIKE '%[demo]%'
    THEN PERFORM demo_reject('demonstration name required'); END IF;
 ELSIF NEW.name ILIKE '%[demo]%' THEN PERFORM demo_reject('reserved name'); END IF;
 RETURN NEW;
END $$;
CREATE TRIGGER aa_demo_names BEFORE INSERT OR UPDATE ON core_lofoundingcontentversion
 FOR EACH ROW EXECUTE FUNCTION demo_names();
CREATE TRIGGER aa_demo_names BEFORE INSERT OR UPDATE ON core_circlebirthdescription
 FOR EACH ROW EXECUTE FUNCTION demo_names();

CREATE FUNCTION demo_new_person() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE v text:=current_setting('intevia.demo_slot',true);
BEGIN
 IF coalesce(v,'')<>'' THEN
   PERFORM set_config('intevia.demo_slot','',true);
   INSERT INTO demo_subject VALUES(NEW.id,NEW.credential_id,split_part(v,':',1)::bigint,split_part(v,':',2)::integer);
 END IF;
 RETURN NEW;
END $$;
CREATE TRIGGER demo_new_person AFTER INSERT ON core_identity FOR EACH ROW EXECUTE FUNCTION demo_new_person();

CREATE FUNCTION demo_person() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 PERFORM FROM demo_room WHERE org=NEW.org AND closed IS NULL FOR UPDATE;
 IF NOT FOUND OR NOT EXISTS(SELECT FROM core_identity i JOIN auth_user u ON u.id=i.credential_id
   WHERE i.id=NEW.person AND u.id=NEW.account AND u.email='' AND left(u.password,1)='!'
     AND u.last_login IS NULL AND NOT u.is_staff AND NOT u.is_superuser AND u.is_active
     AND pg_trigger_depth()=2 AND u.username LIKE 'demo_%')
    OR EXISTS(SELECT FROM core_organismmembership WHERE identity_id=NEW.person)
    OR EXISTS(SELECT FROM core_livingorganism WHERE founder_identity_id=NEW.person)
 THEN PERFORM demo_reject('new made-up identity required'); END IF;
 RETURN NEW;
END $$;
CREATE TRIGGER demo_person BEFORE INSERT ON demo_subject FOR EACH ROW EXECUTE FUNCTION demo_person();
CREATE FUNCTION demo_boundary() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 IF TG_TABLE_NAME='auth_user' THEN
  IF EXISTS(SELECT FROM demo_subject WHERE account=OLD.id) THEN PERFORM demo_reject('no login for a seat'); END IF;
 ELSIF TG_TABLE_NAME='core_identity' THEN
  IF EXISTS(SELECT FROM demo_subject WHERE person=OLD.id) AND
   (NEW.credential_id,NEW.display_name) IS DISTINCT FROM (OLD.credential_id,OLD.display_name)
   THEN PERFORM demo_reject('fixed identity'); END IF;
 ELSIF TG_TABLE_NAME='core_secondstep' THEN
  IF EXISTS(SELECT FROM demo_subject WHERE person=NEW.identity_id) THEN PERFORM demo_reject('no login for a seat'); END IF;
 ELSIF TG_TABLE_NAME='core_organismmembership' THEN
  IF EXISTS(SELECT FROM demo_subject WHERE person=NEW.identity_id AND org<>NEW.living_organism_id)
    OR EXISTS(SELECT FROM demo_room d WHERE d.org=NEW.living_organism_id AND
      (d.closed IS NOT NULL OR (NEW.identity_id<>d.founder AND NOT EXISTS(
        SELECT FROM demo_subject WHERE person=NEW.identity_id AND org=d.org))))
    THEN PERFORM demo_reject('wrong membership'); END IF;
 ELSIF TG_TABLE_NAME='core_eventguest' THEN
  IF EXISTS(SELECT FROM core_circleevent e JOIN demo_room d ON d.org=e.living_organism_id WHERE e.id=NEW.event_id)
   OR EXISTS(SELECT FROM demo_subject WHERE person IN (NEW.inviter_id,NEW.holder_id))
   THEN PERFORM demo_reject('no guests'); END IF;
 ELSIF TG_TABLE_NAME='core_contextualroleassignment' THEN
  IF EXISTS(SELECT FROM core_organismmembership m JOIN core_organismroledefinition r ON r.id=NEW.role_definition_id
   LEFT JOIN core_circle c ON c.id=NEW.circle_id WHERE m.id=NEW.membership_id
   AND (m.living_organism_id<>r.living_organism_id OR m.living_organism_id<>c.parent_organism_id)
   AND EXISTS(SELECT FROM demo_room WHERE org IN (m.living_organism_id,r.living_organism_id,c.parent_organism_id)))
  THEN PERFORM demo_reject('wrong office'); END IF;
 ELSIF TG_TABLE_NAME='core_application' THEN
  IF EXISTS(SELECT FROM demo_room WHERE org=NEW.living_organism_id)
   OR EXISTS(SELECT FROM demo_subject WHERE person=NEW.applicant_id)
   THEN PERFORM demo_reject('no applications'); END IF;
 ELSIF TG_TABLE_NAME='core_applywelcome' THEN
  IF NEW.visible AND EXISTS(SELECT FROM demo_room WHERE org=NEW.living_organism_id)
   THEN PERFORM demo_reject('no invitations'); END IF;
 ELSIF TG_TABLE_NAME='core_boardseatoffer' THEN
  IF EXISTS(SELECT FROM demo_room WHERE org=NEW.living_organism_id) AND NOT EXISTS(
   SELECT FROM core_organismmembership WHERE id=NEW.membership_id AND living_organism_id=NEW.living_organism_id)
   THEN PERFORM demo_reject('wrong offer'); END IF;
 ELSIF EXISTS(SELECT FROM demo_room WHERE org=NEW.living_organism_id) THEN PERFORM demo_reject('free only');
 END IF;
 RETURN NEW;
END $$;
DO $$ DECLARE t text; BEGIN
 FOREACH t IN ARRAY ARRAY['core_secondstep','core_organismmembership','core_eventguest','core_contextualroleassignment',
   'core_application','core_applywelcome','core_boardseatoffer','core_organismentitlement'] LOOP
 EXECUTE format('CREATE TRIGGER aa_demo_boundary BEFORE INSERT OR UPDATE ON %I FOR EACH ROW EXECUTE FUNCTION demo_boundary()',t);
 END LOOP;
END $$;
CREATE TRIGGER aa_demo_account BEFORE UPDATE ON auth_user FOR EACH ROW EXECUTE FUNCTION demo_boundary();
CREATE TRIGGER aa_demo_identity BEFORE UPDATE ON core_identity FOR EACH ROW EXECUTE FUNCTION demo_boundary();

CREATE FUNCTION demo_admit() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE room demo_room;
BEGIN
 SELECT * INTO room FROM demo_room WHERE org=NEW.org FOR UPDATE;
 IF NOT FOUND THEN PERFORM demo_reject('ordinary organisation'); END IF;
 IF room.closed IS NOT NULL THEN PERFORM demo_reject('closed demonstration'); END IF;
 IF EXISTS(SELECT FROM demo_subject WHERE person=NEW.principal) THEN PERFORM demo_reject('not a sign-in principal'); END IF;
 IF room.founder<>NEW.principal OR NOT EXISTS(SELECT FROM core_identity i JOIN auth_user u ON u.id=i.credential_id
    WHERE i.id=room.founder AND i.access_state='active' AND u.is_active)
 THEN PERFORM demo_reject('not founder'); END IF;
 IF NOT EXISTS(SELECT FROM demo_subject WHERE person=NEW.person AND org=NEW.org)
 THEN PERFORM demo_reject('not this made-up trustee'); END IF;
 IF NOT EXISTS(SELECT FROM core_discboard b JOIN core_circle c ON c.id=b.circle_id
    WHERE b.board_uuid=NEW.board AND b.organism_id=room.org AND c.kind='GOVERNANCE' AND c.parent_organism_id=room.org)
    OR NEW.op NOT IN ('ANSWER','CONFIRM','QUESTION','CONFLICT','NOMINATE','SECOND','CONSENT','WITHDRAW_NOMINATION')
 THEN PERFORM demo_reject('wrong board or operation'); END IF;
 IF EXISTS(SELECT FROM core_cqact WHERE act_uuid=NEW.k) THEN PERFORM demo_reject('already recorded'); END IF;
 NEW.tx:=pg_current_xact_id(); NEW.at:=intevia_clock_statement();
 RETURN NEW;
END $$;
CREATE TRIGGER demo_admit BEFORE INSERT ON demo_press FOR EACH ROW EXECUTE FUNCTION demo_admit();
CREATE FUNCTION demo_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 IF EXISTS(SELECT FROM demo_subject WHERE person=NEW.actor_id)
 AND NOT (pg_trigger_depth()>1 AND NEW.operation IN ('RULE_OPEN','SETTLE','REOPEN_VOTE'))
 AND NOT EXISTS(SELECT FROM demo_press p WHERE p.k=NEW.act_uuid AND p.tx=pg_current_xact_id()
     AND p.org=NEW.organism_id AND p.person=NEW.actor_id AND p.thread=NEW.thread_uuid
     AND p.board=NEW.board_uuid AND p.op=NEW.operation)
 THEN PERFORM demo_reject('missing founder press'); END IF;
 RETURN NEW;
END $$;
CREATE TRIGGER aa_demo_guard BEFORE INSERT ON core_cqact FOR EACH ROW EXECUTE FUNCTION demo_guard();
CREATE FUNCTION demo_receipt() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 IF NOT EXISTS(SELECT FROM core_cqact a WHERE a.act_uuid=NEW.k AND a.actor_id=NEW.person
  AND a.execution_xid=NEW.tx AND a.organism_id=NEW.org AND a.thread_uuid=NEW.thread
  AND a.board_uuid=NEW.board AND a.operation=NEW.op) THEN PERFORM demo_reject('unmatched founder press'); END IF;
 RETURN NULL;
END $$;
CREATE CONSTRAINT TRIGGER demo_receipt AFTER INSERT ON demo_press DEFERRABLE INITIALLY DEFERRED
 FOR EACH ROW EXECUTE FUNCTION demo_receipt();
"""


class Migration(migrations.Migration):
    dependencies = [("core", "0710_service_activity_plan")]
    operations = [migrations.RunSQL(SQL)]

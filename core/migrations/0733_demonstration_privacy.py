from django.db import migrations


SQL = """
CREATE FUNCTION demo_outside() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE target bigint;
BEGIN
 IF TG_TABLE_NAME IN ('core_librarypublicrequest','core_librarypublicrelease') THEN
  SELECT organisation_id INTO target FROM core_librarydocument WHERE resource_id=NEW.document_id;
 ELSE
  target:=NEW.living_organism_id;
 END IF;
 IF EXISTS(SELECT FROM demo_room WHERE org=target) THEN PERFORM demo_reject('private demonstration'); END IF;
 RETURN NEW;
END $$;
DO $$ DECLARE t text; BEGIN
 FOREACH t IN ARRAY ARRAY['core_librarypublicrequest','core_librarypublicrelease','core_supportrequest','core_supportlook']
 LOOP
 EXECUTE format('CREATE TRIGGER aa_demo_outside BEFORE INSERT OR UPDATE ON %I FOR EACH ROW EXECUTE FUNCTION demo_outside()',t);
 END LOOP;
END $$;

CREATE FUNCTION demo_account_closed() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 UPDATE demo_room SET closed=intevia_clock_statement() WHERE founder=NEW.id AND closed IS NULL;
 RETURN NEW;
END $$;
CREATE TRIGGER demo_account_closed AFTER UPDATE OF access_state ON core_identity
 FOR EACH ROW WHEN(NEW.access_state='deactivated') EXECUTE FUNCTION demo_account_closed();

CREATE FUNCTION demo_notice() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 IF EXISTS(SELECT FROM demo_subject WHERE person=NEW.recipient_id) THEN RETURN NULL; END IF;
 RETURN NEW;
END $$;
CREATE TRIGGER demo_notice BEFORE INSERT ON core_homenotice FOR EACH ROW EXECUTE FUNCTION demo_notice();
"""


class Migration(migrations.Migration):
    dependencies = [("core", "0732_demonstration_rule_effect")]
    operations = [migrations.RunSQL(SQL)]

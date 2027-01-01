"""A person may begin the same public release again after leaving; forward only."""
from django.db import migrations, models

SQL = r"""
CREATE OR REPLACE FUNCTION public.pubtaking_guard() RETURNS trigger LANGUAGE plpgsql SET search_path=pg_catalog,public AS $$
DECLARE invitation record; moment timestamptz := public.intevia_clock_instant();
BEGIN
    IF TG_OP='DELETE' THEN RAISE EXCEPTION 'Course taking history stays' USING ERRCODE='23514', CONSTRAINT='pubtaking_guard'; END IF;
    IF TG_OP='INSERT' THEN
        -- Serialize the same learner even across separate invitations of one release.
        -- The application already holds this actor lock before the root lock.
        PERFORM id FROM core_identity WHERE id=NEW.learner_id FOR NO KEY UPDATE;
        SELECT * INTO invitation FROM core_publiccourseoffer WHERE id=NEW.offer_id FOR NO KEY UPDATE;
        IF NOT FOUND OR invitation.closed_at IS NOT NULL OR NEW.begun_at<invitation.opened_at
           OR NEW.begun_at>moment OR NEW.ended_at IS NOT NULL OR NEW.end_kind<>''
           OR EXISTS (SELECT 1 FROM core_publiccoursetaking t
                        JOIN core_publiccourseoffer o ON o.id=t.offer_id
                        WHERE t.learner_id=NEW.learner_id AND o.release_id=invitation.release_id
                          AND (t.end_kind<>'LEFT' OR t.ended_at>NEW.begun_at))
           OR NOT EXISTS (SELECT 1 FROM core_identity i JOIN auth_user u ON u.id=i.credential_id
                       WHERE i.id=NEW.learner_id AND i.access_state='active' AND u.is_active)
        THEN RAISE EXCEPTION 'Course is not open to this person' USING ERRCODE='23514', CONSTRAINT='pubtaking_guard'; END IF;
    ELSE
        IF OLD.ended_at IS NOT NULL OR NEW.ended_at IS NULL OR NEW.ended_at>moment
             OR (NEW.id,NEW.offer_id,NEW.learner_id,NEW.begun_at)
                 IS DISTINCT FROM (OLD.id,OLD.offer_id,OLD.learner_id,OLD.begun_at)
             OR (NEW.end_kind='FINISHED' AND NOT EXISTS (
                  SELECT 1 FROM core_publiccourseoffer o JOIN core_courserelease r ON r.id=o.release_id
                  WHERE o.id=OLD.offer_id AND r.size=(SELECT count(*) FROM core_publiccourseprogress p WHERE p.taking_id=OLD.id)
                    AND NOT EXISTS (SELECT 1 FROM core_publiccourseprogress p WHERE p.taking_id=OLD.id AND p.recorded_at>NEW.ended_at)
             ))
        THEN RAISE EXCEPTION 'Course taking cannot be changed' USING ERRCODE='23514', CONSTRAINT='pubtaking_guard'; END IF;
    END IF;
    RETURN NEW;
END $$;
"""

class Migration(migrations.Migration):
    dependencies = [("core", "0753_public_course_step_names")]
    operations = [
        migrations.RemoveConstraint(model_name="publiccoursetaking", name="pubtaking_once"),
        migrations.AddConstraint(model_name="publiccoursetaking", constraint=models.UniqueConstraint(
            fields=("offer", "learner"), condition=~models.Q(end_kind="LEFT"), name="pubtaking_one_current")),
        migrations.RunSQL(SQL),
    ]

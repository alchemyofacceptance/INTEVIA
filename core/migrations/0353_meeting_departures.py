# Record a lost connection only after an independent answer.
import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0352_meeting_choice'),
    ]

    operations = [
        migrations.CreateModel(
            name='MeetingDeparture',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('action', models.CharField(max_length=8)),
                ('reason', models.CharField(default='', max_length=240)),
                ('recorded', models.DateTimeField()),
                ('actor', models.ForeignKey(null=True, on_delete=django.db.models.deletion.PROTECT, related_name='+', to='core.identity')),
                ('arrival', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='+', to='core.boardmeetinghere')),
                ('asked', models.ForeignKey(null=True, on_delete=django.db.models.deletion.PROTECT, related_name='+', to='core.boardmeetinghere')),
                ('previous', models.OneToOneField(null=True, on_delete=django.db.models.deletion.PROTECT, related_name='+', to='core.meetingdeparture')),
            ],
            options={
                'default_permissions': (),
                'constraints': [models.UniqueConstraint(condition=models.Q(('previous', None)), fields=('arrival',), name='first_departure_step')],
            },
        ),
        migrations.RunSQL(r"""
-- Rank confirmed intervals. Adjacent recorded periods form one continuous term.
CREATE FUNCTION public.meeting_next_witness(k bigint, subject bigint, reporter bigint, first_id bigint, t timestamptz)
RETURNS bigint LANGUAGE sql STABLE AS $$
 WITH room AS (SELECT * FROM public.meeting_here_at(k,t)),
 offices AS (
   SELECT u.identity_id, min(CASE d.code WHEN 'SECRETARY' THEN 1 WHEN 'VICE_CHAIR' THEN 2 ELSE 3 END) rank
   FROM public.core_boardmeeting m JOIN public.core_circle c ON c.id=m.board_id
   JOIN public.core_organismroledefinition d ON d.living_organism_id=c.parent_organism_id
   JOIN public.core_contextualroleassignment a ON a.role_definition_id=d.id
   JOIN public.core_organismmembership u ON u.id=a.membership_id AND u.living_organism_id=c.parent_organism_id
   WHERE m.id=k AND d.kind='BOARD_OFFICE' AND d.scope='LIVING_ORGANISM'
     AND d.code IN ('SECRETARY','VICE_CHAIR','TREASURER') AND public.elect_office_effective(a.id,t,t)
   GROUP BY u.identity_id
 ), terms AS (
   SELECT u.identity_id,p.id,p.recorded_at,coalesce(p.effective_at,p.recorded_at) since,
          tstzrange(coalesce(p.effective_at,p.recorded_at),e.effective_at,'[)') period
   FROM public.core_boardmeeting m JOIN public.core_circleparticipation p ON p.circle_id=m.board_id
   JOIN public.core_organismmembership u ON u.id=p.membership_id
   LEFT JOIN public.core_circleparticipationend e ON e.participation_id=p.id
     AND greatest(e.received_at,e.recorded_at,e.effective_at)<=t
   WHERE m.id=k AND p.seat_id IS NOT NULL AND greatest(p.effective_at,p.recorded_at,p.received_at)<=t
 ), spans AS (
   SELECT identity_id,unnest(range_agg(period)) term FROM terms GROUP BY identity_id
 )
 SELECT r.arrival FROM room r JOIN spans s ON s.identity_id=r.person AND s.term @> t
 JOIN terms p ON p.identity_id=r.person AND p.since=lower(s.term)
 LEFT JOIN offices o ON o.identity_id=r.person
 WHERE r.person NOT IN (subject,reporter) AND NOT EXISTS (
   SELECT FROM public.core_meetingdeparture x JOIN public.core_boardmeetinghere h ON h.id=x.asked_id
   WHERE x.arrival_id=(SELECT id FROM public.core_boardmeetinghere WHERE meeting_id=k AND identity_id=subject
                       AND gone_at IS NULL) AND x.id>=first_id AND h.identity_id=r.person)
 ORDER BY o.rank NULLS LAST,p.since,p.recorded_at,p.id LIMIT 1
$$;

CREATE FUNCTION public.departure_guard() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE h public.core_boardmeetinghere; m public.core_boardmeeting; last_step public.core_meetingdeparture;
 first_step public.core_meetingdeparture; t timestamptz; lead_id bigint; is_here boolean;
BEGIN
 IF TG_OP<>'INSERT' THEN RAISE EXCEPTION 'Keep the report and its replies'; END IF;
 SELECT b.* INTO STRICT m FROM public.core_boardmeeting b JOIN public.core_boardmeetinghere a ON a.meeting_id=b.id
 WHERE a.id=NEW.arrival_id;
 PERFORM public.meeting_lock(m.board_id);
 PERFORM FROM public.core_boardmeeting WHERE id=m.id FOR UPDATE;
 PERFORM FROM public.core_event WHERE id=m.event_id AND state='active' FOR UPDATE;
 IF NOT FOUND THEN RAISE EXCEPTION 'Check the meeting'; END IF;
 SELECT * INTO STRICT h FROM public.core_boardmeetinghere WHERE id=NEW.arrival_id FOR UPDATE;
 t:=public.intevia_clock_instant();
 SELECT * INTO last_step FROM public.core_meetingdeparture WHERE arrival_id=h.id ORDER BY id DESC LIMIT 1;
 IF NEW.id<=last_step.id OR NEW.asked_id IS NOT NULL OR (NEW.action<>'REPORT' AND NEW.reason<>'')
 THEN RAISE EXCEPTION 'Keep the original invitation'; END IF;
 NEW.recorded:=t;
 IF NEW.action='CLOSED' AND NEW.actor_id IS NULL AND last_step.action IN ('REPORT','NEXT')
    AND NEW.previous_id=last_step.id AND EXISTS(SELECT FROM public.core_boardmeetingclose WHERE meeting_id=m.id)
 THEN RETURN NEW; END IF;
 IF public.meeting_phase(m.id,t) NOT IN ('GATHERING','OPEN') OR NEW.actor_id IS NULL
   OR NOT public.meeting_trustee(m.board_id,NEW.actor_id,t)
 THEN RAISE EXCEPTION 'Only a current trustee can act at this meeting'; END IF;
 IF NEW.action='BACK' THEN
   IF last_step.action='YES' AND NEW.previous_id=last_step.id AND NEW.actor_id=h.identity_id
      AND h.gone_at IS NOT NULL AND NOT EXISTS(SELECT FROM public.core_boardmeetinghere a
        WHERE a.meeting_id=m.id AND a.identity_id=h.identity_id AND a.id>h.id)
      AND EXISTS(SELECT FROM public.core_eventattendance WHERE id=h.attendance_id AND status='present')
   THEN RETURN NEW; END IF;
   RAISE EXCEPTION 'Only the trustee recorded away can return';
 END IF;
 SELECT EXISTS(SELECT FROM public.meeting_here_at(m.id,t) WHERE arrival=h.id) INTO is_here;
 IF NEW.action='LEFT' AND NEW.actor_id=h.identity_id AND h.left_by_id=h.identity_id AND h.gone_at IS NOT NULL
    AND NEW.previous_id=last_step.id AND last_step.action IN ('REPORT','NEXT') THEN RETURN NEW; END IF;
 IF NOT is_here OR NOT EXISTS(SELECT FROM public.meeting_here_at(m.id,t) WHERE person=NEW.actor_id)
 THEN RAISE EXCEPTION 'Check who is present'; END IF;
 lead_id:=(public.meeting_leads(m.id,t)->>'person')::bigint;
 IF NEW.action='REPORT' THEN
   IF NEW.previous_id IS NOT NULL OR last_step.action IN ('REPORT','NEXT') OR NEW.actor_id=h.identity_id
      OR lead_id IS NULL OR lead_id NOT IN (NEW.actor_id,h.identity_id)
      OR NEW.reason !~ '[^[:space:]]' OR NEW.reason ~ '[[:cntrl:]]'
      OR NEW.reason ~ U&'[\0085\2028\2029]'
   THEN RAISE EXCEPTION 'Check the reporter, subject and one-line reason'; END IF;
   NEW.previous_id:=last_step.id;
   NEW.asked_id:=public.meeting_next_witness(m.id,h.identity_id,NEW.actor_id,NULL,t);
 ELSE
   IF last_step.id IS NULL OR NEW.previous_id IS DISTINCT FROM last_step.id OR last_step.action NOT IN ('REPORT','NEXT')
   THEN RAISE EXCEPTION 'This invitation has ended'; END IF;
   SELECT * INTO STRICT first_step FROM public.core_meetingdeparture
     WHERE arrival_id=h.id AND action='REPORT' ORDER BY id DESC LIMIT 1;
   IF NEW.action='HERE' AND NEW.actor_id=h.identity_id THEN RETURN NEW;
   ELSIF NEW.action='NEXT' AND NEW.actor_id=first_step.actor_id THEN
     IF t<last_step.recorded+interval '2 minutes' AND EXISTS(
          SELECT FROM public.meeting_here_at(m.id,t) WHERE arrival=last_step.asked_id)
     THEN RAISE EXCEPTION 'Wait two minutes or until the witness leaves'; END IF;
     NEW.asked_id:=public.meeting_next_witness(m.id,h.identity_id,first_step.actor_id,first_step.id,t);
   ELSIF NEW.action IN ('YES','NO') AND EXISTS(
     SELECT FROM public.meeting_here_at(m.id,t) WHERE person=NEW.actor_id AND arrival=last_step.asked_id)
   THEN
     IF NEW.action='YES' AND t<first_step.recorded+interval '1 minute'
     THEN RAISE EXCEPTION 'Wait one minute from the report'; END IF;
     RETURN NEW;
   ELSE RAISE EXCEPTION 'Only the person asked can answer'; END IF;
 END IF;
 IF NEW.asked_id IS NULL THEN RAISE EXCEPTION 'Nobody here can confirm this departure.'; END IF;
 RETURN NEW;
END $$;
CREATE TRIGGER departure_before BEFORE INSERT OR UPDATE OR DELETE ON public.core_meetingdeparture
 FOR EACH ROW EXECUTE FUNCTION public.departure_guard();

CREATE FUNCTION public.meeting_activity(k bigint,p bigint) RETURNS void LANGUAGE sql AS $$
 INSERT INTO public.core_meetingdeparture(arrival_id,actor_id,previous_id,action,reason)
 SELECT a.id,p,x.id,CASE WHEN a.gone_at IS NULL THEN 'HERE' ELSE 'LEFT' END,''
 FROM public.core_boardmeetinghere a JOIN public.core_meetingdeparture x ON x.arrival_id=a.id
 WHERE a.meeting_id=k AND a.identity_id=p AND x.action IN ('REPORT','NEXT')
 AND NOT EXISTS(SELECT FROM public.core_meetingdeparture y WHERE y.previous_id=x.id)
$$;

CREATE FUNCTION public.departure_effect() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE h public.core_boardmeetinghere; k bigint; p bigint;
BEGIN
 IF TG_TABLE_NAME='core_meetingdeparture' THEN
   SELECT * INTO STRICT h FROM public.core_boardmeetinghere WHERE id=NEW.arrival_id;
   IF NEW.action='YES' THEN
     UPDATE public.core_boardmeetinghere SET left_by_id=NEW.actor_id WHERE id=h.id;
   ELSIF NEW.action='BACK' THEN
     INSERT INTO public.core_boardmeetinghere(meeting_id,identity_id,confirmed_at,confirmed_by_id,attendance_id)
       VALUES(h.meeting_id,h.identity_id,NEW.recorded,h.confirmed_by_id,h.attendance_id);
   END IF;
   IF NEW.action IN ('REPORT','NEXT','YES','NO') THEN PERFORM public.meeting_activity(h.meeting_id,NEW.actor_id); END IF;
   RETURN NULL;
 ELSIF TG_TABLE_NAME='core_boardmeetingclose' THEN
   INSERT INTO public.core_meetingdeparture(arrival_id,actor_id,previous_id,action,reason)
    SELECT a.id,NULL,x.id,'CLOSED','' FROM public.core_boardmeetinghere a
    JOIN public.core_meetingdeparture x ON x.arrival_id=a.id WHERE a.meeting_id=NEW.meeting_id
      AND x.action IN ('REPORT','NEXT') AND NOT EXISTS(SELECT FROM public.core_meetingdeparture y WHERE y.previous_id=x.id);
   RETURN NULL;
 ELSIF TG_TABLE_NAME='core_boardmeetinghere' THEN
   k:=NEW.meeting_id;
   IF NEW.gone_at IS NULL THEN p:=NEW.confirmed_by_id;
   ELSIF NEW.left_by_id=NEW.identity_id THEN p:=NEW.identity_id;
   END IF;
 ELSIF TG_TABLE_NAME='core_meetingnomination' THEN k:=NEW.meeting_id; p:=NEW.proposer_id;
 ELSE SELECT meeting_id INTO STRICT k FROM public.core_meetingnomination WHERE id=NEW.nomination_id;
   p:=NEW.trustee_id;
 END IF;
 IF p IS NOT NULL THEN PERFORM public.meeting_activity(k,p); END IF;
 RETURN NULL;
END $$;
CREATE TRIGGER departure_after AFTER INSERT ON public.core_meetingdeparture FOR EACH ROW EXECUTE FUNCTION public.departure_effect();
CREATE TRIGGER departure_end AFTER INSERT ON public.core_boardmeetingclose FOR EACH ROW EXECUTE FUNCTION public.departure_effect();
CREATE TRIGGER departure_presence AFTER UPDATE ON public.core_boardmeetinghere FOR EACH ROW EXECUTE FUNCTION public.departure_effect();
CREATE TRIGGER departure_propose AFTER INSERT ON public.core_meetingnomination FOR EACH ROW EXECUTE FUNCTION public.departure_effect();
CREATE TRIGGER departure_answer AFTER INSERT ON public.core_meetinganswer FOR EACH ROW EXECUTE FUNCTION public.departure_effect();

CREATE OR REPLACE FUNCTION public.meeting_presence_guard() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE m public.core_boardmeeting; t timestamptz; phase text;
BEGIN
 IF TG_OP='DELETE' THEN RAISE EXCEPTION 'Keep meeting history'; END IF;
 SELECT * INTO STRICT m FROM public.core_boardmeeting WHERE id=NEW.meeting_id;
 PERFORM public.meeting_lock(m.board_id);
 PERFORM FROM public.core_boardmeeting WHERE id=m.id FOR UPDATE;
 PERFORM FROM public.core_event WHERE id=m.event_id FOR UPDATE;
 t:=public.intevia_clock_instant();
 phase:=public.meeting_phase(m.id,t);
 IF TG_TABLE_NAME='core_boardmeetingclose' THEN
   IF TG_OP<>'INSERT' THEN RAISE EXCEPTION 'Keep the closing list'; END IF;
   IF NEW.closed_by_id IS NULL THEN
     IF t<m.starts_at+interval '12 hours' THEN RAISE EXCEPTION 'The meeting is not due to end'; END IF;
     t:=m.starts_at+interval '12 hours';
   ELSIF phase='WAITING' AND public.meeting_caller(m.board_id,NEW.closed_by_id,t) THEN
     NULL; -- Cancellation before gathering.
   ELSIF phase<>'OPEN' OR NEW.closed_by_id IS DISTINCT FROM (public.meeting_leads(m.id,t)->>'person')::bigint THEN
     RAISE EXCEPTION 'Only the leader can close an open meeting';
   END IF;
   NEW.closed_at:=t;
   NEW.snapshot:=public.meeting_roster(m.id,t);
   RETURN NEW;
 END IF;
 IF phase NOT IN ('GATHERING','OPEN') OR NOT public.meeting_trustee(m.board_id,NEW.identity_id,t)
 THEN RAISE EXCEPTION 'Check the meeting time and seat'; END IF;
 IF TG_OP='INSERT' THEN
   IF pg_trigger_depth()>1 AND NEW.gone_at IS NULL AND NEW.left_by_id IS NULL AND EXISTS(
     SELECT FROM public.core_meetingdeparture x JOIN public.core_boardmeetinghere h ON h.id=x.arrival_id
     WHERE h.meeting_id=m.id AND h.identity_id=NEW.identity_id AND x.action='BACK'
       AND x.recorded=NEW.confirmed_at AND h.attendance_id=NEW.attendance_id AND h.confirmed_by_id=NEW.confirmed_by_id
       AND NOT EXISTS(SELECT FROM public.core_boardmeetinghere z WHERE z.meeting_id=m.id
                      AND z.identity_id=h.identity_id AND z.id>h.id))
   THEN NEW.said_at:=NEW.confirmed_at; RETURN NEW; END IF;
   IF num_nonnulls(NEW.confirmed_at,NEW.confirmed_by_id,NEW.attendance_id,NEW.gone_at,NEW.left_by_id)>0
   THEN RAISE EXCEPTION 'An arrival is only a claim'; END IF;
   NEW.said_at:=t;
 ELSIF OLD.gone_at IS NOT NULL OR (NEW.id,NEW.meeting_id,NEW.identity_id,NEW.said_at)
       IS DISTINCT FROM (OLD.id,OLD.meeting_id,OLD.identity_id,OLD.said_at)
 THEN RAISE EXCEPTION 'Keep the original arrival';
 ELSIF pg_trigger_depth()>1 AND (NEW.confirmed_at,NEW.confirmed_by_id,NEW.attendance_id)
        IS NOT DISTINCT FROM (OLD.confirmed_at,OLD.confirmed_by_id,OLD.attendance_id)
    AND EXISTS(SELECT FROM public.core_meetingdeparture x WHERE x.arrival_id=OLD.id
               AND x.action='YES' AND x.actor_id=NEW.left_by_id)
 THEN SELECT recorded INTO STRICT NEW.gone_at FROM public.core_meetingdeparture
       WHERE arrival_id=OLD.id AND action='YES';
 ELSIF NEW.left_by_id=NEW.identity_id AND (NEW.confirmed_at,NEW.confirmed_by_id,NEW.attendance_id)
        IS NOT DISTINCT FROM (OLD.confirmed_at,OLD.confirmed_by_id,OLD.attendance_id)
 THEN NEW.gone_at:=t;
 ELSIF NEW.left_by_id IS NULL AND NEW.gone_at IS NULL AND OLD.confirmed_at IS NULL
    AND public.meeting_witness(m.id,NEW.confirmed_by_id,NEW.identity_id,t)
    AND EXISTS(SELECT FROM public.core_eventattendance a JOIN public.core_event e ON e.id=a.event_id
      JOIN public.core_eventattendancetransition x ON x.attendance_id=a.id AND x.action='record'
      WHERE a.id=NEW.attendance_id AND a.event_id=m.event_id AND a.subject_id=NEW.identity_id
        AND a.status='present' AND a.origin='governed_walk_in' AND e.state='active'
        AND x.authority_reference='board-meeting:v1:confirmed:'||m.meeting_uuid::text)
 THEN NEW.confirmed_at:=t;
 ELSE RAISE EXCEPTION 'Check the arrival, witness and Event attendance';
 END IF;
 RETURN NEW;
END $$;
"""),
    ]

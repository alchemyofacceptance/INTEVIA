"""The Collective voice of a Board decision: its reasons, their words, and the thoughts (directions 578, 583 and 585).

``core_decisionreasons`` is a governed record: one row for each version of the reasons of one result. Rows are appended
and never changed. The database itself says who may write one (``cv_standing``), which body has the Collective voice
(``cv_offered``: today the Board's Circle), and that each version follows the last.

``core_decisionreasonsline`` holds the words, apart from that record. A line is written only in the transaction that
writes its version. It can be emptied, by a privacy removal and by nothing else, in the transaction that writes its
``core_removedtext`` line of the kind ``VOICE``: migration 0267's rule for a post, used again.

``core_ballotthought`` is plain data outside the lineage chain. It may be written only by somebody who has answered that
ballot, while that ballot's result has no reasons, and it is the only one of the three that is ever deleted.

Three triggers, no seed rows, no REVOKE. Forward-only (practice item 340). No existing row is read or changed.
"""

import django.db.models.deletion
import uuid
from django.db import migrations, models


SQL = r"""
ALTER TABLE public.core_decisionreasons ADD COLUMN execution_xid xid8 NOT NULL DEFAULT pg_current_xact_id();
COMMENT ON COLUMN public.core_decisionreasons.execution_xid IS
 'The transaction that wrote this version. Its lines can be written only inside it.';

CREATE FUNCTION public.cv_offered(p_circle bigint) RETURNS boolean LANGUAGE sql STABLE AS $$
 -- The one place that says which body has the Collective voice (capture ALG3). Row V11-89 changes this function.
 SELECT EXISTS(SELECT FROM public.core_circle c WHERE c.id=p_circle AND c.kind='GOVERNANCE') $$;

CREATE FUNCTION public.cv_since() RETURNS timestamptz LANGUAGE sql STABLE AS $$
 -- Decisions recorded before the Collective voice existed are not asked for.
 SELECT applied FROM public.django_migrations WHERE app='core' AND name='0373_collective_voice' $$;

CREATE FUNCTION public.cv_thought_days() RETURNS integer LANGUAGE sql IMMUTABLE AS $$
 -- The one place that says how long a thought waits for the reasons (return 578, question 3).
 SELECT 30 $$;

CREATE FUNCTION public.cv_decided(p_result uuid) RETURNS TABLE(organism bigint, circle bigint, thread uuid, ballot uuid,
                                                                recorded_at timestamptz)
LANGUAGE sql STABLE AS $$
 -- A result that is a decision: carried, defeated or tied. An election and a vote that ended without a decision are not.
 SELECT a.organism_id, b.circle_id, a.thread_uuid, (a.request->>'ballot')::uuid, a.recorded_at
   FROM public.core_cqact a JOIN public.core_discboard b ON b.board_uuid=a.board_uuid AND b.organism_id=a.organism_id
  WHERE a.act_uuid=p_result AND a.operation='SETTLE'
    AND a.facts#>>'{count,kind}' IN ('QUALIFIED','NOT_QUALIFIED_VOTE','NOT_QUALIFIED_TIE')
    AND coalesce(a.facts->>'event_kind','DECISION')='DECISION'
    AND a.recorded_at>=public.cv_since() AND public.cv_offered(b.circle_id) $$;

CREATE FUNCTION public.cv_standing(p_result uuid, p_person bigint, p_cut timestamptz) RETURNS text
LANGUAGE plpgsql STABLE AS $$
-- In what standing this person may write the reasons of this result at this moment, or NULL where they may not.
-- Whoever does the Chair's part on that Board (main's one rule, disc_office), unless they stepped out of this decision.
-- Where everybody who does the Chair's part stepped out, a trustee who answered that ballot (return 578, question 2).
DECLARE v record; v_office jsonb; v_acting int; v_free int;
BEGIN
 SELECT * INTO v FROM public.cv_decided(p_result);
 IF NOT FOUND THEN RETURN NULL; END IF;
 IF NOT EXISTS(SELECT FROM public.core_identity i JOIN public.auth_user u ON u.id=i.credential_id
       WHERE i.id=p_person AND i.access_state='active' AND u.is_active)
   OR public.disc_member_state(v.organism,p_person,p_cut) IS DISTINCT FROM 'ACTIVE'
   OR NOT public.disc_board_place_ok(v.organism,v.circle,p_person,p_cut)
   THEN RETURN NULL; END IF;
 IF EXISTS(SELECT FROM public.core_cqact c WHERE c.operation='CONFLICT' AND c.thread_uuid=v.thread AND c.actor_id=p_person AND c.recorded_at<=v.recorded_at)
   THEN RETURN NULL; END IF;
 v_office:=public.disc_office(v.organism, v.circle, p_person, p_cut);
 IF v_office IS NOT NULL THEN
   RETURN CASE WHEN v_office->>'as'='CHAIR' THEN 'CHAIR' ELSE 'CHAIRS_PART' END;
 END IF;
 SELECT count(*), count(*) FILTER (WHERE NOT EXISTS(SELECT FROM public.core_cqact c WHERE c.operation='CONFLICT'
            AND c.thread_uuid=v.thread AND c.actor_id=m.identity_id AND c.recorded_at<=v.recorded_at))
   INTO v_acting, v_free
   FROM public.core_organismmembership m
  WHERE m.living_organism_id=v.organism AND m.state='ACTIVE'
    AND public.disc_board_place_ok(v.organism,v.circle,m.identity_id,p_cut)
    AND public.disc_office(v.organism, v.circle, m.identity_id, p_cut) IS NOT NULL;
 IF v_acting>0 AND v_free=0 AND EXISTS(
     SELECT FROM public.core_discthread t JOIN public.disc_categories cat USING(category_uuid)
     JOIN public.discp_posts first ON first.thread_uuid=t.thread_uuid AND first.post_number=1
     WHERE t.thread_uuid=v.thread AND NOT first.coordinator_hidden
       AND (public.disc_audience(v.organism,v.circle,p_person,cat.access_level,p_cut)
            OR (cat.access_level<>'COORDINATORS' AND public.disc_audience(v.organism,NULL,p_person,'MEMBERS',p_cut))))
   AND EXISTS(SELECT FROM public.core_cqact c WHERE c.operation='ANSWER'
        AND c.request->>'ballot'=v.ballot::text AND c.actor_id=p_person) THEN
   RETURN 'TRUSTEE';
 END IF;
 RETURN NULL;
END $$;

CREATE FUNCTION public.cv_reasons_guard() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE v record; v_last record; v_at timestamptz:=public.intevia_clock_statement();
BEGIN
 IF TG_OP<>'INSERT' THEN
   RAISE EXCEPTION 'S015 immutable or append-only row mutation refused' USING ERRCODE='integrity_constraint_violation';
 END IF;
 PERFORM pg_advisory_xact_lock(hashtextextended('cv:'||NEW.result_uuid::text, 373));
 SELECT * INTO v FROM public.cv_decided(NEW.result_uuid);
 IF NOT FOUND OR v.organism<>NEW.organism_id OR v.circle<>NEW.circle_id OR v.thread<>NEW.thread_uuid THEN
   RAISE EXCEPTION 'CV_NO_DECISION' USING ERRCODE='integrity_constraint_violation';
 END IF;
 PERFORM pg_advisory_xact_lock(hashtextextended('cv-thought:'||v.ballot::text,373));
 IF NEW.standing IS DISTINCT FROM public.cv_standing(NEW.result_uuid, NEW.writer_id, v_at) THEN
   RAISE EXCEPTION 'CV_NOT_YOURS' USING ERRCODE='integrity_constraint_violation';
 END IF;
 IF NEW.tier<>'NORMAL' THEN
   RAISE EXCEPTION 'CV_TIER' USING ERRCODE='integrity_constraint_violation';
 END IF;
 SELECT r.id, r.version INTO v_last FROM public.core_decisionreasons r WHERE r.result_uuid=NEW.result_uuid
  ORDER BY r.version DESC LIMIT 1;
 IF NEW.version<>coalesce(v_last.version,0)+1 OR NEW.previous_id IS DISTINCT FROM v_last.id THEN
   RAISE EXCEPTION 'CV_STALE' USING ERRCODE='integrity_constraint_violation';
 END IF;
 NEW.recorded_at:=v_at;
 NEW.execution_xid:=pg_current_xact_id();
 RETURN NEW;
END $$;
CREATE TRIGGER cv_reasons_guard BEFORE INSERT OR UPDATE OR DELETE ON public.core_decisionreasons
 FOR EACH ROW EXECUTE FUNCTION public.cv_reasons_guard();

CREATE FUNCTION public.cv_line_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 IF TG_OP='INSERT' THEN
   IF NEW.kind IN ('DECIDED','WHY') AND NEW.fingerprint_key IS NOT NULL AND btrim(NEW.words)<>'' AND char_length(NEW.words)<=999
      AND EXISTS(SELECT FROM public.core_decisionreasons r WHERE r.id=NEW.reasons_id AND r.execution_xid=pg_current_xact_id()) THEN
     RETURN NEW;
   END IF;
 ELSIF TG_OP='UPDATE' THEN
   IF OLD.fingerprint_key IS NOT NULL AND NEW.fingerprint_key IS NULL AND NEW.words=''
      AND (to_jsonb(NEW)-'words'-'fingerprint_key')=(to_jsonb(OLD)-'words'-'fingerprint_key')
      AND EXISTS(SELECT FROM public.core_removedtext g WHERE g.kind='VOICE' AND g.version_uuid=OLD.reasons_id
                 AND g.execution_xid=pg_current_xact_id()) THEN
     RETURN NEW;
   END IF;
 END IF;
 RAISE EXCEPTION 'S015 immutable or append-only row mutation refused' USING ERRCODE='integrity_constraint_violation';
END $$;
CREATE TRIGGER cv_line_guard BEFORE INSERT OR UPDATE OR DELETE ON public.core_decisionreasonsline
 FOR EACH ROW EXECUTE FUNCTION public.cv_line_guard();

CREATE FUNCTION public.cv_thought_open(p_ballot uuid, p_person bigint) RETURNS boolean LANGUAGE sql STABLE AS $$
 -- Whether this person may write a thought on this ballot at this moment. It answers yes or no, and gives back nothing of a vote.
 SELECT EXISTS(SELECT FROM public.core_cqact a JOIN public.core_discboard b ON b.board_uuid=a.board_uuid
                WHERE a.operation='ANSWER' AND a.request->>'ballot'=p_ballot::text AND a.actor_id=p_person
                  AND public.cv_offered(b.circle_id)
                  AND public.disc_member_state(b.organism_id,p_person,public.intevia_clock_statement())='ACTIVE'
                  AND public.disc_board_place_ok(b.organism_id,b.circle_id,p_person,public.intevia_clock_statement())
                  AND EXISTS(SELECT FROM public.core_identity i JOIN public.auth_user u ON u.id=i.credential_id
                              WHERE i.id=p_person AND i.access_state='active' AND u.is_active))
    AND NOT EXISTS(SELECT FROM public.core_cqact s WHERE s.operation='SETTLE' AND s.request->>'ballot'=p_ballot::text
                    AND (NOT EXISTS(SELECT FROM public.cv_decided(s.act_uuid))
                         OR s.recorded_at + make_interval(days => public.cv_thought_days()) <= public.intevia_clock_statement()
                         OR EXISTS(SELECT FROM public.core_decisionreasons r WHERE r.result_uuid=s.act_uuid))) $$;

CREATE FUNCTION public.cv_thought_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 IF TG_OP='DELETE' THEN RETURN OLD; END IF;
 IF TG_OP='UPDATE' AND (NEW.id<>OLD.id OR NEW.ballot_uuid<>OLD.ballot_uuid OR NEW.writer_id<>OLD.writer_id) THEN
   RAISE EXCEPTION 'CV_THOUGHT' USING ERRCODE='integrity_constraint_violation';
 END IF;
 PERFORM pg_advisory_xact_lock(hashtextextended('cv-thought:'||NEW.ballot_uuid::text,373));
 IF btrim(NEW.words)='' OR char_length(NEW.words)>999 OR NOT public.cv_thought_open(NEW.ballot_uuid, NEW.writer_id) THEN
   RAISE EXCEPTION 'CV_THOUGHT' USING ERRCODE='integrity_constraint_violation';
 END IF;
 RETURN NEW;
END $$;
CREATE TRIGGER cv_thought_guard BEFORE INSERT OR UPDATE OR DELETE ON public.core_ballotthought
 FOR EACH ROW EXECUTE FUNCTION public.cv_thought_guard();
"""


def install(apps, editor):
    editor.execute(SQL, params=None)


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0372_from_a_decision_to_the_work"),
    ]

    operations = [
        migrations.CreateModel(
            name="BallotThought",
            fields=[
                (
                    "id",
                    models.UUIDField(
                        default=uuid.uuid4,
                        editable=False,
                        primary_key=True,
                        serialize=False,
                    ),
                ),
                ("ballot_uuid", models.UUIDField()),
                ("words", models.TextField()),
            ],
            options={
                "default_permissions": (),
            },
        ),
        migrations.CreateModel(
            name="DecisionReasons",
            fields=[
                (
                    "id",
                    models.UUIDField(
                        default=uuid.uuid4,
                        editable=False,
                        primary_key=True,
                        serialize=False,
                    ),
                ),
                ("request_uuid", models.UUIDField(unique=True)),
                ("result_uuid", models.UUIDField()),
                ("thread_uuid", models.UUIDField()),
                ("version", models.PositiveIntegerField()),
                (
                    "standing",
                    models.CharField(
                        choices=[
                            ("CHAIR", "The Board's Chair"),
                            (
                                "CHAIRS_PART",
                                "Whoever does the Chair's part while the Board has no Chair",
                            ),
                            (
                                "TRUSTEE",
                                "A trustee, because the Chair stepped out of the decision",
                            ),
                        ],
                        max_length=11,
                    ),
                ),
                (
                    "tier",
                    models.CharField(
                        choices=[
                            ("NORMAL", "What we decided, and why"),
                            (
                                "CRITICAL",
                                "Also what we set aside, and when to look again",
                            ),
                        ],
                        default="NORMAL",
                        max_length=8,
                    ),
                ),
                ("fingerprint", models.CharField(max_length=64)),
                ("recorded_at", models.DateTimeField()),
            ],
            options={
                "default_permissions": (),
            },
        ),
        migrations.CreateModel(
            name="DecisionReasonsLine",
            fields=[
                (
                    "id",
                    models.UUIDField(
                        default=uuid.uuid4,
                        editable=False,
                        primary_key=True,
                        serialize=False,
                    ),
                ),
                (
                    "kind",
                    models.CharField(
                        choices=[
                            ("DECIDED", "What we decided"),
                            ("WHY", "Why"),
                            ("SET_ASIDE", "What we considered and set aside"),
                            ("AGAIN_IF", "We would look at this again if"),
                        ],
                        max_length=9,
                    ),
                ),
                ("words", models.TextField(blank=True)),
                (
                    "fingerprint_key",
                    models.CharField(blank=True, max_length=64, null=True),
                ),
            ],
            options={
                "default_permissions": (),
            },
        ),
        migrations.AlterField(
            model_name="removedtext",
            name="kind",
            field=models.CharField(
                choices=[
                    ("POST", "A post's words"),
                    ("TITLE", "A Topic's title"),
                    ("VOICE", "The words of one version of a decision's reasons"),
                ],
                max_length=5,
            ),
        ),
        migrations.AddConstraint(
            model_name="removedtext",
            constraint=models.UniqueConstraint(
                condition=models.Q(("kind", "VOICE")),
                fields=("version_uuid",),
                name="removed_voice_once",
            ),
        ),
        migrations.AddField(
            model_name="ballotthought",
            name="writer",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to="core.identity",
            ),
        ),
        migrations.AddField(
            model_name="decisionreasons",
            name="circle",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to="core.circle",
            ),
        ),
        migrations.AddField(
            model_name="decisionreasons",
            name="organism",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to="core.livingorganism",
            ),
        ),
        migrations.AddField(
            model_name="decisionreasons",
            name="previous",
            field=models.OneToOneField(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to="core.decisionreasons",
            ),
        ),
        migrations.AddField(
            model_name="decisionreasons",
            name="writer",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to="core.identity",
            ),
        ),
        migrations.AddField(
            model_name="decisionreasonsline",
            name="reasons",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.PROTECT,
                related_name="lines",
                to="core.decisionreasons",
            ),
        ),
        migrations.AddConstraint(
            model_name="ballotthought",
            constraint=models.UniqueConstraint(
                fields=("ballot_uuid", "writer"), name="ballot_thought_one_each"
            ),
        ),
        migrations.AddConstraint(
            model_name="decisionreasons",
            constraint=models.UniqueConstraint(
                fields=("result_uuid", "version"),
                name="decision_reasons_one_of_a_version",
            ),
        ),
        migrations.AddConstraint(
            model_name="decisionreasons",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    models.Q(("previous__isnull", True), ("version", 1)),
                    models.Q(("previous__isnull", False), ("version__gt", 1)),
                    _connector="OR",
                ),
                name="decision_reasons_follow_one_another",
            ),
        ),
        migrations.AddConstraint(
            model_name="decisionreasonsline",
            constraint=models.UniqueConstraint(
                fields=("reasons", "kind"), name="decision_reasons_line_once"
            ),
        ),
        migrations.RunPython(install),
    ]

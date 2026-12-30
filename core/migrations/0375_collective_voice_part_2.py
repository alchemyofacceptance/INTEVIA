"""The Collective voice, part 2 (direction 592).

Box 1. ``core_removalreasonsopened``: one version of a Board's reasons that the Privacy Coordinator opened to judge a
removal request, and his tick, as ``core_removalpostopened`` is for a post. Plain data, no trigger.
``removal_line`` gains one key, ``reasons``: the versions whose words went in that removal. It is migration 0279's
function, word for word, with that key added after ``posts``. Lines written before this keep their text and their mark.

Box 2. A critical decision. ``core_ballottick`` holds a trustee's hidden tick beside a ballot, apart from the answer.
``cv_tally`` counts the ticks of those who voted, once, after the result, writes the two numbers to ``core_decisiontally``
and deletes the ticks in the same act: after it the database cannot say who ticked. It is never called from inside a vote.
``core_decisionraise`` is the Chair's raise. Neither can be changed or deleted, so a critical decision cannot be made
ordinary again. ``cv_critical`` says whether a result is critical and how. The guards of migration 0373 are replaced, by
name, to allow the critical tier and its two further lines exactly where the result is critical; 0373 itself is untouched.
A thought gains the two further answers and a date.

Box 3. ``core_decisionlookagain``: the date on which a critical decision comes back, that it came, and the one answer.

Three new triggers. No seed rows. Forward-only (practice item 340). No existing row is read or changed.
"""

import uuid

import django.db.models.deletion
from django.db import migrations, models


SQL = r"""
CREATE OR REPLACE FUNCTION public.removal_line(asked uuid) RETURNS jsonb LANGUAGE plpgsql STABLE AS $$ BEGIN RETURN (
    SELECT jsonb_build_object(
        'person', encode(sha256(convert_to('intevia-removal-carried-out-v1:' || i.identity_id::text, 'UTF8')), 'hex'),
        'request', r.request_uuid::text, 'number', r.number, 'asked', r.created_at,
        -- When INTEVIA decided, and until when the private page with the decision can be read.
        'decided', (SELECT min(s.at) FROM public.core_removalstep s
                     WHERE s.request_id = r.id AND s.step IN ('GRANTED', 'GRANTED_IN_PART')),
        'page_ends', (SELECT p.ends_at FROM public.core_removaldecisionlink p WHERE p.request_id = r.id),
        -- Every organisation the person had left before the press, and when. The press refuses while they are in one.
        'left', coalesce((SELECT jsonb_agg(jsonb_build_object('organisation', l.organism_id::text, 'at',
                  (SELECT t.effective_at FROM public.core_organismmembershiptransition t
                    WHERE t.membership_id = m.id ORDER BY t.sequence DESC LIMIT 1)) ORDER BY l.organism_id::text, m.id)
              FROM public.core_organismmembership m JOIN public.core_livingorganism l ON l.id = m.living_organism_id
             WHERE m.identity_id = i.id), '[]'),
        'carried_out', (SELECT s.at FROM public.core_removalstep s WHERE s.request_id = r.id AND s.step = 'CARRIED_OUT'),
        'outcome', (SELECT s.step FROM public.core_removalstep s
                     WHERE s.request_id = r.id AND s.step IN ('GRANTED', 'GRANTED_IN_PART') ORDER BY s.at, s.id LIMIT 1),
        -- The posts whose words went. The title of a Topic went with its first post.
        'posts', coalesce((SELECT jsonb_agg(DISTINCT v.post_uuid::text ORDER BY v.post_uuid::text) FROM public.core_removedtext t
              JOIN public.core_discpostversion v ON v.version_uuid = t.version_uuid WHERE t.request_id = r.id AND t.kind = 'POST'), '[]'),
        -- The versions of a Board's reasons whose words went (direction 592). Each is the key of core_decisionreasons.
        'reasons', coalesce((SELECT jsonb_agg(t.version_uuid::text ORDER BY t.version_uuid::text) FROM public.core_removedtext t
              WHERE t.request_id = r.id AND t.kind = 'VOICE'), '[]'),
        -- The Boards whose record keeps the name, and those where it came off.
        'name_kept', coalesce((SELECT jsonb_agg(l.organism_id::text ORDER BY l.organism_id::text) FROM public.core_keptname k
              JOIN public.core_livingorganism l ON l.id = k.living_organism_id WHERE k.request_id = r.id), '[]'),
        'name_off', coalesce((SELECT jsonb_agg(l.organism_id::text ORDER BY l.organism_id::text) FROM public.core_removalground g
              JOIN public.core_livingorganism l ON l.id = g.living_organism_id
             WHERE g.request_id = r.id AND g.ground = 'NAME_OFF_DANGER'), '[]'),
        -- The kinds of ground alone. The sentence of "another reason" stays on its own row, and out of every list and email.
        'grounds', coalesce((SELECT jsonb_agg(g.ground ORDER BY g.ground) FROM public.core_removalground g
             WHERE g.request_id = r.id AND g.ground <> 'NAME_OFF_DANGER'), '[]'))
      FROM public.core_supportrequest r JOIN public.core_identity i ON i.id = r.sender_id WHERE r.request_uuid = asked);
END $$;

CREATE FUNCTION public.cv_tally(p_result uuid) RETURNS void LANGUAGE plpgsql AS $$
-- Count the ticks of one result's ballot, once, and delete them. Only somebody who voted is counted, and no name is kept.
DECLARE v_ballot uuid; v_ticks int; v_cast int;
BEGIN
 SELECT (s.request->>'ballot')::uuid INTO v_ballot FROM public.core_cqact s WHERE s.act_uuid=p_result AND s.operation='SETTLE';
 IF v_ballot IS NULL THEN RETURN; END IF;
 PERFORM pg_advisory_xact_lock(hashtextextended('cv-tally:'||v_ballot::text, 375));
 IF NOT EXISTS(SELECT FROM public.core_decisiontally y WHERE y.result_uuid=p_result)
    AND EXISTS(SELECT FROM public.cv_decided(p_result)) THEN
   SELECT count(*) INTO v_cast FROM public.core_cqact a WHERE a.operation='ANSWER' AND a.request->>'ballot'=v_ballot::text;
   SELECT count(*) INTO v_ticks FROM public.core_ballottick k WHERE k.ballot_uuid=v_ballot
      AND EXISTS(SELECT FROM public.core_cqact a WHERE a.operation='ANSWER' AND a.request->>'ballot'=v_ballot::text AND a.actor_id=k.voter_id);
   INSERT INTO public.core_decisiontally (result_uuid, ballot_uuid, ticks, votes_cast, counted_at)
   VALUES (p_result, v_ballot, v_ticks, v_cast, public.intevia_clock_statement());
 END IF;
 DELETE FROM public.core_ballottick k WHERE k.ballot_uuid=v_ballot;
END $$;

CREATE FUNCTION public.cv_critical(p_result uuid) RETURNS text LANGUAGE sql STABLE AS $$
 -- Whether a result is critical, and how: by the votes (more than half of the votes cast), or raised by the Chair.
 SELECT CASE WHEN EXISTS(SELECT FROM public.core_decisiontally y WHERE y.result_uuid=p_result AND y.ticks*2 > y.votes_cast) THEN 'VOTES'
             WHEN EXISTS(SELECT FROM public.core_decisionraise u WHERE u.result_uuid=p_result) THEN 'RAISED' END $$;

CREATE FUNCTION public.cv_tick_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 IF TG_OP='DELETE' THEN RETURN OLD; END IF;
 IF TG_OP='INSERT' AND EXISTS(SELECT FROM public.core_cqact b JOIN public.core_discboard d ON d.board_uuid=b.board_uuid
        WHERE b.act_uuid=NEW.ballot_uuid AND b.operation IN ('PROCEED','OPEN_VOTE','REOPEN_VOTE') AND public.cv_offered(d.circle_id))
    AND NOT EXISTS(SELECT FROM public.core_cqact s WHERE s.operation='SETTLE' AND s.request->>'ballot'=NEW.ballot_uuid::text) THEN
   RETURN NEW;
 END IF;
 RAISE EXCEPTION 'CV_TICK' USING ERRCODE='integrity_constraint_violation';
END $$;
CREATE TRIGGER cv_tick_guard BEFORE INSERT OR UPDATE OR DELETE ON public.core_ballottick
 FOR EACH ROW EXECUTE FUNCTION public.cv_tick_guard();

CREATE FUNCTION public.cv_stays() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 IF TG_OP='INSERT' AND TG_TABLE_NAME='core_decisionraise' THEN
   PERFORM public.cv_tally(NEW.result_uuid);
   IF public.cv_standing(NEW.result_uuid, NEW.raised_by_id, public.intevia_clock_statement()) IN ('CHAIR','CHAIRS_PART')
      AND public.cv_critical(NEW.result_uuid) IS NULL
      AND NOT EXISTS(SELECT FROM public.core_decisionreasons r WHERE r.result_uuid=NEW.result_uuid) THEN
     NEW.raised_at:=public.intevia_clock_statement();
     RETURN NEW;
   END IF;
   RAISE EXCEPTION 'CV_RAISE' USING ERRCODE='integrity_constraint_violation';
 ELSIF TG_OP='INSERT' THEN
   RETURN NEW;
 END IF;
 -- Neither the count nor the raise is ever changed or deleted: a critical decision cannot be made ordinary again.
 RAISE EXCEPTION 'S015 immutable or append-only row mutation refused' USING ERRCODE='integrity_constraint_violation';
END $$;
CREATE TRIGGER cv_tally_stays BEFORE INSERT OR UPDATE OR DELETE ON public.core_decisiontally
 FOR EACH ROW EXECUTE FUNCTION public.cv_stays();
CREATE TRIGGER cv_raise_stays BEFORE INSERT OR UPDATE OR DELETE ON public.core_decisionraise
 FOR EACH ROW EXECUTE FUNCTION public.cv_stays();

-- Migration 0373's guard of the record, with two changes: the tier is what the result is, and the lock of the thoughts (direction 591) stays.
CREATE OR REPLACE FUNCTION public.cv_reasons_guard() RETURNS trigger LANGUAGE plpgsql AS $$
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
 PERFORM public.cv_tally(NEW.result_uuid);
 IF NEW.tier<>(CASE WHEN public.cv_critical(NEW.result_uuid) IS NULL THEN 'NORMAL' ELSE 'CRITICAL' END) THEN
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

-- Migration 0373's guard of the words, with one change: the two further lines may be written for a critical version.
CREATE OR REPLACE FUNCTION public.cv_line_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 IF TG_OP='INSERT' THEN
   IF NEW.fingerprint_key IS NOT NULL AND btrim(NEW.words)<>'' AND char_length(NEW.words)<=999
      AND EXISTS(SELECT FROM public.core_decisionreasons r WHERE r.id=NEW.reasons_id AND r.execution_xid=pg_current_xact_id()
                  AND (NEW.kind IN ('DECIDED','WHY') OR (NEW.kind IN ('SET_ASIDE','AGAIN_IF') AND r.tier='CRITICAL'))) THEN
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

-- Migration 0373's guard of a thought, with one change: any of its three answers may be the one written. The lock of direction 591 stays.
CREATE OR REPLACE FUNCTION public.cv_thought_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 IF TG_OP='DELETE' THEN RETURN OLD; END IF;
 IF TG_OP='UPDATE' AND (NEW.id<>OLD.id OR NEW.ballot_uuid<>OLD.ballot_uuid OR NEW.writer_id<>OLD.writer_id) THEN
   RAISE EXCEPTION 'CV_THOUGHT' USING ERRCODE='integrity_constraint_violation';
 END IF;
 PERFORM pg_advisory_xact_lock(hashtextextended('cv-thought:'||NEW.ballot_uuid::text,373));
 IF (btrim(NEW.words||NEW.set_aside||NEW.again_if)='' AND NEW.again_on IS NULL) OR char_length(NEW.words)>999 OR char_length(NEW.set_aside)>999
    OR char_length(NEW.again_if)>999 OR NOT public.cv_thought_open(NEW.ballot_uuid, NEW.writer_id) THEN
   RAISE EXCEPTION 'CV_THOUGHT' USING ERRCODE='integrity_constraint_violation';
 END IF;
 RETURN NEW;
END $$;

"""


def install(apps, editor):
    editor.execute(SQL, params=None)


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0373_collective_voice"),
    ]

    operations = [
        migrations.CreateModel(
            name="RemovalReasonsOpened",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True,
                        primary_key=True,
                        serialize=False,
                        verbose_name="ID",
                    ),
                ),
                ("at", models.DateTimeField()),
                ("words_go", models.BooleanField(db_default=False, default=False)),
                (
                    "by",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="core.identity",
                    ),
                ),
                (
                    "reasons",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="core.decisionreasons",
                    ),
                ),
                (
                    "request",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="removal_reasons_opened",
                        to="core.supportrequest",
                    ),
                ),
            ],
            options={
                "ordering": ("at", "pk"),
                "default_permissions": (),
                "constraints": [
                    models.UniqueConstraint(
                        fields=("request", "reasons"),
                        name="removal_reasons_opened_once",
                    )
                ],
            },
        ),
            migrations.CreateModel(
            name="DecisionTally",
            fields=[
                ("result_uuid", models.UUIDField(primary_key=True, serialize=False)),
                ("ballot_uuid", models.UUIDField()),
                ("ticks", models.PositiveIntegerField()),
                ("votes_cast", models.PositiveIntegerField()),
                ("counted_at", models.DateTimeField()),
            ],
            options={
                "default_permissions": (),
            },
        ),
        migrations.AddField(
            model_name="ballotthought",
            name="again_if",
            field=models.TextField(blank=True, default=""),
        ),
        migrations.AddField(
            model_name="ballotthought",
            name="again_on",
            field=models.DateField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="ballotthought",
            name="set_aside",
            field=models.TextField(blank=True, default=""),
        ),
        migrations.CreateModel(
            name="DecisionLookAgain",
            fields=[
                (
                    "reasons",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.PROTECT,
                        primary_key=True,
                        related_name="look_again",
                        serialize=False,
                        to="core.decisionreasons",
                    ),
                ),
                ("result_uuid", models.UUIDField()),
                ("again_on", models.DateField()),
                ("came_at", models.DateTimeField(blank=True, null=True)),
                (
                    "answer",
                    models.CharField(
                        blank=True,
                        choices=[
                            ("TOPIC", "A new Topic was started to look again"),
                            ("NOTHING", "Nothing to change"),
                        ],
                        max_length=7,
                        null=True,
                    ),
                ),
                ("answered_at", models.DateTimeField(blank=True, null=True)),
                ("why", models.TextField(blank=True, default="")),
                ("topic_uuid", models.UUIDField(blank=True, null=True)),
                (
                    "answered_by",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="core.identity",
                    ),
                ),
            ],
            options={
                "default_permissions": (),
            },
        ),
        migrations.CreateModel(
            name="DecisionRaise",
            fields=[
                ("result_uuid", models.UUIDField(primary_key=True, serialize=False)),
                ("raised_at", models.DateTimeField()),
                (
                    "raised_by",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="core.identity",
                    ),
                ),
            ],
            options={
                "default_permissions": (),
            },
        ),
        migrations.CreateModel(
            name="BallotTick",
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
                (
                    "voter",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="core.identity",
                    ),
                ),
            ],
            options={
                "default_permissions": (),
                "constraints": [
                    models.UniqueConstraint(
                        fields=("ballot_uuid", "voter"), name="ballot_tick_one_each"
                    )
                ],
            },
        ),
        migrations.RunPython(install),
    ]

"""Work that is made from a decision: the vote it came from, what happened to it, and the laws it rests on.

Four tables, three columns on an activity and one on a project. One check in the database: work is started only for a vote
of the Board that carried, by a person who sits on that Board now. The rows that exist are not changed. Forward only.
"""

import django.db.models.deletion
from django.db import migrations, models

CHECK = """
CREATE FUNCTION public.service_work_from_a_carried_vote() RETURNS trigger
LANGUAGE plpgsql SET search_path=pg_catalog,public,pg_temp AS $$
DECLARE v_at timestamptz:=public.intevia_clock_statement();
BEGIN
 IF TG_OP='UPDATE' THEN
   IF (NEW.project_id,NEW.result_uuid,NEW.thread_uuid,NEW.board_id) IS DISTINCT FROM
      (OLD.project_id,OLD.result_uuid,OLD.thread_uuid,OLD.board_id) THEN
     RAISE EXCEPTION 'SERVICE_WORK_DECISION_IS_FIXED' USING ERRCODE='23514';
   END IF;
   RETURN NEW;
 END IF;
 IF NOT EXISTS(
   SELECT FROM public.core_cqact r
     JOIN public.core_discboard b ON b.board_uuid=r.board_uuid AND b.organism_id=r.organism_id
     JOIN public.core_circle c ON c.id=b.circle_id AND c.kind='GOVERNANCE'
    WHERE r.act_uuid=NEW.result_uuid AND r.thread_uuid=NEW.thread_uuid AND c.id=NEW.board_id
      AND r.operation='SETTLE' AND r.facts#>>'{count,kind}'='QUALIFIED'
      AND coalesce(r.facts->>'event_kind','DECISION')='DECISION'
      AND coalesce(r.facts->>'disposition','APPLIED')='APPLIED'
      AND NOT coalesce((r.facts->>'restart')::boolean,false)
      AND NOT EXISTS(SELECT FROM public.core_cqact i WHERE i.thread_uuid=r.thread_uuid AND i.board_uuid=r.board_uuid
          AND i.operation='INITIATE' AND i.request ? 'attachment' AND coalesce(i.request#>>'{attachment,kind}','')
              NOT IN ('LAW','PUBLISH_POLICY','PUBLISH_AND_ADOPT_POLICY','BUNDLED_BALLOT'))) THEN
   RAISE EXCEPTION 'SERVICE_WORK_NEEDS_A_CARRIED_VOTE' USING ERRCODE='23514';
 END IF;
 IF NOT EXISTS(
   SELECT FROM public.core_serviceproject p
     JOIN public.core_organismmembership m ON m.living_organism_id=p.living_organism_id AND m.identity_id=p.created_by_id
    JOIN public.core_discboard b ON b.circle_id=NEW.board_id AND b.organism_id=p.living_organism_id
    JOIN public.core_discthread t ON t.thread_uuid=NEW.thread_uuid
    JOIN public.disc_categories cat ON cat.category_uuid=t.category_uuid AND cat.board_uuid=b.board_uuid
    JOIN public.discp_posts first ON first.thread_uuid=t.thread_uuid AND first.post_number=1
    WHERE p.id=NEW.project_id AND p.circle_id=NEW.board_id AND p.template_key='decision'
      AND public.circle_place_at(NEW.board_id,m.id,v_at,v_at)
      AND public.board_can_act(p.living_organism_id,NEW.board_id,m.identity_id,v_at)
      AND (public.disc_audience(b.organism_id,b.circle_id,m.identity_id,cat.access_level,v_at)
           OR (cat.access_level<>'COORDINATORS'
               AND EXISTS(SELECT FROM public.core_cqact o WHERE o.thread_uuid=t.thread_uuid AND o.operation IN ('PROCEED','OPEN_VOTE','CLOSE','NO_BALLOT'))
               AND public.disc_audience(b.organism_id,NULL,m.identity_id,'MEMBERS',v_at)))
      AND ((NOT first.coordinator_hidden AND (NOT first.author_hidden OR EXISTS(
             SELECT FROM public.core_cqact o WHERE o.thread_uuid=t.thread_uuid AND o.operation IN ('PROCEED','OPEN_VOTE','CLOSE','NO_BALLOT'))))
           OR public.disc_office(b.organism_id,b.circle_id,m.identity_id,v_at) IS NOT NULL)) THEN
   RAISE EXCEPTION 'SERVICE_WORK_NEEDS_A_TRUSTEE' USING ERRCODE='23514';
 END IF;
 RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION public.service_work_from_a_carried_vote() FROM PUBLIC;
CREATE TRIGGER service_work_from_a_carried_vote BEFORE INSERT OR UPDATE ON public.core_servicework
FOR EACH ROW EXECUTE FUNCTION public.service_work_from_a_carried_vote();
"""


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0371_discussion_save"),
    ]

    operations = [
        migrations.AddField(
            model_name="serviceproject",
            name="grammar",
            field=models.CharField(db_default="plain", default="plain", max_length=40),
        ),
        migrations.AddField(
            model_name="serviceprojectactivity",
            name="description",
            field=models.TextField(blank=True, db_default="", default=""),
        ),
        migrations.AddField(
            model_name="serviceprojectactivity",
            name="given_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="serviceprojectactivity",
            name="given_by",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to="core.identity",
            ),
        ),
        migrations.CreateModel(
            name="ServiceWorkLaw",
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
                ("binding_uuid", models.UUIDField()),
                (
                    "project",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="laws",
                        to="core.serviceproject",
                    ),
                ),
                (
                    "version",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="core.libraryresourceversion",
                    ),
                ),
            ],
            options={
                "ordering": ("pk",),
                "default_permissions": (),
            },
        ),
        migrations.CreateModel(
            name="ServiceWorkQuestion",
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
                ("now_binding", models.UUIDField(blank=True, null=True)),
                ("now_from", models.DateTimeField(blank=True, null=True)),
                ("finishing", models.BooleanField()),
                ("found_at", models.DateTimeField()),
                ("matters", models.BooleanField(blank=True, null=True)),
                ("why", models.TextField(blank=True, db_default="", default="")),
                ("answered_at", models.DateTimeField(blank=True, null=True)),
                (
                    "activity",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="core.serviceprojectactivity",
                    ),
                ),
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
                (
                    "found_by",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="core.identity",
                    ),
                ),
                (
                    "law",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="questions",
                        to="core.serviceworklaw",
                    ),
                ),
                (
                    "now_version",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="core.libraryresourceversion",
                    ),
                ),
            ],
            options={
                "ordering": ("pk",),
                "default_permissions": (),
            },
        ),
        migrations.CreateModel(
            name="ServiceWorkStep",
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
                (
                    "kind",
                    models.CharField(
                        choices=[
                            ("STARTED", "Work started"),
                            ("GIVEN", "Work given"),
                            ("TAKEN", "Work taken"),
                            ("BEGUN", "Work begun"),
                            ("PUT_BACK", "Work put back"),
                            ("ASKED", "Asked to do the work"),
                            ("YES", "Said yes"),
                            ("NO", "Said no"),
                            ("FINISHED", "Finished"),
                            ("REOPENED", "Opened again"),
                            ("STOPPED", "Stopped"),
                        ],
                        max_length=10,
                    ),
                ),
                ("at", models.DateTimeField()),
                (
                    "activity",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="core.serviceprojectactivity",
                    ),
                ),
                (
                    "by",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="core.identity",
                    ),
                ),
                (
                    "circle",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="core.circle",
                    ),
                ),
                (
                    "project",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="steps",
                        to="core.serviceproject",
                    ),
                ),
                (
                    "to",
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
                "ordering": ("pk",),
                "default_permissions": (),
            },
        ),
        migrations.CreateModel(
            name="ServiceWork",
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
                ("result_uuid", models.UUIDField()),
                ("thread_uuid", models.UUIDField()),
                ("alone", models.BooleanField()),
                ("replaced", models.BooleanField(db_default=False, default=False)),
                ("given_at", models.DateTimeField()),
                ("answered_at", models.DateTimeField(blank=True, null=True)),
                (
                    "asked",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="core.circle",
                    ),
                ),
                (
                    "board",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="core.circle",
                    ),
                ),
                (
                    "given_by",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="core.identity",
                    ),
                ),
                (
                    "project",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="work",
                        to="core.serviceproject",
                    ),
                ),
            ],
            options={
                "default_permissions": (),
                "constraints": [
                    models.UniqueConstraint(
                        condition=models.Q(("replaced", False)),
                        fields=("result_uuid",),
                        name="service_work_once_for_a_decision",
                    )
                ],
            },
        ),
        migrations.AddConstraint(
            model_name="serviceworklaw",
            constraint=models.UniqueConstraint(
                fields=("project", "binding_uuid"), name="service_work_law_once"
            ),
        ),
        migrations.AddConstraint(
            model_name="serviceworkquestion",
            constraint=models.UniqueConstraint(
                fields=("law", "now_binding"),
                name="service_work_question_once",
                nulls_distinct=False,
            ),
        ),
        migrations.AddConstraint(
            model_name="serviceworkquestion",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    models.Q(
                        ("answered_at__isnull", True),
                        ("answered_by__isnull", True),
                        ("matters__isnull", True),
                        ("why", ""),
                    ),
                    models.Q(
                        ("answered_at__isnull", False),
                        ("answered_by__isnull", False),
                        ("matters__isnull", False),
                        models.Q(("why", ""), _negated=True),
                    ),
                    _connector="OR",
                ),
                name="service_work_question_answered_whole",
            ),
        ),
        migrations.RunSQL(CHECK),
    ]

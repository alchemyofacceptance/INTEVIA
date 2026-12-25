"""Keep each offer of a seat on the Board, and each recorded end of a trustee's term. Two new empty tables.

Two installed rules change, by anchored edits against their pinned texts
(core/migrations/_c500_rule_edits.py). Forward only.

sbg_guard_circlejoinrequest: a seat request is taken for a Board that is DORMANT or ELIGIBLE, and for an
elected seat's just-recorded consent (0079). It is now also taken for an ACTIVE Board where an open offer
row names this person, this seat and the Board's decision or the members' date. Nothing else is loosened:
the member must still be active, the seat must still be in the arrangement, and the seat is still filled
only by the Coordinator's decision, whose own guards keep one person to one free seat. An offer seats a person
once: when a request made on it has been decided, the offer is spent and takes no further request, the same
test the page uses for an open offer (core/board_seats.py, _open_offers; direction 132, point 2).

elect_resignation_facts: main's ending of a Board place took only the holder's notice, dated by a resignation
clause. It now also takes, where the request cites no law: the holder's notice on the day they name, where no
Article or Bylaw has a resignation clause for the seat; the Organisation Coordinator's ending of a seat whose
recorded term has ended; and the Coordinator's ending on the Board's own carried decision. The same act, the
same continuity record, the same effects. No day before today is taken.
"""

import uuid

import django.db.models.deletion
from django.db import migrations, models

from core.migrations._c500_rule_edits import edit_rules

OPEN_BOARD = "               AND public.elect_attachment(a.thread_uuid)->'spec'->>'place'=NEW.seat_id) THEN"
OPEN_BOARD_NEW = """               AND public.elect_attachment(a.thread_uuid)->'spec'->>'place'=NEW.seat_id)
          AND NOT (public.s015_fold_effective_state(
            'core_circle', NEW.circle_id, NEW.effective_at, NEW.recorded_at
          ) IS NOT DISTINCT FROM 'ACTIVE' AND EXISTS(
             SELECT FROM public.core_boardseatoffer o
             WHERE o.living_organism_id=v_organism_id AND o.membership_id=NEW.membership_id
               AND o.seat_rule_uuid=NEW.seat_rule_uuid AND o.seat_id=NEW.seat_id AND o.declined_at IS NULL
               AND (o.board_result_uuid IS NOT NULL OR o.members_chose_on IS NOT NULL)
               AND o.offered_at<=NEW.recorded_at
               AND NOT EXISTS(SELECT FROM public.core_circlejoinrequest spent
                 JOIN public.core_circleadmissiondecision decided ON decided.request_id=spent.id
                 WHERE spent.circle_id=NEW.circle_id AND spent.membership_id=o.membership_id
                   AND spent.seat_rule_uuid=o.seat_rule_uuid AND spent.seat_id=o.seat_id
                   AND spent.recorded_at>=o.offered_at))) THEN"""
# elect_resignation_facts (0083): main's own ending of a Board place. Five anchored edits, no new operation.
# A request that cites no law (no binding, no version) may name its reason and last day in "provision":
#   notice:YYYY-MM-DD            the holder's own notice, where no Article or Bylaw has a resignation clause for the seat
#   term:YYYY-MM-DD              the Organisation Coordinator, where the newest recorded term has ended
#   decision:YYYY-MM-DD:<result> the Organisation Coordinator, on the Board's own carried decision
# A request that cites a law is read exactly as before.
END_DECLARE = " due_ timestamptz; notice_ public.core_cqact; src jsonb; g_id bigint;\nBEGIN"
END_DECLARE_NEW = """ due_ timestamptz; notice_ public.core_cqact; src jsonb; g_id bigint;
 said_ text:=coalesce(a.request->>'provision',''); why_ text; day_ date; today_ date:=(p_cut AT TIME ZONE 'UTC')::date; office_ uuid;
BEGIN
 why_:=(CASE WHEN a.request->>'binding' IS NULL AND a.request->>'version' IS NULL AND a.request->>'notice' IS NULL
   AND split_part(said_,':',1) IN ('notice','term','decision') THEN split_part(said_,':',1) END);"""
END_HOLDER = " IF member_.identity_id<>a.actor_id THEN PERFORM public.cq_refuse('ELECT_RESIGN_HOLDER'); END IF;"
END_HOLDER_NEW = """ IF why_ IN ('term','decision') THEN
   office_:=public.circle_lo_office(a.organism_id,a.actor_id,p_cut,p_cut);
   IF office_ IS NULL THEN PERFORM public.cq_refuse('ELECT_RESIGN_HOLDER'); END IF;
 ELSIF member_.identity_id<>a.actor_id THEN PERFORM public.cq_refuse('ELECT_RESIGN_HOLDER'); END IF;"""
END_DATE = (" IF due_ IS NOT NULL AND (NOT isfinite(due_) OR due_<target.effective_at "
            "OR due_<coalesce(notice_.effective_at,p_cut)")
END_DATE_NEW = """ IF why_ IS NOT NULL AND NOT (why_='notice' AND EXISTS(
     SELECT FROM public.core_livingorganism lo CROSS JOIN LATERAL public.l_laws_at(lo.organism_id,p_cut,p_cut) l
     JOIN public.core_libraryresourceversion v ON v.id=l.version
     CROSS JOIN LATERAL jsonb_each((CASE WHEN jsonb_typeof(public.elect_document(v.content)->'resignations')='object'
       THEN public.elect_document(v.content)->'resignations' ELSE '{}'::jsonb END)) clause_
     WHERE lo.id=a.organism_id AND NOT l.inherited AND l.class_name IN ('ARTICLE','BYLAW')
     AND clause_.value->>'place'=target.seat_id)) THEN
   IF split_part(said_,':',2) !~ '^[0-9]{4}-[0-9]{2}-[0-9]{2}$' THEN PERFORM public.cq_refuse('ELECT_RESIGN_DATE'); END IF;
   day_:=split_part(said_,':',2)::date;
   IF day_<today_ THEN PERFORM public.cq_refuse('ELECT_RESIGN_DATE'); END IF;
   IF why_='term' AND NOT coalesce((SELECT t.ends_on<=today_ FROM public.core_boardseatterm t
       WHERE t.living_organism_id=a.organism_id AND t.membership_id=target.membership_id
       AND t.seat_rule_uuid=target.seat_rule_uuid AND t.seat_id=target.seat_id
       ORDER BY t.recorded_at DESC,t.id DESC LIMIT 1),false) THEN PERFORM public.cq_refuse('ELECT_RESIGN_DATE'); END IF;
   IF why_='decision' AND NOT EXISTS(SELECT FROM public.core_cqact r
       JOIN public.core_discboard b ON b.board_uuid=r.board_uuid AND b.organism_id=r.organism_id
       WHERE r.act_uuid::text=split_part(said_,':',3) AND r.organism_id=a.organism_id AND b.circle_id=target.circle_id
       AND r.operation='SETTLE' AND public.elect_attachment(r.thread_uuid) IS NULL
       AND coalesce(r.facts->>'event_kind','DECISION')='DECISION' AND r.facts->'count'->>'kind'='QUALIFIED'
       AND r.recorded_at<=p_cut AND public.cq3_result_visible(r.act_uuid,a.organism_id,a.actor_id,p_cut))
     THEN PERFORM public.cq_refuse('ELECT_RECOGNISER'); END IF;
   due_:=(CASE WHEN day_=today_ THEN p_cut ELSE ((day_+1)::timestamp AT TIME ZONE 'UTC') END);
 END IF;
""" + END_DATE
END_SOURCE = " src:=jsonb_build_object('kind','HOLDER','route','BOARD_RESIGN','reference',target.participation_uuid);"
END_SOURCE_NEW = """ src:=(CASE WHEN office_ IS NULL
   THEN jsonb_build_object('kind','HOLDER','route','BOARD_RESIGN','reference',target.participation_uuid)
   ELSE jsonb_build_object('kind','OFFICE','route','office:LO_COORDINATOR','reference',office_) END);"""
END_FACTS = "'rule_id',g_id,'end',due_,'handover',rule_->'handover','effect',"
END_FACTS_NEW = ("'rule_id',g_id,'end',due_,'handover',rule_->'handover','reason',why_,"
                 "'result',(CASE WHEN why_='decision' THEN split_part(said_,':',3) END),'effect',")

# Each digest is of the rule as the last migration to change it left it: 0146 for the first, 0184 for the second.
RULES = (
    ("public.sbg_guard_circlejoinrequest()",
     "98169a3f10d45edef6f34569d36be48a1d8f0e38a544d28aae1ae6405f7a6e79", OPEN_BOARD, OPEN_BOARD_NEW),
    ("public.elect_resignation_facts(public.core_cqact,timestamptz)",
     "1be73f36b6f01785fb29bafb519428d4051987e44be0569606bdbb412b9f6d0b", END_DECLARE, END_DECLARE_NEW,
     (END_HOLDER, END_HOLDER_NEW), (END_DATE, END_DATE_NEW), (END_SOURCE, END_SOURCE_NEW), (END_FACTS, END_FACTS_NEW)),
)


def install(apps, editor):
    edit_rules(editor, RULES, forward=True)


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0188_own_document_origin'),
    ]

    operations = [
        migrations.CreateModel(
            name='BoardSeatOffer',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('offer_uuid', models.UUIDField(default=uuid.uuid4, editable=False, unique=True)),
                ('seat_rule_uuid', models.UUIDField()),
                ('seat_id', models.CharField(max_length=64)),
                ('offered_at', models.DateTimeField()),
                ('declined_at', models.DateTimeField(blank=True, null=True)),
                ('members_chose_on', models.DateField(blank=True, null=True)),
                ('board_result_uuid', models.UUIDField(blank=True, null=True)),
                ('board_thread_uuid', models.UUIDField(blank=True, null=True)),
                ('board_decided_at', models.DateTimeField(blank=True, null=True)),
                ('until_next_meeting', models.BooleanField(default=False)),
                ('living_organism', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='+', to='core.livingorganism')),
                ('membership', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='+', to='core.organismmembership')),
                ('offered_by', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='+', to='core.identity')),
            ],
            options={
                'default_permissions': (),
            },
        ),
        migrations.CreateModel(
            name='BoardSeatTerm',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('seat_rule_uuid', models.UUIDField()),
                ('seat_id', models.CharField(max_length=64)),
                ('ends_on', models.DateField(blank=True, null=True)),
                ('no_term', models.BooleanField(default=False)),
                ('recorded_at', models.DateTimeField()),
                ('renewal', models.BooleanField(default=False)),
                ('board_result_uuid', models.UUIDField(blank=True, null=True)),
                ('board_thread_uuid', models.UUIDField(blank=True, null=True)),
                ('board_decided_at', models.DateTimeField(blank=True, null=True)),
                ('members_chose_on', models.DateField(blank=True, null=True)),
                ('living_organism', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='+', to='core.livingorganism')),
                ('membership', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='+', to='core.organismmembership')),
                ('recorded_by', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='+', to='core.identity')),
            ],
            options={
                'default_permissions': (),
                'constraints': [models.CheckConstraint(condition=models.Q(models.Q(('ends_on__isnull', False), ('no_term', False)), models.Q(('ends_on__isnull', True), ('no_term', True)), _connector='OR'), name='board_seat_term_date_or_none')],
            },
        ),
        migrations.RunPython(install),
    ]

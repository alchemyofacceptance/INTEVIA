"""Apply the voted Policy first and record the optional payment under its new binding."""
from django.db import migrations

from core.migrations._c500_rule_edits import edit_rules


SQL = """
CREATE FUNCTION public.c500_write_settlement(a public.core_cqact) RETURNS void
LANGUAGE plpgsql AS $$
DECLARE plan jsonb:=a.facts->'domain_plan';
BEGIN
 PERFORM public.c500_write_policy(a);
 IF plan->>'domain'='BUNDLED_BALLOT' THEN
    INSERT INTO public.core_c500paymentapproval
    SELECT child.* FROM jsonb_populate_record(NULL::public.core_c500paymentapproval,
        plan->'approval' || jsonb_build_object('implementation',a.act_uuid,'effective_at',a.effective_at)) child;
 END IF;
END $$;

CREATE FUNCTION public.c500_check_settlement(a public.core_cqact,event_id bigint) RETURNS void
LANGUAGE plpgsql AS $$
DECLARE plan jsonb:=a.facts->'domain_plan'; result_id uuid:=(a.request->>'result')::uuid;
        counted public.core_cqact; expected jsonb; child public.core_c500paymentapproval;
BEGIN
 PERFORM public.c500_check_policy(a,event_id);
 SELECT * INTO STRICT counted FROM public.core_cqact WHERE act_uuid=result_id AND operation='SETTLE';
 SELECT * INTO child FROM public.core_c500paymentapproval WHERE result=result_id;
 IF plan->>'domain'='PUBLISH_AND_ADOPT_POLICY' THEN
    IF FOUND OR plan ? 'approval' THEN PERFORM public.cq_refuse('CQ_COMPLETE'); END IF;
    RETURN;
 END IF;
 expected:=public.c500_payment_evidence((counted.facts->>'ballot')::uuid)
    ||jsonb_build_object('result',result_id,'binding_id',result_id,'law_version',(plan->>'version')::bigint);
 IF expected IS NULL OR plan->>'domain' IS DISTINCT FROM 'BUNDLED_BALLOT'
    OR plan->'approval' IS DISTINCT FROM expected
    OR child.implementation IS DISTINCT FROM a.act_uuid
    OR child.effective_at IS DISTINCT FROM counted.effective_at
    OR child.execution_xid IS DISTINCT FROM a.execution_xid
    OR to_jsonb(child)-ARRAY['implementation','effective_at','recorded_at','execution_xid'] IS DISTINCT FROM expected
 THEN PERFORM public.cq_refuse('CQ_COMPLETE'); END IF;
END $$;
"""

POLICY_DOMAIN = "plan->>'domain'='PUBLISH_AND_ADOPT_POLICY'"
POLICY_RECEIPT_DOMAIN = "a.facts#>>'{domain_plan,domain}'='PUBLISH_AND_ADOPT_POLICY'"
BOTH_DOMAINS = " IN ('PUBLISH_AND_ADOPT_POLICY','BUNDLED_BALLOT')"
LAW_ONLY_FIELDS = "ARRAY['domain','instrument','route']"
PREPARE = " IF plan ? 'reason' THEN"
PROJECT_APPROVAL = """
 IF NOT (plan ? 'reason') AND frozen->>'kind'='BUNDLED_BALLOT' THEN
    approval:=public.c500_payment_plan(ballot.act_uuid,a.act_uuid,version_);
    IF approval IS NULL THEN PERFORM public.cq_refuse('CQ_COMPLETE'); END IF;
    IF approval ? 'reason' THEN plan:=approval;
    ELSE plan:=plan||jsonb_build_object('approval',approval); END IF;
 END IF;
"""

RULES = (
    ("public.c500_settlement_facts(public.core_cqact,timestamptz)", "dc1c71fed358de198794b0ef707ab80aad5b3ab23b201ccbdb1a8d380eddba84",
     "version_ bigint;", "version_ bigint; approval jsonb;", (PREPARE, PROJECT_APPROVAL + PREPARE)),
    ("public.c500_write_policy(public.core_cqact)", "9a7020ab7965e4acb6f6cdfa204cc199d76eeea364f8e2f0eb043f51eb11a191",
     LAW_ONLY_FIELDS, "ARRAY['domain','instrument','route','approval']"),
    ("public.c500_check_policy(public.core_cqact,bigint)", "a2cf095ec6f6f9f21ad9a99b1f9250be619db66bfbccc8a006dff777ca7b395a",
     LAW_ONLY_FIELDS, "ARRAY['domain','instrument','route','approval']"),
    ("public.lib_publication_input()", "6452c50ddbde7ca43e7b1ba3ca3a91ffc83e59b3c8ff91ba575a5a3beebc928a",
     POLICY_RECEIPT_DOMAIN, "a.facts#>>'{domain_plan,domain}'" + BOTH_DOMAINS),
    ("public.l_require_source(bigint,bigint,timestamptz,text,jsonb)", "87173f6347e2b94ab1b5ae5b9b45d222c83a6b009a7e6dce4fc705f831b60385",
     POLICY_RECEIPT_DOMAIN, "a.facts#>>'{domain_plan,domain}'" + BOTH_DOMAINS),
    ("public.cq3_apply()", "410a1f98e824f0f2f72b5704981894930e996103d571437016488f7ade01ac2e",
     POLICY_DOMAIN, "plan->>'domain'" + BOTH_DOMAINS,
     ("public.c500_write_policy(NEW)", "public.c500_write_settlement(NEW)")),
    ("public.cq3_check_committed(public.core_cqact)", "de4edfda6b50b653061df28ef09a1e84f2b2bec6bc1b49160dbce86825a432b1",
     POLICY_DOMAIN, "plan->>'domain'" + BOTH_DOMAINS,
     ("public.c500_check_policy(a,e)", "public.c500_check_settlement(a,e)")),
)


def install(apps, schema_editor):
    edit_rules(schema_editor, RULES, forward=True)


def uninstall(apps, schema_editor):
    with schema_editor.connection.cursor() as cursor:
        cursor.execute("SELECT EXISTS(SELECT FROM public.core_c500paymentapproval)")
        if cursor.fetchone()[0]:
            raise RuntimeError("Reversal would strand a recorded joint payment approval.")
    edit_rules(schema_editor, RULES, forward=False)


class Migration(migrations.Migration):
    dependencies = [("core", "0135_immutable_payment_approval")]
    operations = [
        migrations.RunSQL(SQL, """DROP FUNCTION public.c500_write_settlement(public.core_cqact),
            public.c500_check_settlement(public.core_cqact,bigint);"""),
        migrations.RunPython(install, uninstall),
    ]

"""The root founding rule learns the road for an existing account, and keeps that road shut.

Until now the rule on public.core_rootgenesis accepted one scope, DISPOSABLE_ALPHA, and
required both people to be registered in the founding transaction under disposable test
terms. That road is for disposable databases. Its text is not changed here.

A real site is founded by a person who already has an account. For any scope other than
DISPOSABLE_ALPHA the rule now requires, in this order and each with its own cause:

    R_GENESIS_INPUT_BINDING                    the root's reference, two different people, the request bytes
    R_GENESIS_FOUNDER_NOT_ACTIVE               the founder's account is active
    R_GENESIS_FOUNDER_ADDRESS_NOT_CONFIRMED    the founder's address is confirmed
    R_GENESIS_FOUNDER_SECOND_STEP_OFF          the founder's two-factor authentication is on
    R_GENESIS_REAL_TERMS_REQUIRED              the terms named are real, and the founder has accepted real terms
    R_GENESIS_NOMINEE_NOT_ACTIVE               the nominee's account is active

and then refuses with R_GENESIS_SCOPE_NOT_ISSUED. No scope but DISPOSABLE_ALPHA has an
issued invocation, so no row of another scope can be stored. The later unit that pins an
invocation replaces that last refusal with the checks of its bytes.

Forward only. No row is read or changed. The installed rule is pinned by digest; if it is
not the text this migration expects, nothing is changed and the cause is shown.
"""
from django.db import migrations

from core.migrations._c500_rule_edits import edit_rules

ALPHA_ROAD = """ IF NEW.canonical_reference IS DISTINCT FROM 'intevia-root-lo'
    OR NEW.scope IS DISTINCT FROM 'DISPOSABLE_ALPHA'
"""
EXISTING_ACCOUNT_ROAD = """ IF NEW.scope IS DISTINCT FROM 'DISPOSABLE_ALPHA' THEN
    IF NEW.scope IS NULL OR NEW.canonical_reference IS DISTINCT FROM 'intevia-root-lo'
       OR NEW.founder_id IS NULL OR NEW.nominee_id IS NULL OR NEW.founder_id=NEW.nominee_id
       OR NEW.request_bytes IS NULL
       OR encode(sha256(NEW.request_bytes),'hex') IS DISTINCT FROM NEW.request_fingerprint THEN
       RAISE EXCEPTION 'R_GENESIS_INPUT_BINDING' USING ERRCODE='23514'; END IF;
    request:=convert_from(NEW.request_bytes,'UTF8')::jsonb;
    IF NOT EXISTS(SELECT FROM public.core_identity i JOIN public.auth_user u ON u.id=i.credential_id
          WHERE i.id=NEW.founder_id AND i.access_state='active' AND u.is_active) THEN
       RAISE EXCEPTION 'R_GENESIS_FOUNDER_NOT_ACTIVE' USING ERRCODE='23514'; END IF;
    IF NOT EXISTS(SELECT FROM public.email_foundation_addressrecord a
          WHERE a.identity_id=NEW.founder_id AND a.verified_at IS NOT NULL AND a.verified_address<>'') THEN
       RAISE EXCEPTION 'R_GENESIS_FOUNDER_ADDRESS_NOT_CONFIRMED' USING ERRCODE='23514'; END IF;
    IF NOT EXISTS(SELECT FROM public.core_secondstep s
          WHERE s.identity_id=NEW.founder_id AND s.sealed IS NOT NULL) THEN
       RAISE EXCEPTION 'R_GENESIS_FOUNDER_SECOND_STEP_OFF' USING ERRCODE='23514'; END IF;
    IF NOT EXISTS(SELECT FROM public.core_platformtermsversion v
          WHERE v.terms_version_uuid::text=request->>'terms_version_uuid' AND NOT v.is_fixture)
       OR NOT EXISTS(SELECT FROM public.core_platformtermsacceptance a
          JOIN public.core_platformtermsversion v ON v.id=a.terms_version_id
          WHERE a.accepted_by_identity_id=NEW.founder_id AND NOT v.is_fixture) THEN
       RAISE EXCEPTION 'R_GENESIS_REAL_TERMS_REQUIRED' USING ERRCODE='23514'; END IF;
    IF NOT EXISTS(SELECT FROM public.core_identity i JOIN public.auth_user u ON u.id=i.credential_id
          WHERE i.id=NEW.nominee_id AND i.access_state='active' AND u.is_active) THEN
       RAISE EXCEPTION 'R_GENESIS_NOMINEE_NOT_ACTIVE' USING ERRCODE='23514'; END IF;
    RAISE EXCEPTION 'R_GENESIS_SCOPE_NOT_ISSUED' USING ERRCODE='23514';
 END IF;
""" + ALPHA_ROAD

# The digest is of the rule as 0099 left it (0062's text with its one time call moved to the
# INTEVIA Clock); no later migration changes it.
RULES = (
    ("public.r_genesis_input()",
     "e20129aa31512c682f0ae4fa3b0ceae05209edf9103bde820ccdd0b314c19928", ALPHA_ROAD, EXISTING_ACCOUNT_ROAD),
)


def install(apps, editor):
    edit_rules(editor, RULES, forward=True)


class Migration(migrations.Migration):
    dependencies = [("core", "0177_apply_link_replacement")]
    operations = [migrations.RunPython(install)]

"""The founding of INTEVIA's own organisation by a person who already has an account is joined to a pinned
instruction. No instruction is pinned here, so the road is still shut. Forward only.

New rule, public.r_genesis_site_instruction(scope): the SHA-256 of the Human Governor's founding instruction for
the site that scope names, or nothing. It holds none. Pinning one is a migration of its own that changes this one
small rule by an anchored edit (core/root_invocations/HOW_TO_PIN.md).

public.r_genesis_input(), last changed by 0180: for a scope other than DISPOSABLE_ALPHA its last line refused every
founding (R_GENESIS_SCOPE_NOT_ISSUED). It still refuses with that cause while no instruction is pinned for the
scope. Where one is pinned, the row must carry that instruction's own bytes; the request must name this
organisation, scope, founder and instruction; the instruction must name, each on a line of its own, the scope, the
founder's username and the version of the terms; and the founding authority must be the Human Governor's reserved
principal, with this instruction as its instrument and evidence. The checks 0179 and 0180 put before it are
unchanged: an active founder, a confirmed address, two-factor authentication on, real terms, no successor named.

The Alpha road, for disposable databases, is not touched.
"""
from django.db import migrations

from core.migrations._c500_rule_edits import edit_rules

NEW_RULE = """
CREATE FUNCTION public.r_genesis_site_instruction(p_scope text) RETURNS text LANGUAGE sql IMMUTABLE AS $$
 SELECT issued.pin FROM (VALUES (NULL::text,NULL::text)) AS issued(scope,pin) WHERE issued.scope=p_scope
$$;
"""

SHUT = """    RAISE EXCEPTION 'R_GENESIS_SCOPE_NOT_ISSUED' USING ERRCODE='23514';
 END IF;
"""
JOINED = """    IF public.r_genesis_site_instruction(NEW.scope) IS NULL THEN
       RAISE EXCEPTION 'R_GENESIS_SCOPE_NOT_ISSUED' USING ERRCODE='23514'; END IF;
    IF encode(sha256(NEW.designation_invocation),'hex') IS DISTINCT FROM public.r_genesis_site_instruction(NEW.scope)
       OR NEW.effective_at IS DISTINCT FROM NEW.received_at OR NEW.received_at>NEW.recorded_at
       OR request->>'schema' IS DISTINCT FROM 'R:GENESIS:2'
       OR request->>'organism_uuid' IS DISTINCT FROM NEW.organism_uuid::text
       OR request->>'canonical_reference' IS DISTINCT FROM NEW.canonical_reference
       OR request->>'scope' IS DISTINCT FROM NEW.scope
       OR request->>'request_reference' IS DISTINCT FROM NEW.request_reference
       OR request->>'idempotency_key' IS DISTINCT FROM NEW.idempotency_key
       OR request->>'instruction_sha256' IS DISTINCT FROM public.r_genesis_site_instruction(NEW.scope)
       OR request->>'founder' IS DISTINCT FROM (SELECT identity_id::text FROM public.core_identity WHERE id=NEW.founder_id)
       OR request->>'founder_username' IS DISTINCT FROM (SELECT canonical_username FROM public.core_identity WHERE id=NEW.founder_id)
       OR (string_to_array(convert_from(NEW.designation_invocation,'UTF8'),E'\\n') @> ARRAY[
            'Scope: '||NEW.scope,
            'Founder: '||(SELECT canonical_username FROM public.core_identity WHERE id=NEW.founder_id),
            'Terms version: '||(SELECT v.version_label FROM public.core_platformtermsversion v
               WHERE v.terms_version_uuid::text=request->>'terms_version_uuid')]) IS NOT TRUE THEN
       RAISE EXCEPTION 'R_GENESIS_INSTRUCTION_BINDING' USING ERRCODE='23514'; END IF;
    SELECT * INTO STRICT b FROM public.core_authoritybasis WHERE id=NEW.basis_id;
    SELECT * INTO STRICT p FROM public.core_authorityprincipal WHERE id=b.authority_principal_id;
    IF p.governed_source_namespace IS DISTINCT FROM 'INTEVIA_RESERVED_GENESIS_AUTHORITY_V1'
       OR p.canonical_governed_source_id IS DISTINCT FROM 'urn:intevia:governed-source:reserved-genesis:human-governor:carmian-owen:intevia-v1.0'
       OR p.bootstrap_invocation_fingerprint IS DISTINCT FROM '57a247b376dfff11834ba8521ed66589a02b2cbf3c45e04bfc6f3738ea7367d7'
       OR b.derivation_root_principal_id IS DISTINCT FROM p.id OR b.issuer_id IS DISTINCT FROM NEW.founder_id
       OR b.authority_class IS DISTINCT FROM 'GENESIS' OR b.scope_fingerprint IS DISTINCT FROM NEW.request_fingerprint
       OR b.instrument_reference IS DISTINCT FROM 'sha256:'||public.r_genesis_site_instruction(NEW.scope)
       OR b.evidence_reference IS DISTINCT FROM 'sha256:'||public.r_genesis_site_instruction(NEW.scope)
       OR b.effective_at IS DISTINCT FROM NEW.effective_at THEN
       RAISE EXCEPTION 'R_GENESIS_PRINCIPAL_BINDING' USING ERRCODE='23514'; END IF;
    IF EXISTS(SELECT FROM public.core_livingorganism WHERE platform_root) THEN
       RAISE EXCEPTION 'R_GENESIS_ALREADY_EXISTS' USING ERRCODE='23514'; END IF;
    RETURN NEW;
 END IF;
"""

# The digest is of the rule as 0180 left it, the last migration to change it.
RULES = (
    ("public.r_genesis_input()",
     "dcfe7ea4df6e32d2ac86e69d60f37c9493b0fbc28bc742106c4a14a2aac063a1", SHUT, JOINED),
)


def install(apps, editor):
    """Edits public.r_genesis_input() so that a founding outside the disposable Alpha needs a pinned instruction. A
    rule that differs from its pinned text stops the migration."""
    # Apply the one rule edit. A rule that is not its pinned text stops the migration and nothing is changed.
    edit_rules(editor, RULES, forward=True)


class Migration(migrations.Migration):
    """Joins the founding of INTEVIA's own organisation to a pinned instruction, and pins none. Forward only."""
    dependencies = [("core", "0241_own_quorum_and_withdrawn_offer")]
    operations = [migrations.RunSQL(NEW_RULE), migrations.RunPython(install)]

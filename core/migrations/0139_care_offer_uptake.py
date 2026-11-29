"""Bind one human formation to version two of the CARE reply whose offer was accepted."""
from importlib import import_module

from django.db import migrations

ACTIONS = import_module("core.migrations.0138_care_discussion_guidance").ACTIONS

FORWARD = """
ALTER TABLE public.core_c500bundle
 ADD COLUMN care_offer uuid REFERENCES public.core_c500guidance(receipt),
 ADD COLUMN care_edit uuid UNIQUE REFERENCES public.core_discpostversion(version_uuid)
   DEFERRABLE INITIALLY DEFERRED,
 ADD CHECK ((care_offer IS NULL) = (care_edit IS NULL));

-- Before formation the original opening must still qualify against this precise office observation.
CREATE FUNCTION public.c500_accept_offer() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 IF NEW.care_edit IS NOT NULL THEN RAISE EXCEPTION 'C500_OFFER' USING ERRCODE='23514'; END IF;
 IF NEW.care_offer IS NULL THEN RETURN NEW; END IF;
 IF NOT EXISTS(SELECT FROM public.core_c500guidance g
    JOIN public.discp_posts post ON post.post_uuid=g.receipt AND post.version_uuid=g.receipt
    JOIN public.core_careofficeobservation o ON o.event_uuid=g.office_observation
    JOIN public.core_heldpolicyproposal h ON h.request_uuid=NEW.policy_signature
    CROSS JOIN LATERAL public.c500_payment_gap(NEW.thread_uuid,NEW.payment_opening) gap
    WHERE g.receipt=NEW.care_offer AND g.thread_uuid=NEW.thread_uuid AND g.kind='PAYMENT_GAP'
      AND NOT post.author_hidden AND NOT post.coordinator_hidden AND gap.observation=g.office_observation
      AND h.binding_id=o.binding_uuid AND h.head_id=o.library_version_id
      AND h.execution_xid=pg_current_xact_id()) THEN
    RAISE EXCEPTION 'C500_OFFER' USING ERRCODE='23514';
 END IF;
 NEW.care_edit:=gen_random_uuid();
 RETURN NEW;
END $$;
CREATE TRIGGER c500_offer_input BEFORE INSERT ON public.core_c500bundle
 FOR EACH ROW EXECUTE FUNCTION public.c500_accept_offer();

CREATE OR REPLACE VIEW public.c500_guidance_actions AS
""" + ACTIONS + """
 UNION ALL
 SELECT b.care_edit,'OFFER_ACCEPTED',h.request_uuid,b.thread_uuid,h.signed_at,h.execution_xid,
        g.author,g.access_epoch,words.body,
        g.payload || jsonb_build_object('operation','EDIT','request',b.care_edit,'care_guidance',b.care_edit,
          'predecessor',g.receipt,'quote',NULL,'body_fingerprint',public.discp_body_fingerprint(words.body))
 FROM public.core_c500bundle b JOIN public.c500_guidance_reply g ON g.receipt=b.care_offer
 JOIN public.core_heldpolicyproposal h ON h.request_uuid=b.policy_signature
 CROSS JOIN LATERAL (SELECT 'A trustee accepted the offer to revise the Policy and vote on both parts.'::text AS body) words;

CREATE FUNCTION public.c500_append_offer_edit() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE edit public.c500_guidance_actions;
BEGIN
 SELECT * INTO STRICT edit FROM public.c500_guidance_actions WHERE receipt=NEW.care_edit;
 PERFORM public.discp_execute(edit.payload,edit.body,edit.author,edit.access_epoch,edit.recorded_at);
 RETURN NULL;
END $$;
CREATE TRIGGER c500_append_offer_edit AFTER INSERT ON public.core_c500bundle
 FOR EACH ROW WHEN (NEW.care_offer IS NOT NULL) EXECUTE FUNCTION public.c500_append_offer_edit();

CREATE FUNCTION public.c500_verify_offer_edit() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 IF NOT EXISTS(SELECT FROM public.core_discpostversion v JOIN public.core_discpost p USING(post_uuid)
      JOIN public.core_discbody d USING(version_uuid)
      JOIN public.c500_guidance_actions g ON g.receipt=v.act_uuid
      JOIN public.core_livingorganismevent e ON e.event_uuid=v.act_uuid
      WHERE v.version_uuid=NEW.care_edit AND p.post_uuid=NEW.care_offer AND v.predecessor=NEW.care_offer
        AND p.author_id=g.author AND p.thread_uuid=NEW.thread_uuid AND v.version_number=2
        AND g.cause=NEW.policy_signature AND d.markdown=g.body AND public.discp_event_matches(e)) THEN
   RAISE EXCEPTION 'C500_OFFER_EDIT' USING ERRCODE='23514';
 END IF;
 RETURN NULL;
END $$;
CREATE CONSTRAINT TRIGGER c500_verified_offer AFTER INSERT ON public.core_c500bundle
 DEFERRABLE INITIALLY DEFERRED FOR EACH ROW WHEN (NEW.care_offer IS NOT NULL)
 EXECUTE FUNCTION public.c500_verify_offer_edit();
"""

REVERSE = """
DO $$ BEGIN
 IF EXISTS(SELECT FROM public.core_c500bundle WHERE care_offer IS NOT NULL) THEN
    RAISE EXCEPTION 'Recorded CARE offer acceptances require their version history.' USING ERRCODE='23514';
 END IF;
END $$;
DROP TRIGGER c500_verified_offer ON public.core_c500bundle;
DROP TRIGGER c500_append_offer_edit ON public.core_c500bundle;
DROP TRIGGER c500_offer_input ON public.core_c500bundle;
DROP FUNCTION public.c500_verify_offer_edit(),public.c500_append_offer_edit(),public.c500_accept_offer();
CREATE OR REPLACE VIEW public.c500_guidance_actions AS """ + ACTIONS + """;
ALTER TABLE public.core_c500bundle DROP COLUMN care_offer, DROP COLUMN care_edit;
"""


def install(apps, editor):
    editor.execute(FORWARD)


def uninstall(apps, editor):
    editor.execute(REVERSE)


class Migration(migrations.Migration):
    dependencies = [("core", "0138_care_discussion_guidance")]
    operations = [migrations.RunPython(install, uninstall)]

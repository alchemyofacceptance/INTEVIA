import uuid

import django.db.models.deletion
from django.db import migrations, models

# One question to one named person, and their answer. The first kind asks an author to hand a document over.
RULES = r"""
CREATE FUNCTION public.information_request_trustee(p_lo bigint, p_person bigint, p_cut timestamptz) RETURNS boolean
LANGUAGE sql STABLE SET search_path = pg_catalog, public AS $$
    SELECT EXISTS (SELECT FROM public.core_circle board
                     JOIN public.core_organismmembership m ON m.living_organism_id = p_lo AND m.identity_id = p_person
                    WHERE board.parent_organism_id = p_lo AND board.kind = 'GOVERNANCE'
                      AND public.circle_place_at(board.id, m.id, p_cut, p_cut)
                      AND public.board_can_act(p_lo, board.id, p_person, p_cut))
$$;

-- May this person ask an author for a document: a trustee in office, or an Organisation Coordinator.
CREATE FUNCTION public.information_request_office(p_lo bigint, p_person bigint, p_cut timestamptz) RETURNS boolean
LANGUAGE sql STABLE SET search_path = pg_catalog, public AS $$
    SELECT public.circle_lo_office(p_lo, p_person, p_cut, p_cut) IS NOT NULL
        OR public.information_request_trustee(p_lo, p_person, p_cut)
$$;

CREATE FUNCTION public.information_request_here(p_lo bigint, p_person bigint, p_cut timestamptz) RETURNS boolean
LANGUAGE sql STABLE SET search_path = pg_catalog, public AS $$
    SELECT coalesce(public.disc_member_state(p_lo, p_person, p_cut), '') IN ('ACTIVE','PROBATIONARY','RESTRICTED','SUSPENDED')
       AND EXISTS (SELECT FROM public.core_identity i JOIN public.auth_user u ON u.id = i.credential_id
                    WHERE i.id = p_person AND i.access_state = 'active' AND u.is_active)
$$;

-- A document that its author alone looks after, and may hand over.
CREATE FUNCTION public.lib_document_to_hand_over(p_document bigint) RETURNS boolean
LANGUAGE sql STABLE SET search_path = pg_catalog, public AS $$
    SELECT public.lib_document_keeper(p_document) = 'AUTHOR'
       AND EXISTS (SELECT FROM public.lib_document_editions(p_document))
       AND EXISTS (SELECT FROM public.core_libraryresource r
                     JOIN public.core_libdocumentauthorclaim claim ON claim.version_id = r.current_version_id
                    WHERE r.id = p_document AND claim.declaration_kind = 'OWN')
$$;

CREATE FUNCTION public.information_request_input() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, public AS $$
DECLARE stamp timestamptz := public.intevia_clock_statement();
BEGIN
    IF TG_OP = 'UPDATE' THEN
        IF OLD.outcome <> '' OR NEW.outcome = ''
           OR (NEW.id, NEW.request_uuid, NEW.kind, NEW.living_organism_id, NEW.document_id, NEW.asked_by_id, NEW.asked_id, NEW.note, NEW.asked_at)
              IS DISTINCT FROM
              (OLD.id, OLD.request_uuid, OLD.kind, OLD.living_organism_id, OLD.document_id, OLD.asked_by_id, OLD.asked_id, OLD.note, OLD.asked_at)
        THEN RAISE EXCEPTION 'INFORMATION_REQUEST_FIXED' USING ERRCODE = '23514'; END IF;
        NEW.ended_at := stamp;
        RETURN NEW;
    END IF;
    PERFORM 1 FROM public.core_libraryresource WHERE id = NEW.document_id FOR UPDATE;
    IF NEW.outcome <> '' OR NEW.asked_by_id = NEW.asked_id
       OR NEW.asked_id IS DISTINCT FROM public.lib_document_author(NEW.document_id)
       OR NEW.living_organism_id IS DISTINCT FROM (SELECT d.organisation_id FROM public.core_librarydocument d WHERE d.resource_id = NEW.document_id)
       OR NOT public.lib_document_to_hand_over(NEW.document_id)
       OR NOT public.information_request_office(NEW.living_organism_id, NEW.asked_by_id, stamp)
       OR NOT public.information_request_here(NEW.living_organism_id, NEW.asked_id, stamp)
    THEN RAISE EXCEPTION 'INFORMATION_REQUEST_REFUSED' USING ERRCODE = '23514'; END IF;
    IF EXISTS (SELECT FROM public.core_informationrequest r WHERE r.document_id = NEW.document_id AND r.outcome = 'KEPT'
                  AND r.ended_at > stamp - interval '30 days')
    THEN RAISE EXCEPTION 'INFORMATION_REQUEST_TOO_SOON' USING ERRCODE = '23514'; END IF;
    NEW.asked_at := stamp;
    RETURN NEW;
END $$;
CREATE TRIGGER information_request_input BEFORE INSERT OR UPDATE ON public.core_informationrequest
FOR EACH ROW EXECUTE FUNCTION public.information_request_input();

-- A request ends with the membership of either person. It does not come back if they join again.
CREATE FUNCTION public.information_request_departed() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, public AS $$
BEGIN
    UPDATE public.core_informationrequest r SET outcome = 'CLOSED' FROM public.core_organismmembership m
     WHERE m.id = NEW.membership_id AND r.living_organism_id = m.living_organism_id AND r.outcome = ''
       AND m.identity_id IN (r.asked_by_id, r.asked_id);
    RETURN NULL;
END $$;
CREATE TRIGGER information_request_departed AFTER INSERT ON public.core_organismmembershiptransition
FOR EACH ROW WHEN (NEW.resulting_state NOT IN ('ACTIVE','PROBATIONARY','RESTRICTED','SUSPENDED'))
EXECUTE FUNCTION public.information_request_departed();
"""


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0500_who_looks_after_a_document"),
    ]

    operations = [
        migrations.CreateModel(
            name="InformationRequest",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("request_uuid", models.UUIDField(default=uuid.uuid4, editable=False, unique=True)),
                ("kind", models.CharField(choices=[("HAND_OVER", "Hand a document over")], max_length=16)),
                ("note", models.CharField(blank=True, default="", max_length=300)),
                ("asked_at", models.DateTimeField()),
                ("outcome", models.CharField(blank=True, choices=[("AGREED", "Agreed"), ("KEPT", "Kept"), ("CLOSED", "Closed by itself")], default="", max_length=8)),
                ("ended_at", models.DateTimeField(null=True)),
                ("asked", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="+", to="core.identity")),
                ("asked_by", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="+", to="core.identity")),
                ("document", models.ForeignKey(null=True, on_delete=django.db.models.deletion.PROTECT, related_name="+", to="core.librarydocument")),
                ("living_organism", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="+", to="core.livingorganism")),
            ],
            options={
                "default_permissions": (),
                "constraints": [
                    models.UniqueConstraint(condition=models.Q(("outcome", "")), fields=("document",), name="information_request_one_open"),
                    models.CheckConstraint(condition=models.Q(("document__isnull", False), ("kind", "HAND_OVER")), name="information_request_known"),
                    models.CheckConstraint(condition=models.Q(models.Q(("ended_at__isnull", True), ("outcome", "")),
                                                              models.Q(("ended_at__isnull", False), ("outcome__in", ("AGREED", "KEPT", "CLOSED"))), _connector="OR"),
                                           name="information_request_ended"),
                ],
            },
        ),
        migrations.RunSQL(RULES),
    ]

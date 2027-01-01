"""Django models for INTEVIA's core governed records."""

import hashlib
import re
import uuid
from datetime import datetime, timezone

from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.db import connections, models
from django.db.models import Q

from core.clock_fields import ClockDateTimeField
from core.identity import canonical_username_v1


class _S012Index(models.Index):
    max_name_length = 63

    def deconstruct(self):
        _, args, kwargs = super().deconstruct()
        return "django.db.models.Index", args, kwargs

    def __eq__(self, other):
        if not isinstance(other, models.Index):
            return NotImplemented
        _, self_args, self_kwargs = self.deconstruct()
        _, other_args, other_kwargs = other.deconstruct()
        return (self_args, self_kwargs) == (other_args, other_kwargs)

# ---------------------------------------------------------
# Identity
# ---------------------------------------------------------
# Canonical durable Human identity. Django User remains the credential and
# session substrate; organisational belonging and authority remain external.
# ---------------------------------------------------------
class ColourMode(models.TextChoices):
    DEVICE = "device", "Use device setting"
    LIGHT = "light", "Light"
    DARK = "dark", "Dark"


class Identity(models.Model):
    ColourMode = ColourMode

    class AccessState(models.TextChoices):
        PENDING = "pending", "Pending"
        ACTIVE = "active", "Active"
        RESTRICTED = "restricted", "Restricted"
        DEACTIVATED = "deactivated", "Deactivated"

    identity_id = models.UUIDField(
        default=uuid.uuid4,
        editable=False,
        unique=True,
    )
    credential = models.OneToOneField(
        User,
        on_delete=models.PROTECT,
        related_name="intevia_identity",
    )
    display_name = models.CharField(max_length=90, blank=True)
    colour_mode = models.CharField(
        max_length=6,
        choices=ColourMode.choices,
        default=ColourMode.DEVICE,
        db_default=ColourMode.DEVICE,
    )
    canonical_username = models.CharField(max_length=255, unique=True)
    access_state = models.CharField(
        max_length=16,
        choices=AccessState.choices,
        default=AccessState.PENDING,
        db_index=True,
    )
    access_epoch = models.PositiveBigIntegerField(default=0)
    created_at = ClockDateTimeField(auto_now_add=True)
    updated_at = ClockDateTimeField(auto_now=True)
    activated_at = models.DateTimeField(null=True, blank=True)
    restricted_at = models.DateTimeField(null=True, blank=True)
    deactivated_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=Q(access_epoch__gte=0),
                name="identity_access_epoch_nonnegative",
            ),
            models.CheckConstraint(
                condition=Q(colour_mode__in=ColourMode.values),
                name="identity_colour_mode_valid",
            ),
            models.CheckConstraint(
                condition=Q(
                    access_state__in=(
                        "pending",
                        "active",
                        "restricted",
                        "deactivated",
                    )
                ),
                name="identity_access_state_valid",
            ),
        ]

    def clean(self):
        if self.credential_id is not None:
            expected = canonical_username_v1(self.credential.username)
            if self.canonical_username != expected:
                raise ValidationError(
                    {"canonical_username": "must match credential username"}
                )

    def save(self, *args, **kwargs):
        if self._state.adding and not self.canonical_username:
            self.canonical_username = canonical_username_v1(
                self.credential.username
            )
        if self.pk is not None:
            original = type(self).objects.filter(pk=self.pk).values_list(
                "identity_id", flat=True
            ).first()
            if original is not None and original != self.identity_id:
                raise ValidationError("identity_id is immutable")
        self.full_clean()
        return super().save(*args, **kwargs)

    def __str__(self):
        return self.display_name or "Historical Identity"


# ---------------------------------------------------------
# Role
# ---------------------------------------------------------
# Represents a functional or conceptual role within INTEVIA.
# Examples:
#   - User (the human)
#   - Gee  (meaning layer)
#   - Coe  (implementation layer)
#
# This model is intentionally flexible so the ontology can
# evolve (e.g., Mentor, Reviewer, Observer).
# ---------------------------------------------------------
class Role(models.Model):
    # Name of the role (unique).
    # Rule of 9s → 90 chars.
    name = models.CharField(max_length=90, unique=True)

    # Optional description for clarity.
    # Rule of 9s → 270 chars (3× identity length).
    description = models.CharField(max_length=270, blank=True)

    # Timestamp for continuity layer.
    created_at = ClockDateTimeField(auto_now_add=True)

    def __str__(self):
        return self.name


# ---------------------------------------------------------
# ProfileRole (Compatibility Bridge)
# ---------------------------------------------------------
# Retained for S001-S006 prerequisite compatibility only. It is not
# membership, organisational authority, or Human Governor designation.
# ---------------------------------------------------------
class ProfileRole(models.Model):
    identity = models.ForeignKey(Identity, on_delete=models.CASCADE)

    # Link to Role (the conceptual function).
    role = models.ForeignKey(Role, on_delete=models.CASCADE)

    # Timestamp for continuity layer.
    assigned_at = ClockDateTimeField(auto_now_add=True)

    class Meta:
        # Prevent duplicate assignments.
        unique_together = ('identity', 'role')

    def __str__(self):
        return f"{self.identity} → {self.role}"


class IdentityTransition(models.Model):
    class Action(models.TextChoices):
        PROVISION = "provision", "Provision"
        ACTIVATE = "activate", "Activate"
        RESTRICT = "restrict", "Restrict"
        DEACTIVATE = "deactivate", "Deactivate"
        REACTIVATE = "reactivate", "Reactivate"
        REPLACE_CREDENTIAL = "replace_credential", "Replace credential"
        RETIRE_CREDENTIAL = "retire_credential", "Retire credential"
        UPDATE_USERNAME = "update_username", "Update username"
        CORRECT = "correct", "Correct"

    class ReasonCategory(models.TextChoices):
        PROVISIONING = "provisioning", "Provisioning"
        GOVERNED_ACTIVATION = "governed_activation", "Governed activation"
        ACCESS_REVIEW = "access_review", "Access review"
        SECURITY = "security", "Security"
        HUMAN_REQUEST = "human_request", "Human request"
        CREDENTIAL_CHANGE = "credential_change", "Credential change"
        CORRECTION = "correction", "Correction"
        OTHER = "other", "Other"

    identity = models.ForeignKey(
        Identity,
        on_delete=models.PROTECT,
        related_name="access_transitions",
    )
    action = models.CharField(max_length=32, choices=Action.choices)
    prior_state = models.CharField(
        max_length=16,
        choices=Identity.AccessState.choices,
        null=True,
        blank=True,
    )
    resulting_state = models.CharField(
        max_length=16,
        choices=Identity.AccessState.choices,
    )
    requesting_actor = models.ForeignKey(
        Identity,
        on_delete=models.PROTECT,
        related_name="requested_identity_transitions",
        null=True,
        blank=True,
    )
    authority_reference = models.CharField(max_length=255)
    technical_executor = models.CharField(max_length=120)
    evidence_reference = models.CharField(max_length=255)
    reason_category = models.CharField(
        max_length=32,
        choices=ReasonCategory.choices,
    )
    correlation_id = models.UUIDField(unique=True)
    occurred_at = models.DateTimeField()
    effective_at = models.DateTimeField(null=True, blank=True)
    received_at = models.DateTimeField(null=True, blank=True)
    recorded_at = models.DateTimeField(null=True, blank=True, editable=False)
    previous_transition = models.OneToOneField(
        "self",
        on_delete=models.PROTECT,
        related_name="next_transition",
        null=True,
        blank=True,
    )
    corrects_transition = models.ForeignKey(
        "self",
        on_delete=models.PROTECT,
        related_name="corrections",
        null=True,
        blank=True,
    )

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=Q(action="provision")
                | Q(prior_state__isnull=False),
                name="identity_transition_prior_required",
            ),
            models.CheckConstraint(
                condition=Q(corrects_transition__isnull=True)
                | Q(action="correct"),
                name="identity_correction_action_required",
            ),
        ]
        indexes = [
            models.Index(
                fields=("identity", "occurred_at"),
                name="identity_transition_time_idx",
            ),
        ]

    def clean(self):
        if (
            self.previous_transition_id is not None
            and self.previous_transition.identity_id != self.identity_id
        ):
            raise ValidationError(
                "previous_transition must belong to the same Identity"
            )
        if (
            self.corrects_transition_id is not None
            and self.corrects_transition.identity_id != self.identity_id
        ):
            raise ValidationError(
                "corrects_transition must belong to the same Identity"
            )

    def save(self, *args, **kwargs):
        if self.pk is not None:
            raise ValidationError("IdentityTransition is append-only")
        self.full_clean()
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError("IdentityTransition cannot be deleted")


class OriginatingMembershipProvisioningRequest(models.Model):
    identity = models.ForeignKey(
        Identity,
        on_delete=models.PROTECT,
        related_name="originating_membership_requests",
    )
    organism_reference = models.CharField(max_length=120)
    contract_version = models.PositiveIntegerField()
    correlation_id = models.UUIDField(unique=True)
    authority_reference = models.CharField(max_length=255)
    evidence_reference = models.CharField(max_length=255)
    requested_at = models.DateTimeField()
    supersedes = models.OneToOneField(
        "self",
        on_delete=models.PROTECT,
        related_name="superseded_by",
        null=True,
        blank=True,
    )
    superseded_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("identity", "organism_reference"),
                condition=Q(superseded_at__isnull=True),
                name="one_active_originating_membership_intent",
            ),
            models.CheckConstraint(
                condition=Q(contract_version__gte=1),
                name="originating_contract_version_positive",
            ),
            models.CheckConstraint(
                condition=Q(supersedes__isnull=True)
                | ~Q(pk=models.F("supersedes_id")),
                name="originating_request_not_self_superseding",
            ),
        ]
        indexes = [
            models.Index(
                fields=("identity", "requested_at"),
                name="originating_request_time_idx",
            ),
        ]


class ProvisioningReconciliationAttempt(models.Model):
    class State(models.TextChoices):
        REQUESTED = "requested", "Requested"
        DISPATCHED = "dispatched", "Dispatched"
        ACKNOWLEDGED = "acknowledged", "Acknowledged"
        FULFILLED = "fulfilled", "Fulfilled"
        HELD = "held", "Held"
        REJECTED = "rejected", "Rejected"
        SUPERSEDED = "superseded", "Superseded"
        CORRECTED = "corrected", "Corrected"

    request = models.ForeignKey(
        OriginatingMembershipProvisioningRequest,
        on_delete=models.PROTECT,
        related_name="reconciliation_attempts",
    )
    state = models.CharField(max_length=16, choices=State.choices)
    authority_reference = models.CharField(max_length=255)
    evidence_reference = models.CharField(max_length=255)
    correlation_id = models.UUIDField(unique=True)
    occurred_at = models.DateTimeField()
    previous_attempt = models.OneToOneField(
        "self",
        on_delete=models.PROTECT,
        related_name="next_attempt",
        null=True,
        blank=True,
    )
    corrects_attempt = models.ForeignKey(
        "self",
        on_delete=models.PROTECT,
        related_name="corrections",
        null=True,
        blank=True,
    )

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=Q(corrects_attempt__isnull=True)
                | Q(state="corrected"),
                name="provision_correction_state_required",
            ),
            models.CheckConstraint(
                condition=Q(previous_attempt__isnull=True)
                | ~Q(pk=models.F("previous_attempt_id")),
                name="provision_attempt_not_self_previous",
            ),
        ]
        indexes = [
            models.Index(
                fields=("request", "occurred_at"),
                name="provision_attempt_time_idx",
            ),
        ]

    def clean(self):
        if (
            self.previous_attempt_id is not None
            and self.previous_attempt.request_id != self.request_id
        ):
            raise ValidationError(
                "previous_attempt must belong to the same request"
            )
        if (
            self.corrects_attempt_id is not None
            and self.corrects_attempt.request_id != self.request_id
        ):
            raise ValidationError(
                "corrects_attempt must belong to the same request"
            )

    def save(self, *args, **kwargs):
        if self.pk is not None:
            raise ValidationError(
                "ProvisioningReconciliationAttempt is append-only"
            )
        self.full_clean()
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError(
            "ProvisioningReconciliationAttempt cannot be deleted"
        )


class Contribution(models.Model):
    class State(models.TextChoices):
        DRAFT = "draft", "Draft"
        SUBMITTED = "submitted", "Submitted"
        UNDER_REVIEW = "under_review", "Under review"
        ACCEPTED = "accepted", "Accepted"
        REJECTED = "rejected", "Rejected"
        CORRECTION_REQUESTED = "correction_requested", "Correction requested"
        CORRECTION_PENDING_REVIEW = (
            "correction_pending_review",
            "Correction pending review",
        )
        WITHDRAWN = "withdrawn", "Withdrawn"
        ARCHIVED = "archived", "Archived"

    contribution_id = models.CharField(max_length=120, unique=True)
    contributor = models.ForeignKey(
        Identity,
        on_delete=models.PROTECT,
        related_name="contributions",
    )
    state = models.CharField(
        max_length=32,
        choices=State.choices,
        default=State.DRAFT,
        db_index=True,
    )
    current_version = models.ForeignKey(
        "ContributionVersion",
        on_delete=models.PROTECT,
        related_name="current_for_contributions",
        null=True,
        blank=True,
    )
    created_at = ClockDateTimeField(auto_now_add=True)
    updated_at = ClockDateTimeField(auto_now=True)
    archived_at = models.DateTimeField(null=True, blank=True, db_index=True)

    def clean(self):
        if (
            self.current_version_id is not None
            and self.current_version.contribution_id != self.pk
        ):
            raise ValidationError(
                "current_version must belong to this Contribution"
            )

    def __str__(self):
        return self.contribution_id


class ContributionVersion(models.Model):
    class State(models.TextChoices):
        CURRENT = "current", "Current"
        SUPERSEDED = "superseded", "Superseded"
        RESTRICTED = "restricted", "Restricted"
        ERASED_CONTENT = "erased_content", "Erased content"

    contribution = models.ForeignKey(
        Contribution,
        on_delete=models.PROTECT,
        related_name="versions",
    )
    version_number = models.PositiveIntegerField()
    state = models.CharField(
        max_length=24,
        choices=State.choices,
        default=State.CURRENT,
        db_index=True,
    )
    content = models.TextField(null=True, blank=True)
    attachment_references = models.JSONField(default=list, blank=True)
    supersedes = models.OneToOneField(
        "self",
        on_delete=models.PROTECT,
        related_name="superseded_by",
        null=True,
        blank=True,
    )
    created_by = models.ForeignKey(
        Identity,
        on_delete=models.PROTECT,
        related_name="created_contribution_versions",
    )
    created_at = ClockDateTimeField(auto_now_add=True)
    restricted_at = models.DateTimeField(null=True, blank=True)
    erased_at = models.DateTimeField(null=True, blank=True)
    legal_hold = models.BooleanField(default=False)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("contribution", "version_number"),
                name="unique_contribution_version_number",
            ),
        ]
        indexes = [
            models.Index(
                fields=("contribution", "version_number"),
                name="contrib_version_order_idx",
            ),
        ]

    def clean(self):
        if self.supersedes_id is None:
            return
        if self.supersedes_id == self.pk:
            raise ValidationError("a version cannot supersede itself")
        if self.supersedes.contribution_id != self.contribution_id:
            raise ValidationError(
                "supersedes must belong to the same Contribution"
            )

    def __str__(self):
        return f"{self.contribution.contribution_id}:v{self.version_number}"


class ContributionTransition(models.Model):
    contribution = models.ForeignKey(
        Contribution,
        on_delete=models.PROTECT,
        related_name="transitions",
    )
    version = models.ForeignKey(
        ContributionVersion,
        on_delete=models.PROTECT,
        related_name="transitions",
        null=True,
        blank=True,
    )
    from_state = models.CharField(max_length=32)
    to_state = models.CharField(max_length=32)
    command = models.CharField(max_length=40, db_index=True)
    actor = models.ForeignKey(
        Identity,
        on_delete=models.PROTECT,
        related_name="contribution_transitions",
    )
    authority_reference = models.CharField(max_length=255)
    occurred_at = models.DateTimeField()
    previous_transition = models.OneToOneField(
        "self",
        on_delete=models.PROTECT,
        related_name="next_transition",
        null=True,
        blank=True,
    )
    lineage_reference = models.CharField(max_length=255)

    class Meta:
        indexes = [
            models.Index(
                fields=("contribution", "occurred_at"),
                name="contrib_transition_time_idx",
            ),
            models.Index(
                fields=("version", "occurred_at"),
                name="version_transition_time_idx",
            ),
        ]

    def clean(self):
        if (
            self.version_id is not None
            and self.version.contribution_id != self.contribution_id
        ):
            raise ValidationError(
                "version must belong to the transition Contribution"
            )
        if (
            self.previous_transition_id is not None
            and self.previous_transition.contribution_id
            != self.contribution_id
        ):
            raise ValidationError(
                "previous_transition must belong to the same Contribution"
            )

    def save(self, *args, **kwargs):
        if self.pk is not None:
            raise ValidationError("ContributionTransition is append-only")
        self.full_clean()
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError("ContributionTransition cannot be deleted")


class ContributionDecision(models.Model):
    contribution = models.ForeignKey(
        Contribution,
        on_delete=models.PROTECT,
        related_name="decisions",
    )
    version = models.ForeignKey(
        ContributionVersion,
        on_delete=models.PROTECT,
        related_name="decisions",
    )
    decision_actor = models.ForeignKey(
        Identity,
        on_delete=models.PROTECT,
        related_name="contribution_decisions",
    )
    decision_type = models.CharField(max_length=32, db_index=True)
    authority_reference = models.CharField(max_length=255)
    rationale_reference = models.CharField(max_length=255, null=True, blank=True)
    decided_at = models.DateTimeField(db_index=True)
    active = models.BooleanField(default=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("version",),
                condition=Q(active=True),
                name="one_active_decision_per_version",
            ),
        ]

    def clean(self):
        if self.version.contribution_id != self.contribution_id:
            raise ValidationError(
                "version must belong to the decision Contribution"
            )
        if self.decision_actor_id == self.contribution.contributor_id:
            raise ValidationError(
                "a contributor cannot decide their own Contribution"
            )

    def save(self, *args, **kwargs):
        if self.pk is not None:
            raise ValidationError("ContributionDecision is immutable")
        self.full_clean()
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError("ContributionDecision cannot be deleted")


class EvidenceReference(models.Model):
    contribution = models.ForeignKey(
        Contribution,
        on_delete=models.PROTECT,
        related_name="evidence_references",
    )
    version = models.ForeignKey(
        ContributionVersion,
        on_delete=models.PROTECT,
        related_name="evidence_references",
        null=True,
        blank=True,
    )
    decision = models.ForeignKey(
        ContributionDecision,
        on_delete=models.PROTECT,
        related_name="evidence_references",
        null=True,
        blank=True,
    )
    reference = models.CharField(max_length=255)
    reference_type = models.CharField(max_length=40, db_index=True)
    metadata = models.JSONField(default=dict, blank=True)
    added_by = models.ForeignKey(
        Identity,
        on_delete=models.PROTECT,
        related_name="added_evidence_references",
    )
    created_at = ClockDateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("contribution", "reference"),
                name="unique_contribution_evidence_reference",
            ),
        ]
        indexes = [
            models.Index(
                fields=("contribution", "created_at"),
                name="contrib_evidence_time_idx",
            ),
        ]

    def clean(self):
        if (
            self.version_id is not None
            and self.version.contribution_id != self.contribution_id
        ):
            raise ValidationError(
                "version must belong to the evidence Contribution"
            )
        if (
            self.decision_id is not None
            and self.decision.contribution_id != self.contribution_id
        ):
            raise ValidationError(
                "decision must belong to the evidence Contribution"
            )


class Event(models.Model):
    class State(models.TextChoices):
        DRAFT = "draft", "Draft"
        PUBLISHED = "published", "Published"
        ACTIVE = "active", "Active"
        COMPLETED = "completed", "Completed"
        ARCHIVED = "archived", "Archived"

    event_id = models.CharField(max_length=120, unique=True)
    title = models.CharField(max_length=270)
    description = models.TextField(blank=True)
    owner = models.ForeignKey(
        Identity,
        on_delete=models.PROTECT,
        related_name="owned_events",
    )
    state = models.CharField(
        max_length=24,
        choices=State.choices,
        default=State.DRAFT,
        db_index=True,
    )
    created_at = models.DateTimeField()
    updated_at = ClockDateTimeField(auto_now=True)
    archived_at = models.DateTimeField(null=True, blank=True, db_index=True)

    def __str__(self):
        return self.event_id


class EventTransition(models.Model):
    event = models.ForeignKey(
        Event,
        on_delete=models.PROTECT,
        related_name="transitions",
    )
    from_state = models.CharField(max_length=24)
    to_state = models.CharField(max_length=24)
    command = models.CharField(max_length=40, db_index=True)
    actor = models.ForeignKey(
        Identity,
        on_delete=models.PROTECT,
        related_name="event_transitions",
    )
    authority_reference = models.CharField(max_length=255)
    rationale_reference = models.CharField(max_length=255, null=True, blank=True)
    occurred_at = models.DateTimeField()
    previous_transition = models.OneToOneField(
        "self",
        on_delete=models.PROTECT,
        related_name="next_transition",
        null=True,
        blank=True,
    )
    lineage_reference = models.CharField(max_length=255, unique=True)

    class Meta:
        indexes = [
            models.Index(
                fields=("event", "occurred_at"),
                name="event_transition_time_idx",
            ),
        ]

    def clean(self):
        if (
            self.previous_transition_id is not None
            and self.previous_transition.event_id != self.event_id
        ):
            raise ValidationError(
                "previous_transition must belong to the same Event"
            )

    def save(self, *args, **kwargs):
        if self.pk is not None:
            raise ValidationError("EventTransition is append-only")
        self.full_clean()
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError("EventTransition cannot be deleted")


class EventParticipationManager(models.Manager):
    def create(self, **kwargs):
        raise ValidationError(
            "EventParticipation writes are retired; use governed Event registration"
        )


class EventParticipation(models.Model):
    event = models.ForeignKey(
        Event,
        on_delete=models.PROTECT,
        related_name="participations",
    )
    participant = models.ForeignKey(
        Identity,
        on_delete=models.PROTECT,
        related_name="event_participations",
    )
    attached_by = models.ForeignKey(
        Identity,
        on_delete=models.PROTECT,
        related_name="attached_event_participations",
    )
    authority_reference = models.CharField(max_length=255)
    attached_at = models.DateTimeField()

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("event", "participant"),
                name="unique_event_participant",
            ),
        ]

    def save(self, *args, **kwargs):
        if self.pk is None:
            raise ValidationError(
                "EventParticipation writes are retired; use governed Event registration"
            )
        raise ValidationError("EventParticipation is immutable")

    def delete(self, *args, **kwargs):
        raise ValidationError("EventParticipation cannot be deleted")

    objects = EventParticipationManager()


class EventEvidenceReference(models.Model):
    event = models.ForeignKey(
        Event,
        on_delete=models.PROTECT,
        related_name="evidence_references",
    )
    transition = models.ForeignKey(
        EventTransition,
        on_delete=models.PROTECT,
        related_name="evidence_references",
    )
    reference = models.CharField(max_length=255)
    reference_type = models.CharField(max_length=40, db_index=True)
    supplied_by = models.ForeignKey(
        Identity,
        on_delete=models.PROTECT,
        related_name="supplied_event_evidence_references",
    )
    authority_reference = models.CharField(max_length=255)
    occurred_at = models.DateTimeField()

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("event", "reference"),
                name="unique_event_evidence_reference",
            ),
        ]
        indexes = [
            models.Index(
                fields=("event", "occurred_at"),
                name="event_evidence_time_idx",
            ),
        ]

    def clean(self):
        if self.transition.event_id != self.event_id:
            raise ValidationError("transition must belong to the evidence Event")

    def save(self, *args, **kwargs):
        if self.pk is not None:
            raise ValidationError("EventEvidenceReference is immutable")
        self.full_clean()
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError("EventEvidenceReference cannot be deleted")


class EventRegistration(models.Model):
    """A person-specific Event registration and bounded eligibility receipt.

    The eligibility receipt records what was evaluated at registration time.
    It does not prove that the complete governing policy can be reconstructed.
    """

    class State(models.TextChoices):
        REGISTERED = "registered", "Registered"
        CANCELLED = "cancelled", "Cancelled"

    class Origin(models.TextChoices):
        SELF = "self", "Self"
        THIRD_PARTY = "third_party", "Third party"

    class EligibilityBasisType(models.TextChoices):
        EVENT_POLICY = "event_policy", "Event policy"
        AUTHORITY_RULE = "authority_rule", "Authority rule"
        EVENT_CONFIGURATION = "event_configuration", "Event configuration"
        OTHER = "other", "Other"

    registration_id = models.CharField(max_length=120, unique=True)
    event = models.ForeignKey(
        Event,
        on_delete=models.PROTECT,
        related_name="registrations",
    )
    participant = models.ForeignKey(
        Identity,
        on_delete=models.PROTECT,
        related_name="event_registrations",
    )
    state = models.CharField(
        max_length=24,
        choices=State.choices,
        default=State.REGISTERED,
        db_index=True,
    )
    origin = models.CharField(max_length=24, choices=Origin.choices)
    predecessor = models.ForeignKey(
        "self",
        on_delete=models.PROTECT,
        related_name="successors",
        null=True,
        blank=True,
    )
    event_state_at_registration = models.CharField(max_length=24)
    eligibility_policy_reference = models.CharField(
        max_length=255,
        null=True,
        blank=True,
    )
    eligibility_basis_type = models.CharField(
        max_length=32,
        choices=EligibilityBasisType.choices,
    )
    eligibility_basis_reference = models.CharField(max_length=255)
    eligibility_evaluated_at = models.DateTimeField()
    registered_at = models.DateTimeField()

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("event", "participant"),
                condition=Q(state="registered"),
                name="one_active_event_registration",
            ),
            models.CheckConstraint(
                condition=Q(predecessor__isnull=True)
                | ~Q(pk=models.F("predecessor_id")),
                name="event_registration_not_self_predecessor",
            ),
            models.UniqueConstraint(
                fields=("predecessor",),
                condition=Q(predecessor__isnull=False),
                name="one_event_registration_successor",
            ),
        ]
        indexes = [
            models.Index(
                fields=("event", "participant", "state"),
                name="event_reg_lookup_idx",
            ),
        ]

    def save(self, *args, **kwargs):
        if self.pk is not None:
            raise ValidationError("EventRegistration is immutable")
        self.full_clean(validate_constraints=False)
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError("EventRegistration cannot be deleted")


class EventRegistrationTransition(models.Model):
    class ActionType(models.TextChoices):
        REGISTER_SELF = "register_self", "Register self"
        REGISTER_THIRD_PARTY = "register_third_party", "Register third party"
        CANCEL = "cancel", "Cancel"
        RE_REGISTER = "re_register", "Re-register"

    class CancellationBasis(models.TextChoices):
        PARTICIPANT_REQUEST = "participant_request", "Participant request"
        ACTOR_DECISION = "actor_decision", "Actor decision"
        EVENT_CHANGE = "event_change", "Event change"
        ADMINISTRATIVE = "administrative", "Administrative"
        OTHER = "other", "Other"

    class BasisSource(models.TextChoices):
        PARTICIPANT_SUPPLIED = "participant_supplied", "Participant supplied"
        ACTOR_RECORDED = "actor_recorded", "Actor recorded"

    registration = models.ForeignKey(
        EventRegistration,
        on_delete=models.PROTECT,
        related_name="transitions",
    )
    from_state = models.CharField(max_length=24)
    to_state = models.CharField(max_length=24)
    action_type = models.CharField(
        max_length=32,
        choices=ActionType.choices,
        db_index=True,
    )
    actor = models.ForeignKey(
        Identity,
        on_delete=models.PROTECT,
        related_name="event_registration_transitions",
    )
    authority_reference = models.CharField(max_length=255)
    authority_event = models.ForeignKey(
        Event,
        on_delete=models.PROTECT,
        related_name="registration_authority_transitions",
    )
    authority_participant = models.ForeignKey(
        Identity,
        on_delete=models.PROTECT,
        related_name="registration_authority_subject_transitions",
    )
    authority_predecessor = models.ForeignKey(
        EventRegistration,
        on_delete=models.PROTECT,
        related_name="successor_authority_transitions",
        null=True,
        blank=True,
    )
    authority_evaluated_at = models.DateTimeField()
    idempotency_key = models.CharField(max_length=120, null=True, blank=True)
    cancellation_basis = models.CharField(
        max_length=32,
        choices=CancellationBasis.choices,
        blank=True,
    )
    basis_source = models.CharField(
        max_length=32,
        choices=BasisSource.choices,
        blank=True,
    )
    occurred_at = models.DateTimeField()
    lineage_reference = models.CharField(max_length=255, unique=True)
    previous_transition = models.OneToOneField(
        "self",
        on_delete=models.PROTECT,
        related_name="next_transition",
        null=True,
        blank=True,
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("actor", "action_type", "idempotency_key"),
                condition=Q(idempotency_key__isnull=False),
                name="unique_event_reg_idempotency",
            ),
        ]
        indexes = [
            models.Index(
                fields=("registration", "occurred_at"),
                name="event_reg_transition_idx",
            ),
        ]

    def clean(self):
        if self.registration_id is not None:
            if self.authority_event_id != self.registration.event_id:
                raise ValidationError("authority Event must match registration")
            if self.authority_participant_id != self.registration.participant_id:
                raise ValidationError(
                    "authority participant must match registration participant"
                )
            if (
                self.authority_predecessor_id
                != self.registration.predecessor_id
            ):
                raise ValidationError(
                    "authority predecessor must match registration predecessor"
                )
        if (
            self.previous_transition_id is not None
            and self.previous_transition.registration_id != self.registration_id
        ):
            raise ValidationError(
                "previous_transition must belong to the same registration"
            )

    def save(self, *args, **kwargs):
        if self.pk is not None:
            raise ValidationError("EventRegistrationTransition is append-only")
        self.full_clean(validate_constraints=False)
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError("EventRegistrationTransition cannot be deleted")


class EventRegistrationEvidenceReference(models.Model):
    transition = models.ForeignKey(
        EventRegistrationTransition,
        on_delete=models.PROTECT,
        related_name="evidence_references",
    )
    reference = models.CharField(max_length=255)
    reference_type = models.CharField(max_length=40, db_index=True)
    supplied_by = models.ForeignKey(
        Identity,
        on_delete=models.PROTECT,
        related_name="supplied_event_registration_evidence",
    )
    occurred_at = models.DateTimeField()

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("transition", "reference"),
                name="unique_event_registration_evidence",
            ),
        ]

    def save(self, *args, **kwargs):
        if self.pk is not None:
            raise ValidationError(
                "EventRegistrationEvidenceReference is immutable"
            )
        self.full_clean(validate_constraints=False)
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError(
            "EventRegistrationEvidenceReference cannot be deleted"
        )


class EventAttendance(models.Model):
    class Status(models.TextChoices):
        PRESENT = "present", "Present"
        VOIDED = "voided", "Voided"

    class Origin(models.TextChoices):
        REGISTERED = "registered", "Registered"
        GOVERNED_WALK_IN = "governed_walk_in", "Governed walk-in"

    attendance_id = models.CharField(max_length=120, unique=True)
    event = models.ForeignKey(
        Event,
        on_delete=models.PROTECT,
        related_name="attendance_records",
    )
    subject = models.ForeignKey(
        Identity,
        on_delete=models.PROTECT,
        related_name="event_attendance_records",
    )
    status = models.CharField(
        max_length=16,
        choices=Status.choices,
        default=Status.PRESENT,
        db_index=True,
    )
    observed_at = models.DateTimeField()
    supporting_registration = models.ForeignKey(
        EventRegistration,
        on_delete=models.PROTECT,
        related_name="supported_attendance_records",
        null=True,
        blank=True,
    )
    origin = models.CharField(max_length=24, choices=Origin.choices)
    created_at = ClockDateTimeField(auto_now_add=True)
    updated_at = ClockDateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("event", "subject"),
                name="unique_event_subject_attendance",
            ),
        ]
        indexes = [
            models.Index(
                fields=("event", "subject", "status"),
                name="event_attendance_lookup_idx",
            ),
        ]

    def clean(self):
        registration = self.supporting_registration
        if self.origin == self.Origin.REGISTERED:
            if registration is None:
                raise ValidationError(
                    "registered attendance requires a supporting registration"
                )
            if registration.event_id != self.event_id:
                raise ValidationError(
                    "supporting registration must belong to the same Event"
                )
            if registration.participant_id != self.subject_id:
                raise ValidationError(
                    "supporting registration must belong to the subject"
                )
        elif registration is not None:
            raise ValidationError(
                "governed walk-in attendance cannot have a registration"
            )

    def save(self, *args, **kwargs):
        if self.pk is not None:
            raise ValidationError("EventAttendance is immutable outside its service")
        self.full_clean(validate_constraints=False)
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError("EventAttendance cannot be deleted")


class EventAttendanceTransition(models.Model):
    class Action(models.TextChoices):
        RECORD = "record", "Record"
        CORRECT = "correct", "Correct"
        VOID = "void", "Void"
        REINSTATE = "reinstate", "Reinstate"

    attendance = models.ForeignKey(
        EventAttendance,
        on_delete=models.PROTECT,
        related_name="transitions",
    )
    previous_transition = models.OneToOneField(
        "self",
        on_delete=models.PROTECT,
        related_name="next_transition",
        null=True,
        blank=True,
    )
    sequence = models.PositiveIntegerField()
    action = models.CharField(max_length=16, choices=Action.choices, db_index=True)
    from_status = models.CharField(max_length=16)
    to_status = models.CharField(max_length=16)
    actor = models.ForeignKey(
        Identity,
        on_delete=models.PROTECT,
        related_name="event_attendance_transitions",
    )
    authority_reference = models.CharField(max_length=255)
    authority_evaluated_at = models.DateTimeField()
    origin = models.CharField(max_length=24, choices=EventAttendance.Origin.choices)
    previous_observed_at = models.DateTimeField(null=True, blank=True)
    resulting_observed_at = models.DateTimeField()
    previous_supporting_registration = models.ForeignKey(
        EventRegistration,
        on_delete=models.PROTECT,
        related_name="attendance_transitions_from_registration",
        null=True,
        blank=True,
    )
    resulting_supporting_registration = models.ForeignKey(
        EventRegistration,
        on_delete=models.PROTECT,
        related_name="attendance_transitions_to_registration",
        null=True,
        blank=True,
    )
    basis = models.CharField(max_length=255, blank=True)
    rationale = models.CharField(max_length=255, blank=True)
    idempotency_key = models.CharField(max_length=120)
    payload_fingerprint = models.CharField(max_length=64)
    recorded_at = models.DateTimeField()
    created_at = ClockDateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=Q(sequence__gte=1),
                name="attendance_sequence_positive",
            ),
            models.CheckConstraint(
                condition=Q(previous_transition__isnull=True)
                | ~Q(pk=models.F("previous_transition_id")),
                name="attendance_transition_not_self_previous",
            ),
            models.UniqueConstraint(
                fields=("attendance",),
                condition=Q(previous_transition__isnull=True),
                name="one_initial_attendance_transition",
            ),
            models.UniqueConstraint(
                fields=("attendance", "sequence"),
                name="unique_attendance_sequence",
            ),
            models.UniqueConstraint(
                fields=("previous_transition",),
                condition=Q(previous_transition__isnull=False),
                name="one_attendance_transition_successor",
            ),
            models.UniqueConstraint(
                fields=("actor", "action", "idempotency_key"),
                name="unique_attendance_idempotency",
            ),
        ]
        indexes = [
            models.Index(
                fields=("attendance", "recorded_at"),
                name="attendance_transition_time_idx",
            ),
        ]

    def clean(self):
        previous = self.previous_transition
        if previous is None:
            if self.sequence != 1 or self.action != self.Action.RECORD:
                raise ValidationError(
                    "initial attendance transition must be record sequence 1"
                )
        else:
            if previous.attendance_id != self.attendance_id:
                raise ValidationError(
                    "previous transition must belong to the same attendance"
                )
            if self.sequence != previous.sequence + 1:
                raise ValidationError("attendance transition must be sequential")

    def save(self, *args, **kwargs):
        if self.pk is not None:
            raise ValidationError("EventAttendanceTransition is append-only")
        self.full_clean(validate_constraints=False)
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError("EventAttendanceTransition cannot be deleted")


class EventAttendanceEvidenceReference(models.Model):
    class Classification(models.TextChoices):
        ACTOR_ATTESTATION = "actor_attestation", "Actor attestation"

    transition = models.ForeignKey(
        EventAttendanceTransition,
        on_delete=models.PROTECT,
        related_name="evidence_references",
    )
    evidence_type = models.CharField(max_length=40)
    classification = models.CharField(
        max_length=32,
        choices=Classification.choices,
        db_index=True,
    )
    reference = models.CharField(max_length=255)
    provenance = models.CharField(max_length=255)
    supplied_by = models.ForeignKey(
        Identity,
        on_delete=models.PROTECT,
        related_name="supplied_event_attendance_evidence",
    )
    supplied_at = models.DateTimeField()

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("transition", "reference"),
                name="unique_attendance_evidence_reference",
            ),
        ]

    def save(self, *args, **kwargs):
        if self.pk is not None:
            raise ValidationError(
                "EventAttendanceEvidenceReference is immutable"
            )
        self.full_clean(validate_constraints=False)
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError(
            "EventAttendanceEvidenceReference cannot be deleted"
        )


class EventAttendanceEligibilityReceipt(models.Model):
    class BasisType(models.TextChoices):
        GOVERNED_WALK_IN = "governed_walk_in", "Governed walk-in"

    attendance = models.OneToOneField(
        EventAttendance,
        on_delete=models.PROTECT,
        related_name="walk_in_eligibility_receipt",
    )
    record_transition = models.OneToOneField(
        EventAttendanceTransition,
        on_delete=models.PROTECT,
        related_name="walk_in_eligibility_receipt",
    )
    basis_type = models.CharField(max_length=32, choices=BasisType.choices)
    basis_reference = models.CharField(max_length=255)
    event = models.ForeignKey(
        Event,
        on_delete=models.PROTECT,
        related_name="attendance_eligibility_receipts",
    )
    subject = models.ForeignKey(
        Identity,
        on_delete=models.PROTECT,
        related_name="event_attendance_eligibility_receipts",
    )
    actor = models.ForeignKey(
        Identity,
        on_delete=models.PROTECT,
        related_name="issued_event_attendance_eligibility_receipts",
    )
    authority_reference = models.CharField(max_length=255)
    event_state_snapshot = models.CharField(max_length=24)
    evaluated_at = models.DateTimeField()
    created_at = ClockDateTimeField(auto_now_add=True)

    def clean(self):
        if self.record_transition.attendance_id != self.attendance_id:
            raise ValidationError(
                "eligibility transition must belong to the attendance"
            )
        if self.record_transition.action != EventAttendanceTransition.Action.RECORD:
            raise ValidationError("eligibility receipt must belong to record")
        if self.attendance.event_id != self.event_id:
            raise ValidationError("eligibility Event must match attendance")
        if self.attendance.subject_id != self.subject_id:
            raise ValidationError("eligibility subject must match attendance")

    def save(self, *args, **kwargs):
        if self.pk is not None:
            raise ValidationError(
                "EventAttendanceEligibilityReceipt is immutable"
            )
        self.full_clean(validate_constraints=False)
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError(
            "EventAttendanceEligibilityReceipt cannot be deleted"
        )


class LibraryResource(models.Model):
    class State(models.TextChoices):
        DRAFT = "draft", "Draft"
        PUBLISHED = "published", "Published"
        DEPRECATED = "deprecated", "Deprecated"
        ARCHIVED = "archived", "Archived"

    resource_id = models.CharField(max_length=120, unique=True)
    created_by = models.ForeignKey(
        Identity,
        on_delete=models.PROTECT,
        related_name="created_library_resources",
    )
    state = models.CharField(
        max_length=24,
        choices=State.choices,
        default=State.DRAFT,
        db_index=True,
    )
    current_version = models.ForeignKey(
        "LibraryResourceVersion",
        on_delete=models.PROTECT,
        related_name="current_for_resources",
        null=True,
        blank=True,
    )
    created_at = models.DateTimeField()
    updated_at = ClockDateTimeField(auto_now=True)
    archived_at = models.DateTimeField(null=True, blank=True, db_index=True)

    def clean(self):
        if (
            self.current_version_id is not None
            and self.current_version.resource_id != self.pk
        ):
            raise ValidationError(
                "current_version must belong to this LibraryResource"
            )

    def __str__(self):
        return self.resource_id


class LibraryResourceVersion(models.Model):
    resource = models.ForeignKey(
        LibraryResource,
        on_delete=models.PROTECT,
        related_name="versions",
    )
    version_number = models.PositiveIntegerField()
    content = models.TextField()
    predecessor = models.OneToOneField(
        "self",
        on_delete=models.PROTECT,
        related_name="successor",
        null=True,
        blank=True,
    )
    created_by = models.ForeignKey(
        Identity,
        on_delete=models.PROTECT,
        related_name="created_library_resource_versions",
    )
    created_at = models.DateTimeField()

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("resource", "version_number"),
                name="unique_library_resource_version",
            ),
        ]

    def clean(self):
        if self.predecessor_id is None:
            if self.version_number != 1:
                raise ValidationError("an initial Library version must be version 1")
            return
        if self.predecessor.resource_id != self.resource_id:
            raise ValidationError(
                "predecessor must belong to the same LibraryResource"
            )
        if self.version_number != self.predecessor.version_number + 1:
            raise ValidationError("Library version lineage must be sequential")

    def save(self, *args, **kwargs):
        if self.pk is not None:
            raise ValidationError("LibraryResourceVersion is immutable")
        self.full_clean()
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError("LibraryResourceVersion cannot be deleted")

    def __str__(self):
        return f"{self.resource.resource_id}:v{self.version_number}"


class _LibraryDocumentRecord(models.Model):
    class Meta:
        abstract = True

    def save(self, *, force_insert=False, force_update=False, using=None, update_fields=None):
        # A one-to-one primary key is populated even on the first insert.
        if not self._state.adding or force_update or update_fields is not None:
            raise ValidationError("This Library record cannot be changed.")
        self.full_clean()
        return super().save(force_insert=True, using=using)

    def delete(self, *args, **kwargs):
        raise ValidationError("This Library record cannot be deleted.")


class LibraryDocument(_LibraryDocumentRecord):
    document_key = models.UUIDField(default=uuid.uuid4, editable=False, unique=True)
    resource = models.OneToOneField(
        LibraryResource, primary_key=True, on_delete=models.PROTECT, related_name="document",
    )
    organisation = models.ForeignKey(
        "LivingOrganism", on_delete=models.PROTECT, related_name="library_documents",
    )
    owning_circle = models.ForeignKey(
        "Circle", on_delete=models.PROTECT, related_name="library_documents", null=True, blank=True,
    )

    def clean(self):
        if self.owning_circle_id is not None and self.organisation_id is not None:
            if not Circle.objects.filter(pk=self.owning_circle_id, parent_organism_id=self.organisation_id).exists():
                raise ValidationError({"owning_circle": "Choose a Circle in this organisation."})


class LibraryDocumentVersion(_LibraryDocumentRecord):
    version = models.OneToOneField(
        LibraryResourceVersion, primary_key=True, on_delete=models.PROTECT, related_name="document_detail",
    )
    document = models.ForeignKey(
        LibraryDocument, on_delete=models.PROTECT, related_name="details",
    )
    title = models.TextField()
    grammar = models.CharField(max_length=64, default="simple Markdown 1", db_default="simple Markdown 1", editable=False)
    author_credit = models.TextField()
    source = models.TextField()
    source_version = models.ForeignKey(
        LibraryResourceVersion, on_delete=models.PROTECT, related_name="+", null=True, blank=True,
    )
    digest = models.CharField(max_length=64, editable=False, blank=True)
    # The key that locks this version's digest. The database makes it, in
    # public.guard_library_document_detail(), and it never leaves this row as a statement
    # value: no caller sets it. It is destroyed with the text. A version recorded before
    # keys has none and keeps its plain digest.
    digest_key = models.BinaryField(null=True, blank=True, editable=False)

    def compute_digest(self):
        """Return the digest of this stored version, from the key and parts read with it.

        This checks a row that is already recorded. It cannot make the digest of a new
        version, because the database alone makes a new version's key.
        """
        # PostgreSQL text cannot contain NUL. Empty optional keys cannot be integer keys.
        # public.guard_library_document_detail() makes the same bytes when it records a version.
        version = self.version
        home = self.document
        parts = (
            "library-document-v1", str(home.pk), str(home.organisation_id),
            "" if home.owning_circle_id is None else str(home.owning_circle_id),
            str(version.pk), str(version.version_number), str(version.created_by_id),
            self.title, self.author_credit, self.source,
            "" if self.source_version_id is None else str(self.source_version_id),
            self.grammar, version.content,
        )
        key = b"" if self.digest_key is None else bytes(self.digest_key)
        return hashlib.sha256(key + "\0".join(parts).encode("utf-8")).hexdigest()

    def clean(self):
        missing = {
            name: "Enter a value." for name in ("title", "author_credit", "source")
            if not (getattr(self, name) or "").strip()
        }
        if missing:
            raise ValidationError(missing)
        if self.version_id is None or self.document_id is None:
            return
        try:
            version, home = self.version, self.document
        except (LibraryResourceVersion.DoesNotExist, LibraryDocument.DoesNotExist):
            raise ValidationError("Choose a recorded document and version.") from None
        if version.resource_id != home.resource_id:
            raise ValidationError({"version": "Choose a version of this document."})
        if self._state.adding:
            # The database makes the key and the digest. Sending either would put the key,
            # or a digest the database did not make, into a statement.
            if self.digest or self.digest_key is not None:
                raise ValidationError("A new version's key and digest are made by the database.")
        elif self.digest != self.compute_digest():
            raise ValidationError("The document or its details have changed.")


class LibraryDocumentChange(models.Model):
    # What the publisher said had changed, from the second published version on (capture AQC). Ordinary application data,
    # beside the sealed record of the version: it is in no fingerprint, and no database guard stands on it.
    LONGEST = 200
    version = models.OneToOneField(
        LibraryResourceVersion, primary_key=True, on_delete=models.PROTECT, related_name="document_change",
    )
    words = models.CharField(max_length=LONGEST)

    class Meta:
        default_permissions = ()


class LibraryDocumentKeeper(models.Model):
    # Who looks after a document (capture AQN): one row for each choice of its author, and the newest counts. No row means
    # the author alone. The database holds who may choose, and what follows for the next version (migration 0500).
    class Keeper(models.TextChoices):
        ORGANISATION = "ORGANISATION", "The organisation"
        AUTHOR = "AUTHOR", "Its author alone"

    document = models.ForeignKey(LibraryDocument, on_delete=models.PROTECT, related_name="keepers")
    keeper = models.CharField(max_length=12, choices=Keeper.choices)
    chosen_by = models.ForeignKey("Identity", on_delete=models.PROTECT, related_name="+")
    chosen_at = models.DateTimeField()

    class Meta:
        default_permissions = ()
        constraints = [models.CheckConstraint(condition=models.Q(keeper__in=("ORGANISATION", "AUTHOR")), name="library_keeper_known")]


class LibraryDocumentListing(models.Model):
    # The newest listing step counts; the published editions and their claims do not change.
    document = models.ForeignKey(LibraryDocument, on_delete=models.PROTECT, related_name="listing_steps")
    actor = models.ForeignKey("Identity", on_delete=models.PROTECT, related_name="+")
    listed = models.BooleanField()
    reason = models.CharField(max_length=200, blank=True)
    changed_at = models.DateTimeField()

    class Meta:
        default_permissions = ()


class InformationRequest(models.Model):
    # One question to one named person, and their answer. HAND_OVER asks an author to let the organisation look after a
    # document. Another kind of question can bring its own subject beside ``document``. The database holds who may ask (0501).
    class Kind(models.TextChoices):
        HAND_OVER = "HAND_OVER", "Hand a document over"

    class Outcome(models.TextChoices):
        AGREED = "AGREED", "Agreed"
        KEPT = "KEPT", "Kept"
        CLOSED = "CLOSED", "Closed by itself"

    request_uuid = models.UUIDField(unique=True, default=uuid.uuid4, editable=False)
    kind = models.CharField(max_length=16, choices=Kind.choices)
    living_organism = models.ForeignKey("LivingOrganism", on_delete=models.PROTECT, related_name="+")
    document = models.ForeignKey(LibraryDocument, on_delete=models.PROTECT, null=True, related_name="+")
    asked_by = models.ForeignKey("Identity", on_delete=models.PROTECT, related_name="+")
    asked = models.ForeignKey("Identity", on_delete=models.PROTECT, related_name="+")
    note = models.CharField(max_length=300, blank=True, default="")
    asked_at = models.DateTimeField()
    outcome = models.CharField(max_length=8, choices=Outcome.choices, blank=True, default="")
    ended_at = models.DateTimeField(null=True)

    class Meta:
        default_permissions = ()
        constraints = [
            models.UniqueConstraint(fields=["document"], condition=models.Q(outcome=""), name="information_request_one_open"),
            models.CheckConstraint(condition=models.Q(kind="HAND_OVER", document__isnull=False), name="information_request_known"),
            models.CheckConstraint(condition=models.Q(outcome="", ended_at__isnull=True)
                                   | models.Q(outcome__in=("AGREED", "KEPT", "CLOSED"), ended_at__isnull=False), name="information_request_ended"),
        ]


class TopicSubject(models.Model):
    # What a Topic is about: the kind of thing, its key as its own page's address writes it, and the version that the person
    # was reading, where the thing has versions. Another kind of thing needs no other table. An office and an event keep the
    # links they have. Ordinary application data, beside the Topic's sealed acts: no database guard stands on it.
    thread_uuid = models.UUIDField(primary_key=True)
    kind = models.CharField(max_length=24)
    key = models.CharField(max_length=80)
    version = models.PositiveIntegerField(null=True)

    class Meta:
        default_permissions = ()
        indexes = [models.Index(fields=["kind", "key"], name="topic_subject_thing")]


class LibraryDocumentViewCount(models.Model):
    document = models.OneToOneField(
        LibraryDocument, primary_key=True, on_delete=models.PROTECT, related_name="view_count",
    )
    views = models.PositiveBigIntegerField(default=0, db_default=0)


class LibraryResourceTransition(models.Model):
    resource = models.ForeignKey(
        LibraryResource,
        on_delete=models.PROTECT,
        related_name="transitions",
    )
    version = models.ForeignKey(
        LibraryResourceVersion,
        on_delete=models.PROTECT,
        related_name="transitions",
    )
    from_state = models.CharField(max_length=24)
    to_state = models.CharField(max_length=24)
    command = models.CharField(max_length=48, db_index=True)
    actor = models.ForeignKey(
        Identity,
        on_delete=models.PROTECT,
        related_name="library_resource_transitions",
    )
    authority_reference = models.CharField(max_length=255)
    rationale_reference = models.CharField(max_length=255, null=True, blank=True)
    occurred_at = models.DateTimeField()
    previous_transition = models.OneToOneField(
        "self",
        on_delete=models.PROTECT,
        related_name="next_transition",
        null=True,
        blank=True,
    )
    lineage_reference = models.CharField(max_length=255, unique=True)

    class Meta:
        indexes = [
            models.Index(
                fields=("resource", "occurred_at"),
                name="library_transition_time_idx",
            ),
        ]

    def clean(self):
        if self.version.resource_id != self.resource_id:
            raise ValidationError(
                "version must belong to the transition LibraryResource"
            )
        if (
            self.previous_transition_id is not None
            and self.previous_transition.resource_id != self.resource_id
        ):
            raise ValidationError(
                "previous_transition must belong to the same LibraryResource"
            )

    def save(self, *args, **kwargs):
        if self.pk is not None:
            raise ValidationError("LibraryResourceTransition is append-only")
        self.full_clean()
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError("LibraryResourceTransition cannot be deleted")


class LibraryResourceEvidenceReference(models.Model):
    resource = models.ForeignKey(
        LibraryResource,
        on_delete=models.PROTECT,
        related_name="evidence_references",
    )
    version = models.ForeignKey(
        LibraryResourceVersion,
        on_delete=models.PROTECT,
        related_name="evidence_references",
    )
    transition = models.ForeignKey(
        LibraryResourceTransition,
        on_delete=models.PROTECT,
        related_name="evidence_references",
    )
    reference = models.CharField(max_length=255)
    reference_type = models.CharField(max_length=40, db_index=True)
    supplied_by = models.ForeignKey(
        Identity,
        on_delete=models.PROTECT,
        related_name="supplied_library_evidence_references",
    )
    authority_reference = models.CharField(max_length=255)
    occurred_at = models.DateTimeField()

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("resource", "reference"),
                name="unique_library_evidence_reference",
            ),
        ]
        indexes = [
            models.Index(
                fields=("resource", "occurred_at"),
                name="library_evidence_time_idx",
            ),
        ]

    def clean(self):
        if self.version.resource_id != self.resource_id:
            raise ValidationError(
                "version must belong to the evidence LibraryResource"
            )
        if self.transition.resource_id != self.resource_id:
            raise ValidationError(
                "transition must belong to the evidence LibraryResource"
            )
        if self.transition.version_id != self.version_id:
            raise ValidationError(
                "transition and evidence must reference the same Library version"
            )

    def save(self, *args, **kwargs):
        if self.pk is not None:
            raise ValidationError(
                "LibraryResourceEvidenceReference is immutable"
            )
        self.full_clean()
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError(
            "LibraryResourceEvidenceReference cannot be deleted"
        )


class EventResourceRelationship(models.Model):
    """Stable EVENT lineage whose head is guarded, not schema-guaranteed."""

    relationship_id = models.CharField(max_length=120, unique=True)
    event = models.ForeignKey(
        Event,
        on_delete=models.PROTECT,
        related_name="resource_relationships",
    )
    library_resource = models.ForeignKey(
        LibraryResource,
        on_delete=models.PROTECT,
        related_name="event_relationships",
    )
    head_assertion = models.OneToOneField(
        "EventResourceAssertion",
        on_delete=models.PROTECT,
        related_name="headed_relationship",
        null=True,
        blank=True,
    )
    created_at = models.DateTimeField()

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("event", "library_resource"),
                name="unique_event_resource_lineage",
            ),
        ]
        indexes = [
            models.Index(
                fields=("event", "created_at"),
                name="event_resource_lineage_idx",
            ),
        ]

    def clean(self):
        if (
            self.head_assertion_id is not None
            and self.head_assertion.relationship_id != self.pk
        ):
            raise ValidationError("head_assertion must belong to this relationship")

    def save(self, *args, **kwargs):
        if self.pk is not None and not self._state.adding:
            original = type(self).objects.get(pk=self.pk)
            immutable = ("relationship_id", "event_id", "library_resource_id", "created_at")
            if any(getattr(original, field) != getattr(self, field) for field in immutable):
                raise ValidationError("EventResourceRelationship lineage is immutable")
        self.full_clean(validate_constraints=False)
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError("EventResourceRelationship cannot be deleted")


class EventResourceAssertion(models.Model):
    class Purpose(models.TextChoices):
        PREPARATION = "PREPARATION", "Preparation"
        DURING_EVENT = "DURING_EVENT", "During the Event"
        FOLLOW_UP = "FOLLOW_UP", "Follow-up"
        REFERENCE = "REFERENCE", "Reference"

    class State(models.TextChoices):
        CURRENT = "CURRENT", "Current"
        RETIRED = "RETIRED", "Retired"
        SUPERSEDED = "SUPERSEDED", "Superseded"
        VOIDED = "VOIDED", "Voided"

    relationship = models.ForeignKey(
        EventResourceRelationship,
        on_delete=models.PROTECT,
        related_name="assertions",
    )
    revision = models.PositiveIntegerField()
    predecessor = models.OneToOneField(
        "self",
        on_delete=models.PROTECT,
        related_name="successor",
        null=True,
        blank=True,
    )
    library_resource_version = models.ForeignKey(
        LibraryResourceVersion,
        on_delete=models.PROTECT,
        related_name="event_resource_assertions",
    )
    purpose = models.CharField(max_length=24, choices=Purpose.choices)
    state = models.CharField(max_length=16, choices=State.choices)
    created_by = models.ForeignKey(
        Identity,
        on_delete=models.PROTECT,
        related_name="created_event_resource_assertions",
    )
    actor_access_epoch = models.PositiveBigIntegerField()
    created_at = models.DateTimeField()

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("relationship", "revision"),
                name="unique_event_resource_revision",
            ),
            models.UniqueConstraint(
                fields=("relationship",),
                condition=models.Q(predecessor__isnull=True),
                name="one_initial_event_resource_assertion",
            ),
            models.CheckConstraint(
                condition=models.Q(revision__gte=1),
                name="event_resource_revision_positive",
            ),
        ]
        indexes = [
            models.Index(
                fields=("relationship", "revision"),
                name="event_resource_assertion_idx",
            ),
        ]

    def clean(self):
        if self.predecessor_id is None:
            if self.revision != 1 or self.state != self.State.CURRENT:
                raise ValidationError("initial assertion must be revision 1 and CURRENT")
        else:
            if self.predecessor_id == self.pk:
                raise ValidationError("assertion cannot be its own predecessor")
            if self.predecessor.relationship_id != self.relationship_id:
                raise ValidationError("predecessor must belong to the same relationship")
            if self.revision != self.predecessor.revision + 1:
                raise ValidationError("assertion revisions must be sequential")
        if self.relationship_id and (
            self.library_resource_version.resource_id
            != self.relationship.library_resource_id
        ):
            raise ValidationError("exact version must belong to the relationship resource")

    def save(self, *args, **kwargs):
        if self.pk is not None:
            raise ValidationError("EventResourceAssertion is immutable")
        self.full_clean(validate_constraints=False)
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError("EventResourceAssertion cannot be deleted")


class EventResourceRelationshipTransition(models.Model):
    class Action(models.TextChoices):
        CREATE = "CREATE", "Create"
        SUPERSEDE_VERSION = "SUPERSEDE_VERSION", "Supersede version"
        AMEND_PURPOSE = "AMEND_PURPOSE", "Amend purpose"
        RETIRE = "RETIRE", "Retire"
        VOID = "VOID", "Void"

    relationship = models.ForeignKey(
        EventResourceRelationship,
        on_delete=models.PROTECT,
        related_name="transitions",
    )
    previous_transition = models.OneToOneField(
        "self",
        on_delete=models.PROTECT,
        related_name="next_transition",
        null=True,
        blank=True,
    )
    sequence = models.PositiveIntegerField()
    action = models.CharField(max_length=24, choices=Action.choices, db_index=True)
    from_assertion = models.OneToOneField(
        EventResourceAssertion,
        on_delete=models.PROTECT,
        related_name="outgoing_transition",
        null=True,
        blank=True,
    )
    resulting_assertion = models.OneToOneField(
        EventResourceAssertion,
        on_delete=models.PROTECT,
        related_name="resulting_transition",
    )
    prior_disposition = models.CharField(
        max_length=16,
        choices=EventResourceAssertion.State.choices,
        null=True,
        blank=True,
    )
    actor = models.ForeignKey(
        Identity,
        on_delete=models.PROTECT,
        related_name="event_resource_relationship_transitions",
    )
    actor_access_epoch = models.PositiveBigIntegerField()
    authority_scope = models.CharField(max_length=64)
    event_authority_reference = models.CharField(max_length=255, db_index=True)
    event_authority_evaluated_at = models.DateTimeField()
    request_reference = models.CharField(max_length=128, db_index=True)
    consumer_reference = models.CharField(max_length=128)
    idempotency_key = models.CharField(max_length=120)
    payload_fingerprint = models.CharField(max_length=64)
    transaction_reference = models.UUIDField(unique=True)
    occurred_at = models.DateTimeField()

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("relationship", "sequence"),
                name="unique_event_resource_sequence",
            ),
            models.UniqueConstraint(
                fields=("relationship",),
                condition=models.Q(previous_transition__isnull=True),
                name="one_initial_event_resource_transition",
            ),
            models.UniqueConstraint(
                fields=("actor", "action", "idempotency_key"),
                name="unique_event_resource_idempotency",
            ),
            models.CheckConstraint(
                condition=models.Q(sequence__gte=1),
                name="event_resource_sequence_positive",
            ),
        ]
        indexes = [
            models.Index(
                fields=("relationship", "occurred_at"),
                name="event_resource_transition_idx",
            ),
        ]

    def clean(self):
        if self.previous_transition_id is None:
            if self.sequence != 1 or self.action != self.Action.CREATE:
                raise ValidationError("initial transition must be sequence 1 CREATE")
            if self.from_assertion_id is not None or self.prior_disposition is not None:
                raise ValidationError("CREATE cannot have a prior assertion or disposition")
        else:
            if self.previous_transition_id == self.pk:
                raise ValidationError("transition cannot be its own predecessor")
            if self.previous_transition.relationship_id != self.relationship_id:
                raise ValidationError("previous transition must share the relationship")
            if self.sequence != self.previous_transition.sequence + 1:
                raise ValidationError("transition sequences must be sequential")
            if self.from_assertion_id is None:
                raise ValidationError("non-CREATE transition requires from_assertion")
        for assertion in (self.from_assertion, self.resulting_assertion):
            if assertion is not None and assertion.relationship_id != self.relationship_id:
                raise ValidationError("transition assertions must share the relationship")
        if not re.fullmatch(r"[0-9a-f]{64}", self.payload_fingerprint or ""):
            raise ValidationError("payload_fingerprint must be lowercase SHA-256")

    def save(self, *args, **kwargs):
        if self.pk is not None:
            raise ValidationError("EventResourceRelationshipTransition is append-only")
        self.full_clean(validate_constraints=False)
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError("EventResourceRelationshipTransition cannot be deleted")


class EventResourceRelationshipEvidence(models.Model):
    class Kind(models.TextChoices):
        EVENT_AUTHORITY = "EVENT_AUTHORITY", "Event authority"
        LIBRARY_AUTHORITY = "LIBRARY_AUTHORITY", "Library authority"
        LIBRARY_LINKABILITY = "LIBRARY_LINKABILITY", "Library linkability"
        LIBRARY_DISCLOSURE_ELIGIBILITY = (
            "LIBRARY_DISCLOSURE_ELIGIBILITY",
            "Library disclosure eligibility",
        )
        RELATIONSHIP_DISCLOSURE_ELIGIBILITY = (
            "RELATIONSHIP_DISCLOSURE_ELIGIBILITY",
            "Relationship disclosure eligibility",
        )
        CORRECTION = "CORRECTION", "Correction"

    transition = models.ForeignKey(
        EventResourceRelationshipTransition,
        on_delete=models.PROTECT,
        related_name="evidence",
    )
    kind = models.CharField(max_length=48, choices=Kind.choices)
    schema_id = models.CharField(max_length=120)
    schema_version = models.PositiveIntegerField()
    canonicalization = models.CharField(max_length=120)
    result = models.CharField(max_length=48)
    determination_reference = models.CharField(max_length=255, db_index=True)
    policy_reference = models.CharField(max_length=255, db_index=True)
    authority_binding_reference = models.CharField(max_length=255, null=True, blank=True)
    provider_snapshot_reference = models.CharField(max_length=255, null=True, blank=True)
    canonical_payload = models.BinaryField()
    payload_sha256 = models.CharField(max_length=64, db_index=True)
    actor_identity_id = models.UUIDField(null=True, blank=True)
    actor_access_epoch = models.PositiveBigIntegerField(null=True, blank=True)
    viewer_identity_id = models.UUIDField(null=True, blank=True)
    viewer_access_epoch = models.PositiveBigIntegerField(null=True, blank=True)
    request_reference = models.CharField(max_length=128, null=True, blank=True)
    consumer_reference = models.CharField(max_length=128, null=True, blank=True)
    evaluated_at = models.DateTimeField()
    recorded_at = ClockDateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("transition", "kind"),
                name="unique_event_resource_evidence_kind",
            ),
        ]
        indexes = [
            models.Index(
                fields=("transition", "kind", "evaluated_at"),
                name="event_resource_evidence_idx",
            ),
        ]

    def clean(self):
        payload = bytes(self.canonical_payload)
        if hashlib.sha256(payload).hexdigest() != self.payload_sha256:
            raise ValidationError("payload_sha256 must identify canonical_payload bytes")

    def save(self, *args, **kwargs):
        if self.pk is not None:
            raise ValidationError("EventResourceRelationshipEvidence is immutable")
        self.full_clean(validate_constraints=False)
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError("EventResourceRelationshipEvidence cannot be deleted")


class Service(models.Model):
    class State(models.TextChoices):
        DRAFT = "draft", "Draft"
        PUBLISHED = "published", "Published"
        RETIRED = "retired", "Retired"

    service_id = models.CharField(max_length=120, unique=True)
    state = models.CharField(
        max_length=24,
        choices=State.choices,
        default=State.DRAFT,
        db_index=True,
    )
    current_version = models.ForeignKey(
        "ServiceVersion",
        on_delete=models.PROTECT,
        related_name="current_for_services",
        null=True,
        blank=True,
    )
    created_by = models.ForeignKey(
        Identity,
        on_delete=models.PROTECT,
        related_name="created_services",
    )
    created_at = models.DateTimeField()
    updated_at = ClockDateTimeField(auto_now=True)
    retired_at = models.DateTimeField(null=True, blank=True, db_index=True)

    def clean(self):
        if (
            self.current_version_id is not None
            and self.current_version.service_id != self.pk
        ):
            raise ValidationError("current_version must belong to this Service")

    def __str__(self):
        return self.service_id


class ServiceVersion(models.Model):
    class EnactmentMode(models.TextChoices):
        EVENT = "event", "Event"

    service = models.ForeignKey(
        Service,
        on_delete=models.PROTECT,
        related_name="versions",
    )
    version_number = models.PositiveIntegerField()
    capability_purpose = models.CharField(max_length=270)
    domain_intent = models.TextField()
    description = models.TextField(blank=True)
    constraints = models.TextField(blank=True)
    permitted_enactment_mode = models.CharField(
        max_length=24,
        choices=EnactmentMode.choices,
        default=EnactmentMode.EVENT,
    )
    predecessor = models.OneToOneField(
        "self",
        on_delete=models.PROTECT,
        related_name="successor",
        null=True,
        blank=True,
    )
    created_by = models.ForeignKey(
        Identity,
        on_delete=models.PROTECT,
        related_name="created_service_versions",
    )
    created_at = models.DateTimeField()

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("service", "version_number"),
                name="unique_service_version",
            ),
        ]

    def clean(self):
        if self.predecessor_id is None:
            if self.version_number != 1:
                raise ValidationError("an initial Service version must be version 1")
            return
        if self.predecessor.service_id != self.service_id:
            raise ValidationError("predecessor must belong to the same Service")
        if self.version_number != self.predecessor.version_number + 1:
            raise ValidationError("Service version lineage must be sequential")

    def save(self, *args, **kwargs):
        if self.pk is not None:
            raise ValidationError("ServiceVersion is immutable")
        self.full_clean()
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError("ServiceVersion cannot be deleted")

    def __str__(self):
        return f"{self.service.service_id}:v{self.version_number}"


class ServiceTransition(models.Model):
    service = models.ForeignKey(
        Service,
        on_delete=models.PROTECT,
        related_name="transitions",
    )
    version = models.ForeignKey(
        ServiceVersion,
        on_delete=models.PROTECT,
        related_name="transitions",
    )
    from_state = models.CharField(max_length=24)
    to_state = models.CharField(max_length=24)
    command = models.CharField(max_length=48, db_index=True)
    actor = models.ForeignKey(
        Identity,
        on_delete=models.PROTECT,
        related_name="service_transitions",
    )
    authority_reference = models.CharField(max_length=255)
    occurred_at = models.DateTimeField()
    previous_transition = models.OneToOneField(
        "self",
        on_delete=models.PROTECT,
        related_name="next_transition",
        null=True,
        blank=True,
    )
    lineage_reference = models.CharField(max_length=255, unique=True)

    class Meta:
        indexes = [
            models.Index(
                fields=("service", "occurred_at"),
                name="service_transition_time_idx",
            ),
        ]

    def clean(self):
        if self.version.service_id != self.service_id:
            raise ValidationError("version must belong to the transition Service")
        if (
            self.previous_transition_id is not None
            and self.previous_transition.service_id != self.service_id
        ):
            raise ValidationError(
                "previous_transition must belong to the same Service"
            )

    def save(self, *args, **kwargs):
        if self.pk is not None:
            raise ValidationError("ServiceTransition is append-only")
        self.full_clean()
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError("ServiceTransition cannot be deleted")


class ServiceEvidenceReference(models.Model):
    service = models.ForeignKey(
        Service,
        on_delete=models.PROTECT,
        related_name="evidence_references",
    )
    version = models.ForeignKey(
        ServiceVersion,
        on_delete=models.PROTECT,
        related_name="evidence_references",
    )
    transition = models.ForeignKey(
        ServiceTransition,
        on_delete=models.PROTECT,
        related_name="evidence_references",
    )
    reference = models.CharField(max_length=255)
    reference_type = models.CharField(max_length=40, db_index=True)
    supplied_by = models.ForeignKey(
        Identity,
        on_delete=models.PROTECT,
        related_name="supplied_service_evidence_references",
    )
    authority_reference = models.CharField(max_length=255)
    occurred_at = models.DateTimeField()

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("service", "reference"),
                name="unique_service_evidence_reference",
            ),
        ]
        indexes = [
            models.Index(
                fields=("service", "occurred_at"),
                name="service_evidence_time_idx",
            ),
        ]

    def clean(self):
        if self.version.service_id != self.service_id:
            raise ValidationError("version must belong to the evidence Service")
        if self.transition.service_id != self.service_id:
            raise ValidationError("transition must belong to the evidence Service")
        if self.transition.version_id != self.version_id:
            raise ValidationError(
                "transition and evidence must reference the same Service version"
            )

    def save(self, *args, **kwargs):
        if self.pk is not None:
            raise ValidationError("ServiceEvidenceReference is immutable")
        self.full_clean()
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError("ServiceEvidenceReference cannot be deleted")


class LibraryServiceAssociation(models.Model):
    service_version = models.ForeignKey(
        ServiceVersion,
        on_delete=models.PROTECT,
        related_name="library_associations",
    )
    library_resource_version = models.ForeignKey(
        LibraryResourceVersion,
        on_delete=models.PROTECT,
        related_name="service_associations",
    )
    actor = models.ForeignKey(
        Identity,
        on_delete=models.PROTECT,
        related_name="library_service_associations",
    )
    authority_reference = models.CharField(max_length=255)
    evidence_reference = models.CharField(max_length=255)
    occurred_at = models.DateTimeField()
    lineage_reference = models.CharField(max_length=255, unique=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("service_version", "library_resource_version"),
                name="unique_library_service_association",
            ),
        ]

    def save(self, *args, **kwargs):
        if self.pk is not None:
            raise ValidationError("LibraryServiceAssociation is immutable")
        self.full_clean()
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError("LibraryServiceAssociation cannot be deleted")


class ServiceEventAssociation(models.Model):
    service_version = models.ForeignKey(
        ServiceVersion,
        on_delete=models.PROTECT,
        related_name="event_associations",
    )
    event = models.ForeignKey(
        Event,
        on_delete=models.PROTECT,
        related_name="service_associations",
    )
    actor = models.ForeignKey(
        Identity,
        on_delete=models.PROTECT,
        related_name="service_event_associations",
    )
    authority_reference = models.CharField(max_length=255)
    evidence_reference = models.CharField(max_length=255)
    occurred_at = models.DateTimeField()
    lineage_reference = models.CharField(max_length=255, unique=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("service_version", "event"),
                name="unique_service_event_association",
            ),
        ]

    def save(self, *args, **kwargs):
        if self.pk is not None:
            raise ValidationError("ServiceEventAssociation is immutable")
        self.full_clean()
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError("ServiceEventAssociation cannot be deleted")



class FoundingTransactionIdField(models.BigIntegerField):
    """PostgreSQL xid8 with a portable integer representation for state tooling."""

    def db_type(self, connection):
        if connection.vendor == "postgresql":
            return "xid8"
        return super().db_type(connection)


class ServiceDeliveryEvidenceReference(models.Model):
    service_event_association = models.ForeignKey(
        ServiceEventAssociation,
        on_delete=models.PROTECT,
        related_name="delivery_evidence_references",
    )
    completed_event_transition = models.ForeignKey(
        EventTransition,
        on_delete=models.PROTECT,
        related_name="service_delivery_evidence_references",
    )
    reference = models.CharField(max_length=255)
    supplied_by = models.ForeignKey(
        Identity,
        on_delete=models.PROTECT,
        related_name="supplied_service_delivery_evidence_references",
    )
    authority_reference = models.CharField(max_length=255)
    occurred_at = models.DateTimeField()

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("service_event_association", "reference"),
                name="unique_service_delivery_evidence",
            ),
        ]
        indexes = [
            models.Index(
                fields=("service_event_association", "occurred_at"),
                name="service_delivery_time_idx",
            ),
        ]

    def clean(self):
        if (
            self.completed_event_transition.event_id
            != self.service_event_association.event_id
        ):
            raise ValidationError(
                "completed transition must belong to the associated Event"
            )
        if self.completed_event_transition.to_state != Event.State.COMPLETED:
            raise ValidationError("delivery evidence requires a completed Event")

    def save(self, *args, **kwargs):
        if self.pk is not None:
            raise ValidationError("ServiceDeliveryEvidenceReference is immutable")
        self.full_clean()
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError("ServiceDeliveryEvidenceReference cannot be deleted")


class CareResponse(models.Model):
    class TriggerType(models.TextChoices):
        HUMAN_REQUEST = "human_request", "Human request"
        GOVERNED_SYSTEM_EVENT = "governed_system_event", "Governed system event"

    class ContextSource(models.TextChoices):
        HUMAN_DECLARED = "human_declared", "Human declared"
        EXPLICIT_PREFERENCE = "explicit_preference", "Explicit preference"
        AUTHORISED_ORGANISM = "authorised_organism", "Authorised organism"

    class OutputType(models.TextChoices):
        ORIENTATION_GUIDANCE = "orientation_guidance", "Orientation guidance"
        CLARIFICATION_PROMPT = "clarification_prompt", "Clarification prompt"
        NEXT_STEP_SUGGESTION = "next_step_suggestion", "Next step suggestion"
        BOUNDARY_SIGNAL = "boundary_signal", "Boundary signal"
        HUMAN_DEFERENCE = "human_deference", "Human deference"

    response_id = models.CharField(max_length=120, unique=True)
    trigger_type = models.CharField(max_length=32, choices=TriggerType.choices)
    trigger_reference = models.CharField(max_length=255)
    context_source = models.CharField(max_length=32, choices=ContextSource.choices)
    context_reference = models.CharField(max_length=255)
    output_type = models.CharField(
        max_length=32,
        choices=OutputType.choices,
        db_index=True,
    )
    content = models.TextField()
    selection_basis = models.CharField(max_length=255, blank=True)
    governing_rule_reference = models.CharField(max_length=255, blank=True)
    selected_library_version = models.ForeignKey(
        LibraryResourceVersion,
        on_delete=models.PROTECT,
        related_name="care_responses",
        null=True,
        blank=True,
    )
    human_response_reference = models.CharField(max_length=255, blank=True)
    actor = models.ForeignKey(
        Identity,
        on_delete=models.PROTECT,
        related_name="care_responses",
    )
    authority_reference = models.CharField(max_length=255)
    evidence_reference = models.CharField(max_length=255)
    occurred_at = models.DateTimeField()
    lineage_reference = models.CharField(max_length=255, db_index=True)
    predecessor = models.OneToOneField(
        "self",
        on_delete=models.PROTECT,
        related_name="successor",
        null=True,
        blank=True,
    )

    class Meta:
        indexes = [
            models.Index(
                fields=("lineage_reference", "occurred_at"),
                name="care_lineage_time_idx",
            ),
        ]

    def clean(self):
        if self.predecessor_id is not None:
            if self.predecessor_id == self.pk:
                raise ValidationError("a CARE response cannot precede itself")
            if self.predecessor.lineage_reference != self.lineage_reference:
                raise ValidationError(
                    "predecessor must belong to the same CARE lineage"
                )
        has_selection_basis = bool(self.selection_basis)
        has_governing_rule = bool(self.governing_rule_reference)
        if has_selection_basis != has_governing_rule:
            raise ValidationError(
                "selection basis and governing rule must be recorded together"
            )
        if self.selected_library_version_id is None:
            return
        resource = LibraryResource.objects.get(
            pk=self.selected_library_version.resource_id
        )
        if (
            resource.state != LibraryResource.State.PUBLISHED
            or resource.current_version_id != self.selected_library_version_id
        ):
            raise ValidationError(
                "CARE may surface only the current published Library version"
            )
        if not has_selection_basis:
            raise ValidationError(
                "a surfaced Library version requires its basis and governing rule"
            )

    def save(self, *args, **kwargs):
        if self.pk is not None:
            raise ValidationError("CareResponse is immutable")
        self.full_clean()
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError("CareResponse cannot be deleted")


class ServiceActivity(models.Model):
    class InitiatingDomain(models.TextChoices):
        CORE = "core", "Core"
        ORGANISM = "organism", "Organism"
        LIBRARY = "library", "Library"
        EDUCATION = "education", "Education"
        EVENT = "event", "Event"
        SERVICE = "service", "Service"
        DISCUSSION = "discussion", "Discussion"
        ENGAGEMENT = "engagement", "Engagement"
        EXCHANGE = "exchange", "Exchange"

    class State(models.TextChoices):
        UNASSIGNED = "unassigned", "Unassigned"
        ASSIGNED = "assigned", "Assigned"
        IN_PROGRESS = "in_progress", "In progress"
        SUBMITTED = "submitted", "Submitted"
        REVIEWED = "reviewed", "Reviewed"
        COMPLETED = "completed", "Completed"
        DECLINED = "declined", "Declined"
        CANCELLED = "cancelled", "Cancelled"

    activity_id = models.UUIDField(editable=False)
    service_version = models.ForeignKey(
        ServiceVersion,
        on_delete=models.PROTECT,
        related_name="service_activities",
        db_index=False,
    )
    initiating_domain = models.CharField(
        max_length=16,
        choices=InitiatingDomain.choices,
    )
    initiating_domain_reference = models.CharField(max_length=255)
    state = models.CharField(max_length=16, choices=State.choices)
    created_by = models.ForeignKey(
        Identity,
        on_delete=models.PROTECT,
        related_name="created_service_activities",
        db_index=False,
    )
    created_at = models.DateTimeField()
    updated_at = ClockDateTimeField(auto_now=True)
    head_transition = models.ForeignKey(
        "ServiceActivityTransition",
        on_delete=models.PROTECT,
        related_name="headed_activity",
        null=True,
        blank=True,
        db_index=False,
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("activity_id",),
                name="s012_activity_id_uniq",
            ),
            models.UniqueConstraint(
                fields=("head_transition",),
                condition=Q(head_transition__isnull=False),
                name="s012_activity_head_uniq",
            ),
            models.CheckConstraint(
                condition=Q(
                    initiating_domain__in=(
                        "core",
                        "organism",
                        "library",
                        "education",
                        "event",
                        "service",
                        "discussion",
                        "engagement",
                        "exchange",
                    )
                ),
                name="s012_activity_domain_valid_ck",
            ),
            models.CheckConstraint(
                condition=Q(
                    state__in=(
                        "unassigned",
                        "assigned",
                        "in_progress",
                        "submitted",
                        "reviewed",
                        "completed",
                        "declined",
                        "cancelled",
                    )
                ),
                name="s012_activity_state_valid_ck",
            ),
            models.CheckConstraint(
                condition=Q(initiating_domain_reference__regex=r".*\S.*"),
                name="s012_activity_refs_nonempty_ck",
            ),
        ]
        indexes = [
            _S012Index(
                fields=("service_version",),
                name="s012_activity_service_version_idx",
            ),
            models.Index(fields=("state",), name="s012_activity_state_idx"),
            models.Index(
                fields=("created_by",),
                name="s012_activity_created_by_idx",
            ),
        ]

    def clean(self):
        if (
            self.head_transition_id is not None
            and self.head_transition.activity_id != self.pk
        ):
            raise ValidationError("head_transition must belong to this Activity")

    def save(self, *args, **kwargs):
        if self.pk is not None and not self._state.adding:
            original = type(self).objects.get(pk=self.pk)
            immutable = (
                "activity_id",
                "service_version_id",
                "initiating_domain",
                "initiating_domain_reference",
                "created_by_id",
                "created_at",
            )
            if any(
                getattr(original, field) != getattr(self, field)
                for field in immutable
            ):
                raise ValidationError("ServiceActivity parentage is immutable")
        self.full_clean(validate_constraints=False)
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError("ServiceActivity cannot be deleted")


class ServiceActivityTransition(models.Model):
    class Action(models.TextChoices):
        CREATE = "CREATE", "Create"
        ASSIGN = "ASSIGN", "Assign"
        ACCEPT_ASSIGNMENT = "ACCEPT_ASSIGNMENT", "Accept assignment"
        DECLINE_ASSIGNMENT = "DECLINE_ASSIGNMENT", "Decline assignment"
        SUBMIT_WORK = "SUBMIT_WORK", "Submit work"
        REVIEW_WORK = "REVIEW_WORK", "Review work"
        COMPLETE_ACTIVITY = "COMPLETE_ACTIVITY", "Complete activity"
        CANCEL_ACTIVITY = "CANCEL_ACTIVITY", "Cancel activity"

    activity = models.ForeignKey(
        ServiceActivity,
        on_delete=models.PROTECT,
        related_name="transitions",
        db_index=False,
    )
    sequence = models.PositiveIntegerField()
    previous_transition = models.ForeignKey(
        "self",
        on_delete=models.PROTECT,
        related_name="next_transition_rows",
        null=True,
        blank=True,
        db_index=False,
    )
    action = models.CharField(max_length=32, choices=Action.choices)
    from_state = models.CharField(
        max_length=16,
        choices=ServiceActivity.State.choices,
        null=True,
        blank=True,
    )
    to_state = models.CharField(max_length=16, choices=ServiceActivity.State.choices)
    actor = models.ForeignKey(
        Identity,
        on_delete=models.PROTECT,
        related_name="service_activity_transitions",
        db_index=False,
    )
    actor_access_epoch = models.PositiveBigIntegerField()
    authority_reference = models.CharField(max_length=255)
    authority_decision_reference = models.CharField(max_length=71)
    authority_evaluated_at = models.DateTimeField()
    request_reference = models.CharField(max_length=128)
    idempotency_key = models.CharField(max_length=120)
    payload_fingerprint = models.CharField(max_length=64)
    occurred_at = models.DateTimeField()
    lineage_reference = models.CharField(max_length=71)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("activity", "sequence"),
                name="s012_transition_activity_sequence_uniq",
            ),
            models.UniqueConstraint(
                fields=("actor", "action", "idempotency_key"),
                name="s012_activity_actor_action_idem_uniq",
            ),
            models.UniqueConstraint(
                fields=("activity",),
                condition=Q(previous_transition__isnull=True),
                name="s012_transition_initial_uniq",
            ),
            models.UniqueConstraint(
                fields=("previous_transition",),
                condition=Q(previous_transition__isnull=False),
                name="s012_transition_successor_uniq",
            ),
            models.UniqueConstraint(
                fields=("lineage_reference",),
                name="s012_transition_lineage_ref_uniq",
            ),
            models.CheckConstraint(
                condition=Q(sequence__gte=1),
                name="s012_transition_sequence_positive_ck",
            ),
            models.CheckConstraint(
                condition=Q(
                    action__in=(
                        "CREATE",
                        "ASSIGN",
                        "ACCEPT_ASSIGNMENT",
                        "DECLINE_ASSIGNMENT",
                        "SUBMIT_WORK",
                        "REVIEW_WORK",
                        "COMPLETE_ACTIVITY",
                        "CANCEL_ACTIVITY",
                    )
                ),
                name="s012_transition_action_valid_ck",
            ),
            models.CheckConstraint(
                condition=Q(from_state__isnull=True)
                | Q(
                    from_state__in=(
                        "unassigned",
                        "assigned",
                        "in_progress",
                        "submitted",
                        "reviewed",
                        "completed",
                        "declined",
                        "cancelled",
                    )
                ),
                name="s012_transition_from_state_valid_ck",
            ),
            models.CheckConstraint(
                condition=Q(
                    to_state__in=(
                        "unassigned",
                        "assigned",
                        "in_progress",
                        "submitted",
                        "reviewed",
                        "completed",
                        "declined",
                        "cancelled",
                    )
                ),
                name="s012_transition_to_state_valid_ck",
            ),
            models.CheckConstraint(
                condition=(
                    Q(
                        action="CREATE",
                        from_state__isnull=True,
                        to_state=ServiceActivity.State.UNASSIGNED,
                    )
                    | Q(
                        action="ASSIGN",
                        from_state=ServiceActivity.State.UNASSIGNED,
                        to_state=ServiceActivity.State.ASSIGNED,
                    )
                    | Q(
                        action="ACCEPT_ASSIGNMENT",
                        from_state=ServiceActivity.State.ASSIGNED,
                        to_state=ServiceActivity.State.IN_PROGRESS,
                    )
                    | Q(
                        action="DECLINE_ASSIGNMENT",
                        from_state=ServiceActivity.State.ASSIGNED,
                        to_state=ServiceActivity.State.DECLINED,
                    )
                    | Q(
                        action="SUBMIT_WORK",
                        from_state=ServiceActivity.State.IN_PROGRESS,
                        to_state=ServiceActivity.State.SUBMITTED,
                    )
                    | Q(
                        action="REVIEW_WORK",
                        from_state=ServiceActivity.State.SUBMITTED,
                        to_state=ServiceActivity.State.REVIEWED,
                    )
                    | Q(
                        action="COMPLETE_ACTIVITY",
                        from_state=ServiceActivity.State.REVIEWED,
                        to_state=ServiceActivity.State.COMPLETED,
                    )
                    | Q(
                        action="CANCEL_ACTIVITY",
                        from_state__in=(
                            ServiceActivity.State.UNASSIGNED,
                            ServiceActivity.State.ASSIGNED,
                            ServiceActivity.State.IN_PROGRESS,
                            ServiceActivity.State.SUBMITTED,
                            ServiceActivity.State.REVIEWED,
                        ),
                        to_state=ServiceActivity.State.CANCELLED,
                    )
                ),
                name="s012_transition_edge_valid_ck",
            ),
            models.CheckConstraint(
                condition=Q(payload_fingerprint__regex=r"^[0-9a-f]{64}$"),
                name="s012_transition_payload_hex_ck",
            ),
            models.CheckConstraint(
                condition=Q(
                    authority_decision_reference__regex=r"^s012d1:[0-9a-f]{64}$"
                ),
                name="s012_transition_decision_ref_ck",
            ),
            models.CheckConstraint(
                condition=Q(lineage_reference__regex=r"^s012l1:[0-9a-f]{64}$"),
                name="s012_transition_lineage_ref_ck",
            ),
            models.CheckConstraint(
                condition=Q(authority_reference__regex=r".*\S.*")
                & Q(request_reference__regex=r".*\S.*")
                & Q(idempotency_key__regex=r".*\S.*"),
                name="s012_transition_refs_nonempty_ck",
            ),
        ]
        indexes = [
            models.Index(fields=("actor",), name="s012_transition_actor_idx"),
            _S012Index(
                fields=("activity", "action"),
                name="s012_transition_activity_action_idx",
            ),
        ]

    def clean(self):
        if self.previous_transition_id is None:
            if self.sequence != 1 or self.from_state is not None:
                raise ValidationError("initial transition must start the lineage")
        else:
            if self.previous_transition_id == self.pk:
                raise ValidationError("transition cannot precede itself")
            if self.previous_transition.activity_id != self.activity_id:
                raise ValidationError("previous transition must share the Activity")
            if self.sequence != self.previous_transition.sequence + 1:
                raise ValidationError("transition sequences must be consecutive")
        if not re.fullmatch(r"[0-9a-f]{64}", self.payload_fingerprint or ""):
            raise ValidationError("payload_fingerprint must be lowercase SHA-256")
        if not re.fullmatch(
            r"s012d1:[0-9a-f]{64}", self.authority_decision_reference or ""
        ):
            raise ValidationError("authority_decision_reference is malformed")
        if not re.fullmatch(r"s012l1:[0-9a-f]{64}", self.lineage_reference or ""):
            raise ValidationError("lineage_reference is malformed")

    def save(self, *args, **kwargs):
        if self.pk is not None:
            raise ValidationError("ServiceActivityTransition is append-only")
        self.full_clean(validate_constraints=False)
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError("ServiceActivityTransition cannot be deleted")


class ServiceActivityAssignment(models.Model):
    activity = models.ForeignKey(
        ServiceActivity,
        on_delete=models.PROTECT,
        related_name="assignment_rows",
        db_index=False,
    )
    assignee = models.ForeignKey(
        Identity,
        on_delete=models.PROTECT,
        related_name="service_activity_assignments",
        db_index=False,
    )
    assigned_by = models.ForeignKey(
        Identity,
        on_delete=models.PROTECT,
        related_name="service_activity_assignments_made",
        db_index=False,
    )
    assignment_reference = models.CharField(max_length=255)
    assigned_at = models.DateTimeField()
    transition = models.ForeignKey(
        ServiceActivityTransition,
        on_delete=models.PROTECT,
        related_name="assignment_occurrences",
        db_index=False,
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("activity",),
                name="s012_assignment_activity_uniq",
            ),
            models.UniqueConstraint(
                fields=("transition",),
                name="s012_assignment_transition_uniq",
            ),
            models.CheckConstraint(
                condition=Q(assignment_reference__regex=r".*\S.*"),
                name="s012_assignment_refs_nonempty_ck",
            ),
        ]
        indexes = [
            models.Index(fields=("assignee",), name="s012_assignment_assignee_idx"),
            _S012Index(
                fields=("assigned_by",),
                name="s012_assignment_assigned_by_idx",
            ),
        ]

    def clean(self):
        if self.transition_id and self.transition.activity_id != self.activity_id:
            raise ValidationError("assignment transition must share the Activity")
        if self.transition_id and self.assigned_at != self.transition.occurred_at:
            raise ValidationError("assignment occurrence time must match transition")

    def save(self, *args, **kwargs):
        if self.pk is not None:
            raise ValidationError("ServiceActivityAssignment is immutable")
        self.full_clean(validate_constraints=False)
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError("ServiceActivityAssignment cannot be deleted")


class ServiceWorkSubmission(models.Model):
    activity = models.ForeignKey(
        ServiceActivity,
        on_delete=models.PROTECT,
        related_name="work_submission_rows",
        db_index=False,
    )
    submitted_by = models.ForeignKey(
        Identity,
        on_delete=models.PROTECT,
        related_name="service_work_submissions",
        db_index=False,
    )
    submission_reference = models.CharField(max_length=255)
    submitted_at = models.DateTimeField()
    transition = models.ForeignKey(
        ServiceActivityTransition,
        on_delete=models.PROTECT,
        related_name="work_submission_occurrences",
        db_index=False,
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("activity",),
                name="s012_submission_activity_uniq",
            ),
            models.UniqueConstraint(
                fields=("transition",),
                name="s012_submission_transition_uniq",
            ),
            models.CheckConstraint(
                condition=Q(submission_reference__regex=r".*\S.*"),
                name="s012_submission_refs_nonempty_ck",
            ),
        ]
        indexes = [
            _S012Index(
                fields=("submitted_by",),
                name="s012_submission_submitted_by_idx",
            ),
        ]

    def clean(self):
        if self.transition_id and self.transition.activity_id != self.activity_id:
            raise ValidationError("submission transition must share the Activity")
        if self.transition_id and self.submitted_at != self.transition.occurred_at:
            raise ValidationError("submission occurrence time must match transition")
        assignment = self.activity.assignment_rows.first()
        if (
            self.activity.initiating_domain == ServiceActivity.InitiatingDomain.SERVICE
            and self.activity.initiating_domain_reference.startswith(("committee:", "board:"))
        ):
            # The offer stays immutable. A handover changes the holder, even
            # when the original assignee remains active. Never infer custody
            # from the offer when the worker query returns no receipt.
            if (
                assignment is None or not self.transition_id
                or self.transition.action != ServiceActivityTransition.Action.SUBMIT_WORK
                or self.transition.actor_id != self.submitted_by_id
            ):
                raise ValidationError("reserved submission must match its worker transition")
            known = self.transition.authority_evaluated_at
            with connections[self.activity._state.db].cursor() as cursor:
                for at in (self.submitted_at, known):
                    cursor.execute(
                        """SELECT EXISTS (
                               SELECT FROM public.cmt_worker(%s, %s, %s) w
                                WHERE w.holder = %s AND w.receipt IS NOT NULL
                           )""",
                        [self.activity_id, at, known, self.submitted_by_id],
                    )
                    if not cursor.fetchone()[0]:
                        raise ValidationError("submitter must hold the reserved work at both times")
        elif assignment is not None and assignment.assignee_id != self.submitted_by_id:
            raise ValidationError("submitter must be the immutable assignee")

    def save(self, *args, **kwargs):
        if self.pk is not None:
            raise ValidationError("ServiceWorkSubmission is immutable")
        self.full_clean(validate_constraints=False)
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError("ServiceWorkSubmission cannot be deleted")


class ServiceActivityReview(models.Model):
    submission = models.ForeignKey(
        ServiceWorkSubmission,
        on_delete=models.PROTECT,
        related_name="activity_review_rows",
        db_index=False,
    )
    reviewed_by = models.ForeignKey(
        Identity,
        on_delete=models.PROTECT,
        related_name="service_activity_reviews",
        db_index=False,
    )
    review_reference = models.CharField(max_length=255)
    reviewed_at = models.DateTimeField()
    transition = models.ForeignKey(
        ServiceActivityTransition,
        on_delete=models.PROTECT,
        related_name="review_occurrences",
        db_index=False,
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("submission",),
                name="s012_review_submission_uniq",
            ),
            models.UniqueConstraint(
                fields=("transition",),
                name="s012_review_transition_uniq",
            ),
            models.CheckConstraint(
                condition=Q(review_reference__regex=r".*\S.*"),
                name="s012_review_refs_nonempty_ck",
            ),
        ]
        indexes = [
            models.Index(fields=("reviewed_by",), name="s012_review_reviewed_by_idx"),
        ]

    def clean(self):
        if self.transition_id and (
            self.transition.activity_id != self.submission.activity_id
        ):
            raise ValidationError("review transition must share the Activity")
        if self.transition_id and self.reviewed_at != self.transition.occurred_at:
            raise ValidationError("review occurrence time must match transition")

    def save(self, *args, **kwargs):
        if self.pk is not None:
            raise ValidationError("ServiceActivityReview is immutable")
        self.full_clean(validate_constraints=False)
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError("ServiceActivityReview cannot be deleted")


class ServiceActivityEvidenceReference(models.Model):
    class Kind(models.TextChoices):
        ACTIVITY_BASIS = "activity_basis", "Activity basis"
        ASSIGNMENT_BASIS = "assignment_basis", "Assignment basis"
        SUBMISSION_SUPPORT = "submission_support", "Submission support"
        REVIEW_RECORD = "review_record", "Review record"
        COMPLETION_RECORD = "completion_record", "Completion record"
        CANCELLATION_BASIS = "cancellation_basis", "Cancellation basis"
        DECLINE_BASIS = "decline_basis", "Decline basis"

    transition = models.ForeignKey(
        ServiceActivityTransition,
        on_delete=models.PROTECT,
        related_name="evidence_references",
        db_index=False,
    )
    evidence_kind = models.CharField(max_length=32, choices=Kind.choices)
    reference = models.CharField(max_length=255)
    supplied_by = models.ForeignKey(
        Identity,
        on_delete=models.PROTECT,
        related_name="service_activity_evidence",
        db_index=False,
    )
    authority_reference = models.CharField(max_length=255)
    occurred_at = models.DateTimeField()

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("transition", "evidence_kind", "reference"),
                name="s012_evidence_tuple_uniq",
            ),
            models.CheckConstraint(
                condition=Q(
                    evidence_kind__in=(
                        "activity_basis",
                        "assignment_basis",
                        "submission_support",
                        "review_record",
                        "completion_record",
                        "cancellation_basis",
                        "decline_basis",
                    )
                ),
                name="s012_evidence_kind_valid_ck",
            ),
            models.CheckConstraint(
                condition=Q(reference__regex=r".*\S.*")
                & Q(authority_reference__regex=r".*\S.*"),
                name="s012_evidence_refs_nonempty_ck",
            ),
        ]
        indexes = [
            models.Index(
                fields=("supplied_by",),
                name="s012_evidence_supplied_by_idx",
            ),
        ]

    def clean(self):
        if self.transition_id and self.supplied_by_id != self.transition.actor_id:
            raise ValidationError("evidence supplier must equal transition actor")
        if self.transition_id and self.occurred_at != self.transition.occurred_at:
            raise ValidationError("evidence occurrence time must match transition")

    def save(self, *args, **kwargs):
        if self.pk is not None:
            raise ValidationError("ServiceActivityEvidenceReference is immutable")
        self.full_clean(validate_constraints=False)
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError("ServiceActivityEvidenceReference cannot be deleted")


class Course(models.Model):
    course_id = models.UUIDField(editable=False)
    created_by = models.ForeignKey(
        Identity,
        on_delete=models.PROTECT,
        related_name="created_courses",
        db_index=False,
    )
    created_at = models.DateTimeField()
    current_version = models.ForeignKey(
        "CourseVersion",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="current_for_courses",
        db_index=False,
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("course_id",),
                name="s014_course_id_uniq",
            ),
            models.UniqueConstraint(
                fields=("current_version",),
                condition=Q(current_version__isnull=False),
                name="s014_course_current_version_uniq",
            ),
        ]

    def clean(self):
        if (
            self.current_version_id is not None
            and self.current_version.course_id != self.pk
        ):
            raise ValidationError("current_version must belong to this Course")

    def save(self, *args, **kwargs):
        if self.pk is not None and not self._state.adding:
            alias = self._state.db
            if type(alias) is not str or not alias or alias not in connections:
                raise ValidationError("Course database alias is invalid")
            original = type(self).objects.using(alias).get(pk=self.pk)
            immutable = ("course_id", "created_by_id", "created_at")
            if any(
                getattr(original, field) != getattr(self, field)
                for field in immutable
            ):
                raise ValidationError("Course identity is immutable")
            if original.current_version_id != self.current_version_id:
                raise ValidationError("Course current_version is service-controlled")
        self.full_clean(validate_constraints=False)
        return super().save(*args, **kwargs)

    def _advance_current_version(self, next_version):
        if self.pk is None or next_version.pk is None:
            raise ValidationError("Course and next version must be durable")
        alias = self._state.db
        if type(alias) is not str or not alias or alias not in connections:
            raise ValidationError("Course database alias is invalid")
        if next_version._state.db != alias:
            raise ValidationError("Course and next version must share a database")
        original = type(self).objects.using(alias).get(pk=self.pk)
        if original.current_version_id != self.current_version_id:
            raise ValidationError("Course current_version is stale")
        if next_version.course_id != self.pk:
            raise ValidationError("next version must belong to this Course")
        if next_version.predecessor_id != self.current_version_id:
            raise ValidationError("next version must succeed the current version")
        self.current_version = next_version
        models.Model.save(self, update_fields=("current_version",))

    def delete(self, *args, **kwargs):
        raise ValidationError("Course cannot be deleted")


class CourseVersion(models.Model):
    class CourseVersionAction(models.TextChoices):
        CREATE = "CREATE", "Create"
        APPEND_VERSION = "APPEND_VERSION", "Append version"

    course = models.ForeignKey(
        Course,
        on_delete=models.PROTECT,
        related_name="versions",
        db_index=False,
    )
    version_number = models.PositiveIntegerField()
    predecessor = models.ForeignKey(
        "self",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="successors",
        db_index=False,
    )
    action = models.CharField(max_length=14, choices=CourseVersionAction.choices)
    course_name = models.CharField(max_length=45)
    course_description = models.TextField()
    course_learning_objectives = models.TextField()
    definition_basis_reference = models.CharField(max_length=255)
    actor = models.ForeignKey(
        Identity,
        on_delete=models.PROTECT,
        related_name="authored_course_versions",
        db_index=False,
    )
    actor_access_epoch = models.PositiveBigIntegerField()
    authority_reference = models.CharField(max_length=255)
    authority_decision_reference = models.CharField(max_length=71)
    authority_evaluated_at = models.DateTimeField()
    request_reference = models.CharField(max_length=128)
    idempotency_key = models.CharField(max_length=120)
    payload_fingerprint = models.CharField(max_length=64)
    occurred_at = models.DateTimeField()
    lineage_reference = models.CharField(max_length=71)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("course", "version_number"),
                name="s014_course_version_number_uniq",
            ),
            models.UniqueConstraint(
                fields=("actor", "action", "idempotency_key"),
                name="s014_course_actor_action_idem_uniq",
            ),
            models.UniqueConstraint(
                fields=("course",),
                condition=Q(predecessor__isnull=True),
                name="s014_course_initial_version_uniq",
            ),
            models.UniqueConstraint(
                fields=("predecessor",),
                condition=Q(predecessor__isnull=False),
                name="s014_course_predecessor_uniq",
            ),
            models.UniqueConstraint(
                fields=("lineage_reference",),
                name="s014_course_version_lineage_uniq",
            ),
            models.CheckConstraint(
                condition=Q(version_number__gte=1),
                name="s014_course_version_positive",
            ),
            models.CheckConstraint(
                condition=Q(action__in=("CREATE", "APPEND_VERSION")),
                name="s014_course_action_valid",
            ),
            models.CheckConstraint(
                condition=(
                    Q(action="CREATE", predecessor__isnull=True, version_number=1)
                    | ~Q(action="CREATE")
                ),
                name="s014_course_create_shape",
            ),
            models.CheckConstraint(
                condition=(
                    Q(
                        action="APPEND_VERSION",
                        predecessor__isnull=False,
                        version_number__gte=2,
                    )
                    | ~Q(action="APPEND_VERSION")
                ),
                name="s014_course_append_shape",
            ),
            models.CheckConstraint(
                condition=Q(actor_access_epoch__gte=0),
                name="s014_course_actor_epoch_nonnegative",
            ),
        ]
        indexes = []

    @staticmethod
    def _require_canonical_text(value, field, maximum):
        import unicodedata

        if type(value) is not str:
            raise ValidationError({field: "must be a string"})
        canonical = unicodedata.normalize("NFC", value).strip()
        if canonical != value or not canonical or len(canonical) > maximum:
            raise ValidationError({field: "must be canonical and within bounds"})

    def clean(self):
        import re

        self._require_canonical_text(self.course_name, "course_name", 45)
        self._require_canonical_text(
            self.course_description, "course_description", 4096
        )
        self._require_canonical_text(
            self.course_learning_objectives,
            "course_learning_objectives",
            4096,
        )
        for field, maximum in (
            ("definition_basis_reference", 255),
            ("authority_reference", 255),
            ("request_reference", 128),
            ("idempotency_key", 120),
        ):
            self._require_canonical_text(getattr(self, field), field, maximum)
        if self.predecessor_id is None:
            if self.action != self.CourseVersionAction.CREATE or self.version_number != 1:
                raise ValidationError("initial CourseVersion shape is invalid")
        else:
            if self.predecessor_id == self.pk:
                raise ValidationError("CourseVersion cannot precede itself")
            if self.predecessor.course_id != self.course_id:
                raise ValidationError("predecessor must belong to the same Course")
            if self.version_number != self.predecessor.version_number + 1:
                raise ValidationError("CourseVersion numbers must be consecutive")
            if self.action != self.CourseVersionAction.APPEND_VERSION:
                raise ValidationError("successor action must be APPEND_VERSION")
            if self.occurred_at <= self.predecessor.occurred_at:
                raise ValidationError("CourseVersion occurrence times must increase")
        patterns = (
            ("payload_fingerprint", r"[0-9a-f]{64}"),
            ("authority_decision_reference", r"s014d1:[0-9a-f]{64}"),
            ("lineage_reference", r"s014l1:[0-9a-f]{64}"),
        )
        for field, pattern in patterns:
            if re.fullmatch(pattern, getattr(self, field) or "") is None:
                raise ValidationError({field: "has invalid grammar"})

    def save(self, *args, **kwargs):
        if self.pk is not None:
            raise ValidationError("CourseVersion is append-only")
        self.full_clean(validate_constraints=False)
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError("CourseVersion cannot be deleted")


# Physical placement within the Django `core` application is an implementation
# locality only. `PROFILE_EFFECT` is a distinct cross-domain governance seam.
# CORE/Identity does not own or interpret profile meaning. SERVICE owns exact
# source qualification and authorised proposal creation. `PROFILE_EFFECT` owns
# only neutral proposal and disposition lineage. Any downstream profile
# meaning, presentation, or use remains with the separately authorised
# receiving domain.
class ProfileEffectProposalLineage(models.Model):
    class SubjectRelation(models.TextChoices):
        IMMUTABLE_ACTIVITY_ASSIGNEE = (
            "IMMUTABLE_ACTIVITY_ASSIGNEE",
            "Immutable activity assignee",
        )

    class EffectType(models.TextChoices):
        SERVICE_ACTIVITY_SUBMISSION_TRANSITION_RECORDED = (
            "SERVICE_ACTIVITY_SUBMISSION_TRANSITION_RECORDED",
            "Service activity submission transition recorded",
        )

    lineage_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    subject = models.ForeignKey(
        Identity,
        on_delete=models.PROTECT,
        related_name="profile_effect_subject_lineages",
        db_index=False,
    )
    proposer = models.ForeignKey(
        Identity,
        on_delete=models.PROTECT,
        related_name="profile_effect_proposed_lineages",
        db_index=False,
    )
    source_database_alias = models.CharField(max_length=64)
    source_activity_id = models.UUIDField()
    source_transition_pk = models.PositiveBigIntegerField()
    source_transition_sequence = models.PositiveIntegerField()
    source_transition_lineage_reference = models.CharField(max_length=71)
    source_occurred_at = models.DateTimeField()
    source_actor_access_epoch = models.PositiveBigIntegerField()
    source_authority_reference = models.CharField(max_length=255)
    source_qualification_reference = models.CharField(max_length=72)
    subject_relation = models.CharField(
        max_length=32,
        choices=SubjectRelation.choices,
        default=SubjectRelation.IMMUTABLE_ACTIVITY_ASSIGNEE,
    )
    effect_type = models.CharField(
        max_length=64,
        choices=EffectType.choices,
        default=EffectType.SERVICE_ACTIVITY_SUBMISSION_TRANSITION_RECORDED,
    )
    contract_version = models.PositiveIntegerField(default=1)
    head_proposal_transition = models.OneToOneField(
        "ProfileEffectProposalTransition",
        on_delete=models.PROTECT,
        related_name="headed_lineage",
        null=True,
        blank=True,
        db_index=False,
    )
    has_current_survivor = models.BooleanField(default=True)
    created_at = models.DateTimeField()
    updated_at = models.DateTimeField()

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("lineage_id",),
                name="s013_pe_lineage_id_uniq",
            ),
            models.UniqueConstraint(
                fields=(
                    "subject",
                    "source_transition_lineage_reference",
                    "contract_version",
                ),
                name="s013_pe_lineage_semantic_uniq",
            ),
            models.UniqueConstraint(
                fields=(
                    "subject",
                    "source_transition_lineage_reference",
                    "contract_version",
                ),
                condition=Q(has_current_survivor=True),
                name="s013_pe_current_survivor_uniq",
            ),
            models.UniqueConstraint(
                fields=("head_proposal_transition",),
                condition=Q(head_proposal_transition__isnull=False),
                name="s013_pe_head_proposal_uniq",
            ),
            models.CheckConstraint(
                condition=Q(subject=models.F("proposer")),
                name="s013_pe_subject_proposer_ck",
            ),
            models.CheckConstraint(
                condition=Q(
                    subject_relation="IMMUTABLE_ACTIVITY_ASSIGNEE"
                ),
                name="s013_pe_subject_relation_ck",
            ),
            models.CheckConstraint(
                condition=Q(
                    effect_type=(
                        "SERVICE_ACTIVITY_SUBMISSION_TRANSITION_RECORDED"
                    )
                ),
                name="s013_pe_effect_type_ck",
            ),
            models.CheckConstraint(
                condition=Q(contract_version=1),
                name="s013_pe_contract_version_ck",
            ),
            models.CheckConstraint(
                condition=Q(source_transition_sequence__gte=1),
                name="s013_pe_source_sequence_positive_ck",
            ),
            models.CheckConstraint(
                condition=Q(
                    source_transition_lineage_reference__regex=(
                        r"^s012l1:[0-9a-f]{64}$"
                    )
                ),
                name="s013_pe_source_lineage_ref_ck",
            ),
            models.CheckConstraint(
                condition=Q(
                    source_qualification_reference__regex=(
                        r"^s012sq1:[0-9a-f]{64}$"
                    )
                ),
                name="s013_pe_source_qualification_ref_ck",
            ),
            models.CheckConstraint(
                condition=Q(source_database_alias__regex=r".*\S.*")
                & Q(source_authority_reference__regex=r".*\S.*"),
                name="s013_pe_source_refs_nonempty_ck",
            ),
        ]
        indexes = [
            models.Index(fields=("subject",), name="s013_pe_subject_idx"),
            models.Index(
                fields=("source_activity_id",),
                name="s013_pe_source_activity_idx",
            ),
            models.Index(
                fields=("source_transition_lineage_reference",),
                name="s013_pe_source_lineage_idx",
            ),
        ]

    def clean(self):
        if self.subject_id is not None and self.proposer_id != self.subject_id:
            raise ValidationError("subject must equal proposer")
        if self.head_proposal_transition_id is not None:
            if self.head_proposal_transition.lineage_id != self.pk:
                raise ValidationError(
                    "head_proposal_transition must belong to this lineage"
                )
            if self.updated_at != self.head_proposal_transition.occurred_at:
                raise ValidationError(
                    "updated_at must equal head proposal transition occurred_at"
                )
            head_is_active = (
                self.head_proposal_transition.to_state
                == ProfileEffectProposalTransition.State.ACTIVE
            )
            if self.has_current_survivor != head_is_active:
                raise ValidationError(
                    "has_current_survivor must match head proposal state"
                )
        if self.updated_at < self.created_at:
            raise ValidationError("updated_at cannot precede created_at")

    def save(self, *args, **kwargs):
        if self.pk is not None and not self._state.adding:
            original = type(self).objects.get(pk=self.pk)
            immutable = (
                "lineage_id",
                "subject_id",
                "proposer_id",
                "source_database_alias",
                "source_activity_id",
                "source_transition_pk",
                "source_transition_sequence",
                "source_transition_lineage_reference",
                "source_occurred_at",
                "source_actor_access_epoch",
                "source_authority_reference",
                "source_qualification_reference",
                "subject_relation",
                "effect_type",
                "contract_version",
                "created_at",
            )
            if any(
                getattr(original, field) != getattr(self, field)
                for field in immutable
            ):
                raise ValidationError("ProfileEffectProposalLineage is immutable")
        self.full_clean(validate_constraints=False)
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError("ProfileEffectProposalLineage cannot be deleted")


class ProfileEffectProposalTransition(models.Model):
    class Action(models.TextChoices):
        CREATE_PROPOSAL = "CREATE_PROPOSAL", "Create proposal"
        VOID_PROPOSAL = "VOID_PROPOSAL", "Void proposal"
        SUPERSEDE_PROPOSAL = "SUPERSEDE_PROPOSAL", "Supersede proposal"

    class State(models.TextChoices):
        ACTIVE = "ACTIVE", "Active"
        VOIDED = "VOIDED", "Voided"

    lineage = models.ForeignKey(
        ProfileEffectProposalLineage,
        on_delete=models.PROTECT,
        related_name="proposal_transitions",
        db_index=False,
    )
    sequence = models.PositiveIntegerField()
    previous_transition = models.ForeignKey(
        "self",
        on_delete=models.PROTECT,
        related_name="proposal_successors",
        null=True,
        blank=True,
        db_index=False,
    )
    action = models.CharField(max_length=32, choices=Action.choices)
    from_state = models.CharField(
        max_length=16,
        choices=State.choices,
        null=True,
        blank=True,
    )
    to_state = models.CharField(max_length=16, choices=State.choices)
    actor = models.ForeignKey(
        Identity,
        on_delete=models.PROTECT,
        related_name="profile_effect_proposal_transitions",
        db_index=False,
    )
    actor_access_epoch = models.PositiveBigIntegerField()
    authority_reference = models.CharField(max_length=255)
    authority_decision_reference = models.CharField(max_length=72)
    authority_evaluated_at = models.DateTimeField()
    request_reference = models.CharField(max_length=128)
    idempotency_key = models.CharField(max_length=120)
    payload_fingerprint = models.CharField(max_length=64)
    occurred_at = models.DateTimeField()
    lineage_reference = models.CharField(max_length=72)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("lineage", "sequence"),
                name="s013_pe_prop_sequence_uniq",
            ),
            models.UniqueConstraint(
                fields=("actor", "action", "idempotency_key"),
                name="s013_pe_prop_actor_action_idem_uniq",
            ),
            models.UniqueConstraint(
                fields=("lineage",),
                condition=Q(previous_transition__isnull=True),
                name="s013_pe_prop_initial_uniq",
            ),
            models.UniqueConstraint(
                fields=("previous_transition",),
                condition=Q(previous_transition__isnull=False),
                name="s013_pe_prop_successor_uniq",
            ),
            models.UniqueConstraint(
                fields=("lineage_reference",),
                name="s013_pe_prop_lineage_ref_uniq",
            ),
            models.CheckConstraint(
                condition=Q(sequence__gte=1),
                name="s013_pe_prop_sequence_positive_ck",
            ),
            models.CheckConstraint(
                condition=Q(
                    action__in=(
                        "CREATE_PROPOSAL",
                        "VOID_PROPOSAL",
                        "SUPERSEDE_PROPOSAL",
                    )
                ),
                name="s013_pe_prop_action_valid_ck",
            ),
            models.CheckConstraint(
                condition=Q(from_state__isnull=True)
                | Q(from_state__in=("ACTIVE", "VOIDED")),
                name="s013_pe_prop_from_state_valid_ck",
            ),
            models.CheckConstraint(
                condition=Q(to_state__in=("ACTIVE", "VOIDED")),
                name="s013_pe_prop_to_state_valid_ck",
            ),
            models.CheckConstraint(
                condition=(
                    Q(
                        action="CREATE_PROPOSAL",
                        from_state__isnull=True,
                        to_state="ACTIVE",
                    )
                    | Q(
                        action="SUPERSEDE_PROPOSAL",
                        from_state="ACTIVE",
                        to_state="ACTIVE",
                    )
                    | Q(
                        action="VOID_PROPOSAL",
                        from_state="ACTIVE",
                        to_state="VOIDED",
                    )
                ),
                name="s013_pe_prop_edge_valid_ck",
            ),
            models.CheckConstraint(
                condition=Q(payload_fingerprint__regex=r"^[0-9a-f]{64}$"),
                name="s013_pe_prop_payload_hex_ck",
            ),
            models.CheckConstraint(
                condition=Q(
                    authority_decision_reference__regex=r"^s013pa1:[0-9a-f]{64}$"
                ),
                name="s013_pe_prop_decision_ref_ck",
            ),
            models.CheckConstraint(
                condition=Q(lineage_reference__regex=r"^s013pl1:[0-9a-f]{64}$"),
                name="s013_pe_prop_lineage_ref_ck",
            ),
            models.CheckConstraint(
                condition=Q(authority_reference__regex=r".*\S.*")
                & Q(request_reference__regex=r".*\S.*")
                & Q(idempotency_key__regex=r".*\S.*"),
                name="s013_pe_prop_refs_nonempty_ck",
            ),
        ]
        indexes = [
            models.Index(fields=("actor",), name="s013_pe_prop_actor_idx"),
            models.Index(
                fields=("lineage", "action"),
                name="s013_pe_prop_root_action_idx",
            ),
        ]

    def clean(self):
        if self.previous_transition_id is None:
            if self.sequence != 1 or self.from_state is not None:
                raise ValidationError("initial proposal transition must start the lineage")
        else:
            if self.previous_transition_id == self.pk:
                raise ValidationError("proposal transition cannot precede itself")
            if self.previous_transition.lineage_id != self.lineage_id:
                raise ValidationError(
                    "previous proposal transition must share the lineage"
                )
            if self.sequence != self.previous_transition.sequence + 1:
                raise ValidationError(
                    "proposal transition sequences must be consecutive"
                )
            if self.occurred_at < self.previous_transition.occurred_at:
                raise ValidationError(
                    "proposal transition cannot precede its predecessor"
                )
        if self.actor_id and self.lineage_id:
            if self.actor_id != self.lineage.subject_id:
                raise ValidationError("proposal actor must equal subject")
            if self.actor_id != self.lineage.proposer_id:
                raise ValidationError("proposal actor must equal proposer")
        if self.authority_evaluated_at > self.occurred_at:
            raise ValidationError(
                "proposal authority evaluation cannot exceed occurrence time"
            )
        if not re.fullmatch(r"[0-9a-f]{64}", self.payload_fingerprint or ""):
            raise ValidationError(
                "proposal payload_fingerprint must be lowercase SHA-256"
            )
        if not re.fullmatch(
            r"s013pa1:[0-9a-f]{64}",
            self.authority_decision_reference or "",
        ):
            raise ValidationError(
                "proposal authority_decision_reference is malformed"
            )
        if not re.fullmatch(r"s013pl1:[0-9a-f]{64}", self.lineage_reference or ""):
            raise ValidationError("proposal lineage_reference is malformed")

    def save(self, *args, **kwargs):
        if self.pk is not None:
            raise ValidationError("ProfileEffectProposalTransition is append-only")
        self.full_clean(validate_constraints=False)
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError("ProfileEffectProposalTransition cannot be deleted")


class ProfileEffectProjectionDisposition(models.Model):
    class Action(models.TextChoices):
        AUTHORISE_PROJECTION = "AUTHORISE_PROJECTION", "Authorise projection"
        DECLINE_PROJECTION = "DECLINE_PROJECTION", "Decline projection"
        WITHDRAW_PROJECTION = "WITHDRAW_PROJECTION", "Withdraw projection"

    class State(models.TextChoices):
        UNAUTHORISED = "UNAUTHORISED", "Unauthorised"
        AUTHORISED = "AUTHORISED", "Authorised"
        DECLINED = "DECLINED", "Declined"
        WITHDRAWN = "WITHDRAWN", "Withdrawn"

    proposal_transition = models.ForeignKey(
        ProfileEffectProposalTransition,
        on_delete=models.PROTECT,
        related_name="projection_dispositions",
        db_index=False,
    )
    sequence = models.PositiveIntegerField()
    previous_disposition = models.ForeignKey(
        "self",
        on_delete=models.PROTECT,
        related_name="projection_successors",
        null=True,
        blank=True,
        db_index=False,
    )
    action = models.CharField(max_length=32, choices=Action.choices)
    from_state = models.CharField(max_length=16, choices=State.choices)
    to_state = models.CharField(max_length=16, choices=State.choices)
    actor = models.ForeignKey(
        Identity,
        on_delete=models.PROTECT,
        related_name="profile_effect_projection_dispositions",
        db_index=False,
    )
    actor_access_epoch = models.PositiveBigIntegerField()
    authority_reference = models.CharField(max_length=255)
    authority_decision_reference = models.CharField(max_length=72)
    authority_evaluated_at = models.DateTimeField()
    request_reference = models.CharField(max_length=128)
    idempotency_key = models.CharField(max_length=120)
    payload_fingerprint = models.CharField(max_length=64)
    occurred_at = models.DateTimeField()
    lineage_reference = models.CharField(max_length=72)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("proposal_transition", "sequence"),
                name="s013_pe_proj_sequence_uniq",
            ),
            models.UniqueConstraint(
                fields=("actor", "action", "idempotency_key"),
                name="s013_pe_proj_actor_action_idem_uniq",
            ),
            models.UniqueConstraint(
                fields=("proposal_transition",),
                condition=Q(previous_disposition__isnull=True),
                name="s013_pe_proj_initial_uniq",
            ),
            models.UniqueConstraint(
                fields=("previous_disposition",),
                condition=Q(previous_disposition__isnull=False),
                name="s013_pe_proj_successor_uniq",
            ),
            models.UniqueConstraint(
                fields=("lineage_reference",),
                name="s013_pe_proj_lineage_ref_uniq",
            ),
            models.CheckConstraint(
                condition=Q(sequence__gte=1),
                name="s013_pe_proj_sequence_positive_ck",
            ),
            models.CheckConstraint(
                condition=Q(
                    action__in=(
                        "AUTHORISE_PROJECTION",
                        "DECLINE_PROJECTION",
                        "WITHDRAW_PROJECTION",
                    )
                ),
                name="s013_pe_proj_action_valid_ck",
            ),
            models.CheckConstraint(
                condition=Q(
                    from_state__in=(
                        "UNAUTHORISED",
                        "AUTHORISED",
                        "DECLINED",
                        "WITHDRAWN",
                    )
                ),
                name="s013_pe_proj_from_state_valid_ck",
            ),
            models.CheckConstraint(
                condition=Q(
                    to_state__in=(
                        "UNAUTHORISED",
                        "AUTHORISED",
                        "DECLINED",
                        "WITHDRAWN",
                    )
                ),
                name="s013_pe_proj_to_state_valid_ck",
            ),
            models.CheckConstraint(
                condition=(
                    Q(
                        action="AUTHORISE_PROJECTION",
                        from_state="UNAUTHORISED",
                        to_state="AUTHORISED",
                    )
                    | Q(
                        action="AUTHORISE_PROJECTION",
                        from_state="DECLINED",
                        to_state="AUTHORISED",
                    )
                    | Q(
                        action="AUTHORISE_PROJECTION",
                        from_state="WITHDRAWN",
                        to_state="AUTHORISED",
                    )
                    | Q(
                        action="DECLINE_PROJECTION",
                        from_state="UNAUTHORISED",
                        to_state="DECLINED",
                    )
                    | Q(
                        action="WITHDRAW_PROJECTION",
                        from_state="AUTHORISED",
                        to_state="WITHDRAWN",
                    )
                ),
                name="s013_pe_proj_edge_valid_ck",
            ),
            models.CheckConstraint(
                condition=Q(payload_fingerprint__regex=r"^[0-9a-f]{64}$"),
                name="s013_pe_proj_payload_hex_ck",
            ),
            models.CheckConstraint(
                condition=Q(
                    authority_decision_reference__regex=r"^s013px1:[0-9a-f]{64}$"
                ),
                name="s013_pe_proj_decision_ref_ck",
            ),
            models.CheckConstraint(
                condition=Q(lineage_reference__regex=r"^s013xl1:[0-9a-f]{64}$"),
                name="s013_pe_proj_lineage_ref_ck",
            ),
            models.CheckConstraint(
                condition=Q(authority_reference__regex=r".*\S.*")
                & Q(request_reference__regex=r".*\S.*")
                & Q(idempotency_key__regex=r".*\S.*"),
                name="s013_pe_proj_refs_nonempty_ck",
            ),
        ]
        indexes = [
            models.Index(fields=("actor",), name="s013_pe_proj_actor_idx"),
            models.Index(
                fields=("proposal_transition", "action"),
                name="s013_pe_proj_prop_action_idx",
            ),
        ]

    def clean(self):
        if self.previous_disposition_id is None:
            if self.sequence != 1 or self.from_state != self.State.UNAUTHORISED:
                raise ValidationError(
                    "initial projection disposition must begin from UNAUTHORISED"
                )
        else:
            if self.previous_disposition_id == self.pk:
                raise ValidationError("projection disposition cannot precede itself")
            if (
                self.previous_disposition.proposal_transition_id
                != self.proposal_transition_id
            ):
                raise ValidationError(
                    "previous disposition must share the proposal transition"
                )
            if self.sequence != self.previous_disposition.sequence + 1:
                raise ValidationError(
                    "projection disposition sequences must be consecutive"
                )
            if self.occurred_at < self.previous_disposition.occurred_at:
                raise ValidationError(
                    "projection disposition cannot precede its predecessor"
                )
        if self.actor_id and self.proposal_transition_id:
            if self.actor_id != self.proposal_transition.lineage.subject_id:
                raise ValidationError("projection actor must equal subject")
        if self.authority_evaluated_at > self.occurred_at:
            raise ValidationError(
                "projection authority evaluation cannot exceed occurrence time"
            )
        if self.occurred_at < self.proposal_transition.occurred_at:
            raise ValidationError(
                "projection disposition cannot precede proposal transition"
            )
        if not re.fullmatch(r"[0-9a-f]{64}", self.payload_fingerprint or ""):
            raise ValidationError(
                "projection payload_fingerprint must be lowercase SHA-256"
            )
        if not re.fullmatch(
            r"s013px1:[0-9a-f]{64}",
            self.authority_decision_reference or "",
        ):
            raise ValidationError(
                "projection authority_decision_reference is malformed"
            )
        if not re.fullmatch(r"s013xl1:[0-9a-f]{64}", self.lineage_reference or ""):
            raise ValidationError("projection lineage_reference is malformed")

    def save(self, *args, **kwargs):
        if self.pk is not None:
            raise ValidationError("ProfileEffectProjectionDisposition is append-only")
        self.full_clean(validate_constraints=False)
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError("ProfileEffectProjectionDisposition cannot be deleted")


class _S015ImmutableAnchor(models.Model):
    S015_IMMUTABLE_FIELDS: tuple[str, ...] = ()

    class Meta:
        abstract = True

    def save(self, *args, **kwargs):
        if self.pk is not None and not self._state.adding:
            original = type(self).objects.get(pk=self.pk)
            if any(
                getattr(original, field) != getattr(self, field)
                for field in self.S015_IMMUTABLE_FIELDS
            ):
                raise ValidationError(f"{type(self).__name__} anchor is immutable")
        self.full_clean(validate_constraints=False)
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError(f"{type(self).__name__} cannot be deleted")


class _S015AppendOnly(models.Model):
    class Meta:
        abstract = True

    def save(self, *args, **kwargs):
        if self.pk is not None:
            raise ValidationError(f"{type(self).__name__} is append-only")
        self.full_clean(validate_constraints=False)
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError(f"{type(self).__name__} cannot be deleted")


# S015 migration 0021 — shared shapes (specification v0.8 §5.3, §5.7, §5.8; construction per design v0.6).
S015_TS_MIN = datetime(1, 1, 1, 0, 0, 0, tzinfo=timezone.utc)
S015_TS_MAX = datetime(9999, 12, 31, 23, 59, 59, 999999, tzinfo=timezone.utc)
# s015f4 from migration 0023 (PKT-A-3 design v0.6 section 9; U21h section 3)
S015_FINGERPRINT_SHAPE = r"^s015f4:[0-9a-f]{64}$"
S015_PRIOR_STATE_HELP = (
    "S015: the effective-order predecessor's resulting state as the chain stood when this event "
    "was recorded; NULL at sequence 1, and at any later sequence where no eligible predecessor stood "
    "before this event in effective order when it was recorded. Not the recorded-chain predecessor. "
    "A later retrospective insert does not make this value false."
)


def _s015_ts_domain(column):
    return Q(**{f"{column}__gte": S015_TS_MIN}) & Q(**{f"{column}__lte": S015_TS_MAX})


def _s015_cache_anchor_constraints(prefix, state_tokens):
    return [
        models.CheckConstraint(
            condition=Q(state_source_event_set_fingerprint__regex=S015_FINGERPRINT_SHAPE),
            name=f"s015_0021_{prefix}_fp_shape_ck",
        ),
        models.CheckConstraint(condition=Q(state__in=state_tokens), name=f"s015_0021_{prefix}_state_vocab_ck"),
        models.CheckConstraint(
            condition=_s015_ts_domain("current_state_effective_at") & _s015_ts_domain("state_known_at"),
            name=f"s015_0021_{prefix}_coord_domain_ck",
        ),
    ]


class AuthorityPrincipal(_S015ImmutableAnchor):
    S015_IMMUTABLE_FIELDS = (
        "principal_uuid",
        "canonical_governed_source_id",
        "governed_source_namespace",
    )

    principal_uuid = models.UUIDField(default=uuid.uuid4, editable=False, unique=True)
    canonical_governed_source_id = models.CharField(max_length=255, unique=True)
    governed_source_namespace = models.CharField(max_length=90)
    display_label = models.CharField(max_length=120)
    bootstrap_invocation_fingerprint = models.CharField(
        max_length=64,
        null=True,
        blank=True,
    )
    recorded_at = ClockDateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("governed_source_namespace",),
                condition=Q(
                    governed_source_namespace="INTEVIA_RESERVED_GENESIS_AUTHORITY_V1"
                ),
                name="s015_reserved_genesis_namespace_uniq",
            ),
            models.CheckConstraint(
                condition=Q(canonical_governed_source_id__regex=r".*\S.*"),
                name="s015_principal_source_nonempty_ck",
            ),
            models.CheckConstraint(
                condition=~Q(
                    governed_source_namespace="INTEVIA_RESERVED_GENESIS_AUTHORITY_V1"
                )
                | Q(
                    canonical_governed_source_id=(
                        "urn:intevia:governed-source:reserved-genesis:"
                        "human-governor:carmian-owen:intevia-v1.0"
                    )
                ),
                name="s015_genesis_canonical_source_ck",
                violation_error_message=(
                    "S015 reserved genesis namespace requires the expected "
                    "canonical governed source id"
                ),
            ),
            models.CheckConstraint(
                condition=~Q(
                    governed_source_namespace="INTEVIA_RESERVED_GENESIS_AUTHORITY_V1"
                )
                | Q(bootstrap_invocation_fingerprint__isnull=False),
                name="s015_genesis_fingerprint_present_ck",
                violation_error_message=(
                    "S015 reserved genesis namespace requires the bootstrap "
                    "invocation fingerprint to be present"
                ),
            ),
            models.CheckConstraint(
                condition=~Q(
                    governed_source_namespace="INTEVIA_RESERVED_GENESIS_AUTHORITY_V1"
                )
                | Q(bootstrap_invocation_fingerprint__isnull=True)
                | Q(
                    bootstrap_invocation_fingerprint=(
                        "57a247b376dfff11834ba8521ed66589a02b2cbf3c45e04bfc6f3738ea7367d7"
                    )
                ),
                name="s015_genesis_fingerprint_matches_ck",
                violation_error_message=(
                    "S015 reserved genesis namespace requires the bootstrap "
                    "invocation fingerprint to match the Human invocation"
                ),
            ),
        ]


class AuthorityPrincipalAliasReview(_S015AppendOnly):
    class State(models.TextChoices):
        AUTHORITY_EQUIVALENCE_UNKNOWN = (
            "AUTHORITY_EQUIVALENCE_UNKNOWN",
            "Authority equivalence unknown",
        )
        BOUND_TO_EXISTING_PRINCIPAL = (
            "BOUND_TO_EXISTING_PRINCIPAL",
            "Bound to existing principal",
        )
        DISTINCT_CANONICAL_IDENTITY = (
            "DISTINCT_CANONICAL_IDENTITY",
            "Distinct canonical identity",
        )

    review_uuid = models.UUIDField(default=uuid.uuid4, editable=False, unique=True)
    candidate_governed_source_id = models.CharField(max_length=255)
    candidate_namespace = models.CharField(max_length=90)
    possible_principal = models.ForeignKey(
        AuthorityPrincipal,
        on_delete=models.PROTECT,
        related_name="alias_reviews",
        null=True,
        blank=True,
    )
    state = models.CharField(max_length=40, choices=State.choices)
    authority_reference = models.CharField(max_length=255)
    evidence_reference = models.CharField(max_length=255)
    recorded_at = ClockDateTimeField(auto_now_add=True)


class AuthorityDerivationEdge(_S015AppendOnly):
    edge_uuid = models.UUIDField(default=uuid.uuid4, editable=False, unique=True)
    principal = models.ForeignKey(
        AuthorityPrincipal,
        on_delete=models.PROTECT,
        related_name="derivation_edges",
    )
    root_principal = models.ForeignKey(
        AuthorityPrincipal,
        on_delete=models.PROTECT,
        related_name="root_derivation_edges",
    )
    authority_reference = models.CharField(max_length=255)
    evidence_reference = models.CharField(max_length=255)
    recorded_at = ClockDateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("principal", "root_principal"),
                name="s015_principal_root_edge_uniq",
            ),
            models.CheckConstraint(
                condition=~Q(principal=models.F("root_principal")),
                name="s015_derivation_not_self_ck",
            ),
        ]


class AuthorityBasis(_S015ImmutableAnchor):
    S015_IMMUTABLE_FIELDS = (
        "basis_uuid",
        "authority_principal_id",
        "derivation_root_principal_id",
        "issuer_id",
        "authority_class",
        "scope_fingerprint",
        "instrument_reference",
        "evidence_reference",
        "issued_at",
        "effective_at",
        "received_at",
        "recorded_at",
        "superseded_basis_id",
    )

    basis_uuid = models.UUIDField(default=uuid.uuid4, editable=False, unique=True)
    authority_principal = models.ForeignKey(
        AuthorityPrincipal,
        on_delete=models.PROTECT,
        related_name="authority_bases",
    )
    derivation_root_principal = models.ForeignKey(
        AuthorityPrincipal,
        on_delete=models.PROTECT,
        related_name="rooted_authority_bases",
    )
    issuer = models.ForeignKey(
        Identity,
        on_delete=models.PROTECT,
        related_name="issued_authority_bases",
    )
    authority_class = models.CharField(max_length=64)
    scope_fingerprint = models.CharField(max_length=64)
    instrument_reference = models.CharField(max_length=255)
    evidence_reference = models.CharField(max_length=255)
    issued_at = models.DateTimeField()
    effective_at = models.DateTimeField()
    received_at = models.DateTimeField()
    recorded_at = ClockDateTimeField(auto_now_add=True)
    superseded_basis = models.ForeignKey(
        "self",
        on_delete=models.PROTECT,
        related_name="superseding_bases",
        null=True,
        blank=True,
    )
    # S015 0021: recorded head of the invalidation chain (aggregate 6); empty chain permitted (specification §5.1).
    head_invalidation_event = models.OneToOneField(
        "AuthorityInvalidationEvent",
        on_delete=models.PROTECT,
        related_name="+",
        null=True,
        blank=True,
    )


class GovernedDetermination(_S015AppendOnly):
    class DeterminationType(models.TextChoices):
        LEGAL_BASIS_QUALIFICATION = "LEGAL_BASIS_QUALIFICATION"
        CONSTITUTIONAL_AUTHORITY_QUALIFICATION = (
            "CONSTITUTIONAL_AUTHORITY_QUALIFICATION"
        )
        EXECUTION_ELIGIBILITY_QUALIFICATION = (
            "EXECUTION_ELIGIBILITY_QUALIFICATION"
        )
        PROPAGATION_VERIFICATION_REFERENCE = "PROPAGATION_VERIFICATION_REFERENCE"
        INDEPENDENCE_DETERMINATION = "INDEPENDENCE_DETERMINATION"
        UNAVAILABILITY_DETERMINATION = "UNAVAILABILITY_DETERMINATION"
        DEPENDENCY_CLOSURE_DETERMINATION = "DEPENDENCY_CLOSURE_DETERMINATION"
        CONSEQUENTIAL_ACTION_CLASSIFICATION = (
            "CONSEQUENTIAL_ACTION_CLASSIFICATION"
        )
        QUALIFICATION_REASSESSMENT = "QUALIFICATION_REASSESSMENT"

    determination_uuid = models.UUIDField(default=uuid.uuid4, editable=False, unique=True)
    determination_type = models.CharField(max_length=52, choices=DeterminationType.choices)
    model_author = models.ForeignKey(
        Identity,
        on_delete=models.PROTECT,
        related_name="authored_governed_determinations",
        null=True,
        blank=True,
    )
    tested_actor = models.ForeignKey(
        Identity,
        on_delete=models.PROTECT,
        related_name="tested_governed_determinations",
        null=True,
        blank=True,
    )
    safeguard_beneficiary = models.ForeignKey(
        Identity,
        on_delete=models.PROTECT,
        related_name="beneficiary_governed_determinations",
        null=True,
        blank=True,
    )
    determiner = models.ForeignKey(
        Identity,
        on_delete=models.PROTECT,
        related_name="made_governed_determinations",
    )
    relied_upon_authority_principal = models.ForeignKey(
        AuthorityPrincipal,
        on_delete=models.PROTECT,
        related_name="relied_upon_determinations",
    )
    result = models.CharField(max_length=40)
    evidence_reference = models.CharField(max_length=255)
    method_reference = models.CharField(max_length=255)
    scope_fingerprint = models.CharField(max_length=64)
    independence_state = models.CharField(max_length=32)
    occurred_at = models.DateTimeField()
    effective_at = models.DateTimeField()
    received_at = models.DateTimeField()
    recorded_at = ClockDateTimeField(auto_now_add=True)


class LivingOrganism(_S015ImmutableAnchor):
    class State(models.TextChoices):
        FOUNDING_PENDING = "FOUNDING_PENDING"
        ACTIVE = "ACTIVE"
        RESTRICTED_CONTINUITY = "RESTRICTED_CONTINUITY"
        DORMANT = "DORMANT"
        CLOSED = "CLOSED"

    S015_IMMUTABLE_FIELDS = (
        "organism_id",
        "slug",
        "constitutional_spine_reference",
        "founding_insert_xid",
        "founding_authority_basis_id",
        "founder_identity_id",
    )

    organism_id = models.UUIDField(default=uuid.uuid4, editable=False, unique=True)
    slug = models.SlugField(max_length=90, unique=True)
    state = models.CharField(
        max_length=24,
        choices=State.choices,
        default=State.FOUNDING_PENDING,
    )
    created_at = ClockDateTimeField(auto_now_add=True)
    current_state_effective_at = models.DateTimeField()
    state_known_at = models.DateTimeField()
    state_source_event_set_fingerprint = models.CharField(max_length=71)
    constitutional_spine_reference = models.CharField(max_length=255)
    founding_insert_xid = FoundingTransactionIdField(
        null=True,
        editable=False,
    )
    founding_authority_basis = models.ForeignKey(
        AuthorityBasis,
        on_delete=models.PROTECT,
        related_name="founded_living_organisms",
        null=True,
        blank=True,
    )
    founder_identity = models.ForeignKey(
        Identity,
        on_delete=models.PROTECT,
        related_name="founded_living_organisms",
        null=True,
        blank=True,
    )
    # S015 0021: recorded head (aggregate 1) and the root discriminator (U21g-18), shipping FALSE-only (D-39).
    head_event = models.OneToOneField(
        "LivingOrganismEvent",
        on_delete=models.PROTECT,
        related_name="+",
        null=True,
        blank=True,
    )
    platform_root = models.BooleanField(default=False, editable=False)

    class Meta:
        constraints = [
            *_s015_cache_anchor_constraints(
                "livingorganism",
                ["FOUNDING_PENDING", "ACTIVE", "RESTRICTED_CONTINUITY", "DORMANT", "CLOSED"],
            ),
            models.UniqueConstraint(
                fields=["platform_root"],
                condition=Q(platform_root=True),
                name="s015_platform_root_singleton_uniq",
            ),
            # 0062 replaces the false-only check with transaction-bound GENESIS
            # designation and completion guards. The singleton remains above.
        ]


class Circle(_S015ImmutableAnchor):
    class State(models.TextChoices):
        DORMANT = "DORMANT"
        ELIGIBLE = "ELIGIBLE"
        ACTIVE = "ACTIVE"
        SUSPENDED = "SUSPENDED"
        CLOSED = "CLOSED"

    S015_IMMUTABLE_FIELDS = ("circle_uuid", "parent_organism_id", "kind")

    circle_uuid = models.UUIDField(default=uuid.uuid4, editable=False, unique=True)
    kind = models.CharField(
        max_length=16,
        default="GENERIC",
        db_default="GENERIC",
        choices=[
            ("GENERIC", "Generic"),
            ("GOVERNANCE", "Governance"),
            ("APPLICATION", "Application"),
            ("FINANCE", "Finance"),
            ("OPERATIONS", "Operations"),
        ],
    )
    parent_organism = models.ForeignKey(
        LivingOrganism,
        on_delete=models.PROTECT,
        related_name="circles",
    )
    state = models.CharField(max_length=16, choices=State.choices)
    created_at = ClockDateTimeField(auto_now_add=True)
    current_state_effective_at = models.DateTimeField()
    state_known_at = models.DateTimeField()
    state_source_event_set_fingerprint = models.CharField(max_length=71)
    founding_reference = models.CharField(max_length=255)
    head_event = models.OneToOneField(
        "CircleStateEvent",
        on_delete=models.PROTECT,
        related_name="+",
        null=True,
        blank=True,
    )

    class Meta:
        # Migration 0061 qualifies entry to ACTIVE on the Circle chain before the cache can reflect it.
        constraints = _s015_cache_anchor_constraints("circle", ["DORMANT", "ELIGIBLE", "ACTIVE", "SUSPENDED", "CLOSED"]) + [
            models.CheckConstraint(
                condition=models.Q(kind__in=("GENERIC", "GOVERNANCE", "APPLICATION", "FINANCE", "OPERATIONS")),
                name="sbg_circle_kind_vocab_ck",
            ),
            models.UniqueConstraint(
                fields=("parent_organism",),
                condition=models.Q(kind="GOVERNANCE"),
                name="s015_circle_one_governance_uidx",
            ),
        ]


class OrganismMembership(_S015ImmutableAnchor):
    class State(models.TextChoices):
        PROPOSED = "PROPOSED"
        ACTIVE = "ACTIVE"
        PROBATIONARY = "PROBATIONARY"
        RESTRICTED = "RESTRICTED"
        SUSPENDED = "SUSPENDED"
        ENDED = "ENDED"
        PRIVACY_TRANSFORMED = "PRIVACY_TRANSFORMED"

    S015_IMMUTABLE_FIELDS = (
        "membership_uuid",
        "identity_id",
        "living_organism_id",
    )

    membership_uuid = models.UUIDField(default=uuid.uuid4, editable=False, unique=True)
    identity = models.ForeignKey(
        Identity,
        on_delete=models.PROTECT,
        related_name="organism_memberships",
    )
    living_organism = models.ForeignKey(
        LivingOrganism,
        on_delete=models.PROTECT,
        related_name="memberships",
    )
    state = models.CharField(max_length=19, choices=State.choices)
    created_at = ClockDateTimeField(auto_now_add=True)
    current_state_effective_at = models.DateTimeField()
    state_known_at = models.DateTimeField()
    state_source_event_set_fingerprint = models.CharField(max_length=71)
    head_transition = models.OneToOneField(
        "OrganismMembershipTransition",
        on_delete=models.PROTECT,
        related_name="+",
        null=True,
        blank=True,
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("identity", "living_organism"),
                name="s015_identity_organism_membership_uniq",
            ),
            *_s015_cache_anchor_constraints(
                "organismmembership",
                ["PROPOSED", "ACTIVE", "PROBATIONARY", "RESTRICTED", "SUSPENDED", "ENDED", "PRIVACY_TRANSFORMED"],
            ),
        ]


class OrganismRoleDefinition(_S015ImmutableAnchor):
    """Store one version of what an office is, separately from who holds it.
    
    The offices workstream (SR) adds its kind, nomination rules, constitutional
    citations and attribution. Old rows may have empty new fields; migration 0051
    requires the new fields for later organisation-scoped inserts. Database guards
    control amendment, retirement and citations. This model does not grant authority
    or appoint a person. An office code is its stable internal identifier, not its display label."""
    class Scope(models.TextChoices):
        LIVING_ORGANISM = "LIVING_ORGANISM"
        CIRCLE = "CIRCLE"

    # SR (migration 0051): the HD-EG-2 classification, the constitutional
    # relationships and the attribution of every LO-scoped definition version.
    # Nullable at install for the rows founding wrote before SR; the insert
    # guard sr_00_definition_insert requires them on every LO-scoped row written
    # after it. Written only by _write_definition_version (the one writer).
    class Kind(models.TextChoices):
        """Distinguish the founding Coordinator, a constitutional board office and a custom role. These labels do not by themselves grant anyone permission."""
        COORDINATOR = "COORDINATOR"
        BOARD_OFFICE = "BOARD_OFFICE"
        CUSTOM = "CUSTOM"

    class AppointingAuthority(models.TextChoices):
        """Name the recorded category of appointing body. Selecting a category records content; it does not establish that a particular appointment is authorised."""
        LO_COORDINATOR_BODY = "LO_COORDINATOR_BODY"
        NAMED_BODY = "NAMED_BODY"

    class NominationBasis(models.TextChoices):
        """Record whether the nomination rule comes from the constitution, its silence, or a custom role. Later authority checks interpret that recorded basis."""
        CONSTITUTION = "CONSTITUTION"
        SILENT = "SILENT"
        CUSTOM = "CUSTOM"

    class NominationPolicy(models.TextChoices):
        """Name nomination routes: A permits member nominations, B requires an effective Coordinator, and C permits self-proposal or an effective Coordinator. UNSUPPORTED records an unimplemented route; it is not permission to use another route."""
        A = "A"
        B = "B"
        C = "C"
        UNSUPPORTED = "UNSUPPORTED"

    role_uuid = models.UUIDField(default=uuid.uuid4, editable=False, unique=True)
    living_organism = models.ForeignKey(
        LivingOrganism,
        on_delete=models.PROTECT,
        related_name="role_definitions",
    )
    code = models.CharField(max_length=48)
    scope = models.CharField(max_length=20, choices=Scope.choices)
    definition_version = models.PositiveIntegerField()
    active = models.BooleanField(default=True)
    created_at = ClockDateTimeField(auto_now_add=True)
    kind = models.CharField(max_length=12, choices=Kind.choices, null=True, blank=True)
    appointing_authority = models.CharField(
        max_length=20, choices=AppointingAuthority.choices, null=True, blank=True
    )
    appointing_body_reference = models.TextField(null=True, blank=True)
    alternative_route_reference = models.TextField(null=True, blank=True)
    nomination_basis = models.CharField(
        max_length=12, choices=NominationBasis.choices, null=True, blank=True
    )
    nomination_policy = models.CharField(
        max_length=11, choices=NominationPolicy.choices, null=True, blank=True
    )
    nomination_dependency = models.TextField(null=True, blank=True)
    participation_required = models.BooleanField(null=True, blank=True)
    ex_officio_seat_reference = models.TextField(null=True, blank=True)
    supersedes = models.ForeignKey(
        "self",
        on_delete=models.PROTECT,
        related_name="superseded_by",
        null=True,
        blank=True,
    )
    enterer = models.ForeignKey(
        Identity,
        on_delete=models.PROTECT,
        related_name="entered_role_definitions",
        null=True,
        blank=True,
    )
    enterer_access_epoch = models.BigIntegerField(null=True, blank=True)
    authority_decision_reference = models.CharField(max_length=71, null=True, blank=True)
    occurred_at = models.DateTimeField(null=True, blank=True)
    effective_at = models.DateTimeField(null=True, blank=True)
    received_at = models.DateTimeField(null=True, blank=True)
    recorded_at = models.DateTimeField(null=True, blank=True, editable=False)
    retired_by_decision_reference = models.CharField(max_length=71, null=True, blank=True)
    retired_effective_at = models.DateTimeField(null=True, blank=True)
    retired_received_at = models.DateTimeField(null=True, blank=True)
    retired_recorded_at = models.DateTimeField(null=True, blank=True, editable=False)
    retirement_reason = models.TextField(null=True, blank=True)

    # The five installed immutable fields plus SR's content and attribution
    # columns (v0.7 section C: immutable after insert except the retirement
    # transition, which the writer records by QuerySet.update under
    # sr_10_definition_update). `active` and the retirement columns are not
    # listed: deactivation is the one permitted change.
    S015_IMMUTABLE_FIELDS = (
        "role_uuid",
        "living_organism_id",
        "code",
        "scope",
        "definition_version",
        "kind",
        "appointing_authority",
        "appointing_body_reference",
        "alternative_route_reference",
        "nomination_basis",
        "nomination_policy",
        "nomination_dependency",
        "participation_required",
        "ex_officio_seat_reference",
        "supersedes_id",
        "enterer_id",
        "enterer_access_epoch",
        "authority_decision_reference",
        "occurred_at",
        "effective_at",
        "received_at",
    )

    @property
    def office_label(self):
        if self.code == "COORDINATOR":
            return "Circle Coordinator" if self.scope == self.Scope.CIRCLE else "Organisation Coordinator"
        return self.code

    def clean(self):
        if (
            self.code.startswith("INTEVIA_")
            and self.living_organism_id is not None
            and not self.living_organism.platform_root
        ):
            raise ValidationError(
                "only the platform root may define INTEVIA_ role codes"
            )

    class Meta:
        """Declare definition identity and closed-value constraints for the offices fields. Database triggers add the decision, history and citation checks; these declarations alone are not complete authority enforcement."""
        constraints = [
            models.UniqueConstraint(
                fields=("living_organism", "code", "scope", "definition_version"),
                condition=Q(code="COORDINATOR"),
                name="s015_role_definition_version_uniq",
            ),
            models.UniqueConstraint(
                fields=("living_organism", "code", "scope"),
                condition=Q(code="COORDINATOR", active=True),
                name="s015_0021_role_active_uniq",
            ),
            models.UniqueConstraint(
                fields=("living_organism", "code", "definition_version"),
                condition=~Q(code="COORDINATOR"),
                name="cir_other_role_version_uniq",
            ),
            models.UniqueConstraint(
                fields=("living_organism", "code"),
                condition=Q(active=True) & ~Q(code="COORDINATOR"),
                name="cir_other_role_active_uniq",
            ),
            # closed domain on scope (specification §6.1 item 8; constraint addition permitted under U21g-4)
            models.CheckConstraint(
                condition=Q(scope__in=["LIVING_ORGANISM", "CIRCLE"]),
                name="s015_0021_role_scope_domain_ck",
            ),
            # SR (0051): the closed domains of v0.7 section D.1, null allowed for pre-SR rows
            models.CheckConstraint(
                condition=Q(kind__isnull=True) | Q(kind__in=["COORDINATOR", "BOARD_OFFICE", "CUSTOM"]),
                name="sr_definition_kind_domain_ck",
            ),
            models.CheckConstraint(
                condition=(
                    Q(appointing_authority__isnull=True)
                    | Q(appointing_authority__in=["LO_COORDINATOR_BODY", "NAMED_BODY"])
                ),
                name="sr_definition_appointing_authority_domain_ck",
            ),
            models.CheckConstraint(
                condition=(
                    Q(nomination_basis__isnull=True)
                    | Q(nomination_basis__in=["CONSTITUTION", "SILENT", "CUSTOM"])
                ),
                name="sr_definition_nomination_basis_domain_ck",
            ),
            models.CheckConstraint(
                condition=(
                    Q(nomination_policy__isnull=True)
                    | Q(nomination_policy__in=["A", "B", "C", "UNSUPPORTED"])
                ),
                name="sr_definition_nomination_policy_domain_ck",
            ),
            models.CheckConstraint(
                condition=(
                    Q(authority_decision_reference__isnull=True)
                    | Q(authority_decision_reference__regex=r"^s015d1:[0-9a-f]{64}$")
                ),
                name="sr_definition_decision_ref_shape_ck",
            ),
            models.CheckConstraint(
                condition=(
                    Q(retired_by_decision_reference__isnull=True)
                    | Q(retired_by_decision_reference__regex=r"^s015d1:[0-9a-f]{64}$")
                ),
                name="sr_definition_retired_ref_shape_ck",
            ),
        ]


class OrganismRoleDefinitionProvision(_S015AppendOnly):
    """Record one constitutional citation for one office-definition version.
    
    The offices workstream (SR), migration 0051, requires citations to be added
    with their definition and never edited or removed. The database sets record
    time and checks the exact required relationship set at transaction completion.
    A stored citation is not proof that the cited law is currently in force."""

    class Relationship(models.TextChoices):
        """Name what a constitutional citation supports: the office itself, appointing or nomination arrangements, required participation, an alternative route, or a seat carried by the office. These are recorded relationships, not independent grants of authority."""
        OFFICE_BASIS = "OFFICE_BASIS"
        APPOINTING_AUTHORITY = "APPOINTING_AUTHORITY"
        ALTERNATIVE_ROUTE = "ALTERNATIVE_ROUTE"
        NOMINATION_ROUTE = "NOMINATION_ROUTE"
        PARTICIPATION_REQUIRED = "PARTICIPATION_REQUIRED"
        EX_OFFICIO_SEAT = "EX_OFFICIO_SEAT"

    provision_uuid = models.UUIDField(default=uuid.uuid4, editable=False, unique=True)
    definition = models.ForeignKey(
        OrganismRoleDefinition,
        on_delete=models.PROTECT,
        related_name="provisions",
    )
    relationship = models.CharField(max_length=24, choices=Relationship.choices)
    provision_reference = models.TextField()
    provision_version = models.TextField()
    recorded_at = models.DateTimeField(null=True, blank=True, editable=False)

    class Meta:
        """Allow one citation per relationship per definition version and only the listed relationship names. The deferred database guard also checks which relationships the definition requires."""
        constraints = [
            models.UniqueConstraint(
                fields=("definition", "relationship"),
                name="sr_provision_relationship_uniq",
            ),
            models.CheckConstraint(
                condition=Q(
                    relationship__in=[
                        "OFFICE_BASIS",
                        "APPOINTING_AUTHORITY",
                        "ALTERNATIVE_ROUTE",
                        "NOMINATION_ROUTE",
                        "PARTICIPATION_REQUIRED",
                        "EX_OFFICIO_SEAT",
                    ]
                ),
                name="sr_provision_relationship_domain_ck",
            ),
        ]


class ContextualRoleAssignment(_S015ImmutableAnchor):
    class State(models.TextChoices):
        PROPOSED = "PROPOSED"
        ACTIVE = "ACTIVE"
        PROBATIONARY = "PROBATIONARY"
        SUSPENDED = "SUSPENDED"
        ENDED = "ENDED"
        PRIVACY_TRANSFORMED = "PRIVACY_TRANSFORMED"

    S015_IMMUTABLE_FIELDS = (
        "assignment_uuid",
        "membership_id",
        "role_definition_id",
        "circle_id",
    )

    assignment_uuid = models.UUIDField(default=uuid.uuid4, editable=False, unique=True)
    membership = models.ForeignKey(
        OrganismMembership,
        on_delete=models.PROTECT,
        related_name="contextual_role_assignments",
    )
    role_definition = models.ForeignKey(
        OrganismRoleDefinition,
        on_delete=models.PROTECT,
        related_name="assignments",
    )
    circle = models.ForeignKey(
        Circle,
        on_delete=models.PROTECT,
        related_name="role_assignments",
        null=True,
        blank=True,
    )
    state = models.CharField(max_length=19, choices=State.choices)
    created_at = ClockDateTimeField(auto_now_add=True)
    current_state_effective_at = models.DateTimeField()
    state_known_at = models.DateTimeField()
    state_source_event_set_fingerprint = models.CharField(max_length=71)
    head_state_event = models.OneToOneField(
        "ContextualRoleAssignmentStateEvent",
        on_delete=models.PROTECT,
        related_name="+",
        null=True,
        blank=True,
    )

    class Meta:
        constraints = _s015_cache_anchor_constraints(
            "contextualroleassignment",
            ["PROPOSED", "ACTIVE", "PROBATIONARY", "SUSPENDED", "ENDED", "PRIVACY_TRANSFORMED"],
        )

    def clean(self):
        if (
            self.membership_id is not None
            and self.role_definition_id is not None
            and self.membership.living_organism_id
            != self.role_definition.living_organism_id
        ):
            raise ValidationError("role definition and membership must share an organism")
        if (
            self.circle_id is not None
            and self.circle.parent_organism_id != self.membership.living_organism_id
        ):
            raise ValidationError("circle and membership must share an organism")


class EmergencyAuthorityEnvelope(_S015ImmutableAnchor):
    S015_IMMUTABLE_FIELDS = (
        "envelope_uuid",
        "beneficiary_id",
        "authority_principal_id",
        "derivation_root_principal_id",
        "qualifying_constitutional_grant_id",
        "permitted_command_set",
        "target_scope_set",
        "proportionality_bounds",
        "hard_expiry",
    )

    envelope_uuid = models.UUIDField(default=uuid.uuid4, editable=False, unique=True)
    beneficiary = models.ForeignKey(
        Identity,
        on_delete=models.PROTECT,
        related_name="emergency_authority_envelopes",
    )
    authority_principal = models.ForeignKey(
        AuthorityPrincipal,
        on_delete=models.PROTECT,
        related_name="emergency_authority_envelopes",
    )
    derivation_root_principal = models.ForeignKey(
        AuthorityPrincipal,
        on_delete=models.PROTECT,
        related_name="rooted_emergency_authority_envelopes",
    )
    qualifying_constitutional_grant = models.ForeignKey(
        GovernedDetermination,
        on_delete=models.PROTECT,
        related_name="qualified_emergency_authority_envelopes",
    )
    permitted_command_set = models.JSONField()
    target_scope_set = models.JSONField()
    proportionality_bounds = models.JSONField()
    hard_expiry = models.DateTimeField()
    recorded_at = ClockDateTimeField(auto_now_add=True)


class GovernedVisibilityGrant(_S015ImmutableAnchor):
    S015_IMMUTABLE_FIELDS = (
        "grant_uuid",
        "subject_type",
        "subject_id",
        "audience_type",
        "audience_id",
        "capacity_binding",
        "fields_permitted",
        "purpose_reference",
        "granting_authority_id",
        "expiry",
        "lineage_reference",
    )

    grant_uuid = models.UUIDField(default=uuid.uuid4, editable=False, unique=True)
    subject_type = models.CharField(max_length=48)
    subject_id = models.UUIDField()
    audience_type = models.CharField(max_length=48)
    audience_id = models.UUIDField()
    capacity_binding = models.CharField(max_length=255)
    fields_permitted = models.JSONField()
    purpose_reference = models.CharField(max_length=255)
    granting_authority = models.ForeignKey(
        AuthorityBasis,
        on_delete=models.PROTECT,
        related_name="visibility_grants",
    )
    expiry = models.DateTimeField()
    lineage_reference = models.CharField(max_length=71, unique=True)
    recorded_at = ClockDateTimeField(auto_now_add=True)
    head_state_event = models.OneToOneField(
        "VisibilityGrantStateEvent",
        on_delete=models.PROTECT,
        related_name="+",
        null=True,
        blank=True,
    )


class IntakeEntry(models.TextChoices):
    """Name the kinds of request the durable intake can record.
    
    The offices workstream adds RECORD_ROLE_DEFINITION for creating, amending or
    retiring an office definition; chunk C3 activates its command route. Presence
    in this list alone does not activate a route or grant authority to use it."""
    FOUND_LIVING_ORGANISM = "FOUND_LIVING_ORGANISM", "Found living organism"
    ADVANCE_PHASE = "ADVANCE_PHASE", "Advance phase"
    BIRTHING = "BIRTHING", "Birthing"
    ADOPT_GOVERNING_INSTRUMENT = "ADOPT_GOVERNING_INSTRUMENT", "Adopt governing instrument"
    CREATE_GOVERNANCE_CIRCLE = "CREATE_GOVERNANCE_CIRCLE", "Create governance circle"
    REQUEST_GOVERNANCE_SEAT = "REQUEST_GOVERNANCE_SEAT", "Request governance seat"
    DECIDE_GOVERNANCE_SEAT = "DECIDE_GOVERNANCE_SEAT", "Decide governance seat"
    DECIDE_GOVERNANCE_SEAT_COMPOUND = (
        "DECIDE_GOVERNANCE_SEAT_COMPOUND",
        "Decide governance seat (compound)",
    )
    SEAT_GOVERNANCE_CIRCLE = "SEAT_GOVERNANCE_CIRCLE", "Seat governance circle"
    SUBMIT_APPLICATION = "SUBMIT_APPLICATION", "Submit application"
    WITHDRAW_APPLICATION = "WITHDRAW_APPLICATION", "Withdraw application"
    CLAIM_APPLICATION = "CLAIM_APPLICATION", "Claim application"
    REASSIGN_APPLICATION = "REASSIGN_APPLICATION", "Reassign application"
    DECIDE_APPLICATION = "DECIDE_APPLICATION", "Decide application"
    SAVE_GATEWAY_DRAFT = "SAVE_GATEWAY_DRAFT", "Save gateway draft"
    EFFECT_GATEWAY_VERSION = "EFFECT_GATEWAY_VERSION", "Effect gateway version"
    OPEN_MEMBERSHIP = "OPEN_MEMBERSHIP", "Open membership"
    TRANSITION_MEMBERSHIP = "TRANSITION_MEMBERSHIP", "Transition membership"
    PROPOSE_ASSIGNMENT = "PROPOSE_ASSIGNMENT", "Propose assignment"
    TRANSITION_ASSIGNMENT = "TRANSITION_ASSIGNMENT", "Transition assignment"
    RECORD_OFFICE_CONSENT = "RECORD_OFFICE_CONSENT", "Record office consent"
    ACTIVATE_BETA = "ACTIVATE_BETA", "Activate beta"
    # SR (0051): the definition act's entry. Admitted (ENTRY_ACTIONS, ACTIVE_ENTRIES,
    # intake_shape) from chunk C3; until then the entry exists in the enum and the
    # intake CHECK only.
    RECORD_ROLE_DEFINITION = "RECORD_ROLE_DEFINITION", "Record role definition"
    TRANSITION_MEMBERSHIP_CONDITION = "TRANSITION_MEMBERSHIP_CONDITION", "Transition membership condition"
    ADOPT_LAW = "ADOPT_LAW", "Adopt law"


_H100_COMPOUND_ENTRIES = (
    IntakeEntry.DECIDE_GOVERNANCE_SEAT_COMPOUND,
    IntakeEntry.SEAT_GOVERNANCE_CIRCLE,
)


class CommandIntake(_S015AppendOnly):
    """Append-only binding between one admitted request and its database time."""

    actor = models.ForeignKey(
        Identity,
        on_delete=models.PROTECT,
        related_name="command_intakes",
    )
    actor_identity_id = models.UUIDField()
    actor_access_epoch = models.BigIntegerField()
    entry = models.CharField(max_length=40, choices=IntakeEntry.choices)
    action = models.CharField(max_length=64)
    idempotency_key = models.CharField(max_length=120)
    request_reference = models.CharField(max_length=128)
    request_fingerprint = models.CharField(max_length=64)
    fingerprint_schema = models.CharField(max_length=32)
    target_organism_id = models.UUIDField(null=True, blank=True)
    received_at = models.DateTimeField(editable=False)

    class Meta:
        db_table = "core_commandintake"
        constraints = [
            models.UniqueConstraint(
                fields=("actor", "action", "idempotency_key"),
                name="h100_intake_actor_action_key_uniq",
            ),
            models.CheckConstraint(
                condition=Q(entry__in=[entry.value for entry in IntakeEntry]),
                name="h100_intake_entry_valid",
            ),
            models.CheckConstraint(
                condition=Q(request_fingerprint__regex=r"^[0-9a-f]{64}$"),
                name="h100_intake_fingerprint_valid",
            ),
            models.CheckConstraint(
                condition=Q(actor_access_epoch__gte=0),
                name="h100_intake_epoch_nonnegative",
            ),
            models.CheckConstraint(
                condition=(
                    Q(entry__in=[entry.value for entry in _H100_COMPOUND_ENTRIES])
                    & Q(target_organism_id__isnull=False)
                )
                | (
                    ~Q(entry__in=[entry.value for entry in _H100_COMPOUND_ENTRIES])
                    & Q(target_organism_id__isnull=True)
                ),
                name="h100_intake_compound_target_match",
            ),
        ]


class OrganismCommandReceipt(_S015AppendOnly):
    receipt_uuid = models.UUIDField(default=uuid.uuid4, editable=False, unique=True)
    actor = models.ForeignKey(
        Identity,
        on_delete=models.PROTECT,
        related_name="organism_command_receipts",
    )
    action = models.CharField(max_length=64)
    idempotency_key = models.CharField(max_length=120)
    request_reference = models.CharField(max_length=128)
    payload_fingerprint = models.CharField(max_length=64)
    authority_decision_reference = models.CharField(max_length=71)
    lineage_reference = models.CharField(max_length=71, unique=True)
    result_payload = models.JSONField()
    completed_at = ClockDateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("actor", "action", "idempotency_key"),
                name="s015_command_receipt_idem_uniq",
            ),
        ]


class LOApplicationGateway(models.Model):
    living_organism = models.OneToOneField(LivingOrganism, on_delete=models.PROTECT, related_name="application_gateway")


class _LOGatewayVersion(models.Model):
    version_uuid = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    living_organism = models.ForeignKey(LivingOrganism, on_delete=models.PROTECT, related_name="+")
    actor = models.ForeignKey(Identity, on_delete=models.PROTECT, related_name="+")
    enterer = models.ForeignKey(Identity, on_delete=models.PROTECT, related_name="+")
    occurred_at = models.DateTimeField()
    effective_at = models.DateTimeField()
    received_at = models.DateTimeField()
    recorded_at = models.DateTimeField(null=True, editable=False)

    class Meta:
        abstract = True


class LOApplicationSettingsVersion(_LOGatewayVersion):
    supersedes = models.ForeignKey("self", on_delete=models.PROTECT, related_name="+", null=True, blank=True)
    applications_open = models.BooleanField(null=True, blank=True)
    directory_listed = models.BooleanField(default=False, db_default=False)
    claim_period_days = models.SmallIntegerField(null=True, blank=True)
    claim_period_decision = models.CharField(max_length=71, null=True, blank=True, unique=True, editable=False)
    automatic_acceptance = models.BooleanField(null=True, blank=True)
    processing_responsibility = models.CharField(max_length=18, null=True, blank=True)
    entitlement_choice = models.CharField(max_length=24, null=True, blank=True)
    entitlement_election_route = models.CharField(max_length=24, null=True, blank=True)
    entitlement_policy_version = models.PositiveIntegerField(null=True, blank=True)
    entitlement_policy_text_sha256 = models.CharField(max_length=64, null=True, blank=True)
    entitlement_authority_source = models.CharField(max_length=255, null=True, blank=True)
    entitlement_authority_version = models.CharField(max_length=32, null=True, blank=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=(
                    models.Q(
                        entitlement_choice__isnull=True,
                        entitlement_election_route__isnull=True,
                        entitlement_policy_version__isnull=True,
                        entitlement_policy_text_sha256__isnull=True,
                        entitlement_authority_source__isnull=True,
                        entitlement_authority_version__isnull=True,
                    )
                    | models.Q(
                        entitlement_choice__isnull=False,
                        entitlement_election_route__isnull=False,
                        entitlement_policy_version__isnull=False,
                        entitlement_policy_text_sha256__isnull=False,
                        entitlement_authority_source__isnull=False,
                        entitlement_authority_version__isnull=False,
                        entitlement_choice__in=("FREE", "COMPLIMENTARY_BETA"),
                        entitlement_election_route__in=("BIRTHING", "POST_BIRTHING"),
                        entitlement_policy_version__gt=0,
                        entitlement_policy_text_sha256__regex=r"^[0-9a-f]{64}$",
                    )
                    & ~models.Func("entitlement_authority_source", function="public.text_is_blank",
                                   output_field=models.BooleanField())
                    & ~models.Func("entitlement_authority_version", function="public.text_is_blank",
                                   output_field=models.BooleanField())
                ),
                name="se_entitlement_election_shape_ck",
            ),
            models.CheckConstraint(
                condition=(models.Q(directory_listed=False) | models.Q(
                    entitlement_choice__isnull=True, entitlement_election_route__isnull=True,
                    applications_open__isnull=False)),
                name="application_listing_requires_open_or_closed_choice_ck",
            ),
            models.CheckConstraint(
                condition=models.Q(claim_period_days__isnull=True) | models.Q(claim_period_days__range=(1, 27)),
                name="application_claim_period_days_ck",
            ),
        ]


class LOApplicationQuestionVersion(_LOGatewayVersion):
    supersedes = models.ForeignKey("self", on_delete=models.PROTECT, related_name="+", null=True, blank=True)
    question_text = models.CharField(max_length=255)
    answer_format = models.CharField(max_length=18, null=True, blank=True)
    options = models.JSONField(null=True, blank=True)


class LOGovernanceConfigurationVersion(_LOGatewayVersion):
    class NominationPolicy(models.TextChoices):
        MEMBER_NOMINATIONS = "A", "Member nominations"
        COORDINATOR_NOMINATIONS = "B", "Coordinator nominations"
        VOLUNTEERING_AND_RECRUITMENT = "C", "Volunteering and recruitment"

    supersedes = models.ForeignKey("self", on_delete=models.PROTECT, related_name="+", null=True, blank=True)
    cq_active = models.BooleanField(null=True, blank=True)
    governance_enabled = models.BooleanField(null=True, blank=True)
    inherit_portal_cq_settings = models.BooleanField(null=True, blank=True)
    require_cq_to_change_lo_settings = models.BooleanField(null=True, blank=True)
    require_cq_to_change_application_question = models.BooleanField(null=True, blank=True)
    coordinator_nomination_policy = models.CharField(
        max_length=1,
        choices=NominationPolicy.choices,
        null=True,
        blank=True,
    )
    role_suspension_enabled = models.BooleanField(null=True, blank=True)
    suspension_tolls_term = models.CharField(
        max_length=3,
        choices=[("YES", "Yes"), ("NO", "No")],
        null=True,
        blank=True,
    )


class Application(_S015AppendOnly):
    application_uuid = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    applicant = models.ForeignKey(Identity, on_delete=models.PROTECT, related_name="organism_applications")
    living_organism = models.ForeignKey(LivingOrganism, on_delete=models.PROTECT, related_name="applications")
    predecessor_reference = models.ForeignKey("self", on_delete=models.PROTECT, null=True, blank=True)
    actor = models.ForeignKey(Identity, on_delete=models.PROTECT, related_name="submitted_organism_applications")
    enterer = models.ForeignKey(Identity, on_delete=models.PROTECT, related_name="entered_organism_applications")
    authority_decision_reference = models.CharField(max_length=71)
    authority_reference = models.CharField(max_length=255)
    actor_access_epoch = models.PositiveBigIntegerField()
    settings_version = models.ForeignKey(LOApplicationSettingsVersion, on_delete=models.PROTECT, related_name="applications")
    question_version = models.ForeignKey(LOApplicationQuestionVersion, on_delete=models.PROTECT, related_name="applications")
    answer = models.TextField()
    occurred_at = models.DateTimeField()
    effective_at = models.DateTimeField()
    received_at = models.DateTimeField()
    recorded_at = models.DateTimeField(null=True, editable=False)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(authority_decision_reference__regex=r"^s015d1:[0-9a-f]{64}$"),
                name="s3fu_application_decision_shape_ck",
            ),
        ]


class CSAAssignment(_S015AppendOnly):
    lifecycle_finding = models.ForeignKey(GovernedDetermination, null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    assignment_uuid = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    application = models.ForeignKey(Application, on_delete=models.PROTECT, related_name="csa_assignments")
    replaces = models.OneToOneField("self", on_delete=models.PROTECT, null=True, blank=True, related_name="replacement")
    assignee_membership = models.ForeignKey(OrganismMembership, on_delete=models.PROTECT)
    assignee_office = models.ForeignKey(ContextualRoleAssignment, on_delete=models.PROTECT)
    actor = models.ForeignKey(Identity, on_delete=models.PROTECT, related_name="claimed_csa_assignments")
    enterer = models.ForeignKey(Identity, on_delete=models.PROTECT, related_name="entered_csa_assignments")
    completion_due_at = models.DateTimeField()
    claim_period_entitled = models.BooleanField(null=True, editable=False)
    claim_period_at = models.DateTimeField(null=True, editable=False)
    claim_period_settings_uuid = models.UUIDField(null=True, editable=False)
    claim_period_days = models.SmallIntegerField(null=True, editable=False)
    completion_due_source = models.CharField(max_length=32, null=True, editable=False)
    occurred_at = models.DateTimeField()
    effective_at = models.DateTimeField()
    received_at = models.DateTimeField()
    recorded_at = models.DateTimeField(null=True, editable=False)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=(
                    models.Q(claim_period_days__isnull=True, claim_period_settings_uuid__isnull=True,
                             claim_period_at__isnull=True, claim_period_entitled__isnull=True, completion_due_source__isnull=True)
                    | (models.Q(claim_period_days__isnull=False, claim_period_days__range=(1, 27),
                                claim_period_settings_uuid__isnull=False, claim_period_at__isnull=False,
                                claim_period_entitled__isnull=False, completion_due_source__isnull=False)
                       & (models.Q(completion_due_source="ORGANISATION_SETTING", claim_period_entitled=True)
                          | models.Q(completion_due_source="DEFAULT", claim_period_days=9)))
                ),
                name="application_claim_pin_ck",
            ),
        ]

    def clean_fields(self, exclude=None):
        # The insert trigger alone supplies the deadline. Keep the column NOT NULL.
        if self._state.adding and self.pk is None and self.completion_due_at is None:
            exclude = set(exclude or ()) | {"completion_due_at"}
        return super().clean_fields(exclude=exclude)


class CSAAssignmentEnd(_S015AppendOnly):
    ending_uuid = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    assignment = models.OneToOneField(CSAAssignment, on_delete=models.PROTECT, related_name="ending")
    actor = models.ForeignKey(Identity, on_delete=models.PROTECT, related_name="ended_csa_assignments")
    enterer = models.ForeignKey(Identity, on_delete=models.PROTECT, related_name="entered_csa_assignment_ends")
    occurred_at = models.DateTimeField()
    effective_at = models.DateTimeField()
    received_at = models.DateTimeField()
    recorded_at = models.DateTimeField(null=True, editable=False)


class ApplicationEngagement(_S015AppendOnly):
    class Route(models.TextChoices):
        LO_CQ = "LO_CQ", "LO_CQ"
        LO_CSA = "LO_CSA", "LO_CSA"
        LO_AUTOMATIC = "LO_AUTOMATIC", "LO_AUTOMATIC"
        CIRCLE_CQ = "CIRCLE_CQ", "CIRCLE_CQ"
        CIRCLE_CSA = "CIRCLE_CSA", "CIRCLE_CSA"

    application = models.ForeignKey(Application, on_delete=models.PROTECT, related_name="engagements")
    engagement_ordinal = models.PositiveIntegerField()
    route = models.CharField(max_length=16, choices=Route.choices)
    deciding_party = models.ForeignKey(LivingOrganism, on_delete=models.PROTECT)
    engagement_reference = models.CharField(max_length=255)
    settings_basis = models.CharField(max_length=255)
    basis_reference = models.CharField(max_length=255, null=True, blank=True)
    actor = models.ForeignKey(Identity, on_delete=models.PROTECT, related_name="engaged_organism_applications", null=True, blank=True)
    enterer = models.ForeignKey(Identity, on_delete=models.PROTECT, related_name="entered_application_engagements")
    occurred_at = models.DateTimeField()
    effective_at = models.DateTimeField()
    received_at = models.DateTimeField()
    recorded_at = models.DateTimeField(null=True, editable=False)

    class Meta:
        constraints = [models.UniqueConstraint(fields=("application", "engagement_ordinal"), name="s3_engagement_ordinal_uniq")]


class ApplicationDecision(_S015AppendOnly):
    class Outcome(models.TextChoices):
        ACCEPT = "ACCEPT", "ACCEPT"
        DECLINE = "DECLINE", "DECLINE"

    decision_uuid = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    application = models.OneToOneField(Application, on_delete=models.PROTECT, related_name="decision")
    route = models.CharField(max_length=16, choices=ApplicationEngagement.Route.choices)
    deciding_party = models.ForeignKey(LivingOrganism, on_delete=models.PROTECT)
    outcome = models.CharField(max_length=7, choices=Outcome.choices)
    assignment_reference = models.ForeignKey(CSAAssignment, on_delete=models.PROTECT, null=True, blank=True)
    supporting_result_reference = models.CharField(max_length=255, null=True, blank=True)
    responsible_coordinator = models.ForeignKey(Identity, on_delete=models.PROTECT, null=True, blank=True, related_name="coordinated_application_decisions")
    responsible_capacity = models.CharField(max_length=48, null=True, blank=True)
    qualifying_office = models.ForeignKey(ContextualRoleAssignment, on_delete=models.PROTECT, null=True, blank=True)
    authority_decision_reference = models.CharField(max_length=71)
    authority_reference = models.CharField(max_length=255, null=True, blank=True)
    executor = models.ForeignKey(Identity, on_delete=models.PROTECT, related_name="executed_application_decisions")
    enterer = models.ForeignKey(Identity, on_delete=models.PROTECT, related_name="entered_application_decisions")
    occurred_at = models.DateTimeField()
    effective_at = models.DateTimeField()
    received_at = models.DateTimeField()
    recorded_at = models.DateTimeField(null=True, editable=False)


class ApplicationWithdrawal(_S015AppendOnly):
    application = models.OneToOneField(Application, on_delete=models.PROTECT, related_name="withdrawal")
    actor = models.ForeignKey(Identity, on_delete=models.PROTECT, related_name="withdrawn_organism_applications")
    enterer = models.ForeignKey(Identity, on_delete=models.PROTECT, related_name="entered_application_withdrawals")
    authority_decision_reference = models.CharField(max_length=71)
    authority_reference = models.CharField(max_length=255)
    actor_access_epoch = models.PositiveBigIntegerField()
    occurred_at = models.DateTimeField()
    effective_at = models.DateTimeField()
    received_at = models.DateTimeField()
    recorded_at = models.DateTimeField(null=True, editable=False)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(authority_decision_reference__regex=r"^s015d1:[0-9a-f]{64}$"),
                name="s3fu_withdrawal_decision_shape_ck",
            ),
        ]


class AuthorityDecision(_S015AppendOnly):
    decision_reference = models.CharField(max_length=71, unique=True)
    decision_payload = models.JSONField()
    decision_payload_bytes = models.BinaryField()
    request_kind = models.CharField(max_length=32)
    action = models.CharField(max_length=48)
    command_subtype = models.CharField(max_length=96)
    actor = models.ForeignKey(Identity, on_delete=models.PROTECT, related_name="authority_decisions")
    actor_identity_id = models.UUIDField()
    actor_access_epoch = models.PositiveBigIntegerField()
    actor_credential_pk = models.PositiveBigIntegerField(null=True, blank=True)
    target = models.JSONField()
    target_bytes = models.BinaryField()
    target_fingerprint = models.CharField(max_length=64)
    effective_at = models.DateTimeField()
    evaluated_at = models.DateTimeField()
    authority_reference = models.CharField(max_length=255, null=True, blank=True)
    facts_read = models.JSONField(default=list)
    outcome = models.CharField(max_length=9)
    refusal_code = models.CharField(max_length=48, null=True, blank=True)
    provider_identity = models.CharField(max_length=255)
    provider_version = models.CharField(max_length=64)
    request_reference = models.CharField(max_length=128)
    idempotency_key = models.CharField(max_length=120)
    recorded_at = models.DateTimeField(null=True, editable=False)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(decision_reference__regex=r"^s015d1:[0-9a-f]{64}$"),
                name="s015_authdecision_ref_shape_ck",
            ),
            models.CheckConstraint(
                condition=models.Q(outcome__in=["QUALIFIED", "REFUSED"]),
                name="s015_authdecision_outcome_ck",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(outcome="QUALIFIED", refusal_code__isnull=True)
                    | models.Q(outcome="REFUSED", refusal_code__isnull=False)
                ),
                name="s015_authdecision_refusal_ck",
            ),
        ]


class OfficeAppointmentConsent(_S015AppendOnly):
    class Action(models.TextChoices):
        CONSENT = "CONSENT", "CONSENT"
        DECLINE = "DECLINE", "DECLINE"
        WITHDRAW = "WITHDRAW", "WITHDRAW"

    consent_uuid = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    assignment = models.ForeignKey(
        ContextualRoleAssignment,
        on_delete=models.PROTECT,
        related_name="appointment_consents",
    )
    proposal_event = models.ForeignKey(
        "ContextualRoleAssignmentStateEvent",
        on_delete=models.PROTECT,
        related_name="appointment_consents",
    )
    nominee_membership = models.ForeignKey(
        OrganismMembership,
        on_delete=models.PROTECT,
        related_name="office_appointment_consents",
    )
    action = models.CharField(max_length=8, choices=Action.choices)
    ordinal = models.PositiveIntegerField()
    actor = models.ForeignKey(Identity, on_delete=models.PROTECT, related_name="office_appointment_consents")
    actor_state = models.CharField(max_length=15, default="PARTY", editable=False)
    actor_capacity = models.CharField(max_length=16, default="STANDING", editable=False)
    actor_access_epoch = models.PositiveBigIntegerField()
    enterer = models.ForeignKey(Identity, on_delete=models.PROTECT, related_name="entered_office_appointment_consents")
    authority_decision_reference = models.CharField(max_length=71)
    request_reference = models.CharField(max_length=128)
    idempotency_key = models.CharField(max_length=120)
    occurred_at = models.DateTimeField()
    effective_at = models.DateTimeField()
    received_at = models.DateTimeField()
    recorded_at = models.DateTimeField(null=True, editable=False)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=("assignment", "ordinal"), name="s2b_office_consent_ordinal_uniq"),
            models.UniqueConstraint(fields=("assignment", "idempotency_key"), name="s2b_office_consent_idem_uniq"),
            models.CheckConstraint(
                condition=models.Q(action__in=["CONSENT", "DECLINE", "WITHDRAW"]),
                name="s2b_office_consent_action_ck",
            ),
            models.CheckConstraint(
                condition=models.Q(actor_state="PARTY", actor_capacity="STANDING"),
                name="s2b_office_consent_actor_ck",
            ),
            models.CheckConstraint(
                condition=models.Q(authority_decision_reference__regex=r"^s015d1:[0-9a-f]{64}$"),
                name="s2b_office_consent_decision_ck",
            ),
            models.CheckConstraint(
                condition=models.Q(occurred_at__lte=models.F("received_at")),
                name="s2b_office_consent_occurred_ck",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(recorded_at__isnull=True)
                    | models.Q(received_at__lte=models.F("recorded_at"))
                ),
                name="s2b_office_consent_recorded_ck",
            ),
        ]


class ApplicationDecisionEffect(_S015AppendOnly):
    decision = models.OneToOneField(ApplicationDecision, on_delete=models.PROTECT, related_name="membership_effect")
    transition = models.OneToOneField("OrganismMembershipTransition", on_delete=models.PROTECT, related_name="application_effect")
    occurred_at = models.DateTimeField()
    effective_at = models.DateTimeField()
    received_at = models.DateTimeField()
    recorded_at = models.DateTimeField(null=True, editable=False)


# =====================================================================================
# S015 migration 0021 — the recorded-chain closure contract and the bitemporal fold.
# Specification v0.8 §5.1–§5.4 (requirement); construction per design v0.6 §6–§7.
# Database guardians are the cited enforcement; the Python guards below are defence in depth.
# =====================================================================================


class _S015ChainEvent(_S015AppendOnly):
    """The §6.1 common chain member. The anchor FK is declared per concrete event model."""

    event_uuid = models.UUIDField(default=uuid.uuid4, editable=False, unique=True)
    sequence = models.PositiveIntegerField()
    predecessor_sequence = models.PositiveIntegerField(null=True, blank=True)
    predecessor = models.ForeignKey("self", on_delete=models.PROTECT, related_name="+", null=True, blank=True)
    action = models.CharField(max_length=48)
    actor = models.ForeignKey(Identity, on_delete=models.PROTECT, related_name="+")
    actor_access_epoch = models.PositiveBigIntegerField()
    authority_basis = models.ForeignKey(AuthorityBasis, on_delete=models.PROTECT, related_name="+")
    authority_decision_reference = models.CharField(max_length=71)
    evidence_reference = models.CharField(max_length=255)
    request_reference = models.CharField(max_length=255)
    idempotency_key = models.CharField(max_length=255)
    payload_fingerprint = models.CharField(max_length=64)
    lineage_reference = models.CharField(max_length=71, unique=True)
    temporal_basis_kind = models.CharField(max_length=13, null=True, blank=True)
    temporal_basis_reference = models.CharField(max_length=255, null=True, blank=True)
    occurred_at = models.DateTimeField()
    effective_at = models.DateTimeField()
    received_at = models.DateTimeField()
    # database-assigned by s015_assign_event_record_time(); the ORM sends NULL (shipped founding_insert_xid precedent)
    recorded_at = models.DateTimeField(null=True, editable=False)

    class Meta:
        abstract = True


def _s015_event_constraints(model_name, anchor_field):
    return [
        models.UniqueConstraint(fields=(anchor_field, "sequence"), name=f"s015_0021_{model_name}_anchor_seq_uniq"),
        models.UniqueConstraint(fields=("predecessor",), name=f"s015_0021_{model_name}_pred_uniq"),
        models.UniqueConstraint(fields=("actor", "action", "idempotency_key"), name=f"s015_0021_{model_name}_idem_uniq"),
    ]


# ---- the seven support tables (aggregates 5, 7, 8, 9, 11, 12 and the coverage input) ----


class MembershipCondition(_S015ImmutableAnchor):
    S015_IMMUTABLE_FIELDS = ("condition_uuid", "condition_kind", "subject_membership_id", "mentor_membership_id")

    condition_uuid = models.UUIDField(default=uuid.uuid4, editable=False, unique=True)
    condition_kind = models.CharField(max_length=48)
    subject_membership = models.ForeignKey(OrganismMembership, on_delete=models.PROTECT, related_name="+")
    mentor_membership = models.ForeignKey(OrganismMembership, on_delete=models.PROTECT, related_name="+", null=True, blank=True)
    head_state_event = models.OneToOneField("MembershipConditionStateEvent", on_delete=models.PROTECT, related_name="+", null=True, blank=True)


class DeterminationContestCase(_S015ImmutableAnchor):
    S015_IMMUTABLE_FIELDS = ("case_uuid", "determination_id")

    case_uuid = models.UUIDField(default=uuid.uuid4, editable=False, unique=True)
    determination = models.OneToOneField(GovernedDetermination, on_delete=models.PROTECT, related_name="+")
    head_event = models.OneToOneField("DeterminationContestEvent", on_delete=models.PROTECT, related_name="+", null=True, blank=True)


class EssentialCoverageRequirement(_S015AppendOnly):
    requirement_uuid = models.UUIDField(default=uuid.uuid4, editable=False, unique=True)
    roster_version = models.PositiveIntegerField()
    responsibility_domain_code = models.CharField(max_length=48)
    qualifying_role_code = models.CharField(max_length=48)
    minimum_active_occupants = models.PositiveIntegerField()
    scope = models.CharField(max_length=20)
    effective_from = models.DateTimeField()
    effective_until = models.DateTimeField(null=True, blank=True)
    living_organism = models.ForeignKey(LivingOrganism, on_delete=models.PROTECT, related_name="+")

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("living_organism", "roster_version", "responsibility_domain_code"),
                name="s015_0021_requirement_roster_domain_uniq",
            ),
        ]


class EssentialCoverageCase(_S015ImmutableAnchor):
    S015_IMMUTABLE_FIELDS = ("case_uuid", "living_organism_id")

    case_uuid = models.UUIDField(default=uuid.uuid4, editable=False, unique=True)
    living_organism = models.OneToOneField(LivingOrganism, on_delete=models.PROTECT, related_name="+")
    head_assessment = models.OneToOneField("CoverageAssessment", on_delete=models.PROTECT, related_name="+", null=True, blank=True)


class RestrictedContinuityCase(_S015ImmutableAnchor):
    S015_IMMUTABLE_FIELDS = ("case_uuid", "living_organism_id")

    case_uuid = models.UUIDField(default=uuid.uuid4, editable=False, unique=True)
    living_organism = models.OneToOneField(LivingOrganism, on_delete=models.PROTECT, related_name="+")
    head_event = models.OneToOneField("RestrictedContinuityEvent", on_delete=models.PROTECT, related_name="+", null=True, blank=True)


class GovernedObligationCase(_S015ImmutableAnchor):
    S015_IMMUTABLE_FIELDS = (
        "case_uuid", "asserted_obligation_reference", "affected_scope_reference",
        "responsible_capacities_reference", "operational_escalation_at",
    )

    case_uuid = models.UUIDField(default=uuid.uuid4, editable=False, unique=True)
    asserted_obligation_reference = models.CharField(max_length=255)
    affected_scope_reference = models.CharField(max_length=255)
    responsible_capacities_reference = models.CharField(max_length=255)
    operational_escalation_at = models.DateTimeField()
    # the five-member cache (design §7.11, §9.3) with its coordinates and fingerprint; database-computed after insert
    status_state = models.CharField(max_length=40)
    legal_deadline_status = models.CharField(max_length=24)
    qualified_legal_deadline = models.DateTimeField(null=True, blank=True)
    effective_deadline = models.DateTimeField(null=True, blank=True)
    legal_basis_determination = models.ForeignKey(GovernedDetermination, on_delete=models.PROTECT, related_name="+", null=True, blank=True)
    status_state_at = models.DateTimeField()
    status_known_at = models.DateTimeField()
    status_source_event_set_fingerprint = models.CharField(max_length=71)
    head_state_event = models.OneToOneField("ObligationStateEvent", on_delete=models.PROTECT, related_name="+", null=True, blank=True)


class PlanningClassificationCase(_S015ImmutableAnchor):
    S015_IMMUTABLE_FIELDS = ("case_uuid", "item_identifier")

    case_uuid = models.UUIDField(default=uuid.uuid4, editable=False, unique=True)
    item_identifier = models.CharField(max_length=255, unique=True)
    head_event = models.OneToOneField("PlanningClassificationEvent", on_delete=models.PROTECT, related_name="+", null=True, blank=True)


# ---- the twelve event tables ----


class LivingOrganismEvent(_S015ChainEvent):
    living_organism = models.ForeignKey(LivingOrganism, on_delete=models.PROTECT, related_name="+")
    prior_state = models.CharField(max_length=24, null=True, blank=True, help_text=S015_PRIOR_STATE_HELP)
    resulting_state = models.CharField(max_length=24)

    class Meta:
        constraints = _s015_event_constraints("livingorganismevent", "living_organism")


class CircleStateEvent(_S015ChainEvent):
    circle = models.ForeignKey(Circle, on_delete=models.PROTECT, related_name="+")
    prior_state = models.CharField(max_length=16, null=True, blank=True, help_text=S015_PRIOR_STATE_HELP)
    resulting_state = models.CharField(max_length=16)

    class Meta:
        constraints = _s015_event_constraints("circlestateevent", "circle")


class OrganismMembershipTransition(_S015ChainEvent):
    membership = models.ForeignKey(OrganismMembership, on_delete=models.PROTECT, related_name="+")
    actor = models.ForeignKey(Identity, on_delete=models.PROTECT, related_name="+", null=True, blank=True)
    actor_access_epoch = models.PositiveBigIntegerField(null=True, blank=True)
    prior_state = models.CharField(max_length=19, null=True, blank=True, help_text=S015_PRIOR_STATE_HELP)
    resulting_state = models.CharField(max_length=19)
    reason_class = models.CharField(max_length=48)

    class Meta:
        constraints = _s015_event_constraints("organismmembershiptransition", "membership")


class ContextualRoleAssignmentStateEvent(_S015ChainEvent):
    actor = models.ForeignKey(Identity, on_delete=models.PROTECT, related_name="+", null=True, blank=True)
    actor_access_epoch = models.PositiveBigIntegerField(null=True, blank=True)
    assignment = models.ForeignKey(ContextualRoleAssignment, on_delete=models.PROTECT, related_name="+")
    prior_state = models.CharField(max_length=19, null=True, blank=True, help_text=S015_PRIOR_STATE_HELP)
    resulting_state = models.CharField(max_length=19)

    class Meta:
        constraints = _s015_event_constraints("contextualroleassignmentstateevent", "assignment")


class MembershipConditionStateEvent(_S015ChainEvent):
    condition = models.ForeignKey(MembershipCondition, on_delete=models.PROTECT, related_name="+")
    prior_state = models.CharField(max_length=48, null=True, blank=True, help_text=S015_PRIOR_STATE_HELP)
    resulting_state = models.CharField(max_length=48)

    class Meta:
        constraints = _s015_event_constraints("membershipconditionstateevent", "condition")


class AuthorityInvalidationEvent(_S015ChainEvent):
    basis = models.ForeignKey(AuthorityBasis, on_delete=models.PROTECT, related_name="+")
    prior_state = models.CharField(max_length=64, null=True, blank=True, help_text=S015_PRIOR_STATE_HELP)
    resulting_state = models.CharField(max_length=64)
    kind = models.CharField(max_length=12)

    class Meta:
        constraints = _s015_event_constraints("authorityinvalidationevent", "basis")


class DeterminationContestEvent(_S015ChainEvent):
    case = models.ForeignKey(DeterminationContestCase, on_delete=models.PROTECT, related_name="+")
    prior_state = models.CharField(max_length=64, null=True, blank=True, help_text=S015_PRIOR_STATE_HELP)
    resulting_state = models.CharField(max_length=64)

    class Meta:
        constraints = _s015_event_constraints("determinationcontestevent", "case")


class CoverageAssessment(_S015ChainEvent):
    case = models.ForeignKey(EssentialCoverageCase, on_delete=models.PROTECT, related_name="+")
    prior_state = models.CharField(max_length=11, null=True, blank=True, help_text=S015_PRIOR_STATE_HELP)
    result = models.CharField(max_length=11)
    roster_version = models.PositiveIntegerField()
    evaluated_state_at = models.DateTimeField()
    evaluated_known_at = models.DateTimeField()
    determiner_capacity_reference = models.CharField(max_length=255)

    class Meta:
        constraints = _s015_event_constraints("coverageassessment", "case")


class RestrictedContinuityEvent(_S015ChainEvent):
    case = models.ForeignKey(RestrictedContinuityCase, on_delete=models.PROTECT, related_name="+")
    prior_state = models.CharField(max_length=14, null=True, blank=True, help_text=S015_PRIOR_STATE_HELP)
    resulting_state = models.CharField(max_length=14)
    permitted_measures_reference = models.CharField(max_length=255)
    prohibited_effects_reference = models.CharField(max_length=255)
    triggering_assessment = models.ForeignKey(CoverageAssessment, on_delete=models.PROTECT, related_name="+")
    accountable_actor = models.ForeignKey(Identity, on_delete=models.PROTECT, related_name="+")

    class Meta:
        constraints = _s015_event_constraints("restrictedcontinuityevent", "case")


class VisibilityGrantStateEvent(_S015ChainEvent):
    grant = models.ForeignKey(GovernedVisibilityGrant, on_delete=models.PROTECT, related_name="+")
    prior_state = models.CharField(max_length=10, null=True, blank=True, help_text=S015_PRIOR_STATE_HELP)
    resulting_state = models.CharField(max_length=10)

    class Meta:
        constraints = _s015_event_constraints("visibilitygrantstateevent", "grant")


class ObligationStateEvent(_S015ChainEvent):
    case = models.ForeignKey(GovernedObligationCase, on_delete=models.PROTECT, related_name="+")
    prior_state = models.CharField(max_length=40, null=True, blank=True, help_text=S015_PRIOR_STATE_HELP)
    resulting_state = models.CharField(max_length=40)
    legal_deadline_status = models.CharField(max_length=24)
    qualified_legal_deadline = models.DateTimeField(null=True, blank=True)
    effective_deadline = models.DateTimeField(null=True, blank=True)
    extension_basis_reference = models.CharField(max_length=255, null=True, blank=True)
    escalation_path_reference = models.CharField(max_length=255, null=True, blank=True)
    interim_measures_reference = models.CharField(max_length=255, null=True, blank=True)
    consequences_reference = models.CharField(max_length=255, null=True, blank=True)
    legal_basis_determination = models.ForeignKey(GovernedDetermination, on_delete=models.PROTECT, related_name="+", null=True, blank=True)

    class Meta:
        constraints = _s015_event_constraints("obligationstateevent", "case")


class PlanningClassificationEvent(_S015ChainEvent):
    case = models.ForeignKey(PlanningClassificationCase, on_delete=models.PROTECT, related_name="+")
    prior_state = models.CharField(max_length=20, null=True, blank=True, help_text=S015_PRIOR_STATE_HELP)
    result = models.CharField(max_length=20)
    criterion_reference = models.CharField(max_length=255)

    class Meta:
        constraints = _s015_event_constraints("planningclassificationevent", "case")


class ApplicationLineage(_S015ImmutableAnchor):
    S015_IMMUTABLE_FIELDS = ("lineage_uuid", "application_id")

    lineage_uuid = models.UUIDField(default=uuid.uuid4, editable=False, unique=True)
    application = models.OneToOneField(Application, on_delete=models.PROTECT, related_name="lineage")
    head_event = models.OneToOneField("ApplicationLineageEvent", on_delete=models.PROTECT, related_name="+", null=True, blank=True)


class ApplicationLineageEvent(_S015ChainEvent):
    application_lineage = models.ForeignKey(ApplicationLineage, on_delete=models.PROTECT, related_name="+")
    actor = models.ForeignKey(Identity, on_delete=models.PROTECT, related_name="+", null=True, blank=True)
    actor_access_epoch = models.PositiveBigIntegerField(null=True, blank=True)
    prior_state = models.CharField(max_length=10, null=True, blank=True, help_text=S015_PRIOR_STATE_HELP)
    resulting_state = models.CharField(max_length=10)

    class Meta:
        constraints = _s015_event_constraints("applicationlineageevent", "application_lineage")


class ApplicationNoticeRecipient(_S015AppendOnly):
    event = models.ForeignKey(ApplicationLineageEvent, on_delete=models.PROTECT, related_name="+")
    kind = models.CharField(max_length=16)
    identity = models.ForeignKey(Identity, on_delete=models.PROTECT, related_name="+")
    delivered_at = models.DateTimeField(null=True, editable=False)
    recording_xid = models.BigIntegerField(null=True, editable=False)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=("event", "kind", "identity"), name="application_notice_recipient_uniq"),
            models.CheckConstraint(
                condition=models.Q(kind__in=("NEW_APPLICATION", "OUTCOME", "WITHDRAWAL", "WELCOME", "SUBMITTED")),
                name="application_notice_kind_ck"),
        ]


class ApplicationNoticeDispatch(_S015AppendOnly):
    recipient = models.OneToOneField(ApplicationNoticeRecipient, on_delete=models.PROTECT,
                                     primary_key=True, related_name="dispatch")
    disposition = models.CharField(max_length=9, editable=False)
    recorded_at = models.DateTimeField(editable=False)


class ApplicationNoticePresentation(_S015AppendOnly):
    recipient = models.OneToOneField(ApplicationNoticeRecipient, on_delete=models.PROTECT,
                                     primary_key=True, related_name="presentation")
    shown_at = models.DateTimeField(editable=False)


class PlatformTermsVersion(_S015AppendOnly):
    terms_version_uuid = models.UUIDField(default=uuid.uuid4, editable=False, unique=True)
    version_label = models.CharField(max_length=32)
    text_commitment = models.CharField(max_length=71)
    text_body = models.TextField()
    cited_rulings = models.JSONField(blank=True, default=list)
    published_by_authority_reference = models.CharField(max_length=255)
    is_fixture = models.BooleanField(default=False)
    effective_from = models.DateTimeField()
    effective_until = models.DateTimeField(null=True, blank=True)
    supersedes = models.ForeignKey(
        "self",
        on_delete=models.PROTECT,
        related_name="+",
        null=True,
        blank=True,
    )
    recorded_at = models.DateTimeField(null=True, editable=False)


class PlatformTermsAcceptance(_S015AppendOnly):
    class Kind(models.TextChoices):
        REGISTRATION = "REGISTRATION"
        FOUNDING = "FOUNDING"
        GENESIS = "GENESIS"

    acceptance_uuid = models.UUIDField(default=uuid.uuid4, editable=False, unique=True)
    terms_version = models.ForeignKey(
        PlatformTermsVersion,
        on_delete=models.PROTECT,
        related_name="acceptances",
    )
    acceptance_kind = models.CharField(max_length=12, choices=Kind.choices)
    subject_reference = models.CharField(max_length=255)
    accepted_by_identity = models.ForeignKey(
        Identity,
        on_delete=models.PROTECT,
        related_name="+",
    )
    accepted_by_access_epoch = models.PositiveBigIntegerField()
    accepted_at = models.DateTimeField()
    received_at = models.DateTimeField()
    recorded_at = models.DateTimeField(null=True, editable=False)
    acceptance_commitment = models.CharField(max_length=71)


class RegistrationReceipt(_S015AppendOnly):
    received_at = models.DateTimeField(editable=False)
    transaction_id = models.PositiveBigIntegerField(editable=False)


class LearnerRegistration(_S015AppendOnly):
    class EntryMode(models.TextChoices):
        SELF = "SELF", "Self"
        SUPPORTED = "SUPPORTED", "Supported"

    registration_uuid = models.UUIDField(
        default=uuid.uuid4,
        editable=False,
        unique=True,
    )
    identity = models.OneToOneField(
        Identity,
        on_delete=models.PROTECT,
        related_name="learner_registration",
    )
    actor_access_epoch = models.PositiveBigIntegerField()
    entry_mode = models.CharField(max_length=9, choices=EntryMode.choices)
    enterer_executor = models.CharField(max_length=120)
    authority_reference = models.CharField(max_length=255)
    evidence_reference = models.CharField(max_length=255)
    registration_receipt = models.OneToOneField(
        RegistrationReceipt,
        on_delete=models.PROTECT,
        related_name="learner_registration",
    )
    effective_at = models.DateTimeField()
    received_at = models.DateTimeField()
    recorded_at = models.DateTimeField(null=True, editable=False)
    registration_commitment = models.CharField(
        max_length=71,
        null=True,
        editable=False,
    )


class LOFoundingContentVersion(_S015AppendOnly):
    content_uuid = models.UUIDField(default=uuid.uuid4, editable=False, unique=True)
    living_organism = models.ForeignKey(
        LivingOrganism,
        on_delete=models.PROTECT,
        related_name="founding_content_versions",
    )
    version = models.PositiveIntegerField()
    supersedes = models.ForeignKey(
        "self",
        on_delete=models.PROTECT,
        related_name="+",
        null=True,
        blank=True,
    )
    name = models.CharField(max_length=90)
    purpose = models.TextField()
    vision = models.TextField(null=True, blank=True)
    mission = models.TextField(null=True, blank=True)
    values = models.TextField(null=True, blank=True)
    actor_identity = models.ForeignKey(
        Identity,
        on_delete=models.PROTECT,
        related_name="+",
    )
    actor_access_epoch = models.PositiveBigIntegerField()
    authority_decision_reference = models.CharField(max_length=71)
    effective_at = models.DateTimeField()
    received_at = models.DateTimeField()
    recorded_at = models.DateTimeField(null=True, editable=False)
    content_commitment = models.CharField(max_length=71, editable=False)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("living_organism", "version"),
                name="sb_lofoundingcontentversion_lo_version_uniq",
            ),
        ]


class LOBirthingSnapshot(_S015AppendOnly):
    snapshot_uuid = models.UUIDField(default=uuid.uuid4, editable=False, unique=True)
    living_organism = models.ForeignKey(
        LivingOrganism,
        on_delete=models.PROTECT,
        related_name="birthing_snapshots",
    )
    body = models.JSONField()
    snapshot_commitment = models.CharField(max_length=71, null=True, editable=False)
    effective_at = models.DateTimeField()
    received_at = models.DateTimeField()
    recorded_at = models.DateTimeField(null=True, editable=False)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("living_organism",),
                name="core_lobirthingsnapshot_living_organism_id_uniq",
            ),
        ]


class GovernedRule(_S015AppendOnly):
    rule_uuid = models.UUIDField()
    version = models.PositiveIntegerField()
    scope_kind = models.CharField(max_length=20)
    scope_organism = models.ForeignKey(
        LivingOrganism,
        on_delete=models.PROTECT,
        related_name="+",
        null=True,
        blank=True,
    )
    scope_circle = models.ForeignKey(
        Circle,
        on_delete=models.PROTECT,
        related_name="+",
        null=True,
        blank=True,
    )
    code = models.CharField(max_length=64)
    body = models.JSONField()
    text_commitment = models.CharField(max_length=71, editable=False, null=True)
    authority_reference = models.CharField(max_length=255)
    source = models.CharField(max_length=32)
    effective_from = models.DateTimeField()
    decided_at = models.DateTimeField()
    observations = models.JSONField(null=True, blank=True)
    enterer_identity = models.ForeignKey(
        Identity,
        on_delete=models.PROTECT,
        related_name="+",
        null=True,
        blank=True,
    )
    recorded_at = models.DateTimeField(null=True, editable=False)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("rule_uuid", "version"),
                name="sbg_governedrule_uuid_version_uniq",
            ),
            models.CheckConstraint(
                condition=models.Q(version__gt=0),
                name="sbg_governedrule_version_positive_ck",
            ),
            models.CheckConstraint(
                condition=models.Q(scope_kind__in=("PLATFORM", "LIVING_ORGANISM", "CIRCLE")),
                name="sbg_governedrule_scope_vocab_ck",
            ),
            models.CheckConstraint(
                condition=models.Q(
                    code__in=(
                        "GOVERNANCE_CONSTITUTION",
                        "U3_MEMBERSHIP_END_ENDS_CIRCLE_PARTICIPATION",
                        "BETA_COMPLIMENTARY_ACCESS",
                        "FREE_TIER",
                        "TIMED_EVENTS_LIMITS",
                    )
                ),
                name="sbg_governedrule_code_vocab_ck",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(
                        scope_kind="PLATFORM",
                        scope_organism__isnull=True,
                        scope_circle__isnull=True,
                    )
                    | models.Q(
                        scope_kind="LIVING_ORGANISM",
                        scope_organism__isnull=False,
                        scope_circle__isnull=True,
                    )
                    | models.Q(
                        scope_kind="CIRCLE",
                        scope_organism__isnull=True,
                        scope_circle__isnull=False,
                    )
                ),
                name="sbg_governedrule_scope_target_ck",
            ),
            models.CheckConstraint(
                condition=models.Q(
                    source__in=(
                        "FOUNDING_BODY_PRESCRIPTION",
                        "LO_PRESCRIPTION",
                        "PLATFORM_RULING",
                    )
                ),
                name="sbg_governedrule_source_vocab_ck",
            ),
        ]


class CircleJoinRequest(_S015AppendOnly):
    join_message = models.TextField(null=True, editable=False, serialize=False)
    request_uuid = models.UUIDField(default=uuid.uuid4, editable=False, unique=True)
    circle = models.ForeignKey(Circle, on_delete=models.PROTECT, related_name="+")
    membership = models.ForeignKey(OrganismMembership, on_delete=models.PROTECT, related_name="+")
    seat_rule_uuid = models.UUIDField()
    seat_id = models.CharField(max_length=64)
    initiated_by = models.CharField(max_length=16)
    consent_reference = models.CharField(max_length=255)
    enterer_identity = models.ForeignKey(Identity, on_delete=models.PROTECT, related_name="+")
    occurred_at = models.DateTimeField()
    effective_at = models.DateTimeField()
    received_at = models.DateTimeField()
    recorded_at = models.DateTimeField(null=True, editable=False)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(initiated_by__in=("APPLICANT", "DECIDER", "CIRCLE_MEMBER")),
                name="sbg_circlejoinrequest_initiator_ck",
            ),
        ]


class CircleAdmissionDecision(_S015AppendOnly):
    decision_uuid = models.UUIDField(default=uuid.uuid4, editable=False, unique=True)
    request = models.OneToOneField(CircleJoinRequest, on_delete=models.PROTECT, related_name="+")
    route = models.CharField(max_length=32)
    constitutional_route = models.CharField(max_length=32)
    deciding_party = models.CharField(max_length=64)
    deciding_identity = models.ForeignKey(Identity, on_delete=models.PROTECT, related_name="+", null=True, blank=True)
    self_decision = models.BooleanField()
    outcome = models.CharField(max_length=16)
    authority_decision_reference = models.CharField(max_length=71)
    settings_basis = models.CharField(max_length=255)
    seat_rule_uuid = models.UUIDField()
    seat_id = models.CharField(max_length=64)
    actor_state = models.CharField(max_length=24)
    actor = models.ForeignKey(
        Identity,
        on_delete=models.PROTECT,
        related_name="+",
        null=True,
        blank=True,
    )
    actor_access_epoch = models.PositiveBigIntegerField(null=True, blank=True)
    actor_capacity = models.CharField(max_length=24)
    entry_mode = models.CharField(max_length=24)
    enterer_identity = models.ForeignKey(Identity, on_delete=models.PROTECT, related_name="+")
    composing_rule_state = models.CharField(max_length=24)
    composing_rule_reference = models.CharField(max_length=255, null=True, blank=True)
    composer_state = models.CharField(max_length=24)
    composer_identity = models.ForeignKey(
        Identity,
        on_delete=models.PROTECT,
        related_name="+",
        null=True,
        blank=True,
    )
    occurred_at = models.DateTimeField()
    effective_at = models.DateTimeField()
    received_at = models.DateTimeField()
    recorded_at = models.DateTimeField(null=True, editable=False)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(route__in=("CIRCLE_FOUNDING", "GOVERNANCE_CONSTITUTIONAL", "ORDINARY", "APPLICATION_MODE", "SPECIAL_TAKE_UP")),
                name="sbg_circledecision_route_ck",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(
                        route="CIRCLE_FOUNDING",
                        constitutional_route="NOT_APPLICABLE",
                        deciding_party="FOUNDING_BODY",
                    )
                    | models.Q(
                        route="GOVERNANCE_CONSTITUTIONAL",
                        constitutional_route="APPOINTMENT",
                        deciding_party="office:LO_COORDINATOR",
                    )
                    | models.Q(route="ORDINARY", constitutional_route="INSTRUMENT", deciding_party="INSTRUMENT")
                    | models.Q(route="APPLICATION_MODE", constitutional_route="APPLICATION",
                               deciding_party="office:CIRCLE_COORDINATOR", outcome__in=("ACCEPT", "DECLINE"))
                    | models.Q(route="APPLICATION_MODE", constitutional_route="APPLICATION",
                               deciding_party="APPLICANT", outcome="WITHDRAWN")
                ) & models.Q(deciding_identity__isnull=False) | models.Q(
                    route="GOVERNANCE_CONSTITUTIONAL", constitutional_route="ELECTION",
                    deciding_party="body:LO_MEMBERSHIP", deciding_identity__isnull=True, outcome="ACCEPT",
                ) | models.Q(
                    route="GOVERNANCE_CONSTITUTIONAL", constitutional_route="COOPTION",
                    deciding_party="body:GOVERNANCE", deciding_identity__isnull=True, outcome="ACCEPT",
                ) | models.Q(
                    route="GOVERNANCE_CONSTITUTIONAL", constitutional_route="RECOGNITION",
                    deciding_identity__isnull=True, outcome="ACCEPT",
                ) | models.Q(
                    route="SPECIAL_TAKE_UP", constitutional_route="ORG_COORD_NO_VOTE",
                    deciding_party="office:LO_COORDINATOR", deciding_identity__isnull=False,
                    self_decision=True, outcome="ACCEPT",
                ),
                name="sbg_circledecision_route_shape_ck",
            ),
            models.CheckConstraint(
                condition=models.Q(outcome__in=("ACCEPT", "DECLINE")) | models.Q(route="APPLICATION_MODE", outcome="WITHDRAWN"),
                name="sbg_circledecision_outcome_ck",
            ),
            models.CheckConstraint(
                condition=models.Q(
                    actor_state="LIVING_ORGANISM",
                    actor__isnull=True,
                    actor_access_epoch__isnull=True,
                    actor_capacity="STANDING",
                    entry_mode="TRANSPORT",
                    composing_rule_state="NA_TRANSPORT",
                    composing_rule_reference__isnull=True,
                    composer_state="NA_TRANSPORT",
                    composer_identity__isnull=True,
                ) | models.Q(route="APPLICATION_MODE", outcome="WITHDRAWN", actor_state="PARTY",
                             actor__isnull=False, actor_access_epoch__isnull=False, actor_capacity="STANDING",
                             entry_mode="TRANSPORT", composing_rule_state="NA_TRANSPORT",
                             composing_rule_reference__isnull=True, composer_state="NA_TRANSPORT", composer_identity__isnull=True),
                name="sbg_circledecision_transport_ck",
            ),
        ]


class CircleParticipation(_S015AppendOnly):
    participation_uuid = models.UUIDField(default=uuid.uuid4, editable=False, unique=True)
    circle = models.ForeignKey(Circle, on_delete=models.PROTECT, related_name="+")
    membership = models.ForeignKey(OrganismMembership, on_delete=models.PROTECT, related_name="+")
    seat_rule_uuid = models.UUIDField()
    seat_id = models.CharField(max_length=64)
    recovery_office = models.ForeignKey(ContextualRoleAssignment, null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    birth_event = models.OneToOneField(CircleStateEvent, null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    decision = models.OneToOneField(CircleAdmissionDecision, null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    actor_state = models.CharField(max_length=24)
    actor = models.ForeignKey(
        Identity,
        on_delete=models.PROTECT,
        related_name="+",
        null=True,
        blank=True,
    )
    actor_access_epoch = models.PositiveBigIntegerField(null=True, blank=True)
    actor_capacity = models.CharField(max_length=24)
    entry_mode = models.CharField(max_length=24)
    enterer_identity = models.ForeignKey(Identity, on_delete=models.PROTECT, related_name="+")
    composing_rule_state = models.CharField(max_length=24)
    composing_rule_reference = models.CharField(max_length=255, null=True, blank=True)
    composer_state = models.CharField(max_length=24)
    composer_identity = models.ForeignKey(
        Identity,
        on_delete=models.PROTECT,
        related_name="+",
        null=True,
        blank=True,
    )
    occurred_at = models.DateTimeField()
    effective_at = models.DateTimeField()
    received_at = models.DateTimeField()
    recorded_at = models.DateTimeField(null=True, editable=False)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=(models.Q(decision__isnull=True, birth_event__isnull=False, recovery_office__isnull=True)
                                               | models.Q(decision__isnull=False, birth_event__isnull=True, recovery_office__isnull=True)
                                               | models.Q(decision__isnull=True, birth_event__isnull=True, recovery_office__isnull=False)),
                                   name="circle_place_one_source"),
            models.CheckConstraint(
                condition=models.Q(
                    actor_state="LIVING_ORGANISM",
                    actor__isnull=True,
                    actor_access_epoch__isnull=True,
                    actor_capacity="STANDING",
                    entry_mode="TRANSPORT",
                    composing_rule_state="NA_TRANSPORT",
                    composing_rule_reference__isnull=True,
                    composer_state="NA_TRANSPORT",
                    composer_identity__isnull=True,
                ),
                name="sbg_circleparticipation_transport_ck",
            ),
        ]


class CircleParticipationEnd(_S015AppendOnly):
    participation = models.ForeignKey(CircleParticipation, on_delete=models.PROTECT, related_name="+")
    actor_state = models.CharField(max_length=24)
    actor = models.ForeignKey(
        Identity,
        on_delete=models.PROTECT,
        related_name="+",
        null=True,
        blank=True,
    )
    actor_access_epoch = models.PositiveBigIntegerField(null=True, blank=True)
    actor_capacity = models.CharField(max_length=24)
    entry_mode = models.CharField(max_length=24)
    enterer_identity = models.ForeignKey(
        Identity,
        on_delete=models.PROTECT,
        related_name="+",
    )
    composing_rule_state = models.CharField(max_length=24)
    composing_rule = models.ForeignKey(
        GovernedRule,
        on_delete=models.PROTECT,
        related_name="+",
        null=True,
        blank=True,
    )
    composing_rule_reference = models.CharField(max_length=255, null=True, blank=True)
    composer_state = models.CharField(max_length=24)
    composer_identity = models.ForeignKey(
        Identity,
        on_delete=models.PROTECT,
        related_name="+",
        null=True,
        blank=True,
    )
    composed_from_event_uuid = models.UUIDField(null=True, blank=True)
    occurred_at = models.DateTimeField()
    effective_at = models.DateTimeField()
    received_at = models.DateTimeField()
    recorded_at = models.DateTimeField(null=True, editable=False)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=("participation",), condition=models.Q(composing_rule_reference__startswith="elect-term:"),
                                    name="elect_one_scheduled_end"),
            models.UniqueConstraint(fields=("participation",), condition=~models.Q(composing_rule_reference__startswith="elect-term:") &
                ~models.Q(composing_rule_reference__startswith="elect-resign:") &
                ~models.Q(composing_rule_reference__startswith="c108-stand-down:"), name="elect_one_other_end"),
            models.UniqueConstraint(fields=("participation",), condition=models.Q(composing_rule_reference__startswith="c108-stand-down:"),
                                    name="c108_one_standdown_place"),
            models.UniqueConstraint(fields=("participation",), condition=models.Q(composing_rule_reference__startswith="elect-resign:"),
                                    name="elect_one_resignation"),
            models.CheckConstraint(
                condition=models.Q(
                    actor_state="NONE",
                    actor__isnull=True,
                    actor_access_epoch__isnull=True,
                    actor_capacity="NA_NO_PARTY",
                    entry_mode="COMPOSED",
                    composing_rule_state="REFERENCE",
                    composing_rule__isnull=False,
                    composing_rule_reference__isnull=False,
                    composer_state="REFERENCE",
                    composer_identity__isnull=False,
                    composed_from_event_uuid__isnull=False,
                ) | models.Q(
                    actor_state="PARTY", actor__isnull=False, actor_access_epoch__isnull=False,
                    actor_capacity="STANDING", entry_mode="TRANSPORT", composing_rule_state="NA_TRANSPORT",
                    composing_rule__isnull=True, composing_rule_reference__isnull=True,
                    composer_state="NA_TRANSPORT", composer_identity__isnull=True, composed_from_event_uuid__isnull=False,
                ),
                name="sbg_circleparticipationend_composed_ck",
            ),
        ]


SE_ENTITLEMENT_CAPABILITY_CODES = (
    "APPLICATION_CIRCLE",
    "FINANCE_CIRCLE",
    "OPERATIONS_CIRCLE",
    "UNLIMITED_CIRCLES",
    "PROBATION",
    "MENTORSHIP",
    "CUSTOM_ROLES",
    "GOVERNANCE_SUSPENSION",
    "PREMIUM_SEALING",
    "OPTIONAL_TRANSPARENCY",
    "CONFIGURABLE_RECOVERY_WINDOWS",
    "CIRCLE_SCOPED_EXPORT",
    "SEALED_EXPORT",
    "COMMITTEE_CHAIR_RULE",
    "COMMITTEE_PARENT_FORMATION",
    "APPLICATION_CLAIM_PERIOD",
)
SE_ENTITLEMENT_DIMENSIONS = (
    "circles",
    "organism_learners",
    "document_footprint",
)


class OrganismEntitlementPolicyText(_S015AppendOnly):
    """An immutable, versioned copy of the exact offering text accepted by an LO."""

    policy_version = models.PositiveIntegerField()
    accepted_text = models.TextField()
    text_sha256 = models.CharField(max_length=64)
    recorded_at = models.DateTimeField(null=True, editable=False)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("policy_version",),
                name="se_entitlement_policy_version_uniq",
            ),
            models.CheckConstraint(
                condition=models.Q(policy_version__gt=0),
                name="se_entitlementpolicytext_policy_version_positive_ck",
            ),
        ]


class OrganismEntitlement(_S015AppendOnly):
    """One immutable grant record for a Living Organism's entitlement."""

    SOURCE_CHOICES = (
        ("PAID", "PAID"),
        ("COMPLIMENTARY", "COMPLIMENTARY"),
        ("TRIAL", "TRIAL"),
    )
    BASIS_CHOICES = (
        ("BETA_OPT_IN", "BETA_OPT_IN"),
        ("TRANSITION_TRIAL", "TRANSITION_TRIAL"),
        ("AUTHORISED_EXTENSION", "AUTHORISED_EXTENSION"),
        ("PARTNER", "PARTNER"),
        ("PAID", "PAID"),
    )

    entitlement_uuid = models.UUIDField(default=uuid.uuid4, editable=False, unique=True)
    living_organism = models.ForeignKey(
        LivingOrganism,
        on_delete=models.PROTECT,
        related_name="entitlements",
    )
    source = models.CharField(max_length=16, choices=SOURCE_CHOICES)
    basis = models.CharField(max_length=24, choices=BASIS_CHOICES)
    granting_party_id = models.CharField(max_length=255, null=True, blank=True)
    policy_reference = models.CharField(max_length=255)
    policy_version = models.PositiveIntegerField()
    capabilities = models.JSONField()
    limits = models.JSONField()
    effective_at = models.DateTimeField()
    effective_until = models.DateTimeField(null=True, blank=True)
    ending_condition_reference = models.CharField(max_length=255, null=True, blank=True)
    tier_reference = models.CharField(max_length=255, null=True, blank=True)
    pricing_basis_reference = models.CharField(max_length=255, null=True, blank=True)
    recorded_at = models.DateTimeField(null=True, editable=False)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(source__in=("PAID", "COMPLIMENTARY", "TRIAL")),
                name="se_entitlement_source_vocab_ck",
            ),
            models.CheckConstraint(
                condition=models.Q(
                    basis__in=(
                        "BETA_OPT_IN",
                        "TRANSITION_TRIAL",
                        "AUTHORISED_EXTENSION",
                        "PARTNER",
                        "PAID",
                    )
                ),
                name="se_entitlement_basis_vocab_ck",
            ),
            models.CheckConstraint(
                condition=models.Q(policy_version__gt=0),
                name="se_entitlement_policy_version_positive_ck",
            ),
            models.UniqueConstraint(
                fields=("living_organism",),
                condition=models.Q(basis="BETA_OPT_IN"),
                name="se_entitlement_beta_one_per_lo_uniq",
            ),
        ]


class OrganismEntitlementEvent(_S015AppendOnly):
    """An append-only event in an entitlement's local event chain."""

    EVENT_TYPE_CHOICES = (
        ("GRANTED", "GRANTED"),
        ("EXTENDED", "EXTENDED"),
        ("GRACE_BEGUN", "GRACE_BEGUN"),
        ("GRACE_ENDED", "GRACE_ENDED"),
        ("ENDED", "ENDED"),
        ("REPLACED", "REPLACED"),
    )

    event_uuid = models.UUIDField(default=uuid.uuid4, editable=False, unique=True)
    entitlement = models.ForeignKey(
        OrganismEntitlement,
        on_delete=models.PROTECT,
        related_name="events",
    )
    sequence = models.PositiveIntegerField()
    predecessor = models.ForeignKey(
        "self",
        on_delete=models.PROTECT,
        related_name="+",
        null=True,
        blank=True,
    )
    event_type = models.CharField(max_length=16, choices=EVENT_TYPE_CHOICES)
    actor_state = models.CharField(max_length=24)
    actor = models.ForeignKey(
        Identity,
        on_delete=models.PROTECT,
        related_name="+",
        null=True,
        blank=True,
    )
    actor_access_epoch = models.PositiveBigIntegerField(null=True, blank=True)
    actor_capacity = models.CharField(max_length=24)
    entry_mode = models.CharField(max_length=16)
    enterer_identity = models.ForeignKey(
        Identity,
        on_delete=models.PROTECT,
        related_name="+",
    )
    composing_rule_state = models.CharField(max_length=16)
    composing_rule = models.ForeignKey(
        GovernedRule,
        on_delete=models.PROTECT,
        related_name="+",
        null=True,
        blank=True,
    )
    composing_rule_reference = models.CharField(max_length=255, null=True, blank=True)
    composer_state = models.CharField(max_length=16)
    composed_from_event_uuid = models.UUIDField(null=True, blank=True)
    composer_identity = models.ForeignKey(
        Identity,
        on_delete=models.PROTECT,
        related_name="+",
        null=True,
        blank=True,
    )
    deciding_identity = models.ForeignKey(
        Identity,
        on_delete=models.PROTECT,
        related_name="+",
        null=True,
        blank=True,
    )
    authoriser_identity = models.ForeignKey(
        Identity,
        on_delete=models.PROTECT,
        related_name="+",
        null=True,
        blank=True,
    )
    authoriser_office = models.CharField(max_length=48, null=True, blank=True)
    reason = models.TextField(null=True, blank=True)
    occurred_at = models.DateTimeField()
    effective_at = models.DateTimeField()
    received_at = models.DateTimeField()
    recorded_at = models.DateTimeField(null=True, editable=False)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("entitlement", "sequence"),
                name="se_entitlement_event_anchor_seq_uniq",
            ),
            models.UniqueConstraint(
                fields=("predecessor",),
                name="se_entitlement_event_predecessor_uniq",
            ),
            models.CheckConstraint(
                condition=models.Q(sequence__gt=0),
                name="se_entitlement_event_sequence_positive_ck",
            ),
            models.CheckConstraint(
                condition=models.Q(event_type__in=(
                    "GRANTED",
                    "EXTENDED",
                    "GRACE_BEGUN",
                    "GRACE_ENDED",
                    "ENDED",
                    "REPLACED",
                )),
                name="se_entitlement_event_type_vocab_ck",
            ),
        ]


class RootGenesis(_S015AppendOnly):
    """The attributable, byte-bound root designation; never an ordinary grant.

    0062 checks the exact issued alpha evidence, account mapping, founding
    transaction and complete population. There is no UPDATE completion escape.
    """
    designation_uuid = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    canonical_reference = models.CharField(max_length=90, unique=True)
    organism_uuid = models.UUIDField(unique=True)
    scope = models.CharField(max_length=32)
    founder = models.ForeignKey(Identity, on_delete=models.PROTECT, related_name='+')
    # Empty when the root was founded with no successor named. The Alpha rule still requires one.
    nominee = models.ForeignKey(Identity, on_delete=models.PROTECT, related_name='+', null=True, blank=True)
    basis = models.ForeignKey(AuthorityBasis, on_delete=models.PROTECT, related_name='+')
    principal_invocation = models.BinaryField()
    designation_invocation = models.BinaryField()
    adoption_capture = models.BinaryField()
    request_bytes = models.BinaryField()
    request_fingerprint = models.CharField(max_length=64)
    decision_reference = models.CharField(max_length=71, unique=True)
    request_reference = models.CharField(max_length=128)
    idempotency_key = models.CharField(max_length=120, unique=True)
    effective_at = models.DateTimeField()
    received_at = models.DateTimeField()
    recorded_at = models.DateTimeField(null=True, blank=True, editable=False)
    insert_xid = FoundingTransactionIdField(null=True, blank=True, editable=False)


class RootSuccessorNomination(_S015AppendOnly):
    """A named successor nomination, with no activation or consent implied."""
    nomination_uuid = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    genesis = models.ForeignKey(RootGenesis, on_delete=models.PROTECT, related_name='nominations')
    definition = models.ForeignKey(OrganismRoleDefinition, on_delete=models.PROTECT, related_name='+')
    nominee = models.ForeignKey(Identity, on_delete=models.PROTECT, related_name='+')
    entered_by = models.ForeignKey(Identity, on_delete=models.PROTECT, related_name='+')
    effective_at = models.DateTimeField()
    recorded_at = models.DateTimeField(null=True, blank=True, editable=False)

    class Meta:
        constraints = [models.UniqueConstraint(fields=('genesis', 'definition'), name='r_initial_nomination_uniq')]


class CircleBirthDescription(_S015AppendOnly):
    """Initial name/purpose bound to an ordinary GENERIC birth; not a rename command."""
    circle = models.OneToOneField(Circle,on_delete=models.PROTECT,related_name='birth_description')
    birth_event = models.OneToOneField(CircleStateEvent,on_delete=models.PROTECT,related_name='+')
    name = models.CharField(max_length=90)
    short_label = models.TextField(null=True, editable=False)
    purpose = models.CharField(max_length=240)
    enterer = models.ForeignKey(Identity,on_delete=models.PROTECT,related_name='+')
    enterer_access_epoch = models.PositiveBigIntegerField()
    effective_at = models.DateTimeField()
    recorded_at = models.DateTimeField(null=True,blank=True,editable=False)


class RootCircleBatch(_S015AppendOnly):
    batch_uuid = models.UUIDField(default=uuid.uuid4,unique=True,editable=False)
    living_organism = models.OneToOneField(LivingOrganism,on_delete=models.PROTECT,related_name='root_circle_batch')
    enterer = models.ForeignKey(Identity,on_delete=models.PROTECT,related_name='+')
    circles = models.JSONField()
    effective_at = models.DateTimeField()
    recorded_at = models.DateTimeField(null=True,blank=True,editable=False)


class RootPublicationDeclaration(_S015AppendOnly):
    """A deliberate founder Decision; no source document silently creates this record."""
    declaration_uuid = models.UUIDField(default=uuid.uuid4,unique=True,editable=False)
    living_organism = models.OneToOneField(LivingOrganism,on_delete=models.PROTECT,related_name='publication_declaration')
    actor = models.ForeignKey(Identity,on_delete=models.PROTECT,related_name='+')
    actor_access_epoch = models.PositiveBigIntegerField()
    founder_office = models.ForeignKey(ContextualRoleAssignment,on_delete=models.PROTECT,related_name='+')
    authority_basis = models.ForeignKey(AuthorityBasis,on_delete=models.PROTECT,related_name='+')
    text = models.TextField()
    text_sha256 = models.CharField(max_length=64)
    source_hashes = models.JSONField()
    record_class = models.CharField(max_length=8,default='DECISION')
    prior_root_event = models.ForeignKey(LivingOrganismEvent,on_delete=models.PROTECT,related_name='+')
    verification_reference = models.CharField(max_length=71)
    access_posture = models.CharField(max_length=32)
    decision_kind = models.CharField(max_length=32,default='PUBLICATION_EXCEPTION')
    declared_capacity = models.CharField(max_length=64,default='HUMAN_GOVERNOR_AND_INTEVIA_FOUNDER_STEWARD')
    request_uuid = models.UUIDField(unique=True)
    effective_at = models.DateTimeField()
    received_at = models.DateTimeField()
    recorded_at = models.DateTimeField(null=True,blank=True,editable=False)


class RootValueDecision(_S015AppendOnly):
    """Founder decision recording the named person for one root succession value."""
    request_uuid = models.UUIDField(unique=True)
    organism = models.ForeignKey(LivingOrganism, on_delete=models.PROTECT, related_name="+")
    setting = models.CharField(max_length=24)
    person = models.ForeignKey(Identity, on_delete=models.PROTECT, related_name="+")
    actor = models.ForeignKey(Identity, on_delete=models.PROTECT, related_name="+")
    actor_epoch = models.PositiveBigIntegerField()
    founder_office = models.ForeignKey(ContextualRoleAssignment, on_delete=models.PROTECT, related_name="+")
    predecessor = models.ForeignKey("self", on_delete=models.PROTECT, null=True, blank=True, related_name="+")
    effective_at = models.DateTimeField()
    recorded_at = models.DateTimeField(null=True, blank=True, editable=False)


class RootLossConfirmation(_S015AppendOnly):
    """Independent evidence of death or incapacity, distinct from a grant to a successor."""
    request_uuid = models.UUIDField(unique=True)
    organism = models.ForeignKey(LivingOrganism, on_delete=models.PROTECT, related_name="+")
    event_kind = models.CharField(max_length=12)
    confirmer_value = models.ForeignKey(RootValueDecision, on_delete=models.PROTECT, related_name="+")
    actor = models.ForeignKey(Identity, on_delete=models.PROTECT, related_name="+")
    actor_epoch = models.PositiveBigIntegerField()
    beneficiary = models.ForeignKey(Identity, on_delete=models.PROTECT, related_name="+")
    finding = models.OneToOneField(GovernedDetermination, on_delete=models.PROTECT, related_name="+")
    effective_at = models.DateTimeField()
    recorded_at = models.DateTimeField(null=True, blank=True, editable=False)


class RootContinuityActivation(_S015AppendOnly):
    """Exercise of the constitutional successor function within an independently qualified grant."""
    request_uuid = models.UUIDField(unique=True)
    confirmation = models.ForeignKey(RootLossConfirmation, on_delete=models.PROTECT, related_name="+")
    actor = models.ForeignKey(Identity, on_delete=models.PROTECT, related_name="+")
    actor_epoch = models.PositiveBigIntegerField()
    grant = models.OneToOneField(GovernedDetermination, on_delete=models.PROTECT, related_name="+")
    grant_basis = models.ForeignKey(AuthorityBasis, on_delete=models.PROTECT, related_name="+")
    office_definition = models.ForeignKey(OrganismRoleDefinition, on_delete=models.PROTECT, related_name="+")
    holder_finding = models.ForeignKey(GovernedDetermination, on_delete=models.PROTECT, related_name="+")
    envelope = models.OneToOneField(EmergencyAuthorityEnvelope, on_delete=models.PROTECT, null=True, blank=True, related_name="+")
    domains = models.CharField(max_length=12)
    bounds = models.CharField(max_length=240)
    hard_expiry = models.DateTimeField(null=True, blank=True)
    effective_at = models.DateTimeField()
    recorded_at = models.DateTimeField(null=True, blank=True, editable=False)


class RootCapacityRestoration(_S015AppendOnly):
    """The Founder's decision on the named confirmer's independent finding for one incapacity."""
    request_uuid = models.UUIDField(unique=True)
    loss = models.OneToOneField(RootLossConfirmation, on_delete=models.PROTECT, related_name="+")
    finding = models.OneToOneField(GovernedDetermination, on_delete=models.PROTECT, related_name="+")
    actor = models.ForeignKey(Identity, on_delete=models.PROTECT, related_name="+")
    actor_epoch = models.PositiveBigIntegerField()
    founder_office = models.ForeignKey(ContextualRoleAssignment, on_delete=models.PROTECT, related_name="+")
    recorded_at = models.DateTimeField(null=True, blank=True, editable=False)


class VoteResultIncident(models.Model):
    """Operational diagnostic for a confirmed rollback. Contains no ballot wording or identity."""

    reference = models.UUIDField(primary_key=True)
    operation = models.CharField(max_length=12)
    version = models.UUIDField()
    guard_class = models.CharField(max_length=16)
    acknowledged = models.BooleanField(default=False)


class ReadingListEntry(models.Model):
    class Status(models.TextChoices):
        NOT_STARTED = "NOT_STARTED", "Not started"
        READING = "READING", "Reading"
        FINISHED = "FINISHED", "Finished"

    entry_key = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    owner = models.ForeignKey(Identity, on_delete=models.PROTECT, related_name="+")
    document = models.ForeignKey(LibraryDocument, to_field="document_key", on_delete=models.PROTECT)
    added_version = models.ForeignKey(LibraryDocumentVersion, on_delete=models.PROTECT, related_name="+")
    added_at = models.DateTimeField(
        editable=False, db_default=models.Func(function="intevia_clock_statement", output_field=models.DateTimeField()),
    )
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.NOT_STARTED)
    status_source = models.CharField(max_length=16, default="PERSON")
    status_set_by = models.ForeignKey(Identity, on_delete=models.PROTECT, related_name="+")

    class Meta:
        default_permissions = ()
        constraints = [
            models.UniqueConstraint(fields=("owner", "document"), name="reading_list_owner_document"),
        ]


class StudyNote(models.Model):
    note_key = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    owner = models.ForeignKey(Identity, on_delete=models.PROTECT, related_name="+")
    source_version = models.ForeignKey(LibraryDocumentVersion, on_delete=models.PROTECT, related_name="+")
    created_at = models.DateTimeField(
        editable=False, db_default=models.Func(function="intevia_clock_statement", output_field=models.DateTimeField()),
    )

    class Meta:
        default_permissions = ()


class StudyNoteBody(models.Model):
    note = models.OneToOneField(StudyNote, primary_key=True, on_delete=models.PROTECT, related_name="body")
    words = models.TextField()
    grammar = models.CharField(max_length=64, default="simple Markdown 1")

    class Meta:
        default_permissions = ()


class StudyNoteAct(models.Model):
    act_key = models.UUIDField(primary_key=True, editable=False)
    note = models.ForeignKey(StudyNote, on_delete=models.PROTECT, related_name="acts")
    actor = models.ForeignKey(Identity, on_delete=models.PROTECT, related_name="+")
    action = models.CharField(max_length=8)
    recorded_at = models.DateTimeField(editable=False)
    fingerprint = models.CharField(max_length=64, editable=False)

    class Meta:
        default_permissions = ()
        constraints = [
            models.UniqueConstraint(
                fields=("note", "action"), condition=Q(action__in=("CREATE", "REMOVE")),
                name="study_note_single_create_remove",
            ),
        ]


class Curriculum(models.Model):
    curriculum_uuid = models.UUIDField(default=uuid.uuid4, editable=False, unique=True)
    organisation = models.ForeignKey(LivingOrganism, on_delete=models.PROTECT, related_name="+")
    free_slot = models.BooleanField()

    class Meta:
        default_permissions = ()
        constraints = [
            models.UniqueConstraint(fields=("organisation",), condition=Q(free_slot=True), name="edu_free_anchor_uniq"),
        ]


class CurriculumVersion(models.Model):
    curriculum = models.ForeignKey(Curriculum, on_delete=models.PROTECT, related_name="versions")
    number = models.PositiveIntegerField()
    predecessor = models.ForeignKey("self", on_delete=models.PROTECT, related_name="+", null=True, blank=True)
    owner = models.ForeignKey(Circle, on_delete=models.PROTECT, related_name="+")
    name = models.TextField()
    description = models.TextField(blank=True)
    course_count = models.PositiveIntegerField()
    succession_reference = models.TextField(blank=True, default="")
    reason = models.TextField(blank=True, default="")
    actor = models.ForeignKey(Identity, on_delete=models.PROTECT, related_name="+")
    enterer = models.ForeignKey(Identity, on_delete=models.PROTECT, related_name="+")
    composer = models.ForeignKey(Identity, on_delete=models.PROTECT, related_name="+", null=True, blank=True)
    actor_access_epoch = models.PositiveBigIntegerField()
    authority_reference = models.TextField()
    request_reference = models.CharField(max_length=128)
    idempotency_key = models.CharField(max_length=120)
    payload_fingerprint = models.CharField(max_length=64)
    lineage_reference = models.TextField(unique=True)
    occurred_at = models.DateTimeField()

    class Meta:
        default_permissions = ()
        constraints = [
            models.UniqueConstraint(fields=("curriculum", "number"), name="edu_revision_uniq"),
            models.UniqueConstraint(fields=("actor", "idempotency_key"), name="edu_revision_retry_uniq"),
            models.CheckConstraint(condition=Q(number__gte=1), name="edu_revision_positive"),
            models.CheckConstraint(condition=Q(name__regex=r"\S"), name="edu_revision_name"),
            models.CheckConstraint(condition=Q(payload_fingerprint__regex=r"^[0-9a-f]{64}$"), name="edu_revision_digest"),
        ]


class CoursePlacement(models.Model):
    course = models.ForeignKey(Course, on_delete=models.PROTECT, related_name="+", db_index=False)
    introduced_in = models.ForeignKey(CurriculumVersion, on_delete=models.PROTECT, related_name="additions")

    class Meta:
        default_permissions = ()
        constraints = [
            models.UniqueConstraint(fields=("course",), name="edu_placement_course_uniq"),
        ]


class CurriculumCourse(models.Model):
    revision = models.ForeignKey(CurriculumVersion, on_delete=models.PROTECT, related_name="entries")
    placement = models.ForeignKey(CoursePlacement, on_delete=models.PROTECT, related_name="+")
    position = models.PositiveIntegerField()

    class Meta:
        default_permissions = ()
        constraints = [
            models.CheckConstraint(condition=Q(position__gte=1), name="edu_position_positive"),
            models.UniqueConstraint(fields=("revision", "position"), name="edu_position_uniq"),
            models.UniqueConstraint(fields=("revision", "placement"), name="edu_member_uniq"),
        ]


class CourseVersionDetail(models.Model):
    estimated_duration_days = models.IntegerField(null=True, blank=True)
    delivery_mode = models.CharField(max_length=16, null=True, blank=True)
    version = models.OneToOneField(CourseVersion, on_delete=models.PROTECT, related_name="detail")
    placement = models.ForeignKey(CoursePlacement, on_delete=models.PROTECT, related_name="details")
    educator = models.ForeignKey(Identity, on_delete=models.PROTECT, related_name="+", null=True, blank=True)
    audience = models.TextField(blank=True)
    grammar = models.CharField(max_length=64, default="simple Markdown 1")
    evaluation_purpose = models.CharField(max_length=8, default="Feedback")
    payload_fingerprint = models.CharField(max_length=64)

    class Meta:
        default_permissions = ()
        constraints = [
            models.CheckConstraint(
                condition=Q(delivery_mode__isnull=True)
                | Q(delivery_mode__in=("EDUCATOR_LED", "SELF_DELIVERED")),
                name="edu_detail_delivery_mode",
            ),
            models.CheckConstraint(condition=Q(grammar="simple Markdown 1"), name="edu_detail_grammar"),
            models.CheckConstraint(condition=Q(evaluation_purpose="Feedback"), name="edu_detail_feedback"),
            models.CheckConstraint(condition=Q(payload_fingerprint__regex=r"^[0-9a-f]{64}$"), name="edu_detail_digest"),
        ]


class CourseVersionDisposition(models.Model):
    version = models.OneToOneField(CourseVersion, on_delete=models.PROTECT, related_name="disposition")
    kind = models.CharField(max_length=8)
    actor = models.ForeignKey(Identity, on_delete=models.PROTECT, related_name="+")
    occurred_at = models.DateTimeField()
    reference = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    detail_fingerprint = models.CharField(max_length=64)
    erasure_key = models.CharField(max_length=120, null=True)
    erasure_digest = models.CharField(max_length=64, null=True)
    erasure_authority = models.TextField(null=True)
    erasure_reason = models.TextField(null=True)

    class Meta:
        default_permissions = ()
        constraints = [
            models.CheckConstraint(condition=Q(kind__in=("RETAIN", "ERASE")), name="edu_disposition_kind"),
            models.UniqueConstraint(fields=("actor", "erasure_key"), name="edu_erasure_retry"),
            models.CheckConstraint(
                condition=Q(erasure_key__isnull=True, erasure_digest__isnull=True,
                            erasure_authority__isnull=True, erasure_reason__isnull=True)
                | Q(kind="ERASE", erasure_key__isnull=False, erasure_digest__isnull=False,
                    erasure_reason__isnull=False, erasure_authority__isnull=False,
                    erasure_key__regex=r"\S", erasure_digest__regex=r"^[0-9a-f]{64}$")
                      & ~models.Func("erasure_reason", function="public.text_is_blank",
                                     output_field=models.BooleanField())
                      & ~models.Func("erasure_authority", function="public.text_is_blank",
                                     output_field=models.BooleanField()),
                name="edu_erasure_evidence",
            ),
        ]


class CourseRemoval(models.Model):
    placement = models.OneToOneField(CoursePlacement, on_delete=models.PROTECT, related_name="removal")
    revision = models.ForeignKey(CurriculumVersion, on_delete=models.PROTECT, related_name="removals")

    class Meta:
        default_permissions = ()


class CourseSession(models.Model):
    session_uuid = models.UUIDField(unique=True, editable=False)
    placement = models.ForeignKey(CoursePlacement, on_delete=models.PROTECT, related_name="sessions")

    class Meta:
        default_permissions = ()


class SessionAct(models.Model):
    session = models.ForeignKey(CourseSession, on_delete=models.PROTECT, related_name="acts")
    sequence = models.PositiveBigIntegerField()
    previous = models.ForeignKey("self", on_delete=models.PROTECT, null=True, related_name="+")
    kind = models.CharField(max_length=12)
    version_number = models.PositiveIntegerField()
    target = models.ForeignKey("self", on_delete=models.PROTECT, null=True, related_name="targeting_acts")
    reference = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    request = models.UUIDField()
    fingerprint = models.CharField(max_length=64)
    actor = models.ForeignKey(Identity, on_delete=models.PROTECT, related_name="+")
    composer = models.ForeignKey(Identity, on_delete=models.PROTECT, related_name="+", null=True)
    enterer = models.ForeignKey(Identity, on_delete=models.PROTECT, related_name="+")
    authority = models.TextField()
    reason = models.TextField()
    occurred_at = models.DateTimeField()
    credit_count = models.PositiveIntegerField(default=0)
    source_bytes = models.PositiveBigIntegerField(default=0)
    grammar = models.CharField(max_length=64, default="")
    source_release = models.UUIDField(null=True)
    permission_reference = models.TextField(default="")

    class Meta:
        default_permissions = ()
        constraints = [
            models.UniqueConstraint(fields=("actor", "request"), name="ses_request"),
            models.UniqueConstraint(fields=("session", "sequence"), name="ses_chain"),
            models.UniqueConstraint(fields=("session", "version_number"), condition=Q(kind="SAVE"), name="ses_number"),
            models.UniqueConstraint(fields=("target",), condition=Q(kind__in=("RETAIN", "ERASE")), name="ses_decision"),
            models.CheckConstraint(condition=Q(fingerprint__regex=r"^[0-9a-f]{64}$"), name="ses_digest"),
        ]


class SessionBody(models.Model):
    version = models.OneToOneField(SessionAct, on_delete=models.PROTECT, related_name="body")
    title = models.TextField()
    objective = models.TextField()
    teaching_text = models.TextField()
    sequence_context = models.TextField()
    materials = models.TextField()
    source_references = models.TextField()
    evidence_expected = models.TextField()

    class Meta:
        default_permissions = ()


class SessionCredit(models.Model):
    version = models.ForeignKey(SessionAct, on_delete=models.PROTECT, related_name="credits")
    person = models.ForeignKey(Identity, on_delete=models.PROTECT, related_name="+")
    survives = models.BooleanField()
    evidence = models.TextField(default="")

    class Meta:
        default_permissions = ()
        constraints = [
            models.UniqueConstraint(fields=("version", "person"), name="ses_credit_once"),
        ]


class CourseCollectionRevision(models.Model):
    placement = models.ForeignKey(CoursePlacement, on_delete=models.PROTECT, related_name="+")
    number = models.PositiveIntegerField()
    predecessor = models.ForeignKey("self", on_delete=models.PROTECT, null=True, related_name="+")
    reference = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    size = models.PositiveIntegerField()
    actor = models.ForeignKey(Identity, on_delete=models.PROTECT, related_name="+")
    composer = models.ForeignKey(Identity, on_delete=models.PROTECT, null=True, related_name="+")
    enterer = models.ForeignKey(Identity, on_delete=models.PROTECT, related_name="+")
    authority = models.TextField()
    clearance = models.JSONField(null=True, blank=True)
    reason = models.TextField()
    occurred_at = models.DateTimeField()
    request = models.UUIDField()
    fingerprint = models.CharField(max_length=64)

    class Meta:
        default_permissions = ()
        constraints = [
            models.UniqueConstraint(fields=("placement", "number"), name="edu_col_number"),
            models.UniqueConstraint(fields=("actor", "request"), name="edu_col_request"),
            models.CheckConstraint(condition=Q(fingerprint__regex=r"^[0-9a-f]{64}$"), name="edu_col_digest"),
        ]


class CourseRelease(models.Model):
    delivery_grant = models.UUIDField(null=True, blank=True)
    placement = models.ForeignKey(CoursePlacement, on_delete=models.PROTECT, related_name="+")
    number = models.PositiveIntegerField()
    predecessor = models.ForeignKey("self", on_delete=models.PROTECT, null=True, related_name="+")
    reference = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    size = models.PositiveIntegerField()
    actor = models.ForeignKey(Identity, on_delete=models.PROTECT, related_name="+")
    composer = models.ForeignKey(Identity, on_delete=models.PROTECT, null=True, related_name="+")
    enterer = models.ForeignKey(Identity, on_delete=models.PROTECT, related_name="+")
    authority = models.TextField()
    reason = models.TextField()
    occurred_at = models.DateTimeField()
    request = models.UUIDField()
    fingerprint = models.CharField(max_length=64)
    definition = models.ForeignKey(CourseVersion, on_delete=models.PROTECT, related_name="+")
    retention = models.ForeignKey(CourseVersionDisposition, on_delete=models.PROTECT, related_name="+")
    collection = models.ForeignKey(CourseCollectionRevision, on_delete=models.PROTECT, related_name="releases")

    class Meta:
        default_permissions = ()
        constraints = [
            models.UniqueConstraint(fields=("placement", "number"), name="edu_rel_number"),
            models.UniqueConstraint(fields=("actor", "request"), name="edu_rel_request"),
            models.CheckConstraint(condition=Q(fingerprint__regex=r"^[0-9a-f]{64}$"), name="edu_rel_digest"),
        ]


class CourseCollectionItem(models.Model):
    revision = models.ForeignKey(CourseCollectionRevision, on_delete=models.PROTECT, related_name="items")
    position = models.PositiveIntegerField()
    document = models.ForeignKey(LibraryDocument, to_field="document_key", on_delete=models.PROTECT, related_name="+")
    level = models.CharField(max_length=11)
    declarations = models.JSONField(default=dict, blank=True)
    session = models.ForeignKey(CourseSession, on_delete=models.PROTECT, null=True, related_name="+")

    class Meta:
        default_permissions = ()
        constraints = [
            models.UniqueConstraint(fields=("revision", "position"), name="edu_col_position"),
            models.UniqueConstraint(fields=("revision", "document"), name="edu_col_document"),
            models.CheckConstraint(condition=Q(level__in=("REQUIRED", "RECOMMENDED")), name="edu_col_level"),
        ]


class CourseReleaseItem(models.Model):
    release = models.ForeignKey(CourseRelease, on_delete=models.PROTECT, related_name="items")
    position = models.PositiveIntegerField()
    session = models.ForeignKey(CourseSession, on_delete=models.PROTECT, related_name="+")
    version = models.ForeignKey(SessionAct, on_delete=models.PROTECT, related_name="+")
    retention = models.ForeignKey(SessionAct, on_delete=models.PROTECT, related_name="+")

    class Meta:
        default_permissions = ()
        constraints = [
            models.UniqueConstraint(fields=("release", "position"), name="edu_rel_position"),
            models.UniqueConstraint(fields=("release", "session"), name="edu_rel_session"),
        ]


class ScheduledCourse(models.Model):
    starts_on = models.DateField(null=True, blank=True)
    ends_on = models.DateField(null=True, blank=True)
    seat_cap = models.IntegerField(null=True, blank=True)
    class_zone = models.TextField(null=True, blank=True)
    opens_on = models.DateField(null=True, blank=True)
    available_until = models.DateField(null=True, blank=True)
    calendar_zone = models.TextField(null=True, blank=True)
    reviewed_input = models.JSONField(null=True, blank=True)
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    actor = models.ForeignKey("core.identity", on_delete=models.PROTECT, related_name="+")
    enterer = models.ForeignKey("core.identity", on_delete=models.PROTECT, related_name="+")
    authority = models.TextField()
    occurred_at = models.DateTimeField()
    request = models.UUIDField()
    fingerprint = models.CharField(max_length=64, null=True, blank=True)
    composer = models.ForeignKey(
        "core.identity", on_delete=models.PROTECT, related_name="+", null=True, blank=True
    )
    starting_release = models.ForeignKey("core.courserelease", on_delete=models.PROTECT, related_name="+")
    delivery_mode = models.TextField()
    release_setting = models.TextField()
    release_policy = models.TextField()
    audience = models.TextField()
    starts_at = models.DateTimeField(null=True, blank=True)
    ends_at = models.DateTimeField(null=True, blank=True)
    cohort_ref = models.TextField(null=True, blank=True)
    evaluation_purpose = models.TextField()

    class Meta:
        default_permissions = ()
        constraints = [
            models.UniqueConstraint(fields=("actor", "request"), name="sc_d_retry"),
            # SQL CHECK accepts UNKNOWN for a NULL digest and valid authority.
            # Blank authority still gives FALSE, as does a malformed non-NULL digest.
            models.CheckConstraint(
                condition=Q(authority__regex=r"\S", fingerprint__regex=r"^[0-9a-f]{64}$"), name="sc_d_proof"
            ),
            models.CheckConstraint(
                condition=Q(delivery_mode__in=("EDUCATOR_LED", "SELF_DELIVERED")), name="sc_mode"
            ),
            models.CheckConstraint(condition=Q(release_setting="ALL_AT_ENROLMENT"), name="sc_setting"),
            models.CheckConstraint(
                condition=Q(release_policy="PINNED")
                | Q(delivery_mode="SELF_DELIVERED", release_policy="CURRENT_APPROVED"),
                name="sc_policy",
            ),
            models.CheckConstraint(condition=Q(audience="ORGANISATION_MEMBERS"), name="sc_audience"),
            models.CheckConstraint(condition=Q(evaluation_purpose="Feedback"), name="sc_feedback"),
            models.CheckConstraint(
                condition=Q(starts_at__isnull=True)
                | Q(ends_at__isnull=True)
                | Q(ends_at__gt=models.F("starts_at")),
                name="sc_bounds",
            ),
            models.CheckConstraint(
                condition=Q(cohort_ref__isnull=True) | Q(cohort_ref__regex=r"\S"), name="sc_cohort"
            ),
        ]


class ScheduledClass(models.Model):
    delivery = models.ForeignKey(ScheduledCourse, on_delete=models.PROTECT, related_name="classes")
    item = models.ForeignKey(CourseReleaseItem, on_delete=models.PROTECT, related_name="+")
    starts_at = models.DateTimeField()
    ends_at = models.DateTimeField()

    class Meta:
        default_permissions = ()
        constraints = (
            models.UniqueConstraint(fields=("delivery", "item"), name="scheduled_class_item"),
            models.CheckConstraint(condition=Q(ends_at__gt=models.F("starts_at")), name="scheduled_class_order"),
        )


class DeliveryEducator(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    actor = models.ForeignKey("core.identity", on_delete=models.PROTECT, related_name="+")
    enterer = models.ForeignKey("core.identity", on_delete=models.PROTECT, related_name="+")
    authority = models.TextField()
    occurred_at = models.DateTimeField()
    request = models.UUIDField()
    fingerprint = models.CharField(max_length=64, null=True, blank=True)
    composer = models.ForeignKey(
        "core.identity", on_delete=models.PROTECT, related_name="+", null=True, blank=True
    )
    delivery = models.ForeignKey("core.scheduledcourse", on_delete=models.PROTECT, related_name="+")
    educator = models.ForeignKey("core.identity", on_delete=models.PROTECT, related_name="+")
    membership = models.ForeignKey("core.organismmembership", on_delete=models.PROTECT, related_name="+")

    class Meta:
        default_permissions = ()
        constraints = [
            models.UniqueConstraint(fields=("actor", "request"), name="sc_a_retry"),
            # SQL CHECK accepts UNKNOWN for a NULL digest and valid authority.
            # Blank authority still gives FALSE, as does a malformed non-NULL digest.
            models.CheckConstraint(
                condition=Q(authority__regex=r"\S", fingerprint__regex=r"^[0-9a-f]{64}$"), name="sc_a_proof"
            ),
            models.UniqueConstraint(fields=("delivery",), name="sc_one_educator"),
        ]


class CourseTeachingInterest(models.Model):
    class_zone = models.TextField(null=True, blank=True)
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    release = models.ForeignKey("core.courserelease", on_delete=models.PROTECT, related_name="+")
    actor = models.ForeignKey("core.identity", on_delete=models.PROTECT, related_name="+")
    membership = models.ForeignKey("core.organismmembership", on_delete=models.PROTECT, related_name="+")
    participation = models.UUIDField()
    grant = models.UUIDField()
    offered_at = models.DateTimeField()
    closed_at = models.DateTimeField(null=True, blank=True)
    appointment = models.OneToOneField("core.deliveryeducator", on_delete=models.PROTECT, related_name="+",
                                       null=True, blank=True)
    # The Coordinator who answered "Not this time". Null where the person took the offer back or was chosen.
    declined_by = models.ForeignKey("core.identity", on_delete=models.PROTECT, related_name="+", null=True, blank=True)

    class Meta:
        default_permissions = ()
        constraints = (
            models.UniqueConstraint(fields=("release", "actor"), condition=Q(closed_at__isnull=True),
                                    name="teaching_interest_open"),
            models.CheckConstraint(
                condition=Q(declined_by__isnull=True) | Q(closed_at__isnull=False, appointment__isnull=True),
                name="teaching_interest_declined"),
        )


class CoordinatorClaim(models.Model):
    # One Coordinator's "I am looking at this one", of a request to join a Circle or an offer to teach.
    #
    # Plain data (core/coordinator_waiting.py). It decides nothing and never stops another Coordinator answering.
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    kind = models.CharField(max_length=8)
    subject = models.UUIDField()
    holder = models.ForeignKey("core.identity", on_delete=models.PROTECT, related_name="+")
    claimed_at = models.DateTimeField()
    released_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        default_permissions = ()
        constraints = (
            models.CheckConstraint(condition=Q(kind__in=("JOIN", "TEACH")), name="coordinator_claim_kind"),
            models.UniqueConstraint(fields=("kind", "subject"), condition=Q(released_at__isnull=True),
                                    name="coordinator_claim_open"),
        )


class CircleOfficeSetAside(models.Model):
    # "Put it away": an acceptance of a Circle Coordinator's office that nobody wants any more.
    #
    # Plain data (core/circle_recovery.py). The proposal and the acceptance stay in the record as they were.
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    assignment = models.OneToOneField("core.contextualroleassignment", on_delete=models.PROTECT, related_name="+")
    person = models.ForeignKey("core.identity", on_delete=models.PROTECT, related_name="+")
    set_aside_at = models.DateTimeField()

    class Meta:
        default_permissions = ()


class ScheduledClassChange(models.Model):
    # One edit of a scheduled class: who made it, when, and which of its facts changed. Plain data. Home tells the
    # Educator of a Coordinator's edit, and the Circle's Coordinators of the Educator's (core/class_changes.py).
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    delivery = models.ForeignKey("core.scheduledcourse", on_delete=models.PROTECT, related_name="+")
    actor = models.ForeignKey("core.identity", on_delete=models.PROTECT, related_name="+")
    changed_at = models.DateTimeField()
    what = models.CharField(max_length=200)

    class Meta:
        default_permissions = ()


class CourseTeachingRequest(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    actor = models.ForeignKey("core.identity", on_delete=models.PROTECT, related_name="+")
    request = models.UUIDField()
    interest = models.ForeignKey("core.courseteachinginterest", on_delete=models.PROTECT, related_name="+")

    class Meta:
        default_permissions = ()
        constraints = (
            models.UniqueConstraint(fields=("actor", "request"), name="teaching_interest_request"),
        )


class DeliveryZone(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    actor = models.ForeignKey("core.identity", on_delete=models.PROTECT, related_name="+")
    enterer = models.ForeignKey("core.identity", on_delete=models.PROTECT, related_name="+")
    authority = models.TextField()
    occurred_at = models.DateTimeField()
    request = models.UUIDField()
    fingerprint = models.CharField(max_length=64, null=True, blank=True)
    composer = models.ForeignKey(
        "core.identity", on_delete=models.PROTECT, related_name="+", null=True, blank=True
    )
    appointment = models.ForeignKey("core.deliveryeducator", on_delete=models.PROTECT, related_name="+")
    zone = models.TextField()

    class Meta:
        default_permissions = ()
        constraints = [
            models.UniqueConstraint(fields=("actor", "request"), name="sc_z_retry"),
            models.CheckConstraint(
                condition=Q(authority__regex=r"\S", fingerprint__regex=r"^[0-9a-f]{64}$"), name="sc_z_proof"
            ),
            models.UniqueConstraint(fields=("appointment",), name="sc_zone_once"),
            models.CheckConstraint(condition=Q(zone__regex=r"^[A-Za-z0-9_+/-]+$"), name="sc_zone_name"),
        ]


class DeliveryReading(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    actor = models.ForeignKey("core.identity", on_delete=models.PROTECT, related_name="+")
    enterer = models.ForeignKey("core.identity", on_delete=models.PROTECT, related_name="+")
    authority = models.TextField()
    occurred_at = models.DateTimeField()
    request = models.UUIDField()
    fingerprint = models.CharField(max_length=64, null=True, blank=True)
    composer = models.ForeignKey(
        "core.identity", on_delete=models.PROTECT, related_name="+", null=True, blank=True
    )
    delivery = models.ForeignKey("core.scheduledcourse", on_delete=models.PROTECT, related_name="+")
    source_revision = models.ForeignKey(
        "core.coursecollectionrevision", on_delete=models.PROTECT, related_name="+"
    )
    predecessor = models.ForeignKey("self", on_delete=models.PROTECT, related_name="+", null=True, blank=True)
    size = models.IntegerField()
    personal = models.BooleanField()

    class Meta:
        default_permissions = ()
        constraints = [
            models.UniqueConstraint(fields=("actor", "request"), name="sc_r_retry"),
            models.CheckConstraint(condition=Q(personal=True) | Q(fingerprint__isnull=False),
                                   name="sc_shared_reading_proof"),
            models.CheckConstraint(
                condition=Q(authority__regex=r"\S", fingerprint__regex=r"^[0-9a-f]{64}$"), name="sc_r_proof"
            ),
            models.UniqueConstraint(
                fields=("delivery",), condition=Q(predecessor__isnull=True, personal=False), name="sc_read_root"
            ),
            models.UniqueConstraint(
                fields=("predecessor",), condition=Q(predecessor__isnull=False), name="sc_read_next"
            ),
            models.CheckConstraint(
                condition=Q(personal=False) | Q(predecessor__isnull=True), name="sc_read_shape"
            ),
            models.CheckConstraint(condition=Q(size__gte=0), name="sc_read_size"),
        ]


class DeliveryReadingItem(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    revision = models.ForeignKey("core.deliveryreading", on_delete=models.PROTECT, related_name="+")
    position = models.IntegerField()
    document = models.ForeignKey(
        "core.librarydocument", on_delete=models.PROTECT, related_name="+", to_field="document_key"
    )
    publication_number = models.IntegerField()
    level = models.TextField()
    session = models.ForeignKey(
        "core.coursesession", on_delete=models.PROTECT, related_name="+", null=True, blank=True
    )
    declarations = models.JSONField(default=dict, blank=True)

    class Meta:
        default_permissions = ()
        constraints = [
            models.UniqueConstraint(fields=("revision", "position"), name="sc_read_position"),
            models.UniqueConstraint(fields=("revision", "document"), name="sc_read_document"),
            models.CheckConstraint(
                condition=Q(position__gt=0, publication_number__gt=0), name="sc_read_positive"
            ),
            models.CheckConstraint(condition=Q(level__in=("REQUIRED", "RECOMMENDED")), name="sc_read_level"),
            models.CheckConstraint(condition=Q(declarations__contains={}), name="sc_read_declarations"),
        ]


class CourseEnrolment(models.Model):
    # Null on pre-expansion acceptances. Do not infer a missing launch plan.
    recorded_at = models.DateTimeField(null=True)
    calendar_zone = models.TextField(null=True)
    accepted_on = models.DateField(null=True)
    planned_start = models.DateField(null=True)
    scheduled_last = models.DateField(null=True)
    duration_days = models.IntegerField(null=True)
    original_expected = models.DateField(null=True)
    multiplier = models.IntegerField(null=True)
    policy_source = models.TextField(null=True)
    outer_day = models.DateField(null=True)
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    actor = models.ForeignKey("core.identity", on_delete=models.PROTECT, related_name="+")
    enterer = models.ForeignKey("core.identity", on_delete=models.PROTECT, related_name="+")
    authority = models.TextField()
    occurred_at = models.DateTimeField()
    request = models.UUIDField()
    fingerprint = models.CharField(max_length=64, null=True, blank=True)
    delivery = models.ForeignKey("core.scheduledcourse", on_delete=models.PROTECT, related_name="+")
    learner = models.ForeignKey("core.identity", on_delete=models.PROTECT, related_name="+")
    membership = models.ForeignKey("core.organismmembership", on_delete=models.PROTECT, related_name="+")
    accepted_release = models.ForeignKey("core.courserelease", on_delete=models.PROTECT, related_name="+")
    reading_revision = models.ForeignKey("core.deliveryreading", on_delete=models.PROTECT, related_name="+")
    consent_text = models.TextField()
    explanation_document = models.ForeignKey(
        "core.librarydocument",
        on_delete=models.PROTECT,
        related_name="+",
        null=True,
        blank=True,
        to_field="document_key",
    )
    explanation_publication = models.IntegerField(null=True, blank=True)
    outcome_circle = models.ForeignKey("core.circle", on_delete=models.PROTECT, related_name="+")
    evaluation_purpose = models.TextField()
    ended_at = models.DateTimeField(null=True, blank=True)
    end_kind = models.TextField(null=True, blank=True)
    end_actor = models.ForeignKey(
        "core.identity", on_delete=models.PROTECT, related_name="+", null=True, blank=True
    )
    end_authority = models.TextField(null=True, blank=True)
    end_request = models.UUIDField(null=True, blank=True)
    end_fingerprint = models.CharField(null=True, blank=True, max_length=64)

    class Meta:
        default_permissions = ()
        indexes = [
            models.Index(fields=["learner", "delivery"], name="sc_learner_run"),
            models.Index(fields=["learner", "occurred_at"], name="sc_learner_time"),
        ]
        constraints = [
            models.UniqueConstraint(fields=("actor", "request"), name="sc_e_retry"),
            models.CheckConstraint(
                condition=Q(authority__regex=r"\S", fingerprint__regex=r"^[0-9a-f]{64}$"), name="sc_e_proof"
            ),
            models.CheckConstraint(
                condition=Q(
                    ended_at__isnull=True,
                    end_kind__isnull=True,
                    end_actor__isnull=True,
                    end_authority__isnull=True,
                    end_request__isnull=True,
                    end_fingerprint__isnull=True,
                )
                | Q(
                    ended_at__isnull=False,
                    end_kind__isnull=False,
                    end_actor__isnull=False,
                    end_authority__isnull=False,
                    end_request__isnull=False,
                    end_fingerprint__isnull=False,
                ),
                name="sc_end_complete",
            ),
            models.CheckConstraint(
                condition=Q(ended_at__isnull=True) | Q(ended_at__gte=models.F("occurred_at")),
                name="sc_end_order",
            ),
            models.CheckConstraint(
                condition=Q(end_kind__isnull=True) | Q(end_kind__in=("WITHDRAWN", "COMPLETED")),
                name="sc_end_kind",
            ),
            models.UniqueConstraint(
                fields=("end_actor", "end_request"), condition=Q(end_request__isnull=False), name="sc_end_retry"
            ),
            models.CheckConstraint(
                condition=Q(ended_at__isnull=True)
                | Q(end_authority__regex=r"\S", end_fingerprint__regex=r"^[0-9a-f]{64}$"),
                name="sc_end_proof",
            ),
            models.CheckConstraint(condition=Q(consent_text__regex=r"\S"), name="sc_consent"),
            models.CheckConstraint(
                condition=Q(explanation_document__isnull=True, explanation_publication__isnull=True)
                | Q(
                    explanation_document__isnull=False,
                    explanation_publication__isnull=False,
                    explanation_publication__gt=0,
                ),
                name="sc_explanation_positive",
            ),
            models.CheckConstraint(condition=Q(evaluation_purpose="Feedback"), name="sc_enrol_feedback"),
            models.CheckConstraint(
                condition=Q(actor=models.F("learner"), enterer=models.F("learner")), name="sc_self"
            ),
        ]


class CourseFeedback(models.Model):
    enrolment = models.OneToOneField(CourseEnrolment, primary_key=True, on_delete=models.PROTECT, related_name="+")
    answer = models.TextField()
    saved_at = models.DateTimeField()

    class Meta:
        default_permissions = ()


class _TakingAct(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    taking = models.ForeignKey(CourseEnrolment, on_delete=models.PROTECT, related_name="+")
    actor = models.ForeignKey(Identity, on_delete=models.PROTECT, related_name="+")
    membership = models.ForeignKey(OrganismMembership, on_delete=models.PROTECT, related_name="+")
    request = models.UUIDField()
    occurred_at = models.DateTimeField()
    recorded_at = models.DateTimeField()
    decision_on = models.DateField()
    prior_phase = models.TextField()
    prior_day = models.DateField()

    class Meta:
        abstract = True
        default_permissions = ()
        constraints = [
            models.UniqueConstraint(fields=("actor", "request"), name="%(class)s_retry"),
        ]


class PersonalExtension(_TakingAct):
    chosen_on = models.DateField()

    class Meta(_TakingAct.Meta):
        constraints = _TakingAct.Meta.constraints + [
            models.UniqueConstraint(fields=("taking", "chosen_on"), name="personal_extension_day"),
        ]


class PersonalFinalDate(_TakingAct):
    chosen_on = models.DateField()
    earliest_on = models.DateField()
    latest_on = models.DateField()
    shortening_confirmed = models.BooleanField()

    class Meta(_TakingAct.Meta):
        constraints = _TakingAct.Meta.constraints + [
            models.UniqueConstraint(fields=("taking",), name="personal_final_once"),
        ]


class PersonalFinish(_TakingAct):
    class Meta(_TakingAct.Meta):
        constraints = _TakingAct.Meta.constraints + [
            models.UniqueConstraint(fields=("taking",), name="personal_finish_once"),
        ]


class CourseWithdrawal(_TakingAct):
    cause = models.TextField()

    class Meta(_TakingAct.Meta):
        constraints = _TakingAct.Meta.constraints + [
            models.UniqueConstraint(fields=("taking",), name="course_withdrawal_once"),
            models.CheckConstraint(condition=Q(cause__in=("LEARNER", "DEPARTURE")), name="course_withdrawal_cause"),
        ]


class CourseDateObservation(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    taking = models.ForeignKey(CourseEnrolment, on_delete=models.PROTECT, related_name="+")
    endpoint = models.TextField()
    effective_at = models.DateTimeField()
    effective_on = models.DateField()
    recorded_at = models.DateTimeField()
    boundary = models.TextField()
    calendar_zone = models.TextField()
    release_reference = models.UUIDField()
    definition_reference = models.TextField()
    planned_on = models.DateField(null=True)
    actual_on = models.DateField(null=True)
    variance_days = models.IntegerField(null=True)
    absent_reason = models.TextField(null=True)
    cause = models.TextField()
    withdrawn = models.BooleanField()
    teaching_started = models.BooleanField()
    move_count = models.IntegerField(null=True)

    class Meta:
        default_permissions = ()
        constraints = [
            models.UniqueConstraint(fields=("taking", "endpoint"), name="course_date_endpoint"),
            models.CheckConstraint(condition=Q(endpoint__in=("START", "END")), name="course_date_kind"),
            models.CheckConstraint(condition=Q(recorded_at__gte=models.F("effective_at")), name="course_date_order"),
        ]


class SecondStep(models.Model):
    """Mutable authenticator state, separate from the permanent Identity history."""
    identity = models.OneToOneField(Identity, on_delete=models.CASCADE, primary_key=True)
    key_version = models.PositiveIntegerField(null=True)
    sealed = models.BinaryField(null=True)
    last_step = models.BigIntegerField(null=True)
    session_tag = models.UUIDField(null=True)
    # A new password check supersedes this person's earlier unfinished sign-in.
    challenge = models.UUIDField(null=True)
    challenge_epoch = models.PositiveBigIntegerField(null=True)
    challenge_until = models.DateTimeField(null=True)
    challenge_misses = models.PositiveSmallIntegerField(default=0)
    misses = models.JSONField(default=list)
    blocked_until = models.DateTimeField(null=True)
    # Blocks since the last good code. Each doubles the next block.
    locks = models.PositiveSmallIntegerField(default=0)
    # Set by the operator's request for a person with no phone and no codes. A good code clears it.
    reset_requested_at = models.DateTimeField(null=True)
    # A separate change can be abandoned without disabling the live authenticator.
    pending = models.UUIDField(null=True)
    pending_epoch = models.PositiveBigIntegerField(null=True)
    pending_until = models.DateTimeField(null=True)
    pending_version = models.PositiveIntegerField(null=True)
    pending_sealed = models.BinaryField(null=True)
    pending_step = models.BigIntegerField(null=True)
    pending_misses = models.PositiveSmallIntegerField(default=0)
    pending_digests = models.JSONField(default=list)

    class Meta:
        default_permissions = ()
        constraints = [
            models.CheckConstraint(
                condition=Q(sealed__isnull=True, key_version__isnull=True,
                            last_step__isnull=True, session_tag__isnull=True)
                | Q(sealed__isnull=False, key_version__isnull=False, key_version__gt=0,
                    last_step__isnull=False, session_tag__isnull=False),
                name="second_step_complete_authenticator",
            ),
            models.CheckConstraint(condition=Q(challenge_misses__lte=5, pending_misses__lte=5),
                                   name="second_step_attempt_bounds"),
        ]


class SecondStepRecoveryCode(models.Model):
    """Only unused recovery digests exist here."""
    owner = models.ForeignKey(SecondStep, on_delete=models.CASCADE, related_name="recovery_codes")
    digest = models.CharField(max_length=64, editable=False)

    class Meta:
        default_permissions = ()
        constraints = [
            models.UniqueConstraint(fields=("owner", "digest"), name="second_step_unique_recovery"),
        ]


class SecondStepTransition(IdentityTransition):
    """The six two-factor events, appended to the person's Identity history.

    They change no access state and are not password changes.
    """
    class Event(models.TextChoices):
        ENABLE = "second_step_enabled", "Second step enabled"
        DISABLE = "second_step_disabled", "Second step disabled"
        PHONE = "authenticator_replaced", "Authenticator replaced"
        CODES = "recovery_codes_replaced", "Recovery codes replaced"
        RECOVERY = "recovery_code_used", "Recovery code used"
        RESET = "second_step_reset", "Second step removed by an operator's reset"

    class Meta:
        proxy = True
        default_permissions = ()

    def clean_fields(self, exclude=None):
        # The parent choices describe the older lifecycle actions only. This writer
        # accepts exactly its six events. Keep all other parent and chain checks.
        if self.action not in self.Event.values:
            raise ValidationError({"action": "Unknown second-step event"})
        super().clean_fields(exclude={*(exclude or ()), "action"})


class FoundingAnswers(models.Model):
    """Germinate's answers about an organisation's governing document, kept as plain data until Birth records them.

    One row for each organisation.
    """
    # Germinate's answers about the governing document. Plain application data, kept until
    # Birth records them as law (capture TK1). One row for each organisation, never replaced.
    living_organism = models.OneToOneField(LivingOrganism, on_delete=models.PROTECT, primary_key=True,
                                           related_name="+")
    document_title = models.CharField(max_length=200)
    document_date = models.DateField()
    smallest_board = models.PositiveSmallIntegerField(null=True)
    board_seats = models.PositiveSmallIntegerField(null=True)
    # Who agreed the document, as the founder says at Germinate. Empty on a row kept before the question was asked.
    agreed_by = models.CharField(max_length=20, blank=True, default="", db_default="")
    # Which resolution agreed it, as the founder's minutes name it. Empty where the founder does not know.
    agreed_resolution = models.CharField(max_length=300, blank=True, default="", db_default="")
    # "Are you yourself on that Board?": yes, no or not_yet, as the founder says where there is a Board. Only "yes"
    # seats them. Empty where there is no Board, and on a row kept before the question was asked (migration 0302).
    founder_on_board = models.CharField(max_length=8, blank=True, default="", db_default="")

    class Meta:
        default_permissions = ()
        constraints = [
            models.CheckConstraint(condition=~Q(document_title=""), name="founding_answers_title_given"),
            models.CheckConstraint(
                # Both numbers or neither. A comparison with nothing would pass, so each is named.
                condition=Q(smallest_board__isnull=True, board_seats__isnull=True)
                | Q(smallest_board__isnull=False, board_seats__isnull=False,
                    smallest_board__gte=1, board_seats__gte=models.F("smallest_board")),
                name="founding_answers_board_numbers"),
        ]


class BoardSeatOffer(models.Model):
    # One row each time an Organisation Coordinator offers a member a seat on the Board: to whom, which
    # seat, by whom and when, and the member's own "no" if they give one. Plain application data, as an
    # invitation is (capture TU5): it seats nobody. The seat is main's own request and decision.
    offer_uuid = models.UUIDField(default=uuid.uuid4, editable=False, unique=True)
    living_organism = models.ForeignKey(LivingOrganism, on_delete=models.PROTECT, related_name="+")
    membership = models.ForeignKey(OrganismMembership, on_delete=models.PROTECT, related_name="+")
    seat_rule_uuid = models.UUIDField()
    seat_id = models.CharField(max_length=64)
    offered_at = models.DateTimeField()
    offered_by = models.ForeignKey(Identity, on_delete=models.PROTECT, related_name="+")
    declined_at = models.DateTimeField(null=True, blank=True)
    # Who took the offer back, where the Organisation Coordinator withdrew it. Then declined_at is the day it
    # closed, and the member declined nothing (migration 0241).
    withdrawn_by = models.ForeignKey(Identity, on_delete=models.PROTECT, related_name="+", null=True, blank=True)
    # Where the constitution says the members choose trustees: the day they chose this person.
    members_chose_on = models.DateField(null=True, blank=True)
    # Once the Board can vote: the Board's carried decision that chose this person, its Topic and its day.
    board_result_uuid = models.UUIDField(null=True, blank=True)
    board_thread_uuid = models.UUIDField(null=True, blank=True)
    board_decided_at = models.DateTimeField(null=True, blank=True)
    # The trustees filled a place the members will fill at their next meeting.
    until_next_meeting = models.BooleanField(default=False)
    # The Organisation Coordinator placed this person because the Board had too few trustees to vote:
    # how many trustees were seated when the offer was made. Empty for every other offer.
    placed_with = models.PositiveSmallIntegerField(null=True, blank=True)

    class Meta:
        default_permissions = ()
        # One vote, one offer, ever: a declined offer has used its vote (direction 140, migration 0199).
        constraints = [models.UniqueConstraint(fields=["board_result_uuid"], condition=Q(board_result_uuid__isnull=False),
                                               name="board_seat_offer_one_per_vote")]


class BoardSeatTerm(models.Model):
    # When a trustee's term ends, as an Organisation Coordinator recorded it: one row each time it is set
    # or changed, never edited, so the earlier date, who changed it and when are kept. The newest row for a
    # person and seat is the one shown. Plain application data: it tells and reminds, and removes nobody.
    living_organism = models.ForeignKey(LivingOrganism, on_delete=models.PROTECT, related_name="+")
    membership = models.ForeignKey(OrganismMembership, on_delete=models.PROTECT, related_name="+")
    seat_rule_uuid = models.UUIDField()
    seat_id = models.CharField(max_length=64)
    ends_on = models.DateField(null=True, blank=True)
    # The Coordinator said the constitution sets no term. Then there is no date.
    no_term = models.BooleanField(default=False)
    recorded_at = models.DateTimeField()
    recorded_by = models.ForeignKey(Identity, on_delete=models.PROTECT, related_name="+")
    # A renewal is a new term for the same person in the same seat, and says how they were chosen again,
    # as an offer does: by the Board's carried decision, or by the members on a day.
    renewal = models.BooleanField(default=False)
    board_result_uuid = models.UUIDField(null=True, blank=True)
    board_thread_uuid = models.UUIDField(null=True, blank=True)
    board_decided_at = models.DateTimeField(null=True, blank=True)
    members_chose_on = models.DateField(null=True, blank=True)

    class Meta:
        default_permissions = ()
        constraints = [
            models.CheckConstraint(condition=Q(ends_on__isnull=False, no_term=False) | Q(ends_on__isnull=True, no_term=True),
                                   name="board_seat_term_date_or_none"),
            # One vote, one renewal (direction 140, migration 0199).
            models.UniqueConstraint(fields=["board_result_uuid"], condition=Q(board_result_uuid__isnull=False),
                                    name="board_seat_term_one_per_vote"),
        ]


class BoardVoteSubject(models.Model):
    # What a Board vote about a seat is about, kept when its Topic is started and never edited: the act
    # (fill, renew or end), the seat, the person, and the last day or the term. The words the trustees vote
    # on are written from it and kept here. Plain application data, as a seat offer is (direction 129).
    thread_uuid = models.UUIDField(unique=True)
    living_organism = models.ForeignKey(LivingOrganism, on_delete=models.PROTECT, related_name="+")
    act = models.CharField(max_length=8)
    seat_rule_uuid = models.UUIDField()
    seat_id = models.CharField(max_length=64)
    membership = models.ForeignKey(OrganismMembership, on_delete=models.PROTECT, related_name="+")
    last_day = models.DateField(null=True, blank=True)
    term_ends_on = models.DateField(null=True, blank=True)
    no_term = models.BooleanField(default=False)
    words = models.TextField()
    # Which entry of the record a change of date is about: the newest one when the question was put (direction 347).
    changes_term = models.ForeignKey(BoardSeatTerm, on_delete=models.PROTECT, null=True, blank=True, related_name="+")
    started_by = models.ForeignKey(Identity, on_delete=models.PROTECT, related_name="+")
    started_at = ClockDateTimeField(auto_now_add=True)

    class Meta:
        default_permissions = ()
        constraints = [models.CheckConstraint(condition=Q(act__in=["fill", "renew", "end"]),
                                              name="board_vote_subject_act")]


class ApplyWelcome(models.Model):
    """Ordinary invitation copy, independent of the constitutional record."""

    living_organism = models.OneToOneField(LivingOrganism, on_delete=models.PROTECT, related_name="+",
                                           primary_key=True)
    visible = models.BooleanField()
    why = models.CharField(max_length=255, blank=True)
    revision = models.UUIDField(default=uuid.uuid4, editable=False)

    class Meta:
        default_permissions = ()
        constraints = [
            models.CheckConstraint(condition=~Q(why__regex=r"[\r\n\u0085\u2028\u2029]"),
                                   name="apply_welcome_one_line"),
        ]


class ApplyLinkReplacement(models.Model):
    # One row each time an organisation replaces its Apply link: who and when. Plain application
    # data (capture TU5), added to and never edited. The highest serial is the current link; an
    # organisation with no row is still on the link it was first given.
    living_organism = models.ForeignKey(LivingOrganism, on_delete=models.PROTECT, related_name="+")
    serial = models.PositiveIntegerField()
    replaced_at = models.DateTimeField()
    replaced_by = models.ForeignKey(Identity, on_delete=models.PROTECT, related_name="+")

    class Meta:
        default_permissions = ()
        constraints = [
            models.UniqueConstraint(fields=["living_organism", "serial"], name="apply_link_replacement_serial_once"),
            models.CheckConstraint(condition=Q(serial__gte=1), name="apply_link_replacement_serial_from_one"),
        ]


class ConstitutionTemplate(models.Model):
    # What INTEVIA knows of one jurisdiction's usual constitution: its clauses in order with their
    # other headings, what each clause may tell INTEVIA, and its words for a trustee, a bylaw and an
    # annual meeting. Plain data, edited by the INTEVIA Operations Circle's Coordinator in the admin
    # with no release (captures VO3, VP4). Versioned with dates of effect, as a tax table is: a change
    # is a new row, and an import remembers the row that read it.
    jurisdiction = models.CharField(max_length=40)
    label = models.CharField(max_length=80)
    version = models.PositiveIntegerField()
    in_effect_from = models.DateField()
    in_effect_until = models.DateField(null=True, blank=True)
    offered = models.BooleanField(default=False, db_default=False)
    content = models.JSONField()
    note = models.TextField(blank=True, default="", db_default="")

    class Meta:
        ordering = ("label", "-version")
        constraints = [
            models.UniqueConstraint(fields=["jurisdiction", "version"], name="constitution_template_version_once"),
            models.CheckConstraint(condition=Q(version__gte=1), name="constitution_template_version_from_one"),
            models.CheckConstraint(
                condition=Q(in_effect_until__isnull=True) | Q(in_effect_until__gte=models.F("in_effect_from")),
                name="constitution_template_dates_in_order"),
        ]

    def __str__(self):
        return f"{self.label}, version {self.version}"


class ConstitutionFile(models.Model):
    # The founder's own file, kept as the original from the moment INTEVIA reads it, and never
    # changed afterwards. Its bytes live in the database so that the one backup covers them (capture VN7).
    living_organism = models.ForeignKey(LivingOrganism, on_delete=models.PROTECT, related_name="+")
    sha256 = models.CharField(max_length=64)
    name = models.CharField(max_length=200)
    kind = models.CharField(max_length=4)
    size = models.PositiveIntegerField()
    content = models.BinaryField()
    added_by = models.ForeignKey(Identity, on_delete=models.PROTECT, related_name="+")
    added_at = models.DateTimeField()

    class Meta:
        default_permissions = ()
        constraints = [
            models.UniqueConstraint(fields=["living_organism", "sha256"], name="constitution_file_once"),
            models.CheckConstraint(condition=Q(kind__in=("pdf", "docx")), name="constitution_file_kind"),
            models.CheckConstraint(condition=Q(size__gte=1, size__lte=10485760), name="constitution_file_size"),
        ]


class ConstitutionImport(models.Model):
    # One reading of one file: INTEVIA's copy, which the founder checks and then approves. Plain
    # application data until Birth records it as law. It names the template version that read it.
    living_organism = models.ForeignKey(LivingOrganism, on_delete=models.PROTECT, related_name="+")
    file = models.ForeignKey(ConstitutionFile, on_delete=models.PROTECT, related_name="+")
    jurisdiction = models.CharField(max_length=40)
    template = models.ForeignKey(ConstitutionTemplate, on_delete=models.PROTECT, related_name="+", null=True)
    title = models.CharField(max_length=200, blank=True, default="", db_default="")
    pages = models.PositiveIntegerField(null=True)
    before_the_first_clause = models.TextField(blank=True, default="", db_default="")
    could_not = models.JSONField(default=list)
    # How many clauses INTEVIA itself found, whatever the founder has split, joined or added since. Empty on an older copy.
    clauses_found = models.PositiveIntegerField(null=True)
    # Which edition of INTEVIA's reader the questions come from. An open copy of an earlier one is compared before it is approved.
    read_by = models.CharField(max_length=20, blank=True, default="", db_default="")
    read_at = models.DateTimeField()
    approved_at = models.DateTimeField(null=True)
    approved_by = models.ForeignKey(Identity, on_delete=models.PROTECT, related_name="+", null=True)
    statement = models.TextField(blank=True, default="", db_default="")
    set_aside_at = models.DateTimeField(null=True)

    class Meta:
        default_permissions = ()
        constraints = [
            # One copy being checked at a time for an organisation.
            models.UniqueConstraint(fields=["living_organism"],
                                    condition=Q(approved_at__isnull=True, set_aside_at__isnull=True),
                                    name="constitution_import_one_open"),
            models.CheckConstraint(condition=Q(approved_at__isnull=True) | Q(approved_by__isnull=False),
                                   name="constitution_import_approved_by_someone"),
        ]


class ConstitutionClause(models.Model):
    # One clause of INTEVIA's copy. The words as read are kept beside the words as they now stand,
    # so the record can always say whether a person changed them.
    reading = models.ForeignKey(ConstitutionImport, on_delete=models.PROTECT, related_name="clauses")
    position = models.PositiveIntegerField()
    number = models.CharField(max_length=40)
    heading = models.CharField(max_length=300, blank=True, default="", db_default="")
    page = models.PositiveIntegerField(null=True)
    kind = models.CharField(max_length=40, blank=True, default="", db_default="")
    words_read = models.TextField(blank=True, default="", db_default="")
    words = models.TextField(blank=True, default="", db_default="")
    unsure = models.JSONField(default=list)
    checked = models.BooleanField(default=False, db_default=False)
    added_by_person = models.BooleanField(default=False, db_default=False)
    left_out_note = models.TextField(blank=True, default="", db_default="")
    last_page = models.PositiveIntegerField(null=True)
    # Why INTEVIA thinks this may be no clause at all: an address, or a contents list. Empty where it has no such doubt.
    doubted = models.TextField(blank=True, default="", db_default="")
    # What the founder did to this clause: split it, or joined another to it. Told as theirs, and never as INTEVIA's doubt.
    by_person = models.JSONField(default=list, db_default=models.Value([], output_field=models.JSONField()))
    # The small heading a clause with no heading of its own stands under. It says whose meeting a rule is about, so that the
    # clause can be read again when its words change.
    section = models.TextField(blank=True, default="", db_default="")

    @property
    def pages(self):
        """"page 4", "pages 4 and 5" or "pages 4 to 7": every page the clause stands on. Empty for a Word file."""
        first, last = self.page, self.last_page or self.page
        if not first or last <= first:
            return f"page {first}" if first else ""
        return f"pages {first} {'and' if last == first + 1 else 'to'} {last}"

    class Meta:
        default_permissions = ()
        ordering = ("position",)
        constraints = [
            models.UniqueConstraint(fields=["reading", "position"], name="constitution_clause_position_once"),
        ]


class ConstitutionFact(models.Model):
    # One thing INTEVIA found, with the sentence it was read from. A suggestion until a person
    # answers it: confirmed is empty until then, and no form is ever filled from an unanswered one.
    reading = models.ForeignKey(ConstitutionImport, on_delete=models.PROTECT, related_name="facts")
    clause = models.ForeignKey(ConstitutionClause, on_delete=models.PROTECT, related_name="facts", null=True)
    key = models.CharField(max_length=40)
    label = models.CharField(max_length=80)
    found = models.TextField()
    quote = models.TextField(blank=True, default="", db_default="")
    confirmed = models.BooleanField(null=True)
    entered = models.TextField(blank=True, default="", db_default="")
    # What the person says that the clause means, where its words can be read in two ways (constitution_import.MEANINGS). Empty
    # until they say it, and for every other rule.
    meaning = models.CharField(max_length=32, blank=True, default="", db_default="")
    # What was read and cannot be right ("1215"). It is shown and never offered, so "found" is then empty and
    # nothing can use it. Where both are empty, INTEVIA looked for something usual and did not find it (direction 222).
    read_as = models.TextField(blank=True, default="", db_default="")
    # Why it is not offered, in one sentence. Empty where the number itself cannot be right (direction 237).
    why = models.TextField(blank=True, default="", db_default="")
    # The heading and the words of the clause that the answer was given to. An answer holds only for them (direction 266).
    given_to = models.TextField(blank=True, default="", db_default="")
    # Why this is asked again, with the answer that was given before. Empty once it is answered.
    asked_again = models.TextField(blank=True, default="", db_default="")

    class Meta:
        default_permissions = ()
        ordering = ("id",)


class VotingRuleChoice(models.Model):
    """What people have said about one fact read from the constitution, where the words left it open: whose rule it
    is, the Board's or the members', and how a share is rounded to a whole person. Each answer has its own person and
    moment. An old answer whose person is not known is marked as unnamed (migration 0258). The table has checks and no
    guard, so an answer can be given again."""

    fact = models.OneToOneField(ConstitutionFact, on_delete=models.PROTECT, primary_key=True, related_name="choice")
    whose = models.CharField(max_length=8, blank=True, default="", db_default="")
    # How a share is rounded to a whole person, where the clause gives a number or a share, whichever is greater,
    # and does not say (direction 172). INTEVIA never chooses it.
    rounding = models.CharField(max_length=8, blank=True, default="", db_default="")
    # Two answers, two people, two moments (migration 0258): neither answer takes the name or the date of the other.
    whose_by = models.ForeignKey(Identity, null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    whose_at = models.DateTimeField(null=True, blank=True)
    rounding_by = models.ForeignKey(Identity, null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    rounding_at = models.DateTimeField(null=True, blank=True)
    # Set only by migration 0258, on an old row that held both answers and one name: that answer is credited to nobody
    # until it is answered again (finding 56).
    whose_unnamed = models.BooleanField(default=False, db_default=False)
    rounding_unnamed = models.BooleanField(default=False, db_default=False)

    class Meta:
        default_permissions = ()
        constraints = [models.CheckConstraint(condition=Q(whose__in=["", "BOARD", "MEMBERS"]),
                                              name="voting_rule_choice_whose"),
                       models.CheckConstraint(condition=Q(whose="", whose_by__isnull=True, whose_at__isnull=True) | (
                           ~Q(whose="") & Q(whose_by__isnull=False, whose_at__isnull=False)), name="voting_rule_choice_whose_said"),
                       models.CheckConstraint(condition=Q(rounding="", rounding_by__isnull=True, rounding_at__isnull=True) | (
                           ~Q(rounding="") & Q(rounding_by__isnull=False, rounding_at__isnull=False)), name="voting_rule_choice_rounding_said"),
                       models.CheckConstraint(condition=Q(rounding__in=["", "UP", "DOWN", "NEAREST"]),
                                              name="voting_rule_choice_rounding")]


class EarlierClauseAnswer(models.Model):
    fact = models.ForeignKey(ConstitutionFact, on_delete=models.PROTECT, related_name="+")
    answer = models.CharField(max_length=8)
    value = models.CharField(max_length=8)
    speaker = models.ForeignKey(Identity, on_delete=models.PROTECT, related_name="+")
    said_at = models.DateTimeField()
    unnamed = models.BooleanField()

    class Meta:
        default_permissions = ()


class VotingRuleCheck(models.Model):
    """A voting rule that a named person has said is right, beside the whole clause (direction 196, capture XF).

    INTEVIA follows a rule of a constitution only after a person who knows the constitution says it is right.
    Each row is one such saying, for one body and one line: who, when, the rule in main's own values, and the
    clause's exact words as they stood. The newest row of a body and line is the one that stands, and it falls
    away when its clause's words change (core/voting_rules.py, checked). A row with no clause says that INTEVIA
    found nothing in the constitution and that its usual rule is right. Plain application data, with no guard
    (rule KQ1): what main is sent is still decided by main's own check.
    """

    living_organism = models.ForeignKey(LivingOrganism, on_delete=models.PROTECT, related_name="+")
    body = models.CharField(max_length=8)
    line = models.CharField(max_length=12)
    clause = models.ForeignKey(ConstitutionClause, on_delete=models.PROTECT, related_name="+", null=True)
    clause_number = models.CharField(max_length=40, blank=True, default="", db_default="")
    clause_words = models.TextField(blank=True, default="", db_default="")
    rule = models.JSONField()
    checked_by = models.ForeignKey(Identity, on_delete=models.PROTECT, related_name="+")
    checked_at = ClockDateTimeField(auto_now_add=True)

    class Meta:
        default_permissions = ()
        ordering = ("id",)
        constraints = [models.CheckConstraint(condition=Q(body__in=["BOARD", "MEMBERS"]), name="voting_rule_check_body"),
                       models.CheckConstraint(condition=Q(line__in=["take_part", "carried"]) | Q(body="BOARD", line__in=["outside", "essentials"]),
                                              name="voting_rule_check_line")]


class LawParticulars(models.Model):
    """What a law's record needs and its words must not carry: plain data, with no guard (direction 117)."""

    resource = models.OneToOneField(LibraryResource, on_delete=models.PROTECT, primary_key=True,
                                    related_name="particulars")
    organism = models.ForeignKey(LivingOrganism, on_delete=models.PROTECT, related_name="+")
    law_class = models.CharField(max_length=16)
    family = models.CharField(max_length=16, blank=True)
    agreed_on = models.DateField(null=True, blank=True)
    entered_by = models.ForeignKey(Identity, on_delete=models.PROTECT, related_name="+")
    entered_at = ClockDateTimeField(auto_now_add=True)

    class Meta:
        default_permissions = ()


class OfficeHolderRecord(models.Model):
    """Who held a Board office before INTEVIA, as it travels from the Coordinator's entry to main's recognition."""

    # Plain application data, with no guard. The record itself is main's: the holder's confirmation and the
    # recognition are acts on the organisation's record, named here by their identifiers once they exist.
    record_uuid = models.UUIDField(unique=True, default=uuid.uuid4)
    living_organism = models.ForeignKey(LivingOrganism, on_delete=models.PROTECT, related_name="+")
    office_uuid = models.UUIDField()
    code = models.CharField(max_length=64)
    holder = models.ForeignKey(Identity, on_delete=models.PROTECT, related_name="+")
    original_body = models.CharField(max_length=120)
    original_date = models.DateField()
    evidence = models.CharField(max_length=200)
    term_started = models.DateField()
    term_ends = models.DateField()
    entered_by = models.ForeignKey(Identity, on_delete=models.PROTECT, related_name="+")
    entered_at = ClockDateTimeField(auto_now_add=True)
    # Set when the holder confirms: the exact record main was given, word for word, and main's two identifiers.
    claim = models.JSONField(null=True, blank=True)
    consent_uuid = models.UUIDField(null=True, blank=True)
    confirmed_at = ClockDateTimeField(null=True, blank=True)
    # Set when the Organisation Coordinator records it.
    recognised_uuid = models.UUIDField(null=True, blank=True)
    recognised_at = ClockDateTimeField(null=True, blank=True)
    # A wrong entry is set aside, never edited, and a new one is made.
    set_aside_at = ClockDateTimeField(null=True, blank=True)

    class Meta:
        default_permissions = ()
        constraints = [
            models.UniqueConstraint(fields=["living_organism", "office_uuid"],
                                    condition=Q(recognised_at__isnull=True, set_aside_at__isnull=True),
                                    name="office_holder_record_one_open"),
        ]


class ServiceProject(models.Model):
    """A piece of shared work a Circle owns, made from a template: its leader, its dates and its state.

    Plain application data, with no guard (rule KQ1, direction 135). Whatever a project decides is recorded
    where decisions are: in a vote, or in main's governed records. core/service_projects.py is its only writer.
    """

    class Status(models.TextChoices):
        NOT_STARTED = "NOT_STARTED", "Not started"
        IN_PROGRESS = "IN_PROGRESS", "In progress"
        COMPLETE = "COMPLETE", "Complete"
        # Ended by a person before its work was done, and kept because work was done under it (ruling WH1).
        STOPPED = "STOPPED", "Stopped"

    class CompletedBy(models.TextChoices):
        PERSON = "PERSON", "A person"
        VOTE = "VOTE", "A vote"
        INTEVIA = "INTEVIA", "INTEVIA"

    project_uuid = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    living_organism = models.ForeignKey(LivingOrganism, on_delete=models.PROTECT, related_name="+")
    circle = models.ForeignKey(Circle, on_delete=models.PROTECT, related_name="service_projects")
    # The template that made it, and the one thing it is about. Together with the Circle they are the
    # project's fixed name: two people who look at the same moment make one project.
    template_key = models.CharField(max_length=60)
    template_version = models.PositiveSmallIntegerField()
    subject = models.CharField(max_length=120, blank=True, default="", db_default="")
    name = models.CharField(max_length=200)
    description = models.TextField(blank=True, default="", db_default="")
    # Who leads: a named person, or whoever holds an office (the work follows the office, capture AL).
    leader = models.ForeignKey(Identity, on_delete=models.PROTECT, related_name="+", null=True, blank=True)
    leader_office = models.CharField(max_length=64, blank=True, default="", db_default="")
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.NOT_STARTED,
                              db_default=Status.NOT_STARTED)
    created_at = ClockDateTimeField(auto_now_add=True)
    # Empty when INTEVIA started it on someone's first look.
    created_by = models.ForeignKey(Identity, on_delete=models.PROTECT, related_name="+", null=True, blank=True)
    started_at = models.DateTimeField(null=True, blank=True)
    due_at = models.DateTimeField(null=True, blank=True)
    ended_at = models.DateTimeField(null=True, blank=True)
    completed_how = models.CharField(max_length=8, choices=CompletedBy.choices, blank=True, default="", db_default="")
    completed_by = models.ForeignKey(Identity, on_delete=models.PROTECT, related_name="+", null=True, blank=True)
    stopped_at = models.DateTimeField(null=True, blank=True)
    stopped_by = models.ForeignKey(Identity, on_delete=models.PROTECT, related_name="+", null=True, blank=True)
    stopped_why = models.TextField(blank=True, default="", db_default="")
    # How `description` was written: plain sentences, or the marks of the text editor (migration 0372).
    grammar = models.CharField(max_length=40, default="plain", db_default="plain")

    class Meta:
        default_permissions = ()
        ordering = ("created_at", "id")
        constraints = [
            models.UniqueConstraint(fields=["circle", "template_key", "subject"], name="service_project_started_once"),
            models.CheckConstraint(condition=Q(status__in=["NOT_STARTED", "IN_PROGRESS", "COMPLETE", "STOPPED"]),
                                   name="service_project_state"),
            models.CheckConstraint(condition=~Q(status="STOPPED") | Q(stopped_by__isnull=False),
                                   name="service_project_stopped_by_someone"),
        ]


class ReviewRuleVote(models.Model):
    """The corrected voting rules a review of the constitution sent to the Board with its vote, and in which Topic.

    Plain application data, with no guard (rule KQ1). core/corrected_rules.py writes it when the Chair sends the
    review, in the same transaction as the Topic. Main reads it (migration 0207): a Board's vote may carry a
    corrected number only where it is this Topic's vote and this very change.
    """

    project = models.ForeignKey(ServiceProject, on_delete=models.PROTECT, related_name="rule_votes")
    thread_uuid = models.UUIDField(unique=True)
    patch = models.JSONField()
    sent_at = ClockDateTimeField(auto_now_add=True)

    class Meta:
        default_permissions = ()


class ServiceProjectActivity(models.Model):
    """One piece of a Service Project: one holder, who alone edits it (capture AH), and what they found.

    Plain application data, as its project is. `about_kind` and `about_id` name the one thing the activity
    is about, such as a clause of a constitution; a template reads them and the engine does not.
    """

    class Status(models.TextChoices):
        NOT_STARTED = "NOT_STARTED", "Not started"
        IN_PROGRESS = "IN_PROGRESS", "In progress"
        COMPLETE = "COMPLETE", "Complete"

    activity_uuid = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    project = models.ForeignKey(ServiceProject, on_delete=models.PROTECT, related_name="activities")
    position = models.PositiveIntegerField()
    title = models.CharField(max_length=300)
    # What to do, with the marks of the text editor (migration 0372).
    description = models.TextField(blank=True, default="", db_default="")
    # Who gave it to its holder, and when. It waits for that person's answer until they start it or put it back.
    given_by = models.ForeignKey(Identity, on_delete=models.PROTECT, related_name="+", null=True, blank=True)
    given_at = models.DateTimeField(null=True, blank=True)
    about_kind = models.CharField(max_length=40, blank=True, default="", db_default="")
    about_id = models.BigIntegerField(null=True, blank=True)
    holder = models.ForeignKey(Identity, on_delete=models.PROTECT, related_name="+", null=True, blank=True)
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.NOT_STARTED,
                              db_default=Status.NOT_STARTED)
    # The answers to the template's form, and the earlier answers kept each time the activity is reopened.
    answers = models.JSONField(default=dict)
    earlier = models.JSONField(default=list)
    planned_start = models.DateField(null=True, blank=True)
    planned_finish = models.DateField(null=True, blank=True)
    started_at = models.DateTimeField(null=True, blank=True)
    ended_at = models.DateTimeField(null=True, blank=True)
    completed_by = models.ForeignKey(Identity, on_delete=models.PROTECT, related_name="+", null=True, blank=True)
    created_at = ClockDateTimeField(auto_now_add=True)
    modified_at = ClockDateTimeField(auto_now=True)

    class Meta:
        default_permissions = ()
        ordering = ("position",)
        constraints = [
            models.CheckConstraint(condition=Q(planned_start__isnull=True) | Q(planned_finish__isnull=True) | Q(planned_finish__gte=models.F("planned_start")), name="service_activity_plan_order"),
            models.UniqueConstraint(fields=["project", "position"], name="service_project_activity_position_once"),
            models.CheckConstraint(condition=Q(status__in=["NOT_STARTED", "IN_PROGRESS", "COMPLETE"]),
                                   name="service_project_activity_status"),
        ]


class ServiceWork(models.Model):
    """What a Service Project made from a decision keeps: the vote it came from, and who was asked to lead it.

    Ordinary application data, with one check in the database (migration 0372): a row is written only by a person who
    sits on the Board now, for a vote of that Board that carried. core/service_work.py is its only writer.
    """

    project = models.OneToOneField(ServiceProject, on_delete=models.PROTECT, related_name="work")
    result_uuid = models.UUIDField()
    thread_uuid = models.UUIDField()
    board = models.ForeignKey(Circle, on_delete=models.PROTECT, related_name="+")
    #: One activity, shown as one page. False for a project with several.
    alone = models.BooleanField()
    #: True for stopped work whose decision has been started again.
    replaced = models.BooleanField(default=False, db_default=False)
    # Who gave the lead and when. `answered_at` is empty while the person given it has not started or put it back.
    given_by = models.ForeignKey(Identity, on_delete=models.PROTECT, related_name="+")
    given_at = models.DateTimeField()
    answered_at = models.DateTimeField(null=True, blank=True)
    # The committee or Circle that was asked to do the work. The project moves there on its yes.
    asked = models.ForeignKey(Circle, on_delete=models.PROTECT, related_name="+", null=True, blank=True)

    class Meta:
        default_permissions = ()
        constraints = [models.UniqueConstraint(fields=["result_uuid"], condition=Q(replaced=False),
                                               name="service_work_once_for_a_decision")]


class ServiceWorkStep(models.Model):
    """One thing that happened to work made from a decision, for its path. Kept when the work changes hands."""

    class Kind(models.TextChoices):
        STARTED = "STARTED", "Work started"
        GIVEN = "GIVEN", "Work given"
        TAKEN = "TAKEN", "Work taken"
        BEGUN = "BEGUN", "Work begun"
        PUT_BACK = "PUT_BACK", "Work put back"
        ASKED = "ASKED", "Asked to do the work"
        YES = "YES", "Said yes"
        NO = "NO", "Said no"
        FINISHED = "FINISHED", "Finished"
        REOPENED = "REOPENED", "Opened again"
        STOPPED = "STOPPED", "Stopped"

    project = models.ForeignKey(ServiceProject, on_delete=models.PROTECT, related_name="steps")
    activity = models.ForeignKey(ServiceProjectActivity, on_delete=models.PROTECT, related_name="+", null=True, blank=True)
    kind = models.CharField(max_length=10, choices=Kind.choices)
    by = models.ForeignKey(Identity, on_delete=models.PROTECT, related_name="+")
    to = models.ForeignKey(Identity, on_delete=models.PROTECT, related_name="+", null=True, blank=True)
    circle = models.ForeignKey(Circle, on_delete=models.PROTECT, related_name="+", null=True, blank=True)
    at = models.DateTimeField()

    class Meta:
        default_permissions = ()
        ordering = ("pk",)


class ServiceWorkLaw(models.Model):
    """One law that work rests on, in the exact version that was in force when the work started."""

    project = models.ForeignKey(ServiceProject, on_delete=models.PROTECT, related_name="laws")
    binding_uuid = models.UUIDField()
    version = models.ForeignKey(LibraryResourceVersion, on_delete=models.PROTECT, related_name="+")

    class Meta:
        default_permissions = ()
        ordering = ("pk",)
        constraints = [models.UniqueConstraint(fields=["project", "binding_uuid"], name="service_work_law_once")]


class ServiceWorkQuestion(models.Model):
    """A law behind some work was found changed, and whether that matters. Asked once for each change."""

    law = models.ForeignKey(ServiceWorkLaw, on_delete=models.PROTECT, related_name="questions")
    #: The version in force when it was found. Both are empty where the law ended with nothing in its place.
    now_binding = models.UUIDField(null=True, blank=True)
    now_version = models.ForeignKey(LibraryResourceVersion, on_delete=models.PROTECT, related_name="+", null=True, blank=True)
    now_from = models.DateTimeField(null=True, blank=True)
    activity = models.ForeignKey(ServiceProjectActivity, on_delete=models.PROTECT, related_name="+")
    finishing = models.BooleanField()
    found_by = models.ForeignKey(Identity, on_delete=models.PROTECT, related_name="+")
    found_at = models.DateTimeField()
    matters = models.BooleanField(null=True, blank=True)
    why = models.TextField(blank=True, default="", db_default="")
    answered_by = models.ForeignKey(Identity, on_delete=models.PROTECT, related_name="+", null=True, blank=True)
    answered_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        default_permissions = ()
        ordering = ("pk",)
        constraints = [
            models.UniqueConstraint(fields=["law", "now_binding"], nulls_distinct=False, name="service_work_question_once"),
            models.CheckConstraint(
                condition=Q(matters__isnull=True, answered_by__isnull=True, answered_at__isnull=True, why="")
                | (Q(matters__isnull=False, answered_by__isnull=False, answered_at__isnull=False) & ~Q(why="")),
                name="service_work_question_answered_whole"),
        ]


class _MotionItems(models.QuerySet):
    def update(self, **kwargs):
        raise ValidationError("The rules named in a motion cannot be changed.")

    def delete(self):
        raise ValidationError("The rules named in a motion cannot be deleted.")

    def bulk_create(self, objs, *args, **kwargs):
        if kwargs.get("update_conflicts"):
            raise ValidationError("The rules named in a motion cannot be replaced.")
        return super().bulk_create(objs, *args, **kwargs)


class RuleCheckItem(_S015AppendOnly):
    objects = _MotionItems.as_manager()
    thread_uuid = models.UUIDField(db_index=True)
    living_organism = models.ForeignKey(LivingOrganism, on_delete=models.PROTECT, related_name="+")
    check_row = models.ForeignKey(VotingRuleCheck, null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    body = models.CharField(max_length=8)
    line = models.CharField(max_length=16)
    as_named = models.JSONField()
    at = models.DateTimeField()

    class Meta:
        default_permissions = ()
        ordering = ("pk",)
        constraints = [models.UniqueConstraint(fields=["thread_uuid", "body", "line"], name="one_motion_rule_per_line")]


class BoardConfirmationItem(models.Model):
    """One document the Board was asked to confirm in one asking, by its exact version (direction 201, box 1).

    The Topic and its vote are still the record of the asking. This says which documents went into it: a document
    is confirmed only if it was on the list of a vote that carried. An asking made before this table has no rows
    here and keeps its earlier reading. An ordinary application record, with no database guard."""

    thread_uuid = models.UUIDField(db_index=True)
    living_organism = models.ForeignKey(LivingOrganism, on_delete=models.PROTECT, related_name="+")
    resource = models.ForeignKey(LibraryResource, on_delete=models.PROTECT, related_name="+")
    version = models.ForeignKey(LibraryResourceVersion, on_delete=models.PROTECT, related_name="+")
    at = models.DateTimeField()

    class Meta:
        default_permissions = ()
        ordering = ("pk",)
        constraints = [models.UniqueConstraint(fields=["thread_uuid", "version"], name="board_confirmation_item_once")]


# Support (unit 22, direction 157). Ordinary application records: no guard, and none of them is a governed act
# (his direction of 21 November 2026, addendum T). An act a request leads to is governed, and may point here.

class SupportFault(models.Model):
    """One fault INTEVIA can name with certainty. However often it happens, in however many organisations, it is one row.

    How often, where, and when first and last are worked out from its times (`SupportFaultTime`). No sum that
    can be worked out is stored (addendum 161).
    """

    key = models.CharField(max_length=200, unique=True)
    title = models.CharField(max_length=160)
    #: The name of its cause, in INTEVIA's own words, such as "A constitution's voting rule that main refuses".
    cause = models.CharField(max_length=160)


class SupportRequest(models.Model):
    """A request for help: a piece of work waiting for someone to take it. A fault's own request has no sender."""

    class Kind(models.TextChoices):
        PROBLEM = "PROBLEM", "A problem"
        QUESTION = "QUESTION", "A question"
        SUGGESTION = "SUGGESTION", "A suggestion"
        FAULT = "FAULT", "A fault INTEVIA can name"
        REMOVAL = "REMOVAL", "A request to remove personal data"
        # A member flags a law of their own organisation to INTEVIA (direction 197, box 5).
        LAW_FLAG = "LAW_FLAG", "A flag about a law"

    class Status(models.TextChoices):
        NOT_TAKEN = "NOT_TAKEN", "Not taken"
        TAKEN = "TAKEN", "Being looked at"
        CLOSED = "CLOSED", "Closed"
        KEPT = "KEPT", "Kept as a requirement for a later version"

    class Tier(models.TextChoices):
        # The three tiers are all inside INTEVIA Support, from Beta's opening (his words of 23 December 2026, 23:51):
        # "Tier1 to discuss, 2 to escalate for expert support, and Tier 3 for development fix".
        # A person's request opens at tier 1. A fault INTEVIA can name opens at tier 2 (addendum 161).
        ONE = "1", "Tier 1: discuss and settle"
        TWO = "2", "Tier 2: expert support"
        THREE = "3", "Tier 3: a development fix"

    class Place(models.TextChoices):
        # Where the request is. At Beta's opening every request is with INTEVIA Support (addendum 160). A request
        # that goes first to the person's own organisation's Coordinators is built after launch; it is not a
        # tier, and its place is kept ready here and in `circle`.
        OWN_COORDINATORS = "OWN_COORDINATORS", "With the person's own Coordinators first"
        INTEVIA = "INTEVIA", "With INTEVIA Support"
        # A request to remove personal data goes to the INTEVIA Privacy Coordinator and to nobody else in Support
        # (C1-1324, direction 168). It is not a tier: its tier is empty.
        PRIVACY = "PRIVACY", "With the INTEVIA Privacy Coordinator"

    request_uuid = models.UUIDField(unique=True, editable=False)
    number = models.CharField(max_length=9, unique=True)
    kind = models.CharField(max_length=12, choices=Kind.choices)
    about = models.CharField(max_length=120)
    sender = models.ForeignKey(Identity, null=True, blank=True, on_delete=models.PROTECT, related_name="support_requests")
    living_organism = models.ForeignKey(LivingOrganism, null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    came_from = models.CharField(max_length=40, blank=True)
    #: The record the request is about, where the page it came from names one: an announcement's own identity (C1-1383).
    about_record = models.CharField(max_length=64, blank=True)
    tier = models.CharField(max_length=1, choices=Tier.choices, default=Tier.ONE, blank=True)
    place = models.CharField(max_length=16, choices=Place.choices, default=Place.INTEVIA)
    circle = models.ForeignKey(Circle, null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.NOT_TAKEN)
    taken_by = models.ForeignKey(Identity, null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    # The time of each step, from the INTEVIA Clock, kept so that the process can be measured later (addendum 161).
    taken_at = models.DateTimeField(null=True, blank=True)
    first_reply_at = models.DateTimeField(null=True, blank=True)
    closed_at = models.DateTimeField(null=True, blank=True)
    reopened_at = models.DateTimeField(null=True, blank=True)
    fault = models.ForeignKey(SupportFault, null=True, blank=True, on_delete=models.PROTECT, related_name="requests")
    created_at = models.DateTimeField()
    modified_at = models.DateTimeField()

    class Meta:
        constraints = [
            models.CheckConstraint(condition=models.Q(kind="FAULT", sender__isnull=True)
                                   | (~models.Q(kind="FAULT") & models.Q(sender__isnull=False)),
                                   name="support_request_a_person_or_a_fault"),
            models.CheckConstraint(condition=models.Q(status="NOT_TAKEN", taken_by__isnull=True)
                                   | (~models.Q(status="NOT_TAKEN")),
                                   name="support_request_untaken_has_no_taker"),
        ]
        indexes = [models.Index(fields=["sender", "-created_at"], name="support_request_mine")]


class SupportMessage(models.Model):
    """What has been said on a request. A line the person may not see holds technical facts or Support's own notes."""

    message_uuid = models.UUIDField(unique=True, editable=False)
    request = models.ForeignKey(SupportRequest, on_delete=models.PROTECT, related_name="messages")
    author = models.ForeignKey(Identity, null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    from_support = models.BooleanField(default=False)
    shown_to_person = models.BooleanField(default=True)
    words = models.TextField()
    created_at = models.DateTimeField()

    class Meta:
        ordering = ["created_at", "pk"]


class SupportMove(models.Model):
    """One move of a request between tiers, kept with its time. The first row is the request's opening.

    A request may go up and come back down; every move is a row and none is changed. The measures these rows
    allow are of the process and not of a person (addendum 161).
    """

    request = models.ForeignKey(SupportRequest, on_delete=models.PROTECT, related_name="moves")
    from_tier = models.CharField(max_length=1, choices=SupportRequest.Tier.choices, blank=True)  # Empty: its opening.
    to_tier = models.CharField(max_length=1, choices=SupportRequest.Tier.choices)
    moved_by = models.ForeignKey(Identity, null=True, blank=True, on_delete=models.PROTECT, related_name="+")  # Empty: INTEVIA.
    at = models.DateTimeField()
    why = models.CharField(max_length=200, blank=True)

    class Meta:
        ordering = ["at", "pk"]


class SupportFaultTime(models.Model):
    """One time a fault happened: where, and its facts. No person, and no words of any constitution."""

    fault = models.ForeignKey(SupportFault, on_delete=models.PROTECT, related_name="times")
    living_organism = models.ForeignKey(LivingOrganism, null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    facts = models.JSONField(default=dict)
    at = models.DateTimeField()


class SupportSpell(models.Model):
    """One spell of work on a request: who, at which tier, from when to when (direction 163, effort).

    A spell starts by a person's own press ("Take this request", "I am working on this") and ends by their press
    ("Put it down") or by itself when they reply, move the request or close it. A page left open starts nothing.
    Effort is worked out from these rows; no sum is stored. A spell with no end has not been counted yet.
    """

    request = models.ForeignKey(SupportRequest, on_delete=models.PROTECT, related_name="spells")
    worker = models.ForeignKey(Identity, on_delete=models.PROTECT, related_name="+")
    tier = models.CharField(max_length=1, choices=SupportRequest.Tier.choices)
    started_at = models.DateTimeField()
    ended_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["request", "worker"], condition=models.Q(ended_at__isnull=True),
                                               name="support_spell_one_open_for_a_worker")]


class RemovalStep(models.Model):
    """One step of a request to remove a person's data, with its time. The request's state is worked out from
    its steps and the INTEVIA Clock, and is not stored. An ordinary application record, with no database guard."""

    class Step(models.TextChoices):
        WAIVED = "WAIVED", "The person gave up the days to think again"
        WITHDRAWN = "WITHDRAWN", "The person withdrew the request"
        NOT_THEM = "NOT_THEM", "Closed: it was not the person who asked"
        ASKED_ORGANISATION = "ASKED_ORGANISATION", "An organisation was asked about a past trustee's name"
        ORGANISATION_ANSWERED = "ORGANISATION_ANSWERED", "An organisation answered"
        GRANTED = "GRANTED", "Granted"
        # Not a decision any more (ruling ABM1), and nothing reads it. It stays in this list, unused, like the two above.
        GRANTED_IN_PART = "GRANTED_IN_PART", "Granted in part"
        REFUSED = "REFUSED", "Refused"
        CARRIED_OUT = "CARRIED_OUT", "Carried out"

    request = models.ForeignKey(SupportRequest, on_delete=models.PROTECT, related_name="removal_steps")
    step = models.CharField(max_length=24, choices=Step.choices)
    at = models.DateTimeField()
    by = models.ForeignKey(Identity, on_delete=models.PROTECT, related_name="+", null=True, blank=True)
    living_organism = models.ForeignKey(LivingOrganism, on_delete=models.PROTECT, related_name="+", null=True, blank=True)
    answer = models.CharField(max_length=8, blank=True, default="", db_default="",
                              choices=[("YES", "Yes"), ("NO", "No"), ("NOT_SURE", "Not sure")])

    class Meta:
        ordering = ("at", "pk")
        constraints = [
            models.UniqueConstraint(fields=("request",), condition=models.Q(step="CARRIED_OUT"),
                                    name="removal_carried_out_once"),
        ]


class RemovalDecisionLink(models.Model):
    """The private link to INTEVIA's decision on one removal request, while it is open (core/removal_decision.py).

    ``digest`` is the fingerprint of the link's secret, which is stored nowhere. ``ends_at`` is the moment it ends. ``seen_at``
    is when the person first opened their own page after the decision. It holds no name, no address and no reason, and it is
    deleted once the link has ended. An ordinary application record, with no database guard (house rule KQ)."""

    request = models.OneToOneField(SupportRequest, on_delete=models.PROTECT, related_name="decision_link")
    digest = models.CharField(max_length=64, unique=True)
    ends_at = models.DateTimeField()
    seen_at = models.DateTimeField(null=True, blank=True)


class RemovalClosed(models.Model):
    """One thing of the person's that still waited and was closed because their data was removed: an application to join
    an organisation, a request to join a Circle, or another request to INTEVIA. It says why that thing closed. It holds
    no word and no name. An ordinary application record, with no database guard (house rule KQ)."""

    class Kind(models.TextChoices):
        APPLICATION = "APPLICATION", "An application to join an organisation"
        CIRCLE_REQUEST = "CIRCLE_REQUEST", "A request to join a Circle"
        SUPPORT = "SUPPORT", "Another request to INTEVIA"

    request = models.ForeignKey(SupportRequest, on_delete=models.PROTECT, related_name="removal_closed")
    kind = models.CharField(max_length=14, choices=Kind.choices)
    closed_uuid = models.UUIDField()
    at = models.DateTimeField()

    class Meta:
        ordering = ("at", "pk")
        constraints = [models.UniqueConstraint(fields=("kind", "closed_uuid"), name="removal_closes_a_thing_once")]


class RemovalGround(models.Model):
    """Why a removal is refused, by one fixed ground, and what INTEVIA must keep, in the one sentence ``kept``. A granted
    removal keeps nothing by a decision (direction 345). The sentence for "other", and ``kept``, are held here and on no
    record. The one other use is a name that comes off a Board's record."""

    class Ground(models.TextChoices):
        PAST_TRUSTEE = "PAST_TRUSTEE", "A past trustee's record"
        LEGAL_CLAIM = "LEGAL_CLAIM", "A legal claim"
        LAW_ASKS = "LAW_ASKS", "The law asks INTEVIA to keep it"
        OTHER = "OTHER", "Another reason"
        # Not a thing kept: the one ground on which a past trustee's name comes off a Board's record (ruling WX1).
        NAME_OFF_DANGER = "NAME_OFF_DANGER", "Their name comes off: showing it puts them in danger"

    request = models.ForeignKey(SupportRequest, on_delete=models.PROTECT, related_name="removal_grounds")
    ground = models.CharField(max_length=16, choices=Ground.choices)
    living_organism = models.ForeignKey(LivingOrganism, on_delete=models.PROTECT, related_name="+", null=True, blank=True)
    kept = models.CharField(max_length=300, blank=True, default="", db_default="")
    sentence = models.CharField(max_length=300, blank=True, default="", db_default="")
    at = models.DateTimeField()

    class Meta:
        ordering = ("pk",)


class RemovalPostOpened(models.Model):
    """One post whose words the Privacy Coordinator opened to judge a removal request (direction 197, box 3).

    He reads the words of the posts he is asked to judge, and of no others: a post's words are shown to him only
    beside this row, and each row is a line on the request's own path here. ``words_go`` is his tick that the post's
    words go in the press. It holds no word of the post. An ordinary application record, with no database guard."""

    request = models.ForeignKey(SupportRequest, on_delete=models.PROTECT, related_name="removal_posts_opened")
    post_uuid = models.UUIDField()
    at = models.DateTimeField()
    by = models.ForeignKey(Identity, on_delete=models.PROTECT, related_name="+")
    words_go = models.BooleanField(default=False, db_default=False)

    class Meta:
        ordering = ("at", "pk")
        constraints = [models.UniqueConstraint(fields=("request", "post_uuid"), name="removal_post_opened_once")]


class LawFlag(models.Model):
    """A member's flag to INTEVIA about one law of their own organisation, in one version (direction 197, box 5).

    By their own press the member sends that law's words to INTEVIA. Until the flag's request is closed, INTEVIA
    Support may read that one law in that version, and nothing else of the organisation. The first reading is kept
    here: it is the line on the organisation's own record, which never says who flagged. An ordinary application
    record, with no database guard."""

    request = models.OneToOneField(SupportRequest, on_delete=models.PROTECT, related_name="law_flag")
    living_organism = models.ForeignKey(LivingOrganism, on_delete=models.PROTECT, related_name="+")
    binding = models.UUIDField()
    version_number = models.PositiveIntegerField()
    law_name = models.CharField(max_length=120)
    at = models.DateTimeField()
    first_read_at = models.DateTimeField(null=True, blank=True)
    first_read_by = models.ForeignKey(Identity, on_delete=models.PROTECT, related_name="+", null=True, blank=True)

    class Meta:
        ordering = ("at", "pk")


class LawFlagReopened(models.Model):
    """A flag INTEVIA had closed was opened again: when it had closed, and when it opened. Opening a request clears its
    closing time, and the organisation's own record of what INTEVIA could read must not lose that line. An ordinary
    application record, with no database guard (house rule KQ)."""

    flag = models.ForeignKey(LawFlag, on_delete=models.PROTECT, related_name="reopened")
    closed_at = models.DateTimeField()
    reopened_at = models.DateTimeField()

    class Meta:
        ordering = ("reopened_at", "pk")


class KeptName(models.Model):
    """A past trustee's name, kept for their own Board's record when the rest of their data is removed.

    It is looked at once a year and released when the reason ends (TO7). The date of the next look is worked out
    from ``at`` and is not stored. An ordinary application record, with no database guard."""

    identity = models.ForeignKey(Identity, on_delete=models.PROTECT, related_name="+")
    living_organism = models.ForeignKey(LivingOrganism, on_delete=models.PROTECT, related_name="+")
    name = models.CharField(max_length=90)
    request = models.ForeignKey(SupportRequest, on_delete=models.PROTECT, related_name="+")
    at = models.DateTimeField()

    class Meta:
        constraints = [models.UniqueConstraint(fields=("identity", "living_organism"), name="kept_name_once_a_board")]


class RetiredUsername(models.Model):
    """The locked fingerprint of a removed person's username. It cannot be turned back into the username."""

    fingerprint = models.CharField(max_length=64, unique=True)
    at = models.DateTimeField()


class RemovalCount(models.Model):
    """One removal carried out, with its number in this site's count and its mark (directions 278 and 311). ``line`` is
    the exact instruction as it was carried out: a fingerprint of the person, the organisations they had left and when, the
    posts whose words went, the Boards that keep the name and those where it came off, the grounds, when it was decided and
    when the private page ends. It holds no name, address or word of anybody. Rows are written only by
    public.removal_counted, in the removal's own transaction, and the database lets none be changed or deleted
    (migration 0279).

    ``text`` is the line as it was written, once, and is what every list, email and page shows. It ends in its own mark,
    which is made from the mark before it and the text without that ending. ``line`` is the same as JSON, for questions
    alone. ``kind`` is ``carried-out`` here; the way back from a backup adds ``asked``, ``taken-back`` and ``claim`` to the
    same numbering (C1-2217), and a claim alone has no request. There is one row for each request and kind. No column here is
    ever changed after its row is written: a later mark such as "sent" or "done" takes a table of its own.

    The database refuses a row that would break the record, whoever writes it (direction 339): a number that is not the
    next, a text that says otherwise than its columns or its line, or a mark that does not hold."""


    n = models.BigIntegerField(primary_key=True)
    request_uuid = models.UUIDField(null=True, blank=True)
    kind = models.CharField(max_length=16)
    mark = models.CharField(max_length=64)
    line = models.JSONField()
    text = models.TextField()
    at = models.DateTimeField()

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=("request_uuid", "kind"), name="removal_count_one_for_each_request_and_kind"),
            models.CheckConstraint(condition=Q(kind__in=["carried-out", "asked", "taken-back", "claim"]), name="removal_count_kind"),
            models.CheckConstraint(condition=Q(kind="claim", request_uuid__isnull=True) | (~Q(kind="claim") & Q(request_uuid__isnull=False)),
                                   name="removal_count_a_claim_alone_has_no_request"),
            models.CheckConstraint(condition=Q(n__gte=1), name="removal_count_begins_at_one")]


class RemovedText(models.Model):
    """One text whose words were removed by the press: a post's words, or a Topic's title. It keeps the length
    and the time, and no word. The database lets a text be emptied only in the transaction that writes this row
    (migration 0267)."""

    class Kind(models.TextChoices):
        POST = "POST", "A post's words"
        TITLE = "TITLE", "A Topic's title"
        VOICE = "VOICE", "The words of one version of a decision's reasons"

    kind = models.CharField(max_length=5, choices=Kind.choices)
    version_uuid = models.UUIDField(null=True, blank=True)
    thread_uuid = models.UUIDField()
    length = models.PositiveIntegerField()
    request = models.ForeignKey(SupportRequest, on_delete=models.PROTECT, related_name="+")
    at = models.DateTimeField()

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=("version_uuid",), condition=models.Q(kind="POST"), name="removed_post_once"),
            models.UniqueConstraint(fields=("thread_uuid",), condition=models.Q(kind="TITLE"), name="removed_title_once"),
            models.UniqueConstraint(fields=("version_uuid",), condition=models.Q(kind="VOICE"), name="removed_voice_once"),
            models.CheckConstraint(condition=models.Q(kind="TITLE") | models.Q(version_uuid__isnull=False),
                                   name="removed_post_names_its_version"),
        ]


class SupportLook(models.Model):
    """An Organisation Coordinator lets INTEVIA Support look at their organisation's pages, for one request.

    Read alone, never change. It ends when the request closes, seven days after it was opened, or when a Coordinator
    of that organisation stops it, whichever is first; the end is kept here once it is known. It is the
    organisation's own record and stays after the look ends. An ordinary application record, with no database guard
    (house rule KQ)."""

    class Ended(models.TextChoices):
        REQUEST_CLOSED = "REQUEST_CLOSED", "The request was closed"
        SEVEN_DAYS = "SEVEN_DAYS", "Seven days had passed"
        STOPPED = "STOPPED", "An Organisation Coordinator stopped it"

    look_uuid = models.UUIDField(unique=True, editable=False)
    request = models.ForeignKey(SupportRequest, on_delete=models.PROTECT, related_name="looks")
    living_organism = models.ForeignKey(LivingOrganism, on_delete=models.PROTECT, related_name="+")
    opened_by = models.ForeignKey(Identity, on_delete=models.PROTECT, related_name="+")
    opened_at = models.DateTimeField()
    ended_at = models.DateTimeField(null=True, blank=True)
    ended_why = models.CharField(max_length=14, choices=Ended.choices, blank=True, default="", db_default="")
    ended_by = models.ForeignKey(Identity, null=True, blank=True, on_delete=models.PROTECT, related_name="+")

    class Meta:
        ordering = ("-opened_at", "-pk")
        constraints = [
            models.UniqueConstraint(fields=("request",), condition=models.Q(ended_at__isnull=True),
                                    name="support_look_one_open_a_request"),
            models.CheckConstraint(condition=models.Q(ended_at__isnull=True, ended_why="")
                                   | models.Q(ended_at__isnull=False) & ~models.Q(ended_why=""),
                                   name="support_look_end_has_its_reason"),
        ]


class SupportLookPage(models.Model):
    """One page INTEVIA Support opened during a look: who, which page, when. Written in the same act that draws
    the page, so no page is shown without its line. Every member of the organisation can read these."""

    look = models.ForeignKey(SupportLook, on_delete=models.PROTECT, related_name="pages")
    opened_by = models.ForeignKey(Identity, on_delete=models.PROTECT, related_name="+")
    page = models.CharField(max_length=24)
    record = models.CharField(max_length=64, blank=True, default="", db_default="")
    at = models.DateTimeField()

    class Meta:
        ordering = ("-at", "-pk")


class MeetingRule(models.Model):
    """One reading by the Organisation Coordinator, including its exact sources."""
    board = models.ForeignKey(Circle, on_delete=models.PROTECT)
    line = models.CharField(max_length=24)
    previous = models.OneToOneField("self", null=True, on_delete=models.PROTECT)
    coordinator = models.ForeignKey(Identity, on_delete=models.PROTECT)
    recorded = models.DateTimeField()
    evidence = models.JSONField()
    minute = models.TextField(blank=True)
    minute_on = models.DateField(null=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["board", "line"], condition=models.Q(previous=None),
                                               name="one_first_meeting_rule")]


class MeetingAgreement(models.Model):
    rule = models.OneToOneField(MeetingRule, on_delete=models.PROTECT)
    trustee = models.ForeignKey(Identity, on_delete=models.PROTECT)
    recorded = models.DateTimeField()


class BoardMeeting(models.Model):
    meeting_uuid = models.UUIDField(unique=True)
    event = models.OneToOneField(Event, on_delete=models.PROTECT)
    board = models.ForeignKey(Circle, on_delete=models.PROTECT)
    called_by = models.ForeignKey(Identity, on_delete=models.PROTECT)
    called_at = models.DateTimeField()
    starts_at = models.DateTimeField()
    zone = models.CharField(max_length=80)
    title = models.CharField(max_length=200)
    place = models.CharField(max_length=500, blank=True)

    class Meta:
        default_permissions = ()


class BoardMeetingHere(models.Model):
    meeting = models.ForeignKey(BoardMeeting, on_delete=models.PROTECT)
    identity = models.ForeignKey(Identity, on_delete=models.PROTECT)
    said_at = models.DateTimeField()
    confirmed_at = models.DateTimeField(null=True)
    confirmed_by = models.ForeignKey(Identity, null=True, on_delete=models.PROTECT, related_name="+")
    attendance = models.ForeignKey(EventAttendance, null=True, on_delete=models.PROTECT)
    gone_at = models.DateTimeField(null=True)
    left_by = models.ForeignKey(Identity, null=True, on_delete=models.PROTECT, related_name="+")

    class Meta:
        default_permissions = ()
        constraints = [models.UniqueConstraint(fields=["meeting", "identity"], condition=models.Q(gone_at=None),
                                               name="one_current_arrival")]


class BoardMeetingClose(models.Model):
    meeting = models.OneToOneField(BoardMeeting, on_delete=models.PROTECT)
    closed_at = models.DateTimeField()
    closed_by = models.ForeignKey(Identity, null=True, on_delete=models.PROTECT)
    snapshot = models.JSONField()

    class Meta:
        default_permissions = ()


class MeetingOrder(models.Model):
    """The terms in force when a trustee asks who leads, before any nomination."""
    meeting = models.ForeignKey(BoardMeeting, on_delete=models.PROTECT)
    recorded = models.DateTimeField()
    source = models.CharField(max_length=64)
    terms = models.JSONField()

    class Meta:
        default_permissions = ()


class MeetingNomination(models.Model):
    meeting = models.ForeignKey(BoardMeeting, on_delete=models.PROTECT)
    proposer = models.ForeignKey(Identity, on_delete=models.PROTECT, related_name="+")
    nominee = models.ForeignKey(Identity, on_delete=models.PROTECT, related_name="+")
    proposed = models.DateTimeField()
    basis = models.JSONField()

    class Meta:
        default_permissions = ()


class MeetingAnswer(models.Model):
    nomination = models.ForeignKey(MeetingNomination, on_delete=models.PROTECT)
    trustee = models.ForeignKey(Identity, on_delete=models.PROTECT)
    yes = models.BooleanField()
    answered = models.DateTimeField()

    class Meta:
        default_permissions = ()
        constraints = [models.UniqueConstraint(fields=["nomination", "trustee"], name="one_meeting_choice_answer")]


class MeetingDeparture(models.Model):
    arrival = models.ForeignKey(BoardMeetingHere, on_delete=models.PROTECT, related_name="+")
    previous = models.OneToOneField("self", null=True, on_delete=models.PROTECT, related_name="+")
    actor = models.ForeignKey(Identity, null=True, on_delete=models.PROTECT, related_name="+")
    action = models.CharField(max_length=8)
    reason = models.CharField(max_length=240, default="")
    asked = models.ForeignKey(BoardMeetingHere, null=True, on_delete=models.PROTECT, related_name="+")
    recorded = models.DateTimeField()

    class Meta:
        default_permissions = ()
        constraints = [models.UniqueConstraint(fields=["arrival"], condition=models.Q(previous=None),
                                               name="first_departure_step")]


class MeetingMotion(models.Model):
    meeting = models.ForeignKey(BoardMeeting, on_delete=models.PROTECT, related_name="+")
    leader = models.ForeignKey(Identity, on_delete=models.PROTECT, related_name="+")
    actor_epoch = models.BigIntegerField()
    thread_uuid = models.UUIDField(db_index=True)
    version_uuid = models.UUIDField()
    request_uuid = models.UUIDField(unique=True)
    recorded = models.DateTimeField()
    capacity = models.JSONField()

    class Meta:
        constraints = [models.UniqueConstraint(fields=("meeting", "thread_uuid"), name="meeting_takes_topic_once")]
        default_permissions = ()


class DecisionReasons(models.Model):
    # The Collective voice of one Board decision: one row for each version of the reasons (directions 578 and 585).
    #
    # A governed record. Rows are appended and never changed; the database checks who may write (migration 0373).
    # It holds none of the words: they stand in DecisionReasonsLine, which a privacy removal can empty.
    class Standing(models.TextChoices):
        CHAIR = "CHAIR", "The Board's Chair"
        CHAIRS_PART = "CHAIRS_PART", "Whoever does the Chair's part while the Board has no Chair"
        TRUSTEE = "TRUSTEE", "A trustee, because the Chair stepped out of the decision"

    class Tier(models.TextChoices):
        NORMAL = "NORMAL", "What we decided, and why"
        CRITICAL = "CRITICAL", "Also what we set aside, and when to look again"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    request_uuid = models.UUIDField(unique=True)
    result_uuid = models.UUIDField()
    organism = models.ForeignKey("core.livingorganism", on_delete=models.PROTECT, related_name="+")
    circle = models.ForeignKey("core.circle", on_delete=models.PROTECT, related_name="+")
    thread_uuid = models.UUIDField()
    version = models.PositiveIntegerField()
    previous = models.OneToOneField("self", null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    writer = models.ForeignKey("core.identity", on_delete=models.PROTECT, related_name="+")
    standing = models.CharField(max_length=11, choices=Standing.choices)
    tier = models.CharField(max_length=8, choices=Tier.choices, default=Tier.NORMAL)
    fingerprint = models.CharField(max_length=64)
    recorded_at = models.DateTimeField()

    class Meta:
        default_permissions = ()
        constraints = [
            models.UniqueConstraint(fields=("result_uuid", "version"), name="decision_reasons_one_of_a_version"),
            models.CheckConstraint(condition=models.Q(version=1, previous__isnull=True)
                                   | models.Q(version__gt=1, previous__isnull=False),
                                   name="decision_reasons_follow_one_another"),
        ]


class DecisionReasonsLine(models.Model):
    # One line of one version of a decision's reasons. Its words can be emptied by a privacy removal and by nothing else.
    class Kind(models.TextChoices):
        DECIDED = "DECIDED", "What we decided"
        WHY = "WHY", "Why"
        SET_ASIDE = "SET_ASIDE", "What we considered and set aside"
        AGAIN_IF = "AGAIN_IF", "We would look at this again if"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    reasons = models.ForeignKey(DecisionReasons, on_delete=models.PROTECT, related_name="lines")
    kind = models.CharField(max_length=9, choices=Kind.choices)
    words = models.TextField(blank=True)
    fingerprint_key = models.CharField(max_length=64, null=True, blank=True)

    class Meta:
        default_permissions = ()
        constraints = [
            models.UniqueConstraint(fields=("reasons", "kind"), name="decision_reasons_line_once"),
        ]


class BallotThought(models.Model):
    # A trustee's thought for the Chair, written under their own recorded answer (capture CH1).
    #
    # Plain data, outside the lineage chain. It holds no answer and no act of the vote: only the ballot joins it to one.
    # It is deleted when the reasons are recorded, or 30 days after the result (src/intevia/services/collective_voice.py).
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    ballot_uuid = models.UUIDField()
    writer = models.ForeignKey("core.identity", on_delete=models.PROTECT, related_name="+")
    words = models.TextField()
    # The two further answers of somebody who marked the decision critical (capture CU2; migration 0375).
    set_aside = models.TextField(blank=True, default="")
    again_if = models.TextField(blank=True, default="")
    again_on = models.DateField(null=True, blank=True)

    class Meta:
        default_permissions = ()
        constraints = [
            models.UniqueConstraint(fields=("ballot_uuid", "writer"), name="ballot_thought_one_each"),
        ]


class RemovalReasonsOpened(models.Model):
    # One version of a Board's reasons whose words the Privacy Coordinator opened to judge a removal request
    # (direction 592, capture ALN). As RemovalPostOpened is for a post: ``words_go`` is his tick, and it holds no word.
    request = models.ForeignKey("core.supportrequest", on_delete=models.PROTECT, related_name="removal_reasons_opened")
    reasons = models.ForeignKey(DecisionReasons, on_delete=models.PROTECT, related_name="+")
    at = models.DateTimeField()
    by = models.ForeignKey("core.identity", on_delete=models.PROTECT, related_name="+")
    words_go = models.BooleanField(default=False, db_default=False)

    class Meta:
        ordering = ("at", "pk")
        default_permissions = ()
        constraints = [models.UniqueConstraint(fields=("request", "reasons"), name="removal_reasons_opened_once")]


class BallotTick(models.Model):
    # "This decision is critical": a trustee's hidden tick on a ballot (capture CU2). Plain data, apart from the answer.
    # No page shows a row of it. The ticks of a ballot are counted once, after its result, and deleted in that same act.
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    ballot_uuid = models.UUIDField()
    voter = models.ForeignKey("core.identity", on_delete=models.PROTECT, related_name="+")

    class Meta:
        default_permissions = ()
        constraints = [models.UniqueConstraint(fields=("ballot_uuid", "voter"), name="ballot_tick_one_each")]


class DecisionTally(models.Model):
    # How many of those who voted marked a decision critical: two numbers and no name. Written once, never changed.
    result_uuid = models.UUIDField(primary_key=True)
    ballot_uuid = models.UUIDField()
    ticks = models.PositiveIntegerField()
    votes_cast = models.PositiveIntegerField()
    counted_at = models.DateTimeField()

    class Meta:
        default_permissions = ()


class DecisionRaise(models.Model):
    # The Chair raised a decision to critical (capture CV1). Written once. Nothing lowers a decision.
    result_uuid = models.UUIDField(primary_key=True)
    raised_by = models.ForeignKey("core.identity", on_delete=models.PROTECT, related_name="+")
    raised_at = models.DateTimeField()

    class Meta:
        default_permissions = ()


class DecisionLookAgain(models.Model):
    # The date on which a critical decision comes back to the Board (capture CU4), for one version of its reasons.
    # Plain data: that the date came, and the one answer of whoever does the Chair's part then.
    class Answer(models.TextChoices):
        TOPIC = "TOPIC", "A new Topic was started to look again"
        NOTHING = "NOTHING", "Nothing to change"

    reasons = models.OneToOneField(DecisionReasons, primary_key=True, on_delete=models.PROTECT, related_name="look_again")
    result_uuid = models.UUIDField()
    again_on = models.DateField()
    came_at = models.DateTimeField(null=True, blank=True)
    answer = models.CharField(max_length=7, choices=Answer.choices, null=True, blank=True)
    answered_by = models.ForeignKey("core.identity", null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    answered_at = models.DateTimeField(null=True, blank=True)
    why = models.TextField(blank=True, default="")
    topic_uuid = models.UUIDField(null=True, blank=True)

    class Meta:
        default_permissions = ()


class MeetingAgenda(models.Model):
    meeting = models.OneToOneField(BoardMeeting, on_delete=models.PROTECT, related_name="agenda")
    revision = models.PositiveIntegerField(default=0)

    class Meta:
        default_permissions = ()


class MeetingAgendaItem(models.Model):
    agenda = models.ForeignKey(MeetingAgenda, on_delete=models.PROTECT, related_name="items")
    position = models.PositiveIntegerField()
    title = models.CharField(max_length=200)
    words = models.TextField(blank=True, max_length=2000)
    kind = models.CharField(max_length=12, choices=[
        ("DECLARATIONS", "Declarations of interest"), ("DECISION", "Decision"),
        ("DISCUSSION", "Discussion"), ("NOTE", "Note")])
    suggestion = models.UUIDField(null=True, blank=True)
    state = models.CharField(max_length=12, default="WAITING", choices=[
        ("WAITING", "Waiting"), ("TABLE", "On the table"), ("DONE", "Dealt with"),
        ("CARRIED", "Carried over"), ("REMOVED", "Removed")])
    account = models.TextField(blank=True, max_length=2000)
    source = models.OneToOneField("self", null=True, blank=True, on_delete=models.PROTECT, related_name="next_item")
    source_request = models.OneToOneField("MeetingAgendaRequest", null=True, blank=True, on_delete=models.PROTECT, related_name="next_item")
    motion = models.OneToOneField(MeetingMotion, null=True, blank=True, on_delete=models.PROTECT)
    changed_by = models.ForeignKey(Identity, on_delete=models.PROTECT, related_name="+")

    class Meta:
        default_permissions = ()
        constraints = [
            models.UniqueConstraint(fields=["agenda"], condition=models.Q(state="TABLE"), name="agenda_one_on_table"),
            models.UniqueConstraint(fields=["agenda"], condition=models.Q(kind="DECLARATIONS"), name="agenda_one_declaration"),
        ]


class MeetingAgendaRequest(models.Model):
    agenda = models.ForeignKey(MeetingAgenda, on_delete=models.PROTECT, related_name="requests")
    requester = models.ForeignKey(Identity, on_delete=models.PROTECT, related_name="+")
    request_uuid = models.UUIDField(unique=True)
    title = models.CharField(max_length=200)
    words = models.TextField(blank=True, max_length=2000)
    asked_at = models.DateTimeField()
    answered_by = models.ForeignKey(Identity, null=True, on_delete=models.PROTECT, related_name="+")
    answered_at = models.DateTimeField(null=True)
    accepted = models.BooleanField(null=True)
    answer = models.TextField(blank=True, max_length=2000)
    item = models.OneToOneField(MeetingAgendaItem, null=True, on_delete=models.PROTECT)
    seen_at = models.DateTimeField(null=True)

    class Meta:
        default_permissions = ()


class LibraryPublicSwitch(models.Model):
    """Append-only record of the Founder Steward's platform display choice."""
    position = models.CharField(max_length=12, choices=[("CLOSED", "Closed"), ("OPEN", "Open"), ("PAUSED", "No new requests for now")])
    actor = models.ForeignKey(Identity, on_delete=models.PROTECT, related_name="+")
    recorded_at = models.DateTimeField()

    class Meta:
        default_permissions = ()
        constraints = [models.CheckConstraint(condition=Q(position__in=["CLOSED", "OPEN", "PAUSED"]), name="library_public_switch_position")]


class LibraryPublicRequest(models.Model):
    """One declaration and answer about an immutable published edition."""
    document = models.ForeignKey(LibraryDocument, on_delete=models.PROTECT, related_name="+")
    version = models.ForeignKey(LibraryResourceVersion, on_delete=models.PROTECT, related_name="+")
    requester = models.ForeignKey(Identity, on_delete=models.PROTECT, related_name="+")
    digest = models.CharField(max_length=64)
    declaration = models.TextField()
    requested_at = models.DateTimeField()
    status = models.CharField(max_length=16, default="PENDING")
    activity = models.OneToOneField(ServiceProjectActivity, null=True, on_delete=models.PROTECT, related_name="+")
    answered_by = models.ForeignKey(Identity, null=True, on_delete=models.PROTECT, related_name="+")
    answered_at = models.DateTimeField(null=True)
    reason = models.TextField(default="", blank=True)
    withdrawn_at = models.DateTimeField(null=True)
    withdrawn_by = models.ForeignKey(Identity, null=True, on_delete=models.PROTECT, related_name="+")
    acknowledged_at = models.DateTimeField(null=True)

    class Meta:
        default_permissions = ()
        constraints = [
            models.UniqueConstraint(fields=("document",), condition=Q(status="PENDING"), name="library_public_one_pending"),
            models.CheckConstraint(condition=Q(status__in=["PENDING", "APPROVED", "RETURNED", "WITHDRAWN"]), name="library_public_request_state"),
        ]


class LibraryPublicRelease(models.Model):
    """A recorded sign-off; ended display does not erase the sign-off."""
    document = models.ForeignKey(LibraryDocument, on_delete=models.PROTECT, related_name="+")
    version = models.ForeignKey(LibraryResourceVersion, on_delete=models.PROTECT, related_name="+")
    request = models.OneToOneField(LibraryPublicRequest, null=True, on_delete=models.PROTECT, related_name="+")
    approved_by = models.ForeignKey(Identity, on_delete=models.PROTECT, related_name="+")
    approved_at = models.DateTimeField()
    digest = models.CharField(max_length=64)
    ended_at = models.DateTimeField(null=True)
    ended_by = models.ForeignKey(Identity, null=True, on_delete=models.PROTECT, related_name="+")
    end_reason = models.CharField(max_length=40, default="", blank=True)

    class Meta:
        default_permissions = ()
        constraints = [
            models.UniqueConstraint(fields=("version",), condition=Q(ended_at__isnull=True), name="library_public_one_live_version"),
        ]


class LibraryPublicReport(models.Model):
    """A report of a displayed edition, without an account or source address."""
    release = models.ForeignKey(LibraryPublicRelease, on_delete=models.PROTECT, related_name="+")
    reason = models.TextField()
    reply = models.EmailField(blank=True, default="")
    received_at = models.DateTimeField()
    activity = models.OneToOneField(ServiceProjectActivity, null=True, on_delete=models.PROTECT, related_name="+")
    answered_by = models.ForeignKey(Identity, null=True, on_delete=models.PROTECT, related_name="+")
    answered_at = models.DateTimeField(null=True)
    answer = models.CharField(max_length=20, blank=True, default="")
    answer_reason = models.TextField(blank=True, default="")
    held_at = models.DateTimeField(null=True)
    held_by = models.ForeignKey(Identity, null=True, on_delete=models.PROTECT, related_name="+")

    class Meta:
        default_permissions = ()


CIRCLE_LENGTHS = (45, 60, 75, 90, 120, 180, 240, 480)


class CircleEventSeries(models.Model):
    series_uuid = models.UUIDField(default=uuid.uuid4, unique=True)
    living_organism = models.ForeignKey(LivingOrganism, on_delete=models.PROTECT)
    circle = models.ForeignKey(Circle, null=True, on_delete=models.PROTECT)
    made_by = models.ForeignKey(Identity, on_delete=models.PROTECT)
    every = models.CharField(max_length=12)
    local_time = models.TimeField()
    zone = models.CharField(max_length=80)
    first_on = models.DateField()
    last_on = models.DateField(null=True)
    times = models.PositiveSmallIntegerField(null=True)

    class Meta:
        default_permissions = ()
        constraints = [
            models.CheckConstraint(condition=Q(every__in=("week", "fortnight", "four", "month")), name="ce_cycle"),
            models.CheckConstraint(condition=Q(times__isnull=False, times__range=(2, 26), last_on=None) |
                                   Q(times__isnull=True, last_on__isnull=False, last_on__gt=models.F("first_on")),
                                   name="ce_ending"),
        ]


class CircleEvent(models.Model):
    series = models.ForeignKey(CircleEventSeries, null=True, on_delete=models.PROTECT)
    number = models.PositiveSmallIntegerField(null=True)
    event = models.OneToOneField(Event, on_delete=models.PROTECT)
    event_uuid = models.UUIDField(unique=True)
    living_organism = models.ForeignKey(LivingOrganism, on_delete=models.PROTECT)
    circle = models.ForeignKey(Circle, null=True, on_delete=models.PROTECT)
    made_by = models.ForeignKey(Identity, on_delete=models.PROTECT)
    title = models.CharField(max_length=90)
    words = models.TextField(blank=True)
    starts_at = models.DateTimeField(db_index=True, null=True)
    answer_by = models.DateField(null=True)
    host = models.ForeignKey(Identity, null=True, on_delete=models.PROTECT, related_name="+")
    held_with = models.OneToOneField("self", null=True, on_delete=models.PROTECT, related_name="+")
    minutes = models.PositiveSmallIntegerField()
    zone = models.CharField(max_length=80)
    online = models.BooleanField()
    call_link = models.URLField(max_length=1000, blank=True)
    place = models.CharField(max_length=500, blank=True)
    thread_uuid = models.UUIDField(null=True)

    class Meta:
        default_permissions = ()
        constraints = [
            models.CheckConstraint(condition=Q(starts_at__isnull=False) | Q(answer_by__isnull=False), name="ce_time_or_poll"),
            models.UniqueConstraint(fields=("series", "number"), name="ce_number"),
            models.CheckConstraint(condition=Q(series=None, number=None) |
                                   Q(series__isnull=False, number__isnull=False, number__range=(1, 26)), name="ce_pair"),
            models.CheckConstraint(condition=Q(minutes__in=CIRCLE_LENGTHS), name="ce_length"),
            models.CheckConstraint(condition=Q(zone__regex=r"^[A-Za-z0-9_+/-]+$"), name="ce_zone"),
            models.CheckConstraint(condition=Q(online=True, place="", call_link__startswith="https://") |
                                   Q(online=False, call_link="", place__regex=r"\S"), name="ce_location"),
        ]


class CircleEventReply(models.Model):
    event = models.ForeignKey(CircleEvent, on_delete=models.PROTECT, related_name="replies")
    person = models.ForeignKey(Identity, on_delete=models.PROTECT)
    coming = models.BooleanField()
    from_choice = models.BooleanField(default=False)
    at = models.DateTimeField()

    class Meta:
        default_permissions = ()
        constraints = [models.UniqueConstraint(fields=("event", "person"), name="ce_answer")]


class CircleEventChange(models.Model):
    event = models.ForeignKey(CircleEvent, on_delete=models.PROTECT, related_name="changes")
    by = models.ForeignKey(Identity, on_delete=models.PROTECT)
    at = models.DateTimeField()
    kind = models.CharField(max_length=12)
    reason = models.TextField(blank=True)
    before = models.JSONField(default=dict)

    class Meta:
        default_permissions = ()
        constraints = [
            models.CheckConstraint(condition=Q(kind__in=("made", "settled")) |
                                   Q(kind__in=("changed", "cancelled"), reason__regex=r"\S"), name="ce_step"),
            models.UniqueConstraint(fields=("event",), condition=Q(kind="cancelled"), name="ce_cancel_once"),
        ]


class PersonHours(models.Model):
    identity = models.OneToOneField(Identity, on_delete=models.CASCADE)
    zone = models.CharField(max_length=80, blank=True)
    browser_zone = models.CharField(max_length=80, blank=True)
    every_day = models.BooleanField(default=True)
    from_time = models.TimeField(default="08:00")
    to_time = models.TimeField(default="21:00")
    days = models.JSONField(default=dict)

    class Meta:
        default_permissions = ()
        constraints = [
            models.CheckConstraint(condition=Q(zone__regex=r"^[A-Za-z0-9_+/-]*$",
                                               browser_zone__regex=r"^[A-Za-z0-9_+/-]*$"), name="hours_zones"),
            models.CheckConstraint(condition=Q(from_time__lt=models.F("to_time")), name="hours_order"),
        ]


class OrganisationClock(models.Model):
    living_organism = models.OneToOneField(LivingOrganism, on_delete=models.CASCADE)
    zone = models.CharField(max_length=80)

    class Meta:
        default_permissions = ()
        constraints = [models.CheckConstraint(condition=Q(zone__regex=r"^[A-Za-z0-9_+/-]+$"), name="org_clock_zone")]


class PlatformAnnouncement(models.Model):
    reference = models.UUIDField(default=uuid.uuid4, unique=True)
    circle = models.ForeignKey(Circle, on_delete=models.PROTECT)
    published_at = models.DateTimeField(db_index=True)
    show_until = models.DateField(db_index=True)

    class Meta:
        default_permissions = ()


class AnnouncementVersion(models.Model):
    original = models.ForeignKey(PlatformAnnouncement, on_delete=models.PROTECT, related_name="versions")
    revision = models.PositiveIntegerField()
    title = models.CharField(max_length=90)
    body = models.TextField()
    reason = models.CharField(max_length=500, blank=True)
    publisher = models.ForeignKey(Identity, on_delete=models.PROTECT)
    published_at = models.DateTimeField()
    draft_key = models.UUIDField(unique=True)
    generation = models.PositiveIntegerField()

    class Meta:
        default_permissions = ()
        constraints = [models.UniqueConstraint(fields=['original', 'revision'], name='announcement_revision')]


class AnnouncementDraft(models.Model):
    key = models.UUIDField(default=uuid.uuid4, unique=True)
    original = models.OneToOneField(PlatformAnnouncement, null=True, on_delete=models.PROTECT)
    base = models.PositiveIntegerField(default=0)
    generation = models.PositiveIntegerField(default=1)
    title = models.CharField(max_length=90, blank=True)
    body = models.TextField(blank=True)
    show_until = models.DateField(null=True)
    reason = models.CharField(max_length=500, blank=True)
    saved_at = models.DateTimeField()

    class Meta:
        default_permissions = ()


class AnnouncementOpen(models.Model):
    original = models.ForeignKey(PlatformAnnouncement, on_delete=models.PROTECT)
    recipient = models.ForeignKey(Identity, on_delete=models.PROTECT)
    opened_at = models.DateTimeField()

    class Meta:
        default_permissions = ()
        constraints = [models.UniqueConstraint(fields=['recipient', 'original'], name='announcement_read_once')]


class CircleEventTime(models.Model):
    event = models.ForeignKey(CircleEvent, related_name="options", on_delete=models.PROTECT)
    position = models.PositiveSmallIntegerField()
    starts_at = models.DateTimeField()

    class Meta:
        default_permissions = ()
        constraints = [
            models.CheckConstraint(condition=Q(position__range=(1, 3)), name="ce_position"),
            models.UniqueConstraint(fields=("event", "position"), name="ce_position_once"),
            models.UniqueConstraint(fields=("event", "starts_at"), name="ce_option_once"),
        ]


class CircleEventChoice(models.Model):
    event = models.ForeignKey(CircleEvent, related_name="choices", on_delete=models.PROTECT)
    person = models.ForeignKey(Identity, on_delete=models.PROTECT)
    suits = models.CharField(max_length=3, blank=True)
    words = models.CharField(max_length=500, blank=True)
    at = models.DateTimeField()

    class Meta:
        default_permissions = ()
        constraints = [
            models.CheckConstraint(condition=Q(suits__in=("", "1", "2", "3", "12", "13", "23", "123")),
                                   name="ce_marks"),
            models.UniqueConstraint(fields=("event", "person"), name="ce_marks_once"),
        ]


class EventGuest(models.Model):
    event = models.ForeignKey(CircleEvent, on_delete=models.CASCADE, related_name="guests")
    inviter = models.ForeignKey(Identity, on_delete=models.PROTECT, related_name="+")
    holder = models.ForeignKey(Identity, null=True, on_delete=models.SET_NULL, related_name="+")
    seed = models.CharField(max_length=64, unique=True)
    digest = models.CharField(max_length=64, unique=True)
    name = models.CharField(max_length=90)
    email = models.EmailField(blank=True)
    words = models.CharField(max_length=600, blank=True)
    invited = models.DateTimeField()
    coming = models.BooleanField(null=True)
    answered = models.DateTimeField(null=True)
    unread = models.BooleanField(default=False)

    class Meta:
        default_permissions = ()


class GuestRefusal(models.Model):
    code = models.CharField(primary_key=True, max_length=64)

    class Meta:
        default_permissions = ()


class GuestCount(models.Model):
    event = models.OneToOneField(CircleEvent, on_delete=models.CASCADE, primary_key=True)
    invited = models.PositiveIntegerField()

    class Meta:
        default_permissions = ()


class WaitingEmail(models.Model):
    # How often INTEVIA writes to this person when a vote or work waits. No row: they have not chosen, and nothing is sent.
    class Often(models.TextChoices):
        SOON = "soon", "As things happen"
        DAY = "day", "Once a day"
        WEEK = "week", "Once a week"
        NEVER = "never", "Never"

    person = models.OneToOneField(Identity, on_delete=models.CASCADE, primary_key=True, related_name="+")
    often = models.CharField(max_length=5, choices=Often.choices)
    chosen = models.DateTimeField()
    # The code in "Stop these emails" is made from the seed and is kept nowhere. Only its digest is.
    seed = models.CharField(max_length=64, unique=True)
    digest = models.CharField(max_length=64, unique=True)
    # Each choice, stop and change of address is counted, so that an email being prepared under an older one is dropped.
    revision = models.PositiveIntegerField(default=1)
    # When INTEVIA looks next, by whose clock that was reckoned, since when it gathers, and until when one machine holds this row.
    look = models.DateTimeField(null=True, db_index=True)
    zone = models.CharField(max_length=80, blank=True)
    gathering = models.DateTimeField(null=True)
    held = models.DateTimeField(null=True)

    class Meta:
        default_permissions = ()
        constraints = [models.CheckConstraint(condition=Q(often__in=["soon", "day", "week", "never"]), name="waiting_email_often")]


class WaitingEmailSent(models.Model):
    # One email handed to the mail server: when, and what came of it. It holds no address and no word of it.
    choice = models.ForeignKey(WaitingEmail, on_delete=models.CASCADE, related_name="sent")
    at = models.DateTimeField()
    outcome = models.CharField(max_length=9, default="uncertain")

    class Meta:
        default_permissions = ()


class WaitingEmailTold(models.Model):
    # A fingerprint of one thing that an email has counted as new, so that it is never told twice.
    choice = models.ForeignKey(WaitingEmail, on_delete=models.CASCADE, related_name="told")
    sent = models.ForeignKey(WaitingEmailSent, null=True, on_delete=models.SET_NULL, related_name="told")
    key = models.CharField(max_length=64)
    at = models.DateTimeField()

    class Meta:
        default_permissions = ()
        constraints = [models.UniqueConstraint(fields=["choice", "key"], name="waiting_email_told_once")]


class ReleaseDay(models.Model):
    """When a release first opened on this site. Its words stand in core/WHAT_CHANGED.md."""
    release = models.CharField(primary_key=True, max_length=40)
    since = models.DateTimeField()

    class Meta:
        default_permissions = ()


class VotingPolicyText(models.Model):
    # A text of a Board's voting Policy, as the database wrote it from its values (migration 0560). Never changed. The
    # database gives the text, its digest, its version and the time; whoever asks gives the values, the advice shown, and
    # what the values were compared with.
    text_uuid = models.UUIDField(unique=True, default=uuid.uuid4, editable=False)
    living_organism = models.ForeignKey(LivingOrganism, on_delete=models.PROTECT, related_name="+")
    version = models.PositiveIntegerField()
    policy_values = models.JSONField()
    advice = models.JSONField(default=list)
    compared_with = models.JSONField(default=dict)
    text = models.TextField()
    digest = models.CharField(max_length=64)
    written_at = models.DateTimeField()

    class Meta:
        default_permissions = ()
        constraints = [models.UniqueConstraint(fields=["living_organism", "version"], name="voting_policy_text_one_version")]


class VotingPolicyDraft(models.Model):
    # The one draft of a voting Policy that an organisation's Coordinators work on. Plain data: it is nobody's decision
    # until it is sent. ``saves`` is counted by the database, so that an old page cannot overwrite a newer save.
    living_organism = models.OneToOneField(LivingOrganism, on_delete=models.PROTECT, related_name="+")
    policy_values = models.JSONField(default=dict)
    steps = models.JSONField(default=list)
    saved_by = models.ForeignKey("Identity", null=True, on_delete=models.PROTECT, related_name="+")
    saves = models.PositiveIntegerField()
    saved_at = models.DateTimeField()
    send_key = models.UUIDField(unique=True, default=uuid.uuid4, editable=False)
    began_with = models.JSONField(default=dict)  # The rule in force beside each choice, when its step was saved (0651).

    class Meta:
        default_permissions = ()


class SiteOpening(models.Model):
    # The opening of a restored database, or the leaving of the one before it (capture AQX, migration 0530). A row is never
    # changed. The database writes ``database_number``, ``table_number`` and ``at`` itself. OPENED says which release, which
    # backup, from where and to where, the reading of the record that was compared, the last removal, and whose approval.
    # ``approved_by`` is the GitHub account's number, as the release's record holds it: no person of INTEVIA is linked here.
    kind = models.CharField(max_length=8)
    release_run = models.CharField(max_length=20)
    backup = models.CharField(max_length=128, blank=True, default="")
    from_home = models.CharField(max_length=48)
    home = models.CharField(max_length=48)
    reading = models.JSONField(default=dict)
    removal_n = models.BigIntegerField(null=True)
    removal_mark = models.CharField(max_length=64, blank=True, default="")
    approved_by = models.BigIntegerField(null=True)
    approval_run = models.CharField(max_length=20, blank=True, default="")
    database_number = models.BigIntegerField()
    table_number = models.BigIntegerField()
    at = models.DateTimeField()

    class Meta:
        default_permissions = ()


class CancelledEventEmailChoice(models.Model):
    person = models.OneToOneField(Identity, on_delete=models.CASCADE, primary_key=True, related_name="+")
    enabled = models.BooleanField(default=True)
    last_stopped = models.DateTimeField(null=True)
    seed = models.CharField(max_length=64, unique=True)
    digest = models.CharField(max_length=64, unique=True)

    class Meta:
        default_permissions = ()


class CancelledEventEmail(models.Model):
    person = models.ForeignKey(Identity, on_delete=models.CASCADE, related_name="+")
    step = models.ForeignKey(CircleEventChange, on_delete=models.CASCADE)
    remaining = models.BooleanField(default=False)
    due = models.DateTimeField(db_index=True)
    outcome = models.CharField(max_length=9, default="pending")

    class Meta:
        default_permissions = ()
        constraints = [models.UniqueConstraint(fields=("person", "step"), name="cancel_email_once")]
class PublicCourseOffer(models.Model):
    """A root-only, exact-release invitation. Not a ScheduledCourse or membership grant."""
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    release = models.ForeignKey(CourseRelease, on_delete=models.PROTECT, related_name="+")
    placement = models.ForeignKey(CoursePlacement, on_delete=models.PROTECT, related_name="+")
    opened_by = models.ForeignKey(Identity, on_delete=models.PROTECT, related_name="+")
    opened_at = models.DateTimeField()
    closed_by = models.ForeignKey(Identity, on_delete=models.PROTECT, null=True, related_name="+")
    closed_at = models.DateTimeField(null=True)

    class Meta:
        default_permissions = ()
        constraints = [
            models.UniqueConstraint(fields=("placement",), condition=Q(closed_at__isnull=True),
                                    name="pubcourse_one_open"),
            models.CheckConstraint(condition=Q(closed_at__isnull=True, closed_by__isnull=True)
                | Q(closed_at__gte=models.F("opened_at"), closed_by__isnull=False, closed_at__isnull=False),
                name="pubcourse_close_pair"),
        ]


class PublicCourseTaking(models.Model):
    """The learner's own record, without membership, circle, delivery or demo references."""
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    offer = models.ForeignKey(PublicCourseOffer, on_delete=models.PROTECT, related_name="takings")
    learner = models.ForeignKey(Identity, on_delete=models.PROTECT, related_name="+")
    begun_at = models.DateTimeField()
    ended_at = models.DateTimeField(null=True)
    end_kind = models.CharField(max_length=8, blank=True, default="")

    class Meta:
        default_permissions = ()
        constraints = [
            models.UniqueConstraint(fields=("offer", "learner"), condition=~Q(end_kind="LEFT"),
                                    name="pubtaking_one_current"),
            models.CheckConstraint(condition=Q(ended_at__isnull=True, end_kind="")
                | Q(ended_at__isnull=False, ended_at__gte=models.F("begun_at"), end_kind__in=("LEFT", "FINISHED")),
                name="pubtaking_end_pair"),
        ]


class PublicCourseProgress(models.Model):
    """One immutable witness of one exact lesson of a public taking."""
    taking = models.ForeignKey(PublicCourseTaking, on_delete=models.PROTECT, related_name="progress")
    lesson = models.ForeignKey(CourseReleaseItem, on_delete=models.PROTECT, related_name="+")
    done_on = models.DateField()
    recorded_at = models.DateTimeField()
    method = models.CharField(max_length=8)

    class Meta:
        default_permissions = ()
        constraints = [
            models.UniqueConstraint(fields=("taking", "lesson"), name="pubprogress_once"),
            models.CheckConstraint(condition=Q(method__in=("OWN_MARK", "DOING")), name="pubprogress_method"),
        ]


class PublicCourseLessonRule(models.Model):
    """A named demonstration step, fixed to an exact release lesson before opening."""
    lesson = models.OneToOneField(CourseReleaseItem, on_delete=models.PROTECT, related_name="public_rule")
    step = models.CharField(max_length=40)
    named_by = models.ForeignKey(Identity, on_delete=models.PROTECT, related_name="+")
    named_at = models.DateTimeField()

    class Meta:
        default_permissions = ()
        constraints = [
            models.CheckConstraint(condition=Q(step__in=("started", "constitution_imported", "board_seated", "rules_confirmed",
                                                       "chair_elected", "decision_carried", "decision_lost", "project_started")),
                                   name="publesson_step"),
        ]

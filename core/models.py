import uuid

from django.conf import settings
from django.core.serializers.json import DjangoJSONEncoder
from django.db import models


class Pub(models.Model):
    """
    Represents a pub or drinking establishment
    managed by PubPilot.
    """

    name = models.CharField(max_length=200)

    address = models.TextField(
        blank=True
    )

    phone_number = models.CharField(
        max_length=20,
        blank=True
    )

    currency = models.CharField(
        max_length=3,
        default='XAF'
    )

    timezone = models.CharField(
        max_length=50,
        default='Africa/Douala'
    )

    language = models.CharField(
        max_length=10,
        default='fr'
    )

    is_active = models.BooleanField(
        default=True
    )

    created_at = models.DateTimeField(
        auto_now_add=True
    )

    updated_at = models.DateTimeField(
        auto_now=True
    )

    class Meta:
        verbose_name = 'Pub'
        verbose_name_plural = 'Pubs'
        ordering = ['name']

    def __str__(self):
        return self.name


class PubSetting(models.Model):
    """
    Stores operational settings for an individual pub.
    """

    pub = models.OneToOneField(
        Pub,
        on_delete=models.CASCADE,
        related_name='settings'
    )

    default_credit_days = models.PositiveSmallIntegerField(
        default=7
    )

    low_stock_alert_enabled = models.BooleanField(
        default=True
    )

    allow_negative_stock = models.BooleanField(
        default=False
    )

    # Spending above this needs the owner's approval before it counts.
    expense_approval_threshold = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        default=20000,
    )

    created_at = models.DateTimeField(
        auto_now_add=True
    )

    updated_at = models.DateTimeField(
        auto_now=True
    )

    class Meta:
        verbose_name = 'Pub Setting'
        verbose_name_plural = 'Pub Settings'

    def __str__(self):
        return f'Settings for {self.pub.name}'


class AppendOnlyError(Exception):
    """Raised when code tries to change or delete an audit record."""


class AuditEventQuerySet(models.QuerySet):
    """Blocks bulk updates and deletes of audit events."""

    def update(self, **kwargs):
        raise AppendOnlyError('Audit events cannot be modified.')

    def delete(self):
        raise AppendOnlyError('Audit events cannot be deleted.')


class AuditEvent(models.Model):
    """
    Append-only record of a sensitive action: who did what to which
    record, when, why, and the relevant values before and after.

    Events are written in the same database transaction as the action
    they describe, so an action cannot succeed without its record.
    Corrections are made by recording a new event, never by editing
    or deleting an old one.
    """

    id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False,
    )

    pub = models.ForeignKey(
        Pub,
        on_delete=models.PROTECT,
        related_name='audit_events',
    )

    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='audit_events',
    )

    # Machine-readable action name, e.g. 'stock_count.approved'.
    action = models.CharField(max_length=100)

    # The record acted on, stored as text so the trail survives
    # even if the record's table changes later.
    object_type = models.CharField(max_length=100)
    object_id = models.CharField(max_length=64)

    reason = models.TextField(blank=True)

    before = models.JSONField(
        null=True, blank=True, encoder=DjangoJSONEncoder,
    )
    after = models.JSONField(
        null=True, blank=True, encoder=DjangoJSONEncoder,
    )

    created_at = models.DateTimeField(auto_now_add=True)

    objects = AuditEventQuerySet.as_manager()

    class Meta:
        verbose_name = 'Audit Event'
        verbose_name_plural = 'Audit Events'
        ordering = ['-created_at']
        indexes = [
            models.Index(
                fields=['pub', '-created_at'],
                name='audit_pub_created_idx',
            ),
            models.Index(
                fields=['object_type', 'object_id'],
                name='audit_object_idx',
            ),
        ]

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise AppendOnlyError('Audit events cannot be modified.')
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise AppendOnlyError('Audit events cannot be deleted.')

    def __str__(self):
        return f'{self.action} on {self.object_type} {self.object_id}'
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

    # Look of the app for this pub (checked by core.setup_services).
    brand_accent = models.CharField(max_length=7, default='#f0b429')
    brand_dark = models.CharField(max_length=7, default='#2a1220')

    class Theme(models.TextChoices):
        HYBRIDE = 'hybride', 'Hybride'
        MARCHE = 'marche', 'Le Marché'

    # The overall look (neutrals, fonts, shapes). Light or dark is each
    # person's own choice on their device, not stored here.
    theme = models.CharField(
        max_length=12, choices=Theme.choices, default=Theme.HYBRIDE)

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

    # When on, nobody can start a sale until the register is opened.
    require_open_register = models.BooleanField(default=False)

    # A closing difference above this is flagged for the owner.
    closing_tolerance = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        default=1000,
    )

    # A stock count is sent to the owner when the total loss exceeds this
    # amount, or one product is off by more than the percentage below.
    stock_loss_alert_total = models.DecimalField(
        max_digits=14, decimal_places=2, default=20000,
    )
    stock_loss_alert_percent = models.DecimalField(
        max_digits=5, decimal_places=2, default=10,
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


class Notification(models.Model):
    """
    An in-app alert for one user, shown in an inbox with read/unread.

    Created inside the same transaction as the event it reports. The
    dedupe_key makes sure a retry or a repeated check never sends the
    same alert twice to the same person.
    """

    class Kind(models.TextChoices):
        APPROVAL_NEEDED = 'APPROVAL_NEEDED', 'À approuver'
        SENSITIVE_ACTION = 'SENSITIVE_ACTION', 'Action sensible'
        CLOSING = 'CLOSING', 'Clôture'
        LOW_STOCK = 'LOW_STOCK', 'Stock bas'
        OVERDUE_CREDIT = 'OVERDUE_CREDIT', 'Crédit en retard'

    id = models.UUIDField(
        primary_key=True, default=uuid.uuid4, editable=False,
    )
    pub = models.ForeignKey(
        Pub, on_delete=models.PROTECT, related_name='notifications',
    )
    recipient = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE,
        related_name='notifications',
    )
    kind = models.CharField(max_length=20, choices=Kind.choices)
    title = models.CharField(max_length=200)
    body = models.TextField(blank=True)
    object_type = models.CharField(max_length=100, blank=True)
    object_id = models.CharField(max_length=64, blank=True)
    dedupe_key = models.CharField(max_length=200)
    created_at = models.DateTimeField(auto_now_add=True)
    read_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['recipient', 'read_at', '-created_at']),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=['recipient', 'dedupe_key'],
                name='notification_no_duplicates',
            ),
            models.CheckConstraint(
                condition=~models.Q(dedupe_key=''),
                name='notification_needs_dedupe_key',
            ),
        ]

    def __str__(self):
        return f'{self.kind}: {self.title}'

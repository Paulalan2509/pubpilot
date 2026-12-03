import uuid

from django.conf import settings
from django.core.validators import MinValueValidator
from django.db import models
from django.db.models import Q


class Customer(models.Model):
    """
    A named customer. Credit is only possible for APPROVED customers,
    and only the owner can approve a customer or change their terms.
    """

    class Status(models.TextChoices):
        PENDING = 'PENDING', 'En attente'
        APPROVED = 'APPROVED', 'Approuvé'
        BLOCKED = 'BLOCKED', 'Bloqué'

    id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False,
    )

    pub = models.ForeignKey(
        'core.Pub',
        on_delete=models.PROTECT,
        related_name='customers',
    )

    name = models.CharField(max_length=200)

    # Always stored normalised, e.g. +237699123456.
    phone = models.CharField(max_length=20)

    notes = models.TextField(blank=True)

    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.PENDING,
    )

    # The most this customer may owe at any one time. 0 = no credit.
    credit_limit = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        default=0,
        validators=[MinValueValidator(0)],
    )

    # Days after a credit sale before the debt is overdue.
    credit_term_days = models.PositiveSmallIntegerField(default=14)

    approved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='approved_customers',
    )
    approved_at = models.DateTimeField(null=True, blank=True)

    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name='registered_customers',
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = 'Customer'
        verbose_name_plural = 'Customers'
        ordering = ['name']

        constraints = [
            models.UniqueConstraint(
                fields=['pub', 'phone'],
                name='unique_customer_phone_per_pub',
            ),
            models.CheckConstraint(
                condition=Q(credit_limit__gte=0),
                name='customer_credit_limit_nonnegative',
            ),
            models.CheckConstraint(
                condition=Q(credit_term_days__gte=1),
                name='customer_credit_term_positive',
            ),
            models.CheckConstraint(
                condition=(
                    Q(status='PENDING')
                    | Q(approved_at__isnull=False)
                ),
                name='customer_approved_has_timestamp',
            ),
        ]

        indexes = [
            models.Index(
                fields=['pub', 'name'],
                name='customer_pub_name_idx',
            ),
        ]

    def __str__(self):
        return f'{self.name} ({self.phone})'

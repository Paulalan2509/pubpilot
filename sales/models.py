import uuid

from django.conf import settings
from django.core.validators import MinValueValidator
from django.db import models
from django.db.models import Q


class Sale(models.Model):
    """
    A bill: either an open running tab or a completed/voided sale.

    Stock changes only when the sale is completed (SALE movements) or
    voided (SALE_REVERSAL movements). Payments are a separate concern
    and are not recorded here.
    """

    class Status(models.TextChoices):
        OPEN = 'OPEN', 'Ouverte'
        COMPLETED = 'COMPLETED', 'Terminée'
        VOIDED = 'VOIDED', 'Annulée'

    id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False,
    )

    pub = models.ForeignKey(
        'core.Pub',
        on_delete=models.PROTECT,
        related_name='sales',
    )

    # Human-friendly bill number, sequential per pub.
    number = models.PositiveIntegerField()

    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.OPEN,
    )

    table_name = models.CharField(max_length=100, blank=True)
    customer_name = models.CharField(max_length=200, blank=True)

    # Total of all lines, kept in step with the items by the services.
    total_amount = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        default=0,
        validators=[MinValueValidator(0)],
    )

    # Lets a retried "open bill" request return the same bill.
    idempotency_key = models.UUIDField(
        null=True,
        blank=True,
        unique=True,
    )

    opened_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name='opened_sales',
    )
    opened_at = models.DateTimeField(auto_now_add=True)

    completed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='completed_sales',
    )
    completed_at = models.DateTimeField(null=True, blank=True)

    voided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='voided_sales',
    )
    voided_at = models.DateTimeField(null=True, blank=True)
    void_reason = models.TextField(blank=True)

    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = 'Sale'
        verbose_name_plural = 'Sales'
        ordering = ['-opened_at']

        constraints = [
            models.UniqueConstraint(
                fields=['pub', 'number'],
                name='unique_sale_number_per_pub',
            ),
            models.CheckConstraint(
                condition=Q(total_amount__gte=0),
                name='sale_total_nonnegative',
            ),
            models.CheckConstraint(
                condition=(
                    Q(status='OPEN')
                    | Q(status='COMPLETED', completed_at__isnull=False)
                    | (
                        Q(status='VOIDED', completed_at__isnull=False)
                        & Q(voided_at__isnull=False)
                        & ~Q(void_reason='')
                    )
                ),
                name='sale_status_fields_consistent',
            ),
        ]

        indexes = [
            models.Index(
                fields=['pub', 'status'],
                name='sale_pub_status_idx',
            ),
            models.Index(
                fields=['pub', '-opened_at'],
                name='sale_pub_opened_idx',
            ),
        ]

    def __str__(self):
        return f'Bill #{self.number} ({self.status})'


class SaleItem(models.Model):
    """
    One line on a bill. Name, unit, price and conversion are copied
    at the moment the item is added, so later catalogue changes never
    alter an existing bill.
    """

    id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False,
    )

    sale = models.ForeignKey(
        Sale,
        on_delete=models.PROTECT,
        related_name='items',
    )

    product_unit = models.ForeignKey(
        'catalog.ProductUnit',
        on_delete=models.PROTECT,
        related_name='sale_items',
    )

    # Snapshot of the catalogue at the time of adding.
    product_name = models.CharField(max_length=200)
    unit_name = models.CharField(max_length=100)
    unit_price = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        validators=[MinValueValidator(0)],
    )
    conversion_factor = models.DecimalField(
        max_digits=14,
        decimal_places=3,
    )

    # Quantity in the selling unit (e.g. 3 bottles, or 2 crates).
    quantity = models.DecimalField(
        max_digits=14,
        decimal_places=3,
    )

    # quantity x conversion_factor: what leaves stock, in base units.
    stock_quantity = models.DecimalField(
        max_digits=14,
        decimal_places=3,
    )

    line_total = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        validators=[MinValueValidator(0)],
    )

    added_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name='added_sale_items',
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = 'Sale Item'
        verbose_name_plural = 'Sale Items'
        ordering = ['created_at']

        constraints = [
            models.CheckConstraint(
                condition=Q(quantity__gt=0),
                name='sale_item_quantity_positive',
            ),
            models.CheckConstraint(
                condition=Q(stock_quantity__gt=0),
                name='sale_item_stock_quantity_positive',
            ),
            models.CheckConstraint(
                condition=Q(unit_price__gte=0),
                name='sale_item_price_nonnegative',
            ),
            models.CheckConstraint(
                condition=Q(line_total__gte=0),
                name='sale_item_total_nonnegative',
            ),
        ]

    def __str__(self):
        return f'{self.quantity} x {self.product_name}'

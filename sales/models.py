import uuid

from django.conf import settings
from django.core.validators import MinValueValidator
from django.db import models
from django.db.models import F, Q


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
        CANCELLED = 'CANCELLED', 'Supprimée'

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

    # Set when a named customer is attached to the bill. Required for
    # a sale on credit.
    customer = models.ForeignKey(
        'customers.Customer',
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='sales',
    )

    # The part of the bill left unpaid at closing (the customer's debt),
    # and the date it becomes overdue. Zero for a fully paid bill.
    credit_amount = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        default=0,
        validators=[MinValueValidator(0)],
    )
    due_date = models.DateField(null=True, blank=True)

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

    # Provisional invoice ("facture provisoire") handed to the customer
    # before paying. It has no number of its own; each print is counted.
    provisional_print_count = models.PositiveIntegerField(default=0)
    provisional_printed_at = models.DateTimeField(null=True, blank=True)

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
                condition=Q(credit_amount__gte=0),
                name='sale_credit_nonnegative',
            ),
            models.CheckConstraint(
                condition=(
                    Q(credit_amount=0)
                    | (
                        Q(customer__isnull=False)
                        & Q(due_date__isnull=False)
                    )
                ),
                name='sale_credit_needs_customer_and_due_date',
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
                    | (
                        # An open note dropped before any payment: it
                        # never completed, but who/when/why is kept.
                        Q(status='CANCELLED', completed_at__isnull=True)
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


class OrderSlip(models.Model):
    """
    A numbered order slip (bon de commande): the new items of a note,
    sent to the cashier at one moment. Numbered per pub. The cashier
    prints it and hands it to the waitress, who carries it to the bar.
    """

    id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False,
    )
    pub = models.ForeignKey(
        'core.Pub',
        on_delete=models.PROTECT,
        related_name='order_slips',
    )
    sale = models.ForeignKey(
        Sale,
        on_delete=models.PROTECT,
        related_name='slips',
    )
    number = models.PositiveIntegerField()
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name='order_slips',
    )
    created_at = models.DateTimeField(auto_now_add=True)

    # How many times it was printed. Zero means "still waiting in the
    # cashier's queue".
    print_count = models.PositiveIntegerField(default=0)
    last_printed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['created_at']
        constraints = [
            models.UniqueConstraint(
                fields=['pub', 'number'],
                name='unique_slip_number_per_pub',
            ),
        ]
        indexes = [
            models.Index(
                fields=['pub', 'print_count'],
                name='slip_pub_print_idx',
            ),
        ]

    def __str__(self):
        return f'Bon #{self.number}'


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

    # What the goods cost the pub (stock quantity x average cost) at the
    # moment the bill was completed. Null when no cost was known.
    cost_total = models.DecimalField(
        max_digits=14, decimal_places=2, null=True, blank=True,
        validators=[MinValueValidator(0)],
    )

    # The order slip (bon de commande) this line was sent on. Null while
    # the waitress is still building the note. Once set, only the
    # cashier, a manager or the owner can remove the line.
    order_slip = models.ForeignKey(
        'sales.OrderSlip',
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='items',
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


class Payment(models.Model):
    """
    Money received for a bill (PAYMENT) or given back (REFUND).

    Rows are never edited. A mistake is corrected by a refund, which
    keeps the full history and the audit trail intact.
    """

    class Kind(models.TextChoices):
        PAYMENT = 'PAYMENT', 'Paiement'
        REFUND = 'REFUND', 'Remboursement'

    class Method(models.TextChoices):
        CASH = 'CASH', 'Espèces'
        MTN_MOMO = 'MTN_MOMO', 'MTN MoMo'
        ORANGE_MOMO = 'ORANGE_MOMO', 'Orange Money'

    id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False,
    )

    pub = models.ForeignKey(
        'core.Pub',
        on_delete=models.PROTECT,
        related_name='payments',
    )

    sale = models.ForeignKey(
        Sale,
        on_delete=models.PROTECT,
        related_name='payments',
    )

    kind = models.CharField(max_length=10, choices=Kind.choices)
    method = models.CharField(max_length=20, choices=Method.choices)

    # The amount counted toward the bill (or given back, for a refund).
    amount = models.DecimalField(max_digits=14, decimal_places=2)

    # What the customer actually handed over, and the change returned.
    # Mobile money and refunds always have received == amount.
    amount_received = models.DecimalField(max_digits=14, decimal_places=2)
    change_given = models.DecimalField(
        max_digits=14, decimal_places=2, default=0,
    )

    # Mobile money confirmation code. Required for mobile payments.
    reference = models.CharField(max_length=100, blank=True)

    # Required for refunds.
    reason = models.TextField(blank=True)

    refunded_payment = models.ForeignKey(
        'self',
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='refunds',
    )

    # Groups the rows created by one customer repayment, which may be
    # spread over several credit bills. Only the first row of a group
    # carries the mobile-money reference and the idempotency key.
    settlement = models.UUIDField(null=True, blank=True, db_index=True)

    idempotency_key = models.UUIDField(
        null=True,
        blank=True,
        unique=True,
    )

    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name='recorded_payments',
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = 'Payment'
        verbose_name_plural = 'Payments'
        ordering = ['created_at']

        constraints = [
            models.CheckConstraint(
                condition=Q(amount__gt=0),
                name='payment_amount_positive',
            ),
            models.CheckConstraint(
                condition=Q(amount_received__gte=F('amount')),
                name='payment_received_covers_amount',
            ),
            models.CheckConstraint(
                condition=Q(
                    change_given=F('amount_received') - F('amount')
                ),
                name='payment_change_consistent',
            ),
            # Only cash payments can be over-tendered.
            models.CheckConstraint(
                condition=(
                    Q(kind='PAYMENT', method='CASH')
                    | Q(amount_received=F('amount'))
                ),
                name='payment_exact_unless_cash',
            ),
            models.CheckConstraint(
                condition=(
                    Q(kind='PAYMENT', refunded_payment__isnull=True)
                    | (
                        Q(kind='REFUND', refunded_payment__isnull=False)
                        & ~Q(reason='')
                    )
                ),
                name='payment_refund_fields_consistent',
            ),
            models.CheckConstraint(
                condition=(
                    Q(kind='REFUND')
                    | Q(method='CASH')
                    | ~Q(reference='')
                    | Q(settlement__isnull=False)
                ),
                name='payment_mobile_needs_reference',
            ),
            # A mobile-money confirmation code can only be used once.
            models.UniqueConstraint(
                fields=['pub', 'method', 'reference'],
                condition=Q(kind='PAYMENT') & ~Q(reference=''),
                name='unique_payment_reference_per_method',
            ),
        ]

        indexes = [
            models.Index(
                fields=['sale', 'kind'],
                name='payment_sale_kind_idx',
            ),
            models.Index(
                fields=['pub', '-created_at'],
                name='payment_pub_created_idx',
            ),
        ]

    def __str__(self):
        return f'{self.kind} {self.amount} {self.method}'


class Receipt(models.Model):
    """
    The receipt number for a paid bill. Numbers are sequential per pub
    and are never reused, even if the sale is later voided.
    """

    id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False,
    )

    pub = models.ForeignKey(
        'core.Pub',
        on_delete=models.PROTECT,
        related_name='receipts',
    )

    sale = models.OneToOneField(
        Sale,
        on_delete=models.PROTECT,
        related_name='receipt',
    )

    number = models.PositiveIntegerField()

    issued_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name='issued_receipts',
    )
    issued_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = 'Receipt'
        verbose_name_plural = 'Receipts'
        ordering = ['-issued_at']

        constraints = [
            models.UniqueConstraint(
                fields=['pub', 'number'],
                name='unique_receipt_number_per_pub',
            ),
        ]

    def __str__(self):
        return f'Receipt #{self.number}'


class CreditWriteOff(models.Model):
    """
    A debt the owner has chosen to forgive. Never edited or deleted;
    it reduces what the customer owes on one credit bill.
    """

    id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False,
    )

    pub = models.ForeignKey(
        'core.Pub',
        on_delete=models.PROTECT,
        related_name='credit_write_offs',
    )

    customer = models.ForeignKey(
        'customers.Customer',
        on_delete=models.PROTECT,
        related_name='write_offs',
    )

    sale = models.ForeignKey(
        Sale,
        on_delete=models.PROTECT,
        related_name='write_offs',
    )

    amount = models.DecimalField(max_digits=14, decimal_places=2)
    reason = models.TextField()

    written_off_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name='credit_write_offs',
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = 'Credit Write-off'
        verbose_name_plural = 'Credit Write-offs'
        ordering = ['-created_at']

        constraints = [
            models.CheckConstraint(
                condition=Q(amount__gt=0),
                name='write_off_amount_positive',
            ),
            models.CheckConstraint(
                condition=~Q(reason=''),
                name='write_off_reason_required',
            ),
        ]

    def __str__(self):
        return f'Write-off {self.amount} on bill #{self.sale.number}'

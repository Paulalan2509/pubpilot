import uuid

from django.conf import settings
from django.db import models

from django.core.exceptions import ValidationError
from django.core.validators import MinValueValidator
from django.utils import timezone
from django.db.models import Q



class Supplier(models.Model):
    id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False
    )

    pub = models.ForeignKey(
        'core.Pub',
        on_delete=models.PROTECT,
        related_name='suppliers'
    )

    name = models.CharField(max_length=200)

    contact_person = models.CharField(
        max_length=150,
        blank=True
    )

    phone_number = models.CharField(
        max_length=20,
        blank=True
    )

    email = models.EmailField(
        blank=True
    )

    address = models.TextField(
        blank=True
    )

    notes = models.TextField(
        blank=True
    )

    is_active = models.BooleanField(default=True)

    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='created_suppliers'
    )

    created_at = models.DateTimeField(auto_now_add=True)

    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = 'Supplier'
        verbose_name_plural = 'Suppliers'
        ordering = ['name']

        constraints = [
            models.UniqueConstraint(
                fields=['pub', 'name'],
                name='unique_supplier_name_per_pub'
            ),
        ]

        indexes = [
            models.Index(
                fields=['pub', 'is_active'],
                name='supplier_pub_active_idx'
            ),
        ]

    def __str__(self):
        return self.name


class Delivery(models.Model):

    class Status(models.TextChoices):
        DRAFT = 'DRAFT', 'Brouillon'
        RECEIVED = 'RECEIVED', 'Reçue'
        CANCELLED = 'CANCELLED', 'Annulée'

    id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False
    )

    pub = models.ForeignKey(
        'core.Pub',
        on_delete=models.PROTECT,
        related_name='deliveries'
    )

    supplier = models.ForeignKey(
        Supplier,
        on_delete=models.PROTECT,
        related_name='deliveries'
    )

    reference = models.CharField(
        max_length=100,
        blank=True
    )

    delivery_date = models.DateField(default=timezone.localdate)

    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.DRAFT
    )

    notes = models.TextField(blank=True)

    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='created_deliveries'
    )

    received_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='received_deliveries'
    )

    received_at = models.DateTimeField(null=True, blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = 'Stock Delivery'
        verbose_name_plural = 'Stock Deliveries'
        ordering = ['-delivery_date', '-created_at']

        indexes = [
            models.Index(
                fields=['pub', 'status'],
                name='delivery_pub_status_idx'
            ),
            models.Index(
                fields=['pub', 'delivery_date'],
                name='delivery_pub_date_idx'
            ),
        ]

    def clean(self):
        super().clean()

        if self.pub_id and self.supplier_id:
            if self.supplier.pub_id != self.pub_id:
                raise ValidationError({
                    'supplier': 'The supplier must belong to the selected pub.'
                })

    def __str__(self):
        return f'{self.supplier.name} - {self.delivery_date}'


class DeliveryItem(models.Model):

    id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False
    )

    delivery = models.ForeignKey(
        Delivery,
        on_delete=models.PROTECT,
        related_name='items'
    )

    product_unit = models.ForeignKey(
        'catalog.ProductUnit',
        on_delete=models.PROTECT,
        related_name='delivery_items'
    )

    quantity = models.DecimalField(
        max_digits=14,
        decimal_places=3,
        validators=[MinValueValidator(0.001)]
    )

    unit_cost = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        validators=[MinValueValidator(0)]
    )

    # Optional: the selling price per unit of sale (e.g. per bottle) the
    # manager has in mind for this batch. Only ever a suggestion.
    selling_price = models.DecimalField(
        max_digits=14, decimal_places=2, null=True, blank=True,
        validators=[MinValueValidator(0)]
    )

    notes = models.CharField(max_length=255, blank=True)

    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = 'Delivery Item'
        verbose_name_plural = 'Delivery Items'
        ordering = ['created_at']

        constraints = [
            models.UniqueConstraint(
                fields=['delivery', 'product_unit'],
                name='unique_product_unit_per_delivery'
            ),
            models.CheckConstraint(
                condition=models.Q(quantity__gt=0),
                name='delivery_item_quantity_positive'
            ),
            models.CheckConstraint(
                condition=models.Q(unit_cost__gte=0),
                name='delivery_item_cost_nonnegative'
            ),
        ]

    def clean(self):
        super().clean()

        if self.delivery_id and self.product_unit_id:
            if self.product_unit.product.pub_id != self.delivery.pub_id:
                raise ValidationError({
                    'product_unit': 'The product must belong to the same pub as the delivery.'
                })

            if not self.product_unit.is_purchasable:
                raise ValidationError({
                    'product_unit': 'This product unit is not enabled for purchasing.'
                })

    @property
    def line_total(self):
        return self.quantity * self.unit_cost

    def __str__(self):
        return f'{self.product_unit.product.name} - {self.quantity}'


class StockMovement(models.Model):

    class MovementType(models.TextChoices):
        PURCHASE_RECEIPT = 'PURCHASE_RECEIPT', 'Réception achat'
        SALE = 'SALE', 'Vente'
        SALE_REVERSAL = 'SALE_REVERSAL', 'Annulation vente'
        BREAKAGE = 'BREAKAGE', 'Casse'
        WASTAGE = 'WASTAGE', 'Perte'
        COMPLIMENTARY = 'COMPLIMENTARY', 'Offert'
        STOCK_ADJUSTMENT = 'STOCK_ADJUSTMENT', 'Ajustement stock'
        OPENING_STOCK = 'OPENING_STOCK', 'Stock initial'
        RETURN_TO_SUPPLIER = 'RETURN_TO_SUPPLIER', 'Retour fournisseur'
        SPILLAGE = 'SPILLAGE', 'Renversé'
        EXPIRED = 'EXPIRED', 'Périmé'
        STAFF = 'STAFF', 'Consommation du personnel'
        THEFT = 'THEFT', 'Vol suspecté'
        OTHER_LOSS = 'OTHER_LOSS', 'Autre perte'

    id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False
    )

    pub = models.ForeignKey(
        'core.Pub',
        on_delete=models.PROTECT,
        related_name='stock_movements'
    )

    product = models.ForeignKey(
        'catalog.Product',
        on_delete=models.PROTECT,
        related_name='stock_movements'
    )

    movement_type = models.CharField(
        max_length=30,
        choices=MovementType.choices
    )

    # Positive quantity = stock increases.
    # Negative quantity = stock decreases.
    quantity_delta = models.DecimalField(
        max_digits=14,
        decimal_places=3
    )

    # Cost per base stock unit, not per crate or carton.
    unit_cost = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        null=True,
        blank=True,
        validators=[MinValueValidator(0)]
    )

    delivery = models.ForeignKey(
        Delivery,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='stock_movements'
    )

    delivery_item = models.ForeignKey(
        DeliveryItem,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='stock_movements'
    )

    reference = models.CharField(
        max_length=100,
        blank=True
    )

    notes = models.TextField(blank=True)

    idempotency_key = models.UUIDField(
        null=True,
        blank=True,
        unique=True
    )

    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='created_stock_movements'
    )

    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = 'Stock Movement'
        verbose_name_plural = 'Stock Movements'
        ordering = ['-created_at']

        constraints = [
            models.CheckConstraint(
                condition=~models.Q(quantity_delta=0),
                name='stock_movement_quantity_nonzero'
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(
                        movement_type__in=[
                            'PURCHASE_RECEIPT',
                            'SALE_REVERSAL',
                            'OPENING_STOCK',
                        ],
                        quantity_delta__gt=0
                    )
                    |
                    models.Q(
                        movement_type__in=[
                            'SALE',
                            'BREAKAGE',
                            'WASTAGE',
                            'COMPLIMENTARY',
                            'RETURN_TO_SUPPLIER',
                            'SPILLAGE',
                            'EXPIRED',
                            'STAFF',
                            'THEFT',
                            'OTHER_LOSS',
                        ],
                        quantity_delta__lt=0
                    )
                    |
                    models.Q(
                        movement_type='STOCK_ADJUSTMENT'
                    )
                ),
                name='stock_movement_valid_direction'
            ),
        ]

        indexes = [
            models.Index(
                fields=['pub', 'product', '-created_at'],
                name='movement_pub_product_idx'
            ),
            models.Index(
                fields=['pub', 'movement_type'],
                name='movement_pub_type_idx'
            ),
        ]

    def clean(self):
        super().clean()

        if self.pub_id and self.product_id:
            if self.product.pub_id != self.pub_id:
                raise ValidationError({
                    'product': 'The product must belong to the selected pub.'
                })

        if self.delivery_id and self.pub_id:
            if self.delivery.pub_id != self.pub_id:
                raise ValidationError({
                    'delivery': 'The delivery must belong to the selected pub.'
                })

        if self.delivery_item_id:
            if self.delivery_id and (
                self.delivery_item.delivery_id != self.delivery_id
            ):
                raise ValidationError({
                    'delivery_item': 'The delivery item must belong to the selected delivery.'
                })

            if self.product_id and (
                self.delivery_item.product_unit.product_id != self.product_id
            ):
                raise ValidationError({
                    'delivery_item': 'The delivery item must belong to the selected product.'
                })

    def __str__(self):
        return (
            f'{self.product.name} - '
            f'{self.get_movement_type_display()} - '
            f'{self.quantity_delta}'
        )


class StockBalance(models.Model):

    id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False
    )

    pub = models.ForeignKey(
        'core.Pub',
        on_delete=models.PROTECT,
        related_name='stock_balances'
    )

    product = models.ForeignKey(
        'catalog.Product',
        on_delete=models.PROTECT,
        related_name='stock_balances'
    )

    quantity = models.DecimalField(
        max_digits=14,
        decimal_places=3,
        default=0
    )

    average_unit_cost = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        default=0,
        validators=[MinValueValidator(0)]
    )

    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = 'Stock Balance'
        verbose_name_plural = 'Stock Balances'
        ordering = ['product__name']

        constraints = [
            models.UniqueConstraint(
                fields=['pub', 'product'],
                name='unique_stock_balance_per_product'
            ),
            models.CheckConstraint(
                condition=models.Q(quantity__gte=0),
                name='stock_balance_quantity_nonnegative'
            ),
        ]

        indexes = [
            models.Index(
                fields=['pub', 'quantity'],
                name='stock_balance_pub_qty_idx'
            ),
        ]

    def clean(self):
        super().clean()

        if self.pub_id and self.product_id:
            if self.product.pub_id != self.pub_id:
                raise ValidationError({
                    'product': 'The product must belong to the selected pub.'
                })

    def __str__(self):
        return f'{self.product.name} - {self.quantity}'


class StockCount(models.Model):

    class Status(models.TextChoices):
        DRAFT = 'DRAFT', 'Brouillon'
        SUBMITTED = 'SUBMITTED', 'Soumis'
        APPROVED = 'APPROVED', 'Approuvé'
        RETURNED = 'RETURNED', 'À corriger'
        CANCELLED = 'CANCELLED', 'Annulé'

    id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False
    )

    pub = models.ForeignKey(
        'core.Pub',
        on_delete=models.PROTECT,
        related_name='stock_counts'
    )

    reference = models.CharField(
        max_length=100,
        blank=True
    )

    count_date = models.DateField(
        default=timezone.localdate
    )

    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.DRAFT
    )

    notes = models.TextField(blank=True)

    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='created_stock_counts'
    )

    submitted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='submitted_stock_counts'
    )

    approved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='approved_stock_counts'
    )

    submitted_at = models.DateTimeField(
        null=True,
        blank=True
    )

    approved_at = models.DateTimeField(
        null=True,
        blank=True
    )

    review_notes = models.TextField(blank=True)

    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='reviewed_stock_counts',
    )

    reviewed_at = models.DateTimeField(
        null=True,
        blank=True,
    )

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = 'Stock Count'
        verbose_name_plural = 'Stock Counts'
        ordering = ['-count_date', '-created_at']

        indexes = [
            models.Index(
                fields=['pub', 'status'],
                name='stock_count_pub_status_idx'
            ),
            models.Index(
                fields=['pub', 'count_date'],
                name='stock_count_pub_date_idx'
            ),
        ]

    def __str__(self):
        return f'Stock Count - {self.count_date}'


class StockCountItem(models.Model):

    id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False
    )

    stock_count = models.ForeignKey(
        StockCount,
        on_delete=models.PROTECT,
        related_name='items'
    )

    product = models.ForeignKey(
        'catalog.Product',
        on_delete=models.PROTECT,
        related_name='stock_count_items'
    )

    # Quantity recorded by PubPilot when the count is prepared.
    expected_quantity = models.DecimalField(
        max_digits=14,
        decimal_places=3,
        default=0,
        validators=[MinValueValidator(0)]
    )

    # Physical quantity entered by the person counting.
    # Remains blank until an actual count is performed.
    counted_quantity = models.DecimalField(
        max_digits=14,
        decimal_places=3,
        null=True,
        blank=True,
        validators=[MinValueValidator(0)]
    )

    counted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='recorded_stock_counts'
    )

    counted_at = models.DateTimeField(
        null=True,
        blank=True
    )


    notes = models.CharField(
        max_length=255,
        blank=True
    )

    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = 'Stock Count Item'
        verbose_name_plural = 'Stock Count Items'
        ordering = ['product__name']

        constraints = [
            models.UniqueConstraint(
                fields=['stock_count', 'product'],
                name='unique_product_per_stock_count'
            ),
            models.CheckConstraint(
                condition=models.Q(expected_quantity__gte=0),
                name='stock_count_expected_nonnegative'
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(counted_quantity__isnull=True)
                    | models.Q(counted_quantity__gte=0)
                ),
                name='stock_count_counted_nonnegative'
            ),
        ]

    def clean(self):
        super().clean()

        if self.stock_count_id and self.product_id:
            if self.stock_count.pub_id != self.product.pub_id:
                raise ValidationError({
                    'product': 'The product must belong to the same pub as the stock count.'
                })

            if not self.product.track_inventory:
                raise ValidationError({
                    'product': 'Inventory tracking is disabled for this product.'
                })

    @property
    def variance(self):
        if self.counted_quantity is None:
            return None

        return self.counted_quantity - self.expected_quantity

    def __str__(self):
        return f'{self.product.name} - Stock Count'



class StockAdjustment(models.Model):
    """
    A controlled request to remove stock because of a loss,
    breakage, wastage, complimentary drink or supplier return.
    """

    class AdjustmentType(models.TextChoices):
        BREAKAGE = 'BREAKAGE', 'Casse'
        WASTAGE = 'WASTAGE', 'Perte / Gaspillage'
        COMPLIMENTARY = 'COMPLIMENTARY', 'Consommation offerte'
        RETURN_TO_SUPPLIER = 'RETURN_TO_SUPPLIER', 'Retour fournisseur'

    class Status(models.TextChoices):
        DRAFT = 'DRAFT', 'Brouillon'
        SUBMITTED = 'SUBMITTED', 'Soumis'
        APPROVED = 'APPROVED', 'Approuvé'
        RETURNED = 'RETURNED', 'Renvoyé pour correction'
        CANCELLED = 'CANCELLED', 'Annulé'

    id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False
    )

    pub = models.ForeignKey(
        'core.Pub',
        on_delete=models.PROTECT,
        related_name='stock_adjustments'
    )

    source_incident = models.ForeignKey(
        'StockIncident',
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='adjustments'
    )


    reference = models.CharField(max_length=100, blank=True)

    adjustment_type = models.CharField(
        max_length=30,
        choices=AdjustmentType.choices
    )

    reason = models.TextField()

    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.DRAFT
    )

    notes = models.TextField(blank=True)

    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='created_stock_adjustments'
    )

    submitted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='submitted_stock_adjustments'
    )

    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='reviewed_stock_adjustments'
    )

    submitted_at = models.DateTimeField(null=True, blank=True)
    reviewed_at = models.DateTimeField(null=True, blank=True)
    review_notes = models.TextField(blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    cancelled_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='cancelled_stock_adjustments'
    )

    cancelled_at = models.DateTimeField(
        null=True,
        blank=True
    )

    cancellation_reason = models.TextField(
        blank=True
    )


    class Meta:
        verbose_name = 'Stock Adjustment'
        verbose_name_plural = 'Stock Adjustments'
        ordering = ['-created_at']
        indexes = [
            models.Index(
                fields=['pub', 'status'],
                name='stock_adj_pub_status_idx'
            ),
            models.Index(
                fields=['pub', 'created_at'],
                name='stock_adj_pub_date_idx'
            ),
        ]

        constraints = [
            models.UniqueConstraint(
                fields=['source_incident'],
                condition=(
                        Q(source_incident__isnull=False)
                        & Q(status__in=[
                    'DRAFT',
                    'SUBMITTED',
                    'APPROVED',
                    'RETURNED',
                ])
                ),
                name='unique_active_adjustment_per_incident',
            ),
        ]

    def __str__(self):
        return (
            f'{self.reference or self.pk} - '
            f'{self.get_adjustment_type_display()}'
        )


class StockAdjustmentItem(models.Model):
    """
    A product and quantity included in a stock adjustment request.

    Quantity is expressed in the product's base stock unit.
    """

    id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False
    )

    adjustment = models.ForeignKey(
        StockAdjustment,
        on_delete=models.PROTECT,
        related_name='items'
    )

    product = models.ForeignKey(
        'catalog.Product',
        on_delete=models.PROTECT,
        related_name='stock_adjustment_items'
    )

    quantity = models.DecimalField(
        max_digits=14,
        decimal_places=3,
        validators=[MinValueValidator(0.001)]
    )

    notes = models.TextField(blank=True)

    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = 'Stock Adjustment Item'
        verbose_name_plural = 'Stock Adjustment Items'

        constraints = [
            models.UniqueConstraint(
                fields=['adjustment', 'product'],
                name='unique_product_per_stock_adjustment'
            ),
            models.CheckConstraint(
                condition=Q(quantity__gt=0),
                name='stock_adjustment_item_quantity_positive'
            ),
        ]

        ordering = ['product__name']

    def clean(self):
        super().clean()

        if (
            self.adjustment_id
            and self.product_id
            and self.adjustment.pub_id != self.product.pub_id
        ):
            raise models.ValidationError(
                'The product does not belong to the adjustment pub.'
            )

        if self.product_id and not self.product.track_inventory:
            raise models.ValidationError(
                'Stock adjustments are only allowed for '
                'inventory-tracked products.'
            )

    def __str__(self):
        return (
            f'{self.product.name} - '
            f'{self.quantity}'
        )



class StockIncident(models.Model):
    """
    An incident report submitted by an employee or manager.

    Reporting an incident does not change stock.
    A manager may later create an official stock adjustment
    request based on this report.
    """

    class IncidentType(models.TextChoices):
        BREAKAGE = 'BREAKAGE', 'Casse'
        WASTAGE = 'WASTAGE', 'Perte / Gaspillage'
        COMPLIMENTARY = 'COMPLIMENTARY', 'Consommation offerte'
        RETURN_TO_SUPPLIER = 'RETURN_TO_SUPPLIER', 'Retour fournisseur'
        SPILLAGE = 'SPILLAGE', 'Renversé'
        EXPIRED = 'EXPIRED', 'Périmé'
        STAFF = 'STAFF', 'Consommation du personnel'
        THEFT = 'THEFT', 'Vol suspecté'
        OTHER = 'OTHER', 'Autre'

    class Status(models.TextChoices):
        APPLIED = 'APPLIED', 'Enregistré'
        OPEN = 'OPEN', 'En attente de traitement'
        CONVERTED = 'CONVERTED', 'Demande créée'
        DISMISSED = 'DISMISSED', 'Rejeté'

    id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False
    )

    pub = models.ForeignKey(
        'core.Pub',
        on_delete=models.PROTECT,
        related_name='stock_incidents'
    )

    product = models.ForeignKey(
        'catalog.Product',
        on_delete=models.PROTECT,
        related_name='stock_incidents'
    )

    incident_type = models.CharField(
        max_length=30,
        choices=IncidentType.choices
    )

    quantity = models.DecimalField(
        max_digits=14,
        decimal_places=3,
        validators=[MinValueValidator(0.001)]
    )

    description = models.TextField()

    reported_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='reported_stock_incidents'
    )

    reported_at = models.DateTimeField(auto_now_add=True)

    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.OPEN
    )

    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='reviewed_stock_incidents'
    )

    reviewed_at = models.DateTimeField(null=True, blank=True)

    resolution_notes = models.TextField(blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = 'Stock Incident'
        verbose_name_plural = 'Stock Incidents'
        ordering = ['-reported_at']

        indexes = [
            models.Index(
                fields=['pub', 'status'],
                name='stock_inc_pub_status_idx'
            ),
            models.Index(
                fields=['pub', 'reported_at'],
                name='stock_inc_pub_date_idx'
            ),
        ]

    def clean(self):
        super().clean()

        if (
            self.pub_id
            and self.product_id
            and self.pub_id != self.product.pub_id
        ):
            raise models.ValidationError(
                'The product does not belong to this pub.'
            )

        if self.product_id and not self.product.track_inventory:
            raise models.ValidationError(
                'Incidents can only be reported for '
                'inventory-tracked products.'
            )

    def __str__(self):
        return (
            f'{self.product.name} - '
            f'{self.get_incident_type_display()} - '
            f'{self.reported_at}'
        )


class PriceSuggestion(models.Model):
    """
    A new selling price suggested by a received delivery. Nothing
    changes until the owner or a manager applies it.
    """

    class Status(models.TextChoices):
        PENDING = 'PENDING', 'En attente'
        APPLIED = 'APPLIED', 'Appliqué'
        DISMISSED = 'DISMISSED', 'Ignoré'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    pub = models.ForeignKey(
        'core.Pub', on_delete=models.PROTECT, related_name='price_suggestions')
    delivery_item = models.OneToOneField(
        DeliveryItem, on_delete=models.PROTECT, related_name='price_suggestion')
    sale_unit = models.ForeignKey(
        'catalog.ProductUnit', on_delete=models.PROTECT,
        related_name='price_suggestions')
    old_price = models.DecimalField(max_digits=14, decimal_places=2)
    new_price = models.DecimalField(max_digits=14, decimal_places=2)
    # Average cost per sale unit at reception, to show the margin.
    unit_cost = models.DecimalField(
        max_digits=14, decimal_places=2, default=0)
    status = models.CharField(
        max_length=12, choices=Status.choices, default=Status.PENDING)
    decided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True,
        blank=True, related_name='decided_price_suggestions')
    decided_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']
        indexes = [models.Index(fields=['pub', 'status'],
                                name='price_sugg_pub_status_idx')]

    def __str__(self):
        return f'{self.sale_unit}: {self.old_price} -> {self.new_price}'

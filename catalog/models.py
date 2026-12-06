import uuid

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MinValueValidator
from django.db import models
from django.db.models import Q
from django.utils import timezone


class Category(models.Model):
    """
    Groups products belonging to a pub.
    """

    id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False
    )

    pub = models.ForeignKey(
        'core.Pub',
        on_delete=models.PROTECT,
        related_name='categories'
    )

    name = models.CharField(max_length=100)
    description = models.TextField(blank=True)

    is_active = models.BooleanField(default=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = 'Category'
        verbose_name_plural = 'Categories'
        ordering = ['name']

        constraints = [
            models.UniqueConstraint(
                fields=['pub', 'name'],
                name='unique_category_name_per_pub'
            )
        ]

    def __str__(self):
        return self.name


class Unit(models.Model):
    """
    Reusable measurement units.

    Examples: bottle, crate, carton, glass, millilitre.
    """

    id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False
    )

    code = models.CharField(
        max_length=20,
        unique=True
    )

    name_en = models.CharField(max_length=50)
    name_fr = models.CharField(max_length=50)

    symbol = models.CharField(max_length=15)

    allows_decimal = models.BooleanField(default=False)

    class Meta:
        verbose_name = 'Unit'
        verbose_name_plural = 'Units'
        ordering = ['name_en']

    def __str__(self):
        return f'{self.name_fr} ({self.symbol})'


class Product(models.Model):
    """
    A product sold by a pub.
    """

    id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False
    )

    pub = models.ForeignKey(
        'core.Pub',
        on_delete=models.PROTECT,
        related_name='products'
    )

    category = models.ForeignKey(
        Category,
        on_delete=models.PROTECT,
        related_name='products'
    )

    name = models.CharField(max_length=200)

    description = models.TextField(blank=True)

    sku = models.CharField(
        max_length=50,
        blank=True
    )

    barcode = models.CharField(
        max_length=100,
        blank=True
    )

    image = models.ImageField(
        upload_to='catalog/products/',
        blank=True,
        null=True
    )

    stock_unit = models.ForeignKey(
        Unit,
        on_delete=models.PROTECT,
        related_name='stock_products'
    )

    track_inventory = models.BooleanField(default=True)

    # Alert the owner when stock falls to this level (in stock units).
    reorder_level = models.DecimalField(
        max_digits=14, decimal_places=3, null=True, blank=True,
    )

    is_active = models.BooleanField(default=True)

    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='created_products'
    )

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = 'Product'
        verbose_name_plural = 'Products'
        ordering = ['name']

        constraints = [
            models.UniqueConstraint(
                fields=['pub', 'sku'],
                condition=~Q(sku=''),
                name='unique_product_sku_per_pub'
            ),
            models.UniqueConstraint(
                fields=['pub', 'barcode'],
                condition=~Q(barcode=''),
                name='unique_product_barcode_per_pub'
            )
        ]

        indexes = [
            models.Index(
                fields=['pub', 'is_active'],
                name='product_pub_active_idx'
            )
        ]

    def clean(self):
        super().clean()

        if self.category_id and self.pub_id:
            if self.category.pub_id != self.pub_id:
                raise ValidationError({
                    'category': 'The category must belong to the same pub.'
                })

    def __str__(self):
        return self.name


class ProductUnit(models.Model):
    """
    Defines how a particular product is purchased or sold.

    conversion_factor tells us how many stock units
    are contained in one of this unit.
    """

    id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False
    )

    product = models.ForeignKey(
        Product,
        on_delete=models.PROTECT,
        related_name='units'
    )

    unit = models.ForeignKey(
        Unit,
        on_delete=models.PROTECT,
        related_name='product_units'
    )

    conversion_factor = models.DecimalField(
        max_digits=14,
        decimal_places=3,
        validators=[MinValueValidator(0.001)]
    )

    current_price = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        default=0,
        validators=[MinValueValidator(0)]
    )

    is_sellable = models.BooleanField(default=True)
    is_purchasable = models.BooleanField(default=True)

    is_default_sale_unit = models.BooleanField(default=False)
    is_default_purchase_unit = models.BooleanField(default=False)

    is_active = models.BooleanField(default=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = 'Product Unit'
        verbose_name_plural = 'Product Units'

        constraints = [
            models.UniqueConstraint(
                fields=['product', 'unit'],
                name='unique_unit_per_product'
            ),
            models.CheckConstraint(
                condition=Q(conversion_factor__gt=0),
                name='product_unit_factor_positive'
            ),
            models.CheckConstraint(
                condition=Q(current_price__gte=0),
                name='product_unit_price_nonnegative'
            ),
            models.UniqueConstraint(
                fields=['product'],
                condition=Q(is_default_sale_unit=True),
                name='unique_default_sale_unit'
            ),
            models.UniqueConstraint(
                fields=['product'],
                condition=Q(is_default_purchase_unit=True),
                name='unique_default_purchase_unit'
            )
        ]

    def __str__(self):
        return f'{self.product.name} - {self.unit.name_en}'


class ProductPriceHistory(models.Model):
    """
    Keeps a historical record of product selling-price changes.
    """

    id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False
    )

    product_unit = models.ForeignKey(
        ProductUnit,
        on_delete=models.PROTECT,
        related_name='price_history'
    )

    price = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        validators=[MinValueValidator(0)]
    )

    effective_from = models.DateTimeField(
        default=timezone.now
    )

    reason = models.CharField(
        max_length=255,
        blank=True
    )

    changed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='product_price_changes'
    )

    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = 'Product Price History'
        verbose_name_plural = 'Product Price History'
        ordering = ['-effective_from', '-created_at']

        indexes = [
            models.Index(
                fields=['product_unit', '-effective_from'],
                name='price_history_effective_idx'
            )
        ]

    def __str__(self):
        return f'{self.product_unit} - {self.price} XAF'
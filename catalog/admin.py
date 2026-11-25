from django.contrib import admin

from .models import (
    Category,
    Unit,
    Product,
    ProductUnit,
    ProductPriceHistory,
)


@admin.register(Category)
class CategoryAdmin(admin.ModelAdmin):
    list_display = ('name', 'pub', 'is_active', 'created_at')
    list_filter = ('pub', 'is_active')
    search_fields = ('name', 'description')
    ordering = ('name',)


@admin.register(Unit)
class UnitAdmin(admin.ModelAdmin):
    list_display = (
        'code',
        'name_en',
        'name_fr',
        'symbol',
        'allows_decimal',
    )
    search_fields = ('code', 'name_en', 'name_fr')
    ordering = ('name_en',)


class ProductUnitInline(admin.TabularInline):
    model = ProductUnit
    extra = 1


@admin.register(Product)
class ProductAdmin(admin.ModelAdmin):
    list_display = (
        'name',
        'pub',
        'category',
        'stock_unit',
        'track_inventory',
        'is_active',
    )

    list_filter = (
        'pub',
        'category',
        'track_inventory',
        'is_active',
    )

    search_fields = ('name', 'sku', 'barcode')

    readonly_fields = ('created_at', 'updated_at')

    inlines = [ProductUnitInline]


@admin.register(ProductUnit)
class ProductUnitAdmin(admin.ModelAdmin):
    list_display = (
        'product',
        'unit',
        'conversion_factor',
        'current_price',
        'is_sellable',
        'is_purchasable',
    )

    list_filter = ('is_sellable', 'is_purchasable', 'is_active')

    search_fields = ('product__name', 'unit__name_en')


@admin.register(ProductPriceHistory)
class ProductPriceHistoryAdmin(admin.ModelAdmin):
    list_display = (
        'product_unit',
        'price',
        'effective_from',
        'changed_by',
    )

    list_filter = ('effective_from',)

    search_fields = ('product_unit__product__name',)

    readonly_fields = (
        'product_unit',
        'price',
        'effective_from',
        'reason',
        'changed_by',
        'created_at',
    )
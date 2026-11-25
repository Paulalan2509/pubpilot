from django.contrib import admin

from .models import Supplier, Delivery, DeliveryItem
from .models import (
    StockMovement,
    StockBalance,
    StockCount,
    StockCountItem,
)


@admin.register(Supplier)
class SupplierAdmin(admin.ModelAdmin):

    list_display = (
        'name',
        'pub',
        'contact_person',
        'phone_number',
        'email',
        'is_active',
        'created_at',
    )

    list_filter = (
        'pub',
        'is_active',
        'created_at',
    )

    search_fields = (
        'name',
        'contact_person',
        'phone_number',
        'email',
    )

    readonly_fields = (
        'id',
        'created_at',
        'updated_at',
    )

    ordering = ('name',)
    list_per_page = 25


class DeliveryItemInline(admin.TabularInline):
    model = DeliveryItem
    extra = 1
    fields = (
        'product_unit',
        'quantity',
        'unit_cost',
        'notes',
    )


@admin.register(Delivery)
class DeliveryAdmin(admin.ModelAdmin):

    list_display = (
        'supplier',
        'pub',
        'reference',
        'delivery_date',
        'status',
        'created_by',
        'created_at',
    )

    list_filter = (
        'pub',
        'status',
        'delivery_date',
    )

    search_fields = (
        'supplier__name',
        'reference',
        'notes',
    )

    readonly_fields = (
        'id',
        'status',
        'received_by',
        'received_at',
        'created_at',
        'updated_at',
    )

    inlines = [DeliveryItemInline]

    ordering = ('-delivery_date', '-created_at')
    list_per_page = 25


@admin.register(StockMovement)
class StockMovementAdmin(admin.ModelAdmin):

    list_display = (
        'product',
        'movement_type',
        'quantity_delta',
        'unit_cost',
        'pub',
        'reference',
        'created_by',
        'created_at',
    )

    list_filter = (
        'pub',
        'movement_type',
        'created_at',
    )

    search_fields = (
        'product__name',
        'reference',
        'notes',
    )

    readonly_fields = (
        'id',
        'pub',
        'product',
        'movement_type',
        'quantity_delta',
        'unit_cost',
        'delivery',
        'delivery_item',
        'reference',
        'notes',
        'idempotency_key',
        'created_by',
        'created_at',
    )

    ordering = ('-created_at',)
    list_per_page = 50

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(StockBalance)
class StockBalanceAdmin(admin.ModelAdmin):

    list_display = (
        'product',
        'pub',
        'quantity',
        'average_unit_cost',
        'updated_at',
    )

    list_filter = ('pub',)

    search_fields = ('product__name',)

    readonly_fields = (
        'id',
        'pub',
        'product',
        'quantity',
        'average_unit_cost',
        'updated_at',
    )

    ordering = ('product__name',)
    list_per_page = 50

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(StockCount)
class StockCountAdmin(admin.ModelAdmin):

    list_display = (
        'reference',
        'pub',
        'count_date',
        'status',
        'created_by',
        'submitted_at',
        'approved_at',
    )

    list_filter = (
        'pub',
        'status',
        'count_date',
    )

    search_fields = (
        'reference',
        'notes',
    )

    readonly_fields = (
        'id',
        'pub',
        'reference',
        'count_date',
        'status',
        'notes',
        'created_by',
        'submitted_by',
        'approved_by',
        'submitted_at',
        'approved_at',
        'review_notes',
        'created_at',
        'updated_at',
    )

    ordering = ('-count_date', '-created_at')
    list_per_page = 25

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(StockCountItem)
class StockCountItemAdmin(admin.ModelAdmin):

    list_display = (
        'stock_count',
        'product',
        'expected_quantity',
        'counted_quantity',
        'variance',
    )

    list_filter = (
        'stock_count__pub',
        'stock_count__status',
    )

    search_fields = (
        'product__name',
        'stock_count__reference',
    )

    readonly_fields = (
        'id',
        'stock_count',
        'product',
        'expected_quantity',
        'counted_quantity',
        'counted_by',
        'counted_at',
        'notes',
        'created_at',
    )

    ordering = ('-created_at',)
    list_per_page = 50

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    def has_change_permission(self, request, obj=None):
        return request.user.has_perm(
            'inventory.view_stockcountitem'
        )
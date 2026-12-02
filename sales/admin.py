from django.contrib import admin

from .models import Sale, SaleItem


class SaleItemInline(admin.TabularInline):
    model = SaleItem
    extra = 0
    can_delete = False

    def has_add_permission(self, request, obj=None):
        return False

    def has_change_permission(self, request, obj=None):
        return False


@admin.register(Sale)
class SaleAdmin(admin.ModelAdmin):
    """
    Sales are financial records. They are read-only here; all changes
    go through the services so stock and the audit trail stay correct.
    """

    list_display = (
        'number', 'pub', 'status', 'table_name',
        'total_amount', 'opened_by', 'opened_at',
    )
    list_filter = ('pub', 'status')
    search_fields = ('table_name', 'customer_name', 'number')
    inlines = [SaleItemInline]

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

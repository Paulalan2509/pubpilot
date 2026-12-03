from django.contrib import admin

from .models import Customer


@admin.register(Customer)
class CustomerAdmin(admin.ModelAdmin):
    """
    Read-only: approving customers and setting limits goes through the
    services so the owner-only rule and the audit trail always apply.
    """

    list_display = (
        'name', 'phone', 'pub', 'status', 'credit_limit',
        'credit_term_days',
    )
    list_filter = ('pub', 'status')
    search_fields = ('name', 'phone')

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

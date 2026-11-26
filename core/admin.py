from django.contrib import admin

from .models import AuditEvent, Pub, PubSetting


class PubSettingInline(admin.StackedInline):
    model = PubSetting
    extra = 0
    max_num = 1


@admin.register(Pub)
class PubAdmin(admin.ModelAdmin):

    list_display = (
        'name',
        'phone_number',
        'currency',
        'timezone',
        'is_active',
    )

    search_fields = (
        'name',
        'phone_number',
        'address',
    )

    list_filter = (
        'is_active',
        'currency',
        'language',
    )

    inlines = [PubSettingInline]


@admin.register(PubSetting)
class PubSettingAdmin(admin.ModelAdmin):

    list_display = (
        'pub',
        'default_credit_days',
        'low_stock_alert_enabled',
        'allow_negative_stock',
    )

    search_fields = ('pub__name',)

@admin.register(AuditEvent)
class AuditEventAdmin(admin.ModelAdmin):
    """Audit events can be viewed but never added, edited or deleted."""

    list_display = (
        'created_at', 'pub', 'actor', 'action', 'object_type', 'object_id',
    )
    list_filter = ('pub', 'action')
    search_fields = ('object_id', 'reason', 'actor__username')
    date_hierarchy = 'created_at'

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

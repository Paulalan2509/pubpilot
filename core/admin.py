from django.contrib import admin

from .models import Pub, PubSetting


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
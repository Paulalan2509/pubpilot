from django.contrib import admin
from django.contrib.auth.admin import UserAdmin
from .models import PubMembership
from .models import User


@admin.register(User)
class CustomUserAdmin(UserAdmin):

    list_display = (
        'username',
        'first_name',
        'last_name',
        'email',
        'phone_number',
        'is_staff',
        'is_active',
    )

    search_fields = (
        'username',
        'first_name',
        'last_name',
        'email',
        'phone_number',
    )

    fieldsets = UserAdmin.fieldsets + (
        ('Additional Information', {
            'fields': ('phone_number',),
        }),
    )

    add_fieldsets = UserAdmin.add_fieldsets + (
        ('Additional Information', {
            'fields': ('phone_number',),
        }),
    )


@admin.register(PubMembership)
class PubMembershipAdmin(admin.ModelAdmin):

    list_display = (
        'user',
        'pub',
        'role',
        'is_active',
        'created_at',
    )

    list_filter = (
        'role',
        'is_active',
        'pub',
    )

    search_fields = (
        'user__username',
        'user__first_name',
        'user__last_name',
        'pub__name',
    )

    readonly_fields = (
        'created_at',
        'updated_at',
    )

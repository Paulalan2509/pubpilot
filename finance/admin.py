from django.contrib import admin

from .models import CashMovement, Expense, ExpenseCategory


class ReadOnlyAdmin(admin.ModelAdmin):
    """Changes go through the services so rules and audit always apply."""

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(ExpenseCategory)
class ExpenseCategoryAdmin(ReadOnlyAdmin):
    list_display = ('name', 'pub', 'is_active')
    list_filter = ('pub', 'is_active')


@admin.register(Expense)
class ExpenseAdmin(ReadOnlyAdmin):
    list_display = (
        'recorded_at', 'pub', 'kind', 'category', 'source', 'amount',
        'status', 'expense_date', 'recorded_by',
    )
    list_filter = ('pub', 'kind', 'status', 'source')


@admin.register(CashMovement)
class CashMovementAdmin(ReadOnlyAdmin):
    list_display = (
        'recorded_at', 'pub', 'kind', 'source', 'destination', 'amount',
        'status', 'movement_date', 'recorded_by',
    )
    list_filter = ('pub', 'kind', 'status', 'source')


from .models import ClosingLine, DailyClosing  # noqa: E402


class ClosingLineInline(admin.TabularInline):
    model = ClosingLine
    extra = 0
    can_delete = False

    def has_add_permission(self, request, obj=None):
        return False

    def has_change_permission(self, request, obj=None):
        return False


@admin.register(DailyClosing)
class DailyClosingAdmin(ReadOnlyAdmin):
    list_display = (
        'period_end', 'pub', 'status', 'needs_review', 'closed_by',
    )
    list_filter = ('pub', 'status', 'needs_review')
    inlines = [ClosingLineInline]

import uuid

from django.conf import settings
from django.db import models
from django.db.models import F, Q


class MoneySource(models.TextChoices):
    """Where money sits. Must match sales.Payment.Method (tested)."""

    CASH = 'CASH', 'Espèces'
    MTN_MOMO = 'MTN_MOMO', 'MTN MoMo'
    ORANGE_MOMO = 'ORANGE_MOMO', 'Orange Money'


class Status(models.TextChoices):
    PENDING = 'PENDING', 'En attente'
    APPROVED = 'APPROVED', 'Approuvé'
    REJECTED = 'REJECTED', 'Refusé'


class ExpenseCategory(models.Model):
    pub = models.ForeignKey(
        'core.Pub', on_delete=models.PROTECT,
        related_name='expense_categories',
    )
    name = models.CharField(max_length=100)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['name']
        verbose_name_plural = 'Expense categories'
        constraints = [
            models.UniqueConstraint(
                fields=['pub', 'name'],
                name='expense_category_unique_per_pub',
            ),
        ]

    def __str__(self):
        return self.name


class Expense(models.Model):
    """
    Money leaving the pub. Never edited or deleted: a mistake is
    corrected by a REVERSAL row plus the right expense.

    A pending expense is not counted as spent. The date is set when
    the expense is approved (the pub's own day), and that is the day
    the money leaves its source.
    """

    class Kind(models.TextChoices):
        EXPENSE = 'EXPENSE', 'Dépense'
        REVERSAL = 'REVERSAL', 'Annulation'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    pub = models.ForeignKey(
        'core.Pub', on_delete=models.PROTECT, related_name='expenses',
    )
    kind = models.CharField(max_length=10, choices=Kind.choices)
    category = models.ForeignKey(
        ExpenseCategory, on_delete=models.PROTECT, related_name='expenses',
    )
    source = models.CharField(max_length=20, choices=MoneySource.choices)
    amount = models.DecimalField(max_digits=14, decimal_places=2)
    description = models.CharField(max_length=255, blank=True)
    reference = models.CharField(max_length=100, blank=True)
    status = models.CharField(max_length=10, choices=Status.choices)
    expense_date = models.DateField(null=True, blank=True)

    reverses = models.OneToOneField(
        'self', on_delete=models.PROTECT, null=True, blank=True,
        related_name='reversal',
    )
    # Reason for a reversal or a rejection.
    reason = models.TextField(blank=True)

    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT,
        related_name='recorded_expenses',
    )
    recorded_at = models.DateTimeField(auto_now_add=True)
    # Empty when the expense was within the threshold (no approval needed).
    approved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT,
        null=True, blank=True, related_name='decided_expenses',
    )
    decided_at = models.DateTimeField(null=True, blank=True)
    idempotency_key = models.UUIDField(null=True, blank=True, unique=True)

    class Meta:
        ordering = ['-recorded_at']
        constraints = [
            models.CheckConstraint(
                condition=Q(amount__gt=0), name='expense_amount_positive',
            ),
            models.CheckConstraint(
                condition=(
                    Q(kind='EXPENSE', reverses__isnull=True)
                    | Q(kind='REVERSAL', reverses__isnull=False)
                ),
                name='expense_kind_matches_reverses',
            ),
            models.CheckConstraint(
                condition=~Q(kind='EXPENSE') | ~Q(description=''),
                name='expense_needs_description',
            ),
            models.CheckConstraint(
                condition=~Q(kind='REVERSAL') | (
                    Q(status='APPROVED') & ~Q(reason='')
                ),
                name='expense_reversal_approved_with_reason',
            ),
            models.CheckConstraint(
                condition=~Q(status='APPROVED') | (
                    Q(expense_date__isnull=False)
                    & Q(decided_at__isnull=False)
                ),
                name='expense_approved_has_date',
            ),
            models.CheckConstraint(
                condition=~Q(status='PENDING') | Q(expense_date__isnull=True),
                name='expense_pending_has_no_date',
            ),
            models.CheckConstraint(
                condition=~Q(status='REJECTED') | (
                    ~Q(reason='') & Q(approved_by__isnull=False)
                ),
                name='expense_rejected_has_reason_and_decider',
            ),
        ]

    def __str__(self):
        return f'{self.kind} {self.amount} ({self.source})'


class CashMovement(models.Model):
    """
    Money moving that is not a sale or an expense: opening float,
    money added or taken out, a bank deposit, or a transfer between
    sources. Same rules as expenses: never edited, corrected by a
    reversal, and money going out above the threshold needs the owner.
    """

    class Kind(models.TextChoices):
        OPENING_FLOAT = 'OPENING_FLOAT', 'Fond de caisse'
        MONEY_ADDED = 'MONEY_ADDED', 'Argent ajouté'
        MONEY_REMOVED = 'MONEY_REMOVED', 'Argent retiré'
        BANK_DEPOSIT = 'BANK_DEPOSIT', 'Dépôt en banque'
        TRANSFER = 'TRANSFER', 'Transfert'
        REVERSAL = 'REVERSAL', 'Annulation'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    pub = models.ForeignKey(
        'core.Pub', on_delete=models.PROTECT, related_name='cash_movements',
    )
    kind = models.CharField(max_length=20, choices=Kind.choices)
    source = models.CharField(max_length=20, choices=MoneySource.choices)
    # Only for TRANSFER: where the money goes.
    destination = models.CharField(
        max_length=20, choices=MoneySource.choices, blank=True,
    )
    amount = models.DecimalField(max_digits=14, decimal_places=2)
    reason = models.TextField()
    reference = models.CharField(max_length=100, blank=True)
    status = models.CharField(max_length=10, choices=Status.choices)
    movement_date = models.DateField(null=True, blank=True)

    reverses = models.OneToOneField(
        'self', on_delete=models.PROTECT, null=True, blank=True,
        related_name='reversal',
    )
    decision_reason = models.TextField(blank=True)

    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT,
        related_name='recorded_cash_movements',
    )
    recorded_at = models.DateTimeField(auto_now_add=True)
    approved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT,
        null=True, blank=True, related_name='decided_cash_movements',
    )
    decided_at = models.DateTimeField(null=True, blank=True)
    idempotency_key = models.UUIDField(null=True, blank=True, unique=True)

    class Meta:
        ordering = ['-recorded_at']
        constraints = [
            models.CheckConstraint(
                condition=Q(amount__gt=0), name='movement_amount_positive',
            ),
            models.CheckConstraint(
                condition=~Q(reason=''), name='movement_needs_reason',
            ),
            models.CheckConstraint(
                condition=(
                    Q(kind='TRANSFER') & ~Q(destination='')
                    & ~Q(destination=F('source'))
                ) | (
                    # A reversal copies the original, destination included.
                    Q(kind='REVERSAL') & ~Q(destination=F('source'))
                ) | (
                    ~Q(kind__in=['TRANSFER', 'REVERSAL'])
                    & Q(destination='')
                ),
                name='movement_destination_only_for_transfer',
            ),
            models.CheckConstraint(
                condition=(
                    Q(kind='REVERSAL', reverses__isnull=False)
                    | (~Q(kind='REVERSAL') & Q(reverses__isnull=True))
                ),
                name='movement_kind_matches_reverses',
            ),
            models.CheckConstraint(
                condition=~Q(kind='REVERSAL') | Q(status='APPROVED'),
                name='movement_reversal_is_approved',
            ),
            models.CheckConstraint(
                condition=~Q(status='APPROVED') | (
                    Q(movement_date__isnull=False)
                    & Q(decided_at__isnull=False)
                ),
                name='movement_approved_has_date',
            ),
            models.CheckConstraint(
                condition=~Q(status='PENDING') | Q(movement_date__isnull=True),
                name='movement_pending_has_no_date',
            ),
            models.CheckConstraint(
                condition=~Q(status='REJECTED') | (
                    ~Q(decision_reason='') & Q(approved_by__isnull=False)
                ),
                name='movement_rejected_has_reason_and_decider',
            ),
        ]

    def __str__(self):
        return f'{self.kind} {self.amount} ({self.source})'


class DailyClosing(models.Model):
    """
    The end-of-day check of the money. It covers everything since the
    previous closing, compares what the system expects in each source
    with what was really counted, and records every difference.

    A closing is never edited. The owner can reopen the latest one
    (with a reason); a new closing then covers the same period.
    """

    class Status(models.TextChoices):
        CLOSED = 'CLOSED', 'Clôturé'
        REOPENED = 'REOPENED', 'Rouvert'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    pub = models.ForeignKey(
        'core.Pub', on_delete=models.PROTECT, related_name='closings',
    )
    # Empty for the very first closing of the pub.
    period_start = models.DateTimeField(null=True, blank=True)
    period_end = models.DateTimeField()

    status = models.CharField(
        max_length=10, choices=Status.choices, default=Status.CLOSED,
    )
    # True when a difference is larger than the allowed small amount.
    needs_review = models.BooleanField(default=False)
    # Figures of the period, frozen at closing time (strings in JSON).
    summary = models.JSONField()

    closed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT,
        related_name='daily_closings',
    )
    closed_at = models.DateTimeField(auto_now_add=True)
    idempotency_key = models.UUIDField(null=True, blank=True, unique=True)

    # The owner looks at a flagged closing and marks it reviewed.
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT,
        null=True, blank=True, related_name='reviewed_closings',
    )
    reviewed_at = models.DateTimeField(null=True, blank=True)

    reopened_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT,
        null=True, blank=True, related_name='reopened_closings',
    )
    reopened_at = models.DateTimeField(null=True, blank=True)
    reopen_reason = models.TextField(blank=True)

    class Meta:
        ordering = ['-period_end']
        constraints = [
            models.CheckConstraint(
                condition=(
                    Q(period_start__isnull=True)
                    | Q(period_end__gt=F('period_start'))
                ),
                name='closing_period_is_forward',
            ),
            models.UniqueConstraint(
                fields=['pub', 'period_end'],
                condition=Q(status='CLOSED'),
                name='closing_one_active_per_period_end',
            ),
            models.CheckConstraint(
                condition=~Q(status='REOPENED') | (
                    Q(reopened_by__isnull=False)
                    & Q(reopened_at__isnull=False)
                    & ~Q(reopen_reason='')
                ),
                name='closing_reopened_has_who_when_why',
            ),
            models.CheckConstraint(
                condition=(
                    Q(reviewed_by__isnull=True, reviewed_at__isnull=True)
                    | Q(reviewed_by__isnull=False, reviewed_at__isnull=False)
                ),
                name='closing_reviewed_has_who_and_when',
            ),
        ]

    def __str__(self):
        return f'Closing {self.period_end:%Y-%m-%d %H:%M} ({self.status})'


class ClosingLine(models.Model):
    """Expected, counted and difference for one source of one closing."""

    closing = models.ForeignKey(
        DailyClosing, on_delete=models.PROTECT, related_name='lines',
    )
    source = models.CharField(max_length=20, choices=MoneySource.choices)
    opening = models.DecimalField(max_digits=14, decimal_places=2)
    expected = models.DecimalField(max_digits=14, decimal_places=2)
    counted = models.DecimalField(max_digits=14, decimal_places=2)
    difference = models.DecimalField(max_digits=14, decimal_places=2)
    reason = models.TextField(blank=True)

    class Meta:
        ordering = ['source']
        constraints = [
            models.UniqueConstraint(
                fields=['closing', 'source'],
                name='closing_line_one_per_source',
            ),
            models.CheckConstraint(
                condition=Q(counted__gte=0),
                name='closing_line_counted_nonnegative',
            ),
            models.CheckConstraint(
                condition=Q(difference=F('counted') - F('expected')),
                name='closing_line_difference_consistent',
            ),
            models.CheckConstraint(
                condition=Q(difference=0) | ~Q(reason=''),
                name='closing_line_difference_needs_reason',
            ),
        ]


class RegisterSession(models.Model):
    """
    The opening of the register: the money counted in each source when
    the day starts. It stays open until a daily closing covers it. The
    closing then starts from these counted amounts.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    pub = models.ForeignKey(
        'core.Pub', on_delete=models.PROTECT, related_name='register_sessions',
    )
    opened_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT,
        related_name='opened_registers',
    )
    opened_at = models.DateTimeField()
    # Per source, as strings: what the system expected, what was counted.
    expected = models.JSONField()
    counted = models.JSONField()
    reasons = models.JSONField(default=dict, blank=True)
    needs_review = models.BooleanField(default=False)
    # Set when a daily closing covers this opening.
    closing = models.OneToOneField(
        DailyClosing, on_delete=models.PROTECT, null=True, blank=True,
        related_name='register_session',
    )
    idempotency_key = models.UUIDField(null=True, blank=True, unique=True)

    class Meta:
        ordering = ['-opened_at']
        constraints = [
            models.UniqueConstraint(
                fields=['pub'], condition=Q(closing__isnull=True),
                name='register_one_open_per_pub',
            ),
        ]

    def __str__(self):
        return f'Register opened {self.opened_at:%Y-%m-%d %H:%M}'

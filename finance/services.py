"""
Expenses, other money movements and the balance of each money source.

Rules in one place:
- The cashier, a manager or the owner records money leaving the till.
  Waitresses never do.
- Up to the owner's threshold it counts at once. Above it, it waits as
  PENDING and nothing is counted until it is approved. The owner can
  approve anything. A manager can approve what a cashier recorded,
  never their own entries nor another manager's.
  When the owner records it, there is nobody else to approve it.
- The owner is told about any approved money movement over
  LARGE_MOVEMENT that somebody else recorded.
- Nothing is edited or deleted. A mistake is reversed with a reason.
- Balances are always worked out from the records, never stored.
"""

from datetime import datetime, time, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Sum
from django.utils import timezone

from accounts.models import PubMembership
from accounts.permissions import require_pub_roles
from core.audit import record_audit_event
from core.models import Notification, Pub, PubSetting
from core.notifications import notify_owners
from sales import credit_math
from sales.models import Payment

from .models import (
    CashMovement,
    Expense,
    ExpenseCategory,
    MoneySource,
    Status,
)

R = PubMembership.Role
OWNER_ONLY = (R.OWNER,)
MANAGERS = (R.OWNER, R.MANAGER)
RECORDERS = (R.OWNER, R.MANAGER, R.CASHIER)

LARGE_MOVEMENT = Decimal('50000')

DEFAULT_THRESHOLD = Decimal('20000')

DEFAULT_CATEGORIES = [
    'Salaires',
    'Électricité et eau',
    'Loyer',
    'Transport',
    'Nettoyage et fournitures',
    'Réparations et entretien',
    'Casse et pertes',
    'Autre',
]

OUTGOING_KINDS = (
    CashMovement.Kind.MONEY_REMOVED,
    CashMovement.Kind.BANK_DEPOSIT,
    CashMovement.Kind.TRANSFER,
)


# ---------------------------------------------------------------- helpers

def _require_approver(obj, user):
    """
    The owner may decide on anything pending. A manager may decide only
    on what a cashier recorded, never on their own entries.
    """
    membership = require_pub_roles(
        pub_id=obj.pub_id, user=user, allowed_roles=MANAGERS,
    )
    if membership.role == R.OWNER:
        return
    recorder_role = PubMembership.objects.filter(
        pub_id=obj.pub_id, user_id=obj.recorded_by_id,
    ).values_list('role', flat=True).first()
    if obj.recorded_by_id == user.pk or recorder_role != R.CASHIER:
        raise ValidationError(
            'Seul le propriétaire peut décider de cette demande.'
        )


def can_decide(membership, user, obj):
    """True when this member may approve or reject the pending item."""
    if membership.role == R.OWNER:
        return True
    if membership.role != R.MANAGER or obj.recorded_by_id == user.pk:
        return False
    return PubMembership.objects.filter(
        pub_id=obj.pub_id, user_id=obj.recorded_by_id, role=R.CASHIER,
    ).exists()


def _amount(value):
    try:
        amount = Decimal(str(value))
    except Exception:
        raise ValidationError('Amount is not a valid number.')
    if not amount.is_finite() or amount <= 0:
        raise ValidationError('Amount must be greater than zero.')
    if amount.as_tuple().exponent < -2:
        raise ValidationError('Amount cannot have more than 2 decimal places.')
    return amount


def _clean(text, label, *, required, max_length):
    text = (text or '').strip()
    if required and not text:
        raise ValidationError(f'{label} is required.')
    if len(text) > max_length:
        raise ValidationError(f'{label} is too long.')
    return text


def _source(value):
    if value not in MoneySource.values:
        raise ValidationError('Choose Cash, MTN MoMo or Orange Money.')
    return value


def _lock_pub(pub_id):
    return Pub.objects.select_for_update().get(pk=pub_id)


def get_approval_threshold(pub):
    setting = PubSetting.objects.filter(pub=pub).first()
    if setting is None:
        return DEFAULT_THRESHOLD
    return setting.expense_approval_threshold


def _idempotent(model, key, user, pub_id):
    if key is None:
        return None
    existing = model.objects.filter(idempotency_key=key).first()
    if existing is None:
        return None
    if existing.recorded_by_id != user.pk or existing.pub_id != pub_id:
        raise ValidationError('This request key has already been used.')
    return existing


def _snapshot(obj, *fields):
    return {f: str(getattr(obj, f)) for f in fields}


# -------------------------------------------------------------- threshold

@transaction.atomic
def set_approval_threshold(*, pub_id, user, amount, reason):
    require_pub_roles(pub_id=pub_id, user=user, allowed_roles=OWNER_ONLY)
    pub = _lock_pub(pub_id)

    try:
        amount = Decimal(str(amount))
    except Exception:
        raise ValidationError('The threshold is not a valid number.')
    if not amount.is_finite() or amount < 0:
        raise ValidationError('The threshold cannot be negative.')
    if amount.as_tuple().exponent < -2:
        raise ValidationError('Amount cannot have more than 2 decimal places.')
    amount = amount.quantize(Decimal('0.01'))
    reason = _clean(reason, 'A reason', required=True, max_length=500)

    setting, _ = PubSetting.objects.select_for_update().get_or_create(pub=pub)
    before = str(Decimal(setting.expense_approval_threshold).quantize(
        Decimal('0.01')))
    setting.expense_approval_threshold = amount
    setting.save(update_fields=['expense_approval_threshold', 'updated_at'])

    record_audit_event(
        pub=pub, actor=user, action='finance.threshold_changed',
        obj=setting, reason=reason,
        before={'threshold': before}, after={'threshold': str(amount)},
    )
    return setting


# ------------------------------------------------------------- categories

def ensure_default_categories(pub):
    """Create any missing default categories. Safe to run repeatedly."""
    created = 0
    for name in DEFAULT_CATEGORIES:
        _, was_created = ExpenseCategory.objects.get_or_create(
            pub=pub, name=name,
        )
        created += was_created
    return created


@transaction.atomic
def create_category(*, pub_id, user, name):
    require_pub_roles(pub_id=pub_id, user=user, allowed_roles=OWNER_ONLY)
    pub = _lock_pub(pub_id)
    name = _clean(name, 'Name', required=True, max_length=100)

    if ExpenseCategory.objects.filter(pub=pub, name__iexact=name).exists():
        raise ValidationError('This category already exists.')

    category = ExpenseCategory.objects.create(pub=pub, name=name)
    record_audit_event(
        pub=pub, actor=user, action='finance.category_created',
        obj=category, after={'name': name},
    )
    return category


@transaction.atomic
def set_category_active(*, category_id, user, is_active):
    category = ExpenseCategory.objects.select_for_update().get(pk=category_id)
    require_pub_roles(
        pub_id=category.pub_id, user=user, allowed_roles=OWNER_ONLY,
    )
    if category.is_active != is_active:
        category.is_active = is_active
        category.save(update_fields=['is_active'])
        record_audit_event(
            pub=category.pub, actor=user,
            action='finance.category_activated' if is_active
            else 'finance.category_deactivated',
            obj=category, after={'name': category.name},
        )
    return category


# --------------------------------------------------------------- expenses

def _decide_now(obj, user, *, date_field, pub):
    """Mark an item approved today, in the pub's own timezone."""
    obj.status = Status.APPROVED
    setattr(obj, date_field, credit_math.pub_today(pub))
    obj.decided_at = credit_math.now()


@transaction.atomic
def record_expense(
    *, pub_id, user, category_id, source, amount, description,
    reference='', idempotency_key=None,
):
    """
    Record money leaving the pub. Cashier, manager or owner.
    Counted at once when within the threshold or recorded by the owner;
    otherwise PENDING until the owner (or, for a cashier's entry, a
    manager) approves it.
    """
    membership = require_pub_roles(
        pub_id=pub_id, user=user, allowed_roles=RECORDERS,
    )
    pub = _lock_pub(pub_id)

    existing = _idempotent(Expense, idempotency_key, user, pub.pk)
    if existing is not None:
        return existing

    amount = _amount(amount)
    source = _source(source)
    description = _clean(
        description, 'A description', required=True, max_length=255,
    )
    reference = _clean(
        reference, 'Reference', required=False, max_length=100,
    ).upper()

    category = ExpenseCategory.objects.filter(
        pk=category_id, pub=pub, is_active=True,
    ).first()
    if category is None:
        raise ValidationError('Choose an active category of this pub.')

    threshold = get_approval_threshold(pub)
    above = amount > threshold
    if above and not reference:
        raise ValidationError(
            'A reference (receipt number or photo) is required above '
            f'{threshold:,.0f} FCFA.'
        )

    expense = Expense(
        pub=pub, kind=Expense.Kind.EXPENSE, category=category,
        source=source, amount=amount, description=description,
        reference=reference, recorded_by=user,
        idempotency_key=idempotency_key,
    )

    if not above:
        _decide_now(expense, user, date_field='expense_date', pub=pub)
    elif membership.role == R.OWNER:
        _decide_now(expense, user, date_field='expense_date', pub=pub)
        expense.approved_by = user
    else:
        expense.status = Status.PENDING

    expense.save()

    record_audit_event(
        pub=pub, actor=user, action='expense.recorded', obj=expense,
        after=_snapshot(
            expense, 'amount', 'source', 'status', 'description',
            'reference',
        ),
    )
    if expense.status == Status.PENDING:
        notify_owners(
            pub=pub, kind=Notification.Kind.APPROVAL_NEEDED,
            title=f'Dépense à approuver : {expense.amount:,.0f} FCFA',
            body=f'{expense.description} ({expense.source}), '
                 f'par {user.get_username()}.',
            dedupe_key=f'expense_pending:{expense.pk}', obj=expense,
        )
    return expense


@transaction.atomic
def approve_expense(*, expense_id, user):
    expense = Expense.objects.select_for_update().get(pk=expense_id)
    _require_approver(expense, user)
    if expense.status != Status.PENDING:
        raise ValidationError('Only a pending expense can be approved.')

    _decide_now(
        expense, user, date_field='expense_date', pub=expense.pub,
    )
    expense.approved_by = user
    expense.save()

    record_audit_event(
        pub=expense.pub, actor=user, action='expense.approved',
        obj=expense,
        before={'status': 'PENDING'},
        after=_snapshot(expense, 'amount', 'source', 'expense_date'),
    )
    return expense


@transaction.atomic
def reject_expense(*, expense_id, user, reason):
    expense = Expense.objects.select_for_update().get(pk=expense_id)
    _require_approver(expense, user)
    if expense.status != Status.PENDING:
        raise ValidationError('Only a pending expense can be rejected.')
    reason = _clean(reason, 'A reason', required=True, max_length=500)

    expense.status = Status.REJECTED
    expense.reason = reason
    expense.approved_by = user
    expense.decided_at = credit_math.now()
    expense.save()

    record_audit_event(
        pub=expense.pub, actor=user, action='expense.rejected',
        obj=expense, reason=reason,
        before={'status': 'PENDING'},
        after=_snapshot(expense, 'amount', 'source', 'status'),
    )
    return expense


@transaction.atomic
def reverse_expense(*, expense_id, user, reason):
    """Cancel an approved expense: the money returns to its source."""
    original = Expense.objects.select_for_update().get(pk=expense_id)
    require_pub_roles(
        pub_id=original.pub_id, user=user, allowed_roles=MANAGERS,
    )
    reason = _clean(reason, 'A reason', required=True, max_length=500)

    if (
        original.kind != Expense.Kind.EXPENSE
        or original.status != Status.APPROVED
    ):
        raise ValidationError('Only an approved expense can be reversed.')
    if Expense.objects.filter(reverses=original).exists():
        raise ValidationError('This expense has already been reversed.')

    pub = original.pub
    reversal = Expense(
        pub=pub, kind=Expense.Kind.REVERSAL, category=original.category,
        source=original.source, amount=original.amount,
        description=f'Annulation: {original.description}'[:255],
        reference=original.reference, reverses=original, reason=reason,
        recorded_by=user, approved_by=user,
    )
    _decide_now(reversal, user, date_field='expense_date', pub=pub)
    reversal.save()

    record_audit_event(
        pub=pub, actor=user, action='expense.reversed', obj=original,
        reason=reason,
        after={'reversal_id': str(reversal.pk), 'amount': str(original.amount)},
    )
    return reversal


@transaction.atomic
def correct_expense(
    *, expense_id, user, reason, category_id, source, amount,
    description, reference='',
):
    """Reverse a wrong expense and record the right one, atomically."""
    reversal = reverse_expense(
        expense_id=expense_id, user=user, reason=reason,
    )
    replacement = record_expense(
        pub_id=reversal.pub_id, user=user, category_id=category_id,
        source=source, amount=amount, description=description,
        reference=reference,
    )
    return reversal, replacement


# ---------------------------------------------------------- cash movements

@transaction.atomic
def record_movement(
    *, pub_id, user, kind, source, amount, reason, destination='',
    reference='', idempotency_key=None,
):
    """
    Record opening float, money added or removed, a bank deposit, or a
    transfer between sources. Cashier, manager or owner. Money going out
    above the threshold waits for approval, like an expense.
    """
    membership = require_pub_roles(
        pub_id=pub_id, user=user, allowed_roles=RECORDERS,
    )
    pub = _lock_pub(pub_id)

    existing = _idempotent(CashMovement, idempotency_key, user, pub.pk)
    if existing is not None:
        return existing

    if kind not in CashMovement.Kind.values or kind == CashMovement.Kind.REVERSAL:
        raise ValidationError('Unknown kind of money movement.')

    amount = _amount(amount)
    source = _source(source)
    reason = _clean(reason, 'A reason', required=True, max_length=500)
    reference = _clean(
        reference, 'Reference', required=False, max_length=100,
    ).upper()

    if kind == CashMovement.Kind.TRANSFER:
        destination = _source(destination)
        if destination == source:
            raise ValidationError('Choose two different sources.')
    else:
        if destination:
            raise ValidationError(
                'Only a transfer has a destination.'
            )

    movement = CashMovement(
        pub=pub, kind=kind, source=source, destination=destination,
        amount=amount, reason=reason, reference=reference,
        recorded_by=user, idempotency_key=idempotency_key,
    )

    needs_owner = (
        kind in OUTGOING_KINDS and amount > get_approval_threshold(pub)
    )
    if not needs_owner:
        _decide_now(movement, user, date_field='movement_date', pub=pub)
    elif membership.role == R.OWNER:
        _decide_now(movement, user, date_field='movement_date', pub=pub)
        movement.approved_by = user
    else:
        movement.status = Status.PENDING

    movement.save()

    record_audit_event(
        pub=pub, actor=user, action='cash_movement.recorded',
        obj=movement, reason=reason,
        after=_snapshot(
            movement, 'kind', 'amount', 'source', 'destination', 'status',
        ),
    )
    if (
        movement.status == Status.APPROVED
        and movement.amount > LARGE_MOVEMENT
        and membership.role != R.OWNER
    ):
        notify_owners(
            pub=pub, kind=Notification.Kind.SENSITIVE_ACTION,
            title=f'Gros mouvement d\'argent : {movement.amount:,.0f} FCFA',
            body=f'{movement.get_kind_display()} ({movement.source}), '
                 f'par {user.get_username()}. Motif : {movement.reason}',
            dedupe_key=f'movement_large:{movement.pk}', obj=movement,
        )
    if movement.status == Status.PENDING:
        notify_owners(
            pub=pub, kind=Notification.Kind.APPROVAL_NEEDED,
            title=f'Mouvement à approuver : {movement.amount:,.0f} FCFA',
            body=f'{movement.get_kind_display()} ({movement.source}), '
                 f'par {user.get_username()}. Motif : {movement.reason}',
            dedupe_key=f'movement_pending:{movement.pk}', obj=movement,
        )
    return movement


@transaction.atomic
def approve_movement(*, movement_id, user):
    movement = CashMovement.objects.select_for_update().get(pk=movement_id)
    _require_approver(movement, user)
    if movement.status != Status.PENDING:
        raise ValidationError('Only a pending movement can be approved.')

    _decide_now(
        movement, user, date_field='movement_date', pub=movement.pub,
    )
    movement.approved_by = user
    movement.save()

    record_audit_event(
        pub=movement.pub, actor=user, action='cash_movement.approved',
        obj=movement, before={'status': 'PENDING'},
        after=_snapshot(movement, 'kind', 'amount', 'movement_date'),
    )
    return movement


@transaction.atomic
def reject_movement(*, movement_id, user, reason):
    movement = CashMovement.objects.select_for_update().get(pk=movement_id)
    _require_approver(movement, user)
    if movement.status != Status.PENDING:
        raise ValidationError('Only a pending movement can be rejected.')
    reason = _clean(reason, 'A reason', required=True, max_length=500)

    movement.status = Status.REJECTED
    movement.decision_reason = reason
    movement.approved_by = user
    movement.decided_at = credit_math.now()
    movement.save()

    record_audit_event(
        pub=movement.pub, actor=user, action='cash_movement.rejected',
        obj=movement, reason=reason, before={'status': 'PENDING'},
        after=_snapshot(movement, 'kind', 'amount', 'status'),
    )
    return movement


@transaction.atomic
def reverse_movement(*, movement_id, user, reason):
    """Undo an approved movement with a reversal row and a reason."""
    original = CashMovement.objects.select_for_update().get(pk=movement_id)
    require_pub_roles(
        pub_id=original.pub_id, user=user, allowed_roles=MANAGERS,
    )
    reason = _clean(reason, 'A reason', required=True, max_length=500)

    if (
        original.kind == CashMovement.Kind.REVERSAL
        or original.status != Status.APPROVED
    ):
        raise ValidationError('Only an approved movement can be reversed.')
    if CashMovement.objects.filter(reverses=original).exists():
        raise ValidationError('This movement has already been reversed.')

    pub = original.pub
    reversal = CashMovement(
        pub=pub, kind=CashMovement.Kind.REVERSAL, source=original.source,
        destination=original.destination, amount=original.amount,
        reason=reason, reference=original.reference, reverses=original,
        recorded_by=user, approved_by=user,
    )
    _decide_now(reversal, user, date_field='movement_date', pub=pub)
    # A reversal of a non-transfer has no destination; keep the original's.
    reversal.save()

    record_audit_event(
        pub=pub, actor=user, action='cash_movement.reversed', obj=original,
        reason=reason,
        after={'reversal_id': str(reversal.pk), 'amount': str(original.amount)},
    )
    return reversal


# --------------------------------------------------------------- balances

def _day_bounds(pub, start, end):
    tz = ZoneInfo(pub.timezone)
    first = datetime.combine(start, time.min, tzinfo=tz) if start else None
    last = (
        datetime.combine(end + timedelta(days=1), time.min, tzinfo=tz)
        if end else None
    )
    return first, last


def _movement_effect(row):
    """(source delta, destination delta) of one approved movement row."""
    kind = row['kind']
    amount = row['amount']
    if kind == CashMovement.Kind.REVERSAL:
        kind = row['reverses__kind']
        sign = -1
    else:
        sign = 1

    inflow = kind in (
        CashMovement.Kind.OPENING_FLOAT, CashMovement.Kind.MONEY_ADDED,
    )
    if inflow:
        return {row['source']: sign * amount}
    if kind == CashMovement.Kind.TRANSFER:
        return {
            row['source']: -sign * amount,
            row['destination']: sign * amount,
        }
    return {row['source']: -sign * amount}


def _flows_between(pub, first=None, last=None):
    """
    Money in and out of each source between two moments
    (first inclusive, last exclusive). Expenses and movements count
    from the moment they were approved; payments from the moment
    they were recorded.
    """
    zero = Decimal('0')
    flows = {
        s: {'sales_in': zero, 'refunds_out': zero, 'expenses_out': zero,
            'movements_net': zero}
        for s in MoneySource.values
    }

    def window(qs, field):
        if first:
            qs = qs.filter(**{f'{field}__gte': first})
        if last:
            qs = qs.filter(**{f'{field}__lt': last})
        return qs

    payments = window(Payment.objects.filter(pub=pub), 'created_at')
    for row in payments.values('method', 'kind').annotate(t=Sum('amount')):
        key = 'sales_in' if row['kind'] == Payment.Kind.PAYMENT else 'refunds_out'
        flows[row['method']][key] += row['t']

    expenses = window(
        Expense.objects.filter(pub=pub, status=Status.APPROVED),
        'decided_at',
    )
    for row in expenses.values('source', 'kind').annotate(t=Sum('amount')):
        sign = 1 if row['kind'] == Expense.Kind.EXPENSE else -1
        flows[row['source']]['expenses_out'] += sign * row['t']

    movements = window(
        CashMovement.objects.filter(pub=pub, status=Status.APPROVED),
        'decided_at',
    )
    for row in movements.values(
        'kind', 'source', 'destination', 'amount', 'reverses__kind',
    ):
        for source, delta in _movement_effect(row).items():
            flows[source]['movements_net'] += delta

    return flows


def _flows(pub, start=None, end=None):
    """Like _flows_between, but for whole days in the pub's timezone."""
    first, last = _day_bounds(pub, start, end)
    return _flows_between(pub, first, last)


def _net(flow):
    return (
        flow['sales_in'] - flow['refunds_out'] - flow['expenses_out']
        + flow['movements_net']
    )


def money_position(*, pub_id, user, start=None, end=None):
    """
    What each source (cash, MTN MoMo, Orange Money) holds, for a day or
    a range of days in the pub's timezone. Manager or owner only.

    Returns per source: opening balance (before `start`), the flows in
    the period, and the closing balance. With no dates it is the
    all-time balance. A negative balance is flagged, not blocked.
    """
    require_pub_roles(pub_id=pub_id, user=user, allowed_roles=MANAGERS)
    pub = Pub.objects.get(pk=pub_id)

    if start and end and end < start:
        raise ValidationError('The end date is before the start date.')

    period = _flows(pub, start, end)
    if start:
        before = _flows(pub, None, start - timedelta(days=1))
    else:
        before = None

    result = {}
    for source in MoneySource.values:
        opening = _net(before[source]) if before else Decimal('0')
        flow = period[source]
        closing = opening + _net(flow)
        result[source] = {
            **flow,
            'opening': opening,
            'closing': closing,
            'is_negative': closing < 0,
        }

    result['pending_expenses'] = Expense.objects.filter(
        pub=pub, status=Status.PENDING,
    ).count()
    result['pending_movements'] = CashMovement.objects.filter(
        pub=pub, status=Status.PENDING,
    ).count()
    return result


def expense_report(*, pub_id, user, start, end):
    """
    What was spent between two days (inclusive, pub timezone), by
    category. Approved expenses count, reversals take money back.
    Manager or owner only.
    """
    require_pub_roles(pub_id=pub_id, user=user, allowed_roles=MANAGERS)
    pub = Pub.objects.get(pk=pub_id)
    if end < start:
        raise ValidationError('The end date is before the start date.')

    first, last = _day_bounds(pub, start, end)
    rows = (
        Expense.objects.filter(
            pub=pub, status=Status.APPROVED,
            decided_at__gte=first, decided_at__lt=last,
        )
        .values('category__name', 'kind')
        .annotate(t=Sum('amount'))
    )
    by_category = {}
    for row in rows:
        sign = 1 if row['kind'] == Expense.Kind.EXPENSE else -1
        name = row['category__name']
        by_category[name] = by_category.get(name, Decimal('0')) + sign * row['t']

    categories = sorted(
        ({'name': n, 'total': t} for n, t in by_category.items() if t),
        key=lambda c: -c['total'],
    )
    total = sum((c['total'] for c in categories), Decimal('0'))
    for c in categories:
        c['share'] = (c['total'] * 100 / total).quantize(Decimal('1')) \
            if total else Decimal('0')
    return {'start': start, 'end': end, 'total': total, 'categories': categories}

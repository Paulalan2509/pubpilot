"""
Daily closing: compare what the system expects in each money source
with what was really counted, and record every difference.

- A manager or owner closes. An employee cannot.
- The period runs from the previous closing to now (not midnight to
  midnight), so a late night is never split in two.
- Open bills block the closing: finish or void them first. Pending
  expenses and movements do not block it, but are listed.
- Each source starts from what was actually counted last time, so one
  shortage is recorded once and does not repeat every night.
- A difference needs a reason. A large one flags the closing for the
  owner. A closing is never edited; only the owner can reopen the
  latest one, with a reason.
"""

from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Count, Sum

from accounts.models import PubMembership
from accounts.permissions import require_pub_roles
from core.audit import record_audit_event
from core.models import Notification, Pub, PubSetting
from core.notifications import notify_owners
from sales import credit_math
from sales.models import Payment, Sale

from .models import (
    CashMovement,
    ClosingLine,
    DailyClosing,
    Expense,
    MoneySource,
    RegisterSession,
    Status,
)
from .services import (
    _clean,
    _flows_between,
    _lock_pub,
    _net,
)

R = PubMembership.Role
MANAGERS = (R.OWNER, R.MANAGER)

# A difference up to this many FCFA closes normally; larger is flagged.
# This is the default; the owner can change it per pub.
SMALL_DIFFERENCE = Decimal('1000')


def get_closing_tolerance(pub):
    setting = PubSetting.objects.filter(pub=pub).first()
    if setting is None:
        return SMALL_DIFFERENCE
    return Decimal(setting.closing_tolerance)


@transaction.atomic
def set_closing_tolerance(*, pub_id, user, amount, reason):
    """Owner only: the difference above which a closing is flagged."""
    require_pub_roles(pub_id=pub_id, user=user, allowed_roles=(R.OWNER,))
    pub = _lock_pub(pub_id)
    try:
        amount = Decimal(str(amount).strip())
    except Exception:
        raise ValidationError('The tolerance is not a valid number.')
    if not amount.is_finite() or amount < 0:
        raise ValidationError('The tolerance cannot be negative.')
    if amount.as_tuple().exponent < -2:
        raise ValidationError('Amount cannot have more than 2 decimal places.')
    amount = amount.quantize(Decimal('0.01'))
    reason = _clean(reason, 'A reason', required=True, max_length=500)

    setting, _ = PubSetting.objects.select_for_update().get_or_create(pub=pub)
    before = str(Decimal(setting.closing_tolerance).quantize(Decimal('0.01')))
    setting.closing_tolerance = amount
    setting.save(update_fields=['closing_tolerance', 'updated_at'])
    record_audit_event(
        pub=pub, actor=user, action='daily_closing.tolerance_changed',
        obj=setting, reason=reason,
        before={'tolerance': before}, after={'tolerance': str(amount)},
    )
    return setting


def _last_closing(pub):
    return (
        DailyClosing.objects.filter(pub=pub, status=DailyClosing.Status.CLOSED)
        .order_by('-period_end')
        .first()
    )


def _counted_amount(source, value):
    """A counted amount: zero or more, at most 2 decimals."""
    try:
        amount = Decimal(str(value).strip())
    except Exception:
        amount = None
    if (
        amount is None or not amount.is_finite() or amount < 0
        or amount.as_tuple().exponent < -2
    ):
        raise ValidationError(
            f'Counted amount for {source} must be zero or a positive '
            'number with at most 2 decimals.'
        )
    return amount


def _s(value):
    return str(Decimal(value).quantize(Decimal('0.01')))


def _summary(pub, first, last, flows):
    """The figures of the period, frozen into the closing."""
    sales = Sale.objects.filter(pub=pub, completed_at__lt=last)
    voided = Sale.objects.filter(pub=pub, voided_at__lt=last)
    expenses = Expense.objects.filter(
        pub=pub, status=Status.APPROVED, decided_at__lt=last,
    )
    payments = Payment.objects.filter(pub=pub, created_at__lt=last)
    if first:
        sales = sales.filter(completed_at__gte=first)
        voided = voided.filter(voided_at__gte=first)
        expenses = expenses.filter(decided_at__gte=first)
        payments = payments.filter(created_at__gte=first)

    sold = sales.aggregate(n=Count('pk'), total=Sum('total_amount'),
                           credit=Sum('credit_amount'))
    by_category = {}
    for row in expenses.values('category__name', 'kind').annotate(t=Sum('amount')):
        sign = 1 if row['kind'] == Expense.Kind.EXPENSE else -1
        name = row['category__name']
        by_category[name] = by_category.get(name, Decimal('0')) + sign * row['t']

    repaid = (
        payments.filter(kind=Payment.Kind.PAYMENT, settlement__isnull=False)
        .aggregate(t=Sum('amount'))['t'] or Decimal('0')
    )

    return {
        'sales_count': sold['n'],
        'sales_total': _s(sold['total'] or 0),
        'voided_count': voided.count(),
        'credit_given': _s(sold['credit'] or 0),
        'repayments_received': _s(repaid),
        'sales_in': {k: _s(v['sales_in']) for k, v in flows.items()},
        'refunds_out': {k: _s(v['refunds_out']) for k, v in flows.items()},
        'expenses_out': {k: _s(v['expenses_out']) for k, v in flows.items()},
        'movements_net': {k: _s(v['movements_net']) for k, v in flows.items()},
        'expenses_by_category': {k: _s(v) for k, v in sorted(by_category.items())},
        'pending_expenses': Expense.objects.filter(
            pub=pub, status=Status.PENDING).count(),
        'pending_movements': CashMovement.objects.filter(
            pub=pub, status=Status.PENDING).count(),
    }


def _prepare(pub):
    """Work out the period, the expected balances and the summary."""
    last = _last_closing(pub)
    first = last.period_end if last else None
    now = credit_math.now()
    session = RegisterSession.objects.filter(
        pub=pub, closing__isnull=True).first()
    if session is not None:
        # The day starts from the counted opening, not the last closing.
        first = session.opened_at
    if first and now <= first:
        raise ValidationError('Nothing has happened since the last closing.')

    opening = {s: Decimal('0') for s in MoneySource.values}
    if session is not None:
        for source, value in session.counted.items():
            opening[source] = Decimal(value)
    elif last:
        for line in last.lines.all():
            opening[line.source] = line.counted

    flows = _flows_between(pub, first, now)
    expected = {s: opening[s] + _net(flows[s]) for s in MoneySource.values}
    return {
        'first': first, 'last': now, 'opening': opening,
        'expected': expected, 'flows': flows,
        'summary': _summary(pub, first, now, flows),
        'open_bills': Sale.objects.filter(
            pub=pub, status=Sale.Status.OPEN).count(),
    }


def preview_closing(*, pub_id, user):
    """What closing now would look like, without saving anything."""
    require_pub_roles(pub_id=pub_id, user=user, allowed_roles=MANAGERS)
    pub = Pub.objects.get(pk=pub_id)
    data = _prepare(pub)
    open_list = list(
        Sale.objects.filter(pub=pub, status=Sale.Status.OPEN)
        .select_related('opened_by').order_by('number')[:50]
    )
    return {
        'period_start': data['first'], 'period_end': data['last'],
        'opening': data['opening'], 'expected': data['expected'],
        'summary': data['summary'], 'open_bills': data['open_bills'],
        'open_bill_list': open_list,
        'pending_expenses': data['summary']['pending_expenses'],
        'pending_movements': data['summary']['pending_movements'],
        'tolerance': get_closing_tolerance(pub),
        'can_close': data['open_bills'] == 0,
    }


def list_closings(*, pub_id, user, limit=30):
    """The latest closings, newest first. Managers and the owner."""
    require_pub_roles(pub_id=pub_id, user=user, allowed_roles=MANAGERS)
    return list(
        DailyClosing.objects.filter(pub_id=pub_id)
        .select_related('closed_by').prefetch_related('lines')
        .order_by('-period_end')[:limit]
    )


@transaction.atomic
def close_day(*, pub_id, user, counted, reasons=None, idempotency_key=None):
    """
    Close the period. `counted` maps each source (CASH, MTN_MOMO,
    ORANGE_MOMO) to the amount really there. `reasons` maps a source to
    the explanation of its difference.
    """
    require_pub_roles(pub_id=pub_id, user=user, allowed_roles=MANAGERS)
    pub = _lock_pub(pub_id)

    if idempotency_key is not None:
        existing = DailyClosing.objects.filter(
            idempotency_key=idempotency_key).first()
        if existing is not None:
            if existing.closed_by_id != user.pk or existing.pub_id != pub.pk:
                raise ValidationError('This request key has already been used.')
            return existing

    reasons = reasons or {}
    counted = counted or {}
    if set(counted) != set(MoneySource.values):
        raise ValidationError(
            'Enter the counted amount for Cash, MTN MoMo and Orange Money.'
        )
    amounts = {
        source: _counted_amount(source, counted[source])
        for source in MoneySource.values
    }

    data = _prepare(pub)

    open_bills = data['open_bills']
    if open_bills:
        raise ValidationError(
            f'{open_bills} bill(s) are still open. Complete or void them '
            'before closing.'
        )

    tolerance = get_closing_tolerance(pub)
    needs_review = False
    lines = []
    for source in MoneySource.values:
        expected = data['expected'][source]
        diff = amounts[source] - expected
        reason = _clean(
            reasons.get(source, ''), f'The reason for {source}',
            required=False, max_length=500,
        )
        if diff != 0 and not reason:
            raise ValidationError(
                f'{source}: counted {amounts[source]} but expected '
                f'{expected}. A reason is required for the difference.'
            )
        if abs(diff) > tolerance:
            needs_review = True
        lines.append((source, expected, amounts[source], diff, reason))

    closing = DailyClosing.objects.create(
        pub=pub, period_start=data['first'], period_end=data['last'],
        needs_review=needs_review, summary=data['summary'],
        closed_by=user, idempotency_key=idempotency_key,
    )
    RegisterSession.objects.filter(
        pub=pub, closing__isnull=True).update(closing=closing)
    for source, expected, counted_amount, diff, reason in lines:
        ClosingLine.objects.create(
            closing=closing, source=source,
            opening=data['opening'][source], expected=expected,
            counted=counted_amount, difference=diff, reason=reason,
        )

    record_audit_event(
        pub=pub, actor=user,
        action='daily_closing.flagged' if needs_review
        else 'daily_closing.closed',
        obj=closing,
        after={
            'needs_review': needs_review,
            'lines': {
                s: {'expected': _s(e), 'counted': _s(c), 'difference': _s(d)}
                for s, e, c, d, _ in lines
            },
        },
    )
    if needs_review:
        big = [
            f'{s}: {_s(d)}' for s, _, _, d, _ in lines
            if abs(d) > tolerance
        ]
        notify_owners(
            pub=pub, kind=Notification.Kind.CLOSING,
            title='Clôture avec écart important',
            body=' ; '.join(big) + f'. Par {user.get_username()}.',
            dedupe_key=f'closing_flagged:{closing.pk}', obj=closing,
        )
    else:
        notify_owners(
            pub=pub, kind=Notification.Kind.CLOSING,
            title='Journée clôturée',
            body=f'Par {user.get_username()}. Aucun écart important.',
            dedupe_key=f'closing_done:{closing.pk}', obj=closing,
        )
    return closing


@transaction.atomic
def reopen_closing(*, closing_id, user, reason):
    """Owner only, latest closing only. A new closing then replaces it."""
    closing = DailyClosing.objects.select_for_update().get(pk=closing_id)
    require_pub_roles(
        pub_id=closing.pub_id, user=user, allowed_roles=(R.OWNER,),
    )
    pub = _lock_pub(closing.pub_id)
    reason = _clean(reason, 'A reason', required=True, max_length=500)

    if closing.status != DailyClosing.Status.CLOSED:
        raise ValidationError('This closing is already reopened.')
    latest = _last_closing(pub)
    if latest is None or latest.pk != closing.pk:
        raise ValidationError('Only the latest closing can be reopened.')

    if RegisterSession.objects.filter(
            pub=pub, closing__isnull=True).exists():
        raise ValidationError(
            'The register is open again. Close it before reopening '
            'an earlier closing.')
    # The opening it covered is open again, so the new closing starts there.
    RegisterSession.objects.filter(closing=closing).update(closing=None)
    closing.status = DailyClosing.Status.REOPENED
    closing.reopened_by = user
    closing.reopened_at = credit_math.now()
    closing.reopen_reason = reason
    closing.save(update_fields=[
        'status', 'reopened_by', 'reopened_at', 'reopen_reason',
    ])

    record_audit_event(
        pub=pub, actor=user, action='daily_closing.reopened', obj=closing,
        reason=reason, before={'status': 'CLOSED'},
        after={'status': 'REOPENED'},
    )
    notify_owners(
        pub=pub, kind=Notification.Kind.CLOSING,
        title='Clôture rouverte', body=reason,
        dedupe_key=f'closing_reopened:{closing.pk}', obj=closing,
    )
    return closing


def closing_sheet(*, closing_id, user):
    """Everything on one closed day, for display or printing."""
    closing = DailyClosing.objects.select_related('closed_by').get(
        pk=closing_id)
    require_pub_roles(
        pub_id=closing.pub_id, user=user, allowed_roles=MANAGERS,
    )
    return {
        'closing': closing,
        'lines': list(closing.lines.all()),
        'summary': closing.summary,
    }


@transaction.atomic
def review_closing(*, closing_id, user):
    """Owner only: mark a flagged closing as looked at."""
    closing = DailyClosing.objects.select_for_update().get(pk=closing_id)
    require_pub_roles(
        pub_id=closing.pub_id, user=user, allowed_roles=(R.OWNER,),
    )
    if not closing.needs_review:
        raise ValidationError('This closing was not flagged for review.')
    if closing.reviewed_at is not None:
        raise ValidationError('This closing has already been reviewed.')

    closing.reviewed_by = user
    closing.reviewed_at = credit_math.now()
    closing.save(update_fields=['reviewed_by', 'reviewed_at'])

    record_audit_event(
        pub=closing.pub, actor=user, action='daily_closing.reviewed',
        obj=closing, after={'reviewed': True},
    )
    return closing

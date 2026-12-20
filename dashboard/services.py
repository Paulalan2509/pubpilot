"""
Owner dashboard and review queue.

Every figure is worked out from the source records each time, so it
always matches them. Nothing here changes any data.

What each role sees:
- owner: everything
- manager: sales, open bills, low stock
- cashier: like a manager for sales and open bills, nothing else
- employee (waitress): only the notes she opened
"""

from datetime import datetime, time, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from django.core.exceptions import ValidationError
from django.db.models import Count, F, Sum

from accounts.models import PubMembership
from accounts.permissions import require_active_pub_member
from core.models import AuditEvent, Notification, Pub
from customers.models import Customer
from finance.closing_services import _last_closing, _prepare
from finance.models import CashMovement, DailyClosing, Expense, Status
from inventory.models import (
    StockAdjustment,
    StockBalance,
    StockCount,
)
from sales import credit_math
from sales.models import Payment, Sale

R = PubMembership.Role

RANGES = ('today', 'yesterday', 'last_7_days', 'last_30_days', 'custom')
MAX_CUSTOM_DAYS = 366


def _zero():
    return Decimal('0')


def resolve_period(pub, range_key='today', start=None, end=None):
    """
    Turn a range name into (first moment, last moment, label).

    'today' is the period since the last closing, or since 00:00 in the
    pub's timezone if there is none. The other ranges are whole days in
    the pub's timezone.
    """
    if range_key not in RANGES:
        raise ValidationError('Unknown range.')

    tz = ZoneInfo(pub.timezone)
    today = credit_math.pub_today(pub)
    now = credit_math.now()

    def midnight(day):
        return datetime.combine(day, time.min, tzinfo=tz)

    if range_key == 'today':
        closing = _last_closing(pub)
        first = closing.period_end if closing else midnight(today)
        if first > now:
            first = midnight(today)
        return first, now, 'today'

    if range_key == 'yesterday':
        day = today - timedelta(days=1)
        first_day, last_day = day, day
    elif range_key == 'last_7_days':
        first_day, last_day = today - timedelta(days=6), today
    elif range_key == 'last_30_days':
        first_day, last_day = today - timedelta(days=29), today
    else:
        if start is None or end is None:
            raise ValidationError('A custom range needs a start and an end.')
        if end < start:
            raise ValidationError('The end date is before the start date.')
        if (end - start).days >= MAX_CUSTOM_DAYS:
            raise ValidationError('The range is too long.')
        first_day, last_day = start, end

    return (
        midnight(first_day), midnight(last_day + timedelta(days=1)),
        range_key,
    )


def _window(qs, field, first, last):
    return qs.filter(**{f'{field}__gte': first, f'{field}__lt': last})


def _sales_figures(pub, first, last, *, only_user=None):
    """
    Gross sales are completed, still-valid bills. Payments, credit,
    repayments and refunds are shown separately so they are never mixed.
    """
    sales = _window(
        Sale.objects.filter(pub=pub, status=Sale.Status.COMPLETED),
        'completed_at', first, last,
    )
    if only_user is not None:
        sales = sales.filter(opened_by=only_user)
    totals = sales.aggregate(n=Count('pk'), total=Sum('total_amount'),
                             credit=Sum('credit_amount'))
    return {
        'sales_count': totals['n'],
        'sales_total': totals['total'] or _zero(),
        'credit_issued': totals['credit'] or _zero(),
    }


def _payment_figures(pub, first, last):
    rows = _window(
        Payment.objects.filter(pub=pub), 'created_at', first, last,
    )
    received, refunds, repaid = {}, {}, _zero()
    for row in rows.values('method', 'kind', 'settlement').annotate(
        t=Sum('amount'),
    ):
        method, amount = row['method'], row['t']
        if row['kind'] == Payment.Kind.REFUND:
            refunds[method] = refunds.get(method, _zero()) + amount
        else:
            received[method] = received.get(method, _zero()) + amount
            if row['settlement'] is not None:
                repaid += amount
    return {
        'payments_received_by_method': received,
        'refunds_by_method': refunds,
        'repayments_received': repaid,
    }


def low_stock_products(pub):
    rows = StockBalance.objects.filter(
        pub=pub, product__is_active=True, product__track_inventory=True,
        product__reorder_level__isnull=False,
        quantity__lte=F('product__reorder_level'),
    ).select_related('product').order_by('product__name')
    return [
        {
            'product_id': b.product_id, 'name': b.product.name,
            'quantity': b.quantity, 'reorder_level': b.product.reorder_level,
        }
        for b in rows
    ]


def _credit_figures(pub):
    outstanding, overdue_total, overdue_customers = _zero(), _zero(), 0
    customers = Customer.objects.filter(
        pub=pub, sales__credit_amount__gt=0,
        sales__status=Sale.Status.COMPLETED,
    ).distinct()
    for customer in customers:
        position = credit_math.customer_position(customer)
        outstanding += position['outstanding']
        overdue_total += position['overdue']
        if position['overdue'] > 0:
            overdue_customers += 1
    return {
        'credit_outstanding': outstanding,
        'credit_overdue': overdue_total,
        'overdue_customers': overdue_customers,
    }


def _closing_status(pub):
    closing = _last_closing(pub)
    if closing is None:
        return {'last_closing_at': None, 'needs_review': False,
                'reviewed': False}
    return {
        'last_closing_at': closing.period_end,
        'needs_review': closing.needs_review,
        'reviewed': closing.reviewed_at is not None,
    }


def dashboard_summary(
    *, pub_id, user, range_key='today', start=None, end=None,
):
    membership = require_active_pub_member(pub_id=pub_id, user=user)
    pub = Pub.objects.get(pk=pub_id)
    first, last, label = resolve_period(pub, range_key, start, end)

    result = {
        'role': membership.role,
        'range': label,
        'period_start': first,
        'period_end': last,
        'timezone': pub.timezone,
    }

    if membership.role == R.EMPLOYEE:
        result.update(_sales_figures(pub, first, last, only_user=user))
        return result

    result.update(_sales_figures(pub, first, last))
    result['open_bills'] = Sale.objects.filter(
        pub=pub, status=Sale.Status.OPEN).count()
    result['low_stock'] = low_stock_products(pub)

    if membership.role != R.OWNER:
        return result

    result.update(_payment_figures(pub, first, last))
    result.update(_credit_figures(pub))
    result['closing'] = _closing_status(pub)

    expenses = _window(
        Expense.objects.filter(pub=pub, status=Status.APPROVED),
        'decided_at', first, last,
    )
    spent, by_source = _zero(), {}
    for row in expenses.values('source', 'kind').annotate(t=Sum('amount')):
        sign = 1 if row['kind'] == Expense.Kind.EXPENSE else -1
        by_source[row['source']] = (
            by_source.get(row['source'], _zero()) + sign * row['t']
        )
        spent += sign * row['t']
    result['expenses_total'] = spent
    result['expenses_by_source'] = by_source

    result['voided_count'] = _window(
        Sale.objects.filter(pub=pub, status=Sale.Status.VOIDED),
        'voided_at', first, last,
    ).count()
    result['sensitive_actions'] = {
        row['action']: row['n']
        for row in _window(
            AuditEvent.objects.filter(pub=pub), 'created_at', first, last,
        ).values('action').annotate(n=Count('pk'))
    }

    try:
        result['cash_expected'] = _prepare(pub)['expected']
    except ValidationError:
        result['cash_expected'] = None

    result['review_count'] = review_queue(
        pub_id=pub_id, user=user)['total']
    result['unread_notifications'] = Notification.objects.filter(
        pub=pub, recipient=user, read_at__isnull=True).count()
    return result


def review_queue(*, pub_id, user):
    """
    Everything waiting for the owner's decision, in one list. An item
    leaves the list as soon as the owner acts on it. Owner only.
    """
    membership = require_active_pub_member(pub_id=pub_id, user=user)
    if membership.role != R.OWNER:
        raise ValidationError(
            'You do not have permission to perform this action.'
        )

    expenses = list(Expense.objects.filter(
        pub_id=pub_id, status=Status.PENDING,
    ).values('id', 'amount', 'source', 'description', 'recorded_at'))
    movements = list(CashMovement.objects.filter(
        pub_id=pub_id, status=Status.PENDING,
    ).values('id', 'kind', 'amount', 'source', 'reason', 'recorded_at'))
    closings = list(DailyClosing.objects.filter(
        pub_id=pub_id, status=DailyClosing.Status.CLOSED,
        needs_review=True, reviewed_at__isnull=True,
    ).values('id', 'period_end', 'closed_by__username'))
    counts = list(StockCount.objects.filter(
        pub_id=pub_id, status=StockCount.Status.SUBMITTED,
    ).values('id', 'reference', 'submitted_at'))
    adjustments = list(StockAdjustment.objects.filter(
        pub_id=pub_id, status=StockAdjustment.Status.SUBMITTED,
    ).values('id', 'submitted_at'))
    customers = list(Customer.objects.filter(
        pub_id=pub_id, status=Customer.Status.PENDING,
    ).values('id', 'name', 'phone'))

    queue = {
        'expenses': expenses, 'movements': movements,
        'flagged_closings': closings, 'stock_counts': counts,
        'stock_adjustments': adjustments, 'customers': customers,
    }
    queue['total'] = sum(len(v) for v in queue.values())
    return queue


def daily_sales_series(*, pub_id, user, days=7):
    """
    Sales per day for the last `days` days (pub timezone), oldest first.
    Same role rules as the summary: an employee only sees their own.
    """
    from django.db.models.functions import TruncDate

    membership = require_active_pub_member(pub_id=pub_id, user=user)
    pub = Pub.objects.get(pk=pub_id)
    days = max(1, min(int(days), 31))
    tz = ZoneInfo(pub.timezone)
    today = credit_math.pub_today(pub)
    first_day = today - timedelta(days=days - 1)
    first = datetime.combine(first_day, time.min, tzinfo=tz)
    last = datetime.combine(today + timedelta(days=1), time.min, tzinfo=tz)

    sales = _window(
        Sale.objects.filter(pub=pub, status=Sale.Status.COMPLETED),
        'completed_at', first, last,
    )
    if membership.role == R.EMPLOYEE:
        sales = sales.filter(opened_by=user)
    rows = {
        row['day']: row for row in sales.annotate(
            day=TruncDate('completed_at', tzinfo=tz),
        ).values('day').annotate(total=Sum('total_amount'), n=Count('pk'))
    }
    series = []
    for offset in range(days):
        day = first_day + timedelta(days=offset)
        row = rows.get(day)
        series.append({
            'day': day,
            'total': row['total'] if row else _zero(),
            'count': row['n'] if row else 0,
            'is_today': day == today,
        })
    return series


def hourly_sales_series(*, pub_id, user):
    """Sales per hour for the current service (from the last closing)."""
    from django.db.models.functions import TruncHour

    membership = require_active_pub_member(pub_id=pub_id, user=user)
    pub = Pub.objects.get(pk=pub_id)
    tz = ZoneInfo(pub.timezone)
    first, last, _label = resolve_period(pub, 'today')
    sales = _window(
        Sale.objects.filter(pub=pub, status=Sale.Status.COMPLETED),
        'completed_at', first, last,
    )
    if membership.role == R.EMPLOYEE:
        sales = sales.filter(opened_by=user)
    rows = {
        row['h']: row for row in sales.annotate(
            h=TruncHour('completed_at', tzinfo=tz),
        ).values('h').annotate(total=Sum('total_amount'), n=Count('pk'))
    }
    hour = first.astimezone(tz).replace(minute=0, second=0, microsecond=0)
    end = last.astimezone(tz)
    # Never more than a day of bars.
    if (end - hour) > timedelta(hours=24):
        hour = end.replace(minute=0, second=0, microsecond=0) - timedelta(hours=23)
    series = []
    while hour <= end and len(series) < 25:
        row = rows.get(hour)
        series.append({
            'hour': hour,
            'total': row['total'] if row else _zero(),
            'count': row['n'] if row else 0,
        })
        hour += timedelta(hours=1)
    return series


def today_snapshot(*, pub_id, user):
    """
    Light version of the summary for the sales screen, which is open all
    day: only sales (and open bills for managers/owners). No credit,
    review queue or closing work.
    """
    membership = require_active_pub_member(pub_id=pub_id, user=user)
    pub = Pub.objects.get(pk=pub_id)
    first, last, _ = resolve_period(pub, 'today')
    only = user if membership.role == R.EMPLOYEE else None
    result = {'role': membership.role}
    result.update(_sales_figures(pub, first, last, only_user=only))
    if only is None:
        result['open_bills'] = Sale.objects.filter(
            pub=pub, status=Sale.Status.OPEN).count()
    return result


def sales_trend(*, pub_id, user):
    """Today's sales against the same period yesterday, in percent."""
    membership = require_active_pub_member(pub_id=pub_id, user=user)
    pub = Pub.objects.get(pk=pub_id)
    only = user if membership.role == R.EMPLOYEE else None
    first, last, _ = resolve_period(pub, 'yesterday')
    before = _sales_figures(pub, first, last, only_user=only)['sales_total']
    first, last, _ = resolve_period(pub, 'today')
    now = _sales_figures(pub, first, last, only_user=only)['sales_total']
    if not before:
        return None
    return round((now - before) / before * 100)

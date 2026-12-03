"""
Debt arithmetic shared by the sale, payment and credit services.

A customer's debt is never stored as a running number. It is always
worked out from the bills, payments and write-offs, so every balance
can be explained from the records.
"""

from datetime import timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from django.core.exceptions import ValidationError
from django.db.models import Sum
from django.utils import timezone

from customers.models import Customer

from .models import CreditWriteOff, Payment, Sale


def now():
    """The current time. A single place to fake in tests."""
    return timezone.now()


def pub_today(pub):
    """Today's date in the pub's own timezone."""
    return now().astimezone(ZoneInfo(pub.timezone)).date()


def net_paid(sale):
    """Payments received minus refunds given, for this bill."""
    rows = (
        Payment.objects.filter(sale=sale)
        .values('kind')
        .annotate(total=Sum('amount'))
    )
    totals = {row['kind']: row['total'] for row in rows}
    return (
        totals.get(Payment.Kind.PAYMENT, Decimal('0'))
        - totals.get(Payment.Kind.REFUND, Decimal('0'))
    )


def written_off(sale):
    return (
        CreditWriteOff.objects.filter(sale=sale)
        .aggregate(t=Sum('amount'))['t']
        or Decimal('0')
    )


def sale_balance(sale):
    """What the customer still owes on one credit bill."""
    return sale.total_amount - net_paid(sale) - written_off(sale)


def credit_sales(customer, *, lock=False):
    """The customer's completed credit bills, oldest first."""
    queryset = Sale.objects.filter(
        customer=customer,
        status=Sale.Status.COMPLETED,
        credit_amount__gt=0,
    ).order_by('completed_at', 'pk')

    if lock:
        queryset = queryset.select_for_update(of=('self',))

    return list(queryset)


def open_debts(customer, *, lock=False):
    """[(sale, balance)] for each credit bill still owing, oldest first."""
    debts = []

    for sale in credit_sales(customer, lock=lock):
        balance = sale_balance(sale)
        if balance > 0:
            debts.append((sale, balance))

    return debts


def customer_position(customer):
    """Total owed, the overdue part, and the per-bill detail."""
    today = pub_today(customer.pub)
    entries = []
    outstanding = Decimal('0')
    overdue = Decimal('0')

    for sale, balance in open_debts(customer):
        is_overdue = sale.due_date < today
        outstanding += balance
        if is_overdue:
            overdue += balance
        entries.append({
            'sale': sale,
            'balance': balance,
            'due_date': sale.due_date,
            'overdue': is_overdue,
        })

    return {
        'outstanding': outstanding,
        'overdue': overdue,
        'entries': entries,
    }


def assert_credit_allowed(customer, amount):
    """
    Raise unless this customer may take `amount` more on credit:
    approved, not overdue, and within their limit.
    """

    if customer.status != Customer.Status.APPROVED:
        raise ValidationError(
            'This customer is not approved for credit.'
        )

    position = customer_position(customer)

    if position['overdue'] > 0:
        raise ValidationError(
            f"This customer has an overdue debt of {position['overdue']}. "
            f'No new credit until it is paid.'
        )

    if position['outstanding'] + amount > customer.credit_limit:
        raise ValidationError(
            f"This credit would take the customer over their limit "
            f"({position['outstanding']} owed + {amount} new, "
            f"limit {customer.credit_limit})."
        )


def due_date_for(customer):
    return pub_today(customer.pub) + timedelta(days=customer.credit_term_days)
from decimal import Decimal
from uuid import uuid4

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction

from accounts.models import PubMembership
from accounts.permissions import (
    require_active_pub_member,
    require_pub_roles,
)
from core.audit import record_audit_event
from core.models import Notification
from core.notifications import notify_owners
from customers.models import Customer
from customers.services import _lock_customer

from . import credit_math
from .models import CreditWriteOff, Payment, Sale
from .payment_services import _parse_amount, _prepare_money
from .services import _close_sale, _lock_sale

MANAGERS = [PubMembership.Role.OWNER, PubMembership.Role.MANAGER]
OWNER_ONLY = [PubMembership.Role.OWNER]


@transaction.atomic
def set_sale_customer(*, sale_id, customer_id, user):
    """Attach a named customer to an open bill. Any active member."""

    sale = _lock_sale(sale_id)

    require_active_pub_member(pub_id=sale.pub_id, user=user)

    if sale.status != Sale.Status.OPEN:
        raise ValidationError(
            'A customer can only be attached to an open bill.'
        )

    try:
        customer = Customer.objects.get(pk=customer_id, pub_id=sale.pub_id)
    except Customer.DoesNotExist:
        raise ValidationError('Customer not found in this pub.')

    sale.customer = customer
    sale.customer_name = customer.name
    sale.save(update_fields=['customer', 'customer_name', 'updated_at'])

    return sale


@transaction.atomic
def complete_sale_on_credit(*, sale_id, customer_id, user):
    """
    Close an open bill, leaving what is unpaid as the customer's debt.

    Only an active owner or manager may do this. The customer must be
    approved, have no overdue debt, and stay within their limit. Stock,
    receipt and audit work exactly as for a normal close.
    """

    sale = _lock_sale(sale_id)

    require_pub_roles(
        pub_id=sale.pub_id, user=user, allowed_roles=MANAGERS,
    )

    customer = _lock_customer(customer_id)

    if customer.pub_id != sale.pub_id:
        raise ValidationError('Customer not found in this pub.')

    return _close_sale(sale, user, customer=customer)


@transaction.atomic
def record_repayment(
    *,
    customer_id,
    user,
    method,
    amount,
    amount_received=None,
    reference='',
    idempotency_key=None,
):
    """
    Record money a customer pays toward their debt. Any active member.

    The money is applied to the oldest unpaid credit bill first, then
    the next, and so on. It is recorded as payments on those bills, so
    the same cash, mobile-money and reference rules apply. It is not a
    new sale. Returns the payment rows created.
    """

    customer = _lock_customer(customer_id)

    require_active_pub_member(pub_id=customer.pub_id, user=user)

    if idempotency_key is not None:
        existing = Payment.objects.filter(
            idempotency_key=idempotency_key
        ).first()

        if existing is not None:
            if (
                existing.created_by_id != user.pk
                or existing.sale.customer_id != customer.pk
                or existing.settlement is None
            ):
                raise ValidationError(
                    'This request key has already been used.'
                )
            return list(
                Payment.objects.filter(settlement=existing.settlement)
                .order_by('created_at', 'pk')
            )

    amount, received, reference = _prepare_money(
        pub=customer.pub,
        method=method,
        amount=amount,
        amount_received=amount_received,
        reference=reference,
    )

    if method not in Payment.Method.values:
        raise ValidationError('Unknown payment method.')

    debts = credit_math.open_debts(customer, lock=True)
    outstanding = sum((b for _, b in debts), Decimal('0'))

    if outstanding <= 0:
        raise ValidationError('This customer owes nothing.')

    if amount > outstanding:
        raise ValidationError(
            f'The repayment ({amount}) is more than the customer owes '
            f'({outstanding}).'
        )

    # Oldest debt first.
    allocations = []
    remaining = amount

    for sale, balance in debts:
        part = min(balance, remaining)
        allocations.append((sale, part))
        remaining -= part
        if remaining == 0:
            break

    change = received - amount
    settlement = uuid4()
    rows = []

    try:
        with transaction.atomic():
            for index, (sale, part) in enumerate(allocations):
                first = index == 0
                last = index == len(allocations) - 1
                row_change = change if last else Decimal('0')

                rows.append(Payment.objects.create(
                    pub=customer.pub,
                    sale=sale,
                    kind=Payment.Kind.PAYMENT,
                    method=method,
                    amount=part,
                    amount_received=part + row_change,
                    change_given=row_change,
                    reference=reference if first else '',
                    settlement=settlement,
                    idempotency_key=idempotency_key if first else None,
                    created_by=user,
                ))
    except IntegrityError:
        raise ValidationError(
            'This repayment could not be recorded. The transaction '
            'reference may already have been used.'
        )

    return rows


@transaction.atomic
def write_off_debt(*, sale_id, user, reason, amount=None):
    """
    Forgive all or part of what a customer owes on one credit bill.

    Only an active owner may do this. A reason is required and the
    write-off is audited.
    """

    try:
        customer_id = Sale.objects.values_list(
            'customer_id', flat=True
        ).get(pk=sale_id)
    except Sale.DoesNotExist:
        raise ValidationError('Sale not found.')

    if customer_id is None:
        raise ValidationError('This is not a credit sale.')

    # Same lock order as repayments: customer first, then the bill.
    customer = _lock_customer(customer_id)
    sale = _lock_sale(sale_id)

    require_pub_roles(
        pub_id=sale.pub_id, user=user, allowed_roles=OWNER_ONLY,
    )

    reason = (reason or '').strip()

    if not reason:
        raise ValidationError('A reason is required to write off a debt.')

    if sale.status != Sale.Status.COMPLETED or sale.credit_amount <= 0:
        raise ValidationError('This is not an unpaid credit sale.')

    balance = credit_math.sale_balance(sale)

    if balance <= 0:
        raise ValidationError('Nothing is owed on this bill.')

    amount = balance if amount is None else _parse_amount(amount)

    if amount > balance:
        raise ValidationError(
            f'Only {balance} is owed on this bill.'
        )

    entry = CreditWriteOff.objects.create(
        pub=sale.pub,
        customer=customer,
        sale=sale,
        amount=amount,
        reason=reason,
        written_off_by=user,
    )

    record_audit_event(
        pub=sale.pub,
        actor=user,
        action='credit.written_off',
        obj=sale,
        reason=reason,
        before={'balance': balance, 'customer': customer.name},
        after={'balance': balance - amount, 'written_off': amount},
    )

    notify_owners(
        pub=sale.pub, kind=Notification.Kind.SENSITIVE_ACTION,
        title=f'Dette annulée : {customer.name}',
        body=f'{amount} FCFA. Motif : {reason}',
        dedupe_key=f'write_off:{entry.pk}', obj=entry,
    )

    return entry


def customer_statement(*, customer_id, user):
    """
    What a customer owes and why: limit, total owed, overdue amount,
    available credit and the unpaid bills, oldest first.
    Any active member of the pub may read it.
    """

    try:
        customer = (
            Customer.objects.select_related('pub').get(pk=customer_id)
        )
    except Customer.DoesNotExist:
        raise ValidationError('Customer not found.')

    require_active_pub_member(pub_id=customer.pub_id, user=user)

    position = credit_math.customer_position(customer)

    return {
        'customer': customer,
        'status': customer.status,
        'credit_limit': customer.credit_limit,
        'credit_term_days': customer.credit_term_days,
        'outstanding': position['outstanding'],
        'overdue': position['overdue'],
        'available_credit': max(
            customer.credit_limit - position['outstanding'], Decimal('0')
        ),
        'bills': [
            {
                'bill_number': e['sale'].number,
                'sale_id': e['sale'].pk,
                'total': e['sale'].total_amount,
                'credit_amount': e['sale'].credit_amount,
                'balance': e['balance'],
                'due_date': e['due_date'],
                'overdue': e['overdue'],
            }
            for e in position['entries']
        ],
    }

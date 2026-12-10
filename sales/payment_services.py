from decimal import Decimal
from zoneinfo import ZoneInfo

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Sum

from accounts.models import PubMembership
from accounts.permissions import (
    require_active_pub_member,
    require_pub_roles,
)
from core.audit import record_audit_event
from core.models import Notification
from core.notifications import notify_owners

from .models import Payment, Receipt, Sale
from .roles import PAYER_ROLES
from .services import _lock_sale, _net_paid

METHOD_LABELS = {
    Payment.Method.CASH: 'Espèces',
    Payment.Method.MTN_MOMO: 'MTN MoMo',
    Payment.Method.ORANGE_MOMO: 'Orange Money',
}


def _parse_amount(value, label='Amount'):
    try:
        amount = Decimal(str(value))
    except Exception:
        raise ValidationError(f'{label} is not a valid number.')

    if not amount.is_finite() or amount <= 0:
        raise ValidationError(f'{label} must be greater than zero.')

    if amount.as_tuple().exponent < -2:
        raise ValidationError(
            f'{label} cannot have more than 2 decimal places.'
        )

    return amount


def _prepare_money(*, pub, method, amount, amount_received, reference):
    """
    Validate the money side of a payment or repayment and return
    (amount, amount_received, reference).

    Cash may be over-tendered. Mobile money must be exact, needs the
    confirmation code, and the code can only be used once per network.
    """

    amount = _parse_amount(amount)

    reference = (reference or '').strip().upper()

    if len(reference) > 100:
        raise ValidationError('The reference is too long.')

    if method == Payment.Method.CASH:
        if amount_received is None:
            received = amount
        else:
            received = _parse_amount(amount_received, 'Amount received')

        if received < amount:
            raise ValidationError(
                'The amount received cannot be less than the payment.'
            )
    else:
        if amount_received is not None and _parse_amount(
            amount_received, 'Amount received'
        ) != amount:
            raise ValidationError(
                'Mobile money payments must be for the exact amount.'
            )

        received = amount

        if not reference:
            raise ValidationError(
                'The mobile money transaction reference is required.'
            )

        if Payment.objects.filter(
            pub=pub,
            method=method,
            reference=reference,
            kind=Payment.Kind.PAYMENT,
        ).exists():
            raise ValidationError(
                'This transaction reference has already been used.'
            )

    return amount, received, reference


@transaction.atomic
def record_payment(
    *,
    sale_id,
    user,
    method,
    amount,
    amount_received=None,
    reference='',
    idempotency_key=None,
):
    """
    Record a payment on an open bill. Cashier, manager or owner only.

    - amount is what counts toward the bill and cannot exceed the
      balance still owed.
    - Cash may be over-tendered: amount_received is what the customer
      handed over, and the change given is worked out from it.
    - Mobile money must be exact and needs the confirmation code, which
      can only ever be used once.
    - A retry with the same idempotency_key returns the original
      payment instead of recording a second one.
    """

    sale = _lock_sale(sale_id)

    require_pub_roles(
        pub_id=sale.pub_id, user=user, allowed_roles=PAYER_ROLES,
    )

    if idempotency_key is not None:
        existing = Payment.objects.filter(
            idempotency_key=idempotency_key
        ).first()

        if existing is not None:
            if existing.sale_id != sale.pk or existing.created_by_id != user.pk:
                raise ValidationError(
                    'This request key has already been used.'
                )
            return existing

    if sale.status != Sale.Status.OPEN:
        raise ValidationError('Payments can only be added to an open bill.')

    if method not in Payment.Method.values:
        raise ValidationError('Unknown payment method.')

    amount = _parse_amount(amount)

    balance_due = sale.total_amount - _net_paid(sale)

    if amount > balance_due:
        raise ValidationError(
            f'The payment ({amount}) is more than the balance due '
            f'({balance_due}).'
        )

    amount, received, reference = _prepare_money(
        pub=sale.pub,
        method=method,
        amount=amount,
        amount_received=amount_received,
        reference=reference,
    )

    try:
        with transaction.atomic():
            return Payment.objects.create(
                pub=sale.pub,
                sale=sale,
                kind=Payment.Kind.PAYMENT,
                method=method,
                amount=amount,
                amount_received=received,
                change_given=received - amount,
                reference=reference,
                idempotency_key=idempotency_key,
                created_by=user,
            )
    except IntegrityError:
        raise ValidationError(
            'This payment could not be recorded. The transaction '
            'reference may already have been used.'
        )


@transaction.atomic
def refund_payment(*, payment_id, user, reason, amount=None, reference=''):
    """
    Refund all or part of a payment on an OPEN bill, by the same method.

    Only an active owner or manager may do this, and a reason is
    required. Refunding a completed sale is done by voiding it.
    """

    try:
        sale_id = Payment.objects.values_list(
            'sale_id', flat=True
        ).get(pk=payment_id)
    except Payment.DoesNotExist:
        raise ValidationError('Payment not found.')

    sale = _lock_sale(sale_id)

    require_pub_roles(
        pub_id=sale.pub_id,
        user=user,
        allowed_roles=[
            PubMembership.Role.OWNER,
            PubMembership.Role.MANAGER,
        ],
    )

    reason = (reason or '').strip()

    if not reason:
        raise ValidationError('A reason is required to refund a payment.')

    payment = Payment.objects.get(pk=payment_id)

    if payment.kind != Payment.Kind.PAYMENT:
        raise ValidationError('A refund cannot be refunded.')

    if sale.status != Sale.Status.OPEN:
        raise ValidationError(
            'Only payments on an open bill can be refunded. '
            'To refund a completed sale, void it.'
        )

    already = (
        payment.refunds.aggregate(t=Sum('amount'))['t'] or Decimal('0')
    )
    refundable = payment.amount - already

    if refundable <= 0:
        raise ValidationError('This payment has already been refunded.')

    amount = refundable if amount is None else _parse_amount(amount)

    if amount > refundable:
        raise ValidationError(
            f'Only {refundable} can still be refunded on this payment.'
        )

    paid_before = _net_paid(sale)

    refund = Payment.objects.create(
        pub=sale.pub,
        sale=sale,
        kind=Payment.Kind.REFUND,
        method=payment.method,
        amount=amount,
        amount_received=amount,
        change_given=Decimal('0'),
        reference=(reference or '').strip().upper(),
        reason=reason,
        refunded_payment=payment,
        created_by=user,
    )

    record_audit_event(
        pub=sale.pub,
        actor=user,
        action='payment.refunded',
        obj=sale,
        reason=reason,
        before={'net_paid': paid_before, 'payment_id': payment.pk},
        after={
            'net_paid': paid_before - amount,
            'method': payment.method,
            'refunded': amount,
        },
    )

    notify_owners(
        pub=sale.pub, kind=Notification.Kind.SENSITIVE_ACTION,
        title=f'Remboursement : vente #{sale.number}',
        body=f'{amount} FCFA par {user.get_username()}. Motif : {reason}',
        dedupe_key=f'refund:{refund.pk}', obj=refund,
    )

    return refund


# ---------------------------------------------------------------- receipts

def _money(value):
    value = Decimal(value)
    if value == value.to_integral_value():
        return f'{int(value):,}'.replace(',', ' ')
    return f'{value:,.2f}'.replace(',', ' ')


def build_receipt(*, sale_id, user):
    """
    Everything needed to print, PDF or send a receipt for a closed bill.
    Any active member of the pub may read it.
    """

    try:
        sale = (
            Sale.objects
            .select_related('pub', 'receipt', 'completed_by')
            .get(pk=sale_id)
        )
    except Sale.DoesNotExist:
        raise ValidationError('Sale not found.')

    require_active_pub_member(pub_id=sale.pub_id, user=user)

    try:
        receipt = sale.receipt
    except Receipt.DoesNotExist:
        raise ValidationError(
            'No receipt exists yet: the bill has not been closed.'
        )

    pub = sale.pub
    issued_local = receipt.issued_at.astimezone(ZoneInfo(pub.timezone))

    # Later customer repayments are not part of the receipt.
    payments = list(
        sale.payments.filter(settlement__isnull=True)
        .order_by('created_at', 'pk')
    )

    return {
        'pub_name': pub.name,
        'pub_address': pub.address,
        'pub_phone': pub.phone_number,
        'currency': pub.currency,
        'receipt_number': receipt.number,
        'bill_number': sale.number,
        'status': sale.status,
        'table_name': sale.table_name,
        'customer_name': sale.customer_name,
        'issued_at': issued_local,
        'served_by': (
            sale.completed_by.get_username() if sale.completed_by else ''
        ),
        'items': [
            {
                'name': i.product_name,
                'unit': i.unit_name,
                'quantity': i.quantity,
                'unit_price': i.unit_price,
                'line_total': i.line_total,
            }
            for i in sale.items.all()
        ],
        'total': sale.total_amount,
        'credit_amount': sale.credit_amount,
        'due_date': sale.due_date,
        'payments': [
            {
                'kind': p.kind,
                'method': p.method,
                'amount': p.amount,
                'received': p.amount_received,
                'change': p.change_given,
                'reference': p.reference,
            }
            for p in payments
        ],
    }


def render_receipt_text(receipt):
    """A plain-text French receipt, suitable for WhatsApp or SMS."""

    cur = receipt['currency']
    lines = [receipt['pub_name']]

    if receipt['pub_address']:
        lines.append(receipt['pub_address'])
    if receipt['pub_phone']:
        lines.append(f"Tél : {receipt['pub_phone']}")

    lines += [
        '',
        f"Reçu n° {receipt['receipt_number']}",
        receipt['issued_at'].strftime('%d/%m/%Y %H:%M'),
    ]

    if receipt['table_name']:
        lines.append(f"Table : {receipt['table_name']}")
    if receipt['customer_name']:
        lines.append(f"Client : {receipt['customer_name']}")
    if receipt['status'] == Sale.Status.VOIDED:
        lines.append('*** VENTE ANNULÉE ***')

    lines.append('')

    for item in receipt['items']:
        qty = item['quantity'].normalize()
        qty = f'{qty:f}'
        lines.append(
            f"{qty} x {item['name']} ({item['unit']}) "
            f"@ {_money(item['unit_price'])} = {_money(item['line_total'])}"
        )

    lines += ['', f"TOTAL : {_money(receipt['total'])} {cur}", '']

    change_total = Decimal('0')

    for p in receipt['payments']:
        label = METHOD_LABELS.get(p['method'], p['method'])

        if p['kind'] == Payment.Kind.REFUND:
            lines.append(f"Remboursé ({label}) : -{_money(p['amount'])} {cur}")
            continue

        text = f"{label} : {_money(p['amount'])} {cur}"
        if p['reference']:
            text += f" (réf. {p['reference']})"
        lines.append(text)
        change_total += p['change']

    if change_total > 0:
        lines.append(f"Monnaie rendue : {_money(change_total)} {cur}")

    if receipt['credit_amount'] > 0:
        lines.append(
            f"À crédit : {_money(receipt['credit_amount'])} {cur} "
            f"(à payer avant le {receipt['due_date'].strftime('%d/%m/%Y')})"
        )

    lines += ['', 'Merci de votre visite !']

    return '\n'.join(lines)

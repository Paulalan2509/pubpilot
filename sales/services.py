from decimal import Decimal, ROUND_HALF_UP
from uuid import NAMESPACE_URL, uuid5

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Max, Sum
from django.utils import timezone

from accounts.models import PubMembership
from accounts.permissions import (
    require_active_pub_member,
    require_pub_roles,
)
from catalog.models import ProductUnit
from core.audit import record_audit_event
from core.models import Notification, Pub
from core.notifications import notify_owners
from inventory.alerts import check_low_stock
from inventory.models import StockBalance, StockMovement

from . import credit_math
from .credit_math import net_paid as _net_paid
from .models import Payment, Receipt, Sale, SaleItem
from .roles import PAYER_ROLES, require_own_note

MONEY = Decimal('0.01')
QUANTITY = Decimal('0.001')


# ---------------------------------------------------------------- helpers

def _lock_sale(sale_id):
    """Lock the sale row for the rest of the transaction."""
    try:
        return (
            Sale.objects
            .select_for_update(of=('self',))
            .select_related('pub')
            .get(pk=sale_id)
        )
    except Sale.DoesNotExist:
        raise ValidationError('Sale not found.')


def _recalculate_total(sale):
    total = (
        SaleItem.objects.filter(sale=sale)
        .aggregate(t=Sum('line_total'))['t']
        or Decimal('0')
    )
    sale.total_amount = total
    sale.save(update_fields=['total_amount', 'updated_at'])
    return total


def _parse_quantity(quantity, *, allows_decimal):
    try:
        value = Decimal(str(quantity))
    except Exception:
        raise ValidationError('Enter a valid quantity.')

    if not value.is_finite() or value <= 0:
        raise ValidationError('Quantity must be greater than zero.')

    if value.as_tuple().exponent < -3:
        raise ValidationError(
            'Quantity cannot have more than 3 decimal places.'
        )

    if not allows_decimal and value != value.to_integral_value():
        raise ValidationError(
            'This unit must be sold in whole numbers.'
        )

    return value


def _sale_movement_key(item):
    return uuid5(
        NAMESPACE_URL, f'pubpilot:sale-item:{item.pk}:sale'
    )


def _reversal_movement_key(item):
    return uuid5(
        NAMESPACE_URL, f'pubpilot:sale-item:{item.pk}:sale-reversal'
    )


# --------------------------------------------------------------- services

def _refund_all_payments(sale, user, reason):
    """
    Refund whatever is still refundable on every payment of this bill,
    by the same method it was paid with. Used when a paid sale is voided.
    """

    refunded = []

    for payment in Payment.objects.filter(
        sale=sale, kind=Payment.Kind.PAYMENT,
    ).order_by('created_at', 'pk'):
        already = (
            payment.refunds.aggregate(t=Sum('amount'))['t']
            or Decimal('0')
        )
        remaining = payment.amount - already

        if remaining <= 0:
            continue

        Payment.objects.create(
            pub=sale.pub,
            sale=sale,
            kind=Payment.Kind.REFUND,
            method=payment.method,
            amount=remaining,
            amount_received=remaining,
            change_given=Decimal('0'),
            reason=f'Void of bill #{sale.number}: {reason}',
            refunded_payment=payment,
            created_by=user,
        )

        refunded.append({
            'method': payment.method,
            'amount': remaining,
        })

    return refunded


@transaction.atomic
def open_sale(
    *,
    pub_id,
    user,
    table_name='',
    customer_name='',
    idempotency_key=None,
):
    """
    Open a new bill. Any active member of the pub may do this.

    Bill numbers are sequential per pub. If idempotency_key is given
    and was already used by this user for this pub, the existing bill
    is returned instead of creating a second one.
    """

    # Locking the pub row serialises number allocation.
    pub = (
        Pub.objects
        .select_for_update()
        .filter(pk=pub_id, is_active=True)
        .first()
    )

    if pub is None:
        raise ValidationError('Active pub not found.')

    require_active_pub_member(pub_id=pub.pk, user=user)

    if idempotency_key is not None:
        existing = Sale.objects.filter(
            idempotency_key=idempotency_key
        ).first()

        if existing is not None:
            if (
                existing.pub_id != pub.pk
                or existing.opened_by_id != user.pk
            ):
                raise ValidationError(
                    'This request key has already been used.'
                )
            return existing

    from finance.register_services import require_register_open
    require_register_open(pub_id=pub.pk)

    last_number = (
        Sale.objects.filter(pub=pub)
        .order_by('-number')
        .values_list('number', flat=True)
        .first()
        or 0
    )

    return Sale.objects.create(
        pub=pub,
        number=last_number + 1,
        table_name=(table_name or '').strip(),
        customer_name=(customer_name or '').strip(),
        opened_by=user,
        idempotency_key=idempotency_key,
    )


@transaction.atomic
def add_sale_item(*, sale_id, product_unit_id, quantity, user):
    """
    Add a line to an open bill at the current catalogue price.
    Any active member of the pub may do this.
    """

    sale = _lock_sale(sale_id)

    membership = require_active_pub_member(pub_id=sale.pub_id, user=user)
    require_own_note(membership, sale, user)

    if sale.status != Sale.Status.OPEN:
        raise ValidationError('Items can only be added to an open bill.')

    if _net_paid(sale) > 0:
        raise ValidationError(
            'Items cannot be changed after a payment has been recorded. '
            'Ask a manager to refund the payment first.'
        )

    try:
        product_unit = (
            ProductUnit.objects
            .select_related('product', 'unit')
            .get(
                pk=product_unit_id,
                product__pub_id=sale.pub_id,
                product__is_active=True,
                is_active=True,
                is_sellable=True,
            )
        )
    except ProductUnit.DoesNotExist:
        raise ValidationError(
            'This product is not available for sale in this pub.'
        )

    quantity = _parse_quantity(
        quantity, allows_decimal=product_unit.unit.allows_decimal
    )

    stock_quantity = (
        quantity * product_unit.conversion_factor
    ).quantize(QUANTITY, rounding=ROUND_HALF_UP)

    if stock_quantity <= 0:
        raise ValidationError('Quantity is too small.')

    unit_price = product_unit.current_price
    line_total = (quantity * unit_price).quantize(
        MONEY, rounding=ROUND_HALF_UP
    )

    item = SaleItem.objects.create(
        sale=sale,
        product_unit=product_unit,
        product_name=product_unit.product.name,
        unit_name=product_unit.unit.name_fr,
        unit_price=unit_price,
        conversion_factor=product_unit.conversion_factor,
        quantity=quantity,
        stock_quantity=stock_quantity,
        line_total=line_total,
        added_by=user,
    )

    _recalculate_total(sale)

    return item


@transaction.atomic
def remove_sale_item(*, item_id, user, reason=''):
    """
    Remove a line from an open bill (fixing a mistake before payment).
    The removal is audited.

    - A line the waitress has not sent yet: she may remove it freely.
    - A line already sent on an order slip: only the cashier, a manager
      or the owner, and a reason is required.
    """

    try:
        sale_id = SaleItem.objects.values_list(
            'sale_id', flat=True
        ).get(pk=item_id)
    except SaleItem.DoesNotExist:
        raise ValidationError('Sale item not found.')

    sale = _lock_sale(sale_id)

    membership = require_active_pub_member(pub_id=sale.pub_id, user=user)
    require_own_note(membership, sale, user)

    if sale.status != Sale.Status.OPEN:
        raise ValidationError(
            'Items can only be removed from an open bill.'
        )

    if _net_paid(sale) > 0:
        raise ValidationError(
            'Items cannot be changed after a payment has been recorded. '
            'Ask a manager to refund the payment first.'
        )

    try:
        item = SaleItem.objects.get(pk=item_id, sale=sale)
    except SaleItem.DoesNotExist:
        raise ValidationError('Sale item not found.')

    reason = (reason or '').strip()
    if item.order_slip_id is not None:
        if membership.role not in PAYER_ROLES:
            raise ValidationError(
                'Cet article est déjà parti en caisse. Seul(e) le/la '
                'caissier(ère) ou un gérant peut le retirer.'
            )
        if not reason:
            raise ValidationError(
                'Un motif est obligatoire pour retirer un article déjà '
                'envoyé en caisse.'
            )

    removed = {
        'slip': item.order_slip.number if item.order_slip_id else None,
        'product': item.product_name,
        'unit': item.unit_name,
        'quantity': item.quantity,
        'unit_price': item.unit_price,
        'line_total': item.line_total,
        'added_by': item.added_by_id,
    }

    item.delete()
    new_total = _recalculate_total(sale)

    record_audit_event(
        pub=sale.pub,
        actor=user,
        action='sale_item.removed',
        obj=sale, reason=reason,
        before={'removed_item': removed},
        after={'total_amount': new_total},
    )

    return sale


@transaction.atomic
def complete_sale(*, sale_id, user):
    """
    Close an open bill. Cashier, manager or owner only: a waitress never
    closes a note.

    Stock is reduced in the same transaction. If any product lacks
    enough stock, nothing changes. Payments are recorded separately.
    """

    sale = _lock_sale(sale_id)

    require_pub_roles(
        pub_id=sale.pub_id, user=user, allowed_roles=PAYER_ROLES,
    )

    return _close_sale(sale, user)


def _close_sale(sale, user, customer=None):
    """
    Close a locked, open bill: check payment (or credit), reduce stock,
    and issue the receipt number. Called inside a transaction by
    complete_sale and complete_sale_on_credit.
    """

    if sale.status != Sale.Status.OPEN:
        raise ValidationError('Only an open bill can be completed.')

    items = list(
        sale.items
        .select_related('product_unit__product')
        .order_by('product_unit__product_id', 'created_at', 'pk')
    )

    if not items:
        raise ValidationError('Cannot complete a bill with no items.')

    total = _recalculate_total(sale)
    paid = _net_paid(sale)

    credit_amount = Decimal('0')
    due_date = None

    if customer is None:
        if paid != total:
            raise ValidationError(
                f'The bill must be paid in full before it is closed '
                f'({paid} paid of {total}).'
            )
    else:
        credit_amount = total - paid

        if credit_amount > 0:
            credit_math.assert_credit_allowed(customer, credit_amount)
            due_date = credit_math.due_date_for(customer)

    tracked = [
        item for item in items
        if item.product_unit.product.track_inventory
    ]

    # Total needed per product (several lines may use one product).
    needed = {}
    names = {}
    for item in tracked:
        pid = item.product_unit.product_id
        needed[pid] = needed.get(pid, Decimal('0')) + item.stock_quantity
        names[pid] = item.product_name

    balances = {
        b.product_id: b
        for b in (
            StockBalance.objects
            .select_for_update()
            .filter(pub=sale.pub, product_id__in=list(needed))
            .order_by('product_id')
        )
    }

    for pid, required in needed.items():
        balance = balances.get(pid)
        available = balance.quantity if balance else Decimal('0')

        if required > available:
            raise ValidationError(
                f'{names[pid]}: not enough stock '
                f'({available} available, {required} needed).'
            )

    for item in tracked:
        balance = balances[item.product_unit.product_id]

        StockMovement.objects.create(
            pub=sale.pub,
            product=item.product_unit.product,
            movement_type=StockMovement.MovementType.SALE,
            quantity_delta=-item.stock_quantity,
            unit_cost=balance.average_unit_cost,
            reference=f'Vente #{sale.number}',
            notes=f'{item.quantity} x {item.product_name} ({item.unit_name})',
            idempotency_key=_sale_movement_key(item),
            created_by=user,
        )

        balance.quantity -= item.stock_quantity

        # Save what these goods cost, for the margin figures.
        if balance.average_unit_cost > 0:
            item.cost_total = (
                item.stock_quantity * balance.average_unit_cost
            ).quantize(Decimal('0.01'))
            item.save(update_fields=['cost_total'])

    for balance in balances.values():
        balance.save(update_fields=['quantity', 'updated_at'])

    check_low_stock(sale.pub, list(balances))

    sale.status = Sale.Status.COMPLETED
    sale.completed_by = user
    sale.completed_at = timezone.now()
    update_fields = [
        'status', 'completed_by', 'completed_at', 'updated_at',
    ]

    if customer is not None:
        sale.customer = customer
        sale.customer_name = customer.name
        sale.credit_amount = credit_amount
        sale.due_date = due_date
        update_fields += [
            'customer', 'customer_name', 'credit_amount', 'due_date',
        ]

    sale.save(update_fields=update_fields)

    # Locking the pub row serialises receipt-number allocation.
    pub = Pub.objects.select_for_update().get(pk=sale.pub_id)
    last_receipt = (
        Receipt.objects.filter(pub=pub).aggregate(n=Max('number'))['n']
        or 0
    )
    Receipt.objects.create(
        pub=pub,
        sale=sale,
        number=last_receipt + 1,
        issued_by=user,
    )

    if credit_amount > 0:
        notify_owners(
            pub=pub, kind=Notification.Kind.SENSITIVE_ACTION,
            title=f'Vente à crédit : {customer.name}',
            body=f'{credit_amount} FCFA, échéance {due_date}.',
            dedupe_key=f'credit_issued:{sale.pk}', obj=sale,
        )
        record_audit_event(
            pub=pub,
            actor=user,
            action='sale.credit_issued',
            obj=sale,
            after={
                'customer': customer.name,
                'customer_id': customer.pk,
                'credit_amount': credit_amount,
                'due_date': due_date,
            },
        )

    return sale


@transaction.atomic
def void_sale(*, sale_id, user, reason):
    """
    Void a completed sale and return its stock.

    Only an active owner or manager may do this, and a reason is
    required. The void is audited.
    """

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
        raise ValidationError('A reason is required to void a sale.')

    if sale.status != Sale.Status.COMPLETED:
        raise ValidationError('Only a completed sale can be voided.')

    items = list(
        sale.items
        .select_related('product_unit__product')
        .order_by('product_unit__product_id', 'created_at', 'pk')
    )

    # Reverse exactly the movements the completion created.
    originals = {
        m.idempotency_key: m
        for m in StockMovement.objects.filter(
            idempotency_key__in=[_sale_movement_key(i) for i in items]
        )
    }

    returned = {}
    for item in items:
        original = originals.get(_sale_movement_key(item))
        if original is not None:
            pid = original.product_id
            returned[pid] = returned.get(pid, Decimal('0')) + (
                -original.quantity_delta
            )

    balances = {
        b.product_id: b
        for b in (
            StockBalance.objects
            .select_for_update()
            .filter(pub=sale.pub, product_id__in=list(returned))
            .order_by('product_id')
        )
    }

    restored = []

    for item in items:
        original = originals.get(_sale_movement_key(item))

        if original is None:
            continue

        quantity_back = -original.quantity_delta

        balance = balances.get(original.product_id)
        if balance is None:
            balance = StockBalance.objects.create(
                pub=sale.pub,
                product=original.product,
                quantity=Decimal('0'),
                average_unit_cost=original.unit_cost or Decimal('0'),
            )
            balances[original.product_id] = balance

        StockMovement.objects.create(
            pub=sale.pub,
            product=original.product,
            movement_type=StockMovement.MovementType.SALE_REVERSAL,
            quantity_delta=quantity_back,
            unit_cost=original.unit_cost,
            reference=f'Annulation vente #{sale.number}',
            notes=reason,
            idempotency_key=_reversal_movement_key(item),
            created_by=user,
        )

        balance.quantity += quantity_back
        restored.append({
            'product': item.product_name,
            'stock_quantity': quantity_back,
        })

    for balance in balances.values():
        balance.save(update_fields=['quantity', 'updated_at'])

    refunded = _refund_all_payments(sale, user, reason)

    sale.status = Sale.Status.VOIDED
    sale.voided_by = user
    sale.voided_at = timezone.now()
    sale.void_reason = reason
    sale.save(update_fields=[
        'status', 'voided_by', 'voided_at', 'void_reason', 'updated_at',
    ])

    record_audit_event(
        pub=sale.pub,
        actor=user,
        action='sale.voided',
        obj=sale,
        reason=reason,
        before={
            'status': Sale.Status.COMPLETED,
            'total_amount': sale.total_amount,
            'completed_by': sale.completed_by_id,
            'credit_amount': sale.credit_amount,
        },
        after={
            'status': Sale.Status.VOIDED,
            'stock_returned': restored,
            'refunded': refunded,
        },
    )

    notify_owners(
        pub=sale.pub, kind=Notification.Kind.SENSITIVE_ACTION,
        title=f'Vente #{sale.number} annulée',
        body=f'Par {user.get_username()}. Motif : {reason}',
        dedupe_key=f'sale_voided:{sale.pk}', obj=sale,
    )

    return sale


@transaction.atomic
def cancel_open_sale(*, sale_id, user, reason=''):
    """
    Drop an open note that was opened by mistake or abandoned.

    - Any active member may delete an EMPTY note.
    - A note with items needs a manager or the owner, plus a reason,
      and the owners are told. (Stock was never touched: it only moves
      when a sale is completed.)
    - A note that has payments can only be deleted by the owner, with a
      reason: the payments are refunded the same way they were paid.
    The note keeps its number and is audited, so numbering has no gaps.
    """

    sale = _lock_sale(sale_id)
    membership = require_active_pub_member(pub_id=sale.pub_id, user=user)
    require_own_note(membership, sale, user)

    if sale.status != Sale.Status.OPEN:
        raise ValidationError('Only an open note can be cancelled.')

    reason = (reason or '').strip()
    has_payments = sale.payments.exists()
    if has_payments and membership.role != PubMembership.Role.OWNER:
        raise ValidationError(
            'A note with a payment cannot be cancelled. '
            'Complete it, or ask the owner.'
        )
    if has_payments and not reason:
        raise ValidationError(
            'A reason is required to delete a note that was paid.')

    refunded = []
    if has_payments:
        # Owner only: give the money back by the same method, then drop
        # the note. Each refund is its own record, so the books balance.
        refunded = _refund_all_payments(sale, user, reason)

    item_count = sale.items.count()

    if item_count:
        if membership.role == PubMembership.Role.EMPLOYEE:
            raise ValidationError(
                'Only a manager or the owner can cancel a note that has '
                'items. Remove the items first, or ask a manager.'
            )
        if not reason:
            raise ValidationError(
                'A reason is required to cancel a note with items.'
            )

    total_before = sale.total_amount
    sale.status = Sale.Status.CANCELLED
    sale.voided_by = user
    sale.voided_at = timezone.now()
    sale.void_reason = reason or 'Note vide supprimée'
    sale.save(update_fields=[
        'status', 'voided_by', 'voided_at', 'void_reason', 'updated_at',
    ])

    record_audit_event(
        pub=sale.pub, actor=user, action='sale.cancelled', obj=sale,
        reason=sale.void_reason,
        before={'status': Sale.Status.OPEN, 'items': item_count,
                'total_amount': total_before},
        after={'status': Sale.Status.CANCELLED,
               'refunded': [
                   {'method': r['method'], 'amount': str(r['amount'])}
                   for r in refunded]},
    )

    if item_count or has_payments:
        notify_owners(
            pub=sale.pub, kind=Notification.Kind.SENSITIVE_ACTION,
            title=f'Note #{sale.number} supprimée',
            body=f'Par {user.get_username()}. Motif : {reason}',
            dedupe_key=f'sale_cancelled:{sale.pk}', obj=sale,
        )

    return sale

"""
The order flow between the waitress and the cashier.

1. The waitress builds a note and presses "Envoyer à la caisse".
   That creates a numbered order slip (bon de commande) holding only
   the items added since the last send.
2. The cashier prints the slip and hands it to the waitress, who
   carries it to the bar.
3. When the customer asks to pay, the cashier prints the provisional
   invoice (not numbered, "non acquittée") for the waitress to hand
   over. Each print is counted.
4. The customer pays; the cashier records the payment(s) and closes
   the note. The receipt is the final invoice.
"""

from zoneinfo import ZoneInfo

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from accounts.permissions import (
    require_active_pub_member,
    require_pub_roles,
)
from core.audit import record_audit_event
from core.models import Pub

from .credit_math import net_paid
from .models import OrderSlip, Sale, SaleItem
from .roles import PAYER_ROLES, require_own_note
from .services import _lock_sale


@transaction.atomic
def send_order(*, sale_id, user):
    """
    Send the new items of an open note to the cashier on a new slip.

    Errors if there is nothing new to send. The waitress may keep
    adding to the same note afterwards: the next send only carries what
    was added since.
    """
    sale = _lock_sale(sale_id)
    membership = require_active_pub_member(pub_id=sale.pub_id, user=user)
    require_own_note(membership, sale, user)

    if sale.status != Sale.Status.OPEN:
        raise ValidationError('Seule une note ouverte peut être envoyée.')

    new_items = list(
        SaleItem.objects.select_for_update()
        .filter(sale=sale, order_slip__isnull=True)
    )
    if not new_items:
        raise ValidationError('Aucun nouvel article à envoyer en caisse.')

    # Locking the pub row serialises slip numbering.
    pub = Pub.objects.select_for_update().get(pk=sale.pub_id)
    last = (
        OrderSlip.objects.filter(pub=pub)
        .order_by('-number').values_list('number', flat=True).first() or 0
    )
    slip = OrderSlip.objects.create(
        pub=pub, sale=sale, number=last + 1, created_by=user,
    )
    SaleItem.objects.filter(
        pk__in=[i.pk for i in new_items]
    ).update(order_slip=slip)

    record_audit_event(
        pub=pub, actor=user, action='order.sent', obj=slip,
        after={'sale': sale.number, 'slip': slip.number,
               'items': len(new_items)},
    )
    return slip


def pending_slips(*, pub_id, user):
    """Slips not printed yet, oldest first: the cashier's queue."""
    require_pub_roles(pub_id=pub_id, user=user, allowed_roles=PAYER_ROLES)
    return list(
        OrderSlip.objects.filter(pub_id=pub_id, print_count=0)
        .select_related('sale', 'created_by')
        .prefetch_related('items')
        .order_by('created_at')
    )


def _local(pub, moment):
    return moment.astimezone(ZoneInfo(pub.timezone))


def _line(item):
    return {
        'name': item.product_name,
        'unit': item.unit_name,
        'quantity': item.quantity,
        'unit_price': item.unit_price,
        'line_total': item.line_total,
    }


@transaction.atomic
def print_slip(*, slip_id, user):
    """
    Everything needed to print a slip, and count the print. Cashier,
    manager or owner. A reprint is allowed and shows as such.
    """
    try:
        slip = (
            OrderSlip.objects.select_for_update(of=('self',))
            .select_related('pub', 'sale', 'created_by')
            .get(pk=slip_id)
        )
    except OrderSlip.DoesNotExist:
        raise ValidationError('Bon introuvable.')

    require_pub_roles(
        pub_id=slip.pub_id, user=user, allowed_roles=PAYER_ROLES,
    )

    reprint = slip.print_count > 0
    slip.print_count += 1
    slip.last_printed_at = timezone.now()
    slip.save(update_fields=['print_count', 'last_printed_at'])

    record_audit_event(
        pub=slip.pub, actor=user, action='order.slip_printed', obj=slip,
        after={'print_count': slip.print_count},
    )

    sale = slip.sale
    return {
        'pub_name': slip.pub.name,
        'slip_number': slip.number,
        'sale_number': sale.number,
        'table_name': sale.table_name,
        'waitress': (
            slip.created_by.get_username() if slip.created_by else ''
        ),
        'created_at': _local(slip.pub, slip.created_at),
        'items': [_line(i) for i in slip.items.order_by('created_at', 'pk')],
        'reprint': reprint,
        'print_count': slip.print_count,
    }


@transaction.atomic
def provisional_invoice(*, sale_id, user):
    """
    The provisional invoice for an open note, and count the print.
    Cashier, manager or owner. Not numbered: it shows the note number
    and the total, marked "non acquittée".
    """
    sale = _lock_sale(sale_id)
    require_pub_roles(
        pub_id=sale.pub_id, user=user, allowed_roles=PAYER_ROLES,
    )

    if sale.status != Sale.Status.OPEN:
        raise ValidationError(
            'La facture provisoire ne concerne qu\'une note ouverte.'
        )
    items = list(sale.items.order_by('created_at', 'pk'))
    if not items:
        raise ValidationError('La note est vide.')

    pub = sale.pub
    reprint = sale.provisional_print_count > 0
    sale.provisional_print_count += 1
    sale.provisional_printed_at = timezone.now()
    sale.save(update_fields=[
        'provisional_print_count', 'provisional_printed_at', 'updated_at',
    ])

    record_audit_event(
        pub=pub, actor=user, action='invoice.provisional_printed', obj=sale,
        after={'print_count': sale.provisional_print_count,
               'total_amount': sale.total_amount},
    )

    paid = net_paid(sale)
    return {
        'pub_name': pub.name,
        'pub_address': pub.address,
        'pub_phone': pub.phone_number,
        'currency': pub.currency,
        'sale_number': sale.number,
        'table_name': sale.table_name,
        'waitress': sale.opened_by.get_username() if sale.opened_by else '',
        'printed_at': _local(pub, sale.provisional_printed_at),
        'items': [_line(i) for i in items],
        'total': sale.total_amount,
        'paid': paid,
        'balance': sale.total_amount - paid,
        'reprint': reprint,
        'print_count': sale.provisional_print_count,
    }


# ------------------------------------------------------------- statuses

NOTE_STATUS_LABELS = {
    'empty': 'Vide',
    'draft': 'À envoyer',
    'to_send': 'À envoyer (nouveaux articles)',
    'sent': 'Envoyée en caisse',
    'awaiting': 'En attente de paiement',
    'paid': 'Payée',
    'voided': 'Annulée',
}


def note_status(*, status, unsent, sent, provisional_prints):
    """
    The one-word state of a note, as the waitress sees it.

    unsent / sent are the counts of lines not yet / already on a slip.
    """
    if status == Sale.Status.COMPLETED:
        return 'paid'
    if status in (Sale.Status.VOIDED, Sale.Status.CANCELLED):
        return 'voided'
    if not unsent and not sent:
        return 'empty'
    if unsent:
        return 'to_send' if sent else 'draft'
    return 'awaiting' if provisional_prints else 'sent'


# --------------------------------------------------- plain text (WhatsApp)

def _qty(value):
    return f'{value.normalize():f}'


def _money(value):
    return f'{int(value):,}'.replace(',', ' ')


def render_slip_text(slip):
    lines = [
        f"{slip['pub_name']} - BON DE COMMANDE n° {slip['slip_number']}",
        f"Note n° {slip['sale_number']}"
        + (f" - {slip['table_name']}" if slip['table_name'] else ''),
        slip['created_at'].strftime('%d/%m/%Y %H:%M'),
        '',
    ]
    for i in slip['items']:
        lines.append(f"{_qty(i['quantity'])} x {i['name']} ({i['unit']})")
    if slip['waitress']:
        lines += ['', f"Serveur(se) : {slip['waitress']}"]
    return '\n'.join(lines)


def render_provisional_text(inv):
    cur = inv['currency']
    lines = [
        inv['pub_name'],
        'FACTURE PROVISOIRE - NON ACQUITTÉE',
        f"Note n° {inv['sale_number']}"
        + (f" - {inv['table_name']}" if inv['table_name'] else ''),
        inv['printed_at'].strftime('%d/%m/%Y %H:%M'),
        '',
    ]
    for i in inv['items']:
        lines.append(
            f"{_qty(i['quantity'])} x {i['name']} ({i['unit']}) "
            f"= {_money(i['line_total'])}"
        )
    lines += ['', f"TOTAL : {_money(inv['total'])} {cur}"]
    if inv['paid']:
        lines += [f"Déjà payé : {_money(inv['paid'])} {cur}",
                  f"Reste : {_money(inv['balance'])} {cur}"]
    return '\n'.join(lines)

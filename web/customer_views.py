"""Screens for customers and credit. Rules live in the services."""

from datetime import timedelta
from decimal import Decimal
from urllib.parse import quote
from uuid import UUID, uuid4

from django.core.exceptions import ValidationError
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from accounts.models import PubMembership
from customers import services as customers
from customers.models import Customer
from sales import credit_math
from sales.credit_services import (
    complete_sale_on_credit,
    customer_statement,
    record_repayment,
    write_off_debt,
)
from sales.models import Sale

from .access import is_manager_or_owner, pub_required
from .templatetags.ui import fcfa

OWNER = PubMembership.Role.OWNER

FILTERS = [
    ('tous', 'Tous'),
    ('doivent', 'Doivent de l’argent'),
    ('retard', 'En retard'),
    ('approuver', 'À approuver'),
    ('bloques', 'Bloqués'),
]


def _errors(exc):
    return list(getattr(exc, 'messages', None) or [str(exc)])


def _positions(pub):
    """Debt position for each customer who has unpaid credit bills."""
    ids = (
        Sale.objects.filter(
            pub=pub, status=Sale.Status.COMPLETED, credit_amount__gt=0,
            customer__isnull=False)
        .values_list('customer_id', flat=True).distinct()
    )
    return {
        c.pk: credit_math.customer_position(c)
        for c in Customer.objects.filter(pk__in=list(ids))
        .select_related('pub')
    }


def _digits(phone):
    return ''.join(ch for ch in (phone or '') if ch.isdigit())


def _wa(phone, text):
    return f'https://wa.me/{_digits(phone)}?text={quote(text)}'


def _flash(request, errors=None, notice=None):
    if errors:
        request.session['flash_errors'] = errors
    if notice:
        request.session['flash_ok'] = [notice]


def _get_customer(request, customer_id):
    return get_object_or_404(
        Customer.objects.select_related('pub'),
        pk=customer_id, pub=request.pub,
    )


def _back(customer):
    return redirect('web:customer_detail', customer_id=customer.pk)


def _term_default(pub):
    try:
        return pub.settings.default_credit_days
    except Exception:
        return 7


# --------------------------------------------------------------------- list

@pub_required
def customer_list(request):
    pub = request.pub
    flt = request.GET.get('filtre', 'tous')
    if flt not in dict(FILTERS):
        flt = 'tous'
    today = credit_math.pub_today(pub)
    positions = _positions(pub)
    rows = []
    for c in Customer.objects.filter(pub=pub).order_by('name'):
        p = positions.get(c.pk)
        owed = p['outstanding'] if p else Decimal('0')
        overdue = p['overdue'] if p else Decimal('0')
        days_late = 0
        if p and overdue:
            oldest = min(e['due_date'] for e in p['entries'] if e['overdue'])
            days_late = (today - oldest).days
        reminder = ''
        if overdue:
            reminder = _wa(c.phone, (
                f'Bonjour {c.name}, un rappel de {pub.name} : vous avez un '
                f'solde de {fcfa(owed, pub.currency)}, dont '
                f'{fcfa(overdue, pub.currency)} en retard. '
                f'Merci de passer régler. Merci !'))
        rows.append({
            'c': c, 'owed': owed, 'overdue': overdue,
            'days_late': days_late, 'reminder': reminder,
        })
    shown = {
        'tous': lambda r: True,
        'doivent': lambda r: r['owed'] > 0,
        'retard': lambda r: r['overdue'] > 0,
        'approuver': lambda r: r['c'].status == Customer.Status.PENDING,
        'bloques': lambda r: r['c'].status == Customer.Status.BLOCKED,
    }[flt]
    visible = [r for r in rows if shown(r)]
    if flt == 'retard':
        visible.sort(key=lambda r: -r['days_late'])
    counts = {key: sum(1 for r in rows if {
        'tous': lambda r: True,
        'doivent': lambda r: r['owed'] > 0,
        'retard': lambda r: r['overdue'] > 0,
        'approuver': lambda r: r['c'].status == Customer.Status.PENDING,
        'bloques': lambda r: r['c'].status == Customer.Status.BLOCKED,
    }[key](r)) for key, _ in FILTERS}
    owner = request.membership.role == OWNER
    return render(request, 'web/customers/list.html', {
        'rows': visible, 'filters': FILTERS, 'flt': flt, 'counts': counts,
        'is_owner': owner,
        'total_owed': sum((r['owed'] for r in rows), Decimal('0')),
        'total_overdue': sum((r['overdue'] for r in rows), Decimal('0')),
        'errors': request.session.pop('flash_errors', []),
        'notices': request.session.pop('flash_ok', []),
    })


@pub_required
def customer_new(request):
    if request.method == 'POST':
        p = request.POST
        try:
            c = customers.register_customer(
                pub_id=request.pub.pk, user=request.user,
                name=p.get('name', ''), phone=p.get('phone', ''),
                notes=p.get('notes', ''),
            )
        except ValidationError as exc:
            return render(request, 'web/customers/new.html', {
                'errors': _errors(exc), 'form': dict(p.items()),
            }, status=400)
        _flash(request, notice=(
            f'{c.name} est enregistré. Le propriétaire doit approuver son '
            f'crédit.'))
        return _back(c)
    return render(request, 'web/customers/new.html', {'form': {}})


# ------------------------------------------------------------------- detail

def _statement_text(pub, st):
    lines = [
        f'Bonjour {st["customer"].name}, voici votre situation chez '
        f'{pub.name} : solde {fcfa(st["outstanding"], pub.currency)}'
        + (f', dont {fcfa(st["overdue"], pub.currency)} en retard.'
           if st['overdue'] else '.')
    ]
    for b in st['bills']:
        lines.append(
            f'Note n°{b["bill_number"]} : {fcfa(b["balance"], pub.currency)}'
            f' (échéance {b["due_date"]:%d/%m/%Y})')
    lines.append('Merci !')
    return '\n'.join(lines)


@pub_required
def customer_detail(request, customer_id):
    customer = _get_customer(request, customer_id)
    st = customer_statement(customer_id=customer.pk, user=request.user)
    owner = request.membership.role == OWNER
    manager = is_manager_or_owner(request.membership)
    return render(request, 'web/customers/detail.html', {
        'c': customer, 'st': st, 'is_owner': owner, 'is_manager': manager,
        'currency': request.pub.currency,
        'share_url': _wa(customer.phone, _statement_text(request.pub, st))
        if st['outstanding'] else '',
        'repay_key': uuid4(),
        'term_default': _term_default(request.pub),
        'errors': request.session.pop('flash_errors', []),
        'notices': request.session.pop('flash_ok', []),
    })


def _act(request, customer, action, notice):
    try:
        action()
    except ValidationError as exc:
        _flash(request, errors=_errors(exc))
    else:
        _flash(request, notice=notice)
    return _back(customer)


@pub_required
@require_POST
def customer_approve(request, customer_id):
    c, p = _get_customer(request, customer_id), request.POST
    return _act(request, c, lambda: customers.approve_customer(
        customer_id=c.pk, user=request.user,
        credit_limit=p.get('credit_limit', ''),
        credit_term_days=p.get('credit_term_days', ''),
    ), 'Crédit approuvé.')


@pub_required
@require_POST
def customer_terms(request, customer_id):
    c, p = _get_customer(request, customer_id), request.POST
    return _act(request, c, lambda: customers.set_credit_terms(
        customer_id=c.pk, user=request.user, reason=p.get('reason', ''),
        credit_limit=p.get('credit_limit') or None,
        credit_term_days=p.get('credit_term_days') or None,
    ), 'Conditions de crédit modifiées.')


@pub_required
@require_POST
def customer_block(request, customer_id):
    c, p = _get_customer(request, customer_id), request.POST
    return _act(request, c, lambda: customers.block_customer(
        customer_id=c.pk, user=request.user, reason=p.get('reason', ''),
    ), 'Client bloqué.')


@pub_required
@require_POST
def customer_unblock(request, customer_id):
    c, p = _get_customer(request, customer_id), request.POST
    return _act(request, c, lambda: customers.unblock_customer(
        customer_id=c.pk, user=request.user, reason=p.get('reason', ''),
    ), 'Client débloqué.')


@pub_required
@require_POST
def customer_repay(request, customer_id):
    c, p = _get_customer(request, customer_id), request.POST
    if not is_manager_or_owner(request.membership):
        _flash(request, errors=[
            'Seuls un gérant ou le propriétaire enregistrent un '
            'remboursement.'])
        return _back(c)
    try:
        key = UUID(p.get('key', ''))
    except ValueError:
        key = None
    return _act(request, c, lambda: record_repayment(
        customer_id=c.pk, user=request.user, method=p.get('method', ''),
        amount=p.get('amount', '').strip(),
        amount_received=(p.get('amount_received') or '').strip() or None,
        reference=p.get('reference', '').strip(), idempotency_key=key,
    ), 'Remboursement enregistré.')


@pub_required
@require_POST
def customer_writeoff(request, customer_id):
    c, p = _get_customer(request, customer_id), request.POST
    sale = get_object_or_404(Sale, pk=p.get('sale_id'), customer=c)
    return _act(request, c, lambda: write_off_debt(
        sale_id=sale.pk, user=request.user, reason=p.get('reason', ''),
        amount=(p.get('amount') or '').strip() or None,
    ), 'Dette passée en perte.')


# --------------------------------------------- credit from the sales screen

def _credit_rows(pub, balance):
    positions = _positions(pub)
    rows = []
    for c in Customer.objects.filter(pub=pub).order_by('name'):
        p = positions.get(c.pk)
        owed = p['outstanding'] if p else Decimal('0')
        overdue = p['overdue'] if p else Decimal('0')
        reason = ''
        if c.status == Customer.Status.PENDING:
            reason = 'En attente d’approbation du propriétaire.'
        elif c.status == Customer.Status.BLOCKED:
            reason = 'Client bloqué.'
        elif overdue > 0:
            reason = 'A une dette en retard : plus de crédit tant qu’elle ' \
                     'n’est pas payée.'
        elif owed + balance > c.credit_limit:
            reason = 'Cette note dépasse sa limite de crédit.'
        rows.append({
            'c': c, 'owed': owed,
            'available': max(c.credit_limit - owed, Decimal('0')),
            'reason': reason, 'ok': not reason,
        })
    rows.sort(key=lambda r: (not r['ok'], r['c'].name.lower()))
    return rows


@pub_required
def sale_credit_page(request, sale_id):
    sale = get_object_or_404(Sale, pk=sale_id, pub=request.pub)
    if sale.status != Sale.Status.OPEN:
        return redirect('web:sale_list')
    paid = credit_math.net_paid(sale)
    balance = sale.total_amount - paid
    return render(request, 'web/sales/credit.html', {
        'sale': sale, 'balance': balance, 'paid': paid,
        'currency': request.pub.currency,
        'rows': _credit_rows(request.pub, balance),
        'is_manager': is_manager_or_owner(request.membership),
        'errors': request.session.pop('flash_errors', []),
    })


@pub_required
@require_POST
def sale_credit(request, sale_id):
    sale = get_object_or_404(Sale, pk=sale_id, pub=request.pub)
    customer = get_object_or_404(
        Customer, pk=request.POST.get('customer_id'), pub=request.pub)
    try:
        complete_sale_on_credit(
            sale_id=sale.pk, customer_id=customer.pk, user=request.user)
    except ValidationError as exc:
        _flash(request, errors=_errors(exc))
        return redirect('web:sale_credit_page', sale_id=sale.pk)
    return redirect('web:sale_receipt', sale_id=sale.pk)

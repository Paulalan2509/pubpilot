"""Suppliers, deliveries and the stock page."""

from decimal import Decimal

from django.core.exceptions import ValidationError
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from accounts.models import PubMembership
from catalog.models import ProductUnit
from inventory import purchasing as pur
from inventory.models import Delivery, Supplier

from .access import pub_required

R = PubMembership.Role
MANAGERS = (R.OWNER, R.MANAGER)
DRAFTERS = (R.OWNER, R.MANAGER, R.CASHIER)

FR = {
    'You do not have permission to perform this action.':
        "Vous n'avez pas le droit de faire cela.",
}


def _fr(message):
    return FR.get(message, message)


def _errors(exc):
    return [_fr(m) for m in
            (getattr(exc, 'messages', None) or [str(exc)])]


def _flash(request, errors=None, notice=None):
    if errors:
        request.session['flash_errors'] = errors
    if notice:
        request.session['flash_ok'] = [notice]


def _managers_only(request):
    if request.membership.role not in MANAGERS:
        raise Http404


def _drafters_only(request):
    if request.membership.role not in DRAFTERS:
        raise Http404


def _is_manager(request):
    return request.membership.role in MANAGERS


def _messages(request):
    return {'errors': request.session.pop('flash_errors', []),
            'notices': request.session.pop('flash_ok', [])}


def _go(target):
    """'web:name' or ('web:name', {kwargs}) -> a redirect."""
    if isinstance(target, tuple):
        return redirect(target[0], **target[1])
    return redirect(target)


def _run(request, action, ok, back, fail_back=None):
    try:
        result = action()
    except (ValidationError, ValueError) as exc:
        _flash(request, errors=_errors(exc))
        return _go(fail_back or back), None
    _flash(request, notice=ok)
    return _go(back), result


# -------------------------------------------------------------- stock

@pub_required
def stock_page(request):
    _managers_only(request)
    data = pur.stock_overview(pub_id=request.pub.pk, user=request.user)
    show = request.GET.get('vue') or 'tout'
    rows = data['rows']
    if show == 'alertes':
        rows = [r for r in rows if r['status'] != 'OK']
    return render(request, 'web/stock/page.html', {
        'data': data, 'rows': rows, 'show': show})


# ---------------------------------------------------------- suppliers

@pub_required
def supplier_list(request):
    _managers_only(request)
    show = request.GET.get('statut') or 'actifs'
    suppliers = Supplier.objects.filter(pub=request.pub)
    if show == 'actifs':
        suppliers = suppliers.filter(is_active=True)
    return render(request, 'web/stock/suppliers.html', {
        'suppliers': suppliers.order_by('name'), 'show': show,
        **_messages(request)})


@pub_required
@require_POST
def supplier_add(request):
    _managers_only(request)
    p = request.POST
    response, supplier = _run(
        request, lambda: pur.create_supplier(
            pub_id=request.pub.pk, user=request.user, name=p.get('name'),
            contact_person=p.get('contact_person'),
            phone_number=p.get('phone_number'), notes=p.get('notes')),
        'Fournisseur ajouté.', 'web:supplier_list')
    return response


def _supplier(request, supplier_id):
    return get_object_or_404(Supplier, pk=supplier_id, pub=request.pub)


@pub_required
def supplier_detail(request, supplier_id):
    _managers_only(request)
    supplier = _supplier(request, supplier_id)
    deliveries = list(
        Delivery.objects.filter(supplier=supplier)
        .prefetch_related('items').order_by('-delivery_date',
                                            '-created_at')[:30])
    for d in deliveries:
        d.total = pur.delivery_total(d)
    return render(request, 'web/stock/supplier_detail.html', {
        'supplier': supplier, 'deliveries': deliveries,
        **_messages(request)})


@pub_required
@require_POST
def supplier_update(request, supplier_id):
    _managers_only(request)
    supplier = _supplier(request, supplier_id)
    p = request.POST
    response, _ = _run(
        request, lambda: pur.update_supplier(
            pub_id=request.pub.pk, user=request.user,
            supplier_id=supplier.pk, name=p.get('name'),
            contact_person=p.get('contact_person'),
            phone_number=p.get('phone_number'), notes=p.get('notes')),
        'Fournisseur enregistré.',
        ('web:supplier_detail', {'supplier_id': supplier.pk}))
    return response


@pub_required
@require_POST
def supplier_active(request, supplier_id):
    _managers_only(request)
    supplier = _supplier(request, supplier_id)
    active = request.POST.get('active') == '1'
    response, _ = _run(
        request, lambda: pur.set_supplier_active(
            pub_id=request.pub.pk, user=request.user,
            supplier_id=supplier.pk, active=active),
        'Fournisseur réactivé.' if active else 'Fournisseur désactivé.',
        ('web:supplier_detail', {'supplier_id': supplier.pk}))
    return response


# --------------------------------------------------------- deliveries

def _visible_deliveries(request):
    qs = Delivery.objects.filter(pub=request.pub).select_related(
        'supplier', 'created_by')
    if not _is_manager(request):
        qs = qs.filter(created_by=request.user)
    return qs


@pub_required
def delivery_list(request):
    _drafters_only(request)
    show = request.GET.get('statut') or 'brouillons'
    qs = _visible_deliveries(request).prefetch_related('items')
    if show == 'brouillons':
        qs = qs.filter(status=Delivery.Status.DRAFT)
    elif show == 'recues':
        qs = qs.filter(status=Delivery.Status.RECEIVED)
    deliveries = list(qs.order_by('-delivery_date', '-created_at')[:60])
    manager = _is_manager(request)
    for d in deliveries:
        d.n_items = len(d.items.all())
        d.total = pur.delivery_total(d) if manager else None
    return render(request, 'web/stock/deliveries.html', {
        'deliveries': deliveries, 'show': show, 'is_manager': manager,
        **_messages(request)})


@pub_required
def delivery_new(request):
    _drafters_only(request)
    suppliers = Supplier.objects.filter(pub=request.pub, is_active=True
                                        ).order_by('name')
    context = {'suppliers': suppliers, 'form': {}, 'errors': [],
               'can_add_supplier': _is_manager(request)}
    if request.method == 'POST':
        p = request.POST
        try:
            delivery = pur.create_delivery(
                pub_id=request.pub.pk, user=request.user,
                supplier_id=p.get('supplier') or None,
                reference=p.get('reference'),
                delivery_date=p.get('delivery_date') or None,
                notes=p.get('notes'))
        except (ValidationError, ValueError) as exc:
            context.update(errors=_errors(exc), form=p)
            return render(request, 'web/stock/delivery_new.html', context,
                          status=400)
        return redirect('web:delivery_detail', delivery_id=delivery.pk)
    return render(request, 'web/stock/delivery_new.html', context)


def _delivery(request, delivery_id):
    _drafters_only(request)
    return get_object_or_404(
        _visible_deliveries(request).prefetch_related(
            'items__product_unit__product', 'items__product_unit__unit'),
        pk=delivery_id)


@pub_required
def delivery_detail(request, delivery_id):
    delivery = _delivery(request, delivery_id)
    manager = _is_manager(request)
    items = list(delivery.items.all())
    for i in items:
        i.line = i.quantity * i.unit_cost
    context = {
        'delivery': delivery, 'items': items, 'is_manager': manager,
        'draft': delivery.status == Delivery.Status.DRAFT,
        'total': pur.delivery_total(delivery) if manager else None,
        'missing_costs': any(i.unit_cost <= 0 for i in items),
        **_messages(request)}
    if context['draft']:
        used = {i.product_unit_id for i in items}
        context['choices'] = (
            ProductUnit.objects.filter(
                product__pub=request.pub, product__is_active=True,
                product__track_inventory=True, is_active=True,
                is_purchasable=True)
            .exclude(pk__in=used)
            .select_related('product__category', 'unit')
            .order_by('product__category__name', 'product__name'))
    return render(request, 'web/stock/delivery_detail.html', context)


def _back_to(delivery):
    return ('web:delivery_detail', {'delivery_id': delivery.pk})


@pub_required
@require_POST
def delivery_item_add(request, delivery_id):
    delivery = _delivery(request, delivery_id)
    p = request.POST
    response, _ = _run(
        request, lambda: pur.add_delivery_item(
            delivery_id=delivery.pk, user=request.user,
            product_unit_id=p.get('product_unit') or None,
            quantity=p.get('quantity'), unit_cost=p.get('unit_cost') or '0'),
        'Produit ajouté.', _back_to(delivery))
    return response


@pub_required
@require_POST
def delivery_item_remove(request, delivery_id, item_id):
    delivery = _delivery(request, delivery_id)
    response, _ = _run(
        request, lambda: pur.remove_delivery_item(
            delivery_id=delivery.pk, user=request.user, item_id=item_id),
        'Ligne retirée.', _back_to(delivery))
    return response


@pub_required
@require_POST
def delivery_item_cost(request, delivery_id, item_id):
    _managers_only(request)
    delivery = _delivery(request, delivery_id)
    response, _ = _run(
        request, lambda: pur.set_item_cost(
            delivery_id=delivery.pk, user=request.user, item_id=item_id,
            unit_cost=request.POST.get('unit_cost')),
        "Prix d'achat enregistré.", _back_to(delivery))
    return response


@pub_required
@require_POST
def delivery_receive(request, delivery_id):
    _managers_only(request)
    delivery = _delivery(request, delivery_id)
    p = request.POST
    response, _ = _run(
        request, lambda: pur.receive(
            delivery_id=delivery.pk, user=request.user,
            pay_method=p.get('pay_method', ''),
            paid_amount=p.get('paid_amount', '')),
        'Livraison réceptionnée. Le stock est à jour.',
        _back_to(delivery))
    return response


@pub_required
@require_POST
def delivery_discard(request, delivery_id):
    delivery = _delivery(request, delivery_id)
    response, _ = _run(
        request, lambda: pur.discard_delivery(
            delivery_id=delivery.pk, user=request.user,
            reason=request.POST.get('reason', '')),
        'Livraison annulée.', 'web:delivery_list', _back_to(delivery))
    return response

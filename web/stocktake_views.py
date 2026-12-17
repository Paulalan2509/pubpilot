"""Stock counts, incidents, adjustments, product history, losses."""

from datetime import date
from urllib.parse import quote

from django.http import Http404
from django.urls import reverse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from catalog.models import Category, Product
from inventory import stocktake as st
from inventory.models import StockBalance, StockCount, StockIncident

from .access import pub_required
from .stock_views import (
    MANAGERS, _errors, _flash, _is_manager, _managers_only, _messages, _run,
)


def _owner(request):
    return request.membership.role == 'OWNER'


# ---------------------------------------------------------------- counts

@pub_required
def count_list(request):
    _managers_only(request)
    counts = StockCount.objects.filter(pub=request.pub).order_by(
        '-count_date', '-created_at')[:30]
    thresholds = st.get_thresholds(request.pub)
    return render(request, 'web/stocktake/counts.html', {
        'counts': counts,
        'categories': Category.objects.filter(pub=request.pub,
                                              is_active=True).order_by('name'),
        'thresholds': thresholds, 'is_owner': _owner(request),
        **_messages(request)})


@pub_required
@require_POST
def count_start(request):
    _managers_only(request)
    response, count = _run(
        request, lambda: st.start_count(
            pub_id=request.pub.pk, user=request.user,
            category_id=request.POST.get('category') or None),
        'Inventaire ouvert. Comptez chaque produit.', 'web:count_list')
    if count is not None:
        return redirect('web:count_detail', count_id=count.pk)
    return response


@pub_required
@require_POST
def count_thresholds(request):
    if not _owner(request):
        raise Http404
    p = request.POST
    response, _ = _run(
        request, lambda: st.set_thresholds(
            pub_id=request.pub.pk, user=request.user,
            total=p.get('total'), percent=p.get('percent')),
        "Seuils d'alerte enregistrés.", 'web:count_list')
    return response


def _count(request, count_id):
    _managers_only(request)
    return get_object_or_404(StockCount.objects.select_related('pub'),
                             pk=count_id, pub=request.pub)


@pub_required
def count_detail(request, count_id):
    count = _count(request, count_id)
    review = st.count_review(count)
    editable = count.status in (StockCount.Status.DRAFT,
                                StockCount.Status.RETURNED)
    return render(request, 'web/stocktake/count_detail.html', {
        'count': count, 'review': review, 'editable': editable,
        'show_expected': review['complete'] or not editable,
        'waiting_owner': count.status == StockCount.Status.SUBMITTED,
        'is_owner': _owner(request),
        'reasons': st.COUNT_REASONS, **_messages(request)})


@pub_required
@require_POST
def count_save(request, count_id):
    """Save every quantity (and reason) typed on the page."""
    count = _count(request, count_id)
    errors, saved = [], 0
    for item in count.items.select_related('product'):
        raw = request.POST.get(f'q_{item.pk}', '').strip()
        if raw == '':
            continue
        try:
            st.enter_count(count_id=count.pk, item_id=item.pk, user=request.user,
                           quantity=raw,
                           reason=request.POST.get(f'r_{item.pk}', ''),
                           reason_note=request.POST.get(f'n_{item.pk}', ''))
            saved += 1
        except Exception as exc:  # ValidationError per line
            errors += [f'{item.product.name} : {m}' for m in _errors(exc)]
    if errors:
        _flash(request, errors=errors[:6])
    if saved:
        _flash(request, notice=f'{saved} ligne{"s" if saved > 1 else ""} enregistrée{"s" if saved > 1 else ""}.')
    return redirect('web:count_detail', count_id=count.pk)


@pub_required
@require_POST
def count_validate(request, count_id):
    count = _count(request, count_id)
    response, result = _run(
        request, lambda: st.validate_count(count_id=count.pk,
                                           user=request.user),
        'Inventaire traité.', ('web:count_detail', {'count_id': count.pk}))
    if result is not None and result.status == StockCount.Status.SUBMITTED:
        request.session['flash_ok'] = [
            'Perte importante : le propriétaire doit valider cet inventaire.']
    elif result is not None:
        request.session['flash_ok'] = ['Inventaire validé. Le stock est à jour.']
    return response


@pub_required
@require_POST
def count_return(request, count_id):
    count = _count(request, count_id)
    response, _ = _run(
        request, lambda: st.return_count(
            count_id=count.pk, user=request.user,
            reason=request.POST.get('reason', '')),
        'Inventaire renvoyé au gérant.',
        ('web:count_detail', {'count_id': count.pk}))
    return response


@pub_required
@require_POST
def count_cancel(request, count_id):
    count = _count(request, count_id)
    response, _ = _run(
        request, lambda: st.cancel_count(
            count_id=count.pk, user=request.user,
            reason=request.POST.get('reason', '')),
        'Inventaire annulé.', 'web:count_list',
        ('web:count_detail', {'count_id': count.pk}))
    return response


@pub_required
def count_print(request, count_id):
    count = _count(request, count_id)
    review = st.count_review(count)
    lines = ['Feuille de comptage ' + count.reference]
    lines += [f"- {r['product'].name} : ____" for r in review['rows']]
    text = '\n'.join(lines)
    return render(request, 'web/print/count_sheet.html', {
        'count': count, 'rows': review['rows'], 'pub': request.pub,
        'text': text, 'whatsapp_url': 'https://wa.me/?text=' + quote(text),
        'back': reverse('web:count_detail', args=[count.pk]),
        'fmt': 'a4', 'explicit': True, 'no_auto': True})


# ------------------------------------------------------------- incidents

@pub_required
def incident_list(request):
    manager = _is_manager(request)
    qs = StockIncident.objects.filter(pub=request.pub).select_related(
        'product', 'reported_by')
    if not manager:
        qs = qs.filter(reported_by=request.user)
    show = request.GET.get('statut') or ('attente' if manager else 'tous')
    if show == 'attente':
        qs = qs.filter(status=StockIncident.Status.OPEN)
    products = Product.objects.filter(
        pub=request.pub, is_active=True,
        track_inventory=True).select_related('stock_unit').order_by('name')
    return render(request, 'web/stocktake/incidents.html', {
        'incidents': qs.order_by('-reported_at')[:60], 'show': show,
        'is_manager': manager, 'products': products,
        'types': [(t.value, t.label) for t, _ in st.INCIDENT_TYPES],
        **_messages(request)})


@pub_required
@require_POST
def incident_add(request):
    p = request.POST
    response, incident = _run(
        request, lambda: st.report_incident(
            pub_id=request.pub.pk, user=request.user,
            product_id=p.get('product') or None,
            incident_type=p.get('incident_type'), quantity=p.get('quantity'),
            description=p.get('description')),
        'Incident enregistré.', 'web:incident_list')
    if incident is not None and incident.status == StockIncident.Status.OPEN:
        request.session['flash_ok'] = [
            'Incident signalé. Un gérant doit le confirmer.']
    return response


@pub_required
@require_POST
def incident_review(request, incident_id):
    _managers_only(request)
    incident = get_object_or_404(StockIncident, pk=incident_id,
                                 pub=request.pub)
    accept = request.POST.get('decision') == 'accept'
    response, _ = _run(
        request, lambda: st.review_incident(
            incident_id=incident.pk, user=request.user, accept=accept,
            note=request.POST.get('note', '')),
        'Incident accepté : le stock est à jour.' if accept
        else 'Incident rejeté.', 'web:incident_list')
    return response


# ------------------------------------------------- product history / adjust

@pub_required
def stock_product(request, product_id):
    _managers_only(request)
    product = get_object_or_404(
        Product.objects.select_related('stock_unit', 'category'),
        pk=product_id, pub=request.pub)
    balance = StockBalance.objects.filter(pub=request.pub,
                                          product=product).first()
    return render(request, 'web/stocktake/product_history.html', {
        'product': product, 'balance': balance,
        'movements': st.movement_history(
            pub_id=request.pub.pk, user=request.user, product_id=product.pk),
        **_messages(request)})


@pub_required
@require_POST
def stock_adjust(request, product_id):
    _managers_only(request)
    product = get_object_or_404(Product, pk=product_id, pub=request.pub)
    p = request.POST
    response, _ = _run(
        request, lambda: st.adjust_stock(
            pub_id=request.pub.pk, user=request.user, product_id=product.pk,
            delta=p.get('delta', ''), reason=p.get('reason', '')),
        'Stock corrigé.', ('web:stock_product', {'product_id': product.pk}))
    return response


# ----------------------------------------------------------------- losses

@pub_required
def loss_report(request):
    _managers_only(request)
    today = timezone.localdate()
    year, month = today.year, today.month
    raw = request.GET.get('mois', '')
    try:
        y, m = raw.split('-')
        year, month = int(y), int(m)
        date(year, month, 1)
    except (ValueError, TypeError):
        year, month = today.year, today.month
    report = st.loss_report(pub_id=request.pub.pk, user=request.user,
                            year=year, month=month)
    prev_y, prev_m = (year - (month == 1), 12 if month == 1 else month - 1)
    next_y, next_m = (year + (month == 12), 1 if month == 12 else month + 1)
    return render(request, 'web/stocktake/losses.html', {
        'report': report, 'prev': f'{prev_y}-{prev_m:02d}',
        'next': None if (year, month) >= (today.year, today.month)
        else f'{next_y}-{next_m:02d}'})

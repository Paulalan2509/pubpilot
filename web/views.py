"""
Screens. They only read data and call the services; every business
rule, permission check and audit entry lives in the services.
"""

from urllib.parse import quote
from uuid import UUID, uuid4

from django.contrib.auth import views as auth_views
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.templatetags.static import static
from django.urls import reverse
from django.views.decorators.http import require_POST

from accounts.models import PubMembership
from catalog.models import ProductUnit
from core import notifications as inbox
from dashboard.services import (
    daily_sales_series,
    dashboard_summary,
    sales_trend,
    today_snapshot,
)
from sales import credit_math
from sales.models import Sale, SaleItem
from sales.payment_services import (
    build_receipt,
    record_payment,
    render_receipt_text,
)
from sales.services import (
    add_sale_item,
    complete_sale,
    open_sale,
    remove_sale_item,
    void_sale,
)

from . import lockout
from .access import is_manager_or_owner, pub_required


def _uuid_or_none(value):
    try:
        return UUID(str(value))
    except (ValueError, TypeError):
        return None


def _errors(exc):
    return list(getattr(exc, 'messages', None) or [str(exc)])


def _is_htmx(request):
    return request.headers.get('HX-Request') == 'true'


# ------------------------------------------------------------ sign-in / pub

class LoginView(auth_views.LoginView):
    template_name = 'web/login.html'
    redirect_authenticated_user = True

    def get_success_url(self):
        return reverse('web:pub_switch')

    def post(self, request, *args, **kwargs):
        if lockout.is_locked(request.POST.get('username', '')):
            form = self.get_form()
            form.add_error(
                None,
                'Trop de tentatives. Patientez quelques minutes '
                'avant de réessayer.',
            )
            return self.render_to_response(
                self.get_context_data(form=form), status=429,
            )
        return super().post(request, *args, **kwargs)

    def form_invalid(self, form):
        lockout.register_failure(self.request.POST.get('username', ''))
        return super().form_invalid(form)

    def form_valid(self, form):
        lockout.clear(form.get_user().get_username())
        return super().form_valid(form)


@require_POST
def logout_view(request):
    from django.contrib.auth import logout
    logout(request)
    return redirect('web:login')


@login_required
def pub_switch(request):
    memberships = list(
        PubMembership.objects.select_related('pub')
        .filter(user=request.user, is_active=True)
        .order_by('pub__name')
    )

    if request.method == 'POST':
        chosen = next(
            (m for m in memberships if str(m.pub_id) == request.POST.get('pub_id')),
            None,
        )
        if chosen is None:
            return render(request, 'web/pub_switch.html', {
                'memberships': memberships,
                'errors': ["Vous n'avez pas accès à ce pub."],
            }, status=403)
        request.session['pub_id'] = chosen.pub_id
        return redirect('web:sale_list')

    if len(memberships) == 1:
        request.session['pub_id'] = memberships[0].pub_id
        return redirect('web:sale_list')

    return render(request, 'web/pub_switch.html', {
        'memberships': memberships,
    })


def home(request):
    return redirect('web:sale_list')


def manifest(request):
    return JsonResponse({
        'name': 'PubPilot',
        'short_name': 'PubPilot',
        'lang': 'fr',
        'start_url': '/',
        'scope': '/',
        'display': 'standalone',
        'background_color': '#14261f',
        'theme_color': '#14261f',
        'icons': [
            {'src': static('web/icon-192.png'), 'sizes': '192x192',
             'type': 'image/png'},
            {'src': static('web/icon-512.png'), 'sizes': '512x512',
             'type': 'image/png'},
        ],
    }, content_type='application/manifest+json')


# -------------------------------------------------------------------- sales

def _get_sale(request, sale_id):
    """A bill of the current pub only; anything else is a 404."""
    return get_object_or_404(Sale, pk=sale_id, pub=request.pub)


@pub_required
def sale_list(request):
    open_sales = (
        Sale.objects.filter(pub=request.pub, status=Sale.Status.OPEN)
        .select_related('opened_by').order_by('-opened_at')
    )
    recent = (
        Sale.objects.filter(
            pub=request.pub,
            status__in=[Sale.Status.COMPLETED, Sale.Status.VOIDED],
        )
        .select_related('receipt').order_by('-completed_at', '-opened_at')[:15]
    )
    today = today_snapshot(pub_id=request.pub.pk, user=request.user)
    return render(request, 'web/sales/list.html', {
        'today': today,
        'open_sales': open_sales,
        'recent': recent,
        'new_key': uuid4(),
        'errors': request.session.pop('flash_errors', []),
    })


@pub_required
@require_POST
def sale_new(request):
    try:
        sale = open_sale(
            pub_id=request.pub.pk, user=request.user,
            table_name=request.POST.get('table_name', '').strip(),
            idempotency_key=_uuid_or_none(request.POST.get('key')),
        )
    except ValidationError as exc:
        request.session['flash_errors'] = _errors(exc)
        return redirect('web:sale_list')
    return redirect('web:sale_detail', sale_id=sale.pk)


def _tiles(pub):
    """Sellable product units grouped by category, for the tile grid."""
    units = (
        ProductUnit.objects.filter(
            product__pub=pub, product__is_active=True, is_active=True,
            is_sellable=True, current_price__isnull=False,
        )
        .select_related('product', 'product__category', 'unit')
        .order_by('product__category__name', 'product__name')
    )
    groups = {}
    for pu in units:
        groups.setdefault(pu.product.category.name, []).append(pu)
    return list(groups.items())


def _group_lines(items):
    """
    Show repeated taps of the same product at the same price as one
    line (x3). The records stay separate, so the audit trail is intact;
    "minus" removes the most recent one, "plus" adds another.
    """
    groups = {}
    for item in items:
        key = (item.product_unit_id, item.unit_price)
        line = groups.get(key)
        if line is None:
            groups[key] = {
                'product_name': item.product_name,
                'unit_name': item.unit_name,
                'unit_price': item.unit_price,
                'product_unit_id': item.product_unit_id,
                'quantity': item.quantity,
                'line_total': item.line_total,
                'last_id': item.pk,
                'flash': False,
            }
        else:
            line['quantity'] += item.quantity
            line['line_total'] += item.line_total
            line['last_id'] = item.pk
    return list(groups.values())


def _sale_context(request, sale, errors=None, oob=False, form=None):
    items = list(sale.items.all())
    lines = _group_lines(items)
    paid = credit_math.net_paid(sale)
    balance = sale.total_amount - paid
    return {
        'sale': sale,
        'items': items,
        'lines': lines,
        'paid': paid,
        'balance': balance,
        'can_close': bool(items) and balance == 0,
        'pay_key': uuid4(),
        'errors': errors or [],
        'oob': oob,
        'form': form or {},
        'currency': request.pub.currency,
    }


def _render_panel(request, sale, errors=None, form=None):
    sale.refresh_from_db()
    return render(
        request, 'web/sales/_panel.html',
        _sale_context(request, sale, errors, oob=True, form=form),
    )


@pub_required
def sale_detail(request, sale_id):
    sale = _get_sale(request, sale_id)
    if sale.status != Sale.Status.OPEN:
        return redirect('web:sale_receipt', sale_id=sale.pk)
    context = _sale_context(request, sale)
    context['tiles'] = _tiles(request.pub)
    return render(request, 'web/sales/detail.html', context)


@pub_required
@require_POST
def sale_add_item(request, sale_id):
    sale = _get_sale(request, sale_id)
    errors = []
    try:
        add_sale_item(
            sale_id=sale.pk,
            product_unit_id=request.POST.get('product_unit_id'),
            quantity=request.POST.get('quantity') or '1',
            user=request.user,
        )
    except ValidationError as exc:
        errors = _errors(exc)
    return _render_panel(request, sale, errors)


@pub_required
@require_POST
def sale_remove_item(request, sale_id, item_id):
    sale = _get_sale(request, sale_id)
    item = get_object_or_404(SaleItem, pk=item_id, sale=sale)
    errors = []
    try:
        remove_sale_item(item_id=item.pk, user=request.user)
    except ValidationError as exc:
        errors = _errors(exc)
    return _render_panel(request, sale, errors)


@pub_required
@require_POST
def sale_pay(request, sale_id):
    sale = _get_sale(request, sale_id)
    post = request.POST
    method = post.get('method', '')
    errors = []
    try:
        record_payment(
            sale_id=sale.pk, user=request.user, method=method,
            amount=post.get('amount', '').strip(),
            amount_received=(post.get('amount_received') or '').strip() or None,
            reference=post.get('reference', '').strip(),
            idempotency_key=_uuid_or_none(post.get('key')),
        )
        form = {}
    except ValidationError as exc:
        errors = _errors(exc)
        form = {
            'method': method, 'amount': post.get('amount', ''),
            'amount_received': post.get('amount_received', ''),
            'reference': post.get('reference', ''),
        }
    return _render_panel(request, sale, errors, form)


@pub_required
@require_POST
def sale_complete(request, sale_id):
    sale = _get_sale(request, sale_id)
    try:
        complete_sale(sale_id=sale.pk, user=request.user)
    except ValidationError as exc:
        return _render_panel(request, sale, _errors(exc))

    target = redirect('web:sale_receipt', sale_id=sale.pk).url
    if _is_htmx(request):
        response = HttpResponse(status=204)
        response['HX-Redirect'] = target
        return response
    return redirect(target)


def _receipt_context(request, sale, errors=None):
    receipt = build_receipt(sale_id=sale.pk, user=request.user)
    text = render_receipt_text(receipt)
    return {
        'sale': sale,
        'receipt': receipt,
        'text': text,
        'whatsapp_url': 'https://wa.me/?text=' + quote(text),
        'can_void': (
            is_manager_or_owner(request.membership)
            and sale.status == Sale.Status.COMPLETED
        ),
        'errors': errors or [],
    }


@pub_required
def sale_receipt(request, sale_id):
    sale = _get_sale(request, sale_id)
    if sale.status == Sale.Status.OPEN:
        return redirect('web:sale_detail', sale_id=sale.pk)
    return render(
        request, 'web/sales/receipt.html', _receipt_context(request, sale),
    )


@pub_required
@require_POST
def sale_void(request, sale_id):
    sale = _get_sale(request, sale_id)
    try:
        void_sale(
            sale_id=sale.pk, user=request.user,
            reason=request.POST.get('reason', ''),
        )
    except ValidationError as exc:
        sale.refresh_from_db()
        return render(
            request, 'web/sales/receipt.html',
            _receipt_context(request, sale, _errors(exc)), status=400,
        )
    return redirect('web:sale_receipt', sale_id=sale.pk)


# ---------------------------------------------------------------- dashboard

METHOD_COLOURS = {
    'CASH': '#1f9d63', 'MTN_MOMO': '#f2c200', 'ORANGE_MOMO': '#ff7a1a',
}
RANGE_LABELS = {
    'today': "Aujourd'hui", 'yesterday': 'Hier',
    'last_7_days': '7 jours', 'last_30_days': '30 jours',
}


def _donut(by_method):
    """Payments by method -> CSS conic-gradient and a legend."""
    total = sum(by_method.values()) if by_method else 0
    if not total:
        return None
    parts, legend, start = [], [], 0.0
    for method in ('CASH', 'MTN_MOMO', 'ORANGE_MOMO'):
        amount = by_method.get(method, 0)
        if not amount:
            continue
        share = float(amount) / float(total) * 100
        colour = METHOD_COLOURS[method]
        parts.append(f'{colour} {start:.2f}% {start + share:.2f}%')
        legend.append({'method': method, 'amount': amount,
                       'share': round(share), 'colour': colour})
        start += share
    return {'gradient': ', '.join(parts), 'legend': legend, 'total': total}


def _bars(series):
    top = max((float(d['total']) for d in series), default=0) or 1
    return [
        dict(d, pct=max(4, round(float(d['total']) / top * 100))
             if d['total'] else 2)
        for d in series
    ]


@pub_required
def dashboard(request):
    range_key = request.GET.get('periode', 'today')
    if range_key not in RANGE_LABELS:
        range_key = 'today'
    summary = dashboard_summary(
        pub_id=request.pub.pk, user=request.user, range_key=range_key,
    )
    series = _bars(daily_sales_series(
        pub_id=request.pub.pk, user=request.user, days=7,
    ))
    activity = inbox.list_notifications(
        pub_id=request.pub.pk, user=request.user, limit=5,
    )
    donut = _donut(summary.get('payments_received_by_method') or {})
    return render(request, 'web/dashboard.html', {
        'trend': sales_trend(pub_id=request.pub.pk, user=request.user)
        if range_key == 'today' else None,
        's': summary,
        'series': series,
        'donut': donut,
        'activity': activity,
        'range_key': range_key,
        'ranges': list(RANGE_LABELS.items()),
        'is_owner': summary['role'] == PubMembership.Role.OWNER,
        'is_manager_up': summary['role'] != PubMembership.Role.EMPLOYEE,
        'currency': request.pub.currency,
    })


# ------------------------------------------------------------ notifications

@pub_required
def notification_list(request):
    notes = inbox.list_notifications(
        pub_id=request.pub.pk, user=request.user, limit=100,
    )
    return render(request, 'web/notifications.html', {
        'notes': notes,
        'unread': sum(1 for n in notes if n.read_at is None),
    })


@pub_required
@require_POST
def notification_read(request, note_id):
    try:
        inbox.mark_read(notification_id=note_id, user=request.user)
    except ValidationError:
        pass
    return redirect('web:notification_list')


@pub_required
@require_POST
def notification_read_all(request):
    inbox.mark_all_read(pub_id=request.pub.pk, user=request.user)
    return redirect('web:notification_list')

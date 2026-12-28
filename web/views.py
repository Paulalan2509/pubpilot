"""
Screens. They only read data and call the services; every business
rule, permission check and audit entry lives in the services.
"""

from urllib.parse import quote
from uuid import UUID, uuid4

from django.contrib.auth import views as auth_views
from django.contrib.auth.decorators import login_required
from django.db.models import Count, Q
from django.core.exceptions import ValidationError
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.templatetags.static import static
from django.urls import reverse
from django.views.decorators.http import require_POST

from accounts.models import PubMembership
from catalog.models import ProductUnit
from catalog.models import Product, Unit
from core import notifications as inbox
from core import setup_services as setup
from core.models import Pub
from dashboard.services import (
    daily_sales_series,
    hourly_sales_series,
    dashboard_summary,
    sales_trend,
    today_snapshot,
)
from sales import credit_math
from sales.models import OrderSlip, Sale, SaleItem
from sales.order_services import (
    NOTE_STATUS_LABELS,
    note_status,
    pending_slips,
    print_slip,
    provisional_invoice,
    render_provisional_text,
    render_slip_text,
    send_order,
)
from sales.payment_services import (
    build_receipt,
    record_payment,
    render_receipt_text,
)
from sales.services import (
    add_sale_item,
    cancel_open_sale,
    complete_sale,
    open_sale,
    remove_sale_item,
    void_sale,
)

from finance.register_services import get_open_session, is_register_required

from . import lockout
from .access import is_manager_or_owner, is_payer, pub_required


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


_PW_LABELS = {
    'old_password': 'Ancien mot de passe',
    'new_password1': 'Nouveau mot de passe',
    'new_password2': 'Confirmer le nouveau mot de passe',
}


@pub_required
def password_change(request):
    """Everyone changes their own password; the session stays signed in."""
    from django.contrib.auth import update_session_auth_hash
    from django.contrib.auth.forms import PasswordChangeForm

    form = PasswordChangeForm(request.user, request.POST or None)
    for name, label in _PW_LABELS.items():
        form.fields[name].label = label
    if request.method == 'POST' and form.is_valid():
        user = form.save()
        update_session_auth_hash(request, user)
        return redirect(reverse('web:password_change') + '?ok=1')
    return render(request, 'web/password_change.html', {
        'form': form, 'done': request.GET.get('ok') == '1',
    })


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
    """
    A bill of the current pub only; anything else is a 404. A waitress
    only ever sees the notes she opened herself.
    """
    sale = get_object_or_404(Sale, pk=sale_id, pub=request.pub)
    if (request.membership.role == PubMembership.Role.EMPLOYEE
            and sale.opened_by_id != request.user.pk):
        raise Http404
    return sale


def _with_status(sales):
    """Attach the waitress-facing status to each note of a list."""
    for sale in sales:
        sale.state = note_status(
            status=sale.status, unsent=sale.n_unsent, sent=sale.n_sent,
            provisional_prints=sale.provisional_print_count,
        )
        sale.state_label = NOTE_STATUS_LABELS[sale.state]
    return sales


def _annotated(qs):
    return qs.annotate(
        n_unsent=Count('items', filter=Q(items__order_slip__isnull=True)),
        n_sent=Count('items', filter=Q(items__order_slip__isnull=False)),
    )


@pub_required
def sale_list(request):
    waitress = request.membership.role == PubMembership.Role.EMPLOYEE
    mine = {'opened_by': request.user} if waitress else {}
    open_sales = _with_status(list(_annotated(
        Sale.objects.filter(
            pub=request.pub, status=Sale.Status.OPEN, **mine)
        .select_related('opened_by').order_by('-opened_at')
    )))
    recent = _with_status(list(_annotated(
        Sale.objects.filter(
            pub=request.pub,
            status__in=[Sale.Status.COMPLETED, Sale.Status.VOIDED], **mine,
        )
        .select_related('receipt').order_by('-completed_at', '-opened_at')
    )[:15]))
    today = today_snapshot(pub_id=request.pub.pk, user=request.user)
    return render(request, 'web/sales/list.html', {
        'today': today,
        'is_payer': is_payer(request.membership),
        'slips': (pending_slips(pub_id=request.pub.pk, user=request.user)
                  if is_payer(request.membership) else []),
        'open_sales': open_sales,
        'recent': recent,
        'new_key': uuid4(),
        'register_closed': get_open_session(request.pub) is None,
        'register_required': is_register_required(request.pub),
        'errors': request.session.pop('flash_errors', []),
        'notices': request.session.pop('flash_ok', []),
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
    units = list(units)
    from inventory.models import StockBalance
    balance = dict(StockBalance.objects.filter(
        pub=pub, product_id__in={u.product_id for u in units},
    ).values_list('product_id', 'quantity'))
    groups = {}
    for pu in units:
        # How many of THIS unit the shelf still holds, for the tile.
        if pu.product.track_inventory:
            stock = balance.get(pu.product_id, 0)
            factor = pu.conversion_factor or 1
            pu.left = int(stock // factor)
            reorder = pu.product.reorder_level
            pu.is_out = pu.left <= 0
            pu.is_low = (not pu.is_out) and (
                reorder is not None and stock <= reorder)
        else:
            pu.left, pu.is_out, pu.is_low = None, False, False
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
        sent = item.order_slip_id is not None
        key = (item.product_unit_id, item.unit_price, sent)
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
                'sent': sent,
                'flash': False,
            }
        else:
            line['quantity'] += item.quantity
            line['line_total'] += item.line_total
            line['last_id'] = item.pk
    return list(groups.values())


def _sale_context(request, sale, errors=None, oob=False, form=None,
                  notices=None):
    items = list(sale.items.select_related('order_slip'))
    lines = _group_lines(items)
    paid = credit_math.net_paid(sale)
    balance = sale.total_amount - paid
    unsent = sum(1 for i in items if i.order_slip_id is None)
    state = note_status(
        status=sale.status, unsent=unsent, sent=len(items) - unsent,
        provisional_prints=sale.provisional_print_count,
    )
    payer = is_payer(request.membership)
    return {
        'sale': sale,
        'items': items,
        'lines': lines,
        'unsent_lines': [l for l in lines if not l['sent']],
        'sent_lines': [l for l in lines if l['sent']],
        'n_unsent': unsent,
        'state': state,
        'state_label': NOTE_STATUS_LABELS[state],
        'is_payer': payer,
        'slips': list(sale.slips.all()) if payer else [],
        'notices': notices or [],
        'paid': paid,
        'balance': balance,
        'can_close': payer and bool(items) and balance == 0,
        'pay_key': uuid4(),
        'errors': errors or [],
        'oob': oob,
        'form': form or {},
        'currency': request.pub.currency,
    }


def _render_panel(request, sale, errors=None, form=None, notices=None):
    sale.refresh_from_db()
    return render(
        request, 'web/sales/_panel.html',
        _sale_context(request, sale, errors, oob=True, form=form,
                      notices=notices),
    )


@pub_required
def sale_detail(request, sale_id):
    sale = _get_sale(request, sale_id)
    if sale.status == Sale.Status.CANCELLED:
        return redirect('web:sale_list')
    if sale.status != Sale.Status.OPEN:
        return redirect('web:sale_receipt', sale_id=sale.pk)
    context = _sale_context(request, sale)
    context['can_cancel_with_items'] = (
        request.membership.role != PubMembership.Role.EMPLOYEE)
    context['is_owner'] = request.membership.role == PubMembership.Role.OWNER
    context['errors'] = request.session.pop('flash_errors', [])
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
        remove_sale_item(
            item_id=item.pk, user=request.user,
            reason=request.POST.get('reason', ''),
        )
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


@pub_required
@require_POST
def sale_send(request, sale_id):
    """The waitress sends the new items to the cashier on a numbered slip."""
    sale = _get_sale(request, sale_id)
    try:
        slip = send_order(sale_id=sale.pk, user=request.user)
    except ValidationError as exc:
        return _render_panel(request, sale, _errors(exc))
    return _render_panel(
        request, sale,
        notices=[f'Envoyé à la caisse : bon n°{slip.number}.'],
    )


def _print_page(request, template, context, status=200):
    fmt = request.POST.get('format') or request.GET.get('format') or ''
    context['fmt'] = 'a4' if fmt == 'a4' else 'ticket'
    context['explicit'] = bool(fmt)
    return render(request, template, context, status=status)


@pub_required
@require_POST
def slip_queue_print(request, slip_id):
    """Print an order slip (counts the print). Cashier, manager, owner."""
    slip = get_object_or_404(OrderSlip, pk=slip_id, pub=request.pub)
    try:
        data = print_slip(slip_id=slip.pk, user=request.user)
    except ValidationError as exc:
        request.session['flash_errors'] = _errors(exc)
        return redirect('web:sale_list')
    text = render_slip_text(data)
    return _print_page(request, 'web/print/slip.html', {
        'doc': data, 'text': text,
        'whatsapp_url': 'https://wa.me/?text=' + quote(text),
        'back': request.POST.get('back') or reverse('web:sale_list'),
    })


@pub_required
@require_POST
def sale_provisional(request, sale_id):
    """Print the provisional invoice (counts the print)."""
    sale = _get_sale(request, sale_id)
    try:
        data = provisional_invoice(sale_id=sale.pk, user=request.user)
    except ValidationError as exc:
        request.session['flash_errors'] = _errors(exc)
        return redirect('web:sale_detail', sale_id=sale.pk)
    text = render_provisional_text(data)
    return _print_page(request, 'web/print/provisional.html', {
        'doc': data, 'text': text,
        'whatsapp_url': 'https://wa.me/?text=' + quote(text),
        'back': reverse('web:sale_detail', args=[sale.pk]),
    })


@pub_required
def slip_queue(request):
    """The cashier's list of slips waiting to be printed (polled)."""
    if not is_payer(request.membership):
        raise Http404
    return render(request, 'web/sales/_queue.html', {
        'slips': pending_slips(pub_id=request.pub.pk, user=request.user),
    })


@pub_required
def sale_receipt_print(request, sale_id):
    """The final invoice (receipt), laid out for 80 mm or A4."""
    sale = _get_sale(request, sale_id)
    if sale.status in (Sale.Status.OPEN, Sale.Status.CANCELLED):
        return redirect('web:sale_detail', sale_id=sale.pk)
    context = _receipt_context(request, sale)
    context['back'] = reverse('web:sale_receipt', args=[sale.pk])
    return _print_page(request, 'web/print/receipt.html', context)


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
    if sale.status == Sale.Status.CANCELLED:
        return redirect('web:sale_list')
    if sale.status == Sale.Status.OPEN:
        return redirect('web:sale_detail', sale_id=sale.pk)
    return render(
        request, 'web/sales/receipt.html', _receipt_context(request, sale),
    )


@pub_required
@require_POST
def sale_cancel(request, sale_id):
    sale = _get_sale(request, sale_id)
    try:
        cancel_open_sale(
            sale_id=sale.pk, user=request.user,
            reason=request.POST.get('reason', ''),
        )
    except ValidationError as exc:
        request.session['flash_errors'] = _errors(exc)
        target = (
            'web:sale_detail' if request.POST.get('from') == 'detail'
            else 'web:sale_list'
        )
        return (redirect(target, sale_id=sale.pk)
                if target == 'web:sale_detail' else redirect(target))
    request.session['flash_ok'] = [f'Note n°{sale.number} supprimée.']
    return redirect('web:sale_list')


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
    hours = []
    if range_key == 'today' and summary['role'] != PubMembership.Role.EMPLOYEE:
        raw = hourly_sales_series(pub_id=request.pub.pk, user=request.user)
        while raw and not raw[0]['total']:
            raw = raw[1:]          # start the chart at the first sale
        hours = _bars(raw)
    todo = []
    if summary['role'] == PubMembership.Role.OWNER:
        from inventory.models import StockCount, StockIncident
        n = StockCount.objects.filter(
            pub=request.pub, status=StockCount.Status.SUBMITTED).count()
        if n:
            todo.append(('Inventaire à valider', n, 'web:count_list'))
        n = StockIncident.objects.filter(
            pub=request.pub, status=StockIncident.Status.OPEN).count()
        if n:
            todo.append(('Incident à examiner', n, 'web:incident_list'))
    donut = _donut(summary.get('payments_received_by_method') or {})
    progress = (
        setup.setup_progress(request.pub)
        if summary['role'] == PubMembership.Role.OWNER else []
    )
    return render(request, 'web/dashboard.html', {
        'progress': progress,
        'progress_open': any(not p['done'] for p in progress),
        'trend': sales_trend(pub_id=request.pub.pk, user=request.user)
        if range_key == 'today' else None,
        's': summary,
        'series': series,
        'hours': hours,
        'todo': todo,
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


# ----------------------------------------------------------------- settings

PRESETS = [
    ('Bordeaux et or', '#f0b429', '#2a1220'),
    ('Forêt et citron', '#c9e265', '#10281c'),
    ('Nuit et corail', '#ff7a59', '#14192b'),
    ('Océan et menthe', '#4fd1c5', '#0e2433'),
    ('Charbon et cuivre', '#e0894a', '#1f1f24'),
    ('Prune et rose', '#f472b6', '#2b1235'),
]


def _owner_only(view):
    from functools import wraps

    @wraps(view)
    @pub_required
    def wrapper(request, *args, **kwargs):
        if request.membership.role != PubMembership.Role.OWNER:
            request.session['flash_errors'] = [
                'Cette page est réservée au propriétaire.']
            return redirect('web:dashboard')
        return view(request, *args, **kwargs)
    return wrapper


def _settings_page(request, errors=None, form=None, section='', status=200):
    pub = request.pub
    pub.refresh_from_db()
    members = (
        PubMembership.objects.select_related('user')
        .filter(pub=pub).order_by('-is_active', 'role', 'user__username')
    )
    products = (
        Product.objects.filter(pub=pub, is_active=True)
        .select_related('category').prefetch_related('units')
        .order_by('-created_at')
    )
    return render(request, 'web/settings.html', {
        'pub': pub,
        'members': members,
        'product_count': products.count(),
        'recent_products': list(products[:6]),
        'categories': pub.categories.filter(is_active=True),
        'units': Unit.objects.order_by('name_fr'),
        'presets': PRESETS,
        'themes': [(v, l) for v, l in Pub.Theme.choices],
        'progress': setup.setup_progress(pub),
        'errors': errors or request.session.pop('flash_errors', []),
        'notices': request.session.pop('flash_ok', []),
        'form': form or {},
        'section': section,
        'roles': [(PubMembership.Role.MANAGER, 'Gérant'),
                  (PubMembership.Role.CASHIER, 'Caissier(ère)'),
                  (PubMembership.Role.EMPLOYEE, 'Serveur(se)')],
    }, status=status)


@_owner_only
def settings_page(request):
    return _settings_page(request)


def _settings_post(request, section, action, ok_message):
    """Run one settings action; re-show the page with the input on error."""
    try:
        action()
    except ValidationError as exc:
        return _settings_page(
            request, _errors(exc), dict(request.POST.items()), section, 400)
    request.session['flash_ok'] = [ok_message]
    return redirect(reverse('web:settings') + f'#{section}')


@_owner_only
@require_POST
def settings_profile(request):
    p = request.POST
    return _settings_post(request, 'profil', lambda: setup.update_pub_profile(
        pub_id=request.pub.pk, user=request.user,
        name=p.get('name', ''), address=p.get('address', ''),
        phone_number=p.get('phone_number', ''),
        brand_accent=p.get('brand_accent', ''),
        brand_dark=p.get('brand_dark', ''),
    ), 'Réglages enregistrés.')


@_owner_only
@require_POST
def settings_theme(request):
    return _settings_post(request, 'apparence', lambda: setup.set_theme(
        pub_id=request.pub.pk, user=request.user,
        theme=request.POST.get('theme', ''),
    ), 'Apparence enregistrée.')


@_owner_only
@require_POST
def settings_product(request):
    p = request.POST
    created = {}

    def run():
        created['p'] = setup.quick_add_product(
            pub_id=request.pub.pk, user=request.user,
            name=p.get('name', ''), category_name=p.get('category', ''),
            price=p.get('price', ''), unit_id=p.get('unit') or None,
            opening_stock=p.get('opening_stock', ''),
            cost_price=p.get('cost_price', ''),
            reorder_level=p.get('reorder_level', ''),
        )
    response = _settings_post(request, 'produits', run, 'Produit ajouté.')
    if created:
        request.session['flash_ok'] = [f'« {created["p"].name} » est prêt à la vente.']
    return response


@_owner_only
@require_POST
def settings_member_add(request):
    p = request.POST
    return _settings_post(request, 'equipe', lambda: setup.add_team_member(
        pub_id=request.pub.pk, user=request.user,
        username=p.get('username', ''), role=p.get('role', ''),
        password=p.get('password', ''), first_name=p.get('first_name', ''),
    ), 'Membre ajouté. Donnez-lui son identifiant et son mot de passe.')


@_owner_only
@require_POST
def settings_member_toggle(request, membership_id):
    active = request.POST.get('active') == '1'
    return _settings_post(request, 'equipe', lambda: setup.set_member_active(
        pub_id=request.pub.pk, user=request.user,
        membership_id=membership_id, active=active,
    ), 'Accès rétabli.' if active else 'Accès retiré.')

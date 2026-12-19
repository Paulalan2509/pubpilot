"""Catalogue screens: products, units, prices, photos and categories."""

from decimal import Decimal
from uuid import UUID

from django.core.exceptions import ValidationError
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from accounts.models import PubMembership
from catalog import services as cat
from catalog.models import Category, Product, ProductPriceHistory, Unit
from core import setup_services
from inventory.models import StockBalance

from .access import pub_required

R = PubMembership.Role


def _managers_only(request):
    if request.membership.role not in (R.OWNER, R.MANAGER):
        raise Http404


def _errors(exc):
    return list(getattr(exc, 'messages', None) or [str(exc)])


def _flash(request, errors=None, notice=None):
    if errors:
        request.session['flash_errors'] = errors
    if notice:
        request.session['flash_ok'] = [notice]


def _product(request, product_id):
    return get_object_or_404(
        Product.objects.select_related('category', 'stock_unit'),
        pk=product_id, pub=request.pub)


def _back(request, product):
    return redirect('web:product_detail', product_id=product.pk)


def _flag(post, name):
    return post.get(name) in ('on', '1', 'true', 'yes')


# ---------------------------------------------------------------- list

@pub_required
def product_list(request):
    _managers_only(request)
    pub = request.pub
    q = (request.GET.get('q') or '').strip()
    status = request.GET.get('statut') or 'actifs'
    category_id = request.GET.get('categorie') or ''

    products = (Product.objects.filter(pub=pub)
                .select_related('category', 'stock_unit')
                .prefetch_related('units__unit'))
    if status == 'actifs':
        products = products.filter(is_active=True)
    elif status == 'inactifs':
        products = products.filter(is_active=False)
    if q:
        products = products.filter(name__icontains=q)
    try:
        if category_id:
            products = products.filter(category_id=UUID(category_id))
    except ValueError:
        category_id = ''

    balances = {b.product_id: b.quantity for b in
                StockBalance.objects.filter(pub=pub)}
    rows = []
    for p in products.order_by('category__name', 'name'):
        sale = next((u for u in p.units.all()
                     if u.is_default_sale_unit), None)
        qty = balances.get(p.pk)
        rows.append({
            'p': p, 'sale': sale, 'qty': qty,
            'low': (p.track_inventory and p.reorder_level is not None
                    and qty is not None and qty <= p.reorder_level),
        })
    return render(request, 'web/catalog/list.html', {
        'rows': rows, 'q': q, 'status': status, 'category_id': category_id,
        'categories': Category.objects.filter(pub=pub, is_active=True),
        'errors': request.session.pop('flash_errors', []),
        'notices': request.session.pop('flash_ok', []),
    })


# ----------------------------------------------------------------- new

@pub_required
def product_new(request):
    _managers_only(request)
    pub = request.pub
    context = {
        'categories': Category.objects.filter(pub=pub, is_active=True),
        'units': Unit.objects.order_by('name_fr'),
        'form': {}, 'errors': [],
    }
    if request.method == 'POST':
        post = request.POST
        context['form'] = post
        try:
            category_name = (post.get('new_category') or '').strip()
            if not category_name and post.get('category'):
                chosen = Category.objects.filter(
                    pk=post.get('category'), pub=pub).first()
                category_name = chosen.name if chosen else ''
            product = setup_services.quick_add_product(
                pub_id=pub.pk, user=request.user,
                name=post.get('name'), category_name=category_name,
                price=post.get('price'), unit_id=post.get('unit') or None,
                opening_stock=post.get('opening_stock') or '0',
                cost_price=post.get('cost_price') or '0',
                reorder_level=post.get('reorder_level') or '')
        except (ValidationError, ValueError) as exc:
            context['errors'] = _errors(exc)
            return render(request, 'web/catalog/new.html', context,
                          status=400)
        _flash(request, notice='Produit créé. Ajoutez une photo ou '
                               'd\'autres unités si besoin.')
        return _back(request, product)
    return render(request, 'web/catalog/new.html', context)


# -------------------------------------------------------------- detail

@pub_required
def product_detail(request, product_id):
    _managers_only(request)
    product = _product(request, product_id)
    units = list(product.units.select_related('unit')
                 .order_by('conversion_factor'))
    balance = StockBalance.objects.filter(
        pub=request.pub, product=product).first()
    history = (ProductPriceHistory.objects
               .filter(product_unit__product=product)
               .select_related('product_unit__unit', 'changed_by')
               .order_by('-effective_from')[:12])
    used = {u.unit_id for u in units}
    is_owner = request.membership.role == R.OWNER
    return render(request, 'web/catalog/detail.html', {
        'product': product, 'units': units, 'balance': balance,
        'is_owner': is_owner,
        'blockers': cat.product_usage(product) if is_owner else [],
        'history': history,
        'categories': Category.objects.filter(pub=request.pub,
                                              is_active=True),
        'free_units': Unit.objects.exclude(pk__in=used).order_by('name_fr'),
        'errors': request.session.pop('flash_errors', []),
        'notices': request.session.pop('flash_ok', []),
    })


def _run(request, product, action, ok):
    """Run a catalogue action, flash the outcome, go back to the product."""
    try:
        action()
    except (ValidationError, ValueError) as exc:
        _flash(request, errors=_errors(exc))
    else:
        _flash(request, notice=ok)
    return _back(request, product)


@pub_required
@require_POST
def product_update(request, product_id):
    _managers_only(request)
    product = _product(request, product_id)
    p = request.POST
    return _run(request, product, lambda: cat.update_product(
        pub_id=request.pub.pk, user=request.user, product_id=product.pk,
        name=p.get('name'), category_id=p.get('category') or None,
        description=p.get('description'), sku=p.get('sku'),
        barcode=p.get('barcode'), reorder_level=p.get('reorder_level'),
        track_inventory=_flag(p, 'track_inventory')), 'Produit enregistré.')


@pub_required
@require_POST
def product_photo(request, product_id):
    _managers_only(request)
    product = _product(request, product_id)
    if request.POST.get('remove'):
        return _run(request, product, lambda: cat.remove_product_image(
            pub_id=request.pub.pk, user=request.user,
            product_id=product.pk), 'Photo retirée.')
    return _run(request, product, lambda: cat.set_product_image(
        pub_id=request.pub.pk, user=request.user, product_id=product.pk,
        image=request.FILES.get('image')), 'Photo enregistrée.')


@pub_required
@require_POST
def product_active(request, product_id):
    _managers_only(request)
    product = _product(request, product_id)
    active = request.POST.get('active') == '1'
    return _run(request, product, lambda: cat.set_product_active(
        pub_id=request.pub.pk, user=request.user, product_id=product.pk,
        active=active, reason=request.POST.get('reason', '')),
        'Produit réactivé.' if active else 'Produit désactivé.')


@pub_required
@require_POST
def unit_add(request, product_id):
    _managers_only(request)
    product = _product(request, product_id)
    p = request.POST
    return _run(request, product, lambda: cat.add_product_unit(
        pub_id=request.pub.pk, user=request.user, product_id=product.pk,
        unit_id=p.get('unit') or None,
        conversion_factor=p.get('conversion_factor'),
        price=p.get('price') or '0',
        is_sellable=_flag(p, 'is_sellable'),
        is_purchasable=_flag(p, 'is_purchasable')), 'Unité ajoutée.')


@pub_required
@require_POST
def unit_update(request, product_id, unit_id):
    _managers_only(request)
    product = _product(request, product_id)
    p = request.POST
    return _run(request, product, lambda: cat.update_product_unit(
        pub_id=request.pub.pk, user=request.user, product_unit_id=unit_id,
        is_sellable=_flag(p, 'is_sellable'),
        is_purchasable=_flag(p, 'is_purchasable'),
        is_active=_flag(p, 'is_active'),
        make_default_sale=_flag(p, 'make_default_sale'),
        make_default_purchase=_flag(p, 'make_default_purchase')),
        'Unité enregistrée.')


@pub_required
@require_POST
def price_change(request, product_id, unit_id):
    _managers_only(request)
    product = _product(request, product_id)
    p = request.POST
    return _run(request, product, lambda: cat.change_price(
        pub_id=request.pub.pk, user=request.user, product_unit_id=unit_id,
        new_price=p.get('price'), reason=p.get('reason')),
        'Prix modifié.')


# ---------------------------------------------------------- categories

@pub_required
def category_list(request):
    _managers_only(request)
    categories = list(Category.objects.filter(pub=request.pub))
    counts = {}
    for p in Product.objects.filter(pub=request.pub, is_active=True):
        counts[p.category_id] = counts.get(p.category_id, 0) + 1
    for c in categories:
        c.n_products = counts.get(c.pk, 0)
    return render(request, 'web/catalog/categories.html', {
        'categories': categories,
        'errors': request.session.pop('flash_errors', []),
        'notices': request.session.pop('flash_ok', []),
    })


def _category_action(request, action, ok):
    try:
        action()
    except (ValidationError, ValueError) as exc:
        _flash(request, errors=_errors(exc))
    else:
        _flash(request, notice=ok)
    return redirect('web:category_list')


@pub_required
@require_POST
def category_add(request):
    _managers_only(request)
    return _category_action(request, lambda: cat.add_category(
        pub_id=request.pub.pk, user=request.user,
        name=request.POST.get('name')), 'Catégorie ajoutée.')


@pub_required
@require_POST
def category_rename(request, category_id):
    _managers_only(request)
    return _category_action(request, lambda: cat.rename_category(
        pub_id=request.pub.pk, user=request.user, category_id=category_id,
        name=request.POST.get('name')), 'Catégorie renommée.')


@pub_required
@require_POST
def category_active(request, category_id):
    _managers_only(request)
    active = request.POST.get('active') == '1'
    return _category_action(request, lambda: cat.set_category_active(
        pub_id=request.pub.pk, user=request.user, category_id=category_id,
        active=active),
        'Catégorie réactivée.' if active else 'Catégorie désactivée.')


@pub_required
@require_POST
def product_delete(request, product_id):
    """Owner only; refused when the product has any history."""
    if request.membership.role != R.OWNER:
        raise Http404
    product = _product(request, product_id)
    try:
        cat.delete_product(pub_id=request.pub.pk, user=request.user,
                           product_id=product.pk)
    except (ValidationError, ValueError) as exc:
        _flash(request, errors=_errors(exc))
        return _back(request, product)
    _flash(request, notice=f'« {product.name} » a été supprimé.')
    return redirect('web:product_list')


@pub_required
def product_cleanup(request):
    """List of products that can be deleted (owner only)."""
    if request.membership.role != R.OWNER:
        raise Http404
    return render(request, 'web/catalog/cleanup.html', {
        'products': cat.unused_products(request.pub),
        'errors': request.session.pop('flash_errors', []),
        'notices': request.session.pop('flash_ok', []),
    })


@pub_required
@require_POST
def product_cleanup_delete(request):
    if request.membership.role != R.OWNER:
        raise Http404
    ids = []
    for raw in request.POST.getlist('product'):
        try:
            ids.append(UUID(raw))
        except (ValueError, AttributeError):
            continue
    if not ids:
        _flash(request, errors=['Cochez au moins un produit.'])
        return redirect('web:product_cleanup')
    done, skipped = cat.delete_products(
        pub_id=request.pub.pk, user=request.user, product_ids=ids)
    if done:
        _flash(request, notice=f'{len(done)} produit'
               f'{"s" if len(done) > 1 else ""} supprimé'
               f'{"s" if len(done) > 1 else ""}.')
    if skipped:
        _flash(request, errors=[f'{n} : {why}' for n, why in skipped][:6])
    return redirect('web:product_cleanup')

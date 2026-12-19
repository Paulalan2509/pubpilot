"""
Managing the catalogue: products, units, prices and categories.
Owner and manager only. Nothing is ever deleted: products, units and
categories are deactivated so old sales and stock history stay readable.
"""

from decimal import Decimal, InvalidOperation

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from accounts.models import PubMembership
from accounts.permissions import require_pub_roles
from core.audit import record_audit_event
from core.models import Notification, Pub
from core.notifications import notify_owners

from .models import (
    Category,
    Product,
    ProductPriceHistory,
    ProductUnit,
    Unit,
)

R = PubMembership.Role
MANAGERS = [R.OWNER, R.MANAGER]

# A price change bigger than this (either way) is told to the owner.
PRICE_ALERT_RATIO = Decimal('0.20')


def _require(pub_id, user):
    require_pub_roles(pub_id=pub_id, user=user, allowed_roles=MANAGERS)
    return Pub.objects.get(pk=pub_id)


def _number(value, label, *, minimum=Decimal('0'), places=2):
    try:
        number = Decimal(str(value).strip().replace(',', '.').replace(
            ' ', '').replace(' ', ''))
    except (InvalidOperation, ValueError):
        raise ValidationError(f'{label} : nombre invalide.')
    if not number.is_finite() or number < minimum:
        raise ValidationError(f'{label} : valeur invalide.')
    if number.as_tuple().exponent < -places:
        raise ValidationError(
            f'{label} : {places} décimale(s) au plus.')
    return number


def _text(value, label, *, required=False, max_length=200):
    value = (value or '').strip()
    if required and not value:
        raise ValidationError(f'{label} est obligatoire.')
    if len(value) > max_length:
        raise ValidationError(f'{label} est trop long.')
    return value


def _get_product(pub, product_id):
    try:
        return Product.objects.select_for_update().select_related(
            'category', 'stock_unit').get(pk=product_id, pub=pub)
    except (Product.DoesNotExist, ValueError, ValidationError):
        raise ValidationError('Produit introuvable.')


# ---------------------------------------------------------- categories

@transaction.atomic
def add_category(*, pub_id, user, name):
    pub = _require(pub_id, user)
    name = _text(name, 'Le nom de la catégorie', required=True,
                 max_length=100)
    if Category.objects.filter(pub=pub, name__iexact=name).exists():
        raise ValidationError('Cette catégorie existe déjà.')
    category = Category.objects.create(pub=pub, name=name)
    record_audit_event(pub=pub, actor=user, action='category.created',
                       obj=category, after={'name': name})
    return category


@transaction.atomic
def rename_category(*, pub_id, user, category_id, name):
    pub = _require(pub_id, user)
    category = Category.objects.select_for_update().filter(
        pk=category_id, pub=pub).first()
    if category is None:
        raise ValidationError('Catégorie introuvable.')
    name = _text(name, 'Le nom de la catégorie', required=True,
                 max_length=100)
    if Category.objects.filter(pub=pub, name__iexact=name).exclude(
            pk=category.pk).exists():
        raise ValidationError('Cette catégorie existe déjà.')
    before = category.name
    category.name = name
    category.save(update_fields=['name', 'updated_at'])
    record_audit_event(pub=pub, actor=user, action='category.renamed',
                       obj=category, before={'name': before},
                       after={'name': name})
    return category


@transaction.atomic
def set_category_active(*, pub_id, user, category_id, active):
    pub = _require(pub_id, user)
    category = Category.objects.select_for_update().filter(
        pk=category_id, pub=pub).first()
    if category is None:
        raise ValidationError('Catégorie introuvable.')
    active = bool(active)
    if category.is_active == active:
        return category
    if not active and Product.objects.filter(
            category=category, is_active=True).exists():
        raise ValidationError(
            'Cette catégorie contient encore des produits actifs. '
            'Désactivez-les ou changez leur catégorie.')
    category.is_active = active
    category.save(update_fields=['is_active', 'updated_at'])
    record_audit_event(
        pub=pub, actor=user,
        action='category.activated' if active else 'category.deactivated',
        obj=category)
    return category


# ------------------------------------------------------------ products

@transaction.atomic
def update_product(
    *, pub_id, user, product_id, name, category_id, description='',
    sku='', barcode='', reorder_level='', track_inventory=True,
):
    pub = _require(pub_id, user)
    product = _get_product(pub, product_id)

    name = _text(name, 'Le nom du produit', required=True)
    description = _text(description, 'La description', max_length=2000)
    sku = _text(sku, 'Le code', max_length=50)
    barcode = _text(barcode, 'Le code-barres', max_length=100)
    category = Category.objects.filter(pk=category_id, pub=pub).first()
    if category is None:
        raise ValidationError('Choisissez une catégorie.')
    if not category.is_active and category.pk != product.category_id:
        raise ValidationError('Cette catégorie est désactivée.')
    reorder = (
        _number(reorder_level, "Le seuil d'alerte", places=3)
        if str(reorder_level or '').strip() else None
    )

    others = Product.objects.filter(pub=pub).exclude(pk=product.pk)
    if others.filter(name__iexact=name).exists():
        raise ValidationError('Un produit porte déjà ce nom.')
    if sku and others.filter(sku=sku).exists():
        raise ValidationError('Ce code est déjà utilisé.')
    if barcode and others.filter(barcode=barcode).exists():
        raise ValidationError('Ce code-barres est déjà utilisé.')

    before = {
        'name': product.name, 'category': product.category.name,
        'sku': product.sku, 'barcode': product.barcode,
        'reorder_level': str(product.reorder_level),
        'track_inventory': product.track_inventory,
    }
    product.name = name
    product.category = category
    product.description = description
    product.sku = sku
    product.barcode = barcode
    product.reorder_level = reorder
    product.track_inventory = bool(track_inventory)
    product.save()
    after = {
        'name': name, 'category': category.name, 'sku': sku,
        'barcode': barcode, 'reorder_level': str(reorder),
        'track_inventory': product.track_inventory,
    }
    if before != after:
        record_audit_event(pub=pub, actor=user, action='product.updated',
                           obj=product, before=before, after=after)
    return product


@transaction.atomic
def set_product_active(*, pub_id, user, product_id, active, reason=''):
    pub = _require(pub_id, user)
    product = _get_product(pub, product_id)
    active = bool(active)
    if product.is_active == active:
        return product
    if not active:
        reason = _text(reason, 'Le motif', required=True, max_length=500)
        from sales.models import Sale
        if Sale.objects.filter(
                pub=pub, status=Sale.Status.OPEN,
                items__product_unit__product=product).exists():
            raise ValidationError(
                'Ce produit est sur une note ouverte. Terminez ou '
                'supprimez la note avant de le désactiver.')
    product.is_active = active
    product.save(update_fields=['is_active', 'updated_at'])
    record_audit_event(
        pub=pub, actor=user,
        action='product.activated' if active else 'product.deactivated',
        obj=product, reason=reason)
    return product


# --------------------------------------------------------------- units

@transaction.atomic
def add_product_unit(
    *, pub_id, user, product_id, unit_id, conversion_factor, price='0',
    is_sellable=True, is_purchasable=True,
):
    """Another way to sell or buy a product, e.g. a crate of 12 bottles."""
    pub = _require(pub_id, user)
    product = _get_product(pub, product_id)
    unit = Unit.objects.filter(pk=unit_id).first()
    if unit is None:
        raise ValidationError('Choisissez une unité.')
    if ProductUnit.objects.filter(product=product, unit=unit).exists():
        raise ValidationError('Cette unité existe déjà pour ce produit.')
    factor = _number(conversion_factor, 'Le contenu',
                     minimum=Decimal('0.001'), places=3)
    if not product.stock_unit.allows_decimal and factor != \
            factor.to_integral_value():
        raise ValidationError(
            'Le contenu doit être un nombre entier pour ce produit.')
    is_sellable, is_purchasable = bool(is_sellable), bool(is_purchasable)
    if not (is_sellable or is_purchasable):
        raise ValidationError(
            'Cette unité doit servir à vendre ou à acheter.')
    price = _number(price, 'Le prix de vente', places=2)
    if is_sellable and price < 1:
        raise ValidationError('Le prix de vente doit être au moins 1.')

    product_unit = ProductUnit.objects.create(
        product=product, unit=unit, conversion_factor=factor,
        current_price=price if is_sellable else Decimal('0'),
        is_sellable=is_sellable, is_purchasable=is_purchasable)
    if is_sellable:
        ProductPriceHistory.objects.create(
            product_unit=product_unit, price=price, reason='Prix initial',
            changed_by=user, effective_from=timezone.now())
    record_audit_event(
        pub=pub, actor=user, action='product_unit.created',
        obj=product_unit,
        after={'product': product.name, 'unit': unit.name_fr,
               'factor': str(factor), 'price': str(price)})
    return product_unit


@transaction.atomic
def update_product_unit(
    *, pub_id, user, product_unit_id, is_sellable, is_purchasable,
    is_active, make_default_sale=False, make_default_purchase=False,
):
    """
    Switch a unit on or off for selling and buying, and choose the
    defaults. The contents (conversion factor) never change: add a new
    unit instead, so past sales and deliveries keep their meaning.
    """
    pub = _require(pub_id, user)
    try:
        pu = (ProductUnit.objects.select_for_update()
              .select_related('product', 'unit')
              .get(pk=product_unit_id, product__pub=pub))
    except (ProductUnit.DoesNotExist, ValueError, ValidationError):
        raise ValidationError('Unité introuvable.')
    is_sellable, is_purchasable = bool(is_sellable), bool(is_purchasable)
    is_active = bool(is_active)
    if is_active and not (is_sellable or is_purchasable):
        raise ValidationError(
            'Cette unité doit servir à vendre ou à acheter.')

    if pu.is_default_sale_unit and not (is_active and is_sellable) \
            and not make_default_sale:
        raise ValidationError(
            "C'est l'unité de vente par défaut. Choisissez d'abord une "
            'autre unité de vente par défaut.')
    if pu.is_default_purchase_unit and not (is_active and is_purchasable) \
            and not make_default_purchase:
        raise ValidationError(
            "C'est l'unité d'achat par défaut. Choisissez d'abord une "
            "autre unité d'achat par défaut.")
    if make_default_sale and not (is_active and is_sellable):
        raise ValidationError(
            "Une unité de vente par défaut doit être active et vendable.")
    if make_default_purchase and not (is_active and is_purchasable):
        raise ValidationError(
            "Une unité d'achat par défaut doit être active et achetable.")
    if is_sellable and not pu.is_sellable and pu.current_price < 1:
        raise ValidationError(
            "Fixez d'abord un prix de vente avant de la rendre vendable.")

    before = {'sellable': pu.is_sellable, 'purchasable': pu.is_purchasable,
              'active': pu.is_active, 'default_sale': pu.is_default_sale_unit,
              'default_purchase': pu.is_default_purchase_unit}
    siblings = ProductUnit.objects.filter(product=pu.product)
    if make_default_sale:
        siblings.exclude(pk=pu.pk).update(is_default_sale_unit=False)
    if make_default_purchase:
        siblings.exclude(pk=pu.pk).update(is_default_purchase_unit=False)
    pu.is_sellable, pu.is_purchasable = is_sellable, is_purchasable
    pu.is_active = is_active
    if make_default_sale:
        pu.is_default_sale_unit = True
    if make_default_purchase:
        pu.is_default_purchase_unit = True
    pu.save()
    after = {'sellable': pu.is_sellable, 'purchasable': pu.is_purchasable,
             'active': pu.is_active, 'default_sale': pu.is_default_sale_unit,
             'default_purchase': pu.is_default_purchase_unit}
    if before != after:
        record_audit_event(pub=pub, actor=user, action='product_unit.updated',
                           obj=pu, before=before, after=after)
    return pu


# -------------------------------------------------------------- prices

@transaction.atomic
def change_price(*, pub_id, user, product_unit_id, new_price, reason):
    """
    A new selling price. Kept in the price history with who and why.
    Notes already open keep the price they were sold at. A change of
    more than 20% either way is told to the owner.
    """
    pub = _require(pub_id, user)
    try:
        pu = (ProductUnit.objects.select_for_update()
              .select_related('product', 'unit')
              .get(pk=product_unit_id, product__pub=pub))
    except (ProductUnit.DoesNotExist, ValueError, ValidationError):
        raise ValidationError('Unité introuvable.')
    if not pu.is_sellable:
        raise ValidationError("Cette unité n'est pas vendable.")
    new_price = _number(new_price, 'Le nouveau prix', minimum=Decimal('1'))
    reason = _text(reason, 'Le motif', required=True, max_length=255)
    old = Decimal(pu.current_price)
    if new_price == old:
        raise ValidationError("C'est déjà le prix actuel.")

    pu.current_price = new_price
    pu.save(update_fields=['current_price', 'updated_at'])
    entry = ProductPriceHistory.objects.create(
        product_unit=pu, price=new_price, reason=reason, changed_by=user,
        effective_from=timezone.now())
    record_audit_event(
        pub=pub, actor=user, action='product.price_changed', obj=pu,
        reason=reason, before={'price': str(old)},
        after={'price': str(new_price), 'product': pu.product.name,
               'unit': pu.unit.name_fr})

    big = old > 0 and abs(new_price - old) / old > PRICE_ALERT_RATIO
    membership_is_owner = PubMembership.objects.filter(
        pub=pub, user=user, role=R.OWNER, is_active=True).exists()
    if big and not membership_is_owner:
        notify_owners(
            pub=pub, kind=Notification.Kind.SENSITIVE_ACTION,
            title='Gros changement de prix',
            body=(f'{pu.product.name} ({pu.unit.name_fr}) : '
                  f'{old:,.0f} → {new_price:,.0f} par '
                  f'{user.get_username()}. Motif : {reason}'
                  ).replace(',', ' '),
            dedupe_key=f'price_change:{entry.pk}', obj=pu.product)
    return entry


# -------------------------------------------------------------- photos

MAX_PHOTO_BYTES = 8 * 1024 * 1024
PHOTO_SIDE = 640


@transaction.atomic
def set_product_image(*, pub_id, user, product_id, image):
    """
    A product photo. Checked as a real image, then shrunk to a small
    JPEG so the tablet stays fast, however big the camera picture is.
    """
    from io import BytesIO

    from django import forms
    from django.core.files.base import ContentFile
    from PIL import Image, ImageOps

    pub = _require(pub_id, user)
    product = _get_product(pub, product_id)
    if image is None:
        raise ValidationError('Choisissez une photo.')
    if image.size > MAX_PHOTO_BYTES:
        raise ValidationError('La photo est trop lourde (8 Mo au plus).')
    try:
        forms.ImageField().clean(image)
        image.seek(0)
        picture = ImageOps.exif_transpose(Image.open(image)).convert('RGB')
    except Exception:
        raise ValidationError("Ce fichier n'est pas une image valide.")
    picture.thumbnail((PHOTO_SIDE, PHOTO_SIDE))
    buffer = BytesIO()
    picture.save(buffer, format='JPEG', quality=82, optimize=True)

    old = product.image.name if product.image else ''
    product.image.save(f'{product.pk}.jpg', ContentFile(buffer.getvalue()),
                       save=False)
    product.save(update_fields=['image', 'updated_at'])
    if old and old != product.image.name:
        product.image.storage.delete(old)
    record_audit_event(pub=pub, actor=user, action='product.photo_changed',
                       obj=product, after={'file': product.image.name})
    return product


@transaction.atomic
def remove_product_image(*, pub_id, user, product_id):
    pub = _require(pub_id, user)
    product = _get_product(pub, product_id)
    if not product.image:
        return product
    old = product.image.name
    product.image = None
    product.save(update_fields=['image', 'updated_at'])
    product.image.storage.delete(old)
    record_audit_event(pub=pub, actor=user, action='product.photo_removed',
                       obj=product)
    return product


# ------------------------------------------------------------- deleting

# Rows that are deleted together with an unused product.
_GO_WITH_PRODUCT = ('StockBalance', 'ProductPriceHistory', 'ProductUnit')


def product_usage(product):
    """
    What stops a product from being deleted: a list of (label, count).
    Empty list = never sold, delivered, counted or reported. An opening
    stock entry and the price history do not count: they go with it.
    """
    from inventory.models import StockMovement
    used = []
    units = list(ProductUnit.objects.filter(product=product)
                 .values_list('pk', flat=True))
    for rel in Product._meta.related_objects:
        model = rel.related_model
        if model.__name__ in _GO_WITH_PRODUCT:
            continue
        qs = model._base_manager.filter(**{rel.field.name: product})
        if model is StockMovement:
            qs = qs.exclude(
                movement_type=StockMovement.MovementType.OPENING_STOCK)
        if qs.exists():
            used.append((model._meta.verbose_name_plural, qs.count()))
    for rel in ProductUnit._meta.related_objects:
        model = rel.related_model
        if model.__name__ in _GO_WITH_PRODUCT:
            continue
        qs = model._base_manager.filter(**{rel.field.name + '__in': units})
        if qs.exists():
            used.append((model._meta.verbose_name_plural, qs.count()))
    return used


def unused_products(pub):
    """Products that could be deleted now, for the cleanup screen."""
    products = Product.objects.filter(pub=pub).select_related(
        'category').order_by('category__name', 'name')
    return [p for p in products if not product_usage(p)]


@transaction.atomic
def delete_product(*, pub_id, user, product_id):
    """
    Owner only. Deletes a product that has no history. Anything that was
    ever sold, delivered, counted or reported must be deactivated instead.
    """
    require_pub_roles(pub_id=pub_id, user=user, allowed_roles=[R.OWNER])
    pub = Pub.objects.get(pk=pub_id)
    product = Product.objects.select_for_update().filter(
        pk=product_id, pub=pub).first()
    if product is None:
        raise ValidationError('Produit introuvable.')
    used = product_usage(product)
    if used:
        raise ValidationError(
            f'« {product.name} » a un historique ({used[0][1]} '
            f'{used[0][0]}). Désactivez-le plutôt que de le supprimer.')
    from inventory.models import StockBalance, StockMovement
    details = {'name': product.name, 'category': product.category.name,
               'units': product.units.count()}
    image = product.image.name if product.image else ''
    record_audit_event(pub=pub, actor=user, action='product.deleted',
                       obj=product, before=details)
    StockMovement.objects.filter(pub=pub, product=product).delete()
    StockBalance.objects.filter(pub=pub, product=product).delete()
    ProductPriceHistory.objects.filter(
        product_unit__product=product).delete()
    ProductUnit.objects.filter(product=product).delete()
    product.delete()
    if image:
        transaction.on_commit(lambda: _remove_file(image))
    return details


def _remove_file(name):
    from django.core.files.storage import default_storage
    try:
        default_storage.delete(name)
    except Exception:  # a missing file is not a reason to fail
        pass


def delete_products(*, pub_id, user, product_ids):
    """Delete several; returns (deleted names, [(name, reason)])."""
    require_pub_roles(pub_id=pub_id, user=user, allowed_roles=[R.OWNER])
    done, skipped = [], []
    for pid in product_ids:
        name = Product.objects.filter(pk=pid, pub_id=pub_id) \
            .values_list('name', flat=True).first() or 'Produit'
        try:
            done.append(delete_product(
                pub_id=pub_id, user=user, product_id=pid)['name'])
        except ValidationError as exc:
            skipped.append((name, ' '.join(exc.messages)))
    return done, skipped

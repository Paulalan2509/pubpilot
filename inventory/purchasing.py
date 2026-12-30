"""
Suppliers and deliveries, and the stock overview.

A delivery is a draft until a manager or the owner receives it. The
cashier may start a draft and list the goods that arrived, but only
managers set purchase costs and receive: receiving is what changes the
stock (see inventory.services.receive_delivery). A received delivery is
never edited; mistakes are corrected with a stock adjustment.
"""

from decimal import Decimal, InvalidOperation

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from accounts.models import PubMembership
from accounts.permissions import require_pub_roles
from catalog.models import Product, ProductUnit
from core.audit import record_audit_event
from core.models import Pub

from .models import Delivery, DeliveryItem, StockBalance, Supplier
from .services import receive_delivery

R = PubMembership.Role
MANAGERS = [R.OWNER, R.MANAGER]
DRAFTERS = [R.OWNER, R.MANAGER, R.CASHIER]

PAYMENT_METHODS = ('CASH', 'MTN_MOMO', 'ORANGE_MOMO')
PAYMENT_CHOICES = PAYMENT_METHODS + ('CREDIT', '')
SUPPLY_CATEGORY = 'Approvisionnement'


def _number(value, label, *, minimum=Decimal('0'), places=2):
    try:
        number = Decimal(str(value).strip().replace(',', '.').replace(
            ' ', '').replace(' ', ''))
    except (InvalidOperation, ValueError):
        raise ValidationError(f'{label} : nombre invalide.')
    if not number.is_finite() or number < minimum:
        raise ValidationError(f'{label} : valeur invalide.')
    if number.as_tuple().exponent < -places:
        raise ValidationError(f'{label} : {places} décimale(s) au plus.')
    return number


def _text(value, label, *, required=False, max_length=200):
    value = (value or '').strip()
    if required and not value:
        raise ValidationError(f'{label} est obligatoire.')
    if len(value) > max_length:
        raise ValidationError(f'{label} est trop long.')
    return value


# ------------------------------------------------------------ suppliers

@transaction.atomic
def create_supplier(*, pub_id, user, name, contact_person='',
                    phone_number='', notes=''):
    require_pub_roles(pub_id=pub_id, user=user, allowed_roles=MANAGERS)
    pub = Pub.objects.get(pk=pub_id)
    name = _text(name, 'Le nom du fournisseur', required=True)
    if Supplier.objects.filter(pub=pub, name__iexact=name).exists():
        raise ValidationError('Ce fournisseur existe déjà.')
    supplier = Supplier.objects.create(
        pub=pub, name=name, created_by=user,
        contact_person=_text(contact_person, 'Le contact', max_length=200),
        phone_number=_text(phone_number, 'Le téléphone', max_length=50),
        notes=_text(notes, 'Les notes', max_length=2000))
    record_audit_event(pub=pub, actor=user, action='supplier.created',
                       obj=supplier, after={'name': name})
    return supplier


def _supplier(pub, supplier_id):
    try:
        return Supplier.objects.select_for_update().get(
            pk=supplier_id, pub=pub)
    except (Supplier.DoesNotExist, ValueError, ValidationError):
        raise ValidationError('Fournisseur introuvable.')


@transaction.atomic
def update_supplier(*, pub_id, user, supplier_id, name, contact_person='',
                    phone_number='', notes=''):
    require_pub_roles(pub_id=pub_id, user=user, allowed_roles=MANAGERS)
    pub = Pub.objects.get(pk=pub_id)
    supplier = _supplier(pub, supplier_id)
    name = _text(name, 'Le nom du fournisseur', required=True)
    if Supplier.objects.filter(pub=pub, name__iexact=name).exclude(
            pk=supplier.pk).exists():
        raise ValidationError('Ce fournisseur existe déjà.')
    before = {'name': supplier.name, 'phone': supplier.phone_number}
    supplier.name = name
    supplier.contact_person = _text(contact_person, 'Le contact')
    supplier.phone_number = _text(phone_number, 'Le téléphone',
                                  max_length=50)
    supplier.notes = _text(notes, 'Les notes', max_length=2000)
    supplier.save()
    after = {'name': supplier.name, 'phone': supplier.phone_number}
    if before != after:
        record_audit_event(pub=pub, actor=user, action='supplier.updated',
                           obj=supplier, before=before, after=after)
    return supplier


@transaction.atomic
def set_supplier_active(*, pub_id, user, supplier_id, active):
    require_pub_roles(pub_id=pub_id, user=user, allowed_roles=MANAGERS)
    pub = Pub.objects.get(pk=pub_id)
    supplier = _supplier(pub, supplier_id)
    active = bool(active)
    if supplier.is_active == active:
        return supplier
    if not active and Delivery.objects.filter(
            supplier=supplier, status=Delivery.Status.DRAFT).exists():
        raise ValidationError(
            'Ce fournisseur a une livraison en brouillon. Terminez-la ou '
            'annulez-la avant de le désactiver.')
    supplier.is_active = active
    supplier.save(update_fields=['is_active', 'updated_at'])
    record_audit_event(
        pub=pub, actor=user,
        action='supplier.activated' if active else 'supplier.deactivated',
        obj=supplier)
    return supplier


# ----------------------------------------------------------- deliveries

def _draft(delivery_id, user, *, managers_only=False):
    """Lock a draft delivery the user may work on."""
    try:
        delivery = (Delivery.objects.select_for_update()
                    .select_related('supplier', 'pub').get(pk=delivery_id))
    except (Delivery.DoesNotExist, ValueError, ValidationError):
        raise ValidationError('Livraison introuvable.')
    membership = require_pub_roles(
        pub_id=delivery.pub_id, user=user,
        allowed_roles=MANAGERS if managers_only else DRAFTERS)
    if membership.role == R.CASHIER and delivery.created_by_id != user.pk:
        raise ValidationError('Cette livraison a été ouverte par un autre.')
    if delivery.status != Delivery.Status.DRAFT:
        raise ValidationError(
            "Cette livraison n'est plus un brouillon : elle ne peut plus "
            'être modifiée.')
    return delivery, membership


@transaction.atomic
def create_delivery(*, pub_id, user, supplier_id, reference='',
                    delivery_date=None, notes=''):
    require_pub_roles(pub_id=pub_id, user=user, allowed_roles=DRAFTERS)
    pub = Pub.objects.get(pk=pub_id)
    supplier = _supplier(pub, supplier_id)
    if not supplier.is_active:
        raise ValidationError('Ce fournisseur est désactivé.')
    reference = _text(reference, 'La référence', max_length=100)
    today = timezone.localdate()
    if delivery_date in (None, ''):
        delivery_date = today
    elif isinstance(delivery_date, str):
        try:
            delivery_date = timezone.datetime.fromisoformat(
                delivery_date).date()
        except ValueError:
            raise ValidationError('La date est invalide.')
    if delivery_date > today:
        raise ValidationError('La date ne peut pas être dans le futur.')
    delivery = Delivery.objects.create(
        pub=pub, supplier=supplier, reference=reference,
        delivery_date=delivery_date,
        notes=_text(notes, 'Les notes', max_length=2000), created_by=user)
    record_audit_event(
        pub=pub, actor=user, action='delivery.created', obj=delivery,
        after={'supplier': supplier.name, 'reference': reference,
               'date': str(delivery_date)})
    return delivery


@transaction.atomic
def add_delivery_item(*, delivery_id, user, product_unit_id, quantity,
                      unit_cost='0', selling_price=''):
    """
    One line of goods. Adding the same unit again adds to the quantity.
    A cashier lists quantities only: her cost entries are ignored.
    """
    delivery, membership = _draft(delivery_id, user)
    try:
        pu = (ProductUnit.objects.select_related('product', 'unit')
              .get(pk=product_unit_id, product__pub=delivery.pub))
    except (ProductUnit.DoesNotExist, ValueError, ValidationError):
        raise ValidationError('Choisissez un produit.')
    product = pu.product
    if not product.is_active or not pu.is_active:
        raise ValidationError(f'{product.name} est désactivé.')
    if not product.track_inventory:
        raise ValidationError(
            f"Le stock de {product.name} n'est pas suivi.")
    if not pu.is_purchasable:
        raise ValidationError(
            f'{product.name} : cette unité ne sert pas à acheter.')
    qty = _number(quantity, 'La quantité', minimum=Decimal('0.001'),
                  places=3)
    if not pu.unit.allows_decimal and qty != qty.to_integral_value():
        raise ValidationError('La quantité doit être un nombre entier.')
    manager = membership.role in MANAGERS
    cost = (_number(unit_cost or '0', "Le prix d'achat")
            if manager else Decimal('0'))

    price = _optional_price(selling_price) if manager else None

    item = DeliveryItem.objects.filter(
        delivery=delivery, product_unit=pu).first()
    if item is None:
        item = DeliveryItem.objects.create(
            delivery=delivery, product_unit=pu, quantity=qty,
            unit_cost=cost, selling_price=price)
    else:
        item.quantity += qty
        if manager and cost > 0:
            item.unit_cost = cost
        if price is not None:
            item.selling_price = price
        item.save(update_fields=['quantity', 'unit_cost', 'selling_price'])
    record_audit_event(
        pub=delivery.pub, actor=user, action='delivery.item_added',
        obj=delivery, after={'product': product.name, 'unit': pu.unit.name_fr,
                             'quantity': str(item.quantity)})
    return item


def _optional_price(value):
    if value is None or not str(value).strip():
        return None
    return _number(value, 'Le prix de vente')


def _item(delivery, item_id):
    try:
        return DeliveryItem.objects.select_for_update().select_related(
            'product_unit__product').get(pk=item_id, delivery=delivery)
    except (DeliveryItem.DoesNotExist, ValueError, ValidationError):
        raise ValidationError('Ligne introuvable.')


@transaction.atomic
def remove_delivery_item(*, delivery_id, user, item_id):
    delivery, _ = _draft(delivery_id, user)
    item = _item(delivery, item_id)
    name = item.product_unit.product.name
    item.delete()
    record_audit_event(pub=delivery.pub, actor=user,
                       action='delivery.item_removed', obj=delivery,
                       before={'product': name})


@transaction.atomic
def set_item_cost(*, delivery_id, user, item_id, unit_cost,
                  selling_price=None):
    """Managers only: the price paid per unit bought."""
    delivery, _ = _draft(delivery_id, user, managers_only=True)
    item = _item(delivery, item_id)
    cost = _number(unit_cost, "Le prix d'achat")
    before = item.unit_cost
    item.unit_cost = cost
    fields = ['unit_cost']
    if selling_price is not None:
        item.selling_price = _optional_price(selling_price)
        fields.append('selling_price')
    item.save(update_fields=fields)
    if before != cost:
        record_audit_event(
            pub=delivery.pub, actor=user, action='delivery.cost_set',
            obj=delivery,
            before={'cost': str(before)},
            after={'cost': str(cost),
                   'product': item.product_unit.product.name})
    return item


@transaction.atomic
def discard_delivery(*, delivery_id, user, reason):
    delivery, _ = _draft(delivery_id, user)
    reason = _text(reason, 'Le motif', required=True, max_length=500)
    delivery.status = Delivery.Status.CANCELLED
    delivery.save(update_fields=['status', 'updated_at'])
    record_audit_event(pub=delivery.pub, actor=user,
                       action='delivery.cancelled', obj=delivery,
                       reason=reason)
    return delivery


def delivery_total(delivery):
    return sum((i.quantity * i.unit_cost for i in delivery.items.all()),
               Decimal('0'))


@transaction.atomic
def receive(*, delivery_id, user, pay_method='', paid_amount=''):
    """
    Manager or owner. The goods are checked in, the stock and the average
    cost are updated, and if it was paid out of the drawer or by mobile
    money the matching expense ("Approvisionnement") is recorded too.
    "À crédit" is only noted: supplier debts are not tracked yet.
    """
    delivery, _ = _draft(delivery_id, user, managers_only=True)
    pay_method = (pay_method or '').strip()
    if pay_method not in PAYMENT_CHOICES:
        raise ValidationError('Mode de paiement invalide.')
    items = list(delivery.items.select_related('product_unit__product'))
    if not items:
        raise ValidationError("Ajoutez au moins un produit avant de réceptionner.")
    for item in items:
        if item.unit_cost <= 0:
            raise ValidationError(
                f"Renseignez le prix d'achat de "
                f'{item.product_unit.product.name}.')
    total = sum((i.quantity * i.unit_cost for i in items), Decimal('0'))

    amount = Decimal('0')
    if pay_method in PAYMENT_METHODS:
        amount = (_number(paid_amount, 'Le montant payé',
                          minimum=Decimal('1'))
                  if str(paid_amount or '').strip() else total)
        amount = amount.quantize(Decimal('0.01'))

    received = receive_delivery(delivery_id=delivery.pk, user=user)
    from .pricing import create_suggestions
    create_suggestions(delivery)

    if amount > 0:
        from finance.models import ExpenseCategory
        from finance.services import record_expense
        category, _ = ExpenseCategory.objects.get_or_create(
            pub=delivery.pub, name=SUPPLY_CATEGORY)
        if not category.is_active:
            category.is_active = True
            category.save(update_fields=['is_active'])
        record_expense(
            pub_id=delivery.pub_id, user=user, category_id=category.pk,
            source=pay_method, amount=str(amount),
            description=f'Livraison {delivery.supplier.name}',
            reference=(delivery.reference or
                       f'LIV-{delivery.delivery_date:%Y%m%d}'))
    record_audit_event(
        pub=delivery.pub, actor=user, action='delivery.payment_noted',
        obj=delivery,
        after={'method': pay_method or 'NONE', 'total': str(total),
               'paid': str(amount)})
    return received


# ---------------------------------------------------------------- stock

def stock_overview(*, pub_id, user):
    """Quantity, value and alerts per tracked product. Managers only."""
    require_pub_roles(pub_id=pub_id, user=user, allowed_roles=MANAGERS)
    balances = {b.product_id: b for b in
                StockBalance.objects.filter(pub_id=pub_id)}
    rows, value, low, zero = [], Decimal('0'), 0, 0
    products = (Product.objects.filter(
        pub_id=pub_id, is_active=True, track_inventory=True)
        .select_related('category', 'stock_unit')
        .order_by('category__name', 'name'))
    for p in products:
        b = balances.get(p.pk)
        qty = b.quantity if b else Decimal('0')
        cost = b.average_unit_cost if b else Decimal('0')
        line = qty * cost
        if qty <= 0:
            status = 'ZERO'
            zero += 1
        elif p.reorder_level is not None and qty <= p.reorder_level:
            status = 'LOW'
            low += 1
        else:
            status = 'OK'
        value += max(line, Decimal('0'))
        rows.append({'product': p, 'quantity': qty, 'cost': cost,
                     'value': line, 'status': status})
    return {'rows': rows, 'value': value, 'low': low, 'zero': zero,
            'count': len(rows)}

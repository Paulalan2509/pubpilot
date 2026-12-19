"""
Getting a pub ready to trade: its identity and look, its first products
and its team. Owner actions, each checked and audited here.
"""

import re
from decimal import Decimal, InvalidOperation

from django.contrib.auth import get_user_model
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from accounts.models import PubMembership
from accounts.permissions import require_pub_roles
from catalog.models import (
    Category,
    Product,
    ProductPriceHistory,
    ProductUnit,
    Unit,
)
from inventory.models import StockBalance, StockMovement

from .audit import record_audit_event
from .models import Pub

R = PubMembership.Role
HEX = re.compile(r'^#[0-9a-fA-F]{6}$')
DEFAULT_ACCENT, DEFAULT_DARK = '#f0b429', '#2a1220'


# ------------------------------------------------------------ colours

def _channel(value):
    value /= 255
    return value / 12.92 if value <= 0.03928 else ((value + 0.055) / 1.055) ** 2.4


def luminance(hex_colour):
    r, g, b = (int(hex_colour[i:i + 2], 16) for i in (1, 3, 5))
    return 0.2126 * _channel(r) + 0.7152 * _channel(g) + 0.0722 * _channel(b)


def contrast(a, b):
    hi, lo = sorted((luminance(a), luminance(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def ink_for(hex_colour):
    """Black or white text, whichever reads better on this colour."""
    return '#1b1200' if contrast(hex_colour, '#1b1200') >= contrast(
        hex_colour, '#ffffff') else '#ffffff'


def safe_hex(value, fallback):
    return value if isinstance(value, str) and HEX.match(value) else fallback


# ------------------------------------------------------------ profile

@transaction.atomic
def set_theme(*, pub_id, user, theme):
    """The owner picks the look of the whole pub."""
    require_pub_roles(pub_id=pub_id, user=user, allowed_roles=[R.OWNER])
    if theme not in Pub.Theme.values:
        raise ValidationError("Ce thème n'existe pas.")
    pub = Pub.objects.select_for_update().get(pk=pub_id)
    before = pub.theme
    if before == theme:
        return pub
    pub.theme = theme
    pub.save(update_fields=['theme'])
    record_audit_event(
        pub=pub, actor=user, action='pub.theme_changed', obj=pub,
        before={'theme': before}, after={'theme': theme})
    return pub


@transaction.atomic
def update_pub_profile(
    *, pub_id, user, name, address='', phone_number='',
    brand_accent=DEFAULT_ACCENT, brand_dark=DEFAULT_DARK,
):
    require_pub_roles(pub_id=pub_id, user=user, allowed_roles=[R.OWNER])
    pub = Pub.objects.select_for_update().get(pk=pub_id)

    name = (name or '').strip()
    if not name:
        raise ValidationError("Le nom du pub est obligatoire.")
    if len(name) > 200:
        raise ValidationError('Le nom du pub est trop long.')
    phone_number = (phone_number or '').strip()
    if len(phone_number) > 20:
        raise ValidationError('Le numéro de téléphone est trop long.')

    accent = (brand_accent or '').strip().lower()
    dark = (brand_dark or '').strip().lower()
    if not HEX.match(accent) or not HEX.match(dark):
        raise ValidationError('Les couleurs doivent être au format #rrggbb.')
    if luminance(dark) > 0.2:
        raise ValidationError(
            'La couleur du menu est trop claire : choisissez une teinte '
            'foncée pour que le texte reste lisible.')
    if contrast(accent, dark) < 3:
        raise ValidationError(
            "La couleur d'accent ne ressort pas assez sur la couleur du "
            "menu : choisissez-en une plus contrastée.")

    before = {'name': pub.name, 'address': pub.address,
              'phone_number': pub.phone_number,
              'brand_accent': pub.brand_accent,
              'brand_dark': pub.brand_dark}
    pub.name, pub.address = name, (address or '').strip()
    pub.phone_number = phone_number
    pub.brand_accent, pub.brand_dark = accent, dark
    pub.save()
    record_audit_event(
        pub=pub, actor=user, action='pub.profile_updated', obj=pub,
        before=before,
        after={'name': pub.name, 'address': pub.address,
               'phone_number': pub.phone_number,
               'brand_accent': accent, 'brand_dark': dark},
    )
    return pub


# ----------------------------------------------------------- products

def _decimal(value, label, *, minimum=Decimal('0')):
    try:
        number = Decimal(str(value).strip().replace(',', '.') or '0')
    except (InvalidOperation, ValueError):
        raise ValidationError(f'{label} : nombre invalide.')
    if not number.is_finite() or number < minimum:
        raise ValidationError(f'{label} : valeur invalide.')
    return number


@transaction.atomic
def quick_add_product(
    *, pub_id, user, name, category_name, price, unit_id=None,
    opening_stock='0', cost_price='0', reorder_level='',
):
    """
    One product, sold one by one at one price, with optional opening
    stock. Bigger set-ups (crates, glasses) come with the catalogue
    screens; this gets a pub selling in minutes.
    """
    require_pub_roles(
        pub_id=pub_id, user=user, allowed_roles=[R.OWNER, R.MANAGER])
    pub = Pub.objects.get(pk=pub_id)

    name = (name or '').strip()
    category_name = (category_name or '').strip()
    if not name or len(name) > 200:
        raise ValidationError('Le nom du produit est obligatoire.')
    if not category_name or len(category_name) > 100:
        raise ValidationError('La catégorie est obligatoire.')
    price = _decimal(price, 'Prix de vente', minimum=Decimal('1'))
    stock = _decimal(opening_stock, 'Stock initial')
    cost = _decimal(cost_price, "Prix d'achat")
    reorder = (
        _decimal(reorder_level, "Seuil d'alerte")
        if str(reorder_level or '').strip() else None
    )

    if Product.objects.filter(pub=pub, name__iexact=name).exists():
        raise ValidationError('Ce produit existe déjà.')

    unit = (
        Unit.objects.filter(pk=unit_id).first() if unit_id
        else Unit.objects.order_by('name_fr').first()
    )
    if unit is None:
        raise ValidationError(
            "Aucune unité n'est définie. Créez-en une dans l'administration.")
    if stock and not unit.allows_decimal and stock != stock.to_integral_value():
        raise ValidationError('Stock initial : un nombre entier est attendu.')

    category = Category.objects.filter(
        pub=pub, name__iexact=category_name).first()
    if category is None:
        category = Category.objects.create(pub=pub, name=category_name)

    product = Product.objects.create(
        pub=pub, category=category, name=name, stock_unit=unit,
        reorder_level=reorder, created_by=user,
    )
    product_unit = ProductUnit.objects.create(
        product=product, unit=unit, conversion_factor=Decimal('1'),
        current_price=price, is_sellable=True, is_purchasable=True,
        is_default_sale_unit=True, is_default_purchase_unit=True,
    )
    ProductPriceHistory.objects.create(
        product_unit=product_unit, price=price, reason='Prix initial',
        changed_by=user, effective_from=timezone.now(),
    )
    StockBalance.objects.create(
        pub=pub, product=product, quantity=stock, average_unit_cost=cost)
    if stock > 0:
        StockMovement.objects.create(
            pub=pub, product=product,
            movement_type=StockMovement.MovementType.OPENING_STOCK,
            quantity_delta=stock, unit_cost=cost, reference='Stock initial',
            created_by=user,
        )

    record_audit_event(
        pub=pub, actor=user, action='product.created', obj=product,
        after={'name': name, 'category': category.name,
               'price': price, 'opening_stock': stock},
    )
    return product


# --------------------------------------------------------------- team

@transaction.atomic
def add_team_member(*, pub_id, user, username, role, password, first_name=''):
    """
    The owner creates a login for a manager or an employee. Existing
    accounts are never attached, so nobody can be taken from another pub.
    """
    require_pub_roles(pub_id=pub_id, user=user, allowed_roles=[R.OWNER])
    pub = Pub.objects.get(pk=pub_id)
    User = get_user_model()

    username = (username or '').strip()
    if not re.match(r'^[\w.@+-]{3,150}$', username):
        raise ValidationError(
            "Identifiant : 3 caractères minimum, sans espaces.")
    if role not in (R.MANAGER, R.CASHIER, R.EMPLOYEE):
        raise ValidationError(
            'Choisissez Gérant, Caissier(ère) ou Serveur(se).')
    if User.objects.filter(username__iexact=username).exists():
        raise ValidationError('Cet identifiant est déjà pris.')
    try:
        validate_password(password)
    except ValidationError as exc:
        raise ValidationError(list(exc.messages))

    member = User(username=username, first_name=(first_name or '').strip()[:150])
    member.set_password(password)
    member.save()
    membership = PubMembership.objects.create(
        pub=pub, user=member, role=role, created_by=user)
    record_audit_event(
        pub=pub, actor=user, action='member.added', obj=membership,
        after={'username': username, 'role': role},
    )
    return membership


@transaction.atomic
def set_member_active(*, pub_id, user, membership_id, active):
    """Stop (or restore) a member's access. The owner cannot lock out themselves."""
    require_pub_roles(pub_id=pub_id, user=user, allowed_roles=[R.OWNER])
    membership = PubMembership.objects.select_for_update().filter(
        pk=membership_id, pub_id=pub_id).first()
    if membership is None:
        raise ValidationError('Membre introuvable.')
    if membership.user_id == user.pk:
        raise ValidationError('Vous ne pouvez pas retirer votre propre accès.')
    if membership.role == R.OWNER:
        raise ValidationError("L'accès d'un administrateur ne peut pas être retiré ici.")
    before = membership.is_active
    membership.is_active = bool(active)
    membership.save(update_fields=['is_active'])
    record_audit_event(
        pub=membership.pub, actor=user, action='member.access_changed',
        obj=membership, before={'is_active': before},
        after={'is_active': membership.is_active},
    )
    return membership


# ----------------------------------------------------------- progress

def setup_progress(pub):
    """The first-steps checklist, worked out from the data each time."""
    sellable = ProductUnit.objects.filter(
        product__pub=pub, product__is_active=True, is_active=True,
        is_sellable=True, current_price__gt=0).exists()
    team = PubMembership.objects.filter(pub=pub, is_active=True).count() > 1
    branded = (pub.brand_accent, pub.brand_dark) != (
        DEFAULT_ACCENT, DEFAULT_DARK)
    return [
        {'key': 'products', 'label': 'Ajouter vos produits et leurs prix',
         'done': sellable},
        {'key': 'team', 'label': 'Ajouter votre équipe', 'done': team},
        {'key': 'brand', 'label': 'Choisir les couleurs de votre pub',
         'done': branded},
    ]

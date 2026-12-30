"""
Selling-price suggestions that come with a received delivery.

A manager may note, on a delivery line, the price per unit of sale
(a bottle, say) he plans to sell that batch at. When the delivery is
received, a price that differs from today's becomes a suggestion. The
owner or a manager applies or ignores it; the app never changes a
price on its own.
"""

from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from accounts.models import PubMembership
from accounts.permissions import require_pub_roles
from catalog import services as catalog_services
from catalog.models import ProductUnit
from core.audit import record_audit_event

from .models import PriceSuggestion, StockBalance

R = PubMembership.Role
MANAGERS = [R.OWNER, R.MANAGER]


def sale_unit_for(product):
    """The unit the product is normally sold in, or None."""
    units = [u for u in product.units.all()
             if u.is_sellable and u.is_active]
    for u in units:
        if u.is_default_sale_unit:
            return u
    return units[0] if units else None


def create_suggestions(delivery):
    """Called once a delivery is received. Returns how many were made."""
    made = 0
    for item in delivery.items.select_related(
            'product_unit__product').prefetch_related(
            'product_unit__product__units'):
        if item.selling_price is None:
            continue
        product = item.product_unit.product
        unit = sale_unit_for(product)
        if unit is None or Decimal(unit.current_price) == item.selling_price:
            continue
        balance = StockBalance.objects.filter(
            pub=delivery.pub, product=product).first()
        cost = ((balance.average_unit_cost if balance else Decimal('0'))
                * unit.conversion_factor).quantize(Decimal('0.01'))
        # A newer batch replaces an older suggestion still waiting.
        PriceSuggestion.objects.filter(
            sale_unit=unit, status=PriceSuggestion.Status.PENDING,
        ).update(status=PriceSuggestion.Status.DISMISSED,
                 decided_at=timezone.now())
        PriceSuggestion.objects.create(
            pub=delivery.pub, delivery_item=item, sale_unit=unit,
            old_price=unit.current_price, new_price=item.selling_price,
            unit_cost=cost)
        made += 1
    return made


def pending_suggestions(pub):
    return (PriceSuggestion.objects
            .filter(pub=pub, status=PriceSuggestion.Status.PENDING)
            .select_related('sale_unit__product', 'sale_unit__unit',
                            'delivery_item__delivery'))


def _get(pub_id, user, suggestion_id):
    require_pub_roles(pub_id=pub_id, user=user, allowed_roles=MANAGERS)
    try:
        s = (PriceSuggestion.objects.select_for_update()
             .select_related('sale_unit__product', 'sale_unit__unit')
             .get(pk=suggestion_id, pub_id=pub_id))
    except (PriceSuggestion.DoesNotExist, ValueError, ValidationError):
        raise ValidationError('Suggestion introuvable.')
    if s.status != PriceSuggestion.Status.PENDING:
        raise ValidationError('Cette suggestion est déjà traitée.')
    return s


@transaction.atomic
def apply_suggestion(*, pub_id, user, suggestion_id):
    s = _get(pub_id, user, suggestion_id)
    if Decimal(s.sale_unit.current_price) != s.new_price:
        catalog_services.change_price(
            pub_id=pub_id, user=user, product_unit_id=s.sale_unit_id,
            new_price=str(s.new_price),
            reason=f'Suggéré à la livraison du '
                   f'{s.delivery_item.delivery.delivery_date:%d/%m/%Y}')
    s.status = PriceSuggestion.Status.APPLIED
    s.decided_by = user
    s.decided_at = timezone.now()
    s.save(update_fields=['status', 'decided_by', 'decided_at'])
    return s


@transaction.atomic
def dismiss_suggestion(*, pub_id, user, suggestion_id):
    s = _get(pub_id, user, suggestion_id)
    s.status = PriceSuggestion.Status.DISMISSED
    s.decided_by = user
    s.decided_at = timezone.now()
    s.save(update_fields=['status', 'decided_by', 'decided_at'])
    record_audit_event(
        pub=s.sale_unit.product.pub, actor=user,
        action='price_suggestion.dismissed', obj=s,
        after={'product': s.sale_unit.product.name})
    return s

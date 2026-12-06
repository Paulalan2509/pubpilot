from django.db import transaction

from core.models import Notification, PubSetting
from core.notifications import notify_owners

from .models import StockBalance, StockMovement


def check_low_stock(pub, product_ids=None):
    """
    Alert the owner when a product is at or below its reorder level.
    Only one alert per drop: no repeat until the product has been
    restocked (any stock increase) and drops again.
    """
    setting = PubSetting.objects.filter(pub=pub).first()
    if setting is not None and not setting.low_stock_alert_enabled:
        return []

    sent = []
    balances = StockBalance.objects.filter(
        pub=pub, product__reorder_level__isnull=False,
        product__is_active=True, product__track_inventory=True,
    ).select_related('product')
    if product_ids is not None:
        balances = balances.filter(product_id__in=list(product_ids))

    for balance in balances:
        product = balance.product
        if balance.quantity > product.reorder_level:
            continue

        last = Notification.objects.filter(
            pub=pub, kind=Notification.Kind.LOW_STOCK,
            object_id=str(product.pk),
        ).order_by('-created_at').first()

        if last is not None and not StockMovement.objects.filter(
            pub=pub, product=product, quantity_delta__gt=0,
            created_at__gt=last.created_at,
        ).exists():
            continue

        key = f'low_stock:{product.pk}:{last.pk if last else "first"}'
        with transaction.atomic():
            sent += notify_owners(
                pub=pub, kind=Notification.Kind.LOW_STOCK,
                title=f'Stock bas : {product.name}',
                body=f'{balance.quantity} en stock '
                     f'(seuil {product.reorder_level}).',
                dedupe_key=key, obj=product,
            )
    return sent

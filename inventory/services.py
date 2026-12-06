from decimal import Decimal, ROUND_HALF_UP
from uuid import uuid5, NAMESPACE_URL
from uuid import uuid4

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from .models import (
    Delivery,
    DeliveryItem,
    StockBalance,
    StockMovement,
    StockCount,
    StockCountItem,
    StockIncident,
    StockAdjustment,
    StockAdjustmentItem,
)

from accounts.models import PubMembership
from accounts.permissions import (
    require_active_pub_member as _require_active_pub_member,
    require_pub_roles as _require_pub_roles,
)
from core.audit import record_audit_event
from core.models import Notification
from core.notifications import notify_owners
from .alerts import check_low_stock


from catalog.models import Product
from core.models import Pub



@transaction.atomic
def receive_delivery(*, delivery_id, user):
    """
    Receive a complete stock delivery.

    This operation:
    1. Locks the delivery against simultaneous receiving.
    2. Checks that the delivery is still a draft.
    3. Validates all delivery items.
    4. Converts purchase quantities into stock base units.
    5. Creates stock movements.
    6. Updates stock balances and weighted-average costs.
    7. Marks the delivery as received.

    All operations succeed together or are rolled back together.
    """

    # Lock the delivery so it cannot be received twice
    # by two simultaneous requests.
    try:
        delivery = (
            Delivery.objects
            .select_for_update()
            .select_related('pub', 'supplier')
            .get(pk=delivery_id)
        )
    except Delivery.DoesNotExist:
        raise ValidationError('Delivery not found.')

    _require_pub_roles(
        pub_id=delivery.pub_id,
        user=user,
        allowed_roles=[
            PubMembership.Role.OWNER,
            PubMembership.Role.MANAGER,
        ],
    )

    if delivery.status != Delivery.Status.DRAFT:
        raise ValidationError(
            'Only draft deliveries can be received.'
        )

    # Retrieve all items in a consistent order.
    items = list(
        DeliveryItem.objects
        .filter(delivery=delivery)
        .select_related('product_unit__product')
        .order_by(
            'product_unit__product_id',
            'product_unit_id'
        )
    )

    if not items:
        raise ValidationError(
            'Cannot receive a delivery without products.'
        )

    # Validate every item before changing stock.
    prepared_items = []

    for item in items:
        product_unit = item.product_unit
        product = product_unit.product

        if product.pub_id != delivery.pub_id:
            raise ValidationError(
                f'{product.name} does not belong to this pub.'
            )

        if not product.track_inventory:
            raise ValidationError(
                f'Inventory tracking is disabled for {product.name}.'
            )

        if not product_unit.is_purchasable:
            raise ValidationError(
                f'{product.name}: this unit is not enabled for purchasing.'
            )

        conversion_factor = Decimal(
            product_unit.conversion_factor
        )

        if conversion_factor <= 0:
            raise ValidationError(
                f'{product.name}: invalid purchase conversion factor.'
            )

        # Convert purchased quantity into the product's
        # base stock unit.
        stock_quantity = (
            item.quantity * conversion_factor
        )

        # Convert purchase cost into cost per base stock unit.
        stock_unit_cost = (
            item.unit_cost / conversion_factor
        ).quantize(
            Decimal('0.01'),
            rounding=ROUND_HALF_UP
        )

        if stock_quantity <= 0:
            raise ValidationError(
                f'{product.name}: received quantity must be positive.'
            )

        # One permanent receipt movement per delivery item.
        movement_key = uuid5(
            NAMESPACE_URL,
            f'pubpilot:delivery-item:{item.pk}:purchase-receipt'
        )

        if StockMovement.objects.filter(
            idempotency_key=movement_key
        ).exists():
            raise ValidationError(
                f'{product.name}: this delivery item has already '
                'generated a stock movement.'
            )

        prepared_items.append({
            'item': item,
            'product': product,
            'stock_quantity': stock_quantity,
            'stock_unit_cost': stock_unit_cost,
            'movement_key': movement_key,
        })

    # Process each validated delivery item.
    for prepared in prepared_items:

        item = prepared['item']
        product = prepared['product']
        stock_quantity = prepared['stock_quantity']
        stock_unit_cost = prepared['stock_unit_cost']
        movement_key = prepared['movement_key']

        # Create a balance if this is the first stock receipt
        # for this product.
        balance, _ = StockBalance.objects.get_or_create(
            pub=delivery.pub,
            product=product,
            defaults={
                'quantity': Decimal('0'),
                'average_unit_cost': Decimal('0'),
            }
        )

        # Lock the balance before calculating its new value.
        balance = (
            StockBalance.objects
            .select_for_update()
            .get(pk=balance.pk)
        )

        old_quantity = balance.quantity
        old_average_cost = balance.average_unit_cost

        new_quantity = old_quantity + stock_quantity

        if old_quantity > 0:
            old_stock_value = (
                old_quantity * old_average_cost
            )

            incoming_stock_value = (
                stock_quantity * stock_unit_cost
            )

            new_average_cost = (
                (old_stock_value + incoming_stock_value)
                / new_quantity
            ).quantize(
                Decimal('0.01'),
                rounding=ROUND_HALF_UP
            )

        else:
            new_average_cost = stock_unit_cost

        # Record the permanent stock movement.
        StockMovement.objects.create(
            pub=delivery.pub,
            product=product,
            movement_type=StockMovement.MovementType.PURCHASE_RECEIPT,
            quantity_delta=stock_quantity,
            unit_cost=stock_unit_cost,
            delivery=delivery,
            delivery_item=item,
            reference=delivery.reference,
            notes=f'Stock received from {delivery.supplier.name}.',
            idempotency_key=movement_key,
            created_by=user,
        )

        # Update the current stock balance.
        balance.quantity = new_quantity
        balance.average_unit_cost = new_average_cost

        balance.save(
            update_fields=[
                'quantity',
                'average_unit_cost',
                'updated_at',
            ]
        )

    # Mark the delivery received only after all items succeed.
    delivery.status = Delivery.Status.RECEIVED
    delivery.received_by = user
    delivery.received_at = timezone.now()

    delivery.save(
        update_fields=[
            'status',
            'received_by',
            'received_at',
            'updated_at',
        ]
    )

    record_audit_event(
        pub=delivery.pub,
        actor=user,
        action='delivery.received',
        obj=delivery,
        reason=delivery.reference,
        before={'status': Delivery.Status.DRAFT},
        after={
            'status': Delivery.Status.RECEIVED,
            'items': len(prepared_items),
        },
    )

    return delivery


@transaction.atomic
def create_stock_count(*, pub_id, user, reference='', notes=''):
    """
    Create a physical stock count and capture the current
    system quantity for every active inventory-tracked product.

    This does not change stock.
    """

    try:
        pub = Pub.objects.get(pk=pub_id, is_active=True)
    except Pub.DoesNotExist:
        raise ValidationError('Active pub not found.')

    _require_pub_roles(
        pub_id=pub.pk,
        user=user,
        allowed_roles=[
            PubMembership.Role.OWNER,
            PubMembership.Role.MANAGER,
        ],
    )

    products = list(
        Product.objects
        .filter(
            pub=pub,
            is_active=True,
            track_inventory=True
        )
        .order_by('name')
    )

    if not products:
        raise ValidationError(
            'There are no active inventory-tracked products.'
        )

    # Lock existing balances while capturing the snapshot.
    balances = {
        balance.product_id: balance
        for balance in (
            StockBalance.objects
            .select_for_update()
            .filter(
                pub=pub,
                product__in=products
            )
        )
    }

    stock_count = StockCount.objects.create(
        pub=pub,
        reference=reference,
        notes=notes,
        created_by=user,
    )

    count_items = []

    for product in products:
        balance = balances.get(product.pk)

        expected_quantity = (
            balance.quantity
            if balance is not None
            else Decimal('0')
        )

        count_items.append(
            StockCountItem(
                stock_count=stock_count,
                product=product,
                expected_quantity=expected_quantity,
            )
        )

    StockCountItem.objects.bulk_create(count_items)

    return stock_count


@transaction.atomic
def record_counted_quantity(
    *,
    stock_count_id,
    item_id,
    quantity,
    user
):
    """
    Record the physical quantity counted for one product.
    Only draft stock counts can be edited.
    """

    try:
        stock_count = (
            StockCount.objects
            .select_for_update()
            .get(pk=stock_count_id)
        )
    except StockCount.DoesNotExist:
        raise ValidationError('Stock count not found.')

    _require_active_pub_member(
        pub_id=stock_count.pub_id,
        user=user,
    )

    if stock_count.status not in [
        StockCount.Status.DRAFT,
        StockCount.Status.RETURNED,
    ]:
        raise ValidationError(
            'Only draft stock counts can be edited.'
        )

    try:
        item = StockCountItem.objects.get(
            pk=item_id,
            stock_count=stock_count
        )
    except StockCountItem.DoesNotExist:
        raise ValidationError(
            'Stock count item not found.'
        )

    try:
        counted_quantity = Decimal(str(quantity))
    except Exception:
        raise ValidationError(
            'Enter a valid physical stock quantity.'
        )

    if not counted_quantity.is_finite() or counted_quantity < 0:
        raise ValidationError(
            'Counted quantity cannot be negative or invalid.'
        )

    if counted_quantity.as_tuple().exponent < -3:
        raise ValidationError(
            'Counted quantity cannot have more than 3 decimal places.'
        )

    item.counted_quantity = counted_quantity
    item.counted_by = user
    item.counted_at = timezone.now()

    item.save(
        update_fields=[
            'counted_quantity',
            'counted_by',
            'counted_at',
        ]
    )

    return item


@transaction.atomic
def submit_stock_count(*, stock_count_id, user):
    """
    Submit a completed physical stock count for review.

    This does not approve the count or change stock.
    """

    try:
        stock_count = (
            StockCount.objects
            .select_for_update()
            .get(pk=stock_count_id)
        )
    except StockCount.DoesNotExist:
        raise ValidationError('Stock count not found.')

    _require_pub_roles(
        pub_id=stock_count.pub_id,
        user=user,
        allowed_roles=[
            PubMembership.Role.OWNER,
            PubMembership.Role.MANAGER,
        ],
    )


    if stock_count.status not in [
        StockCount.Status.DRAFT,
        StockCount.Status.RETURNED,
    ]:
        raise ValidationError(
            'Only draft stock counts can be submitted.'
        )

    items = list(
        stock_count.items.all()
    )

    if not items:
        raise ValidationError(
            'Cannot submit an empty stock count.'
        )

    uncounted_products = [
        item.product.name
        for item in items
        if item.counted_quantity is None
    ]

    if uncounted_products:
        raise ValidationError(
            'Some products have not been counted: '
            + ', '.join(uncounted_products)
        )

    stock_count.status = StockCount.Status.SUBMITTED
    stock_count.submitted_by = user
    stock_count.submitted_at = timezone.now()

    # Clear the previous review when a returned count is resubmitted.
    stock_count.reviewed_by = None
    stock_count.reviewed_at = None
    stock_count.review_notes = ''

    stock_count.save(
        update_fields=[
            'status',
            'submitted_by',
            'submitted_at',
            'reviewed_by',
            'reviewed_at',
            'review_notes',
            'updated_at',
        ]
    )

    notify_owners(
        pub=stock_count.pub, kind=Notification.Kind.APPROVAL_NEEDED,
        title='Inventaire à approuver',
        body=f'Soumis par {user.get_username()}.',
        dedupe_key=f'count_submitted:{stock_count.pk}:'
                   f'{stock_count.submitted_at.isoformat()}',
        obj=stock_count,
    )

    return stock_count


@transaction.atomic
def approve_stock_count(*, stock_count_id, user):
    """
    Approve a submitted stock count.

    Only an active pub owner can approve.
    The submitter cannot approve their own count.

    Stock adjustments, movements and approval status
    are committed together in one transaction.
    """

    try:
        stock_count = (
            StockCount.objects
            .select_for_update(of=("self",))
            .select_related('pub', 'submitted_by')
            .get(pk=stock_count_id)
        )
    except StockCount.DoesNotExist:
        raise ValidationError('Stock count not found.')

    if stock_count.status != StockCount.Status.SUBMITTED:
        raise ValidationError(
            'Only submitted stock counts can be approved.'
        )

    # Verify that the approving user is an active owner
    # of this particular pub.
    is_active_owner = PubMembership.objects.filter(
        pub=stock_count.pub,
        user=user,
        role=PubMembership.Role.OWNER,
        is_active=True,
    ).exists()

    if not is_active_owner:
        raise ValidationError(
            'Only the active pub owner can approve this stock count.'
        )

    # Prevent self-approval.
    if stock_count.submitted_by_id == user.pk:
        raise ValidationError(
            'You cannot approve a stock count that you submitted.'
        )

    items = list(
        stock_count.items
        .select_related('product')
        .order_by('product_id')
    )

    if not items:
        raise ValidationError('This stock count contains no items.')

    for item in items:
        if item.counted_quantity is None:
            raise ValidationError(
                f'{item.product.name} has not been physically counted.'
            )

    # Check all balances before making any changes.
    prepared_adjustments = []

    for item in items:

        product = item.product

        balance, _ = StockBalance.objects.get_or_create(
            pub=stock_count.pub,
            product=product,
            defaults={
                'quantity': Decimal('0'),
                'average_unit_cost': Decimal('0'),
            }
        )

        balance = (
            StockBalance.objects
            .select_for_update()
            .get(pk=balance.pk)
        )

        # Do not apply an old physical count to a balance
        # that has changed since the count was prepared.
        if balance.quantity != item.expected_quantity:
            raise ValidationError(
                f'{product.name}: the recorded stock has changed '
                'since this count was prepared. Please perform '
                'a new stock count before approval.'
            )

        variance = (
            item.counted_quantity - item.expected_quantity
        )

        new_quantity = (
            balance.quantity + variance
        )

        if new_quantity < 0:
            raise ValidationError(
                f'{product.name}: the adjustment would create '
                'negative stock.'
            )

        prepared_adjustments.append({
            'item': item,
            'balance': balance,
            'variance': variance,
            'new_quantity': new_quantity,
        })

    # Apply the adjustments after all items pass validation.
    for prepared in prepared_adjustments:

        item = prepared['item']
        balance = prepared['balance']
        variance = prepared['variance']

        # No movement is needed when the count matches.
        if variance == 0:
            continue

        movement_key = uuid5(
            NAMESPACE_URL,
            f'pubpilot:stock-count-item:{item.pk}:adjustment'
        )

        StockMovement.objects.create(
            pub=stock_count.pub,
            product=item.product,
            movement_type=StockMovement.MovementType.STOCK_ADJUSTMENT,
            quantity_delta=variance,
            unit_cost=balance.average_unit_cost,
            reference=stock_count.reference,
            notes=(
                f'Physical stock count adjustment. '
                f'Expected: {item.expected_quantity}; '
                f'Counted: {item.counted_quantity}.'
            ),
            idempotency_key=movement_key,
            created_by=user,
        )

        balance.quantity = prepared['new_quantity']

        balance.save(
            update_fields=[
                'quantity',
                'updated_at',
            ]
        )

    review_time = timezone.now()

    stock_count.status = StockCount.Status.APPROVED
    stock_count.approved_by = user
    stock_count.approved_at = review_time
    stock_count.reviewed_by = user
    stock_count.reviewed_at = review_time

    stock_count.save(
        update_fields=[
            'status',
            'approved_by',
            'approved_at',
            'updated_at',
            'reviewed_by',
            'reviewed_at',
        ]
    )

    record_audit_event(
        pub=stock_count.pub,
        actor=user,
        action='stock_count.approved',
        obj=stock_count,
        before={'status': StockCount.Status.SUBMITTED},
        after={
            'status': StockCount.Status.APPROVED,
            'adjusted_items': [
                {
                    'product': p['item'].product.name,
                    'expected': p['item'].expected_quantity,
                    'counted': p['item'].counted_quantity,
                    'variance': p['variance'],
                }
                for p in prepared_adjustments
                if p['variance'] != 0
            ],
        },
    )

    check_low_stock(stock_count.pub)

    return stock_count


@transaction.atomic
def return_stock_count(*, stock_count_id, user, reason):
    """
    Return a submitted stock count to the manager
    for correction. Only an active pub owner can do this.
    """

    try:
        stock_count = (
            StockCount.objects
            .select_for_update()
            .get(pk=stock_count_id)
        )
    except StockCount.DoesNotExist:
        raise ValidationError('Stock count not found.')

    if stock_count.status != StockCount.Status.SUBMITTED:
        raise ValidationError(
            'Only submitted stock counts can be returned.'
        )

    is_active_owner = PubMembership.objects.filter(
        pub=stock_count.pub,
        user=user,
        role=PubMembership.Role.OWNER,
        is_active=True,
    ).exists()

    if not is_active_owner:
        raise ValidationError(
            'Only the active pub owner can return this stock count.'
        )

    reason = (reason or '').strip()

    if not reason:
        raise ValidationError(
            'A reason is required when returning a stock count.'
        )

    stock_count.status = StockCount.Status.RETURNED
    stock_count.review_notes = reason
    stock_count.reviewed_by = user
    stock_count.reviewed_at = timezone.now()

    stock_count.save(
        update_fields=[
            'status',
            'review_notes',
            'updated_at',
            'reviewed_by',
            'reviewed_at',
        ]
    )

    record_audit_event(
        pub=stock_count.pub,
        actor=user,
        action='stock_count.returned',
        obj=stock_count,
        reason=reason,
        before={'status': StockCount.Status.SUBMITTED},
        after={'status': StockCount.Status.RETURNED},
    )

    return stock_count



@transaction.atomic
def report_stock_incident(
    *,
    pub_id,
    product_id,
    incident_type,
    quantity,
    description,
    user,
):
    """
    Allow an active pub member to report a stock incident.

    Reporting an incident never changes stock.
    """

    # Verify that the user is an active member of this pub.
    membership = PubMembership.objects.filter(
        pub_id=pub_id,
        user=user,
        is_active=True,
    ).first()

    if membership is None:
        raise ValidationError(
            'You are not an active member of this pub.'
        )

    # Verify that the incident type is valid.
    valid_types = StockIncident.IncidentType.values

    if incident_type not in valid_types:
        raise ValidationError(
            'Invalid stock incident type.'
        )

    # Validate the quantity.
    try:
        incident_quantity = Decimal(str(quantity))
    except Exception:
        raise ValidationError(
            'Enter a valid incident quantity.'
        )

    if (
        not incident_quantity.is_finite()
        or incident_quantity <= 0
    ):
        raise ValidationError(
            'Incident quantity must be greater than zero.'
        )

    if incident_quantity.as_tuple().exponent < -3:
        raise ValidationError(
            'Quantity cannot have more than 3 decimal places.'
        )

    # Require a description.
    description = (description or '').strip()

    if not description:
        raise ValidationError(
            'Please describe what happened.'
        )

    # Retrieve and validate the product.
    try:
        product = Product.objects.get(
            pk=product_id,
            pub_id=pub_id,
            is_active=True,
            track_inventory=True,
        )
    except Product.DoesNotExist:
        raise ValidationError(
            'Active inventory-tracked product not found.'
        )

    # Create the incident report.
    incident = StockIncident.objects.create(
        pub_id=pub_id,
        product=product,
        incident_type=incident_type,
        quantity=incident_quantity,
        description=description,
        reported_by=user,
    )

    return incident



@transaction.atomic
def create_adjustment_from_incident(
    *,
    incident_id,
    user,
    reference='',
    notes='',
):
    """
    Convert an open stock incident into an official
    stock adjustment request.

    Only an active owner or manager can perform this action.
    Stock is not changed here.
    """

    # Lock the incident to prevent simultaneous conversion.
    try:
        incident = (
            StockIncident.objects
            .select_for_update()
            .select_related('pub', 'product')
            .get(pk=incident_id)
        )
    except StockIncident.DoesNotExist:
        raise ValidationError('Stock incident not found.')

    # Verify active pub membership and role.
    membership = PubMembership.objects.filter(
        pub=incident.pub,
        user=user,
        is_active=True,
        role__in=[
            PubMembership.Role.OWNER,
            PubMembership.Role.MANAGER,
        ],
    ).first()

    if membership is None:
        raise ValidationError(
            'Only an active pub owner or manager can '
            'create an adjustment request.'
        )

    # Only open incidents can be converted.
    if incident.status != StockIncident.Status.OPEN:
        raise ValidationError(
            'Only open incidents can be converted '
            'into adjustment requests.'
        )

    # Check whether an adjustment already exists.
    if StockAdjustment.objects.filter(
            source_incident=incident
    ).exclude(
        status=StockAdjustment.Status.CANCELLED
    ).exists():
        raise ValidationError(
            'An active adjustment already exists for this incident.'
        )


    # Create the official adjustment request.
    adjustment = StockAdjustment.objects.create(
        pub=incident.pub,
        source_incident=incident,
        adjustment_type=incident.incident_type,
        reason=incident.description,
        reference=reference.strip(),
        notes=notes.strip(),
        created_by=user,
    )

    # Automatically add the reported product and quantity.
    StockAdjustmentItem.objects.create(
        adjustment=adjustment,
        product=incident.product,
        quantity=incident.quantity,
        notes=f'Created from incident {incident.pk}.',
    )

    # Mark the incident as converted.
    incident.status = StockIncident.Status.CONVERTED
    incident.reviewed_by = user
    incident.reviewed_at = timezone.now()
    existing_notes = (incident.resolution_notes or '').strip()

    conversion_note = (
        f'Incident converted into stock adjustment '
        f'{adjustment.pk}.'
    )

    incident.resolution_notes = (
        f'{existing_notes}\n{conversion_note}'
        if existing_notes
        else conversion_note
    )

    incident.save(
        update_fields=[
            'status',
            'reviewed_by',
            'reviewed_at',
            'resolution_notes',
            'updated_at',
        ]
    )

    return adjustment


@transaction.atomic
def submit_stock_adjustment(*, adjustment_id, user):
    """
    Submit a draft or returned stock adjustment for owner approval.

    Only an active owner or manager can submit.
    """

    try:
        adjustment = (
            StockAdjustment.objects
            .select_for_update()
            .get(pk=adjustment_id)
        )
    except StockAdjustment.DoesNotExist:
        raise ValidationError('Stock adjustment not found.')

    membership = PubMembership.objects.filter(
        pub=adjustment.pub,
        user=user,
        is_active=True,
        role__in=[
            PubMembership.Role.OWNER,
            PubMembership.Role.MANAGER,
        ],
    ).first()

    if membership is None:
        raise ValidationError(
            'Only an active pub owner or manager can submit '
            'a stock adjustment.'
        )

    if adjustment.status not in [
        StockAdjustment.Status.DRAFT,
        StockAdjustment.Status.RETURNED,
    ]:
        raise ValidationError(
            'Only draft or returned adjustments can be submitted.'
        )

    items = list(
        adjustment.items.select_related('product').all()
    )

    if not items:
        raise ValidationError(
            'Cannot submit an adjustment without products.'
        )

    for item in items:
        if item.product.pub_id != adjustment.pub_id:
            raise ValidationError(
                f'{item.product.name} does not belong to this pub.'
            )

        if not item.product.track_inventory:
            raise ValidationError(
                f'Inventory tracking is disabled for {item.product.name}.'
            )

        if not item.product.is_active:
            raise ValidationError(
                f'{item.product.name} is inactive.'
            )

        if item.quantity <= 0:
            raise ValidationError(
                f'{item.product.name}: quantity must be positive.'
            )

    adjustment.status = StockAdjustment.Status.SUBMITTED
    adjustment.submitted_by = user
    adjustment.submitted_at = timezone.now()

    adjustment.reviewed_by = None
    adjustment.reviewed_at = None
    adjustment.review_notes = ''


    adjustment.save(
        update_fields=[
        'status',
        'submitted_by',
        'submitted_at',
        'reviewed_by',
        'reviewed_at',
        'review_notes',
        'updated_at',
        ]
    )

    notify_owners(
        pub=adjustment.pub, kind=Notification.Kind.APPROVAL_NEEDED,
        title='Ajustement de stock à approuver',
        body=f'Soumis par {user.get_username()}.',
        dedupe_key=f'adjustment_submitted:{adjustment.pk}:'
                   f'{adjustment.submitted_at.isoformat()}',
        obj=adjustment,
    )

    return adjustment



@transaction.atomic
def approve_stock_adjustment(*, adjustment_id, user):
    """
    Approve a submitted stock adjustment.

    Only an active pub owner can approve.
    The creator and submitter cannot approve their own request.

    Stock movements and balance updates happen atomically.
    """

    try:
        adjustment = (
            StockAdjustment.objects
            .select_for_update(of=("self",))
            .select_related('pub', 'created_by', 'submitted_by')
            .get(pk=adjustment_id)
        )
    except StockAdjustment.DoesNotExist:
        raise ValidationError('Stock adjustment not found.')

    if adjustment.status != StockAdjustment.Status.SUBMITTED:
        raise ValidationError(
            'Only submitted stock adjustments can be approved.'
        )

    # Verify active owner membership.
    is_active_owner = PubMembership.objects.filter(
        pub=adjustment.pub,
        user=user,
        role=PubMembership.Role.OWNER,
        is_active=True,
    ).exists()

    if not is_active_owner:
        raise ValidationError(
            'Only the active pub owner can approve stock adjustments.'
        )

    # Prevent the creator or submitter from approving the request.
    if (
        adjustment.created_by_id == user.pk
        or adjustment.submitted_by_id == user.pk
    ):
        raise ValidationError(
            'You cannot approve an adjustment you created or submitted.'
        )

    # Map adjustment types to permanent stock movement types.
    movement_types = {
        StockAdjustment.AdjustmentType.BREAKAGE:
            StockMovement.MovementType.BREAKAGE,

        StockAdjustment.AdjustmentType.WASTAGE:
            StockMovement.MovementType.WASTAGE,

        StockAdjustment.AdjustmentType.COMPLIMENTARY:
            StockMovement.MovementType.COMPLIMENTARY,

        StockAdjustment.AdjustmentType.RETURN_TO_SUPPLIER:
            StockMovement.MovementType.RETURN_TO_SUPPLIER,
    }

    movement_type = movement_types.get(
        adjustment.adjustment_type
    )

    if movement_type is None:
        raise ValidationError(
            'Invalid stock adjustment type.'
        )

    items = list(
        adjustment.items
        .select_related('product')
        .order_by('product_id')
    )

    if not items:
        raise ValidationError(
            'This adjustment contains no products.'
        )

    prepared_items = []

    # Lock and validate every stock balance before changing anything.
    for item in items:

        product = item.product

        if (
            product.pub_id != adjustment.pub_id
            or not product.is_active
            or not product.track_inventory
        ):
            raise ValidationError(
                f'{product.name}: invalid or inactive inventory product.'
            )

        if item.quantity <= 0:
            raise ValidationError(
                f'{product.name}: quantity must be positive.'
            )

        balance, _ = StockBalance.objects.get_or_create(
            pub=adjustment.pub,
            product=product,
            defaults={
                'quantity': Decimal('0'),
                'average_unit_cost': Decimal('0'),
            }
        )

        balance = (
            StockBalance.objects
            .select_for_update()
            .get(pk=balance.pk)
        )

        if balance.quantity < item.quantity:
            raise ValidationError(
                f'{product.name}: insufficient stock. '
                f'Available: {balance.quantity}; '
                f'Requested: {item.quantity}.'
            )

        new_quantity = balance.quantity - item.quantity

        prepared_items.append({
            'item': item,
            'balance': balance,
            'new_quantity': new_quantity,
        })

    # Apply movements and balance updates.
    for prepared in prepared_items:

        item = prepared['item']
        balance = prepared['balance']

        movement_key = uuid5(
            NAMESPACE_URL,
            f'pubpilot:stock-adjustment-item:{item.pk}:approved'
        )

        if StockMovement.objects.filter(
            idempotency_key=movement_key
        ).exists():
            raise ValidationError(
                f'{item.product.name}: an adjustment movement '
                'already exists for this item.'
            )

        StockMovement.objects.create(
            pub=adjustment.pub,
            product=item.product,
            movement_type=movement_type,
            quantity_delta=-item.quantity,
            unit_cost=balance.average_unit_cost,
            reference=adjustment.reference,
            notes=(
                f'{adjustment.get_adjustment_type_display()}. '
                f'Reason: {adjustment.reason}'
            ),
            idempotency_key=movement_key,
            created_by=user,
        )

        balance.quantity = prepared['new_quantity']

        balance.save(
            update_fields=[
                'quantity',
                'updated_at',
            ]
        )

    # Mark the request as approved.
    adjustment.status = StockAdjustment.Status.APPROVED
    adjustment.reviewed_by = user
    adjustment.reviewed_at = timezone.now()
    adjustment.review_notes = 'Approved.'

    adjustment.save(
        update_fields=[
            'status',
            'reviewed_by',
            'reviewed_at',
            'review_notes',
            'updated_at',
        ]
    )

    record_audit_event(
        pub=adjustment.pub,
        actor=user,
        action='stock_adjustment.approved',
        obj=adjustment,
        before={'status': StockAdjustment.Status.SUBMITTED},
        after={'status': StockAdjustment.Status.APPROVED},
    )

    check_low_stock(adjustment.pub)

    return adjustment




@transaction.atomic
def return_stock_adjustment(*, adjustment_id, user, reason):
    """
    Return a submitted stock adjustment for correction.
    Only an active pub owner can return an adjustment.
    A reason is required.
    """

    try:
        adjustment = (
            StockAdjustment.objects
            .select_for_update(of=("self",))
            .select_related("pub")
            .get(pk=adjustment_id)
        )
    except StockAdjustment.DoesNotExist:
        raise ValidationError("Stock adjustment not found.")

    membership = PubMembership.objects.filter(
        pub=adjustment.pub,
        user=user,
        role=PubMembership.Role.OWNER,
        is_active=True,
    ).first()

    if not membership:
        raise ValidationError(
            "Only the active pub owner can return a stock adjustment."
        )

    if adjustment.status != StockAdjustment.Status.SUBMITTED:
        raise ValidationError(
            "Only submitted stock adjustments can be returned."
        )

    reason = (reason or "").strip()

    if not reason:
        raise ValidationError(
            "A reason is required when returning a stock adjustment."
        )

    adjustment.status = StockAdjustment.Status.RETURNED
    adjustment.reviewed_by = user
    adjustment.reviewed_at = timezone.now()
    adjustment.review_notes = reason

    adjustment.save(update_fields=[
        "status",
        "reviewed_by",
        "reviewed_at",
        "review_notes",
        "updated_at",
    ])

    record_audit_event(
        pub=adjustment.pub,
        actor=user,
        action='stock_adjustment.returned',
        obj=adjustment,
        reason=reason,
        before={'status': StockAdjustment.Status.SUBMITTED},
        after={'status': StockAdjustment.Status.RETURNED},
    )

    return adjustment



@transaction.atomic
def cancel_stock_adjustment(*, adjustment_id, user, reason):
    """
    Cancel a draft or returned stock adjustment.

    Only active owners and managers may cancel adjustments.
    Cancellation never changes stock.
    If the adjustment came from an incident, reopen that incident.
    """

    reason = (reason or '').strip()

    if not reason:
        raise ValidationError(
            'A cancellation reason is required.'
        )

    try:
        adjustment = (
            StockAdjustment.objects
            .select_for_update()
            .select_related('pub')
            .get(pk=adjustment_id)
        )
    except StockAdjustment.DoesNotExist:
        raise ValidationError(
            'Stock adjustment not found.'
        )

    # Only active owners and managers may cancel.
    has_permission = PubMembership.objects.filter(
        pub=adjustment.pub,
        user=user,
        is_active=True,
        role__in=[
            PubMembership.Role.OWNER,
            PubMembership.Role.MANAGER,
        ],
    ).exists()

    if not has_permission:
        raise ValidationError(
            'Only an active owner or manager can cancel a stock adjustment.'
        )

    # Only draft or returned adjustments can be cancelled.
    if adjustment.status not in [
        StockAdjustment.Status.DRAFT,
        StockAdjustment.Status.RETURNED,
    ]:
        raise ValidationError(
            'Only draft or returned stock adjustments can be cancelled. '
            'Submitted adjustments must first be returned by the owner.'
        )

    now = timezone.now()
    previous_status = adjustment.status

    # Record cancellation. Do not create stock movements or change balances.
    adjustment.status = StockAdjustment.Status.CANCELLED
    adjustment.cancelled_by = user
    adjustment.cancelled_at = now
    adjustment.cancellation_reason = reason

    adjustment.save(update_fields=[
        'status',
        'cancelled_by',
        'cancelled_at',
        'cancellation_reason',
        'updated_at',
    ])

    # Reopen the linked incident, if one exists.
    if adjustment.source_incident_id:
        try:
            incident = (
                StockIncident.objects
                .select_for_update()
                .get(pk=adjustment.source_incident_id)
            )
        except StockIncident.DoesNotExist:
            raise ValidationError(
                'The stock incident linked to this adjustment was not found.'
            )

        if incident.status != StockIncident.Status.CONVERTED:
            raise ValidationError(
                'The linked incident is not in a state that can be reopened.'
            )

        cancellation_note = (
            f'Adjustment {adjustment.pk} was cancelled by '
            f'{user.get_username()} on {now:%Y-%m-%d %H:%M}. '
            f'Reason: {reason}. Incident reopened.'
        )

        existing_notes = (incident.resolution_notes or '').strip()

        incident.status = StockIncident.Status.OPEN
        incident.reviewed_by = user
        incident.reviewed_at = now
        incident.resolution_notes = (
            f'{existing_notes}\n{cancellation_note}'
            if existing_notes
            else cancellation_note
        )

        incident.save(update_fields=[
            'status',
            'reviewed_by',
            'reviewed_at',
            'resolution_notes',
            'updated_at',
        ])

    record_audit_event(
        pub=adjustment.pub,
        actor=user,
        action='stock_adjustment.cancelled',
        obj=adjustment,
        reason=reason,
        before={'status': previous_status},
        after={'status': StockAdjustment.Status.CANCELLED},
    )

    return adjustment

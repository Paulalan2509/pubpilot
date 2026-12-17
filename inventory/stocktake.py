"""
Stock counts, incidents, manual adjustments, movement history and the
monthly loss report.

Rules (Stage 19):
- Owner and manager run counts, adjust stock and review incidents.
- Everyone can report an incident; the stock only moves once a manager or
  the owner accepts it. A manager's or owner's own report applies at once.
- A count is blind (the screen hides the expected quantity), every
  difference needs a reason, and a big loss goes to the owner to validate.
- A count is applied as a difference against the stock *now*, so sales made
  while counting are kept.
"""

from datetime import date
from decimal import Decimal, InvalidOperation
from uuid import NAMESPACE_URL, uuid5

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from accounts.models import PubMembership
from accounts.permissions import require_pub_roles
from catalog.models import Category, Product
from core.audit import record_audit_event
from core.models import Notification, Pub, PubSetting
from core.notifications import notify_owners

from .alerts import check_low_stock
from .models import (
    StockBalance, StockCount, StockCountItem, StockIncident, StockMovement,
)

R = PubMembership.Role
MANAGERS = [R.OWNER, R.MANAGER]
MT = StockMovement.MovementType
IT = StockIncident.IncidentType

# Incident types offered on the screen, with the movement each one makes.
INCIDENT_TYPES = [
    (IT.BREAKAGE, MT.BREAKAGE),
    (IT.SPILLAGE, MT.SPILLAGE),
    (IT.EXPIRED, MT.EXPIRED),
    (IT.COMPLIMENTARY, MT.COMPLIMENTARY),
    (IT.STAFF, MT.STAFF),
    (IT.THEFT, MT.THEFT),
    (IT.OTHER, MT.OTHER_LOSS),
]
INCIDENT_TO_MOVEMENT = dict(INCIDENT_TYPES)

# Count differences: the reason the manager picks.
COUNT_REASONS = {
    'BREAKAGE': 'Casse',
    'SPILLAGE': 'Renversé',
    'THEFT': 'Vol suspecté',
    'MISCOUNT': 'Erreur de comptage',
    'COMPLIMENTARY': 'Offert',
    'OTHER': 'Autre',
}

# Movements that count as a loss, and the ones that are "given away".
LOSS_TYPES = [MT.BREAKAGE, MT.WASTAGE, MT.SPILLAGE, MT.EXPIRED, MT.THEFT,
              MT.OTHER_LOSS]
GIVEN_TYPES = [MT.COMPLIMENTARY, MT.STAFF]

DEFAULT_ALERT_TOTAL = Decimal('20000')
DEFAULT_ALERT_PERCENT = Decimal('10')


def _fr_error(message):
    raise ValidationError(message)


def _qty(value, product, label='La quantité', *, minimum=Decimal('0')):
    try:
        number = Decimal(str(value).strip().replace(',', '.').replace(' ', ''))
    except (InvalidOperation, ValueError, AttributeError):
        raise ValidationError(f'{label} : nombre invalide.')
    if not number.is_finite() or number < minimum:
        raise ValidationError(f'{label} : valeur invalide.')
    if not product.stock_unit.allows_decimal and number != number.to_integral_value():
        raise ValidationError(
            f'{label} : un nombre entier est attendu pour {product.name}.')
    if number.as_tuple().exponent < -3:
        raise ValidationError(f'{label} : trois décimales au plus.')
    return number


def _text(value, label, *, required=False, max_length=255):
    value = (value or '').strip()
    if required and not value:
        raise ValidationError(f'{label} est obligatoire.')
    if len(value) > max_length:
        raise ValidationError(f'{label} est trop long.')
    return value


def _role(pub_id, user, roles=None):
    membership = PubMembership.objects.filter(
        pub_id=pub_id, user=user, is_active=True).first()
    if membership is None or (roles and membership.role not in roles):
        raise ValidationError(
            'You do not have permission to perform this action.')
    return membership


def _balance(pub, product):
    balance, _ = StockBalance.objects.get_or_create(
        pub=pub, product=product,
        defaults={'quantity': Decimal('0'), 'average_unit_cost': Decimal('0')})
    return StockBalance.objects.select_for_update().get(pk=balance.pk)


def _move(*, pub, product, balance, movement_type, delta, user, key,
          reference='', notes=''):
    """Write one movement and change the balance, atomically."""
    new_quantity = balance.quantity + delta
    if new_quantity < 0:
        raise ValidationError(
            f'{product.name} : le stock ({balance.quantity:f}) ne permet pas '
            f'de retirer {abs(delta):f}.')
    StockMovement.objects.create(
        pub=pub, product=product, movement_type=movement_type,
        quantity_delta=delta, unit_cost=balance.average_unit_cost,
        reference=reference, notes=notes, idempotency_key=key,
        created_by=user)
    balance.quantity = new_quantity
    balance.save(update_fields=['quantity', 'updated_at'])


# ------------------------------------------------------------ thresholds

def get_thresholds(pub):
    setting = PubSetting.objects.filter(pub=pub).first()
    if setting is None:
        return DEFAULT_ALERT_TOTAL, DEFAULT_ALERT_PERCENT
    return (Decimal(setting.stock_loss_alert_total),
            Decimal(setting.stock_loss_alert_percent))


@transaction.atomic
def set_thresholds(*, pub_id, user, total, percent):
    """Owner only."""
    _role(pub_id, user, [R.OWNER])
    pub = Pub.objects.select_for_update().get(pk=pub_id)
    try:
        total = Decimal(str(total).replace(',', '.').replace(' ', ''))
        percent = Decimal(str(percent).replace(',', '.').replace(' ', ''))
    except (InvalidOperation, ValueError):
        raise ValidationError('Nombre invalide.')
    if not (total.is_finite() and percent.is_finite()):
        raise ValidationError('Nombre invalide.')
    if total < 0 or total.as_tuple().exponent < -2:
        raise ValidationError('Le montant doit être positif (2 décimales au plus).')
    if not (Decimal('0') < percent <= Decimal('100')) or \
            percent.as_tuple().exponent < -2:
        raise ValidationError('Le pourcentage doit être entre 0 et 100.')
    setting, _ = PubSetting.objects.get_or_create(pub=pub)
    before = {'total': str(setting.stock_loss_alert_total),
              'percent': str(setting.stock_loss_alert_percent)}
    setting.stock_loss_alert_total = total
    setting.stock_loss_alert_percent = percent
    setting.save(update_fields=['stock_loss_alert_total',
                                'stock_loss_alert_percent'])
    record_audit_event(
        pub=pub, actor=user, action='stock.thresholds_changed', obj=setting,
        before=before, after={'total': str(total), 'percent': str(percent)})
    return setting


# ---------------------------------------------------------------- counts

@transaction.atomic
def start_count(*, pub_id, user, category_id=None, notes=''):
    """Open a count for all tracked products, or for one category."""
    _role(pub_id, user, MANAGERS)
    pub = Pub.objects.select_for_update().get(pk=pub_id)
    if StockCount.objects.filter(
            pub=pub, status__in=[StockCount.Status.DRAFT,
                                 StockCount.Status.RETURNED,
                                 StockCount.Status.SUBMITTED]).exists():
        raise ValidationError(
            'Un inventaire est déjà en cours. Terminez-le ou annulez-le '
            "avant d'en ouvrir un autre.")
    products = Product.objects.filter(
        pub=pub, is_active=True, track_inventory=True)
    label = 'Tout le stock'
    if category_id:
        category = Category.objects.filter(pk=category_id, pub=pub).first()
        if category is None:
            raise ValidationError('Catégorie introuvable.')
        products = products.filter(category=category)
        label = category.name
    products = list(products.select_related('stock_unit').order_by('name'))
    if not products:
        raise ValidationError('Aucun produit à compter.')
    count = StockCount.objects.create(
        pub=pub, created_by=user,
        reference=f'INV-{timezone.localdate():%Y%m%d}',
        notes=_text(notes, 'La note') or label)
    balances = {b.product_id: b.quantity for b in
                StockBalance.objects.filter(pub=pub, product__in=products)}
    StockCountItem.objects.bulk_create([
        StockCountItem(stock_count=count, product=p,
                       expected_quantity=balances.get(p.pk, Decimal('0')))
        for p in products])
    record_audit_event(
        pub=pub, actor=user, action='stock_count.started', obj=count,
        after={'scope': label, 'items': len(products)})
    return count


def _open_count(count_id, *, statuses=(StockCount.Status.DRAFT,
                                       StockCount.Status.RETURNED)):
    count = StockCount.objects.select_for_update(of=('self',)).select_related(
        'pub').filter(pk=count_id).first()
    if count is None:
        raise ValidationError('Inventaire introuvable.')
    if count.status not in statuses:
        raise ValidationError("Cet inventaire n'est plus modifiable.")
    return count


@transaction.atomic
def enter_count(*, count_id, item_id, user, quantity, reason='',
                reason_note=''):
    """Record what was physically counted for one product."""
    count = _open_count(count_id)
    _role(count.pub_id, user, MANAGERS)
    item = StockCountItem.objects.select_related(
        'product__stock_unit').filter(pk=item_id, stock_count=count).first()
    if item is None:
        raise ValidationError('Ligne introuvable.')
    item.counted_quantity = _qty(quantity, item.product, 'La quantité comptée')
    item.counted_by = user
    item.counted_at = timezone.now()
    if reason:
        if reason not in COUNT_REASONS:
            raise ValidationError('Raison invalide.')
        note = _text(reason_note, 'La précision', max_length=200)
        item.notes = f'{reason}|{note}'
    item.save(update_fields=['counted_quantity', 'counted_by', 'counted_at',
                             'notes'])
    return item


def _split_reason(item):
    code, _, note = (item.notes or '').partition('|')
    return (code if code in COUNT_REASONS else ''), note


def count_review(count):
    """Rows with the difference and its value, plus the totals."""
    thresholds = get_thresholds(count.pub)
    rows, counted = [], 0
    loss = Decimal('0')
    big_percent = False
    items = list(count.items.select_related('product__stock_unit',
                                            'product__category'))
    costs = {b.product_id: b.average_unit_cost for b in
             StockBalance.objects.filter(pub=count.pub,
                                         product__in=[i.product for i in items])}
    for item in items:
        cost = costs.get(item.product_id, Decimal('0'))
        diff = value = pct = None
        if item.counted_quantity is not None:
            counted += 1
            diff = item.counted_quantity - item.expected_quantity
            value = diff * cost
            if diff < 0:
                loss += -value
                if item.expected_quantity > 0:
                    pct = -diff * 100 / item.expected_quantity
                    if pct > thresholds[1]:
                        big_percent = True
        code, note = _split_reason(item)
        rows.append({'item': item, 'product': item.product, 'diff': diff,
                     'value': value, 'pct': pct, 'reason': code,
                     'reason_label': COUNT_REASONS.get(code, ''),
                     'reason_note': note})
    complete = counted == len(items) and bool(items)
    big = loss > thresholds[0] or big_percent
    return {'rows': rows, 'counted': counted, 'total': len(items),
            'complete': complete, 'loss': loss, 'big': big,
            'thresholds': thresholds}


def _check_ready(count):
    review = count_review(count)
    if not review['complete']:
        raise ValidationError(
            'Comptez tous les produits avant de valider '
            f"({review['counted']}/{review['total']}).")
    for row in review['rows']:
        if row['diff'] and not row['reason']:
            raise ValidationError(
                f"{row['product'].name} : indiquez la raison de l'écart.")
    return review


def _apply_count(count, user):
    items = list(count.items.select_related('product'))
    for item in sorted(items, key=lambda i: str(i.product_id)):
        variance = item.counted_quantity - item.expected_quantity
        if variance == 0:
            continue
        balance = _balance(count.pub, item.product)
        code, note = _split_reason(item)
        _move(pub=count.pub, product=item.product, balance=balance,
              movement_type=MT.STOCK_ADJUSTMENT, delta=variance, user=user,
              key=uuid5(NAMESPACE_URL, f'pubpilot:count-item:{item.pk}'),
              reference=count.reference,
              notes=f'Inventaire. {COUNT_REASONS.get(code, "")} {note}'.strip())
    now = timezone.now()
    count.status = StockCount.Status.APPROVED
    count.approved_by = user
    count.approved_at = now
    count.reviewed_by = user
    count.reviewed_at = now
    count.save(update_fields=['status', 'approved_by', 'approved_at',
                              'reviewed_by', 'reviewed_at', 'updated_at'])
    check_low_stock(count.pub)


@transaction.atomic
def validate_count(*, count_id, user):
    """
    A manager validates a normal count. A big loss is sent to the owner
    instead (status SUBMITTED, owner notified); the owner validates it.
    Returns the count; check count.status to see which happened.
    """
    count = _open_count(count_id, statuses=(
        StockCount.Status.DRAFT, StockCount.Status.RETURNED,
        StockCount.Status.SUBMITTED))
    membership = _role(count.pub_id, user, MANAGERS)
    review = _check_ready(count)
    owner = membership.role == R.OWNER
    if count.status == StockCount.Status.SUBMITTED and not owner:
        raise ValidationError(
            'Cet inventaire attend la validation du propriétaire.')
    if review['big'] and not owner:
        count.status = StockCount.Status.SUBMITTED
        count.submitted_by = user
        count.submitted_at = timezone.now()
        count.save(update_fields=['status', 'submitted_by', 'submitted_at',
                                  'updated_at'])
        notify_owners(
            pub=count.pub, kind=Notification.Kind.APPROVAL_NEEDED,
            title='Inventaire à valider',
            body=(f'Perte de {review["loss"]:.0f} FCFA constatée : '
                  'validation du propriétaire requise.'),
            dedupe_key=f'stock_count:{count.pk}:{timezone.now():%H%M%S%f}',
            obj=count)
        record_audit_event(
            pub=count.pub, actor=user, action='stock_count.submitted',
            obj=count, after={'loss': str(review['loss'])})
        return count
    _apply_count(count, user)
    record_audit_event(
        pub=count.pub, actor=user, action='stock_count.approved', obj=count,
        after={'loss': str(review['loss']), 'big': review['big']})
    if review['big'] or review['loss'] > 0:
        notify_owners(
            pub=count.pub, kind=Notification.Kind.SENSITIVE_ACTION,
            title='Inventaire validé',
            body=f'Perte constatée : {review["loss"]:.0f} FCFA.',
            dedupe_key=f'stock_count_done:{count.pk}', obj=count) \
            if not owner else None
    return count


@transaction.atomic
def return_count(*, count_id, user, reason):
    """Owner sends a submitted count back to the manager."""
    count = _open_count(count_id, statuses=(StockCount.Status.SUBMITTED,))
    _role(count.pub_id, user, [R.OWNER])
    reason = _text(reason, 'La raison', required=True)
    count.status = StockCount.Status.RETURNED
    count.review_notes = reason
    count.reviewed_by = user
    count.reviewed_at = timezone.now()
    count.save(update_fields=['status', 'review_notes', 'reviewed_by',
                              'reviewed_at', 'updated_at'])
    record_audit_event(pub=count.pub, actor=user,
                       action='stock_count.returned', obj=count,
                       reason=reason)
    return count


@transaction.atomic
def cancel_count(*, count_id, user, reason):
    count = _open_count(count_id, statuses=(
        StockCount.Status.DRAFT, StockCount.Status.RETURNED,
        StockCount.Status.SUBMITTED))
    membership = _role(count.pub_id, user, MANAGERS)
    if count.status == StockCount.Status.SUBMITTED and \
            membership.role != R.OWNER:
        raise ValidationError(
            'Seul le propriétaire peut annuler un inventaire soumis.')
    reason = _text(reason, "La raison de l'annulation", required=True)
    count.status = StockCount.Status.CANCELLED
    count.review_notes = reason
    count.save(update_fields=['status', 'review_notes', 'updated_at'])
    record_audit_event(pub=count.pub, actor=user,
                       action='stock_count.cancelled', obj=count,
                       reason=reason)
    return count


# ------------------------------------------------------------- incidents

def _apply_incident(incident, user):
    product = incident.product
    balance = _balance(incident.pub, product)
    movement_type = INCIDENT_TO_MOVEMENT.get(incident.incident_type)
    if movement_type is None:
        raise ValidationError("Ce type d'incident ne peut pas être appliqué.")
    _move(pub=incident.pub, product=product, balance=balance,
          movement_type=movement_type, delta=-incident.quantity, user=user,
          key=uuid5(NAMESPACE_URL, f'pubpilot:incident:{incident.pk}'),
          reference='Incident', notes=incident.description[:250])
    incident.status = StockIncident.Status.APPLIED
    incident.reviewed_by = user
    incident.reviewed_at = timezone.now()
    incident.save(update_fields=['status', 'reviewed_by', 'reviewed_at'])
    check_low_stock(incident.pub, [product.pk])


@transaction.atomic
def report_incident(*, pub_id, user, product_id, incident_type, quantity,
                    description):
    membership = _role(pub_id, user)
    pub = Pub.objects.get(pk=pub_id)
    if incident_type not in INCIDENT_TO_MOVEMENT:
        raise ValidationError("Type d'incident invalide.")
    product = Product.objects.select_related('stock_unit').filter(
        pk=product_id, pub=pub, is_active=True, track_inventory=True).first()
    if product is None:
        raise ValidationError('Produit introuvable.')
    quantity = _qty(quantity, product, minimum=Decimal('0.001'))
    description = _text(description, 'La description', required=True,
                        max_length=500)
    incident = StockIncident.objects.create(
        pub=pub, product=product, incident_type=incident_type,
        quantity=quantity, description=description, reported_by=user)
    record_audit_event(
        pub=pub, actor=user, action='stock_incident.reported', obj=incident,
        after={'product': product.name, 'type': incident_type,
               'quantity': str(quantity)})
    if membership.role in MANAGERS:
        _apply_incident(incident, user)
    if incident_type == IT.THEFT:
        notify_owners(
            pub=pub, kind=Notification.Kind.SENSITIVE_ACTION,
            title='Vol suspecté signalé',
            body=f'{product.name} : {quantity:f} signalé par '
                 f'{user.get_username()}.',
            dedupe_key=f'incident_theft:{incident.pk}', obj=incident)
    return incident


@transaction.atomic
def review_incident(*, incident_id, user, accept, note=''):
    incident = StockIncident.objects.select_for_update(of=('self',)) \
        .select_related('pub', 'product__stock_unit') \
        .filter(pk=incident_id).first()
    if incident is None:
        raise ValidationError('Incident introuvable.')
    _role(incident.pub_id, user, MANAGERS)
    if incident.status != StockIncident.Status.OPEN:
        raise ValidationError('Cet incident est déjà traité.')
    note = _text(note, 'La note', required=not accept)
    if accept:
        _apply_incident(incident, user)
    else:
        incident.status = StockIncident.Status.DISMISSED
        incident.reviewed_by = user
        incident.reviewed_at = timezone.now()
        incident.save(update_fields=['status', 'reviewed_by', 'reviewed_at'])
    if note:
        incident.resolution_notes = note
        incident.save(update_fields=['resolution_notes'])
    record_audit_event(
        pub=incident.pub, actor=user,
        action=('stock_incident.accepted' if accept
                else 'stock_incident.dismissed'),
        obj=incident, reason=note)
    return incident


# ------------------------------------------------------------ adjustments

@transaction.atomic
def adjust_stock(*, pub_id, user, product_id, delta, reason):
    """Manual correction, plus or minus, with a required reason."""
    _role(pub_id, user, MANAGERS)
    pub = Pub.objects.get(pk=pub_id)
    product = Product.objects.select_related('stock_unit').filter(
        pk=product_id, pub=pub, track_inventory=True).first()
    if product is None:
        raise ValidationError('Produit introuvable.')
    delta = _qty(str(delta).lstrip('+-') or '0', product, 'La quantité',
                 minimum=Decimal('0'))\
        * (-1 if str(delta).strip().startswith('-') else 1)
    if delta == 0:
        raise ValidationError('La quantité ne peut pas être zéro.')
    reason = _text(reason, 'La raison', required=True)
    balance = _balance(pub, product)
    before = balance.quantity
    movement_key = uuid5(NAMESPACE_URL,
                         f'pubpilot:adjust:{product.pk}:{timezone.now().isoformat()}:{user.pk}')
    _move(pub=pub, product=product, balance=balance,
          movement_type=MT.STOCK_ADJUSTMENT, delta=delta, user=user,
          key=movement_key, reference='Ajustement', notes=reason)
    record_audit_event(
        pub=pub, actor=user, action='stock.adjusted', obj=balance,
        before={'quantity': str(before)},
        after={'quantity': str(balance.quantity), 'product': product.name},
        reason=reason)
    check_low_stock(pub, [product.pk])
    return balance


# ---------------------------------------------------------------- reports

def movement_history(*, pub_id, user, product_id, limit=100):
    _role(pub_id, user, MANAGERS)
    return list(StockMovement.objects.filter(
        pub_id=pub_id, product_id=product_id)
        .select_related('created_by').order_by('-created_at')[:limit])


def loss_report(*, pub_id, user, year, month):
    """Losses and giveaways of one month, by type and by product."""
    _role(pub_id, user, MANAGERS)
    start = date(year, month, 1)
    end = date(year + (month == 12), month % 12 + 1, 1)
    tz = timezone.get_current_timezone()
    lo = timezone.make_aware(
        timezone.datetime(start.year, start.month, 1), tz)
    hi = timezone.make_aware(timezone.datetime(end.year, end.month, 1), tz)
    movements = StockMovement.objects.filter(
        pub_id=pub_id, created_at__gte=lo, created_at__lt=hi).filter(
        Q(movement_type__in=LOSS_TYPES + GIVEN_TYPES)
        | Q(movement_type=MT.STOCK_ADJUSTMENT, quantity_delta__lt=0)
    ).select_related('product')
    by_type, by_product = {}, {}
    totals = {'loss': Decimal('0'), 'given': Decimal('0')}
    for m in movements:
        value = -m.quantity_delta * m.unit_cost
        kind = 'given' if m.movement_type in GIVEN_TYPES else 'loss'
        totals[kind] += value
        label = ('Écart d\'inventaire'
                 if m.movement_type == MT.STOCK_ADJUSTMENT
                 else m.get_movement_type_display())
        t = by_type.setdefault(label, {'label': label, 'kind': kind,
                                       'value': Decimal('0'), 'count': 0})
        t['value'] += value
        t['count'] += 1
        p = by_product.setdefault(m.product_id, {
            'product': m.product, 'quantity': Decimal('0'),
            'value': Decimal('0')})
        p['quantity'] += -m.quantity_delta
        p['value'] += value
    return {
        'start': start, 'totals': totals,
        'by_type': sorted(by_type.values(), key=lambda r: -r['value']),
        'by_product': sorted(by_product.values(), key=lambda r: -r['value']),
    }

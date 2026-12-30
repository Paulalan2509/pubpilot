"""
Daily and monthly figures: what was sold, what those goods cost, the
gross margin, and what was bought. Owner and managers only.

Cost comes from the average cost saved on each sale line when the bill
was completed. Bills from before this was recorded, and products with no
known cost, are left out of the margin and listed apart.
"""

from datetime import timedelta
from decimal import Decimal

from django.db.models import DecimalField, ExpressionWrapper, F, Q, Sum
from django.db.models.functions import TruncDate
from django.utils import timezone

from accounts.models import PubMembership
from accounts.permissions import require_pub_roles
from core.models import Pub
from inventory.models import Delivery, DeliveryItem
from sales.models import Sale, SaleItem

R = PubMembership.Role
ZERO = Decimal('0')
MAX_DAYS = 400


def _range(start, end):
    tz = timezone.get_current_timezone()
    lo = timezone.make_aware(
        timezone.datetime.combine(start, timezone.datetime.min.time()), tz)
    hi = timezone.make_aware(
        timezone.datetime.combine(end + timedelta(days=1),
                                  timezone.datetime.min.time()), tz)
    return lo, hi


def margin_report(*, pub_id, user, start, end):
    require_pub_roles(pub_id=pub_id, user=user,
                      allowed_roles=[R.OWNER, R.MANAGER])
    pub = Pub.objects.get(pk=pub_id)
    if end < start:
        start, end = end, start
    if (end - start).days > MAX_DAYS:
        start = end - timedelta(days=MAX_DAYS)
    lo, hi = _range(start, end)

    items = SaleItem.objects.filter(
        sale__pub=pub, sale__status=Sale.Status.COMPLETED,
        sale__completed_at__gte=lo, sale__completed_at__lt=hi)
    by_day = {}

    def day(d):
        return by_day.setdefault(d, {
            'date': d, 'sales': ZERO, 'costed_sales': ZERO, 'cost': ZERO,
            'purchases': ZERO})

    for r in (items.annotate(d=TruncDate('sale__completed_at'))
              .values('d').annotate(
                  sales=Sum('line_total'),
                  costed=Sum('line_total', filter=Q(cost_total__isnull=False)),
                  cost=Sum('cost_total'))):
        row = day(r['d'])
        row['sales'] = r['sales'] or ZERO
        row['costed_sales'] = r['costed'] or ZERO
        row['cost'] = r['cost'] or ZERO

    line = ExpressionWrapper(
        F('quantity') * F('unit_cost'),
        output_field=DecimalField(max_digits=18, decimal_places=2))
    for r in (DeliveryItem.objects.filter(
            delivery__pub=pub, delivery__status=Delivery.Status.RECEIVED,
            delivery__received_at__gte=lo, delivery__received_at__lt=hi)
              .annotate(d=TruncDate('delivery__received_at'))
              .values('d').annotate(total=Sum(line))):
        day(r['d'])['purchases'] = r['total'] or ZERO

    rows = sorted(by_day.values(), key=lambda r: r['date'], reverse=True)
    totals = {'sales': ZERO, 'costed_sales': ZERO, 'cost': ZERO,
              'purchases': ZERO}
    for row in rows:
        row['margin'] = row['costed_sales'] - row['cost']
        row['percent'] = (
            (row['margin'] / row['costed_sales'] * 100).quantize(Decimal('1'))
            if row['costed_sales'] else None)
        row['uncosted'] = row['sales'] - row['costed_sales']
        for k in totals:
            totals[k] += row[k]
    totals['margin'] = totals['costed_sales'] - totals['cost']
    totals['percent'] = (
        (totals['margin'] / totals['costed_sales'] * 100).quantize(Decimal('1'))
        if totals['costed_sales'] else None)
    totals['uncosted'] = totals['sales'] - totals['costed_sales']

    missing = list(
        items.filter(cost_total__isnull=True)
        .values('product_name').annotate(sales=Sum('line_total'))
        .order_by('-sales')[:20])
    return {'start': start, 'end': end, 'rows': rows, 'totals': totals,
            'missing': missing}

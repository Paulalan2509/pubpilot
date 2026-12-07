from decimal import Decimal, InvalidOperation

from django import template

register = template.Library()

NBSP = ' '  # narrow no-break space: "12 500"

METHODS = {
    'CASH': 'Espèces',
    'MTN_MOMO': 'MTN MoMo',
    'ORANGE_MOMO': 'Orange Money',
}
ROLES = {'OWNER': 'Propriétaire', 'MANAGER': 'Gérant', 'EMPLOYEE': 'Employé'}
STATUSES = {
    'OPEN': 'Ouverte', 'COMPLETED': 'Payée', 'VOIDED': 'Annulée',
}


def _number(value):
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None


@register.filter
def fcfa(value, currency='FCFA'):
    """12500 -> '12 500 FCFA'."""
    number = _number(value)
    if number is None:
        return ''
    if currency in ('XAF', 'FCFA', ''):
        currency = 'FCFA'
    whole = f'{number.quantize(Decimal("1")):,.0f}'.replace(',', NBSP)
    if number != number.quantize(Decimal('1')):
        whole = f'{number:,.2f}'.replace(',', NBSP).replace('.', ',')
    return f'{whole} {currency}'


@register.filter
def qty(value):
    """3.000 -> '3', 1.500 -> '1,5'."""
    number = _number(value)
    if number is None:
        return ''
    text = f'{number.normalize():f}'
    return text.replace('.', ',')


@register.filter
def method_label(value):
    return METHODS.get(value, value)


@register.filter
def role_label(value):
    return ROLES.get(value, value)


@register.filter
def status_label(value):
    return STATUSES.get(value, value)


@register.filter
def plain(value):
    """Amount for an input box: 3700.00 -> '3700', 12.5 -> '12.5'."""
    number = _number(value)
    if number is None:
        return ''
    return f'{number.normalize():f}'

from decimal import Decimal, InvalidOperation

import os

from django import template
from django.contrib.staticfiles import finders
from django.templatetags.static import static
from django.utils.html import format_html
from django.utils.safestring import mark_safe

register = template.Library()

NBSP = ' '  # no-break space (every bundled font has it): "12 500"

METHODS = {
    'CASH': 'Espèces',
    'MTN_MOMO': 'MTN MoMo',
    'ORANGE_MOMO': 'Orange Money',
}
ROLES = {'OWNER': 'Propriétaire', 'MANAGER': 'Gérant', 'EMPLOYEE': 'Serveur(se)',
         'CASHIER': 'Caissier(ère)'}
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
def signed_fcfa(value, currency='FCFA'):
    """+500 FCFA, -500 FCFA, 0 FCFA (for differences)."""
    number = _number(value)
    if number is None:
        return ''
    text = fcfa(abs(number), currency)
    if number > 0:
        return '+' + text
    if number < 0:
        return '\u2212' + text
    return text


@register.filter
def get_item(mapping, key):
    """{{ form|get_item:code }} -> form[code], or '' when missing."""
    try:
        return mapping.get(key, '')
    except AttributeError:
        return ''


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


# ------------------------------------------------------------------ icons

_ICONS = {
    'layers': '<path d="M12 3 3 8l9 5 9-5z"/><path d="m3 12.5 9 5 9-5"/><path d="m3 17 9 5 9-5"/>',
    'bottle': '<path d="M10 2.5h4"/><path d="M10.5 2.5v4.2c0 .8-.5 1.4-1.2 2C8.4 9.5 8 10.5 8 11.7V20a1.5 1.5 0 0 0 1.5 1.5h5A1.5 1.5 0 0 0 16 20v-8.3c0-1.2-.4-2.2-1.3-3-.7-.6-1.2-1.2-1.2-2V2.5"/><path d="M8 14h8"/>',
    'truck': '<path d="M2 6.5h11v10H2z"/><path d="M13 10h4.5l3.5 3.5v3H13z"/><circle cx="7" cy="18" r="1.8"/><circle cx="17" cy="18" r="1.8"/>',
    'clipboard': '<rect x="5" y="4" width="14" height="17" rx="2"/><path d="M9 4V3h6v1"/><path d="m8.5 13 2.5 2.5 4.5-5"/>',
    'trenddown': '<path d="m3 7 6 6 4-4 8 8"/><path d="M15 17h6v-6"/>',
    'package': '<path d="m3 8 9-5 9 5v9l-9 5-9-5z"/><path d="m3 8 9 5 9-5"/><path d="M12 13v9"/>',
    'moon': '<path d="M20 14.5A8 8 0 1 1 9.5 4 6.5 6.5 0 0 0 20 14.5z"/>',
    'sun': '<circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M2 12h2M20 12h2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4"/>',
    'eye': '<path d="M2 12s3.6-7 10-7 10 7 10 7-3.6 7-10 7S2 12 2 12z"/><circle cx="12" cy="12" r="3"/>',
    'user': '<circle cx="12" cy="8" r="4"/><path d="M4 21c0-4 3.6-6.5 8-6.5s8 2.5 8 6.5"/>',
    'home': '<path d="M3 11.5 12 4l9 7.5"/><path d="M5 10v10h14V10"/><path d="M10 20v-6h4v6"/>',
    'cart': '<path d="M3 4h2.5l2 11h10.5l2-8H6.5"/><circle cx="9" cy="19.5" r="1.4"/><circle cx="17" cy="19.5" r="1.4"/>',
    'bell': '<path d="M6 17V11a6 6 0 1 1 12 0v6l1.5 2h-15z"/><path d="M10 21h4"/>',
    'users': '<circle cx="9" cy="8" r="3.2"/><path d="M3 20c.5-3.6 3-5.5 6-5.5s5.5 1.9 6 5.5"/><path d="M16 5.2a3.2 3.2 0 0 1 0 5.6M18 14.8c1.9.6 3.2 2.3 3.5 5.2"/>',
    'wallet': '<path d="M4 7h14a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2h11"/><circle cx="16" cy="13.5" r="1.3"/>',
    'lock': '<rect x="5" y="10.5" width="14" height="10" rx="2"/><path d="M8 10.5V8a4 4 0 0 1 8 0v2.5"/>',
    'box': '<path d="M3.5 7.5 12 3l8.5 4.5v9L12 21l-8.5-4.5z"/><path d="m3.5 7.5 8.5 4.5 8.5-4.5M12 12v9"/>',
    'search': '<circle cx="11" cy="11" r="6.5"/><path d="m16 16 4.5 4.5"/>',
    'more': '<circle cx="5" cy="12" r="1.6"/><circle cx="12" cy="12" r="1.6"/><circle cx="19" cy="12" r="1.6"/>',
    'key': '<circle cx="8" cy="15" r="4"/><path d="M11 12l8-8M16 7l3 3M14 9l2 2"/>',
    'swap': '<path d="M4 8h14l-3-3M20 16H6l3 3"/>',
    'logout': '<path d="M9 4H5v16h4"/><path d="M15 8l4 4-4 4M19 12H9"/>',
    'plus': '<path d="M12 5v14M5 12h14"/>',
    'minus': '<path d="M5 12h14"/>',
    'up': '<path d="m6 14 6-6 6 6"/>',
    'down': '<path d="m6 10 6 6 6-6"/>',
    'close': '<path d="M6 6l12 12M18 6 6 18"/>',
    'receipt': '<path d="M6 3h12v18l-3-2-3 2-3-2-3 2z"/><path d="M9 8h6M9 12h6"/>',
    'alert': '<path d="M12 4 3 20h18z"/><path d="M12 10v4.5M12 17.5v.1"/>',
    'check': '<path d="m5 12.5 4.5 4.5L19 7.5"/>',
    'clock': '<circle cx="12" cy="12" r="8.5"/><path d="M12 7.5V12l3 2"/>',
    'gear': '<circle cx="12" cy="12" r="3"/><path d="M12 3v2.5M12 18.5V21M4.2 7.5l2.2 1.3M17.6 15.2l2.2 1.3M4.2 16.5l2.2-1.3M17.6 8.8l2.2-1.3"/>',
    'trash': '<path d="M4 7h16M9 7V4h6v3M6.5 7l1 13h9l1-13M10 11v5M14 11v5"/>',
    'trend': '<path d="m4 16 5-5 4 4 7-8"/><path d="M15 7h5v5"/>',
}


@register.simple_tag
def icon(name, size=22):
    """Inline SVG icon, drawn with the current text colour."""
    body = _ICONS.get(name, '')
    return format_html(
        '<svg class="ico" width="{0}" height="{0}" viewBox="0 0 24 24" '
        'fill="none" stroke="currentColor" stroke-width="1.8" '
        'stroke-linecap="round" stroke-linejoin="round" '
        'aria-hidden="true" focusable="false">{1}</svg>',
        size, mark_safe(body),
    )


# Round product badges: a stable colour per category, initials inside.
_BADGES = 7


@register.filter
def badge_tone(value):
    """Category name -> 0..6, same colour every time."""
    total = sum(ord(c) for c in str(value or ''))
    return total % _BADGES


@register.filter
def initials(value):
    words = [w for w in str(value or '').replace('-', ' ').split() if w]
    if not words:
        return '?'
    if len(words) == 1:
        return words[0][:2].capitalize()
    return (words[0][0] + words[1][0]).upper()


@register.filter
def short_fcfa(value):
    """1 250 000 -> '1,25 M', 48 500 -> '48,5 k', 900 -> '900'."""
    number = _number(value)
    if number is None:
        return ''
    n = abs(number)
    if n >= 1_000_000:
        text, unit = f'{number / 1_000_000:.2f}', ' M'
    elif n >= 10_000:
        text, unit = f'{number / 1000:.1f}', ' k'
    else:
        text, unit = f'{number:.0f}', ''
    if '.' in text:
        text = text.rstrip('0').rstrip('.')
    return text.replace('.', ',') + unit


@register.simple_tag
def static_v(path):
    """
    Static file URL with its last-change time, so a browser never keeps
    showing an old stylesheet after an update.
    """
    url = static(path)
    found = finders.find(path)
    if isinstance(found, str):
        try:
            return f'{url}?v={int(os.path.getmtime(found))}'
        except OSError:
            pass
    return url


@register.filter
def brand_custom(pub):
    """True when the pub changed its colours away from the defaults."""
    from core.setup_services import (
        DEFAULT_ACCENT, DEFAULT_DARK, safe_hex,
    )
    accent = safe_hex(getattr(pub, 'brand_accent', None), DEFAULT_ACCENT)
    dark = safe_hex(getattr(pub, 'brand_dark', None), DEFAULT_DARK)
    return (accent.lower(), dark.lower()) != (
        DEFAULT_ACCENT.lower(), DEFAULT_DARK.lower())


@register.simple_tag
def brand_style(pub):
    """The pub's two colours as CSS variables (re-checked at render).

    Always set on :root (the plain look). A pub that picked its own colours
    also gets them on the themed page, which would otherwise use the
    theme's own accent and menu colour.
    """
    from core.setup_services import (
        DEFAULT_ACCENT, DEFAULT_DARK, ink_for, safe_hex,
    )
    accent = safe_hex(getattr(pub, 'brand_accent', None), DEFAULT_ACCENT)
    dark = safe_hex(getattr(pub, 'brand_dark', None), DEFAULT_DARK)
    ink = ink_for(accent)
    css = ':root{{--gold:{};--gold-ink:{};--wine:{};}}'
    args = [accent, ink, dark]
    if brand_custom(pub):
        css += ('html.brand-custom[data-theme]{{--gold:{};--gold-ink:{};'
                '--wine:{};--wine-ink:#f3f3f3;--wine-mute:#c9c9c9;--side-bg:{};'
                '--side-ink:#f3f3f3;--side-mute:#c9c9c9;}}')
        args += [accent, ink, dark, dark]
    return format_html('<style>' + css + '</style>', *args)


@register.filter
def brand_dark(pub):
    from core.setup_services import DEFAULT_DARK, safe_hex
    return safe_hex(getattr(pub, 'brand_dark', None), DEFAULT_DARK)


@register.filter
def sub(value, other):
    """value - other, for decimals in templates."""
    try:
        return Decimal(str(value)) - Decimal(str(other))
    except (ArithmeticError, ValueError, TypeError):
        return ''

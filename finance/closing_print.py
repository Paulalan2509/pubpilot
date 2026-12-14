"""The closing sheet as plain text, for WhatsApp and for the ticket."""

from decimal import Decimal

SOURCE_LABELS = {
    'CASH': 'Espèces', 'MTN_MOMO': 'MTN MoMo', 'ORANGE_MOMO': 'Orange Money',
}


def _money(value, currency='FCFA'):
    number = Decimal(str(value))
    whole = f'{number:,.0f}'.replace(',', ' ')
    return f'{whole} {currency}'


def _signed(value, currency='FCFA'):
    number = Decimal(str(value))
    if number == 0:
        return _money(0, currency)
    sign = '+' if number > 0 else '-'
    return sign + _money(abs(number), currency)


def render_closing_text(*, pub, sheet):
    """A short French text of one closing."""
    closing = sheet['closing']
    cur = pub.currency or 'FCFA'
    summary = sheet['summary']
    out = [
        f'*{pub.name}*',
        'CLOTURE DE CAISSE',
        'Du ' + (closing.period_start.strftime('%d/%m/%Y %H:%M')
                 if closing.period_start else 'début')
        + ' au ' + closing.period_end.strftime('%d/%m/%Y %H:%M'),
        f'Clôturé par {closing.closed_by.get_username()}',
        '',
        f"Ventes : {summary['sales_count']} pour "
        f"{_money(summary['sales_total'], cur)}",
    ]
    if Decimal(summary['credit_given']):
        out.append(f"À crédit : {_money(summary['credit_given'], cur)}")
    for line in sheet['lines']:
        out += [
            '',
            f'*{SOURCE_LABELS.get(line.source, line.source)}*',
            f'Attendu : {_money(line.expected, cur)}',
            f'Compté : {_money(line.counted, cur)}',
            f'Écart : {_signed(line.difference, cur)}',
        ]
        if line.reason:
            out.append(f'Motif : {line.reason}')
    if closing.needs_review:
        out += ['', 'Écart important : à vérifier par le propriétaire.']
    return '\n'.join(out)

"""Daily closing screens. The rules live in finance/closing_services.py."""

import re
from decimal import Decimal, InvalidOperation
from urllib.parse import quote
from uuid import UUID, uuid4

from django.core.exceptions import ValidationError
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_POST

from accounts.models import PubMembership
from finance import closing_services as cs
from finance import register_services as rs
from finance.closing_print import render_closing_text
from finance.models import DailyClosing, MoneySource

from .access import pub_required

R = PubMembership.Role

SOURCE_LABELS = {
    'CASH': 'Espèces', 'MTN_MOMO': 'MTN MoMo', 'ORANGE_MOMO': 'Orange Money',
}

FR = {
    'Nothing has happened since the last closing.':
        "Rien ne s'est passé depuis la dernière clôture.",
    'Enter the counted amount for Cash, MTN MoMo and Orange Money.':
        'Saisissez le montant compté pour les trois modes de paiement.',
    'This request key has already been used.':
        'Cette demande a déjà été enregistrée.',
    'A reason is required.': 'Un motif est obligatoire.',
    'This closing is already reopened.': 'Cette clôture est déjà rouverte.',
    'Only the latest closing can be reopened.':
        'Seule la dernière clôture peut être rouverte.',
    'This closing was not flagged for review.':
        "Cette clôture n'a pas besoin de vérification.",
    'This closing has already been reviewed.':
        'Cette clôture a déjà été vérifiée.',
    'The tolerance is not a valid number.':
        "L'écart toléré n'est pas un nombre valide.",
    'The tolerance cannot be negative.':
        "L'écart toléré ne peut pas être négatif.",
    'The register is already open.': 'La caisse est déjà ouverte.',
    'The register is open again. Close it before reopening an earlier closing.':
        "La caisse est de nouveau ouverte. Clôturez-la avant de rouvrir une clôture plus ancienne.",
    'Amount cannot have more than 2 decimal places.':
        'Le montant ne peut pas avoir plus de 2 décimales.',
}


def _fr(message):
    if message in FR:
        return FR[message]
    if message.startswith('Counted amount for'):
        return ('Le montant compté doit être zéro ou plus, avec au plus '
                '2 décimales.')
    if 'still open' in message:
        return ("Des notes sont encore ouvertes. Terminez-les ou supprimez-"
                "les avant de clôturer.")
    if 'A reason is required for the difference' in message:
        return 'Un motif est obligatoire pour chaque écart.'
    if message.endswith('is too long.'):
        return 'Le texte est trop long.'
    return message


def _errors(exc):
    return [_fr(m) for m in
            (getattr(exc, 'messages', None) or [str(exc)])]


def _flash(request, errors=None, notice=None):
    if errors:
        request.session['flash_errors'] = errors
    if notice:
        request.session['flash_ok'] = [notice]


def _managers_only(request):
    if request.membership.role not in (R.OWNER, R.MANAGER):
        raise Http404


def _owner_only(request):
    if request.membership.role != R.OWNER:
        raise Http404


def _uuid(value):
    try:
        return UUID(str(value))
    except (ValueError, AttributeError, TypeError):
        return None


def _parse_amount(text):
    """'12 500', '12500,50' -> Decimal. None when it is not a number."""
    cleaned = re.sub(r'[\s  ]', '', text or '').replace(',', '.')
    if not cleaned:
        return None
    try:
        value = Decimal(cleaned)
    except InvalidOperation:
        return None
    return value if value.is_finite() else None


def _read_counts(post):
    """The three counts and reasons from the form, or French errors."""
    counted, raw, errors = {}, {}, []
    for source in MoneySource.values:
        label = SOURCE_LABELS[source]
        text = post.get(f'count_{source}', '')
        raw[source] = text
        if not text.strip():
            errors.append(f'Saisissez le montant compté : {label}.')
            continue
        value = _parse_amount(text)
        if value is None or value < 0:
            errors.append(f'Montant invalide pour {label}.')
            continue
        counted[source] = value
    reasons = {s: post.get(f'reason_{s}', '').strip()
               for s in MoneySource.values}
    return counted, raw, reasons, errors


def _history(request):
    rows = cs.list_closings(pub_id=request.pub.pk, user=request.user)
    latest = next(
        (c for c in rows if c.status == DailyClosing.Status.CLOSED), None)
    for c in rows:
        c.cash_diff = next(
            (l.difference for l in c.lines.all() if l.source == 'CASH'),
            Decimal('0'))
        c.total_diff = sum(
            (l.difference for l in c.lines.all()), Decimal('0'))
        c.is_latest = latest is not None and c.pk == latest.pk
    return rows


def _page_context(request, **extra):
    pub = request.pub
    try:
        preview = cs.preview_closing(pub_id=pub.pk, user=request.user)
        problem = ''
    except ValidationError as exc:
        preview, problem = None, _errors(exc)[0]
    summary = preview['summary'] if preview else {}
    spent = sum((Decimal(v) for v in
                 summary.get('expenses_by_category', {}).values()),
                Decimal('0'))
    context = {
        'preview': preview, 'problem': problem, 'spent': spent,
        'pending_total': (
            (preview['pending_expenses'] + preview['pending_movements'])
            if preview else 0),
        'history': _history(request),
        'is_owner': request.membership.role == R.OWNER,
        'tolerance': cs.get_closing_tolerance(pub),
        'sources': [(s, SOURCE_LABELS[s]) for s in MoneySource.values],
        'errors': request.session.pop('flash_errors', []),
        'notices': request.session.pop('flash_ok', []),
        'form': {}, 'step': 'count',
        'session': rs.get_open_session(pub),
        'register_required': rs.is_register_required(pub),
    }
    context.update(extra)
    return context


def _compare_rows(preview, counted, reasons):
    rows = []
    for source in MoneySource.values:
        expected = preview['expected'][source]
        diff = counted[source] - expected
        rows.append({
            'source': source, 'label': SOURCE_LABELS[source],
            'opening': preview['opening'][source],
            'expected': expected, 'counted': counted[source],
            'difference': diff, 'needs_reason': diff != 0,
            'big': abs(diff) > preview['tolerance'],
            'reason': reasons.get(source, ''),
        })
    return rows


def _compare_screen(request, counted, raw, reasons, errors=None, status=200):
    context = _page_context(request, step='compare', form=raw)
    if errors:
        context['errors'] = errors
    preview = context['preview']
    if preview is None:
        return render(request, 'web/closing/page.html', context, status=400)
    rows = _compare_rows(preview, counted, reasons)
    context.update({
        'rows': rows, 'key': uuid4(),
        'any_big': any(r['big'] for r in rows),
    })
    return render(request, 'web/closing/page.html', context, status=status)


@pub_required
def closing_page(request):
    _managers_only(request)
    if request.method != 'POST':
        return render(request, 'web/closing/page.html',
                      _page_context(request))

    step = request.POST.get('step')
    counted, raw, reasons, errors = _read_counts(request.POST)
    if errors:
        context = _page_context(request, form=raw)
        context['errors'] = errors
        return render(request, 'web/closing/page.html', context, status=400)

    if step != 'close':
        return _compare_screen(request, counted, raw, reasons)

    try:
        closing = cs.close_day(
            pub_id=request.pub.pk, user=request.user,
            counted={s: str(v) for s, v in counted.items()},
            reasons=reasons,
            idempotency_key=_uuid(request.POST.get('key')),
        )
    except ValidationError as exc:
        return _compare_screen(
            request, counted, raw, reasons, errors=_errors(exc), status=400)
    _flash(request, notice=(
        'Journée clôturée. Un écart important a été signalé au propriétaire.'
        if closing.needs_review else 'Journée clôturée.'))
    return redirect('web:closing_detail', closing_id=closing.pk)


def _get_closing(request, closing_id):
    return get_object_or_404(
        DailyClosing.objects.select_related(
            'closed_by', 'reviewed_by', 'reopened_by'),
        pk=closing_id, pub=request.pub)


def _sheet_context(request, closing):
    sheet = cs.closing_sheet(closing_id=closing.pk, user=request.user)
    summary = sheet['summary']
    latest = (
        DailyClosing.objects.filter(
            pub=request.pub, status=DailyClosing.Status.CLOSED)
        .order_by('-period_end').first()
    )
    spent = sum((Decimal(v) for v in
                 summary.get('expenses_by_category', {}).values()),
                Decimal('0'))
    flows = []
    for source in MoneySource.values:
        flows.append({
            'label': SOURCE_LABELS[source],
            'sales_in': summary['sales_in'][source],
            'refunds_out': summary['refunds_out'][source],
            'expenses_out': summary['expenses_out'][source],
            'movements_net': summary['movements_net'][source],
        })
    return {
        'closing': closing, 'lines': sheet['lines'], 'summary': summary,
        'spent': spent, 'flows': flows, 'sheet': sheet,
        'categories': summary.get('expenses_by_category', {}).items(),
        'can_reopen': (
            request.membership.role == R.OWNER and latest is not None
            and latest.pk == closing.pk
            and closing.status == DailyClosing.Status.CLOSED),
        'can_review': (
            request.membership.role == R.OWNER and closing.needs_review
            and closing.reviewed_at is None),
        'is_owner': request.membership.role == R.OWNER,
    }


@pub_required
def closing_detail(request, closing_id):
    _managers_only(request)
    closing = _get_closing(request, closing_id)
    context = _sheet_context(request, closing)
    context['errors'] = request.session.pop('flash_errors', [])
    context['notices'] = request.session.pop('flash_ok', [])
    return render(request, 'web/closing/detail.html', context)


@pub_required
def closing_print(request, closing_id):
    _managers_only(request)
    closing = _get_closing(request, closing_id)
    context = _sheet_context(request, closing)
    text = render_closing_text(pub=request.pub, sheet=context['sheet'])
    fmt = request.GET.get('format') or ''
    context.update({
        'text': text, 'pub': request.pub,
        'whatsapp_url': 'https://wa.me/?text=' + quote(text),
        'back': reverse('web:closing_detail', args=[closing.pk]),
        'fmt': 'a4' if fmt == 'a4' else 'ticket', 'explicit': bool(fmt),
        'no_auto': True,
    })
    return render(request, 'web/print/closing.html', context)


@pub_required
@require_POST
def closing_review(request, closing_id):
    _owner_only(request)
    closing = _get_closing(request, closing_id)
    try:
        cs.review_closing(closing_id=closing.pk, user=request.user)
    except ValidationError as exc:
        _flash(request, errors=_errors(exc))
    else:
        _flash(request, notice='Clôture marquée comme vérifiée.')
    return redirect('web:closing_detail', closing_id=closing.pk)


@pub_required
@require_POST
def closing_reopen(request, closing_id):
    _owner_only(request)
    closing = _get_closing(request, closing_id)
    try:
        cs.reopen_closing(
            closing_id=closing.pk, user=request.user,
            reason=request.POST.get('reason', ''))
    except ValidationError as exc:
        _flash(request, errors=_errors(exc))
        return redirect('web:closing_detail', closing_id=closing.pk)
    _flash(request, notice='Clôture rouverte. Vous pouvez clôturer à nouveau.')
    return redirect('web:closing')


@pub_required
@require_POST
def closing_tolerance(request):
    _owner_only(request)
    try:
        cs.set_closing_tolerance(
            pub_id=request.pub.pk, user=request.user,
            amount=request.POST.get('amount', ''),
            reason=request.POST.get('reason', '') or "Changé depuis l'écran",
        )
    except ValidationError as exc:
        _flash(request, errors=_errors(exc))
    else:
        _flash(request, notice='Écart toléré enregistré.')
    return redirect(reverse('web:closing') + '#reglages')


OPENERS = (R.OWNER, R.MANAGER, R.CASHIER)


def _open_context(request, **extra):
    context = {
        'sources': [(s, SOURCE_LABELS[s]) for s in MoneySource.values],
        'errors': [], 'form': {}, 'step': 'count',
        'session': rs.get_open_session(request.pub),
    }
    context.update(extra)
    return context


@pub_required
def register_open(request):
    if request.membership.role not in OPENERS:
        raise Http404
    pub = request.pub
    if request.method != 'POST':
        return render(request, 'web/closing/open.html', _open_context(request))

    counted, raw, reasons, errors = _read_counts(request.POST)
    if errors:
        return render(request, 'web/closing/open.html',
                      _open_context(request, form=raw, errors=errors),
                      status=400)
    try:
        preview = rs.preview_opening(pub_id=pub.pk, user=request.user)
    except ValidationError as exc:
        return render(request, 'web/closing/open.html',
                      _open_context(request, errors=_errors(exc)), status=400)

    rows = []
    for source in MoneySource.values:
        diff = counted[source] - preview['expected'][source]
        rows.append({
            'source': source, 'label': SOURCE_LABELS[source],
            'expected': preview['expected'][source],
            'counted': counted[source], 'difference': diff,
            'needs_reason': diff != 0,
            'big': abs(diff) > preview['tolerance'],
            'reason': reasons.get(source, ''),
        })

    if request.POST.get('step') == 'open':
        try:
            rs.open_register(
                pub_id=pub.pk, user=request.user,
                counted={s: str(v) for s, v in counted.items()},
                reasons=reasons,
                idempotency_key=_uuid(request.POST.get('key')))
        except ValidationError as exc:
            return render(request, 'web/closing/open.html', _open_context(
                request, step='compare', form=raw, rows=rows, key=uuid4(),
                tolerance=preview['tolerance'], errors=_errors(exc)),
                status=400)
        _flash(request, notice='Caisse ouverte. Bonne journée !')
        return redirect('web:sale_list')

    return render(request, 'web/closing/open.html', _open_context(
        request, step='compare', form=raw, rows=rows, key=uuid4(),
        tolerance=preview['tolerance']))


@pub_required
@require_POST
def register_requirement(request):
    _owner_only(request)
    enabled = request.POST.get('required') == 'on'
    rs.set_require_open_register(
        pub_id=request.pub.pk, user=request.user, enabled=enabled)
    _flash(request, notice=(
        'La vente est bloquée tant que la caisse n’est pas ouverte.'
        if enabled else 'La vente n’est plus bloquée par la caisse.'))
    return redirect(reverse('web:closing') + '#reglages')

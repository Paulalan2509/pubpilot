"""Screens for expenses and cash movements. Rules live in finance/."""

from datetime import timedelta
from uuid import UUID, uuid4

from django.core.exceptions import ValidationError
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_POST

from accounts.models import PubMembership
from finance import services as fin
from finance.models import (
    CashMovement,
    Expense,
    ExpenseCategory,
    MoneySource,
    Status,
)
from sales import credit_math

from .access import pub_required

R = PubMembership.Role

PERIODS = [
    ('today', "Aujourd'hui"),
    ('last_7_days', '7 jours'),
    ('last_30_days', '30 jours'),
]

# The services speak English; the screens show French.
FR = {
    'Amount is not a valid number.': "Le montant n'est pas un nombre valide.",
    'Amount must be greater than zero.': 'Le montant doit être supérieur à zéro.',
    'Amount cannot have more than 2 decimal places.':
        'Le montant ne peut pas avoir plus de 2 décimales.',
    'Choose Cash, MTN MoMo or Orange Money.':
        'Choisissez Espèces, MTN MoMo ou Orange Money.',
    'Choose an active category of this pub.': 'Choisissez une catégorie.',
    'Choose two different sources.': 'Choisissez deux sources différentes.',
    'Only a transfer has a destination.':
        "Seul un transfert a une destination.",
    'Unknown kind of money movement.': "Type de mouvement inconnu.",
    'Only a pending expense can be approved.':
        'Seule une dépense en attente peut être approuvée.',
    'Only a pending expense can be rejected.':
        'Seule une dépense en attente peut être refusée.',
    'Only a pending movement can be approved.':
        'Seul un mouvement en attente peut être approuvé.',
    'Only a pending movement can be rejected.':
        'Seul un mouvement en attente peut être refusé.',
    'Only an approved expense can be reversed.':
        'Seule une dépense approuvée peut être annulée.',
    'Only an approved movement can be reversed.':
        'Seul un mouvement approuvé peut être annulé.',
    'This expense has already been reversed.': 'Cette dépense est déjà annulée.',
    'This movement has already been reversed.':
        'Ce mouvement est déjà annulé.',
    'This category already exists.': 'Cette catégorie existe déjà.',
    'The threshold cannot be negative.': 'Le seuil ne peut pas être négatif.',
    'The threshold is not a valid number.': "Le seuil n'est pas un nombre valide.",
    'This request key has already been used.':
        'Cette demande a déjà été enregistrée.',
    'A description is required.': 'Une description est obligatoire.',
    'A reason is required.': 'Un motif est obligatoire.',
    'Name is required.': 'Le nom est obligatoire.',
}


def _fr(message):
    if message in FR:
        return FR[message]
    if message.startswith('A reference (receipt number'):
        return ('Une référence (numéro de reçu) est obligatoire au-dessus '
                'du seuil.')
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


def _uuid(value):
    try:
        return UUID(str(value))
    except (ValueError, AttributeError, TypeError):
        return None


def _is_manager_up(membership):
    return membership.role in (R.OWNER, R.MANAGER)


def _till_staff_only(request):
    if request.membership.role == R.EMPLOYEE:
        raise Http404


def _range(pub, key):
    today = credit_math.pub_today(pub)
    if key == 'last_7_days':
        return today - timedelta(days=6), today
    if key == 'last_30_days':
        return today - timedelta(days=29), today
    return today, today


def _decorate(rows, request, kind):
    """Say what the signed-in member may do with each row."""
    ids = [r.pk for r in rows]
    model = Expense if kind == 'depense' else CashMovement
    reversed_ids = set(
        model.objects.filter(reverses_id__in=ids)
        .values_list('reverses_id', flat=True)
    )
    manager_up = _is_manager_up(request.membership)
    for r in rows:
        r.is_reversed = r.pk in reversed_ids
        r.can_decide = (
            r.status == Status.PENDING
            and fin.can_decide(request.membership, request.user, r)
        )
        r.can_reverse = (
            manager_up and r.status == Status.APPROVED
            and r.kind != 'REVERSAL' and not r.is_reversed
        )
    return rows


@pub_required
def money_page(request):
    _till_staff_only(request)
    pub, user = request.pub, request.user
    manager_up = _is_manager_up(request.membership)
    key = request.GET.get('periode', 'today')
    if key not in dict(PERIODS):
        key = 'today'

    expenses = Expense.objects.filter(pub=pub).select_related(
        'category', 'recorded_by')
    movements = CashMovement.objects.filter(pub=pub).select_related(
        'recorded_by')
    if not manager_up:
        expenses = expenses.filter(recorded_by=user)
        movements = movements.filter(recorded_by=user)

    pending_e = _decorate(
        list(expenses.filter(status=Status.PENDING)), request, 'depense')
    pending_m = _decorate(
        list(movements.filter(status=Status.PENDING)), request, 'mouvement')
    recent_e = _decorate(
        list(expenses.exclude(status=Status.PENDING)[:20]), request, 'depense')
    recent_m = _decorate(
        list(movements.exclude(status=Status.PENDING)[:20]),
        request, 'mouvement')

    context = {
        'manager_up': manager_up,
        'pending_total': len(pending_e) + len(pending_m),
        'is_owner': request.membership.role == R.OWNER,
        'periods': PERIODS, 'period': key,
        'pending_expenses': pending_e, 'pending_movements': pending_m,
        'recent_expenses': recent_e, 'recent_movements': recent_m,
        'threshold': fin.get_approval_threshold(pub),
        'errors': request.session.pop('flash_errors', []),
        'notices': request.session.pop('flash_ok', []),
    }
    if manager_up:
        start, end = _range(pub, key)
        report = fin.expense_report(
            pub_id=pub.pk, user=user, start=start, end=end)
        position = fin.money_position(pub_id=pub.pk, user=user)
        context['report'] = report
        context['balances'] = [
            {'label': label, 'value': position[code]['closing'],
             'negative': position[code]['is_negative']}
            for code, label in MoneySource.choices
        ]
    if context['is_owner']:
        context['categories'] = ExpenseCategory.objects.filter(
            pub=pub).order_by('name')
    return render(request, 'web/money/page.html', context)


def _expense_form_context(request, errors=None, form=None, status=200):
    return render(request, 'web/money/expense_new.html', {
        'categories': ExpenseCategory.objects.filter(
            pub=request.pub, is_active=True),
        'sources': MoneySource.choices,
        'threshold': fin.get_approval_threshold(request.pub),
        'key': uuid4(),
        'errors': errors or [], 'form': form or {},
    }, status=status)


@pub_required
def expense_new(request):
    _till_staff_only(request)
    if request.method == 'POST':
        p = request.POST
        try:
            e = fin.record_expense(
                pub_id=request.pub.pk, user=request.user,
                category_id=p.get('category') or None,
                source=p.get('source', ''), amount=p.get('amount', ''),
                description=p.get('description', ''),
                reference=p.get('reference', ''),
                idempotency_key=_uuid(p.get('key')),
            )
        except (ValidationError, ValueError) as exc:
            return _expense_form_context(
                request, _errors(exc), dict(p.items()), 400)
        _flash(request, notice=(
            'Dépense enregistrée. Elle attend une approbation.'
            if e.status == Status.PENDING else 'Dépense enregistrée.'))
        return redirect('web:money')
    return _expense_form_context(request)


def _movement_form_context(request, errors=None, form=None, status=200):
    kinds = [(v, l) for v, l in CashMovement.Kind.choices
             if v != CashMovement.Kind.REVERSAL]
    return render(request, 'web/money/movement_new.html', {
        'kinds': kinds, 'sources': MoneySource.choices,
        'threshold': fin.get_approval_threshold(request.pub),
        'key': uuid4(),
        'errors': errors or [], 'form': form or {},
    }, status=status)


@pub_required
def movement_new(request):
    _till_staff_only(request)
    if request.method == 'POST':
        p = request.POST
        try:
            m = fin.record_movement(
                pub_id=request.pub.pk, user=request.user,
                kind=p.get('kind', ''), source=p.get('source', ''),
                amount=p.get('amount', ''), reason=p.get('reason', ''),
                destination=p.get('destination', ''),
                reference=p.get('reference', ''),
                idempotency_key=_uuid(p.get('key')),
            )
        except (ValidationError, ValueError) as exc:
            return _movement_form_context(
                request, _errors(exc), dict(p.items()), 400)
        _flash(request, notice=(
            'Mouvement enregistré. Il attend une approbation.'
            if m.status == Status.PENDING else 'Mouvement enregistré.'))
        return redirect('web:money')
    return _movement_form_context(request)


ACTIONS = {
    ('depense', 'approuver'): (fin.approve_expense, 'expense_id', False,
                               'Dépense approuvée.'),
    ('depense', 'refuser'): (fin.reject_expense, 'expense_id', True,
                             'Dépense refusée.'),
    ('depense', 'annuler'): (fin.reverse_expense, 'expense_id', True,
                             'Dépense annulée. L\'argent est rendu à sa source.'),
    ('mouvement', 'approuver'): (fin.approve_movement, 'movement_id', False,
                                 'Mouvement approuvé.'),
    ('mouvement', 'refuser'): (fin.reject_movement, 'movement_id', True,
                               'Mouvement refusé.'),
    ('mouvement', 'annuler'): (fin.reverse_movement, 'movement_id', True,
                               'Mouvement annulé.'),
}


@pub_required
@require_POST
def money_action(request, kind, obj_id, action):
    _till_staff_only(request)
    spec = ACTIONS.get((kind, action))
    if spec is None:
        raise Http404
    model = Expense if kind == 'depense' else CashMovement
    obj = get_object_or_404(model, pk=obj_id, pub=request.pub)
    func, arg, needs_reason, done = spec
    kwargs = {arg: obj.pk, 'user': request.user}
    if needs_reason:
        kwargs['reason'] = request.POST.get('reason', '')
    try:
        func(**kwargs)
    except ValidationError as exc:
        _flash(request, errors=_errors(exc))
    else:
        _flash(request, notice=done)
    return redirect('web:money')


def _owner_only(view):
    def wrapper(request, *args, **kwargs):
        if request.membership.role != R.OWNER:
            raise Http404
        return view(request, *args, **kwargs)
    wrapper.__name__ = view.__name__
    return wrapper


@pub_required
@_owner_only
@require_POST
def money_threshold(request):
    try:
        fin.set_approval_threshold(
            pub_id=request.pub.pk, user=request.user,
            amount=request.POST.get('amount', ''),
            reason=request.POST.get('reason', '') or 'Changé depuis l\'écran',
        )
    except ValidationError as exc:
        _flash(request, errors=_errors(exc))
    else:
        _flash(request, notice='Seuil d\'approbation enregistré.')
    return redirect(reverse('web:money') + '#reglages')


@pub_required
@_owner_only
@require_POST
def money_category_add(request):
    try:
        fin.create_category(
            pub_id=request.pub.pk, user=request.user,
            name=request.POST.get('name', ''),
        )
    except ValidationError as exc:
        _flash(request, errors=_errors(exc))
    else:
        _flash(request, notice='Catégorie ajoutée.')
    return redirect(reverse('web:money') + '#reglages')

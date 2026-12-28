"""
Opening the register. The person who starts the day counts the money in
each source; the system compares it with what it expects (the last
closing's count plus everything that moved since) and records any
difference. The daily closing then starts from the counted amounts.

- Owner, manager and cashier may open. One register is open at a time.
- A difference needs a reason; a large one warns the owner.
- The owner can make "open the register first" compulsory for selling.
"""

from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import transaction

from accounts.models import PubMembership
from accounts.permissions import require_pub_roles
from core.audit import record_audit_event
from core.models import Notification, Pub, PubSetting
from core.notifications import notify_owners
from sales import credit_math

from .closing_services import (
    _counted_amount, _last_closing, _s, get_closing_tolerance,
)
from .models import MoneySource, RegisterSession
from .services import _clean, _flows_between, _lock_pub, _net

R = PubMembership.Role
OPENERS = (R.OWNER, R.MANAGER, R.CASHIER)


def get_open_session(pub):
    return (
        RegisterSession.objects.filter(pub=pub, closing__isnull=True)
        .select_related('opened_by').first()
    )


def is_register_required(pub):
    setting = PubSetting.objects.filter(pub=pub).first()
    return bool(setting and setting.require_open_register)


def require_register_open(*, pub_id):
    """Called before a sale starts. Does nothing unless the owner asked."""
    pub = Pub.objects.filter(pk=pub_id).first()
    if pub and is_register_required(pub) and get_open_session(pub) is None:
        raise ValidationError(
            'La caisse est fermée. Ouvrez la caisse avant de vendre.')


def expected_at_opening(pub):
    """Per source: last counted amount plus all movements since."""
    last = _last_closing(pub)
    first = last.period_end if last else None
    base = {s: Decimal('0') for s in MoneySource.values}
    if last:
        for line in last.lines.all():
            base[line.source] = line.counted
    flows = _flows_between(pub, first, credit_math.now())
    return {s: base[s] + _net(flows[s]) for s in MoneySource.values}


def preview_opening(*, pub_id, user):
    require_pub_roles(pub_id=pub_id, user=user, allowed_roles=OPENERS)
    pub = Pub.objects.get(pk=pub_id)
    if get_open_session(pub) is not None:
        raise ValidationError('The register is already open.')
    return {
        'expected': expected_at_opening(pub),
        'tolerance': get_closing_tolerance(pub),
    }


@transaction.atomic
def open_register(*, pub_id, user, counted, reasons=None, idempotency_key=None):
    require_pub_roles(pub_id=pub_id, user=user, allowed_roles=OPENERS)
    pub = _lock_pub(pub_id)

    if idempotency_key is not None:
        existing = RegisterSession.objects.filter(
            idempotency_key=idempotency_key).first()
        if existing is not None:
            if existing.opened_by_id != user.pk or existing.pub_id != pub.pk:
                raise ValidationError('This request key has already been used.')
            return existing

    if get_open_session(pub) is not None:
        raise ValidationError('The register is already open.')

    counted = counted or {}
    reasons = reasons or {}
    if set(counted) != set(MoneySource.values):
        raise ValidationError(
            'Enter the counted amount for Cash, MTN MoMo and Orange Money.')
    amounts = {s: _counted_amount(s, counted[s]) for s in MoneySource.values}

    expected = expected_at_opening(pub)
    tolerance = get_closing_tolerance(pub)
    needs_review = False
    clean_reasons = {}
    for source in MoneySource.values:
        diff = amounts[source] - expected[source]
        reason = _clean(
            reasons.get(source, ''), f'The reason for {source}',
            required=False, max_length=500)
        if diff != 0 and not reason:
            raise ValidationError(
                f'{source}: counted {amounts[source]} but expected '
                f'{expected[source]}. A reason is required for the difference.')
        if reason:
            clean_reasons[source] = reason
        if abs(diff) > tolerance:
            needs_review = True

    session = RegisterSession.objects.create(
        pub=pub, opened_by=user, opened_at=credit_math.now(),
        expected={s: _s(v) for s, v in expected.items()},
        counted={s: _s(v) for s, v in amounts.items()},
        reasons=clean_reasons, needs_review=needs_review,
        idempotency_key=idempotency_key,
    )
    record_audit_event(
        pub=pub, actor=user,
        action='register.opened_flagged' if needs_review else 'register.opened',
        obj=session,
        after={'expected': session.expected, 'counted': session.counted},
    )
    if needs_review:
        big = [
            f'{s}: {_s(amounts[s] - expected[s])}' for s in MoneySource.values
            if abs(amounts[s] - expected[s]) > tolerance
        ]
        notify_owners(
            pub=pub, kind=Notification.Kind.CLOSING,
            title="Ouverture de caisse avec écart important",
            body=' ; '.join(big) + f'. Par {user.get_username()}.',
            dedupe_key=f'register_flagged:{session.pk}', obj=session,
        )
    return session


@transaction.atomic
def set_require_open_register(*, pub_id, user, enabled):
    """Owner only."""
    require_pub_roles(pub_id=pub_id, user=user, allowed_roles=(R.OWNER,))
    pub = _lock_pub(pub_id)
    setting, _ = PubSetting.objects.select_for_update().get_or_create(pub=pub)
    before = setting.require_open_register
    setting.require_open_register = bool(enabled)
    setting.save(update_fields=['require_open_register', 'updated_at'])
    record_audit_event(
        pub=pub, actor=user, action='register.requirement_changed',
        obj=setting, reason="Changé depuis l'écran",
        before={'required': before}, after={'required': bool(enabled)},
    )
    return setting

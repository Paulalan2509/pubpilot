import re
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Q

from accounts.models import PubMembership
from accounts.permissions import (
    require_active_pub_member,
    require_pub_roles,
)
from core.audit import record_audit_event
from core.models import Notification, Pub
from core.notifications import notify_owners

from .models import Customer

OWNER_ONLY = [PubMembership.Role.OWNER]


def normalize_phone(raw):
    """
    Turn a Cameroon phone number into +237XXXXXXXXX.

    Accepts local numbers (699123456), numbers with 237, +237 or 00237,
    and spaces, dots, dashes or brackets. Mobile and landline numbers
    start with 6 or 2 and have nine digits.
    """

    text = re.sub(r'[\s\-\.\(\)]', '', str(raw or ''))

    if text.startswith('+'):
        text = text[1:]
    elif text.startswith('00'):
        text = text[2:]

    if not text.isdigit():
        raise ValidationError('Enter a valid Cameroon phone number.')

    if text.startswith('237') and len(text) == 12:
        text = text[3:]

    if not re.fullmatch(r'[26]\d{8}', text):
        raise ValidationError(
            'Enter a valid Cameroon phone number '
            '(9 digits starting with 6 or 2).'
        )

    return f'+237{text}'


def _lock_customer(customer_id):
    try:
        return (
            Customer.objects
            .select_for_update(of=('self',))
            .select_related('pub')
            .get(pk=customer_id)
        )
    except Customer.DoesNotExist:
        raise ValidationError('Customer not found.')


def _parse_limit(value):
    try:
        limit = Decimal(str(value))
    except Exception:
        raise ValidationError('The credit limit is not a valid number.')

    if not limit.is_finite() or limit < 0:
        raise ValidationError('The credit limit cannot be negative.')

    if limit.as_tuple().exponent < -2:
        raise ValidationError(
            'The credit limit cannot have more than 2 decimal places.'
        )

    return limit


def _parse_term(value):
    try:
        days = int(str(value))
    except Exception:
        raise ValidationError('The credit term must be a whole number of days.')

    if not 1 <= days <= 365:
        raise ValidationError('The credit term must be between 1 and 365 days.')

    return days


def find_possible_duplicates(*, pub_id, user, name='', phone=''):
    """
    Customers who might be the same person: same phone number or same
    name (ignoring case). Nothing is ever merged automatically.
    """

    require_active_pub_member(pub_id=pub_id, user=user)

    query = Q(pk__in=[])

    if (name or '').strip():
        query |= Q(name__iexact=name.strip())

    if (phone or '').strip():
        try:
            query |= Q(phone=normalize_phone(phone))
        except ValidationError:
            pass

    return list(Customer.objects.filter(pub_id=pub_id).filter(query))


@transaction.atomic
def register_customer(*, pub_id, user, name, phone, notes=''):
    """
    Register a customer. Any active member may do this. The customer
    starts PENDING with no credit until the owner approves them.
    """

    pub = Pub.objects.filter(pk=pub_id, is_active=True).first()

    if pub is None:
        raise ValidationError('Active pub not found.')

    require_active_pub_member(pub_id=pub.pk, user=user)

    name = (name or '').strip()

    if not name:
        raise ValidationError('The customer name is required.')

    if len(name) > 200:
        raise ValidationError('The customer name is too long.')

    phone = normalize_phone(phone)

    existing = Customer.objects.filter(pub=pub, phone=phone).first()

    if existing is not None:
        raise ValidationError(
            f'A customer with this phone number already exists: '
            f'{existing.name}.'
        )

    try:
        with transaction.atomic():
            customer = Customer.objects.create(
                pub=pub,
                name=name,
                phone=phone,
                notes=(notes or '').strip(),
                created_by=user,
            )
            notify_owners(
                pub=pub, kind=Notification.Kind.APPROVAL_NEEDED,
                title=f'Client à approuver : {customer.name}',
                body=f'{customer.phone}, enregistré par '
                     f'{user.get_username()}.',
                dedupe_key=f'customer_pending:{customer.pk}', obj=customer,
            )
            return customer
    except IntegrityError:
        raise ValidationError(
            'A customer with this phone number already exists.'
        )


@transaction.atomic
def approve_customer(*, customer_id, user, credit_limit, credit_term_days=14):
    """Owner only: approve a pending customer for credit."""

    customer = _lock_customer(customer_id)

    require_pub_roles(
        pub_id=customer.pub_id, user=user, allowed_roles=OWNER_ONLY,
    )

    if customer.status != Customer.Status.PENDING:
        raise ValidationError('Only a pending customer can be approved.')

    limit = _parse_limit(credit_limit)
    days = _parse_term(credit_term_days)

    from django.utils import timezone

    customer.status = Customer.Status.APPROVED
    customer.credit_limit = limit
    customer.credit_term_days = days
    customer.approved_by = user
    customer.approved_at = timezone.now()
    customer.save(update_fields=[
        'status', 'credit_limit', 'credit_term_days',
        'approved_by', 'approved_at', 'updated_at',
    ])

    record_audit_event(
        pub=customer.pub,
        actor=user,
        action='customer.approved',
        obj=customer,
        before={'status': Customer.Status.PENDING},
        after={
            'status': Customer.Status.APPROVED,
            'credit_limit': limit,
            'credit_term_days': days,
        },
    )

    return customer


@transaction.atomic
def set_credit_terms(
    *, customer_id, user, reason, credit_limit=None, credit_term_days=None,
):
    """Owner only: change an approved customer's limit or due period."""

    customer = _lock_customer(customer_id)

    require_pub_roles(
        pub_id=customer.pub_id, user=user, allowed_roles=OWNER_ONLY,
    )

    reason = (reason or '').strip()

    if not reason:
        raise ValidationError('A reason is required to change credit terms.')

    if customer.status == Customer.Status.PENDING:
        raise ValidationError('Approve the customer first.')

    if credit_limit is None and credit_term_days is None:
        raise ValidationError('Nothing to change.')

    before = {
        'credit_limit': customer.credit_limit,
        'credit_term_days': customer.credit_term_days,
    }

    if credit_limit is not None:
        customer.credit_limit = _parse_limit(credit_limit)

    if credit_term_days is not None:
        customer.credit_term_days = _parse_term(credit_term_days)

    customer.save(update_fields=[
        'credit_limit', 'credit_term_days', 'updated_at',
    ])

    record_audit_event(
        pub=customer.pub,
        actor=user,
        action='customer.terms_changed',
        obj=customer,
        reason=reason,
        before=before,
        after={
            'credit_limit': customer.credit_limit,
            'credit_term_days': customer.credit_term_days,
        },
    )

    return customer


@transaction.atomic
def block_customer(*, customer_id, user, reason):
    """Owner only: stop all new credit for an approved customer."""

    customer = _lock_customer(customer_id)

    require_pub_roles(
        pub_id=customer.pub_id, user=user, allowed_roles=OWNER_ONLY,
    )

    reason = (reason or '').strip()

    if not reason:
        raise ValidationError('A reason is required to block a customer.')

    if customer.status != Customer.Status.APPROVED:
        raise ValidationError('Only an approved customer can be blocked.')

    customer.status = Customer.Status.BLOCKED
    customer.save(update_fields=['status', 'updated_at'])

    record_audit_event(
        pub=customer.pub,
        actor=user,
        action='customer.blocked',
        obj=customer,
        reason=reason,
        before={'status': Customer.Status.APPROVED},
        after={'status': Customer.Status.BLOCKED},
    )

    return customer


@transaction.atomic
def unblock_customer(*, customer_id, user, reason):
    """Owner only: allow a blocked customer to have credit again."""

    customer = _lock_customer(customer_id)

    require_pub_roles(
        pub_id=customer.pub_id, user=user, allowed_roles=OWNER_ONLY,
    )

    reason = (reason or '').strip()

    if not reason:
        raise ValidationError('A reason is required to unblock a customer.')

    if customer.status != Customer.Status.BLOCKED:
        raise ValidationError('This customer is not blocked.')

    customer.status = Customer.Status.APPROVED
    customer.save(update_fields=['status', 'updated_at'])

    record_audit_event(
        pub=customer.pub,
        actor=user,
        action='customer.unblocked',
        obj=customer,
        reason=reason,
        before={'status': Customer.Status.BLOCKED},
        after={'status': Customer.Status.APPROVED},
    )

    return customer

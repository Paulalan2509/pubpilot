"""
In-app notifications (an inbox with read/unread).

Alerts go to the active owner(s) of the pub. They are created inside
the same transaction as the event they report, and a dedupe key stops
the same alert reaching the same person twice.
"""

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.utils import timezone

from accounts.models import PubMembership

from .models import Notification


def notify_owners(*, pub, kind, title, dedupe_key, body='', obj=None):
    """
    Alert every active owner of the pub. Safe to call twice with the
    same dedupe_key: the second call creates nothing.
    Returns the list of notifications actually created.
    """
    if not transaction.get_connection().in_atomic_block:
        raise RuntimeError('notify_owners must be called inside a transaction.')

    owners = PubMembership.objects.filter(
        pub=pub, role=PubMembership.Role.OWNER, is_active=True,
    ).select_related('user')

    created = []
    for membership in owners:
        try:
            with transaction.atomic():
                created.append(Notification.objects.create(
                    pub=pub, recipient=membership.user, kind=kind,
                    title=title[:200], body=body, dedupe_key=dedupe_key,
                    object_type=obj._meta.label_lower if obj else '',
                    object_id=str(obj.pk) if obj else '',
                ))
        except IntegrityError:
            pass  # already sent
    return created


def _require_member(pub_id, user):
    return PubMembership.objects.filter(
        pub_id=pub_id, user=user, is_active=True,
    ).exists()


def list_notifications(*, pub_id, user, unread_only=False, limit=50):
    """Your own notifications for this pub, newest first."""
    if not _require_member(pub_id, user):
        raise ValidationError('You are not an active member of this pub.')
    qs = Notification.objects.filter(pub_id=pub_id, recipient=user)
    if unread_only:
        qs = qs.filter(read_at__isnull=True)
    return list(qs[: max(1, min(int(limit), 200))])


def unread_count(*, pub_id, user):
    if not _require_member(pub_id, user):
        raise ValidationError('You are not an active member of this pub.')
    return Notification.objects.filter(
        pub_id=pub_id, recipient=user, read_at__isnull=True,
    ).count()


@transaction.atomic
def mark_read(*, notification_id, user):
    """Mark one of your own notifications as read."""
    note = Notification.objects.select_for_update().filter(
        pk=notification_id, recipient=user,
    ).first()
    if note is None:
        raise ValidationError('Notification not found.')
    if not _require_member(note.pub_id, user):
        raise ValidationError('You are not an active member of this pub.')
    if note.read_at is None:
        note.read_at = timezone.now()
        note.save(update_fields=['read_at'])
    return note


@transaction.atomic
def mark_all_read(*, pub_id, user):
    if not _require_member(pub_id, user):
        raise ValidationError('You are not an active member of this pub.')
    return Notification.objects.filter(
        pub_id=pub_id, recipient=user, read_at__isnull=True,
    ).update(read_at=timezone.now())

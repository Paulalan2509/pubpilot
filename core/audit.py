from django.db import transaction

from .models import AuditEvent


def record_audit_event(
    *,
    pub,
    actor,
    action,
    obj,
    reason='',
    before=None,
    after=None,
):
    """
    Record a sensitive action in the audit trail.

    Must be called inside the same transaction as the action itself.
    If it is called outside a transaction, it raises instead of
    silently writing a record that could outlive a rolled-back action.
    """

    if not transaction.get_connection().in_atomic_block:
        raise RuntimeError(
            'record_audit_event must be called inside transaction.atomic().'
        )

    return AuditEvent.objects.create(
        pub=pub,
        actor=actor,
        action=action,
        object_type=obj._meta.label_lower,
        object_id=str(obj.pk),
        reason=(reason or '').strip(),
        before=before,
        after=after,
    )
from django.core.exceptions import ValidationError

from .models import PubMembership


def require_active_pub_member(*, pub_id, user):
    """Allow any active member of the pub, whatever their role."""

    membership = PubMembership.objects.filter(
        pub_id=pub_id,
        user=user,
        is_active=True,
    ).first()

    if membership is None:
        raise ValidationError(
            'You are not an active member of this pub.'
        )

    return membership


def require_pub_roles(*, pub_id, user, allowed_roles):
    """
    Require an active membership in this pub with one of the
    allowed roles.
    """

    membership = require_active_pub_member(pub_id=pub_id, user=user)

    if membership.role not in allowed_roles:
        raise ValidationError(
            'You do not have permission to perform this action.'
        )

    return membership
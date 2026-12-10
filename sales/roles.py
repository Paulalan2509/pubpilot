"""Who may do what with a note, in one place."""

from django.core.exceptions import ValidationError

from accounts.models import PubMembership

R = PubMembership.Role

# Taking payment and closing a note happens at the till. A waitress
# never does either.
PAYER_ROLES = [R.OWNER, R.MANAGER, R.CASHIER]


def require_own_note(membership, sale, user):
    """A waitress only works on the notes she opened herself."""
    if membership.role == R.EMPLOYEE and sale.opened_by_id != user.pk:
        raise ValidationError(
            'Cette note a été ouverte par une autre personne.'
        )

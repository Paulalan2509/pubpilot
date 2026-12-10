from functools import wraps

from django.contrib.auth.decorators import login_required
from django.shortcuts import redirect

from accounts.models import PubMembership
from core.models import Notification

R = PubMembership.Role


def pub_required(view):
    """
    Signed in, with a pub chosen that the user is still an active
    member of. Sets request.pub and request.membership. Screens only
    call services, which check the role again on their own.
    """

    @wraps(view)
    @login_required
    def wrapper(request, *args, **kwargs):
        membership = None
        pub_id = request.session.get('pub_id')
        if pub_id:
            membership = (
                PubMembership.objects.select_related('pub')
                .filter(pub_id=pub_id, user=request.user, is_active=True)
                .first()
            )
        if membership is None:
            request.session.pop('pub_id', None)
            return redirect('web:pub_switch')
        request.membership = membership
        request.pub = membership.pub
        request.unread_count = Notification.objects.filter(
            pub_id=membership.pub_id, recipient=request.user,
            read_at__isnull=True,
        ).count()
        return view(request, *args, **kwargs)

    return wrapper


def is_payer(membership):
    """Cashier, manager or owner: may take payment at the till."""
    return membership.role in (R.OWNER, R.MANAGER, R.CASHIER)


def is_manager_or_owner(membership):
    return membership.role in (R.OWNER, R.MANAGER)

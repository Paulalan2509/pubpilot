from django.db import transaction

from core.models import Notification, Pub
from core.notifications import notify_owners
from customers.models import Customer

from . import credit_math


@transaction.atomic
def send_overdue_credit_alerts(pub):
    """
    Alert the owner once when a customer's debt becomes overdue, then
    once a week while it stays unpaid. Safe to run as often as you
    like (for example every night): a repeat run sends nothing new.
    Nothing is sent to the customer.
    """
    today = credit_math.pub_today(pub)
    sent = []

    for customer in Customer.objects.filter(pub=pub):
        overdue = [
            e for e in credit_math.customer_position(customer)['entries']
            if e['overdue']
        ]
        if not overdue:
            continue

        oldest = min(e['due_date'] for e in overdue)
        weeks = (today - oldest).days // 7
        total = sum(e['balance'] for e in overdue)
        title = (
            f'Crédit en retard : {customer.name}' if weeks == 0
            else f'Rappel crédit en retard : {customer.name}'
        )
        sent += notify_owners(
            pub=pub, kind=Notification.Kind.OVERDUE_CREDIT, title=title,
            body=f'{total} FCFA en retard depuis le {oldest}.',
            dedupe_key=f'overdue:{customer.pk}:{oldest}:{weeks}',
            obj=customer,
        )
    return sent

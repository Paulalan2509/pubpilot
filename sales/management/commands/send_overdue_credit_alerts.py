from django.core.management.base import BaseCommand

from core.models import Pub
from sales.credit_alerts import send_overdue_credit_alerts


class Command(BaseCommand):
    help = 'Alert owners about overdue customer credit (run nightly).'

    def handle(self, *args, **options):
        for pub in Pub.objects.all():
            sent = send_overdue_credit_alerts(pub)
            self.stdout.write(f'{pub.name}: {len(sent)} alert(s).')

from django.core.management.base import BaseCommand

from core.models import Pub
from finance.services import ensure_default_categories


class Command(BaseCommand):
    help = 'Create the default expense categories for every pub.'

    def handle(self, *args, **options):
        for pub in Pub.objects.all():
            created = ensure_default_categories(pub)
            self.stdout.write(f'{pub.name}: {created} category(ies) added.')

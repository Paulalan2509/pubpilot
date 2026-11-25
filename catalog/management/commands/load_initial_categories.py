from django.core.management.base import BaseCommand, CommandError

from catalog.models import Category
from core.models import Pub


CATEGORIES = [
    {
        'name': 'Bières',
        'description': 'Bières en bouteilles, canettes et pression.',
    },
    {
        'name': 'Vins',
        'description': 'Vins rouges, blancs et rosés.',
    },
    {
        'name': 'Spiritueux',
        'description': 'Whisky, vodka, gin, rhum, cognac et autres spiritueux.',
    },
    {
        'name': 'Champagnes',
        'description': 'Champagnes et vins effervescents.',
    },
    {
        'name': 'Boissons gazeuses',
        'description': 'Sodas et autres boissons gazeuses.',
    },
    {
        'name': 'Eaux',
        'description': 'Eaux minérales plates et gazeuses.',
    },
    {
        'name': 'Jus et boissons',
        'description': 'Jus de fruits et boissons non gazeuses.',
    },
    {
        'name': 'Snacks et amuse-bouches',
        'description': 'Cacahuètes, chips et petites collations.',
    },
    {
        'name': 'Restauration',
        'description': 'Repas et plats préparés.',
    },
    {
        'name': 'Autres',
        'description': 'Autres produits vendus par le pub.',
    },
]


class Command(BaseCommand):
    help = 'Load the initial product categories for the pub.'

    def handle(self, *args, **options):
        pubs = Pub.objects.filter(is_active=True)

        if pubs.count() != 1:
            raise CommandError(
                'Expected exactly one active pub. '
                'Cannot determine which pub should receive the categories.'
            )

        pub = pubs.first()

        created_count = 0
        existing_count = 0

        for category_data in CATEGORIES:
            category, created = Category.objects.get_or_create(
                pub=pub,
                name=category_data['name'],
                defaults={
                    'description': category_data['description'],
                },
            )

            if created:
                created_count += 1
                self.stdout.write(
                    self.style.SUCCESS(
                        f'Created: {category.name}'
                    )
                )
            else:
                existing_count += 1
                self.stdout.write(
                    f'Already exists: {category.name}'
                )

        self.stdout.write(
            self.style.SUCCESS(
                f'Finished for {pub.name}. '
                f'Created: {created_count}, '
                f'Already existed: {existing_count}'
            )
        )
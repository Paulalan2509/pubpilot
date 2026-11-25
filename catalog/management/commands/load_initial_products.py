from django.core.management.base import BaseCommand, CommandError

from catalog.models import Category, Product, Unit
from core.models import Pub


PRODUCTS = {
    'Bières': [
        '"33" Export',
        'Mutzig',
        'Castel Beer',
        'Beaufort Lager',
        'Beaufort Light',
        'MBOA',
        'Manyan',
        'Isenbeck Premium',
        'Castel Milk Stout',
        'Pelforth',
        'Amstel Cameroon',
        'Tuborg',
        'Kadji Beer',
        'Petite Guinness',
        'Grande Guinness',
        'Harp Premium',
        'Heineken',
        'Doppel Munich',
        'Corona',
        'Desperados',
    ],

    'Autres boissons alcoolisées': [
        'Orijin',
        'Smirnoff Ice',
        'Smirnoff Black',
        'Booster Whisky Cola',
    ],

    'Spiritueux': [
        'Whisky',
        'Vodka',
        'Gin',
        'Rhum',
    ],

    'Vins': [
        'Vin rouge',
        'Vin blanc',
        'Vin rosé',
    ],

    'Champagnes': [
        'Champagne',
    ],

    'Boissons gazeuses': [
        'Coca-Cola',
        'Fanta',
        'Sprite',
    ],

    'Eaux': [
        'Eau minérale',
    ],

    'Jus et boissons': [
        'Jus de fruits',
    ],

    'Snacks et amuse-bouches': [
        'Cacahuètes',
        'Chips',
    ],
}


CATEGORY_DESCRIPTIONS = {
    'Autres boissons alcoolisées': (
        'Boissons alcoolisées autres que les bières classiques.'
    ),
}


def get_stock_unit(category_name):
    """
    Select the initial inventory measurement unit.

    These are starting choices. Packaging details will be
    configured for each actual product later.
    """

    if category_name == 'Spiritueux':
        return 'ML'

    if category_name in ('Vins', 'Champagnes'):
        return 'BOTTLE'

    return 'PIECE'


class Command(BaseCommand):
    help = 'Load the initial product catalogue for the pub.'

    def handle(self, *args, **options):
        pubs = Pub.objects.filter(is_active=True)

        if pubs.count() != 1:
            raise CommandError(
                'Expected exactly one active pub. '
                'Cannot determine which pub should receive products.'
            )

        pub = pubs.first()

        created_count = 0
        existing_count = 0

        for category_name, product_names in PRODUCTS.items():

            category, _ = Category.objects.get_or_create(
                pub=pub,
                name=category_name,
                defaults={
                    'description': CATEGORY_DESCRIPTIONS.get(
                        category_name, ''
                    )
                }
            )

            if not category.is_active:
                raise CommandError(
                    f'The category "{category_name}" is inactive.'
                )

            unit_code = get_stock_unit(category_name)

            try:
                stock_unit = Unit.objects.get(code=unit_code)
            except Unit.DoesNotExist:
                raise CommandError(
                    f'Measurement unit "{unit_code}" does not exist.'
                )

            for product_name in product_names:

                product, created = Product.objects.get_or_create(
                    pub=pub,
                    name=product_name,
                    defaults={
                        'category': category,
                        'stock_unit': stock_unit,
                        'track_inventory': True,
                        'is_active': True,
                    }
                )

                if created:
                    created_count += 1

                    self.stdout.write(
                        self.style.SUCCESS(
                            f'Created: {category_name} - {product.name}'
                        )
                    )

                else:
                    existing_count += 1

                    self.stdout.write(
                        f'Already exists: {product.name}'
                    )

        self.stdout.write(
            self.style.SUCCESS(
                f'\nFinished for {pub.name}. '
                f'Created: {created_count}, '
                f'Already existed: {existing_count}'
            )
        )
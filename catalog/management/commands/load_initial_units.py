from django.core.management.base import BaseCommand

from catalog.models import Unit


UNITS = [
    {
        'code': 'BOTTLE',
        'name_en': 'Bottle',
        'name_fr': 'Bouteille',
        'symbol': 'btle',
        'allows_decimal': False,
    },
    {
        'code': 'CRATE',
        'name_en': 'Crate',
        'name_fr': 'Casier',
        'symbol': 'casier',
        'allows_decimal': False,
    },
    {
        'code': 'CARTON',
        'name_en': 'Carton',
        'name_fr': 'Carton',
        'symbol': 'carton',
        'allows_decimal': False,
    },
    {
        'code': 'CAN',
        'name_en': 'Can',
        'name_fr': 'Canette',
        'symbol': 'can',
        'allows_decimal': False,
    },
    {
        'code': 'GLASS',
        'name_en': 'Glass',
        'name_fr': 'Verre',
        'symbol': 'verre',
        'allows_decimal': False,
    },
    {
        'code': 'SHOT',
        'name_en': 'Shot',
        'name_fr': 'Dose',
        'symbol': 'dose',
        'allows_decimal': False,
    },
    {
        'code': 'ML',
        'name_en': 'Millilitre',
        'name_fr': 'Millilitre',
        'symbol': 'ml',
        'allows_decimal': True,
    },
    {
        'code': 'LITRE',
        'name_en': 'Litre',
        'name_fr': 'Litre',
        'symbol': 'L',
        'allows_decimal': True,
    },
    {
        'code': 'PIECE',
        'name_en': 'Piece',
        'name_fr': 'Pièce',
        'symbol': 'pc',
        'allows_decimal': False,
    },
    {
        'code': 'PACK',
        'name_en': 'Pack',
        'name_fr': 'Paquet',
        'symbol': 'pack',
        'allows_decimal': False,
    },
]


class Command(BaseCommand):
    help = 'Load the initial reusable measurement units.'

    def handle(self, *args, **options):
        created_count = 0
        updated_count = 0

        for unit_data in UNITS:
            unit, created = Unit.objects.update_or_create(
                code=unit_data['code'],
                defaults=unit_data,
            )

            if created:
                created_count += 1
                self.stdout.write(
                    self.style.SUCCESS(
                        f'Created: {unit.name_fr}'
                    )
                )
            else:
                updated_count += 1
                self.stdout.write(
                    f'Already exists / updated: {unit.name_fr}'
                )

        self.stdout.write(
            self.style.SUCCESS(
                f'Finished. Created: {created_count}, '
                f'Updated: {updated_count}'
            )
        )
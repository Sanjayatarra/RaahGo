from decimal import Decimal
from django.core.management.base import BaseCommand
from vehicles.models import VehicleType


DEFAULT_VEHICLE_TYPES = [
    ('Bike', 1, Decimal('20.00'), Decimal('8.00'), Decimal('1.00')),
    ('Auto', 3, Decimal('30.00'), Decimal('12.00'), Decimal('1.50')),
    ('Cab',  4, Decimal('50.00'), Decimal('15.00'), Decimal('2.00')),
    ('SUV',  6, Decimal('80.00'), Decimal('20.00'), Decimal('2.50')),
]


class Command(BaseCommand):
    help = 'Seed default VehicleType records (Bike, Auto, Cab, SUV) if they do not exist.'

    def handle(self, *args, **options):
        created_count = 0
        for name, capacity, base_fare, per_km_rate, per_minute_rate in DEFAULT_VEHICLE_TYPES:
            _, created = VehicleType.objects.get_or_create(
                name=name,
                defaults={
                    'capacity_passengers': capacity,
                    'base_fare': base_fare,
                    'per_km_rate': per_km_rate,
                    'per_minute_rate': per_minute_rate,
                    'is_active': True,
                },
            )
            if created:
                created_count += 1
                self.stdout.write(self.style.SUCCESS(f'Created VehicleType: {name}'))

        total = list(VehicleType.objects.values_list('name', flat=True))
        self.stdout.write(
            self.style.SUCCESS(
                f'VehicleTypes ready ({created_count} newly created). All: {total}'
            )
        )

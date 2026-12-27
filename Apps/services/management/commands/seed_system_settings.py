from django.core.management.base import BaseCommand
from services.config import seed_default_system_settings


class Command(BaseCommand):
    help = "Seed default runtime settings into SystemSetting (managed in Django Admin) without overwriting existing values."

    def handle(self, *args, **options):
        created = seed_default_system_settings()
        self.stdout.write(
            self.style.SUCCESS(f"Seeded {created} new SystemSetting key(s). Manage them in Django Admin → System Settings.")
        )

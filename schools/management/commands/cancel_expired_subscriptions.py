
from django.core.management.base import BaseCommand

from schools.subscription_services import (
    expire_old_pending_subscriptions,
)


class Command(BaseCommand):

    help = "Automatically cancel pending subscriptions older than 10 minutes."

    def handle(self, *args, **options):

        cancelled, skipped = expire_old_pending_subscriptions()

        self.stdout.write(
            self.style.SUCCESS(
                f"Cancelled: {cancelled} subscription(s). "
                f"Skipped: {skipped} subscription(s)."
            )
        )

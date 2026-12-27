from django.core.management.base import BaseCommand
from django.utils import timezone
from django.db import transaction

from notifications.models import Notification


class Command(BaseCommand):

    help = 'Process scheduled notifications'

    def handle(self, *args, **options):

        now = timezone.now()

        with transaction.atomic():

            scheduled = Notification.objects.select_for_update().filter(
                status='pending',
                scheduled_for__lte=now
            )

            count = scheduled.update(
                status='sent',
                sent_at=now
            )

        self.stdout.write(
            self.style.SUCCESS(
                f'{count} scheduled notification(s) released.'
            )
        )
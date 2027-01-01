from django.core.management.base import BaseCommand
from schools.views import reconcile_pending_payments

class Command(BaseCommand):
    help = "Reconcile PENDING M-Pesa payments whose callbacks were missed."

    def handle(self, *args, **options):
        result = reconcile_pending_payments()
        self.stdout.write(str(result))
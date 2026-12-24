"""Delete field history older than BLOX_HISTORY_MONTHS (default 18).

Not run by itself: schedule it (cron, a systemd timer) or the table keeps
everything. `--dry-run` says how many rows would go.
"""

from django.conf import settings
from django.core.management.base import BaseCommand

from bcore import history
from bcore.models import BloxHistory


class Command(BaseCommand):
    help = "Delete field history older than BLOX_HISTORY_MONTHS (default 18)."

    def add_arguments(self, parser):
        parser.add_argument("--months", type=int, default=None)
        parser.add_argument("--dry-run", action="store_true")

    def handle(self, months=None, dry_run=False, **options):
        months = months if months is not None else getattr(settings, "BLOX_HISTORY_MONTHS", 18)
        if not months:
            self.stdout.write("BLOX_HISTORY_MONTHS is 0: history is kept forever. Nothing deleted.")
            return
        if dry_run:
            before = BloxHistory.objects.count()
            # Counted inside a transaction that is rolled back, so the count
            # uses the same cutoff rule as the real run.
            from django.db import transaction

            with transaction.atomic():
                gone = history.prune(months)
                transaction.set_rollback(True)
            self.stdout.write(f"Would delete {gone} of {before} history rows (older than {months} months).")
            return
        gone = history.prune(months)
        self.stdout.write(f"Deleted {gone} history rows older than {months} months.")

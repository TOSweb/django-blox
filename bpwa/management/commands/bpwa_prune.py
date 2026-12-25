"""Delete old delivery rows and notifications, and subscriptions from devices
that are gone.

Deliveries accumulate at one row per recipient per notification, so this is a
housekeeping job, not an optional cleanup. Subscriptions are pruned on a
longer clock: a push service only tells us a subscription is dead when we try
it, so a device that stopped opening the app is invisible until then.
"""

from datetime import timedelta

from django.core.management.base import BaseCommand
from django.utils import timezone

from bpwa.models import Notification, PushDelivery, PushSubscription


class Command(BaseCommand):
    help = "Prune push delivery history, expired notifications and long-unseen subscriptions."

    def add_arguments(self, parser):
        parser.add_argument(
            "--deliveries",
            type=int,
            default=30,
            help="Delete delivery rows older than this many days (default 30).",
        )
        parser.add_argument(
            "--subscriptions",
            type=int,
            default=0,
            help=(
                "Delete subscriptions not seen in this many days. 0 (the "
                "default) keeps them all -- a seasonal user is not a dead one."
            ),
        )
        parser.add_argument("--dry-run", action="store_true")

    def handle(self, *args, **options):
        now = timezone.now()

        deliveries = PushDelivery.objects.filter(
            created__lt=now - timedelta(days=options["deliveries"])
        )
        self.report("delivery rows", deliveries, options["dry_run"])
        # Older than BPWA_NOTIFICATION_DAYS. Each send does this too.
        self.report("notifications", Notification.expired(), options["dry_run"])

        if options["subscriptions"]:
            stale = PushSubscription.objects.filter(
                last_seen__lt=now - timedelta(days=options["subscriptions"])
            )
            self.report("subscriptions", stale, options["dry_run"])

    def report(self, what, queryset, dry_run):
        count = queryset.count()
        if dry_run:
            self.stdout.write(f"would delete {count} {what}")
            return
        queryset.delete()
        self.stdout.write(self.style.SUCCESS(f"deleted {count} {what}"))

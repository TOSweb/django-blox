"""Send a test push, to prove the whole chain works end to end.

The chain has five links -- keys, backend, subscription, push service, worker
-- and a failure in any of them looks the same from a browser: nothing
happens. This sends a real notification through the configured backend and
prints what each subscription did.
"""

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError

from bpwa.models import PushSubscription
from bpwa.notify import BloxNotification


class TestPush(BloxNotification):
    title = "{title}"
    body = "{body}"

    def recipients(self, obj):
        # Never reached: this command always passes to=.
        return []


class Command(BaseCommand):
    help = "Send a test push to a user's subscribed browsers."

    def add_arguments(self, parser):
        parser.add_argument("username", help="Who to push to.")
        parser.add_argument("--title", default="Test notification")
        parser.add_argument(
            "--body", default="If you can read this, push is working."
        )
        parser.add_argument(
            "--link", default="/", help="Where tapping it should land."
        )

    def handle(self, *args, **options):
        User = get_user_model()
        try:
            user = User.objects.get(**{User.USERNAME_FIELD: options["username"]})
        except User.DoesNotExist:
            raise CommandError(f"no user named {options['username']!r}")

        count = PushSubscription.objects.filter(user=user).count()
        if not count:
            raise CommandError(
                f"{user} has no push subscriptions. They need to allow "
                "notifications in the app first -- the browser permission is "
                "the only thing that can create one."
            )

        self.stdout.write(f"Sending to {count} subscription(s) for {user}...")

        # A subclass rather than assigning to TestPush.link: mutating the
        # class attribute would outlive the command in a long-running shell
        # and quietly change where a later test push lands.
        notification = type("TestPush", (TestPush,), {"link": options["link"]})
        result = notification.send(
            to=[user], title=options["title"], body=options["body"]
        )

        for delivery in result.deliveries:
            style = (
                self.style.SUCCESS
                if delivery.status == "sent"
                else self.style.ERROR
            )
            self.stdout.write(
                style(f"  {delivery.status:<6} {delivery.detail or 'ok'}")
            )

        self.stdout.write(f"\n{result!r}")
        if result.failed:
            raise CommandError("at least one push failed; see above")

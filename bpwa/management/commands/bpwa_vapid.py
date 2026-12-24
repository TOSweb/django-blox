"""Generate a VAPID key pair.

VAPID is how the push service knows a push came from this application: the
private key signs a JWT per request, and the public key is what the browser
subscribed with. They are a pair -- replace one and every existing
subscription stops working, because the browser cannot re-key itself. There is
no rotation story here: generate once, keep the private key out of the repo,
and if it leaks, every user re-subscribes.
"""

import base64

from django.core.management.base import BaseCommand


class Command(BaseCommand):
    help = "Generate a VAPID key pair for BPWA_PUSH."

    #: No system checks. bpwa.E003 is an Error, so a project configured for
    #: WebPushBackend with no keys yet cannot run any management command --
    #: including this one, the only thing that produces the keys E003 is
    #: asking for. It generates a pair and reads no settings, so there is
    #: nothing here for a check to protect.
    requires_system_checks = []

    def handle(self, *args, **options):
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric import ec

        key = ec.generate_private_key(ec.SECP256R1())

        # The raw 32 byte scalar, base64url without padding -- what pywebpush
        # and every other web push library expects. A PEM would also work but
        # does not survive an environment variable intact.
        private = self.b64(
            key.private_numbers().private_value.to_bytes(32, "big")
        )
        # The uncompressed point, 65 bytes. This is the exact form
        # applicationServerKey is decoded from in the browser.
        public = self.b64(
            key.public_key().public_bytes(
                serialization.Encoding.X962,
                serialization.PublicFormat.UncompressedPoint,
            )
        )

        self.stdout.write(self.style.SUCCESS("VAPID key pair generated.\n"))
        self.stdout.write(
            "1. Put this in settings. The public key is public -- the browser "
            "receives it in the page source:\n\n"
        )
        self.stdout.write(
            "from decouple import config\n\n"
            "BPWA_PUSH = {\n"
            "    'default': {\n"
            "        'BACKEND': 'bpwa.push.WebPushBackend',\n"
            f"        'VAPID_PUBLIC_KEY': '{public}',\n"
            "        'VAPID_PRIVATE_KEY': config('VAPID_PRIVATE_KEY'),\n"
            "        'VAPID_CLAIMS': {'sub': 'mailto:you@example.com'},\n"
            "    },\n"
            "}\n\n"
        )
        self.stdout.write(
            "2. Put this in .env, next to manage.py, and keep it out of the "
            "repo:\n\n"
        )
        self.stdout.write(f"VAPID_PRIVATE_KEY={private}\n\n")
        self.stdout.write(
            self.style.WARNING(
                "The 'sub' claim must be a real mailto: or https: URL -- push "
                "services reject the request with a 401 otherwise, and the "
                "response body is the only place that says so."
            )
        )

    def b64(self, raw):
        return base64.urlsafe_b64encode(raw).decode().rstrip("=")

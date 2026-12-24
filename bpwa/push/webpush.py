"""Web Push over VAPID, via pywebpush.

The payload is encrypted for the subscription's own key before it leaves this
process, so the push service (Google, Mozilla, Apple) routes it without being
able to read it. That is the reason for choosing this over FCM directly: the
delivery network sees an opaque blob, not the message.

`pywebpush` installs with Blox, so this is not an optional path any more. The
import stays inside the send, not at module scope, so a project on the console
backend never pays for it at startup -- and so a trimmed environment that has
dropped it gets an error naming the package, rather than bpwa failing to
import at all.
"""

from .base import BaseBackend, PushFailed, SubscriptionGone

#: The push service has forgotten this endpoint. 404 is Mozilla's answer and
#: 410 is the spec's; both mean the same thing and both are permanent.
DEAD = {404, 410}

#: How long the push service should hold the message for a phone that is off.
#: Four hours: an approval that arrives the next morning is worse than one
#: that never arrives, because the user acts on it as if it were current.
DEFAULT_TTL = 60 * 60 * 4

DEFAULT_TIMEOUT = 10


class WebPushBackend(BaseBackend):
    def send(self, subscription, payload):
        try:
            from pywebpush import WebPushException, webpush
        except ImportError as err:
            raise PushFailed(
                "pywebpush is not installed: pip install pywebpush"
            ) from err

        private_key = self.config.get("VAPID_PRIVATE_KEY")
        if not private_key:
            raise PushFailed(
                "BPWA_PUSH['VAPID_PRIVATE_KEY'] is empty. Generate a pair "
                "with 'manage.py bpwa_vapid'."
            )

        try:
            webpush(
                subscription_info={
                    "endpoint": subscription.endpoint,
                    "keys": {
                        "p256dh": subscription.p256dh,
                        "auth": subscription.auth,
                    },
                },
                data=self.encode(payload),
                vapid_private_key=private_key,
                vapid_claims=self.claims(),
                ttl=self.config.get("TTL", DEFAULT_TTL),
                timeout=self.config.get("TIMEOUT", DEFAULT_TIMEOUT),
            )
        except WebPushException as err:
            status = getattr(err.response, "status_code", None)
            detail = self.explain(err, status)
            if status in DEAD:
                raise SubscriptionGone(detail) from err
            raise PushFailed(detail) from err
        except Exception as err:
            # A DNS failure or a connection reset arrives as a plain requests
            # exception, not a WebPushException. Uncaught it would escape into
            # the view that saved the record and roll back a good save over a
            # notification that could have been retried.
            raise PushFailed(f"{type(err).__name__}: {err}") from err

    def claims(self):
        """A fresh copy of the VAPID claims for every send.

        pywebpush writes an `exp` into the dict it is handed. Passing the one
        from settings would mean the first send stamps an expiry into it and
        every later send reuses that same timestamp -- so pushes work for a
        day and then every one of them 401s, with the settings file unchanged.
        """
        claims = dict(self.config.get("VAPID_CLAIMS") or {})
        claims.setdefault("sub", "mailto:admin@example.com")
        return claims

    def encode(self, payload):
        import json

        data = json.dumps(payload, default=str)
        # Push services cap the encrypted payload at 4096 bytes and refuse
        # anything larger with a 413. Caught here so the message names the
        # notification's own size rather than a status code.
        if len(data.encode()) > 3500:
            raise PushFailed(
                f"payload is {len(data.encode())} bytes; push services refuse "
                "more than 4096 encrypted. Shorten the body or move the "
                "detail behind the link."
            )
        return data

    def explain(self, err, status):
        body = ""
        if err.response is not None:
            body = (err.response.text or "").strip()[:300]
        if status == 401:
            return (
                "401 from the push service: the VAPID key or claim is wrong. "
                "The 'sub' claim must be a mailto: or https: URL. " + body
            )
        return f"{status or 'no status'}: {body or err}"

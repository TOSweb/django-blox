"""What every push backend must do, and the two ways a push can fail.

The split between the two failures is the whole point of this module. A
subscription the push service has forgotten is not an error to retry: it is a
device that is gone, and the row must be deleted or every future send retries
it forever and the failure count is noise.
"""


class PushError(Exception):
    """A send that did not succeed."""


class SubscriptionGone(PushError):
    """The push service no longer knows this endpoint -- 404 or 410.

    The browser was uninstalled, the site data cleared, or the permission
    revoked. The subscription row is deleted when this is raised; nothing
    else will ever tell us, because a push service does not call back.
    """


class PushFailed(PushError):
    """Anything else: a network error, a 401 from bad VAPID keys, a 413.

    Kept distinct from SubscriptionGone so a transient outage does not delete
    every subscription the app has.
    """


class BaseBackend:
    """Send one payload to one subscription.

    One at a time rather than in bulk: web push has no batch endpoint, each
    payload is encrypted with that subscription's own key, and each can fail
    on its own. A bulk signature would have to return per-item results
    anyway, and hiding the loop makes a partial failure easy to drop.
    """

    def __init__(self, **config):
        self.config = config

    @property
    def public_key(self):
        """The VAPID public key the browser subscribes with, or None.

        Chrome refuses pushManager.subscribe() without an applicationServerKey,
        so a backend that cannot supply one cannot be subscribed to at all --
        including the console backend, which is why it reads the same setting
        rather than skipping it.
        """
        return self.config.get("VAPID_PUBLIC_KEY") or None

    def send(self, subscription, payload):
        """Deliver, or raise SubscriptionGone / PushFailed."""
        raise NotImplementedError

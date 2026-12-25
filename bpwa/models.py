"""Who can be pushed to, and what was pushed.

No domain in any of them. A subscription belongs to a user and a browser; a
delivery records one attempt at one subscription; a notification is the
message itself, kept for the person to read in the app.

The delivery table exists because a push that does not arrive leaves no trace
anywhere else. The push service accepts the request and returns 201 long
before the phone sees anything, the browser shows nothing, and the sender has
already returned. Without a row here, "they never got it" is unanswerable --
you cannot tell a message that was never sent from one the phone dropped.
"""

from datetime import timedelta

from django.conf import settings
from django.db import models
from django.utils import timezone

from . import conf


class PushSubscription(models.Model):
    """One browser on one device, as handed over by pushManager.subscribe().

    A user has as many of these as they have browsers. Deleting the last one
    is not the same as declining notifications: the browser permission is a
    separate thing that only the user can revoke, and a user who clears site
    data has neither.
    """

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="push_subscriptions",
    )

    #: The push service's URL for this browser. Unique because re-subscribing
    #: the same browser returns the same endpoint -- without the constraint,
    #: a user who reloads after clearing permission collects duplicates and
    #: gets every notification twice.
    #:
    #: CharField rather than TextField so the unique index works on MySQL,
    #: which cannot index an unbounded column. 500 is roughly double the
    #: longest endpoint FCM and Mozilla actually issue.
    endpoint = models.CharField(max_length=500, unique=True)

    #: The browser's public key and auth secret, from the subscription's
    #: keys. Both are needed to encrypt a payload for this endpoint; a
    #: subscription missing either can only be sent an empty push.
    p256dh = models.CharField(max_length=200)
    auth = models.CharField(max_length=100)

    #: Which browser this is, so a user looking at their devices can tell
    #: them apart. Truncated, never parsed.
    user_agent = models.CharField(max_length=300, blank=True)

    created = models.DateTimeField(auto_now_add=True)

    #: Bumped whenever the browser re-registers, which it does on every load.
    #: A subscription that has not been seen in months is a device that is
    #: gone; the push service will not always say so.
    last_seen = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-last_seen"]
        indexes = [models.Index(fields=["user", "-last_seen"])]

    def __str__(self):
        return f"{self.user} — {self.user_agent[:40] or self.endpoint[:40]}"

    @property
    def service(self):
        """The push service's host, for display. Not used for routing."""
        from urllib.parse import urlparse

        return urlparse(self.endpoint).netloc


class PushDelivery(models.Model):
    """One attempt to reach one subscription.

    Rows accumulate at one per recipient per notification, so this is pruned
    rather than kept: `manage.py bpwa_prune`.
    """

    class Status(models.TextChoices):
        SENT = "sent", "Sent"
        FAILED = "failed", "Failed"
        #: The push service says this subscription no longer exists (404 or
        #: 410). The subscription row is deleted when this happens, which is
        #: why the FK below is nullable.
        GONE = "gone", "Subscription gone"

    #: The notification class's key, e.g. 'shop.OrderApproved'. A string
    #: rather than a FK: notifications are declared in code, not stored, and
    #: a renamed class should not orphan its history.
    notification = models.CharField(max_length=200)

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="push_deliveries",
    )
    subscription = models.ForeignKey(
        PushSubscription,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="deliveries",
    )

    #: What was actually rendered and sent, not the template. The template is
    #: in code and may have changed since; this is what the person saw.
    title = models.CharField(max_length=200)
    body = models.CharField(max_length=500, blank=True)
    link = models.CharField(max_length=500, blank=True)

    status = models.CharField(max_length=10, choices=Status.choices)

    #: The backend's error, verbatim. Push services explain refusals in the
    #: response body and nowhere else.
    detail = models.CharField(max_length=500, blank=True)

    created = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created"]
        verbose_name_plural = "push deliveries"
        indexes = [
            models.Index(fields=["-created"]),
            models.Index(fields=["user", "-created"]),
        ]

    def __str__(self):
        return f"{self.notification} → {self.user} ({self.status})"


class Notification(models.Model):
    """One message to one person, listed on their own notifications page.

    Written whether or not they have a device to push to, so somebody who
    never allowed notifications still finds the message in the app. Theirs to
    delete, and gone after BPWA_NOTIFICATION_DAYS either way.
    """

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="stored_notifications",
    )
    #: The class's key, as in PushDelivery.
    notification = models.CharField(max_length=200)
    title = models.CharField(max_length=200)
    body = models.CharField(max_length=500, blank=True)
    link = models.CharField(max_length=500, blank=True)
    read = models.BooleanField(default=False)
    created = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created", "-id"]
        indexes = [
            models.Index(fields=["user", "-created"]),
            models.Index(fields=["created"]),
        ]

    def __str__(self):
        return f"{self.title} → {self.user}"

    @classmethod
    def expired(cls):
        """Older than BPWA_NOTIFICATION_DAYS. Nothing when that is 0."""
        days = conf.notification_days()
        if not days:
            return cls.objects.none()
        return cls.objects.filter(created__lt=timezone.now() - timedelta(days=days))

    @classmethod
    def for_user(cls, user):
        """This user's own, without the expired ones not deleted yet."""
        rows = cls.objects.filter(user=user)
        days = conf.notification_days()
        if days:
            rows = rows.filter(created__gte=timezone.now() - timedelta(days=days))
        return rows


class NotificationPreference(models.Model):
    """One user turning off one kind of notification.

    A row is only ever a mute. Absent means on, which is the whole design:
    push already costs an explicit browser permission, and a second opt-in
    hidden behind a settings screen means somebody who deliberately turned
    notifications on still hears nothing and has no way to tell why.

    `notification` is the class's key -- 'app.module.ClassName' -- a string
    rather than a FK because notifications are declared in code, not stored.
    A renamed class therefore loses its mutes and starts sending again; that
    is the safe direction to fail, and `bpwa_prune` is where the orphans go.
    """

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="notification_preferences",
    )
    notification = models.CharField(max_length=200)
    muted = models.BooleanField(default=False)
    changed = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["notification"]
        constraints = [
            # One row per user per kind. Without it a double-submitted form
            # leaves two rows and whichever is read first wins, so a mute
            # appears to toggle itself back on.
            models.UniqueConstraint(
                fields=["user", "notification"], name="bpwa_one_pref_per_kind"
            )
        ]
        indexes = [models.Index(fields=["notification", "muted"])]

    def __str__(self):
        return f"{self.user} — {self.notification} {'muted' if self.muted else 'on'}"


class CapabilityPreference(models.Model):
    """One user switching off one device capability, for this app.

    The same shape as NotificationPreference and for the same reason: a row is
    only ever an off, and absent means the app may ask.

    This is **not** the browser permission. A page can request one and can
    never revoke one -- only the browser's settings can -- so this is bpwa's
    own switch, and it is the only off a web app can actually offer. Nothing
    enforces it but the code that asks; call `capabilities.allowed()` before
    reaching for a capability.
    """

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="capability_preferences",
    )
    capability = models.CharField(max_length=50)
    disabled = models.BooleanField(default=False)
    changed = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["capability"]
        constraints = [
            models.UniqueConstraint(
                fields=["user", "capability"], name="bpwa_one_capability_per_user"
            )
        ]

    def __str__(self):
        return f"{self.user} — {self.capability} {'off' if self.disabled else 'on'}"

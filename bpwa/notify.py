"""Declaring a notification, and firing one from a screen.

A notification is a class: the wording, the audience and where tapping it
lands all live in one place, named once. The alternative -- building the text
at each call site -- is how the same event ends up phrased three ways on three
screens, and how a wording fix misses one of them.

Nothing here names a model or a field. The class holds format strings over a
context the app supplies, and `recipients()` is the seam where the domain
decides who cares.

    class IndentApproved(BloxNotification):
        title = "Indent {obj.code} approved"
        body = "{lines} lines, {total}"
        link = "indent_detail"

        def recipients(self, obj):
            return obj.project.engineers()

        def get_context(self, obj):
            return {"lines": obj.lines.count(), "total": money(obj.total)}

    IndentApproved.send(obj=indent)
"""

import logging

from django.urls import NoReverseMatch, reverse

from . import conf
from .models import Notification, PushDelivery, PushSubscription
from .push import PushFailed, SubscriptionGone, get_backend

logger = logging.getLogger("bpwa.notify")


class Result:
    """What one send actually did.

    Returned rather than logged and forgotten so a management command can
    print it and a test can assert on it. `no_device` is the count that
    surprises people: a user who has never allowed notifications is not a
    failure, but they did not get it either.
    """

    def __init__(self):
        self.sent = 0
        self.failed = 0
        self.gone = 0
        self.no_device = 0
        self.deliveries = []

    @property
    def attempted(self):
        return self.sent + self.failed + self.gone

    def __repr__(self):
        return (
            f"<Result sent={self.sent} failed={self.failed} "
            f"gone={self.gone} no_device={self.no_device}>"
        )


class BloxNotification:
    """One kind of message. Subclass it; do not instantiate it directly."""

    #: What the preferences screen calls this. A notification is listed
    #: there, and so mutable by a user, **only if it sets one** -- shared base
    #: classes carry the wording and the audience but are never sent on their
    #: own, and listing them would offer a toggle over nothing. Write it as a
    #: user would say it ("New indents"), not as the class is named.
    label = ""

    #: One line under the label on that screen, saying when it arrives.
    help_text = ""

    #: Format strings over get_context(). str.format, not a Django template:
    #: a typo raises here, where a template would render an empty string and
    #: send a notification with a hole in it that nobody would notice.
    title = ""
    body = ""

    #: Where tapping it goes. A URL name is reversed with the object's pk; a
    #: string starting with '/' is used as given; None means the app's
    #: start_url. Override get_link() for anything else.
    link = None

    #: Overrides the manifest icon for this kind of message.
    icon = None

    #: Replaces an unread notification with the same tag instead of stacking.
    #: Set it for anything that supersedes itself -- five "stock is low" cards
    #: on a lock screen is worse than one that is current.
    tag = None

    #: Keeps the notification on screen until it is acted on. Chrome only,
    #: ignored elsewhere, and hostile if used for anything routine.
    require_interaction = False

    #: Which BPWA_PUSH alias sends it.
    backend = "default"

    def __init__(self, obj=None, **extra):
        self.obj = obj
        self.extra = extra

    # -- identity ---------------------------------------------------------

    @classmethod
    def key(cls):
        """What the delivery log records. Stable across a rename of nothing."""
        return f"{cls.__module__}.{cls.__qualname__}"

    # -- the seams an app fills in ----------------------------------------

    def recipients(self, obj):
        """Who should hear about this. Return users, any iterable or queryset.

        No sensible default exists: the framework cannot know who cares about
        an object it has never heard of. Raising beats returning nothing,
        which would be a notification that silently reaches no one.
        """
        raise NotImplementedError(
            f"{type(self).__name__} must define recipients(self, obj), or "
            f"{type(self).__name__}.send() must be called with to=..."
        )

    def get_context(self, obj):
        """Values for the format strings.

        `obj` is always present, so '{obj.code}' works with no override. Add
        anything the strings need pre-formatted -- str.format has no filters,
        which is deliberate: a currency helper belongs in the app that knows
        the currency, not in a framework that does not.
        """
        return {"obj": obj, **self.extra}

    def should_send(self, obj, user):
        """Last word on one recipient. Return False to skip them.

        Useful for a per-user preference. Not the place for the audience
        itself -- that is recipients(), and filtering here would still load
        every subscription first.
        """
        return True

    # -- rendering --------------------------------------------------------

    def render(self, template, context):
        try:
            return template.format(**context)
        except (KeyError, IndexError, AttributeError) as err:
            # Named loudly. The alternative -- a partially rendered string --
            # ships to a lock screen with '{obj.cost}' in it.
            raise ValueError(
                f"{type(self).__name__} cannot render {template!r}: {err}. "
                f"Context has: {', '.join(sorted(context))}."
            ) from err

    def get_title(self, obj, context):
        return self.render(self.title, context)

    def get_body(self, obj, context):
        return self.render(self.body, context) if self.body else ""

    def get_link(self, obj):
        """Where tapping lands. Raises if a URL name does not resolve.

        Deliberately loud: a link that quietly falls back to the home page is
        a notification that looks like it works and answers nothing.
        """
        if not self.link:
            return conf.start_url()
        if self.link.startswith("/"):
            return self.link
        # A detail route wants the object's pk and a list route wants nothing,
        # so both are tried rather than making every declaration say which.
        # This must accept exactly what bpwa.W005 accepts: a link the startup
        # check passed and then raised here would be worse than no check.
        if obj is not None:
            try:
                return reverse(self.link, args=[obj.pk])
            except NoReverseMatch:
                pass
        return reverse(self.link)

    def get_payload(self, obj):
        context = self.get_context(obj)
        payload = {
            "title": self.get_title(obj, context),
            "body": self.get_body(obj, context),
            "link": self.get_link(obj),
        }
        icon = self.icon or (conf.largest_icon() or {}).get("src")
        if icon:
            payload["icon"] = conf.resolve(icon)[0] if not icon.startswith("/") else icon
        if self.tag:
            payload["tag"] = self.tag
        if self.require_interaction:
            payload["requireInteraction"] = True
        return payload

    # -- sending ----------------------------------------------------------

    @classmethod
    def send(cls, obj=None, to=None, **extra):
        """Render and deliver. Returns a Result.

        Raises on a bad template or an unresolvable link -- those are bugs in
        the declaration, and the check catches them at startup. It does not
        raise on a delivery failure: one dead phone must not take down a send
        to forty people. Failures land in PushDelivery.
        """
        return cls(obj=obj, **extra).deliver(to=to)

    def deliver(self, to=None):
        users = list(self.recipients(self.obj) if to is None else to)

        # Filtered here rather than in should_send(), for two reasons. One
        # query settles every recipient instead of one per user. And an app
        # that overrides should_send() -- the common case, to drop the actor
        # -- would silently lose the preference unless it remembered to call
        # super(), which is a mute that stops working and says nothing.
        muted = muted_user_ids(self.key())
        if muted:
            users = [u for u in users if u.pk not in muted]

        # Once each: a queryset that joins through groups can name a user twice.
        users = list({u.pk: u for u in users}.values())
        users = [u for u in users if self.should_send(self.obj, u)]

        payload = self.get_payload(self.obj)
        # Before the push, which can fail: the message is then still in the app.
        self.store(users, payload)
        backend = get_backend(self.backend)
        result = Result()

        for user in users:
            subscriptions = list(
                PushSubscription.objects.filter(user=user)
            )
            if not subscriptions:
                result.no_device += 1
                continue
            for subscription in subscriptions:
                self.deliver_one(backend, subscription, payload, result)

        return result

    def store(self, users, payload):
        """Keep the message for each user's notifications page."""
        # Here so that old ones go without anybody scheduling a job for it.
        Notification.expired().delete()
        Notification.objects.bulk_create(
            Notification(
                user=user,
                notification=self.key(),
                title=payload["title"][:200],
                body=payload.get("body", "")[:500],
                link=payload.get("link", "")[:500],
            )
            for user in users
        )

    def deliver_one(self, backend, subscription, payload, result):
        status, detail = PushDelivery.Status.SENT, ""
        try:
            backend.send(subscription, payload)
            result.sent += 1
        except SubscriptionGone as err:
            # The device is gone for good. Kept as a delivery row and deleted
            # as a subscription: retrying it forever would make every later
            # send look half-broken.
            status, detail = PushDelivery.Status.GONE, str(err)[:500]
            result.gone += 1
            subscription.delete()
        except PushFailed as err:
            status, detail = PushDelivery.Status.FAILED, str(err)[:500]
            result.failed += 1
            logger.warning(
                "push to %s failed: %s", subscription.endpoint[:60], err
            )

        result.deliveries.append(
            PushDelivery.objects.create(
                notification=self.key(),
                user_id=subscription.user_id,
                subscription=subscription if status != PushDelivery.Status.GONE else None,
                title=payload["title"][:200],
                body=payload.get("body", "")[:500],
                link=payload.get("link", "")[:500],
                status=status,
                detail=detail,
            )
        )


class TestNotification(BloxNotification):
    """What the settings screen's "Send test" button sends.

    No `label`, so it is not listed as a kind a user can mute: a test somebody
    asked for that silently does not arrive is worse than no button at all.

    `recipients` is never reached -- the screen always passes `to=` -- but it
    is defined because the base raises without one, and a button that 500s on
    a missing hook would be found by a user rather than by a test.
    """

    title = "Test notification"
    body = "If you can read this, notifications are working on this device."

    def recipients(self, obj):
        return []


def registry():
    """Every notification a user may mute, by key.

    Walks subclasses rather than reading a setting: a notification is declared
    in code, and a second list in settings is one more place to forget. The
    `label` is what makes a class listable, so an abstract base never shows up
    as a row nobody can interpret.

    Subclasses are only visible once their module has been imported, which is
    why the screen imports through Django's app registry first.
    """
    seen = {}

    def walk(cls):
        for sub in cls.__subclasses__():
            if sub.label:
                seen[sub.key()] = sub
            walk(sub)

    walk(BloxNotification)
    return dict(sorted(seen.items(), key=lambda kv: kv[1].label.lower()))


def load_notification_modules():
    """Import every app's `notifications` module, so registry() can see them.

    Django imports models eagerly and nothing else. Without this the screen
    lists whatever happens to have been imported by the request that got
    here -- which is a list that changes between two loads of the same page.
    """
    from django.apps import apps
    from importlib import import_module

    for config in apps.get_app_configs():
        try:
            import_module(f"{config.name}.notifications")
        except ModuleNotFoundError:
            continue


def muted_user_ids(key):
    """Who has turned this one off. Empty set where nobody has."""
    from .models import NotificationPreference

    return set(
        NotificationPreference.objects.filter(
            notification=key, muted=True
        ).values_list("user_id", flat=True)
    )


class BloxNotify:
    """Fire a notification from a Blox form view, without a line in the body.

    Mix it in **before** the view class, or its after_save never runs:

        class IndentUpdate(BloxNotify, BloxUpdateView):
            model = Indent
            notify_on_save = IndentApproved

    The order matters and nothing enforces it at runtime -- with the view
    first, its own after_save wins the MRO and this one is simply never
    called, on a screen that saves perfectly. bpwa.W005 checks it at startup.
    """

    #: A BloxNotification subclass fired after every successful save.
    notify_on_save = None

    #: Fired only on the first save, or only on later ones. Either takes
    #: precedence over notify_on_save for that case.
    notify_on_create = None
    notify_on_update = None

    def should_notify(self, obj, created):
        """Whether this particular save is worth a notification.

        The usual override: only when a status actually reached a value, not
        on every edit of an already-approved record.
        """
        return True

    def notification_for(self, created):
        if created and self.notify_on_create:
            return self.notify_on_create
        if not created and self.notify_on_update:
            return self.notify_on_update
        return self.notify_on_save

    def after_save(self, obj, created):
        # Guarded rather than a bare super() call: this mixin works on a
        # plain Django CBV too, where there is no after_save to chain to.
        chain = getattr(super(), "after_save", None)
        if chain:
            chain(obj, created)

        notification = self.notification_for(created)
        if notification is None or not self.should_notify(obj, created):
            return

        # `actor` is whoever saved, passed so should_send() can leave them
        # out. Same key BloxActions passes, so a notification declares the
        # rule once and it holds whichever path fired it.
        #
        # Both getattrs are load-bearing: this mixin is documented to work on
        # a plain CBV, and after_save can be called with no request at all.
        # Reaching straight for self.request raises AttributeError -- a view
        # that notified yesterday and silently stops today.
        actor = getattr(getattr(self, "request", None), "user", None)
        # After the commit, not now: a save inside a transaction that is then
        # rolled back -- an import whose 300th row fails -- must not have told
        # anyone about a record that no longer exists. Outside a transaction
        # on_commit runs at once, so a plain save behaves as before.
        from django.db import transaction

        transaction.on_commit(lambda: self.send_safely(notification, obj, actor))

    def send_safely(self, notification, obj, actor):
        try:
            notification.send(obj=obj, actor=actor)
        except Exception:
            # A save that succeeded must not be undone by a notification that
            # did not. The record is the user's work; the message is a
            # courtesy, and it is already recorded in PushDelivery when it
            # got far enough to try.
            logger.exception(
                "%s raised while notifying with %s",
                type(self).__name__,
                getattr(notification, "__name__", notification),
            )

"""The three files a browser fetches to treat a site as an app.

None of them is behind login, and none of them may be. The manifest is fetched
by the browser without credentials unless the link tag says otherwise, and the
service worker is fetched by the worker thread, not the page -- put either
behind `@login_required` and the redirect to /login/ is what gets parsed. A
302 to an HTML page is not a manifest, so installation stops being offered,
and nothing in the console explains why.

Neither response contains any data, so there is nothing to protect here.
"""

import json
import mimetypes

from django.contrib.auth.mixins import LoginRequiredMixin
from django.contrib.auth.views import redirect_to_login
from django.core.paginator import Paginator
from django.http import JsonResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views import View
from django.views.decorators.http import require_POST

from . import capabilities, conf
from .models import (
    CapabilityPreference,
    Notification,
    NotificationPreference,
    PushSubscription,
)


def manifest(request):
    """The web app manifest.

    Built here rather than served as a static file so a project sets its name
    and colours once in settings and the `<meta name="theme-color">` in the
    head include reads the same values.
    """
    icons = []
    for icon in conf.icons():
        url, _ = conf.resolve_icon(icon)
        if not url:
            continue
        icons.append(
            {
                "src": url,
                "sizes": icon.get("sizes", ""),
                # Guessed from the URL, not from `src`: an admin-uploaded icon
                # has no static path to guess from.
                "type": mimetypes.guess_type(url)[0] or "image/png",
                "purpose": icon.get("purpose", "any"),
            }
        )

    data = {
        # A stable identity for the installed app. Without it the browser
        # keys the app on start_url, and changing the landing page later
        # registers as a second, separate app on the home screen.
        "id": conf.scope(),
        "name": conf.name(),
        "short_name": conf.short_name(),
        "start_url": conf.start_url(),
        "scope": conf.scope(),
        "display": conf.display(),
        "theme_color": conf.theme_color(),
        "background_color": conf.background_color(),
        "icons": icons,
    }

    if conf.description():
        data["description"] = conf.description()
    if conf.orientation():
        data["orientation"] = conf.orientation()
    if conf.categories():
        data["categories"] = conf.categories()
    if conf.shortcuts():
        data["shortcuts"] = conf.shortcuts()

    response = JsonResponse(data, json_dumps_params={"indent": 2})
    # The registered type. `application/json` is accepted by Chrome and
    # rejected by nothing in particular, but Safari is stricter about it.
    response["Content-Type"] = "application/manifest+json"
    return response


def service_worker(request):
    """sw.js, rendered so it carries the precache list and a cache name.

    Served from a view rather than from static/ for the scope: a worker's
    authority is capped by the directory it is served from, so one at
    /static/bpwa/sw.js could only ever control /static/. The
    `Service-Worker-Allowed` header lifts that cap, which is what lets this
    app be mounted at any prefix and still control the whole site.
    """
    urls = []
    for url, disk in conf.precache_entries():
        if disk:
            urls.append(url)
        # A missing file is dropped rather than listed. cache.addAll rejects
        # as a whole on one 404, and a rejected install means no worker at
        # all -- the check reports it as bpwa.W002 instead.

    icon = conf.largest_icon()

    body = render(
        request,
        "bpwa/sw.js",
        {
            "version": conf.version(),
            "offline_url": reverse("bpwa_offline"),
            "sw_url": reverse("bpwa_sw"),
            "manifest_url": reverse("bpwa_manifest"),
            "static_prefix": conf.static_url(),
            "precache": json.dumps(urls),
            "app_name": conf.name(),
            # resolve_icon, not resolve(icon["src"]): an admin-uploaded icon
            # carries url/path and no src, so resolve(None) would hand the
            # worker a static URL for nothing and every notification would
            # show the browser's default glyph instead of the logo.
            "default_icon": conf.resolve_icon(icon)[0] if icon else "",
            "default_badge": conf.notification_badge() or "",
        },
        content_type="text/javascript",
    )
    # Chrome already bypasses the HTTP cache for this file; Safari and older
    # Firefox do not. A cached worker script is a worker that cannot be
    # updated -- the fix would be to wait out someone else's max-age.
    body["Cache-Control"] = "no-cache"
    body["Service-Worker-Allowed"] = conf.scope()
    return body


def offline(request):
    """What the worker serves when a navigation cannot reach the network.

    Deliberately standalone rather than extending blox/base.html. The worker
    fetches this page once, at install time, and keeps the bytes: anything
    user-specific baked in then -- a sidebar, a name -- would still be there
    weeks later, and on a shared site phone it would be the previous user's.
    """
    return render(request, conf.offline_template(), {"name": conf.name()})


# -- push subscriptions ---------------------------------------------------
#
# Both endpoints are POST and both require a signed-in user. A subscription
# is a route to a person, so an anonymous one would be a row nothing could
# ever address.


def _json(request):
    try:
        return json.loads(request.body.decode() or "{}")
    except (ValueError, UnicodeDecodeError):
        return None


def _refuse(status, message):
    return JsonResponse({"ok": False, "error": message}, status=status)


@require_POST
def subscribe(request):
    """Store what pushManager.subscribe() handed the page.

    update_or_create on the endpoint, not get_or_create: the browser hands
    back the same endpoint every time it registers, and inserting instead
    would collect a duplicate row per page load and send every notification
    twice. Reassigning the user is deliberate too -- on a shared site phone
    the endpoint belongs to whoever is signed in now.
    """
    if not request.user.is_authenticated:
        return _refuse(403, "sign in first")

    data = _json(request)
    if data is None:
        return _refuse(400, "body is not JSON")

    endpoint = (data.get("endpoint") or "").strip()
    keys = data.get("keys") or {}
    p256dh, auth = keys.get("p256dh"), keys.get("auth")

    if not endpoint or not p256dh or not auth:
        # Without both keys the payload cannot be encrypted for this browser,
        # and an unencrypted push carries no data at all -- the worker would
        # fire with nothing to show.
        return _refuse(400, "endpoint, keys.p256dh and keys.auth are required")

    if len(endpoint) > 500:
        return _refuse(400, "endpoint is longer than the column allows")

    subscription, created = PushSubscription.objects.update_or_create(
        endpoint=endpoint,
        defaults={
            "user": request.user,
            "p256dh": p256dh,
            "auth": auth,
            "user_agent": request.META.get("HTTP_USER_AGENT", "")[:300],
        },
    )
    return JsonResponse({"ok": True, "created": created, "id": subscription.pk})


@require_POST
def unsubscribe(request):
    """Forget one endpoint.

    Not an error when it is already gone: the browser calls this after its own
    unsubscribe() succeeded, and the two can race on a slow connection.
    """
    if not request.user.is_authenticated:
        return _refuse(403, "sign in first")

    data = _json(request)
    if data is None:
        return _refuse(400, "body is not JSON")

    endpoint = (data.get("endpoint") or "").strip()
    if not endpoint:
        return _refuse(400, "endpoint is required")

    deleted, _ = PushSubscription.objects.filter(
        endpoint=endpoint, user=request.user
    ).delete()
    return JsonResponse({"ok": True, "deleted": deleted})


class Notifications(LoginRequiredMixin, View):
    """A user's own messages, newest first. Opening the page marks them read.

    Every query starts from the signed-in user, so a guessed id neither shows
    nor deletes somebody else's.
    """

    template_name = "bpwa/notifications.html"
    paginate_by = 50

    def get(self, request):
        rows = Paginator(Notification.for_user(request.user), self.paginate_by)
        page = rows.get_page(request.GET.get("page"))
        # Read into a list first, so new ones are still drawn as new.
        page.object_list = list(page.object_list)
        new = [row.pk for row in page.object_list if not row.read]
        if new:
            Notification.objects.filter(pk__in=new).update(read=True)
        return render(request, self.template_name, {
            "base_template": conf.base_template(),
            "title": "Notifications",
            "page": page,
            "days": conf.notification_days(),
        })

    def post(self, request):
        own = Notification.objects.filter(user=request.user)
        pk = request.POST.get("delete", "")
        if "delete_all" in request.POST:
            own.delete()
        elif pk.isdecimal():
            own.filter(pk=pk).delete()
        return redirect(request.get_full_path())


class AppSettings(View):
    """What a user hears, what the app may reach for, and on which devices.

    One screen because they fail the same way from the user's side: "it is not
    working" is a device that never subscribed, a kind that is muted, or a
    capability switched off, and a screen showing one of the three sends
    people hunting for the other two.

    A plain View rather than a Blox screen: bcore may not import bpwa, so a
    `Blox*View` here would invert the dependency. It wears the project's
    chrome through BPWA_BASE_TEMPLATE instead.
    """

    template_name = "bpwa/settings.html"

    def dispatch(self, request, *args, **kwargs):
        # Everything below is this user's own rows. Anonymous has none, and
        # sending them to 403 would hide a page a login fixes.
        if not request.user.is_authenticated:
            return redirect_to_login(request.get_full_path())
        return super().dispatch(request, *args, **kwargs)

    # -- what the page shows ----------------------------------------------

    def notification_kinds(self):
        from .notify import load_notification_modules, registry

        load_notification_modules()
        muted = set(
            NotificationPreference.objects.filter(
                user=self.request.user, muted=True
            ).values_list("notification", flat=True)
        )
        return [
            {
                "key": key,
                "label": cls.label,
                "help_text": cls.help_text,
                "on": key not in muted,
            }
            for key, cls in registry().items()
        ]

    def device_capabilities(self):
        off = capabilities.disabled_keys(self.request.user)
        return [
            dict(cap, on=cap["key"] not in off) for cap in capabilities.listed()
        ]

    #: What the "Send test" button reports back, keyed by what send() did.
    #: Carried in the querystring rather than through django.contrib.messages,
    #: which bpwa cannot assume: it is meant to drop into a project that has
    #: never heard of Blox, and a missing context processor would swallow the
    #: answer silently -- the exact failure this button exists to end.
    TEST_RESULTS = {
        "sent": "Sent. It should arrive on every device listed above.",
        "nodevice": "No device to send to. Turn notifications on above first.",
        "failed": "The push service refused it. Check the server log and "
                  "'manage.py check' for bpwa.E003.",
        "unconfigured": "Push is not configured on this server: BPWA_PUSH has "
                        "no VAPID_PUBLIC_KEY.",
    }

    def get(self, request):
        return render(request, self.template_name, {
            "base_template": conf.base_template(),
            "title": "App settings",
            "kinds": self.notification_kinds(),
            "capabilities": self.device_capabilities(),
            "devices": PushSubscription.objects.filter(user=request.user),
            "push_configured": bool(conf.vapid_public_key()),
            "test_result": self.TEST_RESULTS.get(request.GET.get("test")),
        })

    # -- saving ------------------------------------------------------------

    def post(self, request):
        if "send_test" in request.POST:
            # Redirect rather than render: a reload of a rendered POST resends
            # the notification, and a button whose result page re-fires it is
            # how someone ends up with nine identical cards.
            return redirect(f"{request.path}?test={self.send_test()}")

        if request.POST.get("forget"):
            # By pk and by owner. Filtering on the user as well as the pk is
            # what stops a guessed id from unsubscribing somebody else's phone.
            PushSubscription.objects.filter(
                pk=request.POST["forget"], user=request.user
            ).delete()
            return redirect(request.path)

        self.save_notifications(set(request.POST.getlist("notify_on")))
        self.save_capabilities(set(request.POST.getlist("capability_on")))
        return redirect(request.path)

    def send_test(self):
        """Push a test to this user's own devices. Returns a TEST_RESULTS key.

        The chain has five links -- keys, backend, subscription, push service,
        worker -- and a break in any of them looks identical from a phone:
        nothing happens. This is `manage.py bpwa_push` as a button, for the
        person holding the device, who is the only one who can see whether it
        arrived.
        """
        from .notify import TestNotification

        if not conf.vapid_public_key():
            return "unconfigured"
        if not PushSubscription.objects.filter(user=self.request.user).exists():
            return "nodevice"

        result = TestNotification.send(to=[self.request.user])
        if result.sent:
            return "sent"
        # gone counts as failed here: the row is deleted by then, so the user
        # sees a device disappear from the list and needs to know why.
        return "failed" if result.attempted else "nodevice"

    def save_notifications(self, wanted):
        from .notify import load_notification_modules, registry

        load_notification_modules()
        for key in registry():
            # Written for every kind, muted or not, rather than deleting the
            # rows that are on: an absent row and an unmuted row mean the same
            # thing when sending, and keeping both makes the screen's state
            # readable from the table when somebody asks why a push went out.
            NotificationPreference.objects.update_or_create(
                user=self.request.user, notification=key,
                defaults={"muted": key not in wanted},
            )

    def save_capabilities(self, wanted):
        for cap in capabilities.listed():
            CapabilityPreference.objects.update_or_create(
                user=self.request.user, capability=cap["key"],
                defaults={"disabled": cap["key"] not in wanted},
            )
        # The cache the context processor reads is per user object and this
        # request's is already stale -- the redirect builds a fresh one, but
        # clearing it keeps a caller in the same request from reading the
        # values the form just replaced.
        self.request.user._bpwa_disabled = None

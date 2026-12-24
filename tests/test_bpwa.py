"""What has to hold for a browser to install this site.

Every failure this app can have is silent -- the pages render, and the only
symptom is that no install is ever offered and no worker is ever registered.
There is nothing to see in a browser and nothing in a log, so the contract
with the browser is pinned here instead: the manifest's content type, the
worker's scope header, the fact that HTML is never cached, and each check
firing on the wiring it is meant to catch.
"""

import json
import shutil
import tempfile
from pathlib import Path

from django.contrib.auth import get_user_model
from django.test import Client, SimpleTestCase, TestCase, override_settings

from bpwa import checks, conf


class ClientCase(TestCase):
    """A client with a host ALLOWED_HOSTS accepts under DEBUG=False."""

    def setUp(self):
        self.client = Client(SERVER_NAME="localhost")


@override_settings(ALLOWED_HOSTS=["localhost"])
class Manifest(ClientCase):
    def get(self):
        response = self.client.get("/manifest.webmanifest")
        return response, json.loads(response.content)

    def test_served_as_a_manifest(self):
        """Safari is strict about the type; application/json is not enough."""
        response, _ = self.get()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "application/manifest+json")

    def test_reachable_without_signing_in(self):
        """The browser fetches this without credentials.

        Behind login it would 302 to /login/, and an HTML login page parsed as
        a manifest means installation is never offered -- with the page itself
        still working perfectly.
        """
        response, _ = self.get()
        self.assertEqual(response.status_code, 200)

    def test_carries_an_installable_icon(self):
        _, data = self.get()
        sizes = [int(i["sizes"].split("x")[0]) for i in data["icons"]]
        self.assertTrue(
            any(s >= conf.INSTALLABLE_AT for s in sizes),
            f"no icon reaches {conf.INSTALLABLE_AT}px; Chrome will not offer "
            f"installation and will not say why. Got {sizes}",
        )

    def test_icon_srcs_are_resolved_urls(self):
        """Not the raw settings path -- a hashed storage would 404."""
        _, data = self.get()
        for icon in data["icons"]:
            self.assertTrue(icon["src"].startswith("/"), icon["src"])

    def test_start_url_is_inside_scope(self):
        _, data = self.get()
        self.assertTrue(data["start_url"].startswith(data["scope"]))

    def test_has_a_stable_id(self):
        """Without it, changing start_url later installs as a second app."""
        _, data = self.get()
        self.assertTrue(data["id"])


@override_settings(ALLOWED_HOSTS=["localhost"])
class ServiceWorker(ClientCase):
    def get(self):
        response = self.client.get("/sw.js")
        return response, response.content.decode()

    def test_served_as_javascript(self):
        response, _ = self.get()
        self.assertEqual(response.status_code, 200)
        self.assertIn("javascript", response["Content-Type"])

    def test_claims_scope_beyond_its_own_directory(self):
        """The header is what lets bpwa.urls be mounted under a prefix.

        Without it the worker's authority stops at the directory it is served
        from, so a prefixed mount would control that prefix and nothing else --
        every page outside it silently unworkered.
        """
        response, _ = self.get()
        self.assertEqual(response["Service-Worker-Allowed"], conf.scope())

    def test_is_not_cacheable(self):
        """A cached worker is a worker that cannot be updated."""
        response, _ = self.get()
        self.assertEqual(response["Cache-Control"], "no-cache")

    def listed(self):
        _, body = self.get()
        return json.loads(body.split("const PRECACHE = ")[1].split(";")[0])

    def test_precache_holds_only_files_that_exist(self):
        """cache.addAll rejects as a whole, and a rejected install means no worker.

        Asked of the staticfiles finders rather than over HTTP: the test
        client does not serve /static/ with DEBUG off, so a request here would
        404 on a file that is perfectly present.
        """
        listed = self.listed()
        for path in conf.precache():
            url, disk = conf.resolve(path)
            if disk:
                self.assertIn(url, listed, f"{path} exists but was not listed")
            else:
                self.assertNotIn(url, listed, f"{path} is missing but was listed")

    def test_precache_is_not_empty(self):
        """An empty list means the whole precache silently resolved to nothing."""
        self.assertTrue(self.listed())

    @override_settings(BPWA_PRECACHE=["does/not/exist.js"])
    def test_a_missing_precache_entry_is_dropped_not_listed(self):
        _, body = self.get()
        self.assertNotIn("does/not/exist.js", body)

    def test_static_prefix_is_absolute(self):
        """STATIC_URL may be relative ('static/'), and this project's is.

        `url.pathname.startsWith('static/')` is false for every URL there is,
        so a relative prefix here caches nothing and reports nothing.
        """
        _, body = self.get()
        prefix = body.split("const STATIC_PREFIX = '")[1].split("'")[0]
        self.assertTrue(prefix.startswith("/"), prefix)

    def test_only_get_is_intercepted(self):
        """A write must reach the server or fail loudly, never be queued."""
        _, body = self.get()
        self.assertIn("request.method !== 'GET'", body)

    def test_html_is_never_put_in_the_cache(self):
        """A cached page carries a CSRF token that expires into a bare 403."""
        _, body = self.get()
        navigate = body.split("if (request.mode === 'navigate')")[1].split("}")[0]
        self.assertNotIn("cache.put", navigate)

    def test_version_changes_with_the_files(self):
        first = conf.version()
        with override_settings(BPWA_PRECACHE=["vendor/htmx-2.0.4.min.js"]):
            self.assertNotEqual(first, conf.version())

    def test_version_is_stable_when_nothing_changes(self):
        self.assertEqual(conf.version(), conf.version())


@override_settings(ALLOWED_HOSTS=["localhost"])
class OfflinePage(ClientCase):
    def test_serves(self):
        self.assertEqual(self.client.get("/offline/").status_code, 200)

    def test_references_nothing_it_would_need_the_network_for(self):
        """Its bytes are frozen at install; an external reference is a hole.

        A stylesheet or font linked from here resolves at exactly the moment
        there is no connection to fetch it over, so the offline page would
        render unstyled -- the one page that must look deliberate.
        """
        body = self.client.get("/offline/").content.decode()
        for tag in ['<link rel="stylesheet"', "<script src=", "<img src="]:
            self.assertNotIn(tag, body)


class HeadAndBodyIncludes(TestCase):
    """The seam bcore renders bpwa through."""

    def setUp(self):
        self.client = Client(SERVER_NAME="localhost")

    @override_settings(ALLOWED_HOSTS=["localhost"])
    def test_a_page_carries_the_manifest_link_and_registers_the_worker(self):
        html = self.client.get("/login/").content.decode()
        self.assertIn('rel="manifest"', html)
        self.assertIn("serviceWorker.register", html)

    @override_settings(ALLOWED_HOSTS=["localhost"])
    def test_the_manifest_link_is_in_the_head(self):
        html = self.client.get("/login/").content.decode()
        self.assertIn('rel="manifest"', html.split("</head>")[0])

    @override_settings(ALLOWED_HOSTS=["localhost"])
    def test_theme_colour_is_declared_for_both_schemes(self):
        """base.html swaps its whole palette; one theme-color would not."""
        html = self.client.get("/login/").content.decode()
        self.assertIn("(prefers-color-scheme: light)", html)
        self.assertIn("(prefers-color-scheme: dark)", html)

    @override_settings(ALLOWED_HOSTS=["localhost"])
    def test_ios_gets_instructions_since_safari_fires_no_install_event(self):
        html = self.client.get("/login/").content.decode()
        self.assertIn("Add to Home Screen", html)


class Checks(TestCase):
    """Each check fires on the wiring it exists to catch."""

    def ids(self, fn, **settings_kwargs):
        with override_settings(**settings_kwargs):
            return [issue.id for issue in fn(None)]

    def test_clean_project_is_silent(self):
        for fn in (
            checks.check_routes,
            checks.check_manifest,
            checks.check_icons,
            checks.check_precache,
            checks.check_wiring,
        ):
            self.assertEqual(fn(None), [], fn.__name__)

    def test_unmounted_urls(self):
        self.assertIn(
            "bpwa.E001",
            self.ids(checks.check_routes, ROOT_URLCONF="tests.test_bpwa"),
        )


    def test_start_url_outside_scope(self):
        self.assertIn(
            "bpwa.E002",
            self.ids(checks.check_manifest, BPWA_START_URL="/app/", BPWA_SCOPE="/other/"),
        )

    def test_unknown_display_mode(self):
        """A typo falls back to 'browser', so the install looks like a no-op."""
        self.assertIn(
            "bpwa.E002", self.ids(checks.check_manifest, BPWA_DISPLAY="standlone")
        )

    def test_no_installable_icon(self):
        self.assertIn(
            "bpwa.W001",
            self.ids(
                checks.check_icons,
                BPWA_ICONS=[{"src": "icons/icon-192.png", "sizes": "64x64"}],
            ),
        )

    def test_icon_file_missing(self):
        self.assertIn(
            "bpwa.W002",
            self.ids(
                checks.check_icons,
                BPWA_ICONS=[{"src": "icons/nope.png", "sizes": "512x512"}],
            ),
        )

    def test_precache_file_missing(self):
        self.assertIn(
            "bpwa.W002", self.ids(checks.check_precache, BPWA_PRECACHE=["nope.css"])
        )

    def test_missing_context_processor(self):
        """Without it every variable in head.html is empty, on a page that looks fine."""
        self.assertIn(
            "bpwa.W003",
            self.ids(
                checks.check_wiring,
                TEMPLATES=[
                    {
                        "BACKEND": "django.template.backends.django.DjangoTemplates",
                        "APP_DIRS": True,
                        "OPTIONS": {"context_processors": []},
                    }
                ],
            ),
        )

    def test_unwired_includes(self):
        self.assertIn(
            "bpwa.W004",
            self.ids(checks.check_wiring, BLOX_HEAD_INCLUDES=[], BLOX_BODY_INCLUDES=[]),
        )

    def test_include_warning_is_bcore_only(self):
        """A project using bpwa without bcore has never heard of the setting."""
        ids = self.ids(
            checks.check_wiring,
            INSTALLED_APPS=["django.contrib.staticfiles", "bpwa"],
            BLOX_HEAD_INCLUDES=[],
            BLOX_BODY_INCLUDES=[],
        )
        self.assertNotIn("bpwa.W004", ids)


class Conf(TestCase):
    def test_largest_icon_skips_maskable(self):
        """iOS does not crop, so a padded icon reads as a small logo adrift."""
        with override_settings(
            BPWA_ICONS=[
                {"src": "a.png", "sizes": "192x192", "purpose": "any"},
                {"src": "b.png", "sizes": "512x512", "purpose": "maskable"},
            ]
        ):
            self.assertEqual(conf.largest_icon()["src"], "a.png")

    def test_unparseable_size_does_not_raise(self):
        with override_settings(BPWA_ICONS=[{"src": "a.png", "sizes": "big"}]):
            self.assertEqual(conf.icon_px(conf.icons()[0]), -1)

    def test_short_name_is_truncated_for_a_home_screen(self):
        with override_settings(BPWA_NAME="An Extremely Long Application Name"):
            self.assertLessEqual(len(conf.short_name()), 12)

    def test_extra_precache_excludes_icons(self):
        """Or a missing icon is reported twice and reads as two problems."""
        self.assertNotIn("icons/icon-192.png", conf.extra_precache())


#: A URLconf with nothing in it, for the check that bpwa.urls is mounted.
#: ROOT_URLCONF must name a module that has the attribute -- pointed at one
#: that does not, Django raises ImproperlyConfigured before the check runs and
#: the test proves nothing about bpwa.E001.
urlpatterns = []


# =========================================================================
# Push
# =========================================================================

import base64
from unittest import mock

from django.contrib.auth import get_user_model
from django.contrib.auth import get_user_model
from django.contrib.auth.models import AnonymousUser

# Not auth.User: a project that swaps its user model gets "Manager isn't
# available" from it.
User = get_user_model()
from django.template.loader import render_to_string

from bpwa import capabilities
from bpwa import notify as notify_module
from bpwa.models import (
    CapabilityPreference,
    NotificationPreference,
    PushDelivery,
    PushSubscription,
)
from bpwa.notify import BloxNotification, BloxNotify, Result, registry
from bpwa.push import BaseBackend, ConsoleBackend, PushFailed, SubscriptionGone, get_backend

#: A well-formed VAPID public key: 65 bytes, uncompressed point marker first.
GOOD_KEY = base64.urlsafe_b64encode(b"\x04" + b"k" * 64).decode().rstrip("=")

CONSOLE = {"default": {"BACKEND": "bpwa.push.ConsoleBackend"}}


class Recorder(BaseBackend):
    """Captures what would have been sent."""

    sent = []

    def send(self, subscription, payload):
        Recorder.sent.append((subscription, payload))


class AlwaysGone(BaseBackend):
    def send(self, subscription, payload):
        raise SubscriptionGone("410: gone")


class AlwaysFails(BaseBackend):
    def send(self, subscription, payload):
        raise PushFailed("boom")


RECORDER = {"default": {"BACKEND": "tests.test_bpwa.Recorder"}}
GONE = {"default": {"BACKEND": "tests.test_bpwa.AlwaysGone"}}
FAILS = {"default": {"BACKEND": "tests.test_bpwa.AlwaysFails"}}


def a_subscription(user, endpoint="https://push.example/abc"):
    return PushSubscription.objects.create(
        user=user, endpoint=endpoint, p256dh="p" * 20, auth="a" * 10
    )


class Greeting(BloxNotification):
    title = "Hello {obj.username}"
    body = "You have {count} things"
    link = "/inbox/"

    def get_context(self, obj):
        return {"obj": obj, "count": self.extra.get("count", 0)}

    def recipients(self, obj):
        return [obj]


class Backends(TestCase):
    def test_default_is_the_console_backend(self):
        """A fresh project must run with no keys and no account anywhere."""
        with override_settings(BPWA_PUSH=None):
            self.assertIsInstance(get_backend(), ConsoleBackend)

    @override_settings(BPWA_PUSH=CONSOLE)
    def test_unknown_alias_is_named(self):
        from django.core.exceptions import ImproperlyConfigured

        with self.assertRaises(ImproperlyConfigured) as caught:
            get_backend("nope")
        self.assertIn("nope", str(caught.exception))

    @override_settings(BPWA_PUSH={"default": {"BACKEND": "bpwa.push.NotAThing"}})
    def test_unimportable_backend_is_named(self):
        from django.core.exceptions import ImproperlyConfigured

        with self.assertRaises(ImproperlyConfigured):
            get_backend()

    def test_backend_is_not_cached_between_settings(self):
        """A cached backend is how a test suite sends real pushes."""
        with override_settings(BPWA_PUSH=CONSOLE):
            self.assertIsInstance(get_backend(), ConsoleBackend)
        with override_settings(BPWA_PUSH=RECORDER):
            self.assertIsInstance(get_backend(), Recorder)

    def test_vapid_claims_are_copied_per_send(self):
        """pywebpush stamps exp into the dict it is given.

        Sharing the settings dict means the first send's expiry is reused
        forever, so push works for a day and then every one 401s.
        """
        from bpwa.push import WebPushBackend

        claims = {"sub": "mailto:a@b.com"}
        backend = WebPushBackend(VAPID_CLAIMS=claims)
        produced = backend.claims()
        produced["exp"] = 1
        self.assertNotIn("exp", claims)


@override_settings(ALLOWED_HOSTS=["localhost"], BPWA_PUSH=RECORDER)
class SubscribeEndpoint(TestCase):
    def setUp(self):
        self.client = Client(SERVER_NAME="localhost")
        self.user = User.objects.create_user("ravi", password="x")
        self.payload = {
            "endpoint": "https://push.example/abc",
            "keys": {"p256dh": "p" * 20, "auth": "a" * 10},
        }

    def post(self, url="/push/subscribe/", data=None):
        return self.client.post(
            url, data=json.dumps(data if data is not None else self.payload),
            content_type="application/json",
        )

    def test_anonymous_is_refused(self):
        """A subscription is a route to a person; there is nobody to route to."""
        self.assertEqual(self.post().status_code, 403)

    def test_get_is_refused(self):
        self.client.force_login(self.user)
        self.assertEqual(self.client.get("/push/subscribe/").status_code, 405)

    def test_stores_the_subscription(self):
        self.client.force_login(self.user)
        self.assertEqual(self.post().status_code, 200)
        subscription = PushSubscription.objects.get()
        self.assertEqual(subscription.user, self.user)
        self.assertEqual(subscription.endpoint, self.payload["endpoint"])

    def test_resubscribing_does_not_duplicate(self):
        """The browser re-registers on every load; inserting would double every push."""
        self.client.force_login(self.user)
        self.post()
        self.post()
        self.assertEqual(PushSubscription.objects.count(), 1)

    def test_endpoint_moves_to_whoever_is_signed_in(self):
        """A shared site phone: the endpoint belongs to the current user."""
        other = User.objects.create_user("priya", password="x")
        self.client.force_login(self.user)
        self.post()
        self.client.force_login(other)
        self.post()
        self.assertEqual(PushSubscription.objects.get().user, other)

    def test_missing_keys_are_refused(self):
        """Without both keys nothing can be encrypted for this browser."""
        self.client.force_login(self.user)
        response = self.post(data={"endpoint": "https://push.example/x", "keys": {}})
        self.assertEqual(response.status_code, 400)
        self.assertFalse(PushSubscription.objects.exists())

    def test_garbage_body_is_refused(self):
        self.client.force_login(self.user)
        response = self.client.post(
            "/push/subscribe/", data="not json", content_type="application/json"
        )
        self.assertEqual(response.status_code, 400)

    def test_overlong_endpoint_is_refused_not_truncated(self):
        """Truncating would store a route that silently goes nowhere."""
        self.client.force_login(self.user)
        response = self.post(
            data={"endpoint": "https://push.example/" + "x" * 600,
                  "keys": {"p256dh": "p", "auth": "a"}}
        )
        self.assertEqual(response.status_code, 400)

    def test_unsubscribe_removes_it(self):
        self.client.force_login(self.user)
        self.post()
        response = self.post("/push/unsubscribe/", {"endpoint": self.payload["endpoint"]})
        self.assertEqual(response.status_code, 200)
        self.assertFalse(PushSubscription.objects.exists())

    def test_unsubscribing_twice_is_not_an_error(self):
        """The browser calls this after its own unsubscribe; the two can race."""
        self.client.force_login(self.user)
        response = self.post("/push/unsubscribe/", {"endpoint": "https://push.example/gone"})
        self.assertEqual(response.status_code, 200)

    def test_cannot_unsubscribe_someone_else(self):
        other = User.objects.create_user("priya", password="x")
        a_subscription(other, "https://push.example/theirs")
        self.client.force_login(self.user)
        self.post("/push/unsubscribe/", {"endpoint": "https://push.example/theirs"})
        self.assertTrue(PushSubscription.objects.filter(user=other).exists())


class NotificationRendering(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("ravi")

    def test_renders_the_strings(self):
        payload = Greeting(obj=self.user, count=3).get_payload(self.user)
        self.assertEqual(payload["title"], "Hello ravi")
        self.assertEqual(payload["body"], "You have 3 things")

    def test_a_bad_placeholder_raises_and_names_the_context(self):
        """Not a partially rendered string, which would ship '{obj.nope}' to a lock screen."""
        class Broken(Greeting):
            title = "Hello {obj.nope}"

        with self.assertRaises(ValueError) as caught:
            Broken(obj=self.user).get_payload(self.user)
        self.assertIn("Broken", str(caught.exception))

    def test_absolute_link_is_used_as_given(self):
        self.assertEqual(Greeting(obj=self.user).get_link(self.user), "/inbox/")

    def test_url_name_is_reversed_with_the_pk(self):
        class ToDetail(Greeting):
            link = "user_detail"

        self.assertEqual(
            ToDetail(obj=self.user).get_link(self.user), f"/users/{self.user.pk}/"
        )

    def test_a_list_route_link_takes_no_pk(self):
        """The check accepts a no-argument route, so sending must too."""
        class ToList(Greeting):
            link = "user_list"

        self.assertEqual(ToList(obj=self.user).get_link(self.user), "/users/")

    def test_no_link_falls_back_to_start_url(self):
        class NoLink(Greeting):
            link = None

        self.assertEqual(NoLink(obj=self.user).get_link(self.user), conf.start_url())

    def test_unresolvable_link_raises(self):
        """A link that quietly went home would be a notification answering nothing."""
        class Bad(Greeting):
            link = "no_such_route"

        with self.assertRaises(Exception):
            Bad(obj=self.user).get_link(self.user)

    def test_key_identifies_the_class(self):
        self.assertTrue(Greeting.key().endswith("Greeting"))


@override_settings(BPWA_PUSH=RECORDER)
class Delivering(TestCase):
    def setUp(self):
        Recorder.sent = []
        self.user = User.objects.create_user("ravi")

    def test_sends_to_every_subscription(self):
        a_subscription(self.user, "https://push.example/phone")
        a_subscription(self.user, "https://push.example/laptop")
        result = Greeting.send(obj=self.user, count=1)
        self.assertEqual(result.sent, 2)
        self.assertEqual(len(Recorder.sent), 2)

    def test_records_a_delivery_per_subscription(self):
        a_subscription(self.user)
        Greeting.send(obj=self.user, count=1)
        delivery = PushDelivery.objects.get()
        self.assertEqual(delivery.status, PushDelivery.Status.SENT)
        self.assertEqual(delivery.title, "Hello ravi")
        self.assertEqual(delivery.user, self.user)

    def test_a_user_with_no_device_is_counted_not_failed(self):
        """Never allowing notifications is not an error, but they did not get it."""
        result = Greeting.send(obj=self.user, count=1)
        self.assertEqual(result.no_device, 1)
        self.assertEqual(result.attempted, 0)

    def test_should_send_skips_a_recipient(self):
        a_subscription(self.user)

        class Quiet(Greeting):
            def should_send(self, obj, user):
                return False

        result = Quiet.send(obj=self.user, count=1)
        self.assertEqual(result.attempted, 0)
        self.assertEqual(PushDelivery.objects.count(), 0)

    def test_to_overrides_recipients(self):
        other = User.objects.create_user("priya")
        a_subscription(other, "https://push.example/priya")
        result = Greeting.send(obj=self.user, to=[other], count=1)
        self.assertEqual(result.sent, 1)

    def test_recipients_must_be_defined(self):
        class NoAudience(BloxNotification):
            title = "x"

        with self.assertRaises(NotImplementedError):
            NoAudience.send(obj=self.user)

    @override_settings(BPWA_PUSH=GONE)
    def test_a_dead_subscription_is_deleted(self):
        """Retrying it forever would make every later send look half-broken."""
        a_subscription(self.user)
        result = Greeting.send(obj=self.user, count=1)
        self.assertEqual(result.gone, 1)
        self.assertFalse(PushSubscription.objects.exists())
        self.assertEqual(PushDelivery.objects.get().status, PushDelivery.Status.GONE)

    @override_settings(BPWA_PUSH=GONE)
    def test_the_delivery_row_outlives_the_subscription(self):
        a_subscription(self.user)
        Greeting.send(obj=self.user, count=1)
        self.assertIsNone(PushDelivery.objects.get().subscription)

    @override_settings(BPWA_PUSH=FAILS)
    def test_a_failure_is_recorded_not_raised(self):
        """One dead phone must not take down a send to forty people."""
        a_subscription(self.user, "https://push.example/one")
        a_subscription(self.user, "https://push.example/two")
        # Asserted rather than allowed to print: a failure nobody logged is
        # the thing this whole module exists to avoid.
        with self.assertLogs("bpwa.notify", level="WARNING"):
            result = Greeting.send(obj=self.user, count=1)
        self.assertEqual(result.failed, 2)
        self.assertTrue(PushSubscription.objects.exists())
        self.assertEqual(
            list(PushDelivery.objects.values_list("detail", flat=True)),
            ["boom", "boom"],
        )


class NotifyMixin(TestCase):
    """BloxNotify against a stand-in for a Blox form view."""

    def setUp(self):
        Recorder.sent = []
        self.user = User.objects.create_user("ravi")
        a_subscription(self.user)

    def a_view(self, **attributes):
        base = type("Base", (), {"after_save": lambda self, obj, created: None})
        return type("View", (BloxNotify, base), attributes)()

    @override_settings(BPWA_PUSH=RECORDER)
    def test_fires_after_save(self):
        # Sent on commit; TestCase holds a transaction open, so commit by hand.
        with self.captureOnCommitCallbacks(execute=True):
            self.a_view(notify_on_save=Greeting).after_save(self.user, created=False)
        self.assertEqual(len(Recorder.sent), 1)

    @override_settings(BPWA_PUSH=RECORDER)
    def test_nothing_is_sent_for_a_save_that_is_rolled_back(self):
        """An import whose last row fails rolls every row back; none of them
        may have told anyone."""
        from django.db import transaction

        with self.captureOnCommitCallbacks(execute=True):
            try:
                with transaction.atomic():
                    self.a_view(notify_on_save=Greeting).after_save(self.user, created=False)
                    raise RuntimeError("a later row failed")
            except RuntimeError:
                pass
        self.assertEqual(Recorder.sent, [])

    @override_settings(BPWA_PUSH=RECORDER)
    def test_should_notify_blocks_it(self):
        view = self.a_view(
            notify_on_save=Greeting,
            should_notify=lambda self, obj, created: False,
        )
        view.after_save(self.user, created=False)
        self.assertEqual(Recorder.sent, [])

    @override_settings(BPWA_PUSH=RECORDER)
    def test_create_and_update_take_precedence(self):
        class OnCreate(Greeting):
            title = "created {obj.username}"

        view = self.a_view(notify_on_save=Greeting, notify_on_create=OnCreate)
        with self.captureOnCommitCallbacks(execute=True):
            view.after_save(self.user, created=True)
        self.assertEqual(Recorder.sent[0][1]["title"], "created ravi")

        Recorder.sent = []
        with self.captureOnCommitCallbacks(execute=True):
            view.after_save(self.user, created=False)
        self.assertEqual(Recorder.sent[0][1]["title"], "Hello ravi")

    @override_settings(BPWA_PUSH=RECORDER)
    def test_no_notification_declared_is_a_no_op(self):
        self.a_view().after_save(self.user, created=False)
        self.assertEqual(Recorder.sent, [])

    def test_the_chained_after_save_still_runs(self):
        calls = []
        base = type(
            "Base", (), {"after_save": lambda self, obj, created: calls.append(obj)}
        )
        view = type("View", (BloxNotify, base), {})()
        view.after_save(self.user, created=False)
        self.assertEqual(calls, [self.user])

    def test_works_without_an_after_save_to_chain_to(self):
        """The mixin has to survive a plain Django CBV with no Blox hook."""
        view = type("View", (BloxNotify,), {})()
        view.after_save(self.user, created=False)  # must not raise

    @override_settings(BPWA_PUSH=RECORDER)
    def test_a_broken_notification_does_not_undo_the_save(self):
        """The record is the user's work; the message is a courtesy."""
        class Broken(Greeting):
            title = "{obj.nope}"

        view = self.a_view(notify_on_save=Broken)
        with self.assertLogs("bpwa.notify", level="ERROR"):
            with self.captureOnCommitCallbacks(execute=True):
                view.after_save(self.user, created=False)  # must not raise


class PushChecks(TestCase):
    def ids(self, fn, **settings_kwargs):
        with override_settings(**settings_kwargs):
            return [issue.id for issue in fn(None)]

    def webpush(self, **overrides):
        config = {
            "BACKEND": "bpwa.push.WebPushBackend",
            "VAPID_PUBLIC_KEY": GOOD_KEY,
            "VAPID_PRIVATE_KEY": "secret",
            "VAPID_CLAIMS": {"sub": "mailto:a@b.com"},
        }
        config.update(overrides)
        return {"default": config}

    def test_console_backend_needs_nothing(self):
        self.assertEqual(
            self.ids(checks.check_push_backend, BPWA_PUSH=CONSOLE), []
        )

    def test_a_complete_webpush_config_is_silent(self):
        self.assertEqual(
            self.ids(checks.check_push_backend, BPWA_PUSH=self.webpush()), []
        )

    def test_missing_private_key(self):
        self.assertIn(
            "bpwa.E003",
            self.ids(checks.check_push_backend, BPWA_PUSH=self.webpush(VAPID_PRIVATE_KEY="")),
        )

    def test_missing_public_key(self):
        """Without it nothing can subscribe, so there is nothing to send to."""
        self.assertIn(
            "bpwa.E003",
            self.ids(checks.check_push_backend, BPWA_PUSH=self.webpush(VAPID_PUBLIC_KEY="")),
        )

    def test_malformed_public_key(self):
        """subscribe() throws InvalidCharacterError naming nothing."""
        self.assertIn(
            "bpwa.E003",
            self.ids(checks.check_push_backend, BPWA_PUSH=self.webpush(VAPID_PUBLIC_KEY="nonsense")),
        )

    def test_bad_vapid_sub_claim(self):
        """Push services answer 401 and explain only in the response body."""
        self.assertIn(
            "bpwa.E003",
            self.ids(
                checks.check_push_backend,
                BPWA_PUSH=self.webpush(VAPID_CLAIMS={"sub": "admin"}),
            ),
        )

    def test_the_projects_own_config_passes(self):
        self.assertEqual(checks.check_push_backend(None), [])


class NotifyChecks(TestCase):
    """bpwa.W005, against hand-built view classes."""

    def run_check(self, *views):
        with mock.patch.object(checks, "screen_classes", return_value=views):
            return [issue.id for issue in checks.check_notifications(None)]

    def blox_form_view(self):
        """A stand-in for BloxUpdateView: bcore-module, defines after_save."""
        cls = type("BloxFormMixin", (), {"after_save": lambda self, obj, created: None})
        cls.__module__ = "bcore.views"
        return cls

    def test_a_correct_screen_is_silent(self):
        view = type("Good", (BloxNotify, self.blox_form_view()), {"notify_on_save": Greeting})
        self.assertEqual(self.run_check(view), [])

    def test_no_notification_declared_is_silent(self):
        view = type("Plain", (self.blox_form_view(),), {})
        self.assertEqual(self.run_check(view), [])

    def test_attribute_without_the_mixin(self):
        """An unknown attribute on a Django view is simply unused."""
        view = type("Forgot", (self.blox_form_view(),), {"notify_on_save": Greeting})
        self.assertIn("bpwa.W005", self.run_check(view))

    def test_mixin_after_the_view_never_fires(self):
        """class X(BloxUpdateView, BloxNotify) -- the view's after_save wins."""
        view = type("Backwards", (self.blox_form_view(), BloxNotify), {"notify_on_save": Greeting})
        self.assertIn("bpwa.W005", self.run_check(view))

    def test_attribute_that_is_not_a_notification(self):
        view = type("Wrong", (BloxNotify, self.blox_form_view()), {"notify_on_save": "Greeting"})
        self.assertIn("bpwa.W005", self.run_check(view))

    def test_link_that_does_not_reverse(self):
        class Bad(Greeting):
            link = "no_such_route"

        view = type("BadLink", (BloxNotify, self.blox_form_view()), {"notify_on_save": Bad})
        self.assertIn("bpwa.W005", self.run_check(view))

    def test_list_route_link_taking_no_arguments_is_accepted(self):
        class ToList(Greeting):
            link = "user_list"

        view = type("Fine", (BloxNotify, self.blox_form_view()), {"notify_on_save": ToList})
        self.assertEqual(self.run_check(view), [])

    def test_notification_without_a_title(self):
        class Untitled(Greeting):
            title = ""

        view = type("NoTitle", (BloxNotify, self.blox_form_view()), {"notify_on_save": Untitled})
        self.assertIn("bpwa.W005", self.run_check(view))


@override_settings(ALLOWED_HOSTS=["localhost"])
class WorkerPush(ClientCase):
    def body(self):
        return self.client.get("/sw.js").content.decode()

    def test_shows_a_notification_for_every_push(self):
        """A push that shows nothing makes Chrome post its own message instead."""
        self.assertIn("showNotification", self.body())

    def test_handles_the_tap(self):
        self.assertIn("notificationclick", self.body())

    def test_reuses_an_open_window_rather_than_stacking_one(self):
        body = self.body()
        self.assertIn("includeUncontrolled", body)
        self.assertIn("client.focus()", body)

    def test_survives_a_rotated_endpoint(self):
        self.assertIn("pushsubscriptionchange", self.body())


@override_settings(ALLOWED_HOSTS=["localhost"])
class SubscribeCard(TestCase):
    def setUp(self):
        self.client = Client(SERVER_NAME="localhost")
        self.user = User.objects.create_user("ravi", password="x")

    def page(self):
        return self.client.get("/users/").content.decode()

    def test_hidden_from_anonymous_visitors(self):
        """There is nobody to route a subscription to."""
        html = self.client.get("/login/").content.decode()
        self.assertNotIn("bpwa-push", html)

    def test_offered_to_a_signed_in_user(self):
        self.user.is_superuser = self.user.is_staff = True
        self.user.save()
        self.client.force_login(self.user)
        self.assertIn("bpwa-push", self.page())

    def test_exposes_the_js_api(self):
        self.user.is_superuser = self.user.is_staff = True
        self.user.save()
        self.client.force_login(self.user)
        self.assertIn("window.blox.push", self.page())

    @override_settings(BPWA_PUSH=CONSOLE)
    def test_nothing_is_offered_without_a_vapid_key(self):
        """Chrome refuses subscribe() with no applicationServerKey."""
        self.user.is_superuser = self.user.is_staff = True
        self.user.save()
        self.client.force_login(self.user)
        self.assertNotIn("bpwa-push", self.page())


class Registry(TestCase):
    """A notification is listable only if it says what to call it."""

    def test_a_labelled_class_is_listed(self):
        class Listed(BloxNotification):
            label = "Listed thing"
            title = "x"

        self.assertIn(Listed.key(), registry())

    def test_an_unlabelled_class_is_not(self):
        """A shared base carries wording and audience but is never sent.

        Listing it would offer the user a toggle over nothing.
        """
        class Shared(BloxNotification):
            title = "x"

        self.assertNotIn(Shared.key(), registry())

    def test_a_labelled_subclass_of_an_unlabelled_base_is_found(self):
        """The walk has to recurse; the real shape is exactly this."""
        class Base(BloxNotification):
            title = "x"

        class Leaf(Base):
            label = "Leaf"

        found = registry()
        self.assertIn(Leaf.key(), found)
        self.assertNotIn(Base.key(), found)


class MutedRecipients(TestCase):
    def setUp(self):
        Recorder.sent = []
        self.user = User.objects.create_user("ravi")
        a_subscription(self.user)

    @override_settings(BPWA_PUSH=RECORDER)
    def test_absent_row_means_on(self):
        """The default has to be on: push already cost a browser permission."""
        Greeting.send(obj=self.user, count=1)
        self.assertEqual(len(Recorder.sent), 1)

    @override_settings(BPWA_PUSH=RECORDER)
    def test_a_mute_stops_it(self):
        NotificationPreference.objects.create(
            user=self.user, notification=Greeting.key(), muted=True
        )
        Greeting.send(obj=self.user, count=1)
        self.assertEqual(Recorder.sent, [])

    @override_settings(BPWA_PUSH=RECORDER)
    def test_an_unmuted_row_still_sends(self):
        NotificationPreference.objects.create(
            user=self.user, notification=Greeting.key(), muted=False
        )
        Greeting.send(obj=self.user, count=1)
        self.assertEqual(len(Recorder.sent), 1)

    @override_settings(BPWA_PUSH=RECORDER)
    def test_a_mute_survives_an_overridden_should_send(self):
        """The reason the filter is in deliver() and not should_send().

        An app overriding should_send() -- the common case, to drop the actor
        -- would otherwise lose the mute by forgetting super(), and a mute
        that stops working says nothing.
        """
        class Loud(Greeting):
            def should_send(self, obj, user):
                return True

        NotificationPreference.objects.create(
            user=self.user, notification=Loud.key(), muted=True
        )
        Loud.send(obj=self.user, count=1)
        self.assertEqual(Recorder.sent, [])

    @override_settings(BPWA_PUSH=RECORDER)
    def test_a_mute_on_one_kind_does_not_touch_another(self):
        class Other(Greeting):
            pass

        NotificationPreference.objects.create(
            user=self.user, notification=Other.key(), muted=True
        )
        Greeting.send(obj=self.user, count=1)
        self.assertEqual(len(Recorder.sent), 1)


class Capabilities(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("ravi")

    def test_everything_is_allowed_by_default(self):
        for key in capabilities.KEYS:
            self.assertTrue(capabilities.allowed(self.user, key), key)

    def test_a_switch_refuses_one(self):
        CapabilityPreference.objects.create(
            user=self.user, capability="camera", disabled=True
        )
        user = User.objects.get(pk=self.user.pk)
        self.assertFalse(capabilities.allowed(user, "camera"))
        self.assertTrue(capabilities.allowed(user, "geolocation"))

    def test_an_enabled_row_is_not_a_switch(self):
        CapabilityPreference.objects.create(
            user=self.user, capability="camera", disabled=False
        )
        self.assertTrue(
            capabilities.allowed(User.objects.get(pk=self.user.pk), "camera")
        )

    def test_anonymous_has_no_switches(self):
        """Reading them would be a query per page for a user with no rows."""
        self.assertEqual(capabilities.disabled_keys(AnonymousUser()), set())

    def test_listed_is_everything_by_default(self):
        self.assertEqual(
            [c["key"] for c in capabilities.listed()], capabilities.KEYS
        )

    @override_settings(BPWA_CAPABILITIES=["geolocation", "camera"])
    def test_the_setting_trims_and_orders(self):
        self.assertEqual(
            [c["key"] for c in capabilities.listed()], ["geolocation", "camera"]
        )

    @override_settings(BPWA_CAPABILITIES=["camera", "teleport"])
    def test_an_unknown_key_is_dropped_and_reported(self):
        """Dropped silently it would look like the screen ignoring the setting."""
        self.assertEqual([c["key"] for c in capabilities.listed()], ["camera"])
        issues = checks.check_capabilities(None)
        self.assertEqual([i.id for i in issues], ["bpwa.W006"])
        self.assertIn("teleport", issues[0].msg)

    @override_settings(BPWA_CAPABILITIES="camera")
    def test_a_non_list_setting_is_reported(self):
        self.assertEqual([i.id for i in checks.check_capabilities(None)], ["bpwa.W006"])

    def test_every_key_is_probed_by_the_javascript(self):
        """Two files, nothing joining them.

        A key here with no probe there renders a row saying so, which is
        better than one stuck on an ellipsis -- but it is still a bug, and
        this is the only thing that would catch it.
        """
        js = render_to_string("bpwa/device.html", {"device_disabled": []})
        probes = js.split("var PROBES = {", 1)[1].split("};", 1)[0]
        for key in capabilities.KEYS:
            self.assertIn(f"{key}:", probes, f"{key} has no probe in device.html")


class HiddenAttribute(TestCase):
    """Every element a script hides must actually go away.

    An author `display` rule beats the UA stylesheet's `[hidden]{display:none}`,
    so a class that sets display makes the hidden attribute inert: the element
    shows whatever the script decided, and the button that sets `.hidden`
    appears to do nothing. Nothing errors, which is why this is pinned.
    """

    def test_the_prompt_cards_respect_hidden(self):
        """Without this the install and push cards never dismiss.

        Both set `.hidden` to put themselves away -- on the close button, on a
        successful subscribe, and on install -- and `.bpwa-card` sets
        `display:flex`.
        """
        css = render_to_string("bpwa/head.html", {})
        self.assertIn(".bpwa-card[hidden]", css)

    def test_the_settings_buttons_respect_hidden(self):
        css = render_to_string(
            "bpwa/settings.html",
            {"base_template": "bpwa/base.html", "title": "t",
             "kinds": [], "capabilities": [], "devices": []},
        )
        self.assertIn(".np-btn[hidden]", css)


class SecureContext(TestCase):
    """A capability missing because of http must not read as missing hardware."""

    def js(self):
        return render_to_string("bpwa/device.html", {"device_disabled": []})

    def test_only_vibration_survives_an_insecure_origin(self):
        """Everything else is gated on a secure context, so it is absent.

        Reported as 'unsupported' it sends people to check the phone, when
        the answer is the URL -- a dev server on a LAN IP is plain http and
        only localhost is exempt.
        """
        probes = self.js().split("var PROBES = {", 1)[1].split("\n  };", 1)[0]
        # One probe per line, so the line is the unit -- brace matching here
        # would trip over the nested function in every entry.
        lines = {
            line.split(":", 1)[0].strip(): line
            for line in probes.splitlines()
            if ":" in line
        }
        insecure_ok = [
            key for key in capabilities.KEYS
            if "secure: false" in lines.get(key, "")
        ]
        self.assertEqual(insecure_ok, ["vibration"])
        # And the rest really are listed, or the filter above proves nothing.
        self.assertEqual(sorted(lines) , sorted(capabilities.KEYS))

    def test_the_insecure_state_is_reachable(self):
        self.assertIn("'insecure'", self.js())
        self.assertIn("isSecureContext", self.js())

    def test_unsupported_says_browser_not_device(self):
        """These are browser APIs. A phone with Bluetooth still reports
        nothing on Firefox or Safari, and 'device' sends people to the
        hardware."""
        html = render_to_string(
            "bpwa/settings.html",
            {"base_template": "bpwa/base.html", "title": "t",
             "kinds": [], "capabilities": [], "devices": []},
        )
        self.assertIn("Not in this browser", html)
        self.assertNotIn("Not on this device", html)


#: Same reason as bcore's: an upload is written to MEDIA_ROOT and stays there
#: after the test database is thrown away.
BRAND_MEDIA = tempfile.mkdtemp(prefix="bpwa-test-media-")


@override_settings(ALLOWED_HOSTS=["localhost"], MEDIA_ROOT=BRAND_MEDIA)
class IconsFromTheAdmin(ClientCase):
    """An app icon uploaded on the Theme replaces the static set.

    bpwa reads bcore's Theme through an optional import, so this is the one
    place the two apps meet. If it breaks, the manifest quietly goes on
    serving the placeholder icons and the rebrand looks like it did nothing.
    """

    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(BRAND_MEDIA, ignore_errors=True)

    def setUp(self):
        super().setUp()
        from bcore.models import Theme

        self.Theme = Theme

    def upload(self, size=600):
        from io import BytesIO

        from django.core.files.uploadedfile import SimpleUploadedFile
        from PIL import Image

        buffer = BytesIO()
        Image.new("RGBA", (size, size), (30, 90, 230, 255)).save(buffer, format="PNG")
        return SimpleUploadedFile("mark.png", buffer.getvalue(), "image/png")

    def branded(self):
        return self.Theme.objects.create(
            name="branded", is_active=True, app_icon=self.upload()
        )

    def test_without_an_upload_the_static_icons_are_used(self):
        self.assertTrue(all(icon.get("src") for icon in conf.icons()))

    def test_an_upload_replaces_the_whole_set(self):
        """Mixing sources would put two logos on one home screen."""
        self.branded()
        icons = conf.icons()
        self.assertEqual(len(icons), 3)
        self.assertTrue(all(icon["src"] is None for icon in icons))
        self.assertTrue(all(icon["url"] for icon in icons))

    def test_the_manifest_serves_the_uploaded_icons(self):
        self.branded()
        data = json.loads(self.client.get("/manifest.webmanifest").content)
        srcs = [icon["src"] for icon in data["icons"]]
        self.assertEqual(len(srcs), 3)
        for src in srcs:
            self.assertIn("/media/", src)

    def test_the_manifest_still_declares_a_maskable_one(self):
        """Android crops a non-maskable icon and the logo comes out chewed."""
        self.branded()
        data = json.loads(self.client.get("/manifest.webmanifest").content)
        self.assertIn("maskable", [i.get("purpose") for i in data["icons"]])

    def test_an_installable_size_is_still_declared(self):
        """Below 192 Chrome never offers installation and says nothing."""
        self.branded()
        self.assertGreaterEqual(
            max(conf.icon_px(icon) for icon in conf.icons()), conf.INSTALLABLE_AT
        )

    def test_the_checks_pass_on_an_uploaded_set(self):
        self.branded()
        self.assertEqual(
            [w.id for w in checks.check_icons(None)], []
        )

    def test_the_worker_precaches_the_uploaded_icons(self):
        self.branded()
        urls = [url for url, _ in conf.precache_entries()]
        self.assertTrue(any("/media/" in url for url in urls))

    def test_the_cache_name_changes_when_the_logo_does(self):
        """Otherwise every installed client keeps serving the old icon."""
        before = conf.version()
        self.branded()
        self.assertNotEqual(before, conf.version())

    def test_precache_entries_are_not_duplicated(self):
        """cache.addAll on a duplicate is a wasted download on a phone."""
        self.branded()
        urls = [url for url, _ in conf.precache_entries()]
        self.assertEqual(len(urls), len(set(urls)))


@override_settings(ALLOWED_HOSTS=["localhost"], MEDIA_ROOT=BRAND_MEDIA)
class ServiceWorkerIcon(IconsFromTheAdmin):
    """The worker's default notification icon, for an uploaded logo.

    Regression: the view resolved it as resolve(icon["src"]), and a
    theme-uploaded icon carries url/path with src=None. The worker got a
    static URL built from None, so every notification fell back to the
    browser's default glyph while the home screen showed the logo.
    """

    def test_the_worker_serves_the_uploaded_icon(self):
        self.branded()
        body = self.client.get("/sw.js").content.decode()
        line = [l for l in body.splitlines() if l.startswith("const DEFAULT_ICON")][0]
        self.assertIn("/media/", line)
        self.assertNotIn("None", line)

    def test_the_worker_serves_a_static_icon_when_nothing_is_uploaded(self):
        body = self.client.get("/sw.js").content.decode()
        line = [l for l in body.splitlines() if l.startswith("const DEFAULT_ICON")][0]
        self.assertIn("icon-512", line)


@override_settings(ALLOWED_HOSTS=["localhost"])
class ServedIcons(SimpleTestCase):
    """bpwa.W007: the icons are reachable once DEBUG is off.

    check_icons asks finders.find(), which is true for a file in
    STATICFILES_DIRS whether or not anything serves it. Every icon 404s in
    production and the app silently stops being installable.
    """

    def issues(self):
        return [w.id for w in checks.check_served(None)]

    @override_settings(DEBUG=True)
    def test_development_is_left_alone(self):
        """runserver serves static itself, so there is nothing to warn about."""
        self.assertEqual(self.issues(), [])

    @override_settings(DEBUG=False, STATIC_ROOT=None)
    def test_no_static_root_is_reported(self):
        """collectstatic cannot even run, so nothing is ever served."""
        self.assertEqual(self.issues(), ["bpwa.W007"])

    @override_settings(DEBUG=False)
    def test_icons_missing_from_static_root_are_reported(self):
        with tempfile.TemporaryDirectory() as empty:
            with override_settings(STATIC_ROOT=empty):
                self.assertEqual(self.issues(), ["bpwa.W007"] * 3)

    @override_settings(DEBUG=False)
    def test_a_collected_set_passes(self):
        with tempfile.TemporaryDirectory() as root:
            icons = Path(root) / "icons"
            icons.mkdir()
            for name in ("icon-192.png", "icon-512.png", "icon-maskable-512.png"):
                (icons / name).write_bytes(b"")
            with override_settings(STATIC_ROOT=root):
                self.assertEqual(self.issues(), [])


RECORDER_KEYED = {
    "default": {"BACKEND": "tests.test_bpwa.Recorder", "VAPID_PUBLIC_KEY": GOOD_KEY}
}
FAILS_KEYED = {
    "default": {"BACKEND": "tests.test_bpwa.AlwaysFails", "VAPID_PUBLIC_KEY": GOOD_KEY}
}


@override_settings(ALLOWED_HOSTS=["localhost"], BPWA_PUSH=RECORDER_KEYED)
class SendTestButton(TestCase):
    """The settings screen's "Send test" button.

    The push chain has five links and a break in any of them looks the same
    from a phone: nothing happens. This is the one way a user can tell the
    difference, so each answer it can give is pinned.
    """

    def setUp(self):
        # get_user_model, not the auth.User the rest of this file imports: a
        # project with AUTH_USER_MODEL swapped cannot even build that manager.
        self.User = get_user_model()
        self.client = Client(SERVER_NAME="localhost")
        self.user = self.User.objects.create_user("ravi", password="x")
        self.client.force_login(self.user)
        Recorder.sent = []

    def press(self):
        return self.client.post("/settings/", {"send_test": "1"})

    def test_it_sends_to_this_user_only(self):
        other = self.User.objects.create_user("meera")
        a_subscription(self.user)
        a_subscription(other, endpoint="https://push.example/other")

        response = self.press()

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response["Location"], "/settings/?test=sent")
        self.assertEqual(len(Recorder.sent), 1)
        subscription, payload = Recorder.sent[0]
        self.assertEqual(subscription.user, self.user)
        self.assertIn("Test", payload["title"])

    def test_no_device_is_said_rather_than_silently_doing_nothing(self):
        """The commonest case: notifications were never turned on."""
        response = self.press()
        self.assertEqual(response["Location"], "/settings/?test=nodevice")
        self.assertEqual(Recorder.sent, [])

    @override_settings(BPWA_PUSH=FAILS_KEYED)
    def test_a_refused_push_is_reported(self):
        a_subscription(self.user)
        self.assertEqual(self.press()["Location"], "/settings/?test=failed")

    @override_settings(BPWA_PUSH={"default": {"BACKEND": "tests.test_bpwa.Recorder"}})
    def test_no_vapid_key_is_reported_before_sending(self):
        """Without a public key nothing ever subscribed, so say that instead."""
        a_subscription(self.user)
        self.assertEqual(self.press()["Location"], "/settings/?test=unconfigured")
        self.assertEqual(Recorder.sent, [])

    def test_the_result_is_shown_on_the_page(self):
        response = self.client.get("/settings/?test=sent")
        self.assertContains(response, "It should arrive on every device")

    def test_an_unknown_result_shows_nothing(self):
        """?test= is user-supplied, so only a known key may render.

        The value is looked up in TEST_RESULTS rather than shown, which is
        what keeps a crafted link from putting words on somebody's settings
        page -- a "your account is locked, call this number" phishing link is
        exactly the shape that reaches.
        """
        response = self.client.get("/settings/?test=call+0800+111")
        # The class name is in the page's own stylesheet either way, so the
        # assertion is on the element being rendered, not on the string.
        self.assertNotContains(response, 'class="np-result"')
        self.assertNotContains(response, "0800")

    def test_it_is_not_a_kind_anyone_can_mute(self):
        """A test the user asked for must not be silently muted."""
        from bpwa.notify import registry

        self.assertNotIn("bpwa.notify.TestNotification", registry())

    def test_anonymous_cannot_press_it(self):
        self.client.logout()
        response = self.press()
        self.assertEqual(response.status_code, 302)
        self.assertIn("/login", response["Location"])
        self.assertEqual(Recorder.sent, [])

"""Notifications kept for each user: stored on send, shown, deleted, expired."""

from datetime import timedelta
from io import StringIO

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.management import call_command
from django.db import connection
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from bpwa.models import Notification, NotificationPreference, PushDelivery, PushSubscription
from bpwa.notify import BloxNotification
from bpwa.push import BaseBackend, PushFailed

User = get_user_model()
BELL = override_settings(BLOX_TOPBAR_INCLUDES=["bpwa/bell.html"])


class Fails(BaseBackend):
    def send(self, subscription, payload):
        raise PushFailed("boom")


class Note(BloxNotification):
    label = "Notes"
    title = "Hello {obj.username}"
    body = "A <b>note</b>"
    link = "user_detail"

    def recipients(self, obj):
        return [obj]


class Base(TestCase):
    def setUp(self):
        self.ann = User.objects.create_superuser("ann", password="x")
        self.bob = User.objects.create_user("bob", password="x")
        self.client.force_login(self.ann)

    def make(self, user, title="Hi", days=0, **kwargs):
        row = Notification.objects.create(user=user, title=title, link="/", **kwargs)
        if days:
            Notification.objects.filter(pk=row.pk).update(created=timezone.now() - timedelta(days=days))
        return row

    def page(self, url="/notifications/"):
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        return response.content.decode()


class Storing(Base):
    def test_kept_for_someone_with_no_device(self):
        result = Note.send(obj=self.ann)
        self.assertEqual(result.no_device, 1)
        row = Notification.objects.get()
        self.assertEqual((row.user, row.title, row.body, row.link, row.read),
                         (self.ann, "Hello ann", "A <b>note</b>", f"/users/{self.ann.pk}/", False))

    def test_one_row_however_many_devices(self):
        for n in range(2):
            PushSubscription.objects.create(user=self.ann, endpoint=f"https://p.example/{n}", p256dh="p", auth="a")
        Note.send(obj=self.ann)
        self.assertEqual(PushDelivery.objects.count(), 2)
        self.assertEqual(Notification.objects.count(), 1)

    def test_a_user_named_twice_gets_one(self):
        Note.send(obj=self.ann, to=[self.ann, self.ann])
        self.assertEqual(Notification.objects.count(), 1)

    def test_two_groups_do_not_make_two(self):
        for name in ("One", "Two"):
            self.ann.groups.add(Group.objects.create(name=name))
        Note.send(obj=self.ann, to=User.objects.filter(groups__name__in=["One", "Two"]))
        self.assertEqual(Notification.objects.count(), 1)

    def test_muted_and_skipped_users_get_none(self):
        class Skips(Note):
            def should_send(self, obj, user):
                return user != self.extra.get("actor")

        NotificationPreference.objects.create(user=self.bob, notification=Skips.key(), muted=True)
        Skips.send(obj=self.ann, to=[self.ann, self.bob], actor=self.ann)
        self.assertFalse(Notification.objects.exists())

    @override_settings(BPWA_PUSH={"default": {"BACKEND": "tests.test_notifications.Fails"}})
    def test_kept_when_the_push_fails(self):
        PushSubscription.objects.create(user=self.ann, endpoint="https://p.example/", p256dh="p", auth="a")
        with self.assertLogs("bpwa.notify", "WARNING"):
            Note.send(obj=self.ann)
        self.assertEqual(Notification.objects.count(), 1)

    def test_long_text_is_cut_to_the_column(self):
        class Long(Note):
            title = "x" * 300
            body = "y" * 900

        Long.send(obj=self.ann)
        row = Notification.objects.get()
        self.assertEqual((len(row.title), len(row.body)), (200, 500))


class Page(Base):
    def test_shows_only_your_own_and_escapes_them(self):
        Note.send(obj=self.ann)
        self.make(self.bob, "Secret for bob")
        html = self.page()
        self.assertIn("Hello ann", html)
        self.assertIn("A &lt;b&gt;note&lt;/b&gt;", html)
        self.assertNotIn("Secret for bob", html)

    def test_opening_it_marks_them_read(self):
        self.make(self.ann)
        self.assertIn('class="nt-row new"', self.page())
        self.assertTrue(Notification.objects.get().read)
        self.assertNotIn('class="nt-row new"', self.page())

    def test_only_the_rows_on_the_page_become_read(self):
        for n in range(51):
            self.make(self.ann, f"n{n}")
        self.assertIn("Page 1 of 2", self.page())
        self.assertEqual(Notification.objects.filter(read=False).count(), 1)
        self.assertIn("n0", self.page("/notifications/?page=2"))
        self.page("/notifications/?page=junk")

    def test_delete_one(self):
        keep, gone = self.make(self.ann, "keep"), self.make(self.ann, "gone")
        response = self.client.post("/notifications/", {"delete": gone.pk})
        self.assertRedirects(response, "/notifications/")
        self.assertEqual(list(Notification.objects.all()), [keep])

    def test_delete_all_is_only_your_own(self):
        self.make(self.ann), self.make(self.ann)
        theirs = self.make(self.bob)
        self.client.post("/notifications/", {"delete_all": "1"})
        self.assertEqual(list(Notification.objects.all()), [theirs])

    def test_cannot_delete_someone_elses(self):
        theirs = self.make(self.bob)
        self.client.post("/notifications/", {"delete": theirs.pk})
        self.assertTrue(Notification.objects.filter(pk=theirs.pk).exists())

    def test_a_junk_post_deletes_nothing(self):
        self.make(self.ann)
        for data in ({}, {"delete": "abc"}, {"delete": ""}, {"delete": "²"}, {"delete": "9" * 40}):
            self.assertEqual(self.client.post("/notifications/", data).status_code, 302)
        self.assertEqual(Notification.objects.count(), 1)

    def test_needs_a_login(self):
        self.make(self.ann)
        self.client.logout()
        for call in (self.client.get, self.client.post):
            self.assertRedirects(call("/notifications/"), "/login/?next=/notifications/")
        self.assertEqual(Notification.objects.count(), 1)

    @override_settings(BPWA_BASE_TEMPLATE="bpwa/base.html")
    def test_works_without_the_blox_page(self):
        self.make(self.ann, "Plain")
        self.assertIn("Plain", self.page())


class Expiry(Base):
    def test_old_ones_are_hidden_and_go_on_the_next_send(self):
        self.make(self.bob, "old", days=31), self.make(self.ann, "old", days=31)
        self.make(self.ann, "recent", days=29)
        html = self.page()
        self.assertNotIn("old", html.split('class="nt-list"')[1].split("</main>")[0])
        self.assertIn("recent", html)
        Note.send(obj=self.ann)
        self.assertEqual(set(Notification.objects.values_list("title", flat=True)), {"recent", "Hello ann"})

    @override_settings(BPWA_NOTIFICATION_DAYS=0)
    def test_zero_keeps_them(self):
        self.make(self.ann, "ancient", days=900)
        Note.send(obj=self.ann)
        self.assertIn("ancient", self.page())

    def test_the_command_clears_them_too(self):
        self.make(self.ann, days=31), self.make(self.ann)
        out = StringIO()
        call_command("bpwa_prune", "--dry-run", stdout=out)
        self.assertIn("would delete 1 notifications", out.getvalue())
        self.assertEqual(Notification.objects.count(), 2)
        call_command("bpwa_prune", stdout=out)
        self.assertEqual(Notification.objects.count(), 1)


class Bell(Base):
    @BELL
    def test_counts_only_your_new_ones(self):
        self.make(self.ann), self.make(self.ann), self.make(self.ann, read=True)
        self.make(self.ann, days=31), self.make(self.bob)
        self.assertIn('aria-label="Notifications, 2 new"', self.page("/users/"))
        self.assertIn('aria-label="Notifications"', self.page())  # opening it clears the count

    @BELL
    def test_not_drawn_before_signing_in(self):
        self.client.logout()
        self.assertNotIn('class="bpwa-bell"', self.page("/login/"))

    def test_costs_one_query_and_none_without_it(self):
        self.page("/users/")
        with CaptureQueriesContext(connection) as off:
            self.page("/users/")
        with BELL, CaptureQueriesContext(connection) as on:
            self.page("/users/")
        self.assertFalse([q for q in off if "bpwa_notification\"" in q["sql"]])
        self.assertEqual(len(on), len(off) + 1)


class Settings(Base):
    def test_devices_are_shown_only_where_push_is_set_up(self):
        self.assertIn('id="np-toggle"', self.page("/settings/"))
        with override_settings(BPWA_PUSH=None):
            html = self.page("/settings/")
        self.assertNotIn('id="np-toggle"', html)
        self.assertNotIn("Send test", html)
        self.assertIn("What you are notified about", html)

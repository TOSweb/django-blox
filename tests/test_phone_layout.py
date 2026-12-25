"""What the phone styles hang on: the second bulk bar, and which inline fields are wide."""

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.contrib.contenttypes.models import ContentType
from django.test import TestCase, override_settings
from django.urls import path

from bcore.views import BloxInline, BloxInlines, BloxListView, BloxUpdateView


class PermissionInline(BloxInline):
    model = Permission
    fields = ["name", "codename"]


class TypeUpdate(BloxInlines, BloxUpdateView):
    model = ContentType
    form_fields = ["model"]
    inlines = [PermissionInline]


class TypeList(BloxListView):
    model = ContentType
    columns = ["model"]
    bulk_actions = [{"key": "check", "label": "Check"}]


urlpatterns = [
    path("types/", TypeList.as_view(), name="types"),
    path("types/<int:pk>/", TypeUpdate.as_view(), name="type_edit"),
]


@override_settings(ROOT_URLCONF="tests.test_phone_layout", BLOX_NAV_CLASS=None, BLOX_LOGOUT_URL_NAME=None)
class PhoneLayout(TestCase):
    def setUp(self):
        self.client.force_login(get_user_model().objects.create_superuser("a", password="x"))

    def page(self, url):
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        return response.content.decode()

    def test_the_bulk_bar_is_above_and_below_the_list(self):
        html = self.page("/types/")
        above, rest = html.split('<div class="listing', 1)
        button = '<button type="submit" form="bulk-form" name="action" value="check"'
        for part in (above, rest):
            self.assertEqual(part.count(button), 1)
            self.assertEqual(part.count("data-bulk-count>"), 1)
        self.assertEqual(html.count('id="bulk-form"'), 1)

    def test_a_long_text_field_is_wide_and_a_short_one_is_not(self):
        long_, short = Permission._meta.get_field("name"), Permission._meta.get_field("codename")
        self.addCleanup(setattr, short, "max_length", short.max_length)
        short.max_length = 20
        self.assertGreater(long_.max_length, 100)
        html = self.page(f"/types/{ContentType.objects.first().pk}/")
        self.assertIn('<td data-label="Name" class="wide">', html)
        self.assertIn('<td data-label="Codename">', html)

    def test_the_card_layout_is_drawn_on_phones_and_for_many_columns(self):
        html = self.page("/types/")
        self.assertNotIn("(min-width:701px) and", html)
        self.assertIn(".inline-table tbody tr:not([hidden]){display:grid", html)
        self.assertIn(".inline-table:has(th:nth-child(6)) tbody tr:not([hidden]){display:grid", html)

    def test_a_search_box_with_a_plus_goes_under_its_label(self):
        # With a basis of 0 it fits in the label's line, a few pixels wide.
        html = self.page("/types/")
        for wrapper in (".f", ".inline-row td"):
            self.assertIn(f"{wrapper}:has(> .blox-create) > .lookup{{flex:1 1 50%;min-width:0}}", html)

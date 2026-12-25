"""did_you_mean, the strict suggest box, and the scoring behind them."""

import json
import sys
from unittest import mock

from django.contrib.admin.models import LogEntry
from django.contrib.auth.models import Group, User
from django.contrib.messages.storage.fallback import FallbackStorage
from django.test import RequestFactory, SimpleTestCase, TestCase

from bcore import checks
from bcore.spelling import alike, nearest, normal
from bcore.views import (
    BloxCreateView, BloxInline, BloxInlines, BloxLookup, BloxUpdateView,
)


class Names(BloxLookup):
    model = Group
    open_to_all = True
    url_name = "material_lookup"
    search_fields = ["name"]
    label_field = "name"
    ordering = ["name"]
    create_fields = ("name",)
    did_you_mean = True


class PersonCreate(BloxCreateView):
    model = User
    form_fields = ["username", "first_name"]
    suggests = {"first_name": {"lookup": Names, "strict": True, "create": True}}
    success_url_name = "user_list"


class PersonUpdate(BloxUpdateView):
    model = User
    form_fields = ["username", "first_name"]
    suggests = {"first_name": {"lookup": Names, "strict": True}}
    success_url_name = "user_list"


class EntryInline(BloxInline):
    model = LogEntry
    fields = ["object_repr", "action_flag"]
    suggests = {"object_repr": {"lookup": Names, "strict": True}}


class PersonLines(BloxInlines, BloxUpdateView):
    model = User
    form_fields = ["username"]
    inlines = [EntryInline]
    success_url_name = "user_list"


class NameCreate(BloxCreateView):
    model = Group
    form_fields = ["name"]
    did_you_mean = Names
    success_url_name = "user_list"


class Base(TestCase):
    def setUp(self):
        self.user = User.objects.create_superuser("ravi", password="x")
        for name in ("Cement", "White cement", "Steel 10mm", "Steel 12mm", "Plywood"):
            Group.objects.create(name=name)

    def request(self, method="get", data=None, user=None):
        request = getattr(RequestFactory(), method)("/x/", data or {})
        request.user = user or self.user
        request.session = {}
        request._messages = FallbackStorage(request)
        return request

    def search(self, term, lookup=Names, **params):
        response = lookup.as_view()(self.request(data={"q": term, **params}))
        return json.loads(response.content)

    def post(self, view, data, **kwargs):
        response = view.as_view()(self.request("post", data), **kwargs)
        if hasattr(response, "render"):
            response.render()
        return response

    def add(self, **data):
        return Names.create_response(self.request("post", data))


class Scoring(SimpleTestCase):
    def test_a_mistake_finds_the_name(self):
        names = ["Tent", "Cement 45 grade", "Plywood", "Steel 12mm"]
        self.assertEqual(nearest("cemnt", names)[0], 1)
        self.assertEqual(nearest("plywod", names), [2])
        self.assertEqual(nearest("ply wood", names), [2])
        self.assertEqual(nearest("zzzzz", names), [])
        self.assertEqual(nearest("--", names), [])

    def test_names_that_could_be_one_name(self):
        for a, b in (("Cemnt", "Cement"), ("cement ", "CEMENT"), ("12 mm ply", "ply 12mm"),
                     ("M-Sand", "msand"), ("Bunding wire", "Binding wire")):
            self.assertTrue(alike(a, b), (a, b))

    def test_names_that_are_two_things(self):
        for a, b in (("Steel 10mm", "Steel 12mm"), ("Cement", "White cement"),
                     ("Brass tee", "Brass elbow"), ("1.5mm wire", "15mm wire"),
                     ("M sand", "P sand")):
            self.assertFalse(alike(a, b), (a, b))

    def test_vowel_signs_are_kept(self):
        self.assertNotEqual(normal("कील"), normal("कल"))


class Searching(Base):
    def test_a_mistake_offers_the_closest_and_says_so(self):
        found = self.search("cemnt")
        self.assertTrue(found["similar"])
        self.assertEqual(found["results"][0]["text"], "Cement")

    def test_a_search_that_finds_something_is_as_before(self):
        found = self.search("steel")
        self.assertFalse(found["similar"])
        self.assertEqual(len(found["results"]), 2)

    def test_off_and_later_pages_offer_nothing(self):
        Off = type("Off", (Names,), {"did_you_mean": False})
        self.assertEqual(self.search("cemnt", Off)["results"], [])
        self.assertEqual(self.search("cemnt", page=2)["results"], [])

    def test_only_rows_this_user_may_see(self):
        class Scoped(Names):
            @classmethod
            def get_queryset(cls, term, user=None):
                return super().get_queryset(term, user).exclude(name="Cement")

        texts = [row["text"] for row in self.search("cemnt", Scoped)["results"]]
        self.assertNotIn("Cement", texts)

    def test_off_needs_no_package(self):
        Off = type("Off", (Names,), {"did_you_mean": False})
        with mock.patch.dict(sys.modules, {"rapidfuzz": None}):
            self.assertEqual(self.search("cemnt", Off)["results"], [])
            self.assertIsNone(Off.lookalikes(Group(name="Cement"), self.user))


class Adding(Base):
    def test_a_near_name_is_asked_about_and_not_saved(self):
        page = self.add(name="Cemnt").content.decode()
        self.assertIn("Use Cement", page)
        self.assertIn("No, add Cemnt", page)
        self.assertFalse(Group.objects.filter(name="Cemnt").exists())

    def test_use_hands_back_the_one_that_is_there(self):
        cement = Group.objects.get(name="Cement")
        page = self.add(name="Cemnt", **{"blox-use": cement.pk}).content.decode()
        self.assertIn('"text": "Cement"', page)
        self.assertEqual(Group.objects.count(), 5)

    def test_add_anyway(self):
        self.add(name="Cemnt", **{"blox-anyway": "1"})
        self.assertTrue(Group.objects.filter(name="Cemnt").exists())

    def test_the_same_name_cannot_be_added_at_all(self):
        page = self.add(name="cement", **{"blox-anyway": "1"}).content.decode()
        self.assertIn("is already in the list", page)
        self.assertNotIn("No, add", page)
        self.assertEqual(Group.objects.count(), 5)

    def test_a_different_number_is_not_asked_about(self):
        self.add(name="Steel 16mm")
        self.assertTrue(Group.objects.filter(name="Steel 16mm").exists())

    def test_junk_in_use_is_ignored(self):
        for junk in ("abc", "-1", "9" * 40, "1 or 1"):
            self.assertIn("Use Cement", self.add(name="Cemnt", **{"blox-use": junk}).content.decode())

    def test_the_create_screen_asks_too(self):
        self.assertIn("No, add Cemnt", self.post(NameCreate, {"name": "Cemnt"}).content.decode())
        self.assertEqual(Group.objects.count(), 5)
        self.assertEqual(self.post(NameCreate, {"name": "Cemnt", "blox-anyway": "1"}).status_code, 302)
        self.assertEqual(self.post(NameCreate, {"name": "Tiles"}).status_code, 302)
        self.assertEqual(Group.objects.count(), 7)


class Strict(Base):
    def test_text_that_is_not_in_the_list_is_refused(self):
        page = self.post(PersonCreate, {"username": "a", "first_name": "Cemnt"}).content.decode()
        self.assertIn("is not in the list", page)
        self.assertIn("Did you mean “Cement”?", page)
        self.assertIn("add it with +", page)
        self.assertFalse(User.objects.filter(username="a").exists())

    def test_the_list_spelling_is_saved(self):
        self.post(PersonCreate, {"username": "a", "first_name": "white  CEMENT"})
        self.assertEqual(User.objects.get(username="a").first_name, "White cement")

    def test_a_name_with_two_spaces_can_be_chosen(self):
        Group.objects.create(name="M  sand")
        self.post(PersonCreate, {"username": "a", "first_name": "M  sand"})
        self.assertEqual(User.objects.get(username="a").first_name, "M  sand")

    def test_an_old_value_stays_until_it_is_changed(self):
        old = User.objects.create(username="b", first_name="Old name")
        self.post(PersonUpdate, {"username": "bb", "first_name": "Old name"}, pk=old.pk)
        old.refresh_from_db()
        self.assertEqual((old.username, old.first_name), ("bb", "Old name"))
        page = self.post(PersonUpdate, {"username": "bb", "first_name": "Old nam"}, pk=old.pk)
        self.assertIn("is not in the list", page.content.decode())

    def rows(self, *names):
        data = {"username": "ravi", "entryinline-TOTAL_FORMS": len(names),
                "entryinline-INITIAL_FORMS": 0, "entryinline-MIN_NUM_FORMS": 0,
                "entryinline-MAX_NUM_FORMS": 1000}
        for i, name in enumerate(names):
            data[f"entryinline-{i}-object_repr"] = name
            data[f"entryinline-{i}-action_flag"] = 1
        return data

    def test_rows_inside_a_form(self):
        page = self.post(PersonLines, self.rows("Cement", "Plywod"), pk=self.user.pk)
        self.assertIn("Did you mean “Plywood”?", page.content.decode())
        self.assertEqual(LogEntry.objects.count(), 0)
        self.post(PersonLines, self.rows("cement", "Plywood"), pk=self.user.pk)
        self.assertEqual(sorted(LogEntry.objects.values_list("object_repr", flat=True)),
                         ["Cement", "Plywood"])

    def test_the_box_tells_the_browser(self):
        page = PersonLines.as_view()(self.request(), pk=self.user.pk).render().content.decode()
        self.assertIn('data-suggest-strict="1"', page)


class Check(SimpleTestCase):
    def ids(self, spec):
        with mock.patch.object(checks, "referenced_lookups", lambda: [Names]), \
                mock.patch.object(checks, "screen_classes", lambda: [NameCreate]), \
                mock.patch("importlib.util.find_spec", lambda name: spec):
            return [issue.id for issue in checks.check_spelling(None)]

    def test_the_package_is_missing(self):
        self.assertEqual(self.ids(None), ["blox.E014"])
        self.assertEqual(self.ids(object()), [])

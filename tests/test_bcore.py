"""What the framework has to keep doing, where nothing else would say.

bcore's failures are quiet by design: an unknown class attribute on a Django
view is just an unused attribute, so a screen with a mistyped declaration
renders the default and no traceback points at it. The declarations that have
to reach the browser are pinned here.
"""

import re
import json
import shutil
import tempfile
from types import SimpleNamespace
from unittest import mock

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import AnonymousUser, Group

# Not `from ...models import User`: a project that sets AUTH_USER_MODEL turns
# the built-in one off, and its manager then raises "Manager isn't available"
# the moment a test tries to create a user -- in setUpTestData, so the whole
# class errors and its tests are counted as never having run.
User = get_user_model()
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.exceptions import FieldDoesNotExist, ImproperlyConfigured
from django.core.management import call_command
from django.db.models import Q
from django.test import RequestFactory, TestCase, override_settings
from django.views.generic import View

from bcore import checks, context, views
from bcore.ordering import bucket_case, buckets_from_values
from bcore.models import BloxAssigned, BloxCreated, BloxOwned, Theme
from bcore.views import (
    SCOPE_ALL,
    BloxCreateView,
    BloxDeleteView,
    BloxDetailView,
    BloxListView,
    BloxLookup,
    BloxRoleScope,
    BloxUpdateView,
)
from bcore.widgets import BloxLookupWidget, BloxSuggestWidget


class Thing:
    """Stands in for a model instance; the lookup only ever reads attributes."""

    def __init__(self, pk, name, unit=""):
        self.pk = pk
        self.name = name
        self.unit = unit

    def __str__(self):
        return self.name


class ThingLookup(BloxLookup):
    label_field = "name"
    extra_fields = {"unit": "unit"}
    url_name = "material_lookup"


class LookupRows(TestCase):
    def test_a_row_is_id_text_and_the_declared_extras(self):
        row = ThingLookup.get_row(Thing(3, "Cement", "Bags"))
        self.assertEqual(row, {"id": 3, "text": "Cement", "unit": "Bags"})

    def test_extras_are_flat_and_stringified(self):
        """Flat so the widget reads row[key] knowing nothing of what it means."""
        row = ThingLookup.get_row(Thing(1, "Sand", 12))
        self.assertEqual(row["unit"], "12")

    def test_a_missing_extra_is_empty_not_absent(self):
        """A key that comes and goes would make the browser branch on it."""
        row = ThingLookup.get_row(Thing(1, "Sand", None))
        self.assertEqual(row["unit"], "")

    def test_no_extras_declared_is_just_id_and_text(self):
        class Plain(BloxLookup):
            label_field = "name"

        self.assertEqual(Plain.get_row(Thing(2, "Steel")), {"id": 2, "text": "Steel"})

    def test_extra_relations_are_select_related(self):
        """Or drawing five rows costs five extra queries."""
        class Spanning(BloxLookup):
            extra_fields = {"unit": "supplier__unit", "code": "code"}

        self.assertEqual(Spanning.extra_related(), ["supplier"])


class SuggestWidget(TestCase):
    """The text half of the pair: the value is what was typed, not a pk."""

    def widget(self, fills=None):
        w = BloxSuggestWidget(ThingLookup, fills=fills)
        return w, w.build_attrs({})

    def test_it_is_a_text_input_not_a_select(self):
        """A select cannot hold a material the catalogue has never heard of."""
        w, _ = self.widget()
        self.assertNotIsInstance(w, BloxLookupWidget)
        self.assertEqual(w.input_type, "text")

    def test_it_carries_the_endpoint_and_the_typing_rules(self):
        _, attrs = self.widget()
        self.assertEqual(attrs["data-suggest-url"], "/lookup/material/")
        self.assertEqual(attrs["data-suggest-min"], ThingLookup.min_term_length)
        self.assertEqual(attrs["data-suggest-debounce"], ThingLookup.debounce_ms)

    def test_autocomplete_is_off(self):
        """The browser's own history dropdown covers the suggestion list."""
        _, attrs = self.widget()
        self.assertEqual(attrs["autocomplete"], "off")

    def test_fills_ride_along_as_json(self):
        _, attrs = self.widget(fills={"unit": "unit"})
        self.assertEqual(json.loads(attrs["data-suggest-fills"]), {"unit": "unit"})

    def test_no_fills_means_no_attribute(self):
        _, attrs = self.widget()
        self.assertNotIn("data-suggest-fills", attrs)


class UniqueLabels(TestCase):
    """Deduplicating a suggest list, where the label is the answer."""

    def rows(self, cls, things):
        results = [cls.get_row(t) for t in things]
        if cls.unique_labels:
            seen = set()
            results = [r for r in results
                       if not (r["text"] in seen or seen.add(r["text"]))]
        return [r["text"] for r in results]

    def test_off_by_default(self):
        """A lookup's label describes a row and the pk is the answer, so two
        rows reading alike are two real records and hiding one hides data."""
        self.assertFalse(BloxLookup.unique_labels)

    def test_repeats_collapse_when_on(self):
        class Deduped(ThingLookup):
            unique_labels = True

        things = [Thing(i, "Cement") for i in range(5)] + [Thing(9, "M sand")]
        self.assertEqual(self.rows(Deduped, things), ["Cement", "M sand"])

    def test_repeats_survive_when_off(self):
        things = [Thing(1, "Cement"), Thing(2, "Cement")]
        self.assertEqual(self.rows(ThingLookup, things), ["Cement", "Cement"])

    def test_the_first_of_a_repeat_is_the_one_kept(self):
        """So the row's extras come from the catalogue's own ordering rather
        than whichever duplicate the database happened to return last."""
        class Deduped(ThingLookup):
            unique_labels = True

        rows = [Deduped.get_row(t) for t in
                [Thing(1, "Cement", "Bags"), Thing(2, "Cement", "Tonnes")]]
        seen, kept = set(), []
        for r in rows:
            if r["text"] not in seen:
                seen.add(r["text"])
                kept.append(r)
        self.assertEqual(kept[0]["unit"], "Bags")


class OwnershipAbstracts(TestCase):
    """The abstract bases app models inherit for "who made this" / "who is it for".

    Read off `_meta` rather than by inheriting them here: bcore may not carry a
    concrete model, not even a test one, so there is nothing in this app to
    attach them to. Everything asserted below is a declaration whose loss is
    silent -- the models keep working, they just stop meaning what they said.
    """

    def test_all_three_are_abstract(self):
        """A base that loses this gets a real table in bcore: a migration, and
        a framework app carrying data, which is the one rule with no exceptions."""
        for base in (BloxCreated, BloxAssigned, BloxOwned):
            with self.subTest(base.__name__):
                self.assertTrue(base._meta.abstract)

    def test_created_carries_one_field_and_assigned_carries_one_relation(self):
        self.assertEqual([f.name for f in BloxCreated._meta.fields], ["created_by"])
        self.assertEqual(
            [f.name for f in BloxAssigned._meta.many_to_many], ["assigned_to"]
        )

    def test_owned_is_both(self):
        """The combination is the point; inheriting one base has to give both."""
        self.assertEqual([f.name for f in BloxOwned._meta.fields], ["created_by"])
        self.assertEqual([f.name for f in BloxOwned._meta.many_to_many], ["assigned_to"])

    # -- the declarations whose loss is silent ------------------------------

    def test_neither_relation_cascades(self):
        """CASCADE here would delete a user's records along with the user, and
        nothing would report it -- the rows are simply gone afterwards."""
        self.assertEqual(
            BloxCreated._meta.get_field("created_by").remote_field.on_delete.__name__,
            "PROTECT",
        )

    def test_created_by_is_nullable(self):
        """Rows are not only made by screens: an import command
        creates them with no request behind it, and a non-null column would
        make the importer invent a user to satisfy it."""
        field = BloxCreated._meta.get_field("created_by")
        self.assertTrue(field.null)
        self.assertTrue(field.blank)

    def test_assigned_to_is_optional(self):
        """An unassigned row has to be saveable, or a create form cannot submit
        until someone has been picked."""
        self.assertTrue(BloxAssigned._meta.get_field("assigned_to").blank)

    def test_both_follow_AUTH_USER_MODEL(self):
        """Hardcoding auth.User would break the first project with a custom
        user model, and break it at import time in their app, not ours."""
        for base, name in ((BloxCreated, "created_by"), (BloxAssigned, "assigned_to")):
            with self.subTest(name):
                self.assertEqual(
                    base._meta.get_field(name).remote_field.model,
                    settings.AUTH_USER_MODEL,
                )

    def test_reverse_names_are_scoped_by_app_as_well_as_class(self):
        """With only %(class)s, two apps having a same-named model collide on
        the reverse accessor, and Django reports it as fields.E304 against
        whichever app loaded second -- so the break lands on a project that did
        nothing wrong."""
        for base, name in ((BloxCreated, "created_by"), (BloxAssigned, "assigned_to")):
            with self.subTest(name):
                related_name = base._meta.get_field(name).remote_field.related_name
                self.assertIn("%(app_label)s", related_name)
                self.assertIn("%(class)s", related_name)

    def test_the_field_names_are_what_bcore_will_filter_on(self):
        """These two names are the whole reason the bases exist: bcore can
        scope a queryset without being told a path because it declared them.
        Renaming one is an API change for every app that inherited it."""
        self.assertEqual(
            {f.name for f in BloxOwned._meta.fields}
            | {f.name for f in BloxOwned._meta.many_to_many},
            {"created_by", "assigned_to"},
        )


class FakeMeta:
    """Answers get_field for a named set of fields and raises for the rest."""

    def __init__(self, fields):
        self.present = set(fields)

    def get_field(self, name):
        if name not in self.present:
            raise FieldDoesNotExist(name)
        return name


class FakeModel:
    """Stands in for an app model. bcore may not carry a concrete one, and the
    scoping only ever asks whether a field exists."""

    __name__ = "Indent"

    def __init__(self, fields=("created_by", "assigned_to")):
        self._meta = FakeMeta(fields)


class RecordingQuerySet:
    """Records what was called on it, so the decision can be read back."""

    def __init__(self):
        self.calls = []

    def none(self):
        self.calls.append("none")
        return self

    def filter(self, *args, **kwargs):
        self.calls.append("filter")
        self.condition = args[0] if args else kwargs
        return self

    def distinct(self):
        self.calls.append("distinct")
        return self


class RoleScope(TestCase):
    """`scope_rules` -- which rows a role may see, over bcore's own two fields."""

    ADMIN, OFFICE, ENGINEER = "Admin", "Office", "Site Engineer"
    RULES = {ADMIN: "all", OFFICE: "created", ENGINEER: "assigned"}

    @classmethod
    def setUpTestData(cls):
        groups = {name: Group.objects.create(name=name)
                  for name in (cls.ADMIN, cls.OFFICE, cls.ENGINEER)}
        cls.root = User.objects.create_superuser("root", password="x")
        cls.boss = User.objects.create_user("boss")
        cls.boss.groups.add(groups[cls.ADMIN])
        cls.clerk = User.objects.create_user("clerk")
        cls.clerk.groups.add(groups[cls.OFFICE])
        cls.engineer = User.objects.create_user("engineer")
        cls.engineer.groups.add(groups[cls.ENGINEER])
        cls.both = User.objects.create_user("both")
        cls.both.groups.add(groups[cls.OFFICE], groups[cls.ENGINEER])
        cls.outsider = User.objects.create_user("outsider")

    def screen(self, rules=None, fields=("created_by", "assigned_to"), user=None):
        view = type("IndentList", (BloxRoleScope,), {
            "scope_rules": self.RULES if rules is None else rules,
            "model": FakeModel(fields),
        })()
        view.request = SimpleNamespace(user=user)
        return view

    # -- which rules apply --------------------------------------------------

    def test_no_rules_declared_scopes_nothing(self):
        """So every screen that does not use this behaves exactly as before."""
        self.assertEqual(self.screen(rules={}).matched_rules(self.clerk), SCOPE_ALL)

    def test_a_superuser_sees_everything(self):
        self.assertEqual(self.screen().matched_rules(self.root), SCOPE_ALL)

    def test_a_role_mapped_to_all_sees_everything(self):
        self.assertEqual(self.screen().matched_rules(self.boss), SCOPE_ALL)

    def test_office_sees_what_it_created(self):
        self.assertEqual(self.screen().matched_rules(self.clerk), {"created"})

    def test_an_engineer_sees_what_they_are_assigned(self):
        self.assertEqual(self.screen().matched_rules(self.engineer), {"assigned"})

    def test_two_roles_union_rather_than_first_winning(self):
        """A second group must never take away rows the first one granted."""
        self.assertEqual(
            self.screen().matched_rules(self.both), {"created", "assigned"}
        )

    def test_a_user_in_no_listed_role_gets_nothing(self):
        """Fail closed: reading an unlisted role as everything would make
        adding a group to a user a silent grant of the whole table."""
        self.assertEqual(self.screen().matched_rules(self.outsider), set())

    def test_anonymous_gets_nothing(self):
        self.assertEqual(self.screen().matched_rules(AnonymousUser()), set())

    # -- the condition it builds -------------------------------------------

    def test_created_filters_on_created_by(self):
        condition = self.screen().scope_condition(self.clerk, {"created"})
        self.assertEqual(condition, Q(created_by=self.clerk))

    def test_both_rules_are_or_ed(self):
        condition = self.screen().scope_condition(self.both, {"created", "assigned"})
        self.assertEqual(
            condition, Q(assigned_to=self.both) | Q(created_by=self.both)
        )

    # -- the two ways a declaration can be wrong ---------------------------

    def test_an_unknown_rule_names_the_valid_ones(self):
        screen = self.screen(rules={self.OFFICE: "creatd"})
        with self.assertRaises(ImproperlyConfigured) as caught:
            screen.scope_condition(self.clerk, {"creatd"})
        self.assertIn("all, assigned, created", str(caught.exception))

    def test_a_model_missing_the_field_names_the_base_to_inherit(self):
        """Django would say "Cannot resolve keyword 'created_by'", which says
        what broke but not what to do about it."""
        screen = self.screen(fields=())
        with self.assertRaises(ImproperlyConfigured) as caught:
            screen.scope_condition(self.clerk, {"created"})
        message = str(caught.exception)
        self.assertIn("BloxCreated", message)
        self.assertIn("Indent", message)

    # -- what it does to the queryset --------------------------------------

    def test_everything_leaves_the_queryset_untouched(self):
        screen = self.screen(user=self.boss)
        qs = RecordingQuerySet()
        self.assertIs(screen.apply_role_scope(qs), qs)
        self.assertEqual(qs.calls, [])

    def test_no_matching_role_empties_it(self):
        screen = self.screen(user=self.outsider)
        qs = RecordingQuerySet()
        screen.apply_role_scope(qs)
        self.assertEqual(qs.calls, ["none"])

    def test_created_only_needs_no_distinct(self):
        """created_by is a plain FK -- one row per match, nothing to collapse."""
        screen = self.screen(user=self.clerk)
        qs = RecordingQuerySet()
        screen.apply_role_scope(qs)
        self.assertEqual(qs.calls, ["filter"])

    def test_assigned_forces_distinct(self):
        """assigned_to is a to-many: OR-ed with created_by it left-joins, so a
        row the user created with three assignees comes back three times."""
        screen = self.screen(user=self.both)
        qs = RecordingQuerySet()
        screen.apply_role_scope(qs)
        self.assertEqual(qs.calls, ["filter", "distinct"])


class EveryScreenKindIsRoleScoped(TestCase):
    """The mixin has to be in all five MROs, or one kind of screen leaks.

    The list is only what gets drawn; detail, edit and delete fetch by pk
    through their own get_queryset, so a rule applied on the list alone leaves
    a guessed pk opening a record the list correctly hid.
    """

    def test_all_five_screen_kinds_carry_it(self):
        for view_class in (
            BloxListView, BloxDetailView, BloxCreateView,
            BloxUpdateView, BloxDeleteView,
        ):
            with self.subTest(view_class.__name__):
                self.assertIn(BloxRoleScope, view_class.__mro__)

    def test_it_runs_before_the_generic_view(self):
        """Listed after it, its get_queryset never runs and nothing says so."""
        for view_class in (BloxListView, BloxDetailView, BloxDeleteView):
            with self.subTest(view_class.__name__):
                mro = view_class.__mro__
                self.assertLess(mro.index(BloxRoleScope), mro.index(View))


#: Uploads go here, not into the project's MEDIA_ROOT. File storage is not
#: rolled back with the test database, so without this every run leaves files
#: in media/ and the directory grows for the life of the checkout.
BRAND_MEDIA = tempfile.mkdtemp(prefix="blox-test-media-")


@override_settings(MEDIA_ROOT=BRAND_MEDIA)
class BrandingIcons(TestCase):
    """The icon set generated from one upload.

    Every failure here is silent on the device: a home screen icon that is the
    wrong size is not offered for installation, and one with a transparent
    maskable variant is filled in black by the launcher. Neither reports
    anything, so the shapes are pinned here.
    """

    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(BRAND_MEDIA, ignore_errors=True)

    def square(self, size=600, colour=(30, 90, 230, 255)):
        from io import BytesIO

        from PIL import Image

        buffer = BytesIO()
        Image.new("RGBA", (size, size), colour).save(buffer, format="PNG")
        return SimpleUploadedFile("mark.png", buffer.getvalue(), "image/png")

    def opened(self, field):
        from PIL import Image

        field.open()
        return Image.open(field)

    def test_one_upload_makes_three_icons(self):
        theme = Theme.objects.create(name="t", app_icon=self.square())
        self.assertTrue(theme.icon_192)
        self.assertTrue(theme.icon_512)
        self.assertTrue(theme.icon_maskable)

    def test_the_sizes_are_what_a_browser_asks_for(self):
        theme = Theme.objects.create(name="t", app_icon=self.square())
        self.assertEqual(self.opened(theme.icon_192).size, (192, 192))
        self.assertEqual(self.opened(theme.icon_512).size, (512, 512))
        self.assertEqual(self.opened(theme.icon_maskable).size, (512, 512))

    def test_the_maskable_one_is_padded(self):
        """Full bleed gets its edges shaved off by Android's crop."""
        theme = Theme.objects.create(name="t", app_icon=self.square())
        image = self.opened(theme.icon_maskable).convert("RGBA")
        # The logo is one flat colour, so anything not that colour is padding.
        self.assertNotEqual(image.getpixel((4, 4)), (30, 90, 230, 255))
        self.assertEqual(image.getpixel((256, 256)), (30, 90, 230, 255))

    def test_the_maskable_one_is_opaque(self):
        """A transparent maskable icon is filled in black by most launchers."""
        theme = Theme.objects.create(name="t", app_icon=self.square())
        image = self.opened(theme.icon_maskable).convert("RGBA")
        self.assertEqual(image.getpixel((2, 2))[3], 255)

    def test_a_non_square_upload_is_not_stretched(self):
        from io import BytesIO

        from PIL import Image

        buffer = BytesIO()
        Image.new("RGBA", (600, 300), (30, 90, 230, 255)).save(buffer, format="PNG")
        theme = Theme.objects.create(
            name="t",
            app_icon=SimpleUploadedFile("wide.png", buffer.getvalue(), "image/png"),
        )
        image = self.opened(theme.icon_512).convert("RGBA")
        self.assertEqual(image.size, (512, 512))
        # Fitted, so the canvas above and below the logo stays transparent.
        self.assertEqual(image.getpixel((256, 4))[3], 0)

    def test_clearing_the_upload_clears_the_generated_set(self):
        theme = Theme.objects.create(name="t", app_icon=self.square())
        theme.app_icon = None
        theme.save()
        self.assertFalse(theme.icon_192)
        self.assertFalse(theme.icon_512)
        self.assertFalse(theme.icon_maskable)

    def test_editing_a_colour_does_not_rebuild_the_icons(self):
        """A rebuild renames the files, so every client re-downloads them."""
        theme = Theme.objects.create(name="t", app_icon=self.square())
        before = theme.icon_512.name

        theme = Theme.objects.get(pk=theme.pk)
        theme.light_accent = "#123456"
        theme.save()

        self.assertEqual(theme.icon_512.name, before)

    def test_a_theme_with_no_upload_generates_nothing(self):
        theme = Theme.objects.create(name="plain")
        self.assertFalse(theme.icon_192)
        self.assertFalse(theme.logo)


class BrandingInTheTopBar(TestCase):
    """What the chrome shows, and what it falls back to."""

    def test_the_name_falls_back_to_the_setting_not_to_blox(self):
        """A customer's top bar carrying the framework's name is the bug."""
        with self.settings(BLOX_APP_NAME="Acme"):
            self.assertEqual(context.app_name(), "Acme")

    def test_the_default_is_blox_when_the_setting_is_absent(self):
        """A project that never sets it still gets a top bar with words in it."""
        saved = getattr(settings, "BLOX_APP_NAME", None)
        if saved is not None:
            delattr(settings, "BLOX_APP_NAME")
        try:
            self.assertEqual(context.app_name(), "Blox")
        finally:
            if saved is not None:
                settings.BLOX_APP_NAME = saved


class LookupHookSignature(TestCase):
    """A BloxLookup hook must be a classmethod. Two guards, one rule.

    `def get_queryset(self)` is the signature every other Blox view uses, and
    written here it raises TypeError on every call to the endpoint -- which the
    widget can only report by staying the plain <select> it was upgrading.
    """

    def test_instance_signature_is_refused_at_definition(self):
        with self.assertRaises(ImproperlyConfigured) as caught:
            class Bad(BloxLookup):
                def get_queryset(self, term=None, user=None):
                    return None

        self.assertIn("must be a @classmethod", str(caught.exception))
        self.assertIn("get_queryset", str(caught.exception))

    def test_every_hook_is_covered(self):
        for name in BloxLookup.HOOKS:
            with self.subTest(hook=name):
                with self.assertRaises(ImproperlyConfigured):
                    type("Bad", (BloxLookup,), {name: lambda self, *a: None})

    def test_a_classmethod_is_accepted(self):
        class Good(BloxLookup):
            @classmethod
            def get_label(cls, obj):
                return "x"

        self.assertEqual(Good.get_label(None), "x")

    def test_inheriting_the_base_hooks_is_not_an_override(self):
        """Only what the subclass itself wrote is judged."""
        class Plain(BloxLookup):
            label_field = "name"

        with mock.patch.object(checks, "referenced_lookups", lambda: [Plain]):
            self.assertEqual(checks.check_lookup_hooks(None), [])

    def test_e002_catches_a_hook_assigned_after_the_class_exists(self):
        """__init_subclass__ has already run by then, so the check is the guard."""
        class Late(BloxLookup):
            label_field = "name"

        Late.get_label = lambda self, obj: str(obj)

        with mock.patch.object(checks, "referenced_lookups", lambda: [Late]):
            issues = checks.check_lookup_hooks(None)

        self.assertEqual([i.id for i in issues], ["blox.E002"])
        self.assertIn("get_label is not a classmethod", issues[0].msg)


class OrderBuckets(TestCase):
    """Ordering by a rule: the Case/When bcore builds from a declaration."""

    def test_values_become_one_q_each_in_order(self):
        self.assertEqual(
            buckets_from_values({"status": ["requested", "approved"]}),
            [Q(status="requested"), Q(status="approved")],
        )

    def test_no_buckets_is_no_annotation(self):
        """So a screen that declares none is not ordered on a constant."""
        self.assertIsNone(bucket_case([]))
        self.assertIsNone(bucket_case(None))

    def test_unmatched_rows_sort_after_every_named_bucket(self):
        """Not NULL, which sorts first on one database and last on another."""
        case = bucket_case([Q(a=1), Q(a=2)])
        self.assertEqual(case.default.value, 2)
        self.assertEqual([w.result.value for w in case.cases], [0, 1])


class PrefillFromUrl(TestCase):
    """`prefill_fields` reads the path as well as the query string.

    A value in the path was invisible before, so a nested route could prefill
    nothing and query strings were the only URL shape a create screen could be
    linked from -- which quietly decided the URL design with nothing saying so.
    """

    def screen(self, path="/x/", **kwargs):
        class Screen(BloxCreateView):
            prefill_fields = ["project", "raised_by"]

            def get_form_fields(self):
                return ["project", "raised_by", "number"]

        view = Screen()
        view.request = RequestFactory().get(path)
        view.kwargs = kwargs
        view.object = None
        return view

    def test_a_path_value_prefills(self):
        """/projects/25/indents/new/ -- the shape that filled nothing before."""
        self.assertEqual(self.screen(project=25).get_initial()["project"], 25)

    def test_a_query_value_still_prefills(self):
        view = self.screen("/x/?project=25")
        self.assertEqual(view.get_initial()["project"], "25")

    def test_the_query_string_wins_a_clash(self):
        """The path says where you are; the query string is what was asked for."""
        view = self.screen("/x/?project=99", project=25)
        self.assertEqual(view.get_initial()["project"], "99")

    def test_the_allowlist_governs_the_path_too(self):
        """Or any route segment could set any field sharing its name."""
        view = self.screen(number="IN-1", project=25)
        initial = view.get_initial()
        self.assertNotIn("number", initial)
        self.assertEqual(initial["project"], 25)

    def test_pk_is_not_prefillable(self):
        """Every edit route carries one, and it is not a form field."""
        self.assertEqual(self.screen(pk=7).get_initial(), {})

    def test_no_prefill_fields_reads_neither_source(self):
        view = self.screen("/x/?project=99", project=25)
        view.prefill_fields = ()
        self.assertEqual(view.get_initial(), {})


class ThemeSwitch(TestCase):
    """The light/dark control in the top bar.

    The cookie is read server-side into <html data-theme=...>, so a wrong
    value here is an attribute on a user-supplied string -- and a theme that
    only applies after a script runs is a white flash on every navigation.
    """

    def setUp(self):
        User = get_user_model()
        # Superuser so the root screen renders rather than refusing: this is
        # about the chrome every page wears, not about who may see the page.
        self.user = User.objects.create_superuser("ravi", password="x")
        self.client.force_login(self.user)

    def html(self, **cookies):
        self.client.cookies.clear()
        self.client.force_login(self.user)
        for name, value in cookies.items():
            self.client.cookies[name] = value
        response = self.client.get("/")
        self.assertEqual(response.status_code, 200, response.get("Location", ""))
        return response.content.decode()

    def test_no_cookie_follows_the_operating_system(self):
        """An untouched install must not be pinned to either theme.

        On the tag itself, not anywhere: the stylesheet names data-theme in
        its selectors either way, which is what the attribute switches on.
        """
        self.assertIn('<html lang="en">', self.html())

    def test_a_choice_is_rendered_into_the_html_tag(self):
        self.assertIn('data-theme="dark"', self.html(blox_theme="dark"))
        self.assertIn('data-theme="light"', self.html(blox_theme="light"))

    def test_a_junk_cookie_is_ignored(self):
        """It lands in an attribute, and a cookie is user-supplied."""
        page = self.html(blox_theme='" onload="alert(1)')
        self.assertNotIn("onload", page)
        self.assertIn('<html lang="en">', page)

    def test_the_dark_palette_applies_both_ways(self):
        """The media query alone cannot express 'dark on a light machine'."""
        page = self.html()
        self.assertIn(':root:not([data-theme="light"])', page)
        self.assertIn(':root[data-theme="dark"]', page)

    def test_dark_mode_leaves_cancel_readable(self):
        """The dark label colour is for a filled button, and Cancel has no fill."""
        rules = re.findall(r"data-theme[^{}]*\.btn[^{}]*{color:var\(--bg\)}", self.html())
        self.assertEqual(len(rules), 2)
        for rule in rules:
            self.assertIn(".btn:not(.btn-ghost)", rule)

    def test_a_list_does_not_open_on_a_box_already_left(self):
        opener = self.html().split("window.blox.dropdown = ")[1].split("function open() {")[1]
        self.assertLess(opener.index("document.activeElement !== input"),
                        opener.index("list.hidden = false"))

    def test_a_locked_field_locks_the_box_people_type_in(self):
        """The select was disabled but the search box in front of it was not."""
        page = self.html()
        for widget in ('upgrader("select[data-lookup-url]"', 'upgrader("select[data-blox-multi]"'):
            self.assertIn("input.disabled = select.disabled;", page.split(widget)[1].split("</script>")[0])

    def test_a_locked_field_has_no_plus(self):
        from bcore.widgets import BloxSuggestWidget

        class Lookup:
            url_name, min_term_length, debounce_ms, placeholder = "login", 2, 300, ""

        widget = BloxSuggestWidget(Lookup, create_url="/new/")
        self.assertIn("data-blox-create", widget.render("name", "", {}))
        self.assertNotIn("data-blox-create", widget.render("name", "", {"disabled": True}))

    def test_the_toggle_is_on_the_page(self):
        self.assertIn('id="themetoggle"', self.html())


class DeleteCancel(TestCase):
    """Where Cancel goes on the delete confirmation.

    It used to be the Referer header, which is missing whenever the browser
    declines to send one and is *this page* after a reload or after the
    ProtectedError re-render -- so Cancel reloaded the confirmation and read
    as a dead button.

    Tested on the method rather than through a screen: bcore may not import a
    domain app, and there is no model here to delete.
    """

    def view(self, referer=None, name="login", path="/things/3/delete/",
             success_url=None):
        request = RequestFactory().get(path)
        if referer:
            request.META["HTTP_REFERER"] = referer
        view = views.BloxDeleteView()
        view.request = request
        view.success_url_name = name
        if success_url is not None:
            # What a nested screen does: override the method, because the
            # route it wants takes the parent's pk.
            view.get_success_url = lambda: success_url
        return view

    def test_it_goes_where_the_screen_says(self):
        self.assertEqual(self.view().get_cancel_url(), "/login/")

    def test_the_screen_beats_the_referer(self):
        """The list is the same answer every time; the header is not."""
        view = self.view(referer="http://testserver/somewhere/")
        self.assertEqual(view.get_cancel_url(), "/login/")

    def test_without_a_route_it_falls_back_to_the_referer(self):
        view = self.view(referer="http://testserver/things/", name=None)
        self.assertEqual(view.get_cancel_url(), "http://testserver/things/")

    def test_it_never_points_back_at_this_page(self):
        """Arriving by reload, or the blocked re-render, puts this URL there."""
        view = self.view(referer="http://testserver/things/3/delete/", name=None)
        self.assertEqual(view.get_cancel_url(), "..")

    def test_no_referer_and_no_route_is_still_something(self):
        self.assertEqual(self.view(name=None).get_cancel_url(), "..")

    def test_an_overridden_success_url_is_followed(self):
        """Nested screens override the method, not the attribute, to keep
        their parent in the URL -- reading success_url_name would send Cancel
        to the wrong list or to nothing."""
        view = self.view(name=None, success_url="/projects/7/indents/")
        self.assertEqual(view.get_cancel_url(), "/projects/7/indents/")


class FormSections(TestCase):
    """form_sections groups fields under headings without losing any."""

    def form(self):
        from django import forms

        class F(forms.Form):
            name = forms.CharField()
            price = forms.DecimalField()
            notes = forms.CharField(widget=forms.Textarea, required=False)
            meta_title = forms.CharField(required=False)
            meta_description = forms.CharField(required=False)
        return F

    def view(self, sections):
        return type("V", (views.BloxFormMixin,), {"form_sections": sections})()

    def test_none_declared_draws_the_plain_grid(self):
        self.assertIsNone(self.view(()).get_form_sections(self.form()()))

    def test_unnamed_fields_come_first_with_no_heading(self):
        out = self.view([{"label": "SEO", "fields": ["meta_title", "meta_description"],
                          "collapsed": True}]).get_form_sections(self.form()())
        self.assertEqual([s["label"] for s in out], ["", "SEO"])
        self.assertEqual([r["field"].name for r in out[0]["rows"]], ["name", "price", "notes"])
        self.assertEqual([r["field"].name for r in out[1]["rows"]], ["meta_title", "meta_description"])
        self.assertTrue(out[1]["collapsed"])
        # The textarea is still full width inside its section.
        self.assertTrue(out[0]["rows"][2]["wide"])

    def test_a_field_the_form_lacks_is_skipped_and_an_empty_section_dropped(self):
        out = self.view([{"label": "Gone", "fields": ["nope"]},
                         {"label": "SEO", "fields": ["meta_title", "nope"]}]).get_form_sections(self.form()())
        self.assertEqual([s["label"] for s in out], ["", "SEO"])
        self.assertEqual([r["field"].name for r in out[1]["rows"]], ["meta_title"])

    def test_a_collapsed_section_with_an_error_opens(self):
        form = self.form()(data={"name": "x", "price": "1", "meta_title": "a"})
        form.is_valid()
        form.add_error("meta_title", "Too short")
        out = self.view([{"label": "SEO", "fields": ["meta_title"], "collapsed": True}]).get_form_sections(form)
        self.assertFalse(out[1]["collapsed"])


class MultiSelect(TestCase):
    """Many-to-many fields get the chips widget; a chosen widget is kept."""

    def test_plain_select_multiple_becomes_the_chips_widget(self):
        from django import forms
        from bcore.widgets import BloxMultiSelectWidget

        field = forms.MultipleChoiceField(choices=[("a", "A"), ("b", "B")])
        views.BloxFieldTuning().tune_fields({"tags": field})
        self.assertIs(type(field.widget), BloxMultiSelectWidget)
        # Options travel with it, or the select renders empty and an edit
        # page silently drops what was chosen.
        self.assertEqual(list(field.widget.choices), [("a", "A"), ("b", "B")])
        html = field.widget.render("tags", ["b"])
        self.assertIn('data-blox-multi="1"', html)
        self.assertIn('value="b" selected', html)

    def test_a_widget_the_screen_chose_is_left_alone(self):
        from django import forms

        field = forms.MultipleChoiceField(choices=[("a", "A")], widget=forms.CheckboxSelectMultiple)
        views.BloxFieldTuning().tune_fields({"tags": field})
        self.assertIs(type(field.widget), forms.CheckboxSelectMultiple)


class CalendarLayout(TestCase):
    """Where records land on the calendar. Pure date maths, no model."""

    from bcore import calendar as cal

    def e(self, first, last=None):
        import datetime
        d = lambda n: datetime.date(2026, 11, n)
        return self.cal.entry(object(), d(first), d(last) if last else None)

    def test_month_is_whole_weeks_around_the_month(self):
        import datetime
        span = self.cal.period("month", datetime.date(2026, 11, 16))
        self.assertEqual(span["first"], datetime.date(2026, 10, 26))   # a Monday
        self.assertEqual(span["last"], datetime.date(2026, 12, 6))     # a Sunday
        self.assertEqual(span["next"], datetime.date(2026, 12, 1))

    def test_sunday_week(self):
        import datetime
        span = self.cal.period("week", datetime.date(2026, 11, 18), week_starts_on=6)
        self.assertEqual(span["first"], datetime.date(2026, 11, 15))

    def test_overlapping_bars_take_separate_lanes_and_the_rest_reuse_them(self):
        import datetime
        a, b, c = self.e(16, 18), self.e(17), self.e(19)
        bars, hidden, used = self.cal.lay_bars(
            [a, b, c], datetime.date(2026, 11, 16), datetime.date(2026, 11, 22))
        lanes = {id(x["entry"]): x["lane"] for x in bars}
        self.assertEqual(lanes[id(a)], 0)
        self.assertEqual(lanes[id(b)], 1)
        self.assertEqual(lanes[id(c)], 0)
        self.assertEqual(used, 2)

    def test_a_bar_is_cut_at_the_week_edge(self):
        import datetime
        bars, _, _ = self.cal.lay_bars(
            [self.e(14, 18)], datetime.date(2026, 11, 16), datetime.date(2026, 11, 22))
        self.assertEqual((bars[0]["col"], bars[0]["span"]), (1, 3))
        self.assertTrue(bars[0]["cut_start"])
        self.assertFalse(bars[0]["cut_end"])

    def test_bars_past_the_lane_limit_are_counted_as_more(self):
        import datetime
        entries = [self.e(16) for _ in range(5)]
        bars, hidden, used = self.cal.lay_bars(
            entries, datetime.date(2026, 11, 16), datetime.date(2026, 11, 22), lanes=3)
        self.assertEqual(len(bars), 3)
        self.assertEqual(hidden[0], 2)
        self.assertEqual(used, 3)

    def test_overlapping_times_split_the_width(self):
        import datetime
        tz = datetime.timezone.utc
        t = lambda h, m=0: datetime.datetime(2026, 11, 16, h, m, tzinfo=tz)
        with self.settings(TIME_ZONE="UTC"):
            a = self.cal.entry(object(), t(9, 30), t(11))
            b = self.cal.entry(object(), t(10), t(10, 45))
            c = self.cal.entry(object(), t(14), None)
            blocks = self.cal.lay_timed([a, b, c], datetime.date(2026, 11, 16))
        by = {id(x["entry"]): x for x in blocks}
        self.assertEqual(by[id(a)]["width"], "50.0000")
        self.assertEqual(by[id(b)]["left"], "50.0000")
        # Overlaps nothing, so full width; no end, so the minimum height.
        self.assertEqual(by[id(c)]["width"], "100.0000")
        self.assertEqual(by[id(c)]["height"], self.cal.pct(30 / 1440 * 100))

    def test_ending_at_midnight_stays_on_its_day(self):
        import datetime
        tz = datetime.timezone.utc
        with self.settings(TIME_ZONE="UTC"):
            e = self.cal.entry(object(), datetime.datetime(2026, 11, 20, 18, tzinfo=tz),
                               datetime.datetime(2026, 11, 21, 0, tzinfo=tz))
        self.assertEqual(e["last"], e["first"])
        self.assertTrue(e["timed"])

    def test_a_datetime_across_days_is_a_bar_not_a_block(self):
        import datetime
        tz = datetime.timezone.utc
        with self.settings(TIME_ZONE="UTC"):
            e = self.cal.entry(object(), datetime.datetime(2026, 11, 18, 7, tzinfo=tz),
                               datetime.datetime(2026, 11, 20, 18, tzinfo=tz))
        self.assertFalse(e["timed"])

    def test_end_before_start_draws_the_start(self):
        e = self.e(18, 16)
        self.assertEqual(e["first"], e["last"])


class CalendarTab(TestCase):
    """The calendar on a real list, over auth's User so bcore needs no model."""

    @classmethod
    def setUpTestData(cls):
        import datetime
        tz = datetime.timezone.utc
        cls.admin = User.objects.create_superuser("cal-admin", "a@x.io", "pw")
        cls.admin.date_joined = datetime.datetime(2020, 1, 1, tzinfo=tz)
        cls.admin.save()
        for i, day in enumerate((3, 16, 16, 30)):
            u = User.objects.create_user(f"cal-{i}", password="pw")
            u.date_joined = datetime.datetime(2026, 11, day, 9 + i, tzinfo=tz)
            u.save()
        u = User.objects.create_user("cal-dec", password="pw")
        u.date_joined = datetime.datetime(2026, 12, 20, 9, tzinfo=tz)
        u.save()

    def view(self, **attrs):
        return type("UserCal", (BloxListView,), {
            "model": User, "columns": ["username"], "paginate_by": 2, **attrs})

    def get(self, query, **attrs):
        request = RequestFactory().get("/users/" + query)
        request.user = self.admin
        response = self.view(**attrs).as_view()(request)
        response.render()
        return response

    def test_no_calendar_start_means_no_tab(self):
        response = self.get("?view=calendar")
        self.assertNotIn("calendar", response.context_data)
        self.assertNotIn("calendar_tabs", response.context_data)

    def test_month_shows_only_the_period_and_is_not_paged(self):
        with self.settings(TIME_ZONE="UTC"):
            response = self.get("?view=calendar&cal_at=2026-11-10",
                                calendar_start="date_joined")
        names = {o.username for o in response.context_data["object_list"]}
        # The grid runs 26 Oct to 6 Dec: November's four, not December's.
        self.assertEqual(names, {"cal-0", "cal-1", "cal-2", "cal-3"})
        self.assertFalse(response.context_data["is_paginated"])
        self.assertEqual(response.context_data["rows"], [])

    def test_picking_a_day_narrows_the_panel(self):
        with self.settings(TIME_ZONE="UTC"):
            response = self.get("?view=calendar&cal_at=2026-11-10&cal_day=2026-11-16",
                                calendar_start="date_joined")
        panel = response.context_data["calendar"]["panel"]
        self.assertEqual([i["entry"]["label"] for i in panel["items"]], ["cal-1", "cal-2"])

    def test_week_with_times_has_the_hour_grid(self):
        with self.settings(TIME_ZONE="UTC"):
            response = self.get("?view=calendar&cal=week&cal_at=2026-11-16",
                                calendar_start="date_joined")
        grid = response.context_data["calendar"]["grid"]
        self.assertTrue(grid["has_time"])
        self.assertEqual(sum(len(c["blocks"]) for c in grid["cols"]), 2)
        self.assertIn('class="tg-body"', response.content.decode())

    def test_a_running_record_is_in_every_period_it_covers(self):
        import datetime
        tz = datetime.timezone.utc
        with self.settings(TIME_ZONE="UTC"):
            response = self.get("?view=calendar&cal_at=2026-11-10",
                                calendar_start="date_joined", calendar_end="last_login")
        # last_login is empty for all of them: a record with no end is on its
        # start day, so the same four.
        self.assertEqual(len(response.context_data["object_list"]), 4)
        User.objects.filter(username="cal-admin").update(
            last_login=datetime.datetime(2027, 1, 1, tzinfo=tz))
        with self.settings(TIME_ZONE="UTC"):
            response = self.get("?view=calendar&cal_at=2026-11-10",
                                calendar_start="date_joined", calendar_end="last_login")
        self.assertIn("cal-admin",
                      {o.username for o in response.context_data["object_list"]})

    def test_a_bad_url_falls_back_rather_than_raising(self):
        response = self.get("?view=calendar&cal=year&cal_at=nope&cal_day=99",
                            calendar_start="date_joined")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context_data["calendar"]["mode"], "month")

    def test_the_table_tab_drops_the_calendar_keys(self):
        response = self.get("?view=calendar&cal=week&q=x", calendar_start="date_joined")
        table = response.context_data["calendar_tabs"][0]["href"]
        self.assertNotIn("cal", table)
        self.assertIn("q=x", table)
        self.assertIn(("view", "calendar"), response.context_data["calendar_keep"])

    def test_check_flags_a_field_that_is_not_a_date(self):
        bad = self.view(calendar_start="username")
        with mock.patch.object(checks, "screen_classes", return_value=[bad]):
            ids = [i.id for i in checks.check_calendar_fields(None)]
        self.assertEqual(ids, ["blox.E003"])


class FieldAccess(TestCase):
    """Protected fields: view / change / deny permissions, deny wins.

    A hidden field has to be gone from every path, not just the table --
    left on the form it can be posted to, left in search it can be guessed.
    """

    def setUp(self):
        from django.apps import apps
        from bcore import access

        self.access = access
        self.addCleanup(access.PROTECTED.pop, User, None)
        access.protect(User, ["email", "first_name"])
        access.create_field_permissions(apps.get_app_config(User._meta.app_label))
        self.engineers = Group.objects.create(name="Engineers")
        self.engineers.permissions.add(self.p("email", "view"), self.p("first_name", "change"))

    def p(self, field, action):
        from django.contrib.auth.models import Permission

        return Permission.objects.get(codename=self.access.codename(User, field, action))

    def user(self, *perms, groups=(), **extra):
        u = User.objects.create(username=f"u{User.objects.count()}", email="a@b.c", **extra)
        u.groups.set(groups)
        u.user_permissions.set(perms)
        return User.objects.get(pk=u.pk)   # fresh, so no permission cache

    def view(self, base, user, method="get", data=None, **attrs):
        attrs.setdefault("model", User)
        bases = base if isinstance(base, tuple) else (base,)
        v = type("Screen", bases, attrs)()
        request = getattr(RequestFactory(), method)("/x/", data or {})
        request.user = user
        v.setup(request)
        return v

    def columns(self, user):
        return self.view(BloxListView, user,
                         columns=["username", "email", "first_name"]).visible_columns()

    def test_three_rows_per_field_and_migrate_twice_changes_nothing(self):
        from django.apps import apps
        from django.contrib.auth.models import Permission

        before = Permission.objects.count()
        self.access.create_field_permissions(apps.get_app_config(User._meta.app_label))
        self.assertEqual(Permission.objects.count(), before)
        self.assertEqual(Permission.objects.filter(codename__endswith="_email").count(), 3)

    def test_no_permission_hides_the_field(self):
        self.assertEqual(self.columns(self.user()), ["username"])

    def test_view_locks_and_change_edits(self):
        v = self.view(BloxListView, self.user(groups=[self.engineers]))
        self.assertEqual(v.field_levels(), {"email": self.access.READONLY})

    def test_a_deny_on_the_user_beats_the_group(self):
        """Group gives email and first_name; one person loses email only."""
        ravi = self.user(self.p("email", "deny"), groups=[self.engineers])
        self.assertEqual(self.columns(ravi), ["username", "first_name"])

    def test_a_deny_on_any_group_wins_too(self):
        blocked = Group.objects.create(name="Blocked")
        blocked.permissions.add(self.p("email", "deny"))
        u = self.user(self.p("email", "change"), groups=[self.engineers, blocked])
        self.assertNotIn("email", self.columns(u))

    def test_superuser_sees_everything(self):
        self.assertEqual(self.columns(self.user(is_superuser=True)),
                         ["username", "email", "first_name"])

    def test_a_card_slot_on_a_hidden_column_falls_back(self):
        v = self.view(BloxListView, self.user(), columns=["username", "email"],
                      card_title="email")
        self.assertEqual(v.get_card_layout()["title"], "username")

    def test_search_and_filters_drop_the_hidden_field(self):
        v = self.view((views.BloxSearch, BloxListView), self.user(),
                      search_fields=["username", "email"])
        self.assertEqual(v.get_search_fields(), ["username"])
        self.assertTrue(v.is_hidden_path("email"))
        self.assertFalse(v.is_hidden_path("username"))

    def test_a_hidden_field_cannot_be_posted_and_a_locked_one_keeps_its_value(self):
        target = self.user(first_name="Kept")
        editor = self.user(self.p("first_name", "view"))
        v = self.view(BloxUpdateView, editor, method="post",
                      data={"username": target.username, "email": "new@x.y",
                            "first_name": "Changed"},
                      form_fields=["username", "email", "first_name"])
        v.kwargs = {"pk": target.pk}
        v.object = v.get_object()
        form = v.get_form()
        self.assertNotIn("email", form.fields)
        self.assertTrue(form.fields["first_name"].disabled)
        self.assertTrue(form.is_valid(), form.errors)
        form.save()
        target.refresh_from_db()
        self.assertEqual((target.email, target.first_name), ("a@b.c", "Kept"))

    def test_a_create_form_that_could_never_save_is_refused(self):
        """`username` is NOT NULL with no default: hidden, the save would crash."""
        from django.core.exceptions import PermissionDenied

        self.access.protect(User, ["username"])
        v = self.view(BloxCreateView, self.user(), form_fields=["username", "email"])
        v.object = None
        with self.assertRaises(PermissionDenied):
            v.get_form()

    def test_a_hidden_field_with_a_default_is_fine_on_create(self):
        self.access.protect(User, ["is_staff"])
        v = self.view(BloxCreateView, self.user(), form_fields=["username", "is_staff"])
        v.object = None
        self.assertNotIn("is_staff", v.get_form().fields)

    def test_bad_declarations_raise_at_startup(self):
        with self.assertRaises(ImproperlyConfigured):
            self.access.protect(User, "email")
        with self.assertRaises(ImproperlyConfigured):
            self.access.protect(User, ["emial"])
        with self.assertRaises(ImproperlyConfigured):
            self.access.protect(User, ["id"])


class FieldAccessLeaks(TestCase):
    """The places outside the screen's own columns that read fields directly.

    Each test protects a field the user has no permission for, then checks one
    path that used to print it anyway.
    """

    def setUp(self):
        from bcore import access

        self.access = access
        self.addCleanup(access.PROTECTED.pop, User, None)
        access.protect(User, ["email", "last_login"])
        self.viewer = User.objects.create(username="viewer", email="v@x.y")
        User.objects.create(username="other", email="secret@x.y")

    def request(self, path="/x/", **params):
        r = RequestFactory().get(path, params)
        r.user = User.objects.get(pk=self.viewer.pk)
        return r

    def lookup(self, **attrs):
        attrs.setdefault("model", User)
        attrs.setdefault("url_name", "x")
        return type("L", (BloxLookup,), attrs)

    def test_a_lookup_does_not_search_label_or_send_a_hidden_field(self):
        L = self.lookup(search_fields=["username", "email"], label_fields=["username", "email"],
                        extra_fields={"mail": "email", "name": "username"})
        rows = json.loads(L.as_view()(self.request(q="secret")).content)["results"]
        self.assertEqual(rows, [], "searched the hidden email")
        rows = json.loads(L.as_view()(self.request(q="other")).content)["results"]
        self.assertEqual(rows, [{"id": rows[0]["id"], "text": "other", "name": "other"}])

    def test_a_lookup_whose_whole_label_is_hidden_shows_the_pk(self):
        L = self.lookup(search_fields=["username"], label_field="email")
        rows = json.loads(L.as_view()(self.request(q="other")).content)["results"]
        self.assertEqual(rows[0]["text"], str(rows[0]["id"]))

    def test_a_lookup_with_nothing_hidden_is_itself(self):
        L = self.lookup(search_fields=["username"])
        self.assertIs(L.for_user(User(is_superuser=True)), L)

    def test_no_plus_when_the_user_cannot_set_every_create_field(self):
        L = self.lookup(search_fields=["username"], create_fields=("username", "email"))
        self.assertEqual(L.for_user(self.viewer).create_fields, ())
        self.assertFalse(L.for_user(self.viewer).can_create(self.viewer))

    def test_sorting_by_a_hidden_field_is_dropped(self):
        v = type("S", (BloxListView,), {"model": User, "ordering": ["-email", "username"]})()
        v.setup(self.request())
        self.assertEqual(v.get_ordering_fields(), ["username"])
        self.assertEqual(list(v.get_queryset().query.order_by), ["username"])

    def test_no_calendar_on_a_hidden_date(self):
        v = type("S", (BloxListView,), {"model": User, "calendar_start": "last_login"})()
        v.setup(self.request())
        self.assertFalse(v.calendar_available())

    def test_can_see_for_screen_code(self):
        v = type("S", (BloxDetailView,), {"model": User})()
        v.setup(self.request())
        self.assertFalse(v.can_see("email"))
        self.assertTrue(v.can_see("username"))


class LookupAccess(TestCase):
    """Who may call a lookup endpoint. Before this it answered anyone who
    could reach the server, signed in or not."""

    def setUp(self):
        self.L = type("L", (BloxLookup,), {"model": User, "url_name": "x",
                                           "search_fields": ["username"],
                                           "allow_groups": ["Office"]})
        self.office = Group.objects.create(name="Office")

    def call(self, user):
        request = RequestFactory().get("/x/", {"q": "zz"})
        request.user = user
        return self.L.as_view()(request)

    def test_signed_out_gets_403_and_no_rows(self):
        response = self.call(AnonymousUser())
        self.assertEqual(response.status_code, 403)
        self.assertEqual(json.loads(response.content)["results"], [])

    def test_a_user_outside_allow_groups_gets_403(self):
        self.assertEqual(self.call(User.objects.create(username="zz1")).status_code, 403)

    def test_a_listed_group_and_a_superuser_get_rows(self):
        member = User.objects.create(username="zz2")
        member.groups.add(self.office)
        self.assertEqual(self.call(User.objects.get(pk=member.pk)).status_code, 200)
        boss = User.objects.create(username="zz3", is_superuser=True)
        self.assertEqual(self.call(boss).status_code, 200)

    def test_no_allow_groups_means_any_signed_in_user(self):
        self.L.allow_groups = ()
        self.assertEqual(self.call(User.objects.create(username="zz4")).status_code, 200)


class SilentDeclarationChecks(TestCase):
    """The startup checks for declarations that would otherwise do nothing.

    Each test builds a throwaway screen with one mistake and runs only the
    check for it, so a check that stops firing fails here by name.
    """

    def ids(self, check, *screens):
        with mock.patch.object(checks, "screen_classes", return_value=list(screens)):
            return [i.id for i in check(None)]

    def screen(self, *bases, **attrs):
        attrs.setdefault("model", User)
        return type("Screen", bases or (BloxListView,), attrs)

    def test_no_access_at_all_is_an_error(self):
        self.assertEqual(self.ids(checks.check_open_screens, self.screen()), ["blox.E004"])

    def test_open_to_every_signed_in_user_warns_unless_said(self):
        open_ = self.screen(views.BloxAccess, BloxListView)
        said = self.screen(views.BloxAccess, BloxListView, open_to_all=True)
        gated = self.screen(views.BloxAccess, BloxListView, allow_groups=["Office"])
        self.assertEqual(self.ids(checks.check_open_screens, open_), ["blox.W003"])
        self.assertEqual(self.ids(checks.check_open_screens, said, gated), [])

    def test_a_lookup_with_no_groups_warns(self):
        L = type("L", (BloxLookup,), {"model": User, "url_name": "x"})
        screen = self.screen(views.BloxAccess, BloxListView, allow_groups=["Office"],
                             lookups={"owner": L})
        self.assertEqual(self.ids(checks.check_open_screens, screen), ["blox.W003"])
        L.open_to_all = True
        self.assertEqual(self.ids(checks.check_open_screens, screen), [])

    def test_a_mixin_after_the_view_class_is_an_error(self):
        """Listed after, View.dispatch wins and access is never checked."""
        wrong = self.screen(BloxListView, views.BloxAccess)
        right = self.screen(views.BloxAccess, BloxListView)
        self.assertEqual(self.ids(checks.check_mixin_order, wrong), ["blox.E005"])
        self.assertEqual(self.ids(checks.check_mixin_order, right), [])

    def test_unknown_attributes_warn(self):
        for attrs in [{"serach_fields": ["x"]},        # near miss
                      {"search_fields": ["username"]},  # needs BloxSearch
                      {"list_filter": ["x"]}]:          # Django admin's name
            with self.subTest(attrs=attrs):
                self.assertEqual(self.ids(checks.check_unknown_attributes, self.screen(**attrs)),
                                 ["blox.W004"])
        fine = self.screen(views.BloxSearch, BloxListView, search_fields=["username"],
                           MY_CONSTANT=1, my_helper_list=[])
        self.assertEqual(self.ids(checks.check_unknown_attributes, fine), [])

    def test_a_link_to_a_missing_route_is_an_error(self):
        bad = self.screen(create_url_name="no_such_route",
                          links=[{"label": "X", "url_name": "also_missing"}])
        self.assertEqual(self.ids(checks.check_route_names, bad), ["blox.E006", "blox.E006"])
        self.assertEqual(self.ids(checks.check_route_names, self.screen(create_url_name="login")), [])

    def test_settings_that_do_nothing(self):
        screen = self.screen(views.BloxSearch, views.BloxFilters, BloxListView,
                             filters=["nope", "id", "username", "date_joined"],
                             search_fields=["username", "nope__name"])
        # "id" is a number, which has a control now: only "nope" warns.
        self.assertEqual(sorted(self.ids(checks.check_silent_settings, screen)),
                         ["blox.E007", "blox.W005"])


class FieldHistory(TestCase):
    """bcore.history: one row per tracked field that really changed."""

    def setUp(self):
        from bcore import history
        from bcore.models import BloxHistory

        self.history, self.rows = history, BloxHistory.objects
        history.track(User, ["email", "first_name"])
        self.addCleanup(history.untrack, User)
        self.u = User.objects.create(username="h1", email="a@x.y", first_name="Ann")

    def test_creating_records_nothing(self):
        self.assertEqual(self.rows.count(), 0)

    def test_a_change_is_recorded_with_old_and_new(self):
        u = User.objects.get(pk=self.u.pk)
        u.email = "b@x.y"
        u.last_name = "untracked"
        u.save()
        row = self.rows.get()
        self.assertEqual((row.field, row.old, row.new, row.actor), ("email", "a@x.y", "b@x.y", None))

    def test_a_save_that_changes_nothing_writes_nothing(self):
        User.objects.get(pk=self.u.pk).save()
        self.assertEqual(self.rows.count(), 0)

    def test_two_saves_compare_against_the_last_one(self):
        u = User.objects.get(pk=self.u.pk)
        u.email = "b@x.y"; u.save()
        u.email = "c@x.y"; u.save()
        self.assertEqual([(r.old, r.new) for r in self.rows.order_by("id")],
                         [("a@x.y", "b@x.y"), ("b@x.y", "c@x.y")])

    def test_update_fields_records_only_what_was_written(self):
        u = User.objects.get(pk=self.u.pk)
        u.email, u.first_name = "b@x.y", "Bea"
        u.save(update_fields=["first_name"])
        self.assertEqual(list(self.rows.values_list("field", flat=True)), ["first_name"])

    def test_the_signed_in_user_is_the_actor(self):
        editor = User.objects.create(username="editor")
        request = RequestFactory().get("/")
        request.user = editor

        def view(req):
            u = User.objects.get(pk=self.u.pk)
            u.email = "b@x.y"
            u.save()
            return None

        self.history.HistoryMiddleware(view)(request)
        self.assertEqual(self.rows.get().actor, editor)
        # And it is gone after the request.
        self.assertIsNone(self.history.current_actor())

    def test_queryset_update_is_not_recorded(self):
        """Documented: Django sends no signal for it."""
        User.objects.filter(pk=self.u.pk).update(email="z@x.y")
        self.assertEqual(self.rows.count(), 0)

    def test_the_detail_page_shows_it_and_hides_protected_fields(self):
        from bcore import access

        u = User.objects.get(pk=self.u.pk)
        u.email, u.first_name = "b@x.y", "Bea"
        u.save()
        viewer = User.objects.create(username="viewer")
        self.addCleanup(access.PROTECTED.pop, User, None)
        access.protect(User, ["email"])

        view = type("S", (BloxDetailView,), {"model": User})()
        request = RequestFactory().get("/")
        request.user = User.objects.get(pk=viewer.pk)
        view.setup(request, pk=self.u.pk)
        view.object = view.get_object()
        panel = view.get_history_panel(view.object)
        self.assertEqual([h.field for h in panel["rows"]], ["first_name"])
        self.assertEqual(panel["cells"](panel["rows"][0])[1:], ["System", "First name", "Ann", "Bea"])

    def test_prune_deletes_only_old_rows(self):
        import datetime
        from django.utils import timezone

        u = User.objects.get(pk=self.u.pk)
        u.email = "b@x.y"; u.save()
        u.email = "c@x.y"; u.save()
        old = self.rows.order_by("id").first()
        old.at = timezone.now() - datetime.timedelta(days=600)
        old.save()
        self.assertEqual(self.history.prune(18), 1)
        self.assertEqual(self.rows.count(), 1)

    def test_bad_declarations_raise(self):
        for fields in ["email", ["emial"], ["id"], ["groups"]]:
            with self.subTest(fields=fields), self.assertRaises(ImproperlyConfigured):
                self.history.track(User, fields)

    def test_missing_middleware_warns(self):
        with self.settings(MIDDLEWARE=[]):
            self.assertEqual([i.id for i in checks.check_history_middleware(None)], ["blox.W006"])
        self.assertEqual(checks.check_history_middleware(None), [])


class YesNoFilter(TestCase):
    """A BooleanField in `filters` is an Any / Yes / No select. Before, it was
    skipped in silence."""

    def test_filters_and_labels(self):
        User.objects.create(username="on1", is_active=True)
        User.objects.create(username="off1", is_active=False)
        Screen = type("S", (views.BloxFilters, BloxListView),
                      {"model": User, "filters": ["is_active"], "ordering": ["username"]})
        view = Screen()
        request = RequestFactory().get("/x/", {"is_active": "0"})
        request.user = User.objects.create(username="me", is_superuser=True)
        view.setup(request)
        spec = view.get_filter_specs()[0]
        self.assertEqual(spec["choices"], [("1", "Yes"), ("0", "No")])
        self.assertEqual([u.username for u in view.get_queryset()], ["off1"])
        self.assertEqual(view.get_filter_display(spec), "No")


class SortableHeaders(TestCase):
    """Click a header to sort: ascending, descending, back to the default."""

    @classmethod
    def setUpTestData(cls):
        import datetime
        from django.utils import timezone

        cls.me = User.objects.create(username="m-me", is_superuser=True)
        User.objects.create(username="m-bob", first_name="Bob",
                            last_login=timezone.now() - datetime.timedelta(days=1))
        User.objects.create(username="m-amy", first_name="Amy")
        User.objects.create(username="m-cat", first_name="Cat", last_login=timezone.now())

    def view(self, query="", **attrs):
        attrs.setdefault("model", User)
        attrs.setdefault("columns", ["username", "first_name", "last_login"])
        attrs.setdefault("ordering", ["username"])
        bases = attrs.pop("bases", (BloxListView,))
        v = type("S", bases, attrs)()
        request = RequestFactory().get("/x/" + query)
        request.user = self.me
        v.setup(request)
        v.object_list = v.get_queryset().filter(username__startswith="m-")
        return v, v.get_context_data()

    def names(self, ctx):
        return [o.username for o in ctx["object_list"]]

    def test_ascending_then_descending_then_default(self):
        v, ctx = self.view("?sort=first_name")
        self.assertEqual(self.names(ctx), ["m-amy", "m-bob", "m-cat", "m-me"])
        head = {h["label"]: h for h in ctx["sort_headers"]}["first name"]
        self.assertEqual((head["dir"], head["href"]), ("asc", "?sort=-first_name"))
        v, ctx = self.view("?sort=-first_name")
        self.assertEqual(self.names(ctx)[:3], ["m-cat", "m-bob", "m-amy"])
        head = {h["label"]: h for h in ctx["sort_headers"]}["first name"]
        self.assertEqual((head["dir"], head["href"]), ("desc", "?"))

    def test_blanks_go_last_both_ways(self):
        """PostgreSQL and SQLite disagree on NULL order; the list must not."""
        _, up = self.view("?sort=last_login")
        _, down = self.view("?sort=-last_login")
        self.assertEqual(self.names(up)[:2], ["m-bob", "m-cat"])
        self.assertEqual(self.names(down)[:2], ["m-cat", "m-bob"])

    def test_an_unknown_or_hidden_column_is_ignored(self):
        from bcore import access

        _, ctx = self.view("?sort=password")
        self.assertEqual(self.names(ctx), ["m-amy", "m-bob", "m-cat", "m-me"])
        self.addCleanup(access.PROTECTED.pop, User, None)
        access.protect(User, ["first_name"])
        plain = User.objects.create(username="m-plain")
        v, _ = self.view()
        v.request.user = User.objects.get(pk=plain.pk)
        v._field_levels = None
        del v._field_levels
        self.assertNotIn("first_name", v.get_sortable())

    def test_a_property_is_not_sortable_unless_named(self):
        _, ctx = self.view(columns=["username", "is_anonymous"])
        self.assertEqual([h["href"] is not None for h in ctx["sort_headers"]], [True, False])

    def test_a_named_annotation_sorts(self):
        from django.db.models import Value
        from django.db.models.functions import Length

        class Screen(BloxListView):
            model = User
            columns = ["username", "name_length"]
            sortable = ["name_length"]

            def get_queryset(self):
                return super().get_queryset().annotate(name_length=Length("first_name"))

        v = Screen()
        request = RequestFactory().get("/x/?sort=-name_length")
        request.user = self.me
        v.setup(request)
        v.object_list = v.get_queryset().filter(username__startswith="m-")
        ctx = v.get_context_data()
        self.assertEqual(self.names(ctx)[-1], "m-me")   # no first name: length 0

    def test_sortable_off(self):
        _, ctx = self.view(sortable=())
        self.assertTrue(all(h["href"] is None for h in ctx["sort_headers"]))
        self.assertIsNone(ctx["sort"])

    def test_search_keeps_the_sort_and_the_phone_menu_keeps_the_search(self):
        _, ctx = self.view("?sort=-first_name&q=m-",
                           bases=(views.BloxSearch, BloxListView), search_fields=["username"])
        from django.template.loader import render_to_string

        bar = render_to_string("blox/_filters.html", ctx)
        self.assertIn('name="sort" value="-first_name"', bar)
        self.assertEqual(ctx["sort"]["keep"], [("q", "m-")])
        self.assertIn({"value": "-first_name", "label": "First name ↓", "on": True},
                      ctx["sort"]["options"])


class IndexCoverage(TestCase):
    """blox.W002 names the unindexed columns a big list sorts or filters on."""

    def ids(self, rows, **attrs):
        attrs.setdefault("model", User)
        screen = type("S", (BloxListView,), attrs)
        with mock.patch.object(checks, "screen_classes", return_value=[screen]), \
                mock.patch.object(checks, "row_count", return_value=rows):
            return checks.check_index_coverage(None)

    def test_quiet_on_a_small_table(self):
        self.assertEqual(self.ids(50, columns=["first_name"]), [])

    def test_names_the_unindexed_columns_on_a_big_one(self):
        issues = self.ids(2_000_000, columns=["username", "first_name"], ordering=["-date_joined"])
        self.assertEqual([i.id for i in issues], ["blox.W002"])
        self.assertIn("first_name", issues[0].msg)
        self.assertIn("date_joined", issues[0].msg)
        self.assertNotIn("username", issues[0].msg)   # unique, so indexed

    def test_narrowing_sortable_to_indexed_columns_quiets_it(self):
        self.assertEqual(self.ids(2_000_000, columns=["username", "first_name"],
                                  sortable=["username"], ordering=["username"]), [])


class RowsPerPage(TestCase):
    """`?per_page=50`, from a fixed list only."""

    @classmethod
    def setUpTestData(cls):
        cls.me = User.objects.create(username="p-me", is_superuser=True)
        User.objects.bulk_create([User(username=f"p-{i:03}") for i in range(60)])

    def view(self, query="", **attrs):
        attrs.setdefault("model", User)
        attrs.setdefault("columns", ["username"])
        attrs.setdefault("ordering", ["username"])
        bases = attrs.pop("bases", (BloxListView,))
        v = type("S", bases, attrs)()
        request = RequestFactory().get("/x/" + query)
        request.user = self.me
        v.setup(request)
        v.object_list = v.get_queryset().filter(username__startswith="p-")
        return v.get_context_data()

    def test_a_listed_size_is_used(self):
        ctx = self.view("?per_page=50")
        self.assertEqual(len(ctx["object_list"]), 50)
        self.assertEqual([o["value"] for o in ctx["page_size"]["options"] if o["on"]], [50])

    def test_any_other_number_falls_back(self):
        """A hand-typed size must not pull the whole table into one page."""
        for raw in ("1000000", "7", "-1", "abc"):
            with self.subTest(raw=raw):
                self.assertEqual(len(self.view(f"?per_page={raw}")["object_list"]), 25)

    def test_the_menu_stays_when_everything_fits_on_one_page(self):
        ctx = self.view("?per_page=100")
        self.assertFalse(ctx["is_paginated"])
        self.assertIsNotNone(ctx["page_size"])

    def test_no_menu_for_a_short_list_or_when_turned_off(self):
        ctx = self.view("?q=p-00", bases=(views.BloxSearch, BloxListView), search_fields=["username"])
        self.assertIsNone(ctx["page_size"])
        self.assertIsNone(self.view(page_sizes=())["page_size"])

    def test_a_screens_own_size_is_one_of_the_choices(self):
        ctx = self.view(paginate_by=40)
        self.assertEqual([o["value"] for o in ctx["page_size"]["options"]], [25, 40, 50, 100])

    def test_sorting_and_filtering_keep_it_and_it_keeps_them(self):
        ctx = self.view("?per_page=50&sort=-username&q=p-",
                        bases=(views.BloxSearch, BloxListView), search_fields=["username"])
        self.assertEqual(ctx["list_keep"], [("sort", "-username"), ("per_page", "50")])
        self.assertEqual(sorted(ctx["page_size"]["keep"]), [("q", "p-"), ("sort", "-username")])
        head = ctx["sort_headers"][0]["href"]
        self.assertIn("per_page=50", head)


class ListExport(TestCase):
    """?export=csv / ?export=xlsx: the list on screen, every page of it."""

    @classmethod
    def setUpTestData(cls):
        import datetime

        cls.me = User.objects.create(username="x-me", is_superuser=True)
        User.objects.bulk_create([User(username=f"x-{i:03}", first_name=f"N{i}") for i in range(40)])
        User.objects.create(username="x-evil", first_name='=HYPERLINK("http://e.vil","x")',
                            date_joined=datetime.datetime(2026, 1, 2, 9, 30,
                                                          tzinfo=datetime.timezone.utc))

    def get(self, query, user=None, **attrs):
        attrs.setdefault("model", User)
        attrs.setdefault("columns", ["username", "first_name", "date_joined"])
        attrs.setdefault("ordering", ["username"])
        bases = attrs.pop("bases", (views.BloxSearch, BloxListView))
        attrs.setdefault("search_fields", ["username"])
        Screen = type("S", bases, attrs)

        def get_queryset(self):
            return super(Screen, self).get_queryset().filter(username__startswith="x-")

        Screen.get_queryset = get_queryset
        request = RequestFactory().get("/x/" + query)
        request.user = user or self.me
        return Screen.as_view()(request)

    def csv_rows(self, response):
        import csv as csvlib
        import io

        text = response.content.decode("utf-8")
        self.assertTrue(text.startswith("\ufeff"), "no byte-order mark: Excel misreads UTF-8")
        return list(csvlib.reader(io.StringIO(text[1:])))

    def test_csv_is_every_page_filtered_and_sorted(self):
        response = self.get("?export=csv&q=x-0&sort=-username")
        self.assertEqual(response["Content-Type"], "text/csv; charset=utf-8")
        self.assertIn("attachment;", response["Content-Disposition"])
        rows = self.csv_rows(response)
        self.assertEqual(rows[0], ["Username", "First name", "Date joined"])
        names = [r[0] for r in rows[1:]]
        self.assertEqual(len(names), 40)                   # past the 25 on a page
        self.assertEqual(names[0], "x-039")                # sorted, descending
        self.assertNotIn("x-evil", names)                  # the search applied

    def test_a_formula_is_written_as_text(self):
        rows = self.csv_rows(self.get("?export=csv&q=x-evil"))
        self.assertEqual(rows[1][1], '\'=HYPERLINK("http://e.vil","x")')

    def test_a_protected_field_is_not_exported(self):
        from bcore import access

        self.addCleanup(access.PROTECTED.pop, User, None)
        access.protect(User, ["first_name"])
        plain = User.objects.create(username="x-plain")
        rows = self.csv_rows(self.get("?export=csv", user=User.objects.get(pk=plain.pk)))
        self.assertEqual(rows[0], ["Username", "Date joined"])

    def test_excel_keeps_dates_as_dates_and_guards_formulas(self):
        import datetime
        import io
        from openpyxl import load_workbook

        response = self.get("?export=xlsx&q=x-evil")
        sheet = load_workbook(io.BytesIO(response.content)).active
        header, row = [c.value for c in sheet[1]], [c.value for c in sheet[2]]
        self.assertEqual(header, ["Username", "First name", "Date joined"])
        self.assertTrue(row[1].startswith("'="))
        self.assertIsInstance(row[2], datetime.datetime)
        self.assertTrue(sheet["A1"].font.bold)

    @override_settings(BLOX_EXPORT_MAX_ROWS=10)
    def test_too_many_rows_is_refused_not_cut_short(self):
        response = self.get("?export=csv")
        self.assertEqual(response.status_code, 400)
        self.assertIn("Too many rows to export", response.content.decode())

    def test_action_groups_limits_who_may_export(self):
        plain = User.objects.create(username="x-nobody")
        response = self.get("?export=csv&q=x-0", user=plain, action_groups={"export": ["Office"]})
        # Back to the list without ?export=, so no link on it carries one.
        self.assertEqual((response.status_code, response["Location"]), (302, "/x/?q=x-0"))
        page = self.get("?q=x-0", user=plain, action_groups={"export": ["Office"]})
        page.render()
        self.assertNotIn("export=", page.content.decode())
        office = Group.objects.create(name="Office")
        plain.groups.add(office)
        response = self.get("?export=csv", user=User.objects.get(pk=plain.pk),
                            action_groups={"export": ["Office"]})
        self.assertIn("attachment;", response["Content-Disposition"])

    def test_the_page_has_the_menu_and_it_keeps_the_filters(self):
        response = self.get("?q=x-0&sort=-username")
        response.render()
        page = response.content.decode()
        self.assertIn("?q=x-0&amp;sort=-username&amp;export=csv", page)
        self.assertIn("export=xlsx", page)


class TemplateComments(TestCase):
    """`{# #}` is single-line in Django. Spread over two lines it is not a
    comment, and the page prints it as text -- the Export menu's did."""

    def test_no_comment_spans_lines(self):
        from pathlib import Path

        root = Path(__file__).resolve().parent.parent
        found = []
        for template in root.glob("*/templates/**/*.html"):
            if "venv" in template.parts:
                continue
            for n, line in enumerate(template.read_text().splitlines(), start=1):
                if "{#" in line and "#}" not in line[line.index("{#"):]:
                    found.append(f"{template.relative_to(root)}:{n}")
        self.assertEqual(found, [], "use {% comment %} for a comment on several lines")


class TextFilter(TestCase):
    """A text field in `filters` is a "contains" box."""

    @classmethod
    def setUpTestData(cls):
        cls.me = User.objects.create(username="t-me", is_superuser=True)
        User.objects.create(username="t-1", first_name="Acme Steel")
        User.objects.create(username="t-2", first_name="ACME cement")
        User.objects.create(username="t-3", first_name="Bolt Co")

    def view(self, query):
        Screen = type("S", (views.BloxFilters, BloxListView),
                      {"model": User, "filters": ["first_name"], "ordering": ["username"]})
        v = Screen()
        request = RequestFactory().get("/x/" + query)
        request.user = self.me
        v.setup(request)
        return v

    def test_contains_ignoring_case(self):
        v = self.view("?first_name=acme")
        self.assertEqual([u.username for u in v.get_queryset().filter(username__startswith="t-")],
                         ["t-1", "t-2"])
        spec = v.get_filter_specs()[0]
        self.assertEqual(spec["kind"], "text")
        self.assertEqual(v.get_filter_display(spec), "contains “acme”")

    def test_empty_filters_nothing_and_a_long_value_is_capped(self):
        self.assertEqual(self.view("?first_name=").get_queryset().filter(
            username__startswith="t-").count(), 4)
        v = self.view("?first_name=" + "a" * 500)
        self.assertEqual(len(v.resolve_filter(v.get_filter_specs()[0])), 100)

    def test_the_box_and_the_pill_render(self):
        Screen = type("S", (views.BloxFilters, BloxListView),
                      {"model": User, "filters": ["first_name"], "columns": ["username"]})
        request = RequestFactory().get("/x/?first_name=acme")
        request.user = self.me
        response = Screen.as_view()(request)
        response.render()
        page = response.content.decode()
        self.assertIn('name="first_name" value="acme"', page)
        self.assertIn("contains “acme”", page)

    def test_a_field_with_choices_keeps_its_dropdown(self):
        from bcore.filters import control_kind
        from django.db import models

        self.assertEqual(control_kind(models.CharField(choices=[("a", "A")])), "choice")
        self.assertEqual(control_kind(models.CharField()), "text")


class NumberFilter(TestCase):
    """A number field in `filters` is a Min and a Max box."""

    @classmethod
    def setUpTestData(cls):
        cls.me = User.objects.create(username="n-me", is_superuser=True)
        cls.ids = [User.objects.create(username=f"n-{i}").pk for i in range(5)]

    def view(self, query, **attrs):
        Screen = type("S", (views.BloxFilters, BloxListView),
                      {"model": User, "filters": ["id"], "columns": ["username"],
                       "ordering": ["id"], **attrs})
        v = Screen()
        request = RequestFactory().get("/x/" + query)
        request.user = self.me
        v.setup(request)
        return v

    def names(self, v):
        return [u.pk for u in v.get_queryset().filter(username__startswith="n-")
                .exclude(pk=self.me.pk)]

    def test_between_at_least_and_up_to(self):
        a, b, c, d, e = self.ids
        self.assertEqual(self.names(self.view(f"?id_min={b}&id_max={d}")), [b, c, d])
        self.assertEqual(self.names(self.view(f"?id_min={d}")), [d, e])
        self.assertEqual(self.names(self.view(f"?id_max={b}")), [a, b])
        v = self.view(f"?id_min={b}")
        self.assertEqual(v.get_filter_display(v.get_filter_specs()[0]), f"at least {b}")

    def test_a_typo_in_one_box_keeps_the_other(self):
        a, b, *_ = self.ids
        v = self.view(f"?id_min=abc&id_max={b}")
        self.assertEqual(self.names(v), [a, b])
        self.assertEqual(v.get_filter_display(v.get_filter_specs()[0]), f"up to {b}")
        self.assertEqual(self.names(self.view("?id_min=abc&id_max=")), self.ids)

    def test_default_applies_and_clears_to_empty(self):
        a, b, c, *_ = self.ids
        v = self.view("", filter_defaults={"id": f"{c}.."})
        self.assertEqual(self.names(v), self.ids[2:])
        spec = v.get_filter_specs()[0]
        self.assertIn("id_min=&id_max=", spec["clear_href"])
        self.assertEqual(self.names(self.view("?id_min=&id_max=",
                                              filter_defaults={"id": f"{c}.."})), self.ids)
        self.assertIn("id_min=&id_max=", v.get_clear_all_href(v.get_filter_specs()))

    def test_the_boxes_and_the_pill_render(self):
        _, b, _, d, _ = self.ids
        request = RequestFactory().get(f"/x/?id_min={b}&id_max={d}")
        request.user = self.me
        Screen = type("S", (views.BloxFilters, BloxListView),
                      {"model": User, "filters": ["id"], "columns": ["username"]})
        response = Screen.as_view()(request)
        response.render()
        page = response.content.decode()
        self.assertIn(f'name="id_min" value="{b}"', page)
        self.assertIn('step="1"', page)
        self.assertIn(f"{b} – {d}", page)

    def test_kinds(self):
        from django.db import models
        from bcore.filters import control_kind

        self.assertEqual(control_kind(models.DecimalField()), "number")
        self.assertEqual(control_kind(models.FloatField()), "number")
        self.assertEqual(control_kind(models.PositiveIntegerField()), "number")
        self.assertEqual(control_kind(models.IntegerField(choices=[(1, "A")])), "choice")
        self.assertEqual(control_kind(models.ImageField()), "file")

    def test_not_carried_into_new(self):
        v = self.view("?id_min=1")
        self.assertNotIn("id", v.get_create_params())


class FileFilter(TestCase):
    """A file field in `filters` is Has a file / No file."""

    @classmethod
    def setUpTestData(cls):
        cls.me = User.objects.create(username="f-me", is_superuser=True)
        cls.with_logo = Theme.objects.create(name="f-has", logo="blox/brand/logo.png")
        cls.blank = Theme.objects.create(name="f-none", logo="")

    def pks(self, value):
        Screen = type("S", (views.BloxFilters, BloxListView),
                      {"model": Theme, "filters": ["logo"], "ordering": ["pk"]})
        v = Screen()
        request = RequestFactory().get("/x/", {"logo": value})
        request.user = self.me
        v.setup(request)
        spec = v.get_filter_specs()[0]
        self.assertEqual(spec["kind"], "file")
        mine = [self.with_logo.pk, self.blank.pk]
        return [t.pk for t in v.get_queryset() if t.pk in mine], v.get_filter_display(spec)

    def test_has_and_has_not(self):
        self.assertEqual(self.pks("1"), ([self.with_logo.pk], "Has a file"))
        self.assertEqual(self.pks("0"), ([self.blank.pk], "No file"))


class LookupPopups(TestCase):
    """E012/E013, the pencil's markup, and filters reading the dict shape."""

    def lookup(self, **attrs):
        return type("PopupLookup", (BloxLookup,), {
            "model": User, "url_name": "login", "search_fields": ["username"],
            "__module__": __name__, **attrs})

    def ids(self, lookup):
        with mock.patch.object(checks, "referenced_lookups", lambda: [lookup]):
            return [i.id for i in checks.check_lookup_popups(None)]

    def test_a_relation_in_the_plus_form_needs_a_lookup(self):
        self.assertEqual(self.ids(self.lookup(create_fields=("username", "groups"))),
                         ["blox.E012"])
        scoped = self.lookup(create_fields=("username", "groups"),
                             lookups={"groups": self.lookup()})
        self.assertEqual(self.ids(scoped), [])

    def test_an_update_url_name_that_is_not_an_edit_screen(self):
        self.assertEqual(self.ids(self.lookup(update_url_name="login")), ["blox.E013"])

    def test_the_pencil_is_hidden_until_there_is_a_value_and_escapes_it(self):
        from bcore.widgets import edit_button

        self.assertIn(" hidden", edit_button("/l/?edit=", "f", ""))
        html = edit_button("/l/?edit=", "f", '"><script>')
        self.assertNotIn("<script>", html)
        self.assertNotIn(" hidden", html)
        self.assertEqual(edit_button(None, "f", "3"), "")

    def test_filters_read_the_dict_shape(self):
        target = self.lookup()
        Screen = type("S", (views.BloxFilters, BloxListView),
                      {"model": User, "lookups": {"groups": {"lookup": target, "edit": True}}})
        self.assertIs(Screen().filter_lookup("groups"), target)


class Migrations(TestCase):
    def test_nothing_left_to_migrate(self):
        # Exits with an error when a model has a change no migration covers.
        call_command("makemigrations", check_changes=True, dry_run=True, verbosity=0)


class EmptyValues(TestCase):
    """A field left blank is None, and a template prints that as the word."""

    @classmethod
    def setUpTestData(cls):
        cls.me = User.objects.create(username="e-me", is_superuser=True)

    def html(self, base, **attrs):
        attrs = {"model": User, "columns": ["username", "last_login"], **attrs}
        request = RequestFactory().get("/x/")
        request.user = self.me
        kwargs = {"pk": self.me.pk} if base is BloxDetailView else {}
        return type("S", (base,), attrs).as_view()(request, **kwargs).render().content.decode()

    def test_list_and_card_show_a_dash(self):
        html = self.html(BloxListView)
        self.assertNotIn(">None<", html)
        self.assertEqual(html.count(">—<"), 2)

    def test_empty_card_title_shows_a_dash(self):
        html = self.html(BloxListView, card_title="last_login")
        self.assertIn('<span class="bcard-title">—</span>', html)

    def test_detail_and_its_panels_show_a_dash(self):
        panel = {"label": "P", "headers": ["A"], "rows": [[None]]}
        html = self.html(BloxDetailView, get_panels=lambda self, obj: [panel])
        self.assertNotIn(">None<", html)
        self.assertEqual(html.count(">—<"), 2)

    def test_zero_is_not_empty(self):
        html = self.html(BloxListView, columns=["username", "zero"],
                         get_queryset=lambda self: User.objects.extra(select={"zero": "0"}))
        self.assertIn(">0<", html)
        self.assertNotIn(">—<", html)


class ScreenDecorator(TestCase):
    def tearDown(self):
        views.SCREENS.pop("test.thing", None)

    def test_registers_and_names_the_screen(self):
        Screen = views.screen("test.thing")(type("Screen", (BloxListView,), {"model": User}))
        self.assertIs(views.SCREENS["test.thing"], Screen)
        self.assertEqual(Screen.screen_name, "test.thing")

    def test_two_screens_under_one_name_raise(self):
        views.screen("test.thing")(type("One", (BloxListView,), {"model": User}))
        with self.assertRaises(ImproperlyConfigured):
            views.screen("test.thing")(type("Two", (BloxListView,), {"model": User}))

    def test_the_same_screen_reimported_is_not_a_clash(self):
        views.screen("test.thing")(type("One", (BloxListView,), {"model": User}))
        views.screen("test.thing")(type("One", (BloxListView,), {"model": User}))

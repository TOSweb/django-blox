"""The path at the top of a page."""

from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission
from django.contrib.contenttypes.models import ContentType
from django.db import models
from django.test import TestCase, override_settings

from bcore.views import BloxCrumbs, BloxDetailView

from .crumb_screens import PermissionDetail, StaffType


class Node(models.Model):
    """A tree, linked by a code instead of the id. Never saved, so it needs no table."""

    code = models.CharField(max_length=5, unique=True)
    name = models.CharField(max_length=5)
    up = models.ForeignKey("self", models.CASCADE, to_field="code", null=True)

    class Meta:
        app_label = "tests"
        managed = False

    def __str__(self):
        return self.name


class NodeDetail(BloxDetailView):
    model = Node
    crumb_parent = "up"


@override_settings(ROOT_URLCONF="tests.crumb_screens", BLOX_NAV_CLASS="tests.crumb_screens.Nav")
class Crumbs(TestCase):
    def setUp(self):
        self.type = ContentType.objects.get(app_label="auth", model="group")
        self.perm = Permission.objects.filter(content_type=self.type).first()

    def get(self, url, group="Staff"):
        user = get_user_model().objects.get_or_create(username=group)[0]
        user.groups.set([Group.objects.get_or_create(name=group)[0]])
        self.client.force_login(user)
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        return response

    def path(self, url, group="Staff"):
        return [(c["label"], c["href"]) for c in self.get(url, group).context["blox_crumbs"]()]

    def parents(self, page):
        return [("Types", "/types/"), (str(self.type), page), ("Permissions", f"{page}?tab=perms")]

    def test_a_record_is_under_its_parent_and_the_parents_tab(self):
        self.assertEqual(self.path(f"/perms/{self.perm.pk}/"),
                         [*self.parents(f"/staff/types/{self.type.pk}/"), (str(self.perm), None)])

    def test_each_role_gets_its_own_parent_page(self):
        self.assertEqual(self.path(f"/perms/{self.perm.pk}/", "Member")[:3],
                         self.parents(f"/member/types/{self.type.pk}/"))

    def test_a_parent_the_user_cannot_open_is_not_named(self):
        hidden = ContentType.objects.exclude(app_label="auth").first()
        perm = Permission.objects.create(name="Secret", codename="secret", content_type=hidden)
        self.assertEqual(self.path(f"/perms/{perm.pk}/", "Member"),
                         [("Types", "/types/"), (str(perm), None)])

    def test_edit_and_delete_go_back_to_the_record(self):
        record = (str(self.perm), f"/perms/{self.perm.pk}/")
        for name, last in (("edit", "Edit"), ("delete", "Delete")):
            self.assertEqual(self.path(f"/perms/{self.perm.pk}/{name}/")[-2:], [record, (last, None)])

    def test_create_starts_under_the_parent_it_was_opened_from(self):
        page = f"/staff/types/{self.type.pk}/"
        self.assertEqual(self.path(f"/perms/new/?content_type={self.type.pk}"),
                         [*self.parents(page), ("New permission", None)])
        for query in ("", "?content_type=999999"):
            self.assertEqual(self.path(f"/perms/new/{query}"),
                             [("Types", "/types/"), ("New permission", None)])

    def test_a_record_with_no_parent_is_under_its_sidebar_entry(self):
        self.assertEqual(self.path(f"/staff/types/{self.type.pk}/"),
                         [("Types", "/types/"), (str(self.type), None)])

    def test_a_tree_shows_every_level_and_a_loop_stops(self):
        a, b, c = (Node(pk=n, code=f"c{n}", name=name) for n, name in ((1, "A"), (2, "B"), (3, "C")))
        b.up, c.up = a, b
        rows = {n.code: n for n in (a, b, c)}
        self.get("/types/")  # logs in
        request = self.client.get("/types/").wsgi_request

        class Rows(list):
            def filter(self, code):
                return Rows([rows[code]])

            def first(self):
                return self[0]

        view = NodeDetail()
        view.setup(request, pk=3)
        view.object = c
        with patch.object(NodeDetail, "get_queryset", lambda self: Rows()), \
             patch("bcore.crumbs.routes", lambda: {NodeDetail: []}):
            self.assertEqual([x["label"] for x in view.get_crumbs()], ["Types", "A", "B", "C"])
            a.up = c
            self.assertEqual([x["label"] for x in view.get_crumbs()], ["Types", "A", "B", "C"])

    def test_access_that_reads_the_address(self):
        """A record's own rule must not break the create page, which has no pk."""
        def has_access(view, user):
            return view.kwargs["pk"] == self.perm.pk

        with patch.object(PermissionDetail, "has_access", has_access):
            self.assertEqual(self.path(f"/perms/{self.perm.pk}/edit/")[-2][1], f"/perms/{self.perm.pk}/")
            self.assertEqual(self.path(f"/perms/new/?content_type={self.type.pk}")[1][0], str(self.type))

    def test_access_that_reads_the_request(self):
        with patch.object(StaffType, "has_access", lambda self, user: self.request.user == user):
            self.assertEqual(self.path(f"/perms/{self.perm.pk}/")[1][1], f"/staff/types/{self.type.pk}/")

    def test_the_page_draws_it_and_escapes_names(self):
        self.perm.name = "<b>bold</b>"
        self.perm.save()
        html = self.get(f"/perms/{self.perm.pk}/").content.decode()
        path = html.split('<nav class="crumbs"')[1].split("</nav>")[0]
        self.assertIn('aria-current="page"', path)
        self.assertIn(f'href="/staff/types/{self.type.pk}/?tab=perms"', path)
        self.assertNotIn("<b>bold", path)

    def test_a_list_draws_none(self):
        self.assertNotContains(self.get("/types/"), 'class="crumbs"')

    def test_a_screen_can_turn_it_off(self):
        original = BloxCrumbs.get_crumbs
        self.addCleanup(setattr, BloxCrumbs, "get_crumbs", original)
        BloxCrumbs.get_crumbs = lambda view: []
        self.assertNotContains(self.get(f"/perms/{self.perm.pk}/"), 'class="crumbs"')

    def test_it_works_without_a_sidebar(self):
        with override_settings(BLOX_NAV_CLASS=None):
            self.assertEqual(self.path(f"/perms/{self.perm.pk}/")[0][0], str(self.type))

"""Importing a file into a list whose create screen has did_you_mean."""

import io
import time
from unittest import mock

from django.contrib.auth.models import Group, Permission, User
from django.contrib.contenttypes.models import ContentType
from django.contrib.messages.storage.fallback import FallbackStorage
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import RequestFactory, SimpleTestCase, TestCase
from openpyxl import Workbook, load_workbook

from bcore import checks, views
from bcore.spelling import Names, alike
from bcore.views import BloxCreateView, BloxListView, BloxLookup, BloxUpdateView


class TypeLookup(BloxLookup):
    model = ContentType
    open_to_all = True
    url_name = "material_lookup"
    search_fields = ["model"]
    did_you_mean = True


class CodeLookup(BloxLookup):
    model = Permission
    open_to_all = True
    url_name = "material_lookup"
    search_fields = ["name"]
    label_field = "name"
    did_you_mean = True


class CodeCreate(BloxCreateView):
    model = Permission
    form_fields = ["name", "content_type", "codename"]
    lookups = {"content_type": TypeLookup}
    did_you_mean = CodeLookup
    success_url_name = "user_list"


class CodeUpdate(BloxUpdateView):
    model = Permission
    form_fields = ["name", "content_type", "codename"]
    success_url_name = "user_list"


class CodeList(BloxListView):
    model = Permission
    columns = ["name"]
    ordering = ["id"]
    export_formats = ()
    create_url_name = "code_new"
    update_url_name = "code_edit"
    importable = True
    import_key = "name"


ROUTES = {CodeCreate: {"code_new"}, CodeUpdate: {"code_edit"}, CodeList: {"code_list"}}


class Importing(TestCase):
    def setUp(self):
        self.user = User.objects.create_superuser("ravi", password="x")
        Permission.objects.all().delete()
        self.type = ContentType.objects.get_for_model(Group)
        for n, name in enumerate(("Cement", "Steel 10mm", "Twice", "Twice")):
            Permission.objects.create(name=name, content_type=self.type, codename=f"c{n}")
        patch = mock.patch("bcore.nav.routes", lambda: ROUTES)
        patch.start()
        self.addCleanup(patch.stop)
        self.session = {}

    def call(self, method="get", data=None, query="?import=1"):
        request = getattr(RequestFactory(), method)("/codes/" + query, data or {})
        request.user, request.session = self.user, self.session
        request._messages = FallbackStorage(request)
        request.resolver_match = None
        return CodeList.as_view()(request)

    def upload(self, *rows, head=("Name", "Content type", "Codename")):
        book, out = Workbook(), io.BytesIO()
        for row in (head, *rows):
            book.active.append(row)
        book.save(out)
        return self.call("post", {"blox-post": "import_preview",
                                  "file": SimpleUploadedFile("list.xlsx", out.getvalue())}).content.decode()

    def run_it(self):
        return self.call("post", {"blox-post": "import_run",
                                  "token": self.session["blox_import"]["token"]})

    def test_new_names_go_in(self):
        page = self.upload(("Tiles", str(self.type), "t"), ("Steel 12mm", str(self.type), "s"))
        self.assertIn("2 to create", page)
        self.assertNotIn('class="ask"', page)
        self.assertEqual(Permission.objects.count(), 4)
        self.assertEqual(self.run_it().status_code, 302)
        self.assertEqual(Permission.objects.count(), 6)

    def test_a_near_name_is_pointed_out_and_can_still_go_in(self):
        page = self.upload(("Tiles", str(self.type), "t"), ("Cemnt", str(self.type), "x"))
        self.assertIn("Did you mean &#x27;Cement&#x27;? It is already in the list.", page)
        self.assertIn("1 to check", page)
        self.assertIn("0 with errors", page)
        self.assertLess(page.index("Cemnt"), page.index("Tiles"), "the row to check is not first")
        self.run_it()
        self.assertTrue(Permission.objects.filter(name="Cemnt").exists())

    def test_two_near_names_in_one_file(self):
        page = self.upload(("Binding wire", str(self.type), "a"), ("Bunding wire", str(self.type), "b"))
        self.assertIn("Did you mean &#x27;Binding wire&#x27;? It is on line 2.", page)

    def test_the_same_name_updates_whatever_its_capitals(self):
        page = self.upload(("CEMENT", str(self.type), "new"))
        self.assertIn("1 to update", page)
        self.assertIn("Update: Codename", page)
        self.run_it()
        row = Permission.objects.get(name__iexact="cement")
        self.assertEqual((row.name, row.codename), ("Cement", "new"))

    def test_nothing_to_change_says_so(self):
        self.assertIn("No change", self.upload(("Cement", str(self.type), "c0")))

    def test_the_same_name_twice_in_the_file(self):
        page = self.upload(("Tiles", str(self.type), "t"), ("tiles", str(self.type), "u"))
        self.assertIn("is also on line 2", page)
        self.assertIn("1 with errors", page)

    def test_a_name_two_records_have_is_refused(self):
        self.assertIn("matches more than one record", self.upload(("Twice", str(self.type), "t")))

    def test_a_name_the_list_has_twice_is_named_once(self):
        page = self.upload(("Twise", str(self.type), "t"))
        self.assertEqual(page.count("Did you mean &#x27;Twice&#x27;"), 1)

    def test_a_linked_name_with_a_mistake(self):
        typed = str(self.type).replace("group", "gruop")
        self.assertNotEqual(typed, str(self.type))
        page = self.upload(("Tiles", typed, "t"))
        self.assertIn("was not found. Did you mean", page)
        self.assertIn(str(self.type).replace("|", "|"), page.replace("&#x27;", "'"))

    def test_the_same_name_without_a_key(self):
        with mock.patch.object(CodeList, "import_key", None):
            page = self.upload(("cement", str(self.type), "x"), ("Tiles", str(self.type), "t"),
                               ("Tiles", str(self.type), "u"))
        self.assertIn("&#x27;cement&#x27; is already in the list.", page)
        self.assertIn("&#x27;Tiles&#x27; is on line 3.", page)
        self.assertIn("2 with errors", page)

    def test_an_excel_template_without_export(self):
        self.assertIn("Download an Excel template", self.call().content.decode())
        body = self.call(query="?import=template-xlsx").content
        head = [c.value for c in load_workbook(io.BytesIO(body)).active[1]]
        self.assertEqual(head, ["Name", "Content type", "Codename"])

    def test_the_check_allows_a_name_that_is_not_unique(self):
        def ids():
            with mock.patch.object(checks, "blox_screens", lambda: [CodeList]), \
                    mock.patch.object(checks, "reverse", lambda *a, **k: "/x/"):
                return [i.id for i in checks.check_import(None)]

        self.assertEqual(ids(), [])
        with mock.patch.object(CodeCreate, "did_you_mean", None):
            self.assertEqual(ids(), ["blox.E011"])


class ManyNames(SimpleTestCase):
    def test_the_same_answer_as_one_by_one(self):
        labels = ["Cement", "cemnt", "White cement", "M-Sand", "msand", "12 mm ply", "ply 12mm",
                  "Ply 18mm", "Binding wire", "Bunding wire", "Wire binding", "Brass tee",
                  "Brass elbow", "--", "Waterproofing", "Waterprofing", "Watrproofng", "tee tee"]
        for n, text in enumerate(labels):
            names = Names()
            for label in labels[:n]:
                names.add(label)
            self.assertEqual([label for label, _ in names.like(text)],
                             [label for label in labels[:n] if alike(text, label)] if text != "--" else [],
                             text)

    def test_five_thousand_names_do_not_take_long(self):
        names, start = Names(), time.perf_counter()
        for n in range(5000):
            text = f"{('Pipe', 'Valve', 'Socket', 'Bend')[n % 4]} kind{chr(97 + n % 26)}{chr(97 + n // 26 % 26)} {n % 90}mm"
            names.like(text)
            names.add(text, n)
        self.assertLess(time.perf_counter() - start, 10)

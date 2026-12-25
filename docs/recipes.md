# Recipes

Short answers to "how do I…". They all use the shop from
[Build your first app](tutorial.md). Where a class already exists, keep what is
in it and add the new lines.

**Lists**: [order](#put-rows-in-a-certain-order) ·
[calculated column](#show-a-calculated-column) ·
[open on a filter](#open-a-list-already-filtered) ·
[strip of days](#pick-a-day-from-a-strip) ·
[ticked rows](#do-something-to-many-rows-at-once) ·
[import](#import-from-excel-or-csv) ·
[export](#choose-who-can-export) ·
[own button](#add-your-own-button-to-each-row) ·
[buttons between lists](#link-lists-that-belong-together)

**Forms**: [sections](#split-a-long-form-into-sections) ·
[lock a field](#show-a-field-but-lock-it) ·
[limit choices](#offer-only-some-choices) ·
[check a rule](#check-a-rule-before-saving) ·
[run code on save](#run-code-when-a-record-is-saved) ·
[change the input](#change-how-a-field-looks) ·
[suggest text](#suggest-values-but-accept-anything) ·
[edit from a dropdown](#edit-a-linked-record-from-its-dropdown) ·
[files](#upload-files-and-images)

**Detail pages**: [edit in place](#edit-on-the-detail-page) ·
[links to related lists](#link-to-related-lists)

**People**: [own records only](#let-people-see-only-their-own-records) ·
[hide a field](#hide-a-field-from-some-people) ·
[history](#keep-a-history-of-changes) ·
[notifications](#send-a-notification)

**Look**: [logo and colours](#change-the-logo-and-colours) ·
[numbers and money](#show-numbers-and-money-your-way) ·
[your own page](#add-a-page-that-is-not-a-blox-screen)

**[When something looks wrong](#when-something-looks-wrong)**

---

## Lists

### Put rows in a certain order

`ordering` works like Django's. To put one group first, such as new orders, add
`order_buckets`:

```python
# catalog/screens.py
class OrderList(BloxAccess, BloxSearch, BloxFilters, BloxListView):
    order_buckets = {"status": [Order.Status.NEW]}
    ordering = ["-order_date", "-id"]
```

People can also click a column heading to sort. You do not need to add that.

### Show a calculated column

Add the number in `get_queryset`, then name it in `columns`:

```python
# catalog/screens.py
from django.db.models import F, Sum


class OrderList(BloxAccess, BloxSearch, BloxFilters, BloxListView):
    columns = ["id", "customer", "order_date", "status", "total"]
    column_labels = {"id": "Order", "total": "Total"}

    def get_queryset(self):
        return super().get_queryset().annotate(
            total=Sum(F("lines__quantity") * F("lines__price")))
```

The database does the sum, so it stays fast. Always start from
`super().get_queryset()`: it carries the search, the filters and the rules about
who may see what.

### Open a list already filtered

```python
# catalog/screens.py
class OrderList(BloxAccess, BloxSearch, BloxFilters, BloxListView):
    filter_defaults = {"order_date": "month"}
```

A date takes `today`, `week` or `month`. A field with choices takes the stored
value, such as `"new"`. A number takes a range, such as `"100..500"`. People can
still clear the filter.

### Pick a day from a strip

For a list people read one day at a time:

```python
# catalog/screens.py
class OrderList(BloxAccess, BloxSearch, BloxFilters, BloxListView):
    filter_styles = {"order_date": "strip"}
```

### Do something to many rows at once

```python
# catalog/screens.py
class OrderList(BloxAccess, BloxSearch, BloxFilters, BloxListView):
    bulk_actions = ["approve"]
    bulk_delete = True
```

`"approve"` is the `key` of the button on `OrderDetail`. Ticking ten orders and
pressing **Approve** does the same as opening each one and pressing it. Orders
that cannot be approved are skipped, and the page says how many.

### Import from Excel or CSV

```python
# catalog/screens.py
class ProductList(BloxAccess, BloxSearch, BloxFilters, BloxListView):
    importable = True
```

An **Import** button appears. People can download a template, upload the file,
see every row checked, and then import. If one row is wrong, nothing is saved.
Each row goes through your create screen, so your rules apply.

To update records that already exist, also set `import_key` to a field with
`unique=True`. Excel files need `pip install openpyxl`; CSV always works.

If the create screen has [`did_you_mean`](#accept-only-names-from-the-list-and-help-with-spelling),
the preview also marks names that look like one already there.

### Choose who can export

Every list has an **Export** menu. It gives the rows on screen, with the same
search and filters. To limit it to a group:

```python
# catalog/screens.py
class OrderList(BloxAccess, BloxSearch, BloxFilters, BloxListView):
    action_groups = {"export": ["Office"]}
```

The keys are `view`, `edit`, `delete`, `create`, `import` and `export`.

### Add your own button to each row

A **New order** button on every customer, with the customer already filled in:

```python
# catalog/screens.py
class CustomerList(BloxAccess, BloxSearch, BloxListView):
    extra_row_actions = [
        {"label": "New order", "url_name": "order_new", "param": "customer",
         "icon": "add"},
    ]
```

`param` puts the customer in the link, as `?customer=4`. The create screen must
list that name in `prefill_fields`.

### Link lists that belong together

Buttons above the title that go to the other lists. Put the same `links` on
each list:

```python
# catalog/screens.py
FLOW = [
    {"label": "Orders", "url_name": "order_list", "icon": "cart", "tint": 0},
    {"label": "Customers", "url_name": "customer_list", "icon": "users", "tint": 1},
]


class OrderList(BloxAccess, BloxSearch, BloxFilters, BloxListView):
    links = FLOW


class CustomerList(BloxAccess, BloxSearch, BloxListView):
    links = FLOW
```

---

## Forms

### Split a long form into sections

```python
# catalog/screens.py
class OrderCreate(BloxInlines, BloxAccess, BloxCreateView):
    form_sections = [
        {"label": "Dates", "fields": ["order_date", "delivery_date"]},
        {"label": "Notes", "fields": ["notes"], "collapsed": True,
         "help": "Only if the driver needs to know something."},
    ]
```

Fields you do not name stay at the top. A closed section opens by itself if it
has an error.

### Show a field but lock it

```python
# catalog/screens.py
class OrderUpdate(BloxInlines, BloxAccess, BloxUpdateView):
    readonly = ["customer"]
```

The value is safe on the server too: a changed page cannot overwrite it.

### Offer only some choices

```python
# catalog/screens.py
class OrderUpdate(BloxInlines, BloxAccess, BloxUpdateView):
    form_fields = ["customer", "status", "delivery_date"]
    field_choices = {"status": [Order.Status.NEW, Order.Status.APPROVED]}
```

Any other status is refused, not only hidden.

### Check a rule before saving

If the rule is always true, put it on the model. It then also works in the admin
and in imports:

```python
# catalog/models.py
from django.core.exceptions import ValidationError


class Order(models.Model):
    def clean(self):
        if self.delivery_date and self.delivery_date < self.order_date:
            raise ValidationError({"delivery_date": "Delivery is before the order date."})
```

If the rule is only for one screen, use `validate`:

```python
# catalog/screens.py
from django.utils import timezone


class OrderCreate(BloxInlines, BloxAccess, BloxCreateView):
    def validate(self, form):
        day = form.cleaned_data.get("delivery_date")
        if day and day < timezone.localdate():
            form.add_error("delivery_date", "Pick today or a later day.")
```

### Run code when a record is saved

```python
# catalog/screens.py
class OrderCreate(BloxInlines, BloxAccess, BloxCreateView):
    def before_save(self, form):
        # Not saved yet. Change form.instance here.
        form.instance.notes = form.instance.notes.strip()

    def after_save(self, order, created):
        # Saved, and order.pk exists.
        print("Saved order", order.pk)
```

Delete screens have `before_delete(self, obj)` and `after_delete(self, pk)`.

### Change how a field looks

```python
# catalog/screens.py
from django import forms


class OrderCreate(BloxInlines, BloxAccess, BloxCreateView):
    def get_form(self, form_class=None):
        form = super().get_form(form_class)
        form.fields["notes"].widget = forms.Textarea(
            attrs={"rows": 3, "placeholder": "Anything the driver should know"})
        return form
```

Do not do this to a field named in `lookups` or `suggests`. You would lose its
dropdown.

### Suggest values but accept anything

A lookup only accepts a record that exists. For a text field where a list is just
a help, use `suggests`:

```python
# catalog/screens.py
class CityLookup(BloxLookup):
    model = Customer
    open_to_all = True
    url_name = "city_lookup"
    search_fields = ["city"]
    label_field = "city"
    unique_labels = True


class CustomerCreate(BloxAccess, BloxCreateView):
    suggests = {"city": CityLookup}
```

```python
# shop/urls.py, inside urlpatterns
path('lookup/city/', screens.CityLookup.as_view(), name='city_lookup'),
```

### Accept only names from the list, and help with spelling

```bash
pip install "django-blox[spelling]"
```

```python
# catalog/screens.py
class ProductLookup(BloxLookup):
    model = Product
    open_to_all = True
    url_name = "product_lookup"
    search_fields = ["name"]
    label_field = "name"
    create_fields = ["name"]
    did_you_mean = True


class OrderCreate(BloxAccess, BloxCreateView):
    suggests = {"product_name": {"lookup": ProductLookup, "create": True, "strict": True}}


class ProductCreate(BloxAccess, BloxCreateView):
    model = Product
    did_you_mean = ProductLookup
```

Someone who types "keybord" is offered "Keyboard". Adding "Keybord" with **+**
or on the create screen asks "Did you mean Keyboard?" first. Blox only asks: it
never changes the text by itself.

`did_you_mean` reads every name in the list, so use it for some thousands of
names, not for a million.

### Edit a linked record from its dropdown

`"create": True` gives a **+** button. `"edit": True` gives a pencil that opens
the chosen record:

```python
# catalog/screens.py
class CustomerLookup(BloxLookup):
    update_url_name = "customer_edit"


class OrderCreate(BloxInlines, BloxAccess, BloxCreateView):
    lookups = {"customer": {"lookup": CustomerLookup, "create": True, "edit": True}}
```

### Upload files and images

Add the field to the model and to `form_fields`. The form does the rest:

```python
# catalog/models.py
class Product(models.Model):
    photo = models.ImageField(upload_to="products/", blank=True)
```

```python
# catalog/screens.py
class ProductUpdate(BloxAccess, BloxUpdateView):
    form_fields = ["name", "price", "in_stock", "photo"]
```

Files are kept in `MEDIA_ROOT`. In production your web server must serve that
folder.

---

## Detail pages

### Edit on the detail page

```python
# catalog/screens.py
class OrderDetail(BloxActions, BloxAccess, BloxDetailView):
    edit_in_place = True
```

**Edit** now opens the form on the same page. It is your edit screen's own form,
with the same rules.

### Link to related lists

Tabs show a list inside the page. For plain links instead, use `BloxRelated`:

```python
# catalog/screens.py
from bcore.views import BloxRelated


class CustomerDetail(BloxRelated, BloxAccess, BloxDetailView):
    related = [
        {"label": "Orders", "url_name": "order_list", "param": "customer",
         "create_url_name": "order_new", "count": "orders"},
    ]
```

The list you link to must have that `param` in its `filters`.

---

## People

### Let people see only their own records

**1.** Make the model remember who created each record. `BloxCreated` adds a
`created_by` field:

```python
# catalog/models.py
from bcore.models import BloxCreated


class Order(BloxCreated):
    pass
```

**2.** Fill it in when the order is made:

```python
# catalog/screens.py
class OrderCreate(BloxInlines, BloxAccess, BloxCreateView):
    def before_save(self, form):
        form.instance.created_by = self.request.user
```

**3.** Say what each group sees. Put it on **every** order screen, so a typed
address cannot open what the list hides:

```python
# catalog/screens.py
ORDER_RULES = {"Office": "all", "Sales": "created"}


class OrderList(BloxAccess, BloxSearch, BloxFilters, BloxListView):
    scope_rules = ORDER_RULES


class OrderDetail(BloxActions, BloxAccess, BloxDetailView):
    scope_rules = ORDER_RULES


class OrderUpdate(BloxInlines, BloxAccess, BloxUpdateView):
    scope_rules = ORDER_RULES


class OrderDelete(BloxAccess, BloxDeleteView):
    scope_rules = ORDER_RULES
```

Office sees every order and Sales sees the ones they made. Someone in neither
group sees none. A third rule, `"assigned"`, uses the `assigned_to` field from
`BloxAssigned`. `BloxOwned` has both fields.

### Hide a field from some people

Make a new file, `access.py`, in your app:

```python
# catalog/access.py
from bcore.access import protect

from .models import OrderLine, Product

protect(Product, ["price"])
protect(OrderLine, ["price"])
```

Run `python manage.py migrate`. Now nobody except a superuser sees the price.
Give it back in `/admin/`, to a person or a group:

| Permission | They can |
|---|---|
| `view_product_price` | see it |
| `change_product_price` | see and edit it |
| `deny_product_price` | never see it, whatever else they have |

It is hidden in lists, pages, forms, search, sorting and exports. It is **not**
hidden in tables you build yourself in `get_panels`. Check there with
`self.can_see("price", OrderLine)`.

### Keep a history of changes

In the same `access.py`:

```python
# catalog/access.py
from bcore.history import track

from .models import Order

track(Order, ["status", "delivery_date"])
```

The detail page now shows who changed what, and when. Old history is only
deleted when you run `python manage.py blox_prune_history`, so run it on a
schedule. `BLOX_HISTORY_MONTHS` sets how long to keep it.

### Send a notification

This needs [`bpwa`](../README.md#add-the-phone-app-bpwa). Make a new file,
`notifications.py`:

```python
# catalog/notifications.py
from django.contrib.auth import get_user_model

from bpwa.notify import BloxNotification


class OrderApproved(BloxNotification):
    label = "Approved orders"
    title = "{obj} approved"
    body = "For {obj.customer}"
    link = "order_detail"

    def recipients(self, obj):
        return get_user_model().objects.filter(groups__name="Office")

    def should_send(self, obj, user):
        return user != self.extra.get("actor")      # not to the one who did it
```

Send it when a button is pressed, by adding `"notify"` to the action:

```python
# catalog/screens.py
from .notifications import OrderApproved


class OrderDetail(BloxActions, BloxAccess, BloxDetailView):
    object_actions = [
        {"key": "approve", "label": "Approve", "icon": "check", "style": "good",
         "set": {"status": Order.Status.APPROVED},
         "when": {"status": Order.Status.NEW},
         "notify": OrderApproved},
    ]
```

To send it when a form is saved, add `BloxNotify` from `bpwa.notify` as the
**first** class of the screen, and set `notify_on_create = OrderApproved`.

Everyone it is sent to finds it at `/notifications/`, where they can delete it. It
goes by itself after 30 days. `BLOX_TOPBAR_INCLUDES = ['bpwa/bell.html']` puts a
bell in the top bar with the number of new ones.

To get them on a phone too, people turn them on for each device, at `/settings/`.
Until you set push keys, those are printed in the `runserver` output.

---

## Look

### Change the logo and colours

Open `/admin/` and add a **Theme**. You can upload a logo and an app icon, and
set the light and dark colours. No code is needed.

### Show numbers and money your way

```python
# shop/settings.py
BLOX_NUMBER_GROUPING = 'indian'     # 3,25,55,895. 'western' is 32,555,895
BLOX_CURRENCY = '₹'
```

The currency is used where you ask for it in your own templates:
`{% load blox %}{{ total|blox_money }}`.

### Add a page that is not a Blox screen

A report or a dashboard can be a normal Django view. Extend `blox/base.html` and
you keep the sidebar and the colours:

```python
# catalog/pages.py
from django.contrib.auth.mixins import LoginRequiredMixin
from django.views.generic import TemplateView

from .models import Order


class Dashboard(LoginRequiredMixin, TemplateView):
    template_name = "catalog/dashboard.html"

    def get_context_data(self, **kwargs):
        return super().get_context_data(
            new_orders=Order.objects.filter(status=Order.Status.NEW).count(), **kwargs)
```

```html
<!-- catalog/templates/catalog/dashboard.html -->
{% extends "blox/base.html" %}
{% block title %}Dashboard{% endblock %}
{% block content %}
  <h1>Dashboard</h1>
  <p>{{ new_orders }} new orders</p>
{% endblock %}
```

```python
# shop/urls.py, inside urlpatterns
path('dashboard/', Dashboard.as_view(), name='dashboard'),
```

---

## When something looks wrong

Run `python manage.py check` first. It finds most of these and names the line.

| What you see | Why | Fix |
|---|---|---|
| No sidebar and no colours | The context processors are missing | [Installation, step 2](../README.md#2-add-the-context-processors) |
| A setting does nothing | The name is wrong, or its class is not in the screen's bases | `search_fields` needs `BloxSearch`, `filters` needs `BloxFilters` |
| The form shows every field | You wrote `fields` | On a form it is `form_fields` |
| Search or login has no effect | `BloxSearch` or `BloxAccess` comes after the view class | Put it before |
| `NoReverseMatch` | A `*_url_name` has no URL with that name | Fix the `name=` in `urls.py` |
| A screen is not in the sidebar | It has no `Item`, or this person may not open it | Check `nav.py` and `allow_groups` |
| A dropdown is a plain, slow one | The field has no lookup | Add a `BloxLookup` |
| A logged-in person gets "403 Forbidden" | They are not in `allow_groups` | Add them to the group in `/admin/` |

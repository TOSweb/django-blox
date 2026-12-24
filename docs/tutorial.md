# Build your first app

You will build a small shop office: customers, products, and orders with several
items on each order. It takes about 30 minutes, and you write no HTML.

![The finished order list](images/orders.png)

**Before you start**, do steps 1 to 4 of
[Installation](../README.md#installation) in the README. This guide uses the
same names: a project called `shop` with an app called `catalog`. Then set
where people land after login, in `settings.py`:

```python
LOGIN_REDIRECT_URL = 'order_list'
```

Every code block starts with the name of the file it goes in. When a file
appears again, add the new code below what is already there.

## How Blox works

One table in your database usually needs five screens:

| Screen | You write a class from | What it shows |
|---|---|---|
| List | `BloxListView` | All records, with search and filters |
| Detail | `BloxDetailView` | One record |
| Create | `BloxCreateView` | An empty form |
| Edit | `BloxUpdateView` | The form, filled in |
| Delete | `BloxDeleteView` | "Are you sure?" |

You write each screen as a small class in `screens.py`, give it a URL in
`urls.py`, and add the list to the sidebar in `nav.py`.

Extra abilities, such as login, search and filters, are separate classes. You
put them **before** the view class:

```python
class OrderList(BloxAccess, BloxSearch, BloxFilters, BloxListView):
#               login       search box  filter bar   the screen itself
```

## Step 1: The models

These are ordinary Django models. Nothing here is special to Blox.

```python
# catalog/models.py
from django.db import models
from django.utils import timezone


class Customer(models.Model):
    name = models.CharField(max_length=100)
    phone = models.CharField(max_length=20, blank=True)
    city = models.CharField(max_length=60, blank=True)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name


class Product(models.Model):
    name = models.CharField(max_length=100)
    price = models.DecimalField(max_digits=10, decimal_places=2)
    in_stock = models.BooleanField(default=True)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name


class Order(models.Model):
    class Status(models.TextChoices):
        NEW = "new", "New"
        APPROVED = "approved", "Approved"
        DELIVERED = "delivered", "Delivered"

    customer = models.ForeignKey(Customer, on_delete=models.PROTECT, related_name="orders")
    order_date = models.DateField(default=timezone.localdate)
    delivery_date = models.DateField(null=True, blank=True)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.NEW)
    notes = models.TextField(blank=True)

    class Meta:
        ordering = ["-order_date", "-id"]

    def __str__(self):
        return f"Order {self.pk}"


class OrderLine(models.Model):
    order = models.ForeignKey(Order, on_delete=models.CASCADE, related_name="lines")
    product = models.ForeignKey(Product, on_delete=models.PROTECT)
    quantity = models.PositiveIntegerField(default=1)
    price = models.DecimalField(max_digits=10, decimal_places=2)

    def __str__(self):
        return f"{self.quantity} x {self.product}"
```

Give each model a good `__str__`. Blox uses it as the page title and in links.

## Step 2: The product screens

Start with the simplest one. Make a new file, `screens.py`:

```python
# catalog/screens.py
from bcore.numbers import format_number
from bcore.views import (
    BloxAccess, BloxActions, BloxCreateView, BloxDeleteView, BloxDetailView,
    BloxFilters, BloxInline, BloxInlines, BloxListView, BloxLookup,
    BloxSearch, BloxUpdateView,
)

from .models import Customer, Order, OrderLine, Product


# ---------------------------------------------------------------- Products

class ProductList(BloxAccess, BloxSearch, BloxFilters, BloxListView):
    model = Product
    open_to_all = True
    columns = ["name", "price", "in_stock"]
    search_fields = ["name"]
    filters = ["in_stock", "price"]
    create_url_name = "product_new"
    update_url_name = "product_edit"
    delete_url_name = "product_delete"


class ProductCreate(BloxAccess, BloxCreateView):
    model = Product
    open_to_all = True
    form_fields = ["name", "price", "in_stock"]
    success_url_name = "product_list"


class ProductUpdate(BloxAccess, BloxUpdateView):
    model = Product
    open_to_all = True
    form_fields = ["name", "price", "in_stock"]
    success_url_name = "product_list"


class ProductDelete(BloxAccess, BloxDeleteView):
    model = Product
    open_to_all = True
    success_url_name = "product_list"
```

What each line does:

| You write | You get |
|---|---|
| `columns` | The columns of the table, in this order |
| `search_fields` | A search box that looks in these fields |
| `filters` | A filter for each field. Blox picks the control: Yes / No for `in_stock`, Min and Max for `price` |
| `create_url_name` | A **New** button. Leave it out and there is no button |
| `update_url_name`, `delete_url_name` | **Edit** and **Delete** on each row |
| `form_fields` | The fields on the form, in this order |
| `success_url_name` | Where to go after saving |
| `open_to_all = True` | Everyone who is logged in may open it |

> **`columns` or `form_fields`?** Lists and detail pages use `columns`. Create
> and edit forms use `form_fields`. Plain Django's `fields` does nothing here.

## Step 3: The customer screens

The customer page has tabs: the details, and all orders of that customer.

```python
# catalog/screens.py

# --------------------------------------------------------------- Customers

class CustomerList(BloxAccess, BloxSearch, BloxListView):
    model = Customer
    open_to_all = True
    columns = ["name", "phone", "city"]
    search_fields = ["name", "phone", "city"]
    row_click = "view"
    create_url_name = "customer_new"
    detail_url_name = "customer_detail"
    update_url_name = "customer_edit"
    delete_url_name = "customer_delete"


class CustomerDetail(BloxAccess, BloxDetailView):
    model = Customer
    open_to_all = True
    columns = ["name", "phone", "city"]
    update_url_name = "customer_edit"
    delete_url_name = "customer_delete"
    tabs = [
        {"key": "orders", "label": "Orders", "screen": "OrderList",
         "via": "customer", "count": True},
    ]


class CustomerCreate(BloxAccess, BloxCreateView):
    model = Customer
    open_to_all = True
    form_fields = ["name", "phone", "city"]
    success_url_name = "customer_list"


class CustomerUpdate(BloxAccess, BloxUpdateView):
    model = Customer
    open_to_all = True
    form_fields = ["name", "phone", "city"]
    success_url_name = "customer_list"


class CustomerDelete(BloxAccess, BloxDeleteView):
    model = Customer
    open_to_all = True
    success_url_name = "customer_list"
```

- `row_click = "view"` opens the customer when you click a row. Without it, a
  click opens the edit form.
- `tabs` shows another list inside this page. `screen` is the list to show, and
  `via` is the field on that list's model that points back to this record. The
  tab is the real order list, so search, filters and its New button work there.

![A customer with an Orders tab](images/customer.png)

## Step 4: The order list

```python
# catalog/screens.py

# ------------------------------------------------------------------ Orders

class CustomerLookup(BloxLookup):
    model = Customer
    open_to_all = True
    url_name = "customer_lookup"
    search_fields = ["name", "phone"]
    create_fields = ["name", "phone"]


class ProductLookup(BloxLookup):
    model = Product
    open_to_all = True
    url_name = "product_lookup"
    search_fields = ["name"]


class OrderList(BloxAccess, BloxSearch, BloxFilters, BloxListView):
    model = Order
    open_to_all = True
    columns = ["id", "customer", "order_date", "delivery_date", "status"]
    column_labels = {"id": "Order"}
    search_fields = ["customer__name", "notes"]
    filters = ["customer", "status", "order_date"]
    lookups = {"customer": CustomerLookup}
    badges = {"status": {
        Order.Status.NEW: 6,          # amber
        Order.Status.APPROVED: 0,     # blue
        Order.Status.DELIVERED: 1,    # green
    }}
    card_title = "customer"
    calendar_start = "delivery_date"
    row_click = "view"
    create_url_name = "order_new"
    detail_url_name = "order_detail"
    update_url_name = "order_edit"
    delete_url_name = "order_delete"
```

- **A lookup** is a dropdown you can type in. A normal dropdown puts every
  customer in the page, which gets slow with thousands. A lookup asks the
  server for a few matches as you type. `create_fields` adds a **+** button to
  add a missing customer without leaving the form.
- **`search_fields`** can follow links between tables. `customer__name` means
  "the name of the order's customer".
- **`badges`** draws a value as a coloured pill. The numbers are colours, from
  0 to 7.
- **`calendar_start`** adds a **Calendar** tab next to the table.
- **`card_title`** is the heading of each card. On a phone, the table turns into
  cards by itself.

The Calendar tab:

![The orders in a calendar](images/calendar.png)

The same list on a phone:

![The order list on a phone](images/phone.png)

## Step 5: The order form, with items

An order has several items. They are edited in the same form, as rows you can
add and remove.

```python
# catalog/screens.py

class OrderLineInline(BloxInline):
    model = OrderLine
    label = "Items"
    fields = ["product", "quantity", "price"]
    lookups = {"product": ProductLookup}
    min_num = 1
    min_num_message = "Add at least one item."


class OrderCreate(BloxInlines, BloxAccess, BloxCreateView):
    model = Order
    open_to_all = True
    form_fields = ["customer", "order_date", "delivery_date", "notes"]
    lookups = {"customer": {"lookup": CustomerLookup, "create": True}}
    inlines = [OrderLineInline]
    prefill_fields = ["customer"]
    success_url_name = "order_detail"
    success_url_pk = True


class OrderUpdate(BloxInlines, BloxAccess, BloxUpdateView):
    model = Order
    open_to_all = True
    form_fields = ["customer", "order_date", "delivery_date", "notes"]
    lookups = {"customer": {"lookup": CustomerLookup, "create": True}}
    inlines = [OrderLineInline]
    success_url_name = "order_detail"
    success_url_pk = True
```

- **`BloxInline`** describes the rows. Here the setting is `fields`, not
  `form_fields`.
- **`BloxInlines`** goes **first**, before `BloxAccess`. It checks the rows
  before the order is saved.
- **`min_num = 1`** refuses an order with no items.
- **`prefill_fields`** lets a link fill in the customer. That is how the New
  button inside a customer's Orders tab already knows the customer.
- **`success_url_pk = True`** opens the saved order, not a list.
- `status` is not on the form. It changes with a button, in the next step.

![The order form with item rows](images/order-form.png)

## Step 6: The order page, with buttons

```python
# catalog/screens.py

class OrderDetail(BloxActions, BloxAccess, BloxDetailView):
    model = Order
    open_to_all = True
    columns = ["customer", "order_date", "delivery_date", "status", "notes"]
    badges = OrderList.badges
    update_url_name = "order_edit"
    delete_url_name = "order_delete"
    prefetch_related = ["lines__product"]
    object_actions = [
        {"key": "approve", "label": "Approve", "icon": "check", "style": "good",
         "set": {"status": Order.Status.APPROVED},
         "when": {"status": Order.Status.NEW}},
        {"key": "deliver", "label": "Mark delivered", "icon": "check",
         "set": {"status": Order.Status.DELIVERED},
         "when": {"status": Order.Status.APPROVED},
         "confirm": "Has the customer received everything?"},
    ]

    def get_panels(self, order):
        return [{
            "label": "Items",
            "headers": ["Product", "Quantity", "Price", "Total"],
            "rows": [
                [line.product, line.quantity, format_number(line.price),
                 format_number(line.quantity * line.price)]
                for line in order.lines.all()
            ],
            "empty": "No items on this order.",
        }]


class OrderDelete(BloxAccess, BloxDeleteView):
    model = Order
    open_to_all = True
    success_url_name = "order_list"
```

- **`object_actions`** are buttons that change the record. `set` is what the
  button writes. `when` is when the button shows: **Approve** is only there
  while the order is new.
- **`get_panels`** adds read-only tables under the details.
- **`prefetch_related`** loads all the items in one go. Without it, the page
  asks the database once for every item.

![An order with an Approve button](images/order.png)

## Step 7: The sidebar

```python
# catalog/nav.py
from bcore.nav import BloxNav, Item

from . import screens


class AppNav(BloxNav):
    heading = "Shop"
    items = [
        Item(screens.OrderList, "Orders", icon="cart", tint=0),
        Item(screens.CustomerList, "Customers", icon="users", tint=1),
        Item(screens.ProductList, "Products", icon="box", tint=6),
    ]
```

You name the screen, not its address. Blox finds the URL, and hides the entry
from people who may not open that screen.

## Step 8: The URLs

```python
# shop/urls.py
from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.contrib.auth.views import LogoutView
from django.urls import path

from bcore.views import BloxLoginView
from catalog import screens

urlpatterns = [
    path('admin/', admin.site.urls),
    path('login/', BloxLoginView.as_view(), name='login'),
    path('logout/', LogoutView.as_view(), name='logout'),

    path('', screens.OrderList.as_view(), name='order_list'),
    path('orders/new/', screens.OrderCreate.as_view(), name='order_new'),
    path('orders/<int:pk>/', screens.OrderDetail.as_view(), name='order_detail'),
    path('orders/<int:pk>/edit/', screens.OrderUpdate.as_view(), name='order_edit'),
    path('orders/<int:pk>/delete/', screens.OrderDelete.as_view(), name='order_delete'),

    path('customers/', screens.CustomerList.as_view(), name='customer_list'),
    path('customers/new/', screens.CustomerCreate.as_view(), name='customer_new'),
    path('customers/<int:pk>/', screens.CustomerDetail.as_view(), name='customer_detail'),
    path('customers/<int:pk>/edit/', screens.CustomerUpdate.as_view(), name='customer_edit'),
    path('customers/<int:pk>/delete/', screens.CustomerDelete.as_view(), name='customer_delete'),

    path('products/', screens.ProductList.as_view(), name='product_list'),
    path('products/new/', screens.ProductCreate.as_view(), name='product_new'),
    path('products/<int:pk>/edit/', screens.ProductUpdate.as_view(), name='product_edit'),
    path('products/<int:pk>/delete/', screens.ProductDelete.as_view(), name='product_delete'),

    # The type-to-search dropdowns ask these for matches.
    path('lookup/customer/', screens.CustomerLookup.as_view(), name='customer_lookup'),
    path('lookup/product/', screens.ProductLookup.as_view(), name='product_lookup'),
]

if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
```

## Step 9: Run it

```bash
python manage.py makemigrations catalog
python manage.py migrate
python manage.py createsuperuser
python manage.py check
python manage.py runserver
```

`check` should say **no issues**. If it does not, read the message: it names the
screen, the line and the fix.

Open http://127.0.0.1:8000/ and log in. Add a product, then an order. Click
**+** next to Customer to add one while you are in the order form.

## Step 10: Decide who can do what

So far everyone who is logged in can do everything. Say only the **Office**
group may delete orders. Change `OrderDelete`:

```python
class OrderDelete(BloxAccess, BloxDeleteView):
    model = Order
    allow_groups = ["Office"]          # in place of open_to_all
    success_url_name = "order_list"
```

Then hide the Delete button from everyone else, on the list and on the detail
page:

```python
    action_groups = {"delete": ["Office"]}
```

The first one is the real lock. The second only stops people seeing a button
they cannot use. Make the group and put people in it at `/admin/`. A superuser
can always do everything.

## Where to go next

- [Recipes](recipes.md): short answers to "how do I…"
- [Reference](reference.md): every setting of every screen
- [README](../README.md#add-the-phone-app-bpwa): make the site installable on a
  phone, and send notifications

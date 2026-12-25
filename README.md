<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/TOSweb/django-blox/main/docs/images/logo-dark.svg">
    <img src="https://raw.githubusercontent.com/TOSweb/django-blox/main/docs/images/logo.svg" alt="django-blox" width="460">
  </picture>
</p>

# django-blox

Ready-made screens for your Django models. You declare a list, detail, create,
edit or delete screen as a small class. Blox draws the page, with the sidebar,
the theme, search, and a phone layout. You write no templates.

```python
class ProductList(BloxAccess, BloxListView):
    model = Product
    open_to_all = True          # everyone who is logged in
    columns = ["name", "price"]
```

The package has three Django apps:

| App | What it does | Needed? |
|---|---|---|
| `bcore` | The screens, sidebar, theme and login page | Yes |
| `brich` | A rich text field | Optional |
| `bpwa` | Install the site on a phone, offline page, push notifications | Optional |

![An order list made with Blox](https://raw.githubusercontent.com/TOSweb/django-blox/main/docs/images/orders.png)

## Guides

- **[Build your first app](https://github.com/TOSweb/django-blox/blob/main/docs/tutorial.md)**: a small shop, step by step
- **[Recipes](https://github.com/TOSweb/django-blox/blob/main/docs/recipes.md)**: short answers to "how do I…"
- **[Reference](https://github.com/TOSweb/django-blox/blob/main/docs/reference.md)**: every setting of every screen

## Requirements

Python 3.12 or newer and Django 5.2 or newer.

## Installation

```bash
pip install django-blox
```

The steps below use a project called `shop` with an app called `catalog`. Use
your own names, and add each piece next to what you already have.

### 1. Add the app

In `settings.py`:

```python
INSTALLED_APPS = [
    # ... your apps ...
    'bcore',
]
```

### 2. Add the context processors

In `settings.py`, inside `TEMPLATES` → `OPTIONS` → `context_processors`, add:

```python
'bcore.context.nav',
'bcore.context.theme',
'bcore.context.includes',
```

Without these there is no error. The pages just show with no sidebar and no
colours.

### 3. Add the middleware

In `settings.py`, at the end of `MIDDLEWARE`:

```python
'bcore.history.HistoryMiddleware',
```

It records who made each change when you track a field's history.

### 4. Add the settings

At the bottom of `settings.py`:

```python
BLOX_APP_NAME = 'Shop'                  # name in the top bar
BLOX_NAV_CLASS = 'catalog.nav.AppNav'   # your sidebar, made in step 6

LOGIN_URL = '/login/'
LOGIN_REDIRECT_URL = 'product_list'     # where people land after login
LOGOUT_REDIRECT_URL = '/login/'

MEDIA_URL = 'media/'                    # uploaded logo and files
MEDIA_ROOT = BASE_DIR / 'media'
```

### 5. Make the screens

`catalog/models.py`:

```python
from django.db import models


class Product(models.Model):
    name = models.CharField(max_length=100)
    price = models.DecimalField(max_digits=10, decimal_places=2)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name
```

`catalog/screens.py` (a new file):

```python
from bcore.views import (BloxAccess, BloxCreateView, BloxDeleteView,
                         BloxDetailView, BloxListView, BloxUpdateView)

from .models import Product


class ProductList(BloxAccess, BloxListView):
    model = Product
    open_to_all = True
    columns = ["name", "price"]
    create_url_name = "product_new"
    detail_url_name = "product_detail"
    update_url_name = "product_edit"
    delete_url_name = "product_delete"


class ProductDetail(BloxAccess, BloxDetailView):
    model = Product
    open_to_all = True
    columns = ["name", "price"]
    update_url_name = "product_edit"
    delete_url_name = "product_delete"


class ProductCreate(BloxAccess, BloxCreateView):
    model = Product
    open_to_all = True
    form_fields = ["name", "price"]
    success_url_name = "product_list"


class ProductUpdate(BloxAccess, BloxUpdateView):
    model = Product
    open_to_all = True
    form_fields = ["name", "price"]
    success_url_name = "product_list"


class ProductDelete(BloxAccess, BloxDeleteView):
    model = Product
    open_to_all = True
    success_url_name = "product_list"
```

`BloxAccess` makes people log in first. `open_to_all = True` lets in everyone
who is logged in. To let in only some groups, write
`allow_groups = ["Office"]` in its place.

### 6. Make the sidebar

`catalog/nav.py` (a new file):

```python
from bcore.nav import BloxNav, Item

from . import screens


class AppNav(BloxNav):
    heading = "Shop"
    items = [
        Item(screens.ProductList, "Products", icon="box"),
    ]
```

### 7. Add the URLs

In your project's `urls.py`:

```python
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

    path('products/', screens.ProductList.as_view(), name='product_list'),
    path('products/new/', screens.ProductCreate.as_view(), name='product_new'),
    path('products/<int:pk>/', screens.ProductDetail.as_view(), name='product_detail'),
    path('products/<int:pk>/edit/', screens.ProductUpdate.as_view(), name='product_edit'),
    path('products/<int:pk>/delete/', screens.ProductDelete.as_view(), name='product_delete'),
]

if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
```

Each `name=` must match the `*_url_name` in the screens. If one does not,
`manage.py check` tells you which.

### 8. Run it

```bash
python manage.py makemigrations catalog
python manage.py migrate
python manage.py createsuperuser
python manage.py check
python manage.py runserver
```

Open http://127.0.0.1:8000/products/ and log in. Read what `check` prints: it
reports mistakes that would otherwise show no error.

To change the colours or upload your logo, open `/admin/` and add a **Theme**.

## Add the rich text field (`brich`)

```python
INSTALLED_APPS = [
    # ...
    'brich',
]
```

Then use it in any model. The editor appears on every form that has the field,
in the Django admin too.

```python
from brich.fields import RichTextField


class Article(models.Model):
    body = RichTextField()
```

`brich` stores the HTML as typed and does not clean it. If people you do not
trust can write it, clean it before you show it with `|safe`.

`brich` also works without `bcore`.

## Add the phone app (`bpwa`)

**1.** In `settings.py`, add the app and its context processor:

```python
INSTALLED_APPS = [
    # ...
    'bpwa',
]
```

```python
'bpwa.context.pwa',     # in context_processors, after the bcore ones
```

**2.** At the bottom of `settings.py`:

```python
BPWA_NAME = 'Shop'
BPWA_SHORT_NAME = 'Shop'                # under the icon, about 12 letters
BPWA_BASE_TEMPLATE = 'blox/base.html'

BLOX_HEAD_INCLUDES = ['bpwa/head.html']
BLOX_TOPBAR_INCLUDES = ['bpwa/bell.html']      # the bell, with new notifications
BLOX_BODY_INCLUDES = ['bpwa/install.html', 'bpwa/subscribe.html', 'bpwa/device.html']

STATICFILES_DIRS = [BASE_DIR / 'static']
STATIC_ROOT = BASE_DIR / 'staticfiles'
```

**3.** In `urls.py`, import `include` from `django.urls` and add this line. It
must be at the root of the site:

```python
path('', include('bpwa.urls')),
```

It adds `/manifest.webmanifest`, `/sw.js`, `/offline/`, `/push/...`,
`/notifications/` and `/settings/`.

**4.** Make the icons and the tables:

```bash
mkdir static
python manage.py bpwa_icons
python manage.py migrate
```

Phones offer to install the site only over HTTPS. `localhost` works too.

### Push notifications

Until you set keys, notifications are printed in the `runserver` output. To
send real ones, run:

```bash
python manage.py bpwa_vapid
```

It prints a `BPWA_PUSH` block for `settings.py` and a `VAPID_PRIVATE_KEY` line
for your `.env` file. Keep `.env` out of git. Full guide:
[VAPID.md](https://github.com/TOSweb/django-blox/blob/main/VAPID.md).

## All settings

Everything here is optional.

### bcore

| Setting | Default | What it does |
|---|---|---|
| `BLOX_APP_NAME` | `'Blox'` | Name in the top bar when no logo is uploaded |
| `BLOX_NAV_CLASS` | none | Path to your sidebar class |
| `BLOX_LOGOUT_URL_NAME` | `'logout'` | URL name the sign-out button uses |
| `BLOX_HEAD_INCLUDES` | `[]` | Templates added to every page's `<head>` |
| `BLOX_TOPBAR_INCLUDES` | `[]` | Templates added to the top bar, before Sign out |
| `BLOX_BODY_INCLUDES` | `[]` | Templates added at the end of every page |
| `BLOX_NUMBER_GROUPING` | `'western'` | `'western'` is 32,555,895. `'indian'` is 3,25,55,895 |
| `BLOX_CURRENCY` | `''` | Symbol shown before money |
| `BLOX_EXPORT_MAX_ROWS` | `50000` | Most rows in one export |
| `BLOX_IMPORT_MAX_ROWS` | `5000` | Most rows in one import |
| `BLOX_IMPORT_MAX_BYTES` | 5 MB | Largest file to import |
| `BLOX_HISTORY_MONTHS` | `18` | `manage.py blox_prune_history` deletes older history. `0` keeps it all |
| `BLOX_LOOKUP_WARN_AT` | `100` | `check` warns when a dropdown would list more rows than this |
| `BLOX_INDEX_WARN_AT` | `10000` | `check` warns when a table bigger than this is sorted without an index |

Lists export and import CSV. For Excel files too, run `pip install openpyxl`.

### brich

| Setting | Default | What it does |
|---|---|---|
| `BRICH_CONFIG` | `{}` | [HugeRTE options](https://hugerte.org/docs/hugerte/1/) for every editor, such as `{"height": 600}` |

### bpwa

| Setting | Default | What it does |
|---|---|---|
| `BPWA_NAME` | `'Blox'` | Full name of the app |
| `BPWA_SHORT_NAME` | first 12 letters of the name | Name under the icon |
| `BPWA_DESCRIPTION` | `''` | Text in the install window |
| `BPWA_START_URL` | `'/'` | Page the app opens on |
| `BPWA_SCOPE` | `'/'` | Part of the site the app covers |
| `BPWA_DISPLAY` | `'standalone'` | `fullscreen`, `standalone`, `minimal-ui` or `browser` |
| `BPWA_ORIENTATION` | none | Lock the screen, such as `'portrait'` |
| `BPWA_ICONS` | the `bpwa_icons` files | Your own icon list |
| `BPWA_THEME_COLOR`, `BPWA_THEME_COLOR_DARK` | from the Theme | Address bar colour |
| `BPWA_BACKGROUND_COLOR` | from the Theme | Colour of the opening screen |
| `BPWA_PRECACHE` | `[]` | Static files to save for offline use |
| `BPWA_OFFLINE_TEMPLATE` | `'bpwa/offline.html'` | Page shown with no connection |
| `BPWA_BASE_TEMPLATE` | `'bpwa/base.html'` | Template the `/settings/` page extends |
| `BPWA_INSTALL_PROMPT` | `True` | Show the "install" card |
| `BPWA_PUSH_PROMPT` | `True` | Show the "turn on notifications" card |
| `BPWA_PUSH` | prints to the console | How notifications are sent |
| `BPWA_NOTIFICATION_DAYS` | `30` | Days a notification stays on a user's page. `0` keeps it |

## Upgrade

```bash
pip install --upgrade django-blox
python manage.py migrate
python manage.py check
```

## Contributing

`main` takes changes by pull request only. Fork the repo, make a branch, run
the tests, and open a pull request:

```bash
pip install -r requirements.txt
python -m django test tests --settings=tests.settings
```

## Licence

[MIT](https://github.com/TOSweb/django-blox/blob/main/LICENSE). The bundled
font and editor keep their own licences, listed in
[NOTICE.md](https://github.com/TOSweb/django-blox/blob/main/NOTICE.md).

django-blox is a separate project. It is not made or endorsed by the Django
Software Foundation.

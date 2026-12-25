# Reference

Every setting of every screen. New to Blox? Start with
[Build your first app](tutorial.md). For short examples, see
[Recipes](recipes.md).

A setting is a line in your class. If you leave it out, you get the default. If
you spell it wrong, Django does not complain, so run `python manage.py check`
after a change: it finds most spelling mistakes.

**Screens**: [List](#bloxlistview) · [Detail](#bloxdetailview) ·
[Create and edit](#bloxcreateview-and-bloxupdateview) ·
[Delete](#bloxdeleteview)

**Add before the view class**: [BloxAccess](#bloxaccess) ·
[BloxSearch](#bloxsearch) · [BloxFilters](#bloxfilters) ·
[BloxInlines](#bloxinlines-and-bloxinline) · [BloxActions](#bloxactions) ·
[BloxRelated](#bloxrelated) · [BloxScope](#bloxscope)

**Other**: [BloxLookup](#bloxlookup) · [Sidebar](#sidebar) ·
[Who sees which rows](#who-sees-which-rows) ·
[Field permissions and history](#field-permissions-and-history) ·
[Notifications](#bloxnotification) · [Commands](#commands) ·
[Checks](#checks)

## Rules to remember

1. Extra classes go **before** the view class:
   `class OrderList(BloxAccess, BloxSearch, BloxListView)`.
2. `BloxInlines` and `BloxNotify` go first of all.
3. Lists and detail pages use `columns`. Forms use `form_fields`. Inline rows
   use `fields`.
4. When you write your own `get_queryset`, start from
   `super().get_queryset()`. Without it you lose the search, the filters and the
   rules about who may see what.

## BloxListView

A table on a computer, cards on a phone.

| Setting | Default | What it does |
|---|---|---|
| `model` | required | The model to list |
| `columns` | all fields | Columns to show, in order. Can also be a property or a number added with `annotate`. An empty value (`None`) shows as — |
| `column_labels` | `{}` | Your own column titles: `{"id": "Order"}` |
| `title` | model's plural name | The heading |
| `ordering` | the model's | Row order, such as `["-id"]` |
| `order_buckets` | `{}` | Values that come first: `{"status": ["new"]}` |
| `sortable` | all field columns | Columns people can sort by. `()` turns sorting off |
| `paginate_by` | `25` | Rows on a page |
| `page_sizes` | `(25, 50, 100)` | Choices in the Rows menu |
| `badges` | `{}` | Coloured pills: `{"status": {"new": 6}}`. Colours: 0 blue, 1 green, 2 orange, 3 purple, 4 red, 5 teal, 6 amber, 7 grey |
| `prefetch_related` | `()` | Linked rows to load in one go |

**Buttons**

| Setting | Default | What it does |
|---|---|---|
| `create_url_name` | none | URL name for the New button |
| `create_label` | `"New"` | Text on that button |
| `detail_url_name` | none | Adds View |
| `update_url_name` | none | Adds Edit |
| `delete_url_name` | none | Adds Delete |
| `row_click` | `"edit"` | What a click on the row opens: `"view"`, `"edit"`, or `None` for nothing |
| `action_groups` | `{}` | Groups that see a button. Keys: `view`, `edit`, `delete`, `create`, `import`, `export` |
| `extra_row_actions` | `()` | Your own buttons on each row. [Example](recipes.md#add-your-own-button-to-each-row) |
| `links` | `()` | Buttons above the title. [Example](recipes.md#link-lists-that-belong-together) |

**Cards**

| Setting | Default | What it does |
|---|---|---|
| `list_style` | `"auto"` | `"auto"`, `"table"` (always a table) or `"cards"` (always cards) |
| `card_title` | first column | The card's heading |
| `card_value` | next column | The line under the heading |
| `card_slot_left`, `card_slot_right` | next columns | The first two rows of the card |
| `card_icon` | the title's initials | An emoji or text for every card |

**Many rows at once**

| Setting | Default | What it does |
|---|---|---|
| `bulk_actions` | `()` | Buttons for ticked rows. Name a button of the detail page by its `key` |
| `bulk_delete` | `False` | Delete ticked rows |
| `bulk_max` | `500` | Most rows at one time |
| `importable` | `False` | Adds Import |
| `import_key` | none | A unique field. A row with a known value updates that record. It need not be unique when the create screen has `did_you_mean` |
| `export_formats` | `("csv", "xlsx")` | Choices in the Export menu. `()` removes it |

**Calendar**

| Setting | Default | What it does |
|---|---|---|
| `calendar_start` | none | A date field. Adds the Calendar tab |
| `calendar_end` | none | The date a record ends. It then spans several days |

## BloxDetailView

One record. It also takes these from the list: `columns`, `column_labels`,
`badges`, `update_url_name`, `delete_url_name`, `action_groups`,
`extra_row_actions` and `prefetch_related`.

| Setting | Default | What it does |
|---|---|---|
| `tabs` | `()` | Lists shown inside the page |
| `edit_in_place` | `False` | Edit opens the form on this page |
| `panel_per_page` | `20` | Rows on a page, for a panel with `page_param` |

**A tab**: `{"key": "orders", "label": "Orders", "screen": "OrderList", "via": "customer"}`

| Key | Needed | What it is |
|---|---|---|
| `key` | yes | The name in the address, `?tab=orders` |
| `label` | yes | The text on the tab |
| `screen` | yes | The list class, or its name in quotes |
| `via` | yes | The field on that list's model that points to this record |
| `count` | no | `True` shows how many |

**`get_panels(self, obj)`** returns read-only tables, as a list of
`{"label": ..., "headers": [...], "rows": [[...], ...]}`.

| Key | Needed | What it is |
|---|---|---|
| `label`, `headers`, `rows` | yes | The title, the column titles and the rows |
| `empty` | no | Text when there are no rows |
| `style` | no | `"cards"` draws each row as a card |
| `page_param` | no | A name such as `"items"`. Splits a long table into pages |

## BloxCreateView and BloxUpdateView

| Setting | Default | What it does |
|---|---|---|
| `model` | required | The model |
| `form_fields` | all fields | Fields on the form, in order |
| `success_url_name` | none | URL name to go to after saving. Set it |
| `success_url_pk` | `False` | `True` when that URL needs the record's number |
| `title`, `subtitle`, `submit_label` | from the model | The texts on the page |
| `form_sections` | `()` | Groups of fields: `{"label", "fields", "collapsed", "help"}` |
| `full_width_fields` | text areas | Fields that take the whole row |
| `lookups` | `{}` | Type-to-search dropdowns: `{"customer": CustomerLookup}` |
| `suggests` | `{}` | Suggestions for a text field |
| `prefill_fields` | `()` | Fields a link may fill in: `/orders/new/?customer=4` |
| `prefill_user` | `{}` | Fill in the person who is logged in, on create |
| `readonly` | `()` | Fields shown but locked |
| `field_choices` | `{}` | The only values offered: `{"status": ["new"]}` |
| `form_class` | none | Your own Django form. `form_fields` is then not used |
| `form_links` | `()` | Links to other pages of this record. Edit form only |
| `scope_relations` | `{}` | Limits what a person may choose. See [BloxScope](#bloxscope) |
| `relation_filters` | `{}` | Limits a dropdown by a value in the address |

**Your own code**

| Method | When it runs |
|---|---|
| `validate(self, form)` | While checking the form. Use `form.add_error("field", "text")` |
| `before_save(self, form)` | Just before saving. Change `form.instance` |
| `after_save(self, obj, created)` | After saving. `created` is `True` for a new record |

## BloxDeleteView

| Setting | Default | What it does |
|---|---|---|
| `model` | required | The model |
| `success_url_name` | none | URL name to go to after deleting |

Your own code: `before_delete(self, obj)` and `after_delete(self, pk)`. If other
records still use this one through `on_delete=PROTECT`, the page says which
ones, and nothing is deleted.

## BloxAccess

Who may open the screen. Without it, anyone can, even without logging in.

| Setting | Default | What it does |
|---|---|---|
| `open_to_all` | `False` | `True` says every logged-in person may open it, on purpose |
| `allow_groups` | `()` | Only people in one of these groups |
| `permission_required` | `()` | Django permissions, such as `"catalog.view_order"`. All are needed |
| `staff_only` | `False` | Only people marked as staff |
| `login_required` | `True` | `False` opens the screen to everyone |

A superuser can open everything.

## BloxSearch

| Setting | Default | What it does |
|---|---|---|
| `search_fields` | `()` | Fields to look in. `customer__name` follows a link |
| `search_placeholder` | "Search …" | Text in the empty box |
| `search_param` | `"q"` | Its name in the address |

## BloxFilters

| Setting | Default | What it does |
|---|---|---|
| `filters` | `()` | Fields to filter by. `customer__city` follows a link |
| `lookups` | `{}` | Type-to-search dropdowns for links to other models |
| `filter_defaults` | `{}` | The filter the list opens with |
| `filter_styles` | `{}` | `{"order_date": "strip"}` draws a row of days |
| `virtual_filters` | `{}` | A filter your own `get_queryset` uses |
| `week_starts_on` | `0` | `0` is Monday, `6` is Sunday |

The control follows the field: a dropdown for choices and links, Yes / No, a
"contains" box for text, Min and Max for numbers, Today / This week / This month
/ Custom for dates, and Has a file / No file.

## BloxInlines and BloxInline

`BloxInlines` goes on the screen and `BloxInline` describes the rows.

| Setting on the screen | Default | What it does |
|---|---|---|
| `inlines` | `()` | Your `BloxInline` classes |
| `inlines_submit` | `"Save"` | Button text when the rows are on a detail page |

| Setting on `BloxInline` | Default | What it does |
|---|---|---|
| `model` | required | The model of the rows |
| `fields` | all fields | Fields in each row |
| `label` | model's plural name | The heading |
| `extra` | `1` | Empty rows to start with |
| `min_num` | `0` | Rows that must be filled in |
| `min_num_message` | from the label | What to say when there are too few |
| `max_num` | none | Most rows |
| `can_delete` | `True` | People may remove rows |
| `can_add` | `True` | People may add rows |
| `readonly` | `()` | Fields shown but locked |
| `lookups`, `suggests` | `{}` | The same as on a form |
| `fk_name` | found for you | Needed when the row's model has two links to the parent |

`get_inline_initial(self, inline)` on the screen fills in the first rows. It
returns a list of dicts.

## BloxActions

Buttons on a detail page that change the record, listed in `object_actions`.

| Key | Needed | What it is |
|---|---|---|
| `key` | yes | A short name |
| `label` | yes | The text on the button |
| `set` | no | What to write: `{"status": "approved"}` |
| `when` | no | When to show it: `{"status": "new"}` |
| `groups` | no | Groups that may press it |
| `confirm` | no | A question to ask first |
| `icon` | no | `check`, `cross` or `undo` |
| `style` | no | `good` is green, `bad` is red |
| `notify` | no | A notification to send |

For more than setting a value, write
`after_object_action(self, spec, obj)` on the screen. `spec["key"]` says which
button it was.

## BloxRelated

Links to lists that belong to this record, listed in `related`.

| Key | Needed | What it is |
|---|---|---|
| `label` | yes | The text |
| `url_name` | yes | The list to open |
| `param` | yes | The filter on that list to fill in with this record |
| `create_url_name` | no | Adds a **+** link |
| `count` | no | The `related_name` to count, such as `"orders"` |

## BloxLookup

A dropdown you type in. Each lookup needs its own line in `urls.py`.

| Setting | Default | What it does |
|---|---|---|
| `model` | required | The model to search |
| `url_name` | required | The `name=` of its URL |
| `search_fields` | `()` | Fields to look in |
| `label_field` | `str(obj)` | The field to show |
| `label_fields` | `()` | Several fields, joined. Use it when names repeat |
| `ordering` | the model's | Order of the results |
| `open_to_all`, `allow_groups` | | The same as on a screen |
| `create_fields` | `()` | Fields in the **+** window |
| `create_groups` | everyone | Groups that may use **+** |
| `update_url_name` | none | The edit screen the pencil opens |
| `extra_fields` | `{}` | Extra values to send with each result |
| `unique_labels` | `False` | Hide repeats. Only for `suggests` |
| `did_you_mean` | `False` | Offer the closest names when nothing matches, and ask before **+** adds a near-copy. Needs `django-blox[spelling]` |
| `placeholder` | none | Text in the empty box |
| `page_size` | `20` | Results at a time |
| `min_term_length` | `2` | Letters to type before it searches |
| `scope_path`, `scope_exempt_groups` | | See [BloxScope](#bloxscope) |

On a form, use the class alone, or a dict to turn on the buttons:
`{"lookup": CustomerLookup, "create": True, "edit": True}`.

If you write your own method on a lookup, it must be a `@classmethod`:

```python
class CustomerLookup(BloxLookup):
    @classmethod
    def get_queryset(cls, term, user=None):
        return super().get_queryset(term, user).exclude(city="")
```

## Who sees which rows

Set `scope_rules` on any list, detail, edit or delete screen:

```python
scope_rules = {"Office": "all", "Sales": "created"}
```

| Rule | They see |
|---|---|
| `"all"` | every row |
| `"created"` | rows where `created_by` is them |
| `"assigned"` | rows where they are in `assigned_to` |

The fields come from `bcore.models`: `BloxCreated` has `created_by`,
`BloxAssigned` has `assigned_to`, and `BloxOwned` has both. Blox does not fill
them in for you. [See the recipe](recipes.md#let-people-see-only-their-own-records).
Someone in two groups sees the rows of both. Someone in none of them sees
nothing.

## BloxScope

The same idea when the person is further away, such as "orders of customers I
manage".

| Setting | Default | What it does |
|---|---|---|
| `scope_path` | none | The path from this model to the user: `"customer__manager"` |
| `scope_exempt_groups` | `()` | Groups that see everything |

This limits what people **see**. On a create or edit form, also limit what they
can **choose**: `scope_relations = {"customer": "manager"}`. On a lookup, set
`scope_path = "manager"`.

## The path at the top

Detail, create, edit and delete pages show where you are, and each step is a link:
`Customers › Acme › Orders › 1042 › Edit`.

Name the foreign key that leads to the parent on the detail screen:

```python
class OrderDetail(BloxDetailView):
    model = Order
    crumb_parent = "customer"
```

Blox finds the rest: the parent's detail page (the one this person may open), the
tab this record is listed in, and the sidebar entry. The edit and delete screens
use the detail screen's `crumb_parent`. A create screen does too, when the link
fills the parent in through `prefill_fields`. If a model has no detail screen,
set `crumb_parent` on its other screens.

| Setting | Default | What it does |
|---|---|---|
| `crumb_parent` | none | The foreign key to the parent. Without it the path starts at the sidebar entry |

For a path of your own, write `get_crumbs(self)` and return
`[{"label": ..., "href": ...}, ...]`, or `[]` for no path.

## Sidebar

`BLOX_NAV_CLASS` in `settings.py` names your class. It is a `BloxNav` with a
`heading` and a list of `items`.

| `Item` argument | What it does |
|---|---|
| first | The screen class |
| second | The text |
| `icon` | One of: `dot`, `grid`, `folder`, `file`, `clipboard`, `cart`, `calendar`, `users`, `user`, `badge`, `cash`, `box`, `layers`, `transfer`, `truck`, `building`, `tag`, `chart`, `clock`, `check`, `gear`. Or an emoji |
| `tint` | Icon colour, 0 to 7 |
| `group` | A heading above this entry: `group="Sales"` |
| `groups` | Only these user groups see it. For a page without `BloxAccess` |
| `url_name` | Needed when the screen has more than one URL |
| `owns` | Other screens that keep this entry lit |
| `visible` | A function that gets the request and returns `True` or `False` |
| `url` | A plain link. Use it with no screen: `Item(None, "Help", url="https://…")` |

## Field permissions and history

Both go in a file called `access.py` in your app. Blox finds it by itself.

| Call | What it does |
|---|---|
| `protect(Product, ["price"])` from `bcore.access` | Hides the field until someone is given permission |
| `track(Order, ["status"])` from `bcore.history` | Records who changed it, and when |

Run `migrate` after adding `protect`, to create the permissions. If several apply
to one person, `deny_` always wins.

## BloxNotification

In `bpwa.notify`. Put your classes in a file called `notifications.py` in your
app.

| Setting | Default | What it does |
|---|---|---|
| `title`, `body` | `""` | The text. `{obj}` is the record |
| `link` | the start page | A URL name or an address to open |
| `label` | `""` | Its name on the `/settings/` page. Without it, people cannot turn it off |
| `help_text` | `""` | One line under that name |
| `tag` | none | A new one replaces an unread one with the same tag |
| `icon` | the app's icon | Another icon |

| Method | What it returns |
|---|---|
| `recipients(self, obj)` | The users to send it to |
| `should_send(self, obj, user)` | `False` to skip this user |
| `get_context(self, obj)` | A dict with the values used in `title` and `body` |

Send it with `OrderApproved.send(obj=order)`, with `"notify"` on a button, or
with `BloxNotify` as the first class of a form screen and one of:
`notify_on_create`, `notify_on_update`, `notify_on_save`.

## Commands

| Command | What it does |
|---|---|
| `check` | Finds mistakes in your screens |
| `blox_prune_history` | Deletes history older than `BLOX_HISTORY_MONTHS`. Add `--dry-run` to only count |
| `bpwa_icons` | Draws simple app icons |
| `bpwa_vapid` | Makes the keys for push notifications |
| `bpwa_push <username>` | Sends a test notification |
| `bpwa_prune` | Cleans up old notification records. Add `--dry-run` to only count |

Run each one with `python manage.py`.

## Checks

`python manage.py check` prints these. `E` is a mistake to fix. `W` is a
warning to read.

| Code | What is wrong |
|---|---|
| `blox.E001` | A sidebar entry goes nowhere |
| `blox.E002` | A method on a lookup is not a `@classmethod` |
| `blox.E003` | `calendar_start` or `calendar_end` is not a date field |
| `blox.E004` | A screen has no `BloxAccess`, so anyone can open it |
| `blox.E005` | A class such as `BloxAccess` comes after the view class |
| `blox.E006` | A `*_url_name` does not exist in `urls.py` |
| `blox.E007` | `search_fields` names a field that does not exist |
| `blox.E008` | A tab is not set up right |
| `blox.E009` | A bulk action is not set up right |
| `blox.E010` | `edit_in_place` has no edit screen |
| `blox.E011` | `importable` has no create screen that can take a row |
| `blox.E012` | A linked field in `create_fields` has no lookup |
| `blox.E013` | The pencil's `update_url_name` is not an edit screen |
| `blox.E014` | `did_you_mean` is on but `rapidfuzz` is not installed |
| `blox.W001` | A dropdown would list a whole big table. Add a `BloxLookup` |
| `blox.W002` | A big table is sorted or filtered without an index |
| `blox.W003` | A screen does not say who may open it |
| `blox.W004` | A setting does nothing, often a spelling mistake |
| `blox.W005` | A filter or prefill names a field that does not work |
| `blox.W006` | History is on, but the middleware is missing |
| `brich.E001` | The text editor's files are missing |
| `bpwa.E001`, `bpwa.E002` | The app's URLs or start page are wrong |
| `bpwa.E003` | The push keys are missing or wrong |
| `bpwa.W…` | Something that stops the site from being installed or notified |

All project settings are listed in the [README](../README.md#all-settings).

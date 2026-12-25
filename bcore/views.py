"""Screen views.

A screen is a class with a model on it:

    class InvoiceList(BloxListView):
        model = Invoice

Everything here works from that alone.  Nothing names a model, a field or an
app -- if it did, the same class could not serve a second screen.
"""

import logging
import zlib
from decimal import Decimal
from urllib.parse import urlparse

from django import forms
from django.conf import settings
from django.contrib.auth.views import LoginView, redirect_to_login
from django.core.exceptions import ImproperlyConfigured, PermissionDenied, ValidationError
from django.core.paginator import Paginator
from django.shortcuts import redirect, render, resolve_url
from django.db import models
from django.db.models import Case, DateTimeField, F, ForeignKey, Q, Value, When
from django.forms import Textarea, inlineformset_factory, modelform_factory
from django.core.exceptions import FieldDoesNotExist
from django.db.models import ProtectedError
from django.http import Http404, JsonResponse
from django.urls import NoReverseMatch, reverse
from django.utils import timezone
from django.utils.http import urlencode

from . import __version__
from . import access
from . import history
from . import calendar as cal
from .badges import badge_class
from .numbers import format_number
from .ordering import BUCKET, bucket_case, buckets_from_values
from .filters import (
    DATE_PRESETS,
    FILE_CHOICES,
    month_days,
    number_range,
    parse_date,
    parse_month,
    url_at,
    url_blanking,
    url_with,
    RANGE_SEP,
    YES_NO,
    control_kind,
    date_filter_kwargs,
    date_label,
    date_range,
    resolve_path,
    url_without,
)
from .widgets import BloxLookupWidget, BloxMultiSelectWidget, BloxSuggestWidget
from django.views.generic import (
    CreateView,
    DeleteView,
    DetailView,
    ListView,
    TemplateView,
    UpdateView,
)

logger = logging.getLogger("bcore.views")


def user_group_names(user):
    """Group names for `user`, fetched once and remembered on the user.

    Cached the way Django caches permissions, on the user object rather than
    the request, because the same instance serves `dispatch` and the sidebar:
    gating thirteen nav entries then costs the one query dispatch already ran,
    instead of thirteen more on every page.
    """
    names = getattr(user, "_blox_groups", None)
    if names is None:
        names = frozenset(user.groups.values_list("name", flat=True))
        user._blox_groups = names
    return names


#: Screen name -> class, filled by @screen.
SCREENS = {}


def screen(name):
    """Give a screen a stable name and register it.

        @screen("indent.list")
        class IndentList(BloxListView):
            ...

    The name is how a screen is found without importing it -- the screen
    builder looks a screen up by it. Two classes under one name would make
    that lookup pick whichever module loaded last, so it raises instead.
    """
    if not isinstance(name, str) or not name.strip():
        raise ImproperlyConfigured("@screen needs a name, like @screen(\"indent.list\").")

    def register(cls):
        taken = SCREENS.get(name)
        # Same module and class name is the same screen re-imported (the
        # autoreloader, a test importing it twice), not a clash.
        if taken is not None and (taken.__module__, taken.__qualname__) != (
            cls.__module__, cls.__qualname__
        ):
            raise ImproperlyConfigured(
                f"@screen(\"{name}\") is on both {taken.__module__}.{taken.__qualname__} "
                f"and {cls.__module__}.{cls.__qualname__}. Give one of them another name."
            )
        SCREENS[name] = cls
        cls.screen_name = name
        return cls

    return register


def blox_post(name):
    """Mark a method as the handler for POSTs carrying `name`.

    A block claims a submission this way instead of overriding `post()`.
    Two blocks that both override it leave one of them dead -- the later in
    the MRO never runs, its button does nothing and nothing errors.
    """
    def mark(method):
        method.blox_post_name = name
        return method
    return mark


class BloxPost:
    """One `post()` per screen, handed to whichever block the POST names.

    Every form bcore renders carries a hidden `post_field` naming its block.
    A POST with no name is the screen's own form and goes to Django -- a
    detail or list screen has none, so that is a 405.

    Composed into every Blox view, which is what lets an editing block sit on
    whichever base view suits: the block registers a name rather than needing
    a `post()` the base view may not have.
    """

    #: Hidden field naming the block a submission belongs to.
    post_field = "blox-post"

    def get_post_handlers(self):
        """name -> bound method, collected off the MRO.

        Walks each class's `__dict__` rather than `dir()`: `dir()` plus
        `getattr` evaluates every property on the class, and a screen
        property that reads `self.object` raises on a POST that has not
        loaded it yet. First in MRO order wins, so a screen can override a
        block's handler by redefining it.
        """
        handlers = {}
        for klass in type(self).__mro__:
            for attr, value in vars(klass).items():
                claimed = getattr(value, "blox_post_name", None)
                if claimed is not None and claimed not in handlers:
                    handlers[claimed] = getattr(self, attr)
        return handlers

    def post(self, request, *args, **kwargs):
        handler = self.get_post_handlers().get(request.POST.get(self.post_field))
        if handler is not None:
            return handler(request, *args, **kwargs)
        # Unclaimed: the screen's own form, if it has one. Defining post()
        # here puts POST in the allowed methods of a DetailView that has no
        # form, so the 405 has to be raised by hand -- super() would be an
        # AttributeError, which is a 500 for what is a bad request.
        inherited = getattr(super(), "post", None)
        if inherited is None:
            return self.http_method_not_allowed(request, *args, **kwargs)
        return inherited(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["post_field"] = self.post_field
        return ctx


class BloxFieldAccess:
    """Protected fields, hidden or locked by the user's permissions.

    The fields are declared per model with `bcore.access.protect` in the app's
    `access.py`; nothing is declared on the screen. Already mixed into every
    list, detail, create and edit screen, so no screen on that model can show
    a protected field by forgetting it.

    Hidden means taken out of the columns, the form, the search and the
    filters -- not just the HTML. Dropped from the table alone, it could still
    be posted to, searched on (typing "50000" shows whose amount it is) or
    filtered by.
    """

    def field_levels(self):
        """{name: HIDDEN | READONLY} on this screen's model. Worked out once."""
        if hasattr(self, "_field_levels"):
            return self._field_levels
        user = getattr(getattr(self, "request", None), "user", None)
        levels = {}
        for name in access.PROTECTED.get(self.model, ()):
            got = access.level(user, self.model, name)
            if got != access.SHOWN:
                levels[name] = got
        self._field_levels = levels
        return levels

    def hidden_names(self):
        return {n for n, got in self.field_levels().items() if got == access.HIDDEN}

    def can_see(self, name, model=None):
        """Whether this user may see `model.name` (this screen's model by
        default). For screen code that reads fields itself -- a `get_panels`
        cell, an annotation -- which bcore cannot filter for it."""
        user = getattr(getattr(self, "request", None), "user", None)
        return access.level(user, model or self.model, name) != access.HIDDEN

    def locked_names(self):
        return {n for n, got in self.field_levels().items() if got == access.READONLY}

    def is_hidden_path(self, path):
        """`customer__email` is hidden if any step of it is.

        Each step is checked on its own model, so a protected field on the
        customer cannot be searched through from the invoice list.
        """
        if path.split("__", 1)[0] in self.hidden_names():
            return True
        user = getattr(getattr(self, "request", None), "user", None)
        return access.path_level(user, self.model, path) == access.HIDDEN


class BloxColumns(BloxFieldAccess):
    """Reading a model's fields as labelled columns.

    Shared by the list and the detail screen: both turn a record into
    label/value pairs, and neither may know a field name to do it.
    """

    #: Column names to show. None means every concrete field except the
    #: primary key -- an auto id is a database detail, not something to read.
    #: Ask for it by name in `columns` if a screen does want it.
    columns = None

    def get_columns(self):
        if self.columns is not None:
            return list(self.columns)
        pk = self.model._meta.pk.name
        return [f.name for f in self.model._meta.fields if f.name != pk]

    def visible_columns(self):
        """`get_columns()` minus the protected fields this user cannot see.

        Everything in bcore that draws a column reads this, not get_columns,
        so a screen that overrides get_columns is still filtered.
        """
        hidden = self.hidden_names()
        return [c for c in self.get_columns() if c not in hidden]

    #: Labels for columns the model cannot name -- an annotation or a
    #: property. Only needed where the prettified attribute name reads wrong.
    column_labels = {}

    def get_column_label(self, name):
        """Header text, taken from the model so nothing is typed twice.

        A column need not be a field: `get_cell` is a getattr, so an
        annotation or a property works as a column, and this is the only place
        that assumed otherwise -- `_meta.get_field` raised FieldDoesNotExist
        and took the whole screen down. Falls back to the attribute name with
        its underscores opened out.
        """
        if name in self.column_labels:
            return self.column_labels[name]
        try:
            return self.model._meta.get_field(name).verbose_name
        except FieldDoesNotExist:
            return name.replace("_", " ")

    #: To-many relations (reverse FK or M2M) to fetch in one extra query
    #: instead of one per row. Explicit, never inferred: prefetch costs a
    #: query per relation whether or not anything reads it, and `get_columns`
    #: returns concrete fields only, so a list has nothing to prefetch unless
    #: a screen computes something from a relation.
    #:
    #: For a plain count or total, annotate instead -- one query, no child
    #: objects built. Prefetch is for when the child rows themselves are read.
    prefetch_related = ()

    def get_related_columns(self):
        """Column names that are forward relations, for select_related.

        Without this every FK cell is its own query -- a 25-row page showing
        one FK column runs 25 extra SELECTs, and it does that at any table
        size, so it never looks slow enough locally to notice.
        """
        related = []
        for name in self.visible_columns():
            try:
                field = self.model._meta.get_field(name)
            except FieldDoesNotExist:
                continue
            # OneToOneField subclasses ForeignKey, so both are covered.
            if isinstance(field, ForeignKey):
                related.append(name)
        return related

    def get_queryset(self):
        qs = super().get_queryset()
        related = self.get_related_columns()
        if related:
            qs = qs.select_related(*related)
        if self.prefetch_related:
            qs = qs.prefetch_related(*self.prefetch_related)
        return qs

    #: Column name -> {stored value: tint}, tint being 0-7 into the palette
    #: in blox/base.html. A column not named here renders plain.
    badges = {}

    def get_badge(self, obj, name):
        return badge_class(self.badges, obj, name)

    def get_cell(self, obj, name):
        """One cell's value.

        `get_<field>_display` is Django's own accessor for a field with
        choices.  Without it the status column would print the stored code
        ("draft") instead of the label ("Draft").
        """
        display = getattr(obj, f"get_{name}_display", None)
        if display is not None:
            return display()
        value = getattr(obj, name)
        # Decimals only. An integer here is as likely to be an id or a year as
        # a quantity, and "1,781" is wrong for both.
        if isinstance(value, Decimal):
            formatted = format_number(value)
            if formatted is not None:
                return formatted
        return value


class BloxCarry:
    """Copying query values from the current request into a link.

    Its own base so BloxLinks does not depend on BloxRowActions being mixed
    in beside it -- separated, `carry` would stop working with no error.
    """

    def carry_params(self, spec):
        """Query values copied from the current request into a link.

        `carry: ["date"]` on the spec. Named explicitly rather than passing
        the whole query string, so a link cannot pick up a stray parameter
        and quietly mean something else.
        """
        keys = spec.get("carry")
        if not keys:
            return {}
        dates = getattr(self, "get_filter_dates", None)
        out = {}
        for key in keys:
            # A date filter is carried as the day itself, not as the grammar
            # the strip submits: the link exists to prefill a form field, and
            # "custom" is not a date. Only a single day can be carried -- a
            # week is not one value a field could take.
            if dates:
                bounds = dates(key)
                if bounds and bounds[0] and bounds[0] == bounds[1]:
                    out[key] = bounds[0].isoformat()
                    continue
            raw = self.request.GET.get(key, "").strip()
            if raw:
                out[key] = raw
        return out


class BloxRowActions(BloxCarry):
    """Per-record links -- view, edit, delete.

    Each is off unless the screen names a route for it, so a screen with no
    detail page simply has no view button rather than a link to nowhere.
    """

    detail_url_name = None
    update_url_name = None
    delete_url_name = None

    #: Which action a click on the row itself opens. None makes rows inert.
    #: Delete is accepted but a poor choice -- a stray click should not
    #: destroy a record.
    row_click = "edit"

    #: Action key -> group names, any one of which may use it. "view",
    #: "edit", "delete", and "create" for a list's New button. A key not
    #: named here is open to anyone who can open the screen. Gates the button
    #: and the row click alike -- hiding one while the other still opens the
    #: form leaves a row that 403s when clicked.
    #:
    #: The target screen's own allow_groups is the check that matters; this
    #: stops the button being drawn for someone it would refuse. The rule is
    #: written twice: change the target's and change this too.
    action_groups = {}

    #: In render order. The key drives which icon the template draws.
    ACTIONS = (
        ("view", "View", "detail_url_name"),
        ("edit", "Edit", "update_url_name"),
        ("delete", "Delete", "delete_url_name"),
    )

    #: Extra per-row links, after the three above. Dicts of:
    #:
    #:   label       required, the button text
    #:   url_name    required, the route to open
    #:   param       optional. Given, the record's pk goes in the query
    #:               string under this name (`?contractor=12`), which is what
    #:               a create screen's prefill_fields reads. Omitted, the pk
    #:               is passed positionally (`/contractors/12/history/`).
    #:   params      optional dict of extra query values, merged in.
    #:   icon        optional key choosing the drawn icon; anything the
    #:               template does not know gets the neutral one.
    #:
    #: Kept separate from ACTIONS because those three are bound to attributes
    #: a screen sets, while these are free-form and a screen may want several.
    extra_row_actions = ()

    def get_row_href(self, obj):
        """Where a click on the row goes, or None if nowhere.

        Reuses the action routes rather than adding a fourth attribute, so a
        row can never point somewhere its buttons don't.
        """
        if not self.row_click or not self.action_permitted(self.row_click):
            return None
        for key, _label, attr in self.ACTIONS:
            if key == self.row_click:
                url_name = getattr(self, attr, None)
                return reverse(url_name, args=[obj.pk]) if url_name else None
        return None

    def action_permitted(self, key):
        """Whether this user gets the action named."""
        groups = self.action_groups.get(key)
        if not groups:
            return True
        user = self.request.user
        if not user.is_authenticated:
            return False
        return user.is_superuser or bool(set(groups) & user_group_names(user))

    def get_row_actions(self, obj):
        actions = []
        for key, label, attr in self.ACTIONS:
            url_name = getattr(self, attr, None)
            if url_name and self.action_permitted(key):
                actions.append(
                    {"key": key, "label": label, "href": reverse(url_name, args=[obj.pk])}
                )
        return actions + self.get_extra_row_actions(obj)

    def get_extra_row_actions(self, obj):
        """The screen's own per-row links, resolved against this record."""
        out = []
        for spec in self.extra_row_actions:
            if not self.row_action_applies(spec, obj):
                continue
            param = spec.get("param")
            if param:
                query = {param: obj.pk, **(spec.get("params") or {})}
                href = f"{reverse(spec['url_name'])}?{urlencode(query)}"
            else:
                # `pk_attr` points the link at a related record's id -- usually
                # an annotation -- instead of this row's own pk. The attendance
                # board lists contractors but its Open action has to reach that
                # contractor's day.
                ident = getattr(obj, spec["pk_attr"], None) if spec.get("pk_attr") else obj.pk
                if ident is None:
                    continue
                href = reverse(spec["url_name"], args=[ident])
                extra = spec.get("params")
                if extra:
                    href = f"{href}?{urlencode(extra)}"
            carried = self.carry_params(spec)
            if carried:
                joiner = "&" if "?" in href else "?"
                href = f"{href}{joiner}{urlencode(carried)}"
            out.append({"key": spec.get("icon", "link"), "label": spec["label"], "href": href})
        return out

    def row_action_applies(self, spec, obj):
        """Whether this action shows for this record.

        `when`/`unless` name an attribute on the row -- usually an annotation.
        A row that is already dealt with should not offer the action that deals
        with it: an attendance board offering "Mark" on a contractor already
        marked leads to a form that cannot save, because the day is unique per
        contractor and date.
        """
        when = spec.get("when")
        if when and not getattr(obj, when, False):
            return False
        unless = spec.get("unless")
        if unless and getattr(obj, unless, False):
            return False

        # A button that 403s is worse than no button: it reads as broken
        # rather than as not-for-you. The groups are named on the action
        # because bcore cannot ask the target screen -- it holds a route name,
        # not the view class. That means the rule is written twice, so when
        # the target's allow_groups changes, change it here too.
        groups = spec.get("allow_groups")
        if groups:
            user = self.request.user
            if not user.is_authenticated:
                return False
            if not user.is_superuser and not set(groups) & user_group_names(user):
                return False
        return True

def scope_exempt(user, exempt_groups):
    """Whether scoping is skipped for this user.

    One implementation, because the list, the form fields and the lookup
    endpoint all ask it. Three copies would drift, and the drift would read as
    a user who can see a row on the list but cannot pick it on a form -- or
    worse, the reverse.
    """
    if not user.is_authenticated or user.is_superuser:
        return True
    return bool(exempt_groups) and bool(set(exempt_groups) & user_group_names(user))


class BloxWelcomeView(TemplateView):
    """What a new project has at '/' until it has a screen of its own.

    Here rather than in the generated project because it is the one page that
    has to render before any model exists, and a copy written into every new
    project is a copy nobody updates. The framework never wires it in: a
    project routes it by hand and deletes that line once it has a screen.

    Django's own welcome page is reachable only while the URLconf is empty.
    This one is an ordinary route, which is why it names the app it tells you
    to edit:

        path('', BloxWelcomeView.as_view(app_label='shop'), name='home'),
    """

    template_name = "blox/welcome.html"

    #: The app the instructions point at. Set on as_view() in urls.py --
    #: the framework cannot know which of INSTALLED_APPS is yours.
    app_label = "yourapp"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["app_label"] = self.app_label
        context["blox_version"] = __version__
        context["blox_login_url"] = resolve_url(settings.LOGIN_URL)
        return context


class BloxLoginView(LoginView):
    """The app's own sign-in page.

    Here rather than in the project because every Blox app needs one and none
    of it is domain-specific. Django's admin login is not a substitute: its
    form refuses anyone without `is_staff`, and it refuses them by
    re-rendering itself with no message, so a correct password simply appears
    to do nothing.

    Where it lands afterwards is LOGIN_REDIRECT_URL, or `next` when a screen
    sent the user here.
    """

    template_name = "blox/login.html"

    #: Someone already signed in has no use for this page; send them on.
    redirect_authenticated_user = True


class BloxAccess:
    """Who may open this screen.

        class InvoiceList(BloxAccess, BloxListView):
            model = Invoice
            allow_groups = ["Office"]

    Everything here is a Django auth concept -- login, groups, permissions --
    so no screen has to invent its own idea of a role, and bcore never learns
    an app's role names.

    A superuser passes every check. Otherwise the checks are AND-ed: a screen
    naming both a group and a permission needs both.
    """

    #: Anonymous users are sent to LOGIN_URL rather than refused, so a
    #: bookmarked screen logs you in and comes back.
    login_required = True

    #: Group names, any one of which admits. Empty means groups are not
    #: consulted -- not that nobody is allowed.
    allow_groups = ()

    #: Django permission strings ("app_label.codename"), all of which are
    #: required. Empty means permissions are not consulted.
    permission_required = ()

    #: Requires is_staff on top of the above.
    staff_only = False

    #: Says a screen with no `allow_groups`, permission or `staff_only` is
    #: meant to be open to everyone signed in (or, with login_required False,
    #: to everyone). Changes nothing at runtime; it only tells blox.W003 the
    #: open door is on purpose, so a forgotten `allow_groups` still warns.
    open_to_all = False

    def get_permissions_required(self):
        """Accepts a bare string as well as a list, since one is the common case."""
        perms = self.permission_required
        return [perms] if isinstance(perms, str) else list(perms)

    def has_access(self, user):
        if not user.is_authenticated:
            return not self.login_required
        if user.is_superuser:
            return True
        if self.staff_only and not user.is_staff:
            return False
        if self.allow_groups and not set(self.allow_groups) & user_group_names(user):
            return False
        perms = self.get_permissions_required()
        if perms and not user.has_perms(perms):
            return False
        return True

    def dispatch(self, request, *args, **kwargs):
        if self.has_access(request.user):
            return super().dispatch(request, *args, **kwargs)
        # Anonymous gets a login page; a signed-in user who simply is not
        # allowed gets 403. Sending the second to the login form would offer
        # them a fix that cannot work.
        if not request.user.is_authenticated:
            return redirect_to_login(request.get_full_path())
        raise PermissionDenied


#: What a `scope_rules` value may say, and the field each one filters on.
#: The field names are bcore's own -- `BloxCreated` and `BloxAssigned` declared
#: them -- which is why a screen names a rule rather than a lookup path.
SCOPE_FIELDS = {"created": "created_by", "assigned": "assigned_to"}

#: A rule that means no narrowing at all.
SCOPE_ALL = "all"


class BloxRoleScope:
    """Which rows this user may see, decided by their role.

        class IndentList(BloxRoleScope, BloxListView):
            model = Indent          # inherits BloxOwned
            scope_rules = {
                "Admin": "all",
                "Office": "created",
                "Site Engineer": "assigned",
            }

    Mixed into every `Blox*View` already, so it does not have to be listed --
    and must not be forgotten. The list is only what gets *drawn*: detail, edit
    and delete each fetch by pk through their own `get_queryset`, so a rule
    applied on the list alone leaves `/indent/42/` opening a record the list
    correctly hid. Out of scope 404s rather than 403s, because a 403 confirms
    the record exists.

    Empty `scope_rules` means no role scoping, so every existing screen behaves
    exactly as before. `BloxScope`'s `scope_path` still works and is AND-ed with
    this -- a screen may use either or both.
    """

    #: {group name: "all" | "created" | "assigned"}. The app names its own
    #: groups; bcore never learns a role name.
    scope_rules = {}

    def get_scope_rules(self):
        """Override to decide the rules per request."""
        return self.scope_rules

    def matched_rules(self, user):
        """The rules that apply to `user` -- `SCOPE_ALL`, or a set, or empty.

        Unions across groups: someone in Office and Site Engineer sees what
        they created *plus* what they are assigned. Access stacks rather than
        the first match winning, because a second group should never take away
        rows the first one granted.

        Empty means no group of theirs is listed, which scopes to nothing. Fail
        closed: reading an unlisted role as "everything" would make adding a
        group to a user a silent grant of the whole table.
        """
        rules = self.get_scope_rules()
        if not rules:
            return SCOPE_ALL
        if not user.is_authenticated:
            return set()
        if user.is_superuser:
            return SCOPE_ALL
        matched = {rules[name] for name in user_group_names(user) & set(rules)}
        if SCOPE_ALL in matched:
            return SCOPE_ALL
        return matched

    def scope_condition(self, user, rules):
        """The rules as one Q, OR-ed together."""
        condition = Q()
        for rule in sorted(rules):
            try:
                field = SCOPE_FIELDS[rule]
            except KeyError:
                raise ImproperlyConfigured(
                    f"{type(self).__name__}.scope_rules has unknown rule "
                    f"{rule!r}. Use one of: "
                    f"{', '.join(sorted([SCOPE_ALL, *SCOPE_FIELDS]))}."
                ) from None
            self.check_scope_field(field, rule)
            condition |= Q(**{field: user})
        return condition

    def check_scope_field(self, field, rule):
        """Fail with the fix named rather than with Django's FieldError.

        A screen asking for "created" on a model that never inherited
        `BloxCreated` would otherwise raise "Cannot resolve keyword
        'created_by'", which says what broke but not what to do.
        """
        try:
            self.model._meta.get_field(field)
        except FieldDoesNotExist:
            base = "BloxCreated" if rule == "created" else "BloxAssigned"
            raise ImproperlyConfigured(
                f"{type(self).__name__}.scope_rules says {rule!r}, but "
                f"{self.model.__name__} has no '{field}'. Inherit "
                f"bcore.models.{base} (or BloxOwned) on the model."
            ) from None

    def apply_role_scope(self, qs):
        rules = self.matched_rules(self.request.user)
        if rules == SCOPE_ALL:
            return qs
        if not rules:
            return qs.none()
        qs = qs.filter(self.scope_condition(self.request.user, rules))
        if "assigned" in rules:
            # distinct() because assigned_to is a to-many: OR-ed with
            # created_by it left-joins, so a row the user created that has
            # three assignees comes back three times.
            qs = qs.distinct()
        return qs

    def get_queryset(self):
        return self.apply_role_scope(super().get_queryset())


class BloxScope:
    """Which rows this user may see.

        class IndentList(BloxScope, BloxListView):
            model = Indent
            scope_path = "project__site_engineers__user"
            scope_exempt_groups = ["Admin", "Office"]

    The screen supplies the path from its model to the user, because only the
    app knows how its records relate to people. bcore only applies it.

    Listed before the view class, or nothing happens -- same as BloxSearch: it
    narrows what `get_queryset` returns, so it has to run before the override
    that fetches the rows.

    Because every Blox view finds its object through `get_queryset`, this also
    covers detail, edit and delete: a row outside the scope 404s rather than
    opening, so guessing a pk in the URL gets nothing.
    """

    #: Lookup path from this model to the user who may see the row. None means
    #: no scoping and every row is visible.
    scope_path = None

    #: Group names that see everything regardless. Superusers always do.
    scope_exempt_groups = ()

    def scope_applies(self):
        if not self.scope_path:
            return False
        return not scope_exempt(self.request.user, self.scope_exempt_groups)

    def get_queryset(self):
        qs = super().get_queryset()
        if not self.scope_applies():
            return qs
        # distinct() for the same reason BloxSearch needs it: a path through a
        # to-many matches once per related row, so a project with three
        # engineers would repeat its indents three times.
        return qs.filter(**{self.scope_path: self.request.user}).distinct()


class BloxSearch:
    """A search box over the screen's own queryset.

        class InvoiceList(BloxSearch, BloxListView):
            model = Invoice
            search_fields = ["number", "customer__name"]

    Listed before the view class, or nothing happens: this narrows what
    `get_queryset` returns, so its override has to run before the one that
    actually fetches the rows.
    """

    #: Field paths to search. Spanning lookups are allowed, so a list can be
    #: searched by something on a related record. Empty means no search: the
    #: control is not rendered and the queryset is untouched.
    search_fields = ()

    #: Query-string key. Named rather than fixed so a screen that already uses
    #: `q` for something else can move it.
    search_param = "q"

    #: None uses the model's plural name.
    search_placeholder = None

    #: Longest term accepted. Anything past this is cut off.
    search_max_length = 100

    def get_search_term(self):
        """The term, trimmed and capped.

        Capped on the server as well as with `maxlength` on the input, because
        the term arrives in the URL: a hand-written link carries whatever
        length it likes, and every extra character is more of a `LIKE %...%`
        for the database to scan on an unindexed column.
        """
        term = self.request.GET.get(self.search_param, "").strip()
        return term[: self.search_max_length]

    def get_search_clear_href(self):
        return url_without(self.request, self.search_param)

    def get_search_fields(self):
        """`search_fields` minus paths through a field this user cannot see."""
        return [p for p in self.search_fields if not self.is_hidden_path(p)]

    def get_queryset(self):
        qs = super().get_queryset()
        term = self.get_search_term()
        fields = self.get_search_fields()
        if not term or not fields:
            return qs

        match = Q()
        for path in fields:
            match |= Q(**{f"{path}__icontains": term})

        # distinct() because a path that spans a to-many relation matches once
        # per related row: an invoice with three lines containing the term
        # would come back three times, and the count in the header would
        # disagree with the rows underneath it.
        return qs.filter(match).distinct()

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        if self.get_search_fields():
            ctx["search"] = {
                "param": self.search_param,
                "term": self.get_search_term(),
                "placeholder": self.search_placeholder
                or f"Search {self.model._meta.verbose_name_plural}",
                "clear_href": self.get_search_clear_href(),
                "max_length": self.search_max_length,
            }
        return ctx


class BloxLookup:
    """A searchable source of options for one target model.

        class CustomerLookup(BloxLookup):
            model = Customer
            search_fields = ["name", "email"]
            url_name = "customer_lookup"

    Declared once and usable from any screen -- a form field, an inline row,
    later a filter bar. The endpoint reads the target model off the
    declaration, so nothing here names a model or an app.

    Not a Django view: `as_view()` returns a plain function and there is never
    an instance, so every overridable method is a classmethod. See HOOKS.
    """

    #: The overridable methods, all classmethods. Named here so
    #: __init_subclass__ and blox.E002 check the same list -- two copies would
    #: drift, and the one that fell behind would stop checking a hook without
    #: saying so.
    HOOKS = ("get_queryset", "get_label", "get_extra", "get_row", "get_object", "listed")

    def __init_subclass__(cls, **kwargs):
        """Refuse a hook written with the instance signature.

        `def get_queryset(self)` is the obvious mistake -- it is the signature
        every other Blox view uses -- and it fails in a way that points
        somewhere else: the endpoint raises TypeError, the widget's fetch
        fails, and it degrades to the plain <select> it upgrades from. The
        field still works, so it reads as a missing `lookups` declaration
        rather than a broken endpoint, and only a direct call to the URL finds
        it.

        Checked against cls.__dict__, so inheriting the base classmethods is
        fine and only what this subclass wrote is judged.
        """
        super().__init_subclass__(**kwargs)
        for name in cls.HOOKS:
            raw = cls.__dict__.get(name)
            if raw is not None and not isinstance(raw, classmethod):
                raise ImproperlyConfigured(
                    f"{cls.__module__}.{cls.__name__}.{name} must be a "
                    f"@classmethod taking (cls, ...). BloxLookup is a "
                    f"declaration, not a view -- it has no instance, so a "
                    f"`self` here raises TypeError on every call to the "
                    f"endpoint."
                )

    #: The model being looked up. Required.
    model = None

    #: Columns the term is matched against. Empty means the term is ignored
    #: and the endpoint just pages through the table.
    search_fields = ()

    #: Field to show for each row. None uses str(obj).
    label_field = None

    #: Several paths, joined, for when one field does not identify a row.
    #: Two contractors can share a name, so a
    #: dropdown listing only `name` offers three rows reading "AC fitting"
    #: and no way to tell which is which. Paths may span relations
    #: (`project__name`); the relations they cross are select_related
    #: automatically, or drawing five labels would cost five extra queries.
    #: Takes precedence over `label_field`.
    label_fields = ()

    #: What joins those parts.
    label_separator = " · "

    #: Drop rows whose label is one already on the page. For a suggest box
    #: the label *is* the value, so two rows reading the same thing are the
    #: same answer twice -- a catalogue holding 'Cement' five times fills a
    #: whole five-row list with one word.
    #:
    #: Deduplicated per page, in Python, because the label can span fields and
    #: no database expresses DISTINCT over that portably. So a page can come
    #: back shorter than `page_size`; it never comes back wrong.
    #:
    #: Leave it off for a lookup, where the label is a description of a row
    #: and the pk is the answer -- there, two rows reading alike is the
    #: problem `label_fields` solves, and hiding one would hide a real record.
    unique_labels = False

    #: Extra values carried on each result row, as {key: field path}. Read by
    #: a widget that fills sibling fields from the row that was picked -- a
    #: material's unit, say. Paths may span relations like `label_fields`.
    #: Empty means a row is just an id and a label.
    extra_fields = {}

    #: Result order. None uses the model's Meta.ordering.
    ordering = None

    #: Results per request once a term is typed.
    page_size = 20

    #: Results shown before anything is typed. Deliberately short: a long list
    #: on focus reads as something to scroll, which is the control this widget
    #: replaces. The `more` flag still comes back, so the dropdown can say
    #: there is more rather than implying this is the whole table.
    initial_limit = 5

    #: Route name the widget calls. Required -- the widget reverses it.
    url_name = None

    #: Text in the search box. None uses a neutral default.
    placeholder = None

    #: Above this many rows the widget stops rendering every option and the
    #: dropdown fetches instead. Below it the plain select still works with
    #: JavaScript off, which is why this is not simply always on.
    inline_limit = 100

    #: Longest term accepted, for the same reason as BloxSearch: the term
    #: arrives in a URL and every character is more of a LIKE for the
    #: database to scan.
    max_term_length = 100

    #: Characters required before the dropdown searches. One character matches
    #: most of the table, so it is the slowest query and the least useful
    #: answer. An empty box still browses the first page.
    min_term_length = 2

    #: Milliseconds the dropdown waits after the last keystroke. Long enough
    #: that typing a name is one request rather than one per letter.
    debounce_ms = 500

    @classmethod
    def get_label(cls, obj):
        if cls.label_fields:
            parts = []
            for path in cls.label_fields:
                value = obj
                for segment in path.split("__"):
                    value = getattr(value, segment, None)
                    if value is None:
                        break
                if value not in (None, ""):
                    parts.append(str(value))
            return cls.label_separator.join(parts)
        return str(getattr(obj, cls.label_field)) if cls.label_field else str(obj)

    @classmethod
    def get_extra(cls, obj):
        """The declared extra values for one row, as plain strings."""
        out = {}
        for key, path in (cls.extra_fields or {}).items():
            value = obj
            for segment in path.split("__"):
                value = getattr(value, segment, None)
                if value is None:
                    break
            out[key] = "" if value is None else str(value)
        return out

    @classmethod
    def get_row(cls, obj):
        """One result. `id` and `text` are always there; extras are flat.

        Flat rather than nested so the widget reads `row[key]` with no
        knowledge of what the keys mean -- the screen names them and the
        browser copies them across, and bcore never learns what a unit is.
        """
        return {"id": obj.pk, "text": cls.get_label(obj), **cls.get_extra(obj)}

    @classmethod
    def label_related(cls):
        """Relations the label reads, so they can be fetched in one query."""
        return sorted({p.rsplit("__", 1)[0] for p in cls.label_fields if "__" in p})

    @classmethod
    def extra_related(cls):
        """Same, for the extra values -- or each row costs a query per extra."""
        return sorted({
            p.rsplit("__", 1)[0]
            for p in (cls.extra_fields or {}).values() if "__" in p
        })

    @classmethod
    def get_object(cls, pk):
        """One row by primary key, or None.

        Returns None rather than raising: the widget calls this to label the
        current value, and a row deleted since the form was opened should
        render an empty field, not a 500 on an edit page.
        """
        try:
            return cls.model._default_manager.filter(pk=pk).first()
        except (ValueError, TypeError):
            return None

    #: Path from this lookup's model to the user allowed to see the row, and
    #: the groups exempt from it. Without these the endpoint answers for the
    #: whole table: a site engineer typing into a project picker could read
    #: back the names of projects they have no access to.
    scope_path = None
    scope_exempt_groups = ()

    #: {query key: lookup path on this model} the endpoint will narrow by when
    #: that key is in the request -- `{"project": "projects"}` makes
    #: /lookup/site-engineer/?project=25 answer with that project's engineers
    #: only. The screen side is `relation_filters`, which sets the key on the
    #: widget; this side says what the key means.
    #:
    #: Declared rather than read from the URL wholesale, for the same reason
    #: `prefill_fields` is: an endpoint that filtered by any key it was handed
    #: would let a crafted request walk any relation on the model.
    #:
    #: A key that is absent narrows nothing, so one lookup serves a narrowed
    #: field and a plain one. This does **not** replace `scope_path`: it says
    #: which rows are relevant, not which rows this user may see, and both are
    #: applied.
    narrow_by = {}

    @classmethod
    def narrowed(cls, qs, params):
        """Apply `narrow_by` for the keys actually present in `params`."""
        for key, path in cls.narrow_by.items():
            value = params.get(key)
            if value not in (None, ""):
                qs = qs.filter(**{path: value}).distinct()
        return qs

    @classmethod
    def get_queryset(cls, term, user=None):
        qs = cls.model._default_manager.all()
        if cls.scope_path and user is not None and not scope_exempt(
            user, cls.scope_exempt_groups
        ):
            qs = qs.filter(**{cls.scope_path: user}).distinct()
        related = cls.label_related() + cls.extra_related()
        if related:
            qs = qs.select_related(*related)
        if cls.ordering:
            qs = qs.order_by(*cls.ordering)
        if term and cls.search_fields:
            match = Q()
            for path in cls.search_fields:
                match |= Q(**{f"{path}__icontains": term})
            qs = qs.filter(match).distinct()
        return qs

    #: Fields the "+" beside a field offers when nothing in the catalogue
    #: matches. Empty -- the default -- draws no "+" at all, so a lookup gains
    #: this only by saying so.
    #:
    #: The popup is served by this lookup's own route, the one already
    #: registered for the search endpoint, so turning it on adds no screen and
    #: no line in urls.py. That is the whole point: the field declares what it
    #: needs and bcore provides it, the way the admin's "+" comes from the
    #: related model being registered rather than from a second admin class.
    create_fields = ()

    #: Group names, any one of which may create through the "+". Empty means
    #: **anyone signed in who can reach this lookup**, which is the right
    #: default for a catalogue the people filling the form are the ones to
    #: extend -- but it is a grant, so a lookup onto something not everyone
    #: should be adding to has to name its groups.
    create_groups = ()

    #: Heading on the popup. None names the model.
    create_title = None

    #: Relation field in `create_fields` -> BloxLookup. The popup's box for it
    #: searches through that lookup and accepts only the rows it gives this
    #: user. A relation without one is blox.E012: as a plain select it lists
    #: every row of its table to whoever opens the popup, and accepts any.
    lookups = {}

    #: Help with typing mistakes. When a search finds nothing the closest names
    #: are offered instead, under "Did you mean"; and the "+" asks before it
    #: adds a name that looks like one already there. It only ever offers:
    #: "Bolt 10mm" and "Bolt 12mm" are one letter apart and not the same thing.
    #:
    #: Reads the label of every row this user may see, so it is for a catalogue
    #: of some thousands and not for a table of a million. Needs rapidfuzz.
    did_you_mean = False

    #: Route name of the record's BloxUpdateView. Set, a field with
    #: `"edit": True` draws a pencil that opens that screen in the popup. Who
    #: may edit which record is that screen's rule -- its access, its row
    #: scoping, its protected fields -- so the popup cannot be a side door.
    update_url_name = None

    @classmethod
    def nearest(cls, text, user, params=None):
        """The rows whose labels are closest to `text`, best first."""
        from .spelling import nearest, normal

        if not cls.did_you_mean or len(normal(text)) < 3:
            return []
        rows, seen = [], set()
        for obj in cls.narrowed(cls.get_queryset("", user), params or {}):
            label = cls.get_label(obj)
            if not (cls.unique_labels and label in seen):
                seen.add(label)
                rows.append((label, obj))
        return [rows[i][1] for i in nearest(text, [label for label, _ in rows])]

    @classmethod
    def lookalikes(cls, obj, user, anyway=False):
        """What the page needs to ask "did you mean", or None to save `obj`.

        `anyway` is the answer "no, add it". Not taken for a name that is
        there letter for letter: nobody could tell the two apart in the list.
        """
        if not cls.did_you_mean:
            return None
        from .spelling import alike

        text, found = " ".join(cls.get_label(obj).split()), {}
        for row in cls.get_queryset("", user):
            label = cls.get_label(row)
            if alike(text, label):
                found.setdefault(label, {"id": row.pk, "text": label})
        same = [label for label in found if " ".join(label.split()).casefold() == text.casefold()]
        if not found or (anyway and not same):
            return None
        rows = sorted(found.values(), key=lambda row: row["text"] not in same)
        return {"text": text, "rows": rows[:5], "same": bool(same)}

    @classmethod
    def listed(cls, text, user):
        """The label that is `text`, whatever its capitals, or None."""
        plain = " ".join(text.split())
        # As typed first: the list itself may hold a name with two spaces.
        for term in dict.fromkeys((text, plain)):
            for obj in cls.get_queryset(term, user):
                label = cls.get_label(obj).strip()
                if " ".join(label.split()).casefold() == plain.casefold():
                    return label
        return None

    @classmethod
    def can_create(cls, user):
        """Whether this user may add a row through the "+"."""
        if not cls.create_fields or not user.is_authenticated:
            return False
        # A related box the user may not search would be empty, and the
        # record could never be saved.
        if not all(lookup.allowed(user) for name, lookup in cls.lookups.items()
                   if name in cls.create_fields):
            return False
        if user.is_superuser or not cls.create_groups:
            return True
        return bool(set(cls.create_groups) & user_group_names(user))

    @classmethod
    def edit_screen(cls):
        """The routed BloxUpdateView behind `update_url_name`, or None."""
        from .nav import routes

        if not cls.update_url_name:
            return None
        return next((screen for screen, names in routes().items()
                     if cls.update_url_name in names and isinstance(screen, type)
                     and issubclass(screen, BloxUpdateView)), None)

    @classmethod
    def edit_route_params(cls):
        """The names in the edit screen's URL, e.g. {"project", "pk"}."""
        from django.urls import get_resolver

        params = set()
        for possibilities, *_ in get_resolver().reverse_dict.getlist(cls.update_url_name):
            for _, names in possibilities:
                params.update(names)
        return params

    @classmethod
    def edit_kwargs(cls, obj):
        """The edit screen's URL values for `obj`, read off the record.

        A nested edit screen reads more than the pk -- ContractorUpdate
        filters on `project` -- and set up with the pk alone it raises
        KeyError. Each name is the record's own field: `project` is
        `obj.project_id`. blox.E013 refuses a name that is not a field.
        """
        kwargs = {}
        for name in cls.edit_route_params():
            if name == "pk":
                kwargs[name] = obj.pk
            else:
                kwargs[name] = getattr(obj, f"{name}_id", getattr(obj, name, None))
        return kwargs

    @classmethod
    def can_edit(cls, user):
        """Whether the pencil is drawn: the edit screen admits this user.

        Which records is decided when one is opened, by that screen's own
        queryset.
        """
        screen = cls.edit_screen()
        if screen is None or not user.is_authenticated:
            return False
        check = getattr(screen, "has_access", None)
        return check(screen(), user) if callable(check) else True

    @classmethod
    def edit_url(cls):
        """The popup's URL, waiting for the record's pk on the end."""
        return f"{reverse(cls.url_name)}?edit="

    @classmethod
    def edit_response(cls, request):
        """Run the record's edit screen inside the popup.

        The screen fetches the record through its own queryset, so a row out
        of this user's scope is a 404 exactly as on its own page, and its
        form, protected fields, inlines, hooks and history all apply. Only
        where it ends differs: back to the field rather than to a page.
        """
        user = request.user
        if not cls.can_edit(user):
            raise PermissionDenied("Not allowed to edit these.")
        try:
            obj = cls.get_queryset("", user).filter(pk=request.GET.get("edit")).first()
        except (ValueError, TypeError, ValidationError):
            obj = None
        if obj is None:
            raise Http404

        screen = cls.edit_screen()
        lookup = cls.for_user(user)

        def get_success_url(view):
            return request.get_full_path()

        def get_context_data(view, **kwargs):
            ctx = super(Popup, view).get_context_data(**kwargs)
            ctx["blox_popup"] = True
            return ctx

        Popup = type(screen.__name__, (screen,), {
            "template_name": "blox/popup_form.html",
            "get_success_url": get_success_url,
            "get_context_data": get_context_data,
            "__module__": screen.__module__,
        })
        kwargs = cls.edit_kwargs(obj)
        view = Popup()
        view.setup(request, **kwargs)
        response = view.dispatch(request, **kwargs)
        if request.method == "POST" and response.status_code == 302:
            return render(request, "blox/popup_done.html",
                          {"row": lookup.get_row(view.object), "kind": "edited"})
        return response

    @classmethod
    def tune_popup_form(cls, form, user):
        """Put each relation in the "+" form behind its own lookup.

        The queryset as well as the widget: the widget only draws the box, the
        queryset is what a posted pk is checked against, so a hand-made POST
        naming a project out of scope is refused rather than saved.
        """
        for name, sub in cls.lookups.items():
            field = form.fields.get(name)
            if field is None or not hasattr(field, "queryset"):
                continue
            sub = sub.for_user(user)
            field.widget = BloxLookupWidget(sub, attrs=dict(field.widget.attrs))
            # After the widget: assigning the queryset hands its choices to
            # the widget that is there at the time.
            field.queryset = sub.get_queryset("", user)
        return form

    @classmethod
    def create_url(cls):
        """The popup's URL: this lookup's own route, asked for the form."""
        return f"{reverse(cls.url_name)}?create=1"

    @classmethod
    def create_form_class(cls):
        return modelform_factory(cls.model, fields=list(cls.create_fields))

    @classmethod
    def created_row(cls, obj):
        """What the opener is handed back.

        `get_row` on purpose: a field is filled the same way whether the value
        came from the search or from the "+", so a new row carries the same
        label rule and the same `extra_fields` the pickers already use.
        """
        return cls.get_row(obj)

    @classmethod
    def create_response(cls, request):
        """Render the popup form, or save it.

        Lives on the lookup rather than on a routed screen so a field can
        offer "+" without the app writing a second create screen and a second
        URL for every catalogue it wants extendable.
        """
        if not cls.can_create(request.user):
            # 403 and not a missing button: the button is already hidden for
            # anyone who cannot, so reaching here means the URL was typed.
            raise PermissionDenied("Not allowed to add one of these.")
        form_class, similar = cls.create_form_class(), None
        if request.method == "POST":
            # "Did you mean" answered with one that is already there.
            use = request.POST.get("blox-use", "")
            if use:
                try:
                    obj = cls.get_queryset("", request.user).filter(pk=use).first()
                except (ValueError, TypeError, OverflowError, ValidationError):
                    obj = None
                if obj is not None:
                    return render(request, "blox/popup_done.html",
                                  {"row": cls.get_row(obj), "kind": "created"})
            form = cls.tune_popup_form(form_class(request.POST), request.user)
            if form.is_valid():
                similar = cls.lookalikes(form.instance, request.user,
                                         anyway="blox-anyway" in request.POST)
                if similar is None:
                    obj = form.save()
                    return render(request, "blox/popup_done.html",
                                  {"row": cls.created_row(obj), "kind": "created"})
        else:
            initial = {}
            typed = request.GET.get("blox_typed", "").strip()
            # The first field gets what was typed into the box the "+" sits
            # beside. Retyping a name the search just failed to find is the
            # exact friction this exists to remove.
            if typed and cls.create_fields:
                initial[cls.create_fields[0]] = typed
            form = cls.tune_popup_form(form_class(initial=initial), request.user)
        name = cls.model._meta.verbose_name
        return render(request, "blox/popup_form.html", {
            "form": form,
            # `rows` in the shape form.html reads, so the popup renders through
            # the real form screen rather than a second template that only
            # looks like it. `wide` for a textarea, same rule the screens use:
            # a two-line box in a half-width column is unusable.
            "rows": [
                {"field": bound,
                 "wide": isinstance(bound.field.widget, Textarea)}
                for bound in form
            ],
            "title": cls.create_title or f"New {name}",
            "subtitle": cls.model._meta.verbose_name_plural,
            "submit_label": f"Add {name}",
            "similar": similar,
            "blox_popup": True,
        })

    @classmethod
    def for_user(cls, user):
        """This lookup with the protected fields `user` cannot see taken out.

        A lookup reads fields straight off the model -- its search, its label,
        its extra values, the "+" form -- so without this `protect()` hid a
        field on every screen and the dropdown beside it still sent it to the
        browser. Returns the class itself when nothing is hidden, which is the
        usual case and costs nothing.
        """
        def hidden(path):
            return access.path_level(user, cls.model, path) == access.HIDDEN

        def shown(path):
            return access.path_level(user, cls.model, path) == access.SHOWN

        paths = [*cls.search_fields, *cls.label_fields, *(cls.extra_fields or {}).values(),
                 *cls.narrow_by.values(), *cls.create_fields]
        if cls.label_field:
            paths.append(cls.label_field)
        if not any(hidden(p) for p in paths) and all(shown(f) for f in cls.create_fields):
            return cls

        labels = [p for p in cls.label_fields if not hidden(p)]
        label_field = cls.label_field
        if label_field and hidden(label_field):
            label_field = None
        if (cls.label_fields or cls.label_field) and not labels and not label_field:
            # Every part of the label is hidden. The pk says which row it is
            # and nothing about it; str(obj) could print the hidden field.
            labels = ["pk"]
        body = {
            "search_fields": [p for p in cls.search_fields if not hidden(p)],
            "label_fields": labels,
            "label_field": label_field,
            "extra_fields": {k: p for k, p in (cls.extra_fields or {}).items() if not hidden(p)},
            "narrow_by": {k: p for k, p in cls.narrow_by.items() if not hidden(p)},
            # A "+" that cannot set every field it offers is left out: a
            # hidden field would be saved empty, a read-only one could not be
            # filled in, and a required one of either would crash the save.
            "create_fields": cls.create_fields if all(shown(f) for f in cls.create_fields) else (),
            "__module__": cls.__module__,
        }
        return type(cls.__name__, (cls,), body)

    @classmethod
    def as_view(cls):
        """The JSON endpoint, registered in urls.py like any other view."""

        def lookup(request):
            # A lookup is data, not a page, so a refusal is JSON and not a
            # login redirect -- the widget's fetch cannot follow one. Before
            # this check the endpoint answered anyone who could reach the
            # server, signed in or not.
            if not request.user.is_authenticated:
                return JsonResponse({"results": [], "more": False, "error": "Sign in first."},
                                    status=403)
            if not cls.allowed(request.user):
                return JsonResponse({"results": [], "more": False,
                                     "error": "Not allowed to search these."}, status=403)
            return cls.for_user(request.user).respond(request)

        return lookup

    #: Group names, any one of which may use this lookup. Empty means any
    #: signed-in user -- the same rule as a screen's `allow_groups`. Name the
    #: groups whose forms use it; everyone else gets a 403.
    allow_groups = ()

    #: Same marker as on a screen: no `allow_groups` on purpose. Without it
    #: blox.W003 warns that any signed-in user can call this endpoint.
    open_to_all = False

    @classmethod
    def allowed(cls, user):
        if user.is_superuser or not cls.allow_groups:
            return True
        return bool(set(cls.allow_groups) & user_group_names(user))

    @classmethod
    def respond(cls, request):
        """One request to the endpoint, already narrowed to what the user may see."""
        # The same route serves the "+" popup, so a lookup that opts in
        # needs no second URL and no second screen.
        if request.GET.get("create"):
            return cls.create_response(request)
        if request.GET.get("edit"):
            return cls.edit_response(request)

        term = request.GET.get("q", "").strip()[: cls.max_term_length]
        try:
            page = max(1, int(request.GET.get("page", 1)))
        except (TypeError, ValueError):
            page = 1

        size = cls.page_size if term else cls.initial_limit
        start = (page - 1) * size
        # One extra row, so "is there another page" is answered without a
        # second COUNT query over the whole table.
        # Narrowed outside get_queryset so its (term, user) signature --
        # the one HOOKS enforces and every override is written against --
        # does not change. An override therefore cannot forget to apply it.
        qs = cls.narrowed(cls.get_queryset(term, request.user), request.GET)
        rows = list(qs[start : start + size + 1])
        more = len(rows) > size
        similar = False
        if term and page == 1 and not rows:
            rows = cls.nearest(term, request.user, request.GET)
            similar = bool(rows)

        results = [cls.get_row(obj) for obj in rows[:size]]
        if cls.unique_labels:
            seen = set()
            results = [
                row for row in results
                if not (row["text"] in seen or seen.add(row["text"]))
            ]

        return JsonResponse({"results": results, "more": more, "similar": similar})


class BloxFilters:
    """A filter bar over the screen's own queryset.

        class InvoiceList(BloxSearch, BloxFilters, BloxListView):
            model = Invoice
            filters = ["customer", "status", "issue_date"]
            lookups = {"customer": CustomerLookup}

    Listed before the view class for the same reason as BloxSearch: this
    narrows what `get_queryset` returns, so it has to run before the class
    that fetches the rows. Listed after, it silently does nothing.

    Filters chain -- every active one is ANDed, and each clears on its own.
    """

    #: Model field names to offer. The control is worked out from the field,
    #: so a screen names the field once and nothing describes its type twice.
    #: Empty means no bar at all.
    filters = ()

    #: Field name -> BloxLookup, so an FK filter gets the type-to-search
    #: dropdown instead of a select listing every row. Shared with the form
    #: mixin's attribute of the same name.
    lookups = {}

    #: 0 is Monday (ISO). Move to 6 for a Sunday week without touching the
    #: date maths.
    week_starts_on = 0

    #: Longest value a text filter accepts. Past it the rest is cut off.
    text_filter_max_length = 100

    #: Filter name -> the value it starts on, e.g. {"date": "today"}, or for
    #: a number {"amount": "1000..5000"} ("1000.." is at least 1000). A screen
    #: whose useful view is a slice rather than the whole table opens on that
    #: slice: attendance is 11,979 rows and 480 pages unfiltered, and no one
    #: wants any of them except one day's.
    #:
    #: Three states, not two. Key absent means "not chosen yet" and takes the
    #: default; key present but empty means "chosen to be nothing" and filters
    #: nothing; key present with a value is that value. Without the middle one
    #: a default could never be cleared -- the pill's x drops the key, and an
    #: absent key would put the default straight back.
    filter_defaults = {}

    #: Filter name -> a control other than the default one for its type,
    #: either "strip" or a dict of options for it.
    #:
    #:     filter_styles = {"date": "strip"}
    #:     filter_styles = {"date": {"style": "strip", "future": False}}
    #:
    #: Only "strip" exists: a date filter drawn as a scrollable row of days,
    #: for a screen read one day at a time. Attendance is the case -- a
    #: dropdown of Today/This week/This month cannot say "the 8th".
    #:
    #: `future: False` makes days after today unclickable. Opt-in, not the
    #: rule: attendance cannot be recorded for a day that has not happened,
    #: but an indent's delivery date is a filter you would only ever point
    #: forwards.
    filter_styles = {}

    #: Filter name -> {"kind": ..., "label": ...} for a control the model has
    #: no field for. The screen interprets it; nothing is applied to the
    #: queryset, because there is no column to apply it to.
    #:
    #: The attendance board is the case: it lists contractors and needs a day
    #: picker, but a contractor has no date. Without this the filter is
    #: skipped in silence -- resolve_path returns None and the control simply
    #: never renders, which looks like a typo you cannot find.
    virtual_filters = {}

    def filter_lookup(self, name):
        """The lookup for a filter, from either shape `lookups` takes.

        A form's `{"lookup": X, "create": True}` shape too, so a screen that
        shares one `lookups` between its form and its filter bar does not
        crash the bar.
        """
        spec = self.lookups.get(name)
        return spec.get("lookup") if isinstance(spec, dict) else spec

    def get_filter_style(self, name):
        """The style options for `name`, as a dict. {} means the default control."""
        style = self.filter_styles.get(name)
        if not style:
            return {}
        if isinstance(style, str):
            return {"style": style}
        return dict(style)

    def get_filter_specs(self):
        """One description per declared filter, resolved against the model.

        Built once per request. `get_queryset` and `get_context_data` both
        need them, and resolving an FK filter's label is a query -- rebuilding
        meant fetching the same customer three times to draw one pill.

        A name that is not a field, or is a field with no sensible control, is
        skipped rather than raising -- a screen keeps working while a filter is
        being renamed.
        """
        if hasattr(self, "_filter_specs"):
            return self._filter_specs
        specs = []
        for name in self.filters:
            # A filter on a hidden field would show its values as options and
            # let the user narrow by them, so it goes with the column.
            if self.is_hidden_path(name):
                continue
            # `name` may be a path across relations -- "contractor__project"
            # -- so it is walked rather than looked up on this model alone.
            virtual = self.virtual_filters.get(name)
            if virtual:
                field, spans_many = None, False
                kind = virtual.get("kind", "date")
            else:
                field, spans_many = resolve_path(self.model, name)
                if field is None:
                    continue
                kind = control_kind(field)
                if kind is None:
                    continue

            has_default = name in self.filter_defaults
            # A date filter owns its two range inputs, and a strip owns the
            # month it is scrolled to as well -- all of them go when it clears.
            # Leaving `_from` behind would re-apply half the range the moment
            # any other filter changed.
            # A number filter is only its two boxes: `amount_min`, `amount_max`.
            keys = [name]
            # The keys a defaulted filter sets to empty when cleared; the rest
            # of `keys` are dropped.
            blank = [name]
            if kind == "date":
                keys += [f"{name}_from", f"{name}_to", f"{name}_month"]
            elif kind == "number":
                keys = blank = [f"{name}_min", f"{name}_max"]

            if kind == "number":
                # Either box present counts as chosen, so an emptied pair
                # with a default stays empty rather than the default coming back.
                if any(k in self.request.GET for k in keys):
                    low, high = (self.request.GET.get(k, "").strip() for k in keys)
                else:
                    low, high = number_range(str(self.filter_defaults.get(name, "")))
                value = f"{low}{RANGE_SEP}{high}" if (low or high) else ""
            elif name in self.request.GET:
                value = self.request.GET.get(name, "").strip()
            else:
                value = str(self.filter_defaults.get(name, "")).strip()
            spec = {
                "name": name,
                "field": field,
                "kind": kind,
                # A path through a to-many matches once per related row, so
                # the filtered queryset has to be de-duplicated.
                "multi": spans_many,
                "label": virtual.get("label", name) if virtual else field.verbose_name,
                # A virtual filter narrows nothing on its own; the screen reads
                # it and decides what it means.
                "virtual": bool(virtual),
                "value": value,
                "keys": keys,
                "blank": blank,
                # A defaulted filter clears to empty rather than to absent.
                "has_default": has_default,
                "clear_href": (
                    url_with(self.request, **{
                        k: ("" if k in blank else None) for k in keys})
                    if has_default
                    else url_without(self.request, *keys)
                ),
            }

            if kind == "date":
                spec["style_opts"] = self.get_filter_style(name)
                spec["style"] = spec["style_opts"].get("style")
                spec["presets"] = DATE_PRESETS
                spec["start"] = self.request.GET.get(f"{name}_from", "").strip()
                spec["end"] = self.request.GET.get(f"{name}_to", "").strip()
                spec["range"] = self.get_date_value(spec)
                if spec["style"] == "strip":
                    spec["strip"] = self.build_date_strip(spec)
            elif kind == "choice":
                spec["choices"] = list(field.choices or YES_NO)
            elif kind == "text":
                spec["max_length"] = self.text_filter_max_length
            elif kind == "number":
                spec["low"], spec["high"] = number_range(value)
                # An integer column gets whole-number boxes, so the browser
                # refuses "10.5" instead of the server dropping it unseen.
                spec["step"] = "1" if isinstance(field, models.IntegerField) else "any"
            elif kind == "file":
                spec["choices"] = FILE_CHOICES
            else:
                lookup = self.filter_lookup(name)
                spec["lookup_url"] = reverse(lookup.url_name) if lookup else None
                spec["placeholder"] = (lookup.placeholder if lookup else None) or "Any"
                # Without a lookup the control is a plain select, so it needs
                # every row as an option. With one it needs only what is
                # selected; the dropdown fetches the rest.
                spec["options"] = (
                    None if lookup else field.related_model._default_manager.all()
                )
                spec["selected_label"] = self.get_filter_display(spec) if value else ""
            specs.append(spec)
        self._filter_specs = specs
        return specs

    def get_create_params(self):
        """Carry the active filters into the New button.

        Filtered to one project and pressing New meant picking that project
        again on the form -- the screen knew it and threw it away. The create
        screen's `prefill_fields` still decides what is used, so a filter it
        does not name is carried in the URL and ignored, and a create screen
        that names nothing is unaffected.

        Date, number and file filters are left out. Their value is not a
        field value -- a preset word like "week", a range like "10..50", or
        "has a file" -- so a field seeded with one shows nothing or the wrong
        thing while the URL claims a value.
        """
        params = super().get_create_params()
        for spec in self.get_filter_specs():
            if spec["kind"] in ("fk", "choice", "text") and spec["value"]:
                params[spec["name"]] = spec["value"]
        return params

    def build_date_strip(self, spec):
        """A month of days, each a link that filters to that one day.

        Links, not click handlers: every day is a real URL, so the strip works
        with JavaScript off and a day can be bookmarked or shared. Click
        events would mean no keyboard, no middle-click and nothing in the
        address bar to send anyone.

        The month shown is its own query key, so paging back through months
        does not change what is filtered until a day is actually picked.
        """
        name = spec["name"]
        today = timezone.localdate()
        allow_future = spec["style_opts"].get("future", True)
        chosen = date_range(spec["range"], self.week_starts_on)
        # Only a single day lights up a cell. A week or a month is a range the
        # strip cannot represent, and highlighting one end would misdescribe it.
        selected = chosen[0] if chosen and chosen[0] and chosen[0] == chosen[1] else None

        anchor = parse_month(self.request.GET.get(f"{name}_month", ""))
        anchor = anchor or (selected or today).replace(day=1)
        days, prev, nxt = month_days(anchor)
        # Trimmed, not dimmed. Twenty greyed cells after today is a swipe into
        # nothing; ending the strip at today makes the last day the wall you
        # hit, which is what a counter of days that happened should do.
        if not allow_future:
            days = [d for d in days if d <= today]

        def day_href(day):
            # The same grammar the bar's own custom range submits, so the
            # controls and the strip always agree on what is applied.
            return url_with(self.request, **{
                name: "custom",
                f"{name}_from": day.isoformat(),
                f"{name}_to": day.isoformat(),
                f"{name}_month": None,
            })

        # With the future blocked there is nothing past this month to show, so
        # the arrow goes dead rather than walking into an empty strip.
        next_allowed = allow_future or nxt <= today.replace(day=1)

        return {
            "label": anchor.strftime("%B %Y"),
            "prev_href": url_with(self.request, **{f"{name}_month": prev.strftime("%Y-%m")}),
            "next_href": (
                url_with(self.request, **{f"{name}_month": nxt.strftime("%Y-%m")})
                if next_allowed
                else None
            ),
            "today_href": url_with(self.request, **{
                name: "today", f"{name}_from": None, f"{name}_to": None,
                f"{name}_month": None,
            }),
            "days": [
                {
                    "date": day,
                    "num": day.day,
                    "weekday": day.strftime("%a"),
                    "today": day == today,
                    "selected": day == selected,
                    "future": day > today,
                    "href": day_href(day),
                }
                for day in days
            ],
        }

    def get_date_value(self, spec):
        """The single value the date parser understands.

        A preset submits on its own. "custom" arrives as the two suffixed
        inputs, which are folded into one `start..end` string here so there is
        exactly one parser and one pill, whatever the form sent.
        """
        if spec["value"] != "custom":
            return spec["value"]
        start, end = spec["start"], spec["end"]
        return f"{start}{RANGE_SEP}{end}" if (start or end) else ""

    def resolve_filter(self, spec):
        """The usable value for `spec`, or None if it cannot be applied.

        One place decides this, because "is it applied" and "does it get a
        pill" have to be the same answer. Split across two methods they drift:
        a pill for a filter being ignored claims the list is narrower than it
        is, and an applied filter with no pill leaves an empty table with
        nothing on screen explaining why.
        """
        value = spec["value"]
        if not value:
            return None
        if spec["kind"] == "date":
            return date_range(spec["range"], self.week_starts_on)
        if spec["kind"] in ("choice", "file"):
            return value if value in dict(spec["choices"]) else None
        if spec["kind"] == "number":
            # Each end on its own: "abc" in Max drops Max and keeps Min,
            # rather than a typo in one box silently undoing the other.
            ends = []
            for text in (spec["low"], spec["high"]):
                try:
                    ends.append(spec["field"].to_python(text) if text else None)
                except Exception:
                    ends.append(None)
            return tuple(ends) if any(e is not None for e in ends) else None
        if spec["kind"] == "text":
            # Capped for the same reason as the search box: the value is a
            # LIKE '%...%' and arrives in the URL at any length.
            return value[: self.text_filter_max_length] or None
        try:
            # Coerce here, not at query time: filtering a pk column on "abc"
            # raises when the queryset is evaluated, which happens inside
            # template rendering and surfaces as a 500 on a hand-edited URL.
            return spec["field"].target_field.to_python(value)
        except Exception:
            return None

    def get_filter_display(self, spec):
        """The human-readable value for a pill: `Acme Ltd`, not `3`."""
        value = spec["value"]
        if spec["kind"] == "date":
            return date_label(spec["range"], self.week_starts_on)
        if spec["kind"] in ("choice", "file"):
            return dict(spec["choices"]).get(value, value)
        if spec["kind"] == "number":
            low, high = (
                None if v is None else (format_number(v) or str(v))
                for v in (self.resolve_filter(spec) or (None, None))
            )
            if low is not None and high is not None:
                return f"{low} – {high}"
            return f"at least {low}" if low is not None else f"up to {high}"
        if spec["kind"] == "text":
            return f"contains “{value[: self.text_filter_max_length]}”"

        lookup = self.filter_lookup(spec["name"])
        if lookup:
            obj = lookup.get_object(value)
        else:
            obj = spec["field"].related_model._default_manager.filter(pk=value).first()
        # A row deleted since the link was made still filters -- and still
        # returns nothing -- so it needs a pill the user can clear, not a
        # silently empty table.
        return lookup.get_label(obj) if (lookup and obj) else str(obj) if obj else f"#{value}"

    def filter_queryset(self, qs, spec):
        """Apply one filter, or return the queryset untouched if it cannot be."""
        resolved = self.resolve_filter(spec)
        if resolved is None:
            return qs
        if spec["kind"] == "date":
            qs = qs.filter(**date_filter_kwargs(spec["field"], *resolved, path=spec["name"]))
        elif spec["kind"] == "text":
            qs = qs.filter(**{f"{spec['name']}__icontains": resolved})
        elif spec["kind"] == "number":
            low, high = resolved
            if low is not None:
                qs = qs.filter(**{f"{spec['name']}__gte": low})
            if high is not None:
                qs = qs.filter(**{f"{spec['name']}__lte": high})
        elif spec["kind"] == "file":
            # An empty FileField is stored as "" and sometimes as NULL, so
            # "No file" matches both. "Has a file" is `> ""`, which neither
            # passes; an exclude() would misread a path through a to-many.
            n = spec["name"]
            if resolved == "1":
                qs = qs.filter(**{f"{n}__gt": ""})
            else:
                qs = qs.filter(Q(**{f"{n}__isnull": True}) | Q(**{n: ""}))
        else:
            qs = qs.filter(**{spec["name"]: resolved})
        return qs.distinct() if spec["multi"] else qs

    def get_queryset(self):
        qs = super().get_queryset()
        for spec in self.get_filter_specs():
            if spec["virtual"]:
                continue
            qs = self.filter_queryset(qs, spec)
        return qs

    def get_filter_dates(self, name):
        """(start, end) for a date filter by name, or None.

        How a screen reads a virtual date: the strip and the pill are already
        driven by the spec, and this hands the same resolved value to whatever
        the screen wants to do with it.
        """
        for spec in self.get_filter_specs():
            if spec["name"] == name and spec["kind"] == "date":
                return date_range(spec["range"], self.week_starts_on)
        return None

    def get_clear_all_href(self, specs):
        """Clear every filter, including the ones that have a default.

        Dropping a defaulted key would put its default back, so "Clear all"
        would leave a pill standing -- it has to blank those keys instead.
        """
        dropped = [key for s in specs for key in s["keys"] if not s["has_default"]]
        params = self.request.GET.copy()
        for key in (*dropped, getattr(self, "search_param", "q"), "page"):
            params.pop(key, None)
        for s in specs:
            if s["has_default"]:
                for key in s["keys"]:
                    if key in s["blank"]:
                        params[key] = ""
                    else:
                        params.pop(key, None)
        rest = params.urlencode()
        return f"?{rest}" if rest else "?"

    def get_filter_pills(self, specs):
        """Active filters, search term included, each with its own clear link."""
        pills = []
        term = self.request.GET.get(getattr(self, "search_param", "q"), "").strip()
        search_fields = getattr(self, "get_search_fields", lambda: ())()
        if search_fields and term:
            pills.append(
                {
                    "label": "Search",
                    "value": term,
                    "clear_href": url_without(self.request, self.search_param),
                }
            )
        for spec in specs:
            if self.resolve_filter(spec) is None:
                continue
            shown = spec.get("selected_label") or self.get_filter_display(spec)
            pills.append(
                {"label": spec["label"], "value": shown, "clear_href": spec["clear_href"]}
            )
        return pills

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        if not self.filters:
            return ctx
        specs = self.get_filter_specs()
        pills = self.get_filter_pills(specs)
        ctx["filters"] = specs
        ctx["filter_pills"] = pills
        ctx["filters_clear_all"] = self.get_clear_all_href(specs)
        return ctx


class BloxLinks(BloxCarry):
    """A fixed row of buttons to sibling screens, drawn above the list.

    Declare the same list on every screen in the flow. `carry` keeps the
    project filter across the hop; without it Indents -> Purchase orders
    lands on every project's orders.

    Empty by default -- no strip, no error.
    """

    #: Dicts of:
    #:
    #:   label        required, the button text
    #:   url_name     required, the route it opens. Reversed with no
    #:                arguments -- these point at list screens, not records.
    #:   icon         optional name from bcore.icons.ICONS. An unknown name
    #:                renders as itself, so an emoji works and a typo shows
    #:                up on screen instead of vanishing.
    #:   tint         optional 0-7 into the palette in blox/base.html,
    #:                colouring the icon tile the same way a sidebar entry's
    #:                does. Left out, the button is neutral.
    #:   params       optional dict of static query values.
    #:   carry        optional list of query keys copied from this request.
    #:   allow_groups optional group names, any one of which sees the button.
    #:
    #: Order here is the order on screen.
    links = ()

    def get_links(self):
        """The strip, resolved against this request."""
        out = []
        match = getattr(self.request, "resolver_match", None)
        here = getattr(match, "url_name", None)
        for spec in self.links:
            if not self.link_permitted(spec):
                continue
            href = reverse(spec["url_name"])
            query = {**(spec.get("params") or {}), **self.carry_params(spec)}
            if query:
                href = f"{href}?{urlencode(query)}"
            tint = spec.get("tint")
            out.append({
                "label": spec["label"],
                "href": href,
                "icon": spec.get("icon"),
                # Resolved here, not in the template. `{% if link.tint %}`
                # would drop tint 0 -- it is falsy -- and the first colour in
                # the palette would silently render as no colour at all.
                "tint_class": "" if tint is None else f"tint-{tint}",
                "current": spec["url_name"] == here,
            })
        return out

    def link_permitted(self, spec):
        """Whether this user sees the button.

        Named on the link because bcore holds a route name, not the target
        view class, so it cannot read the target's own allow_groups. The rule
        is written twice: change the target's and change this too.
        """
        groups = spec.get("allow_groups")
        if not groups:
            return True
        user = self.request.user
        if not user.is_authenticated:
            return False
        return user.is_superuser or bool(set(groups) & user_group_names(user))


class BloxCalendar:
    """A calendar tab on a list: month, week or day, with the records of the
    chosen day listed beside it.

        class ProjectList(BloxListView):
            model = Project
            calendar_start = "start_date"
            calendar_end = "end_date"      # optional

    Already mixed into BloxListView. No `calendar_start`, no tab -- the screen
    is unchanged.

    Everything is a link: the view, the period and the picked day are query
    keys, so a calendar position can be bookmarked and the filter bar, search
    and scoping narrow it exactly as they narrow the table.
    """

    #: Date or datetime field a record starts on. A DateTimeField also gets
    #: the hour grid on the week and day views.
    calendar_start = None

    #: Field it ends on. Set, a record covering several days draws as one bar
    #: across them. None, every record sits on its start day.
    calendar_end = None

    #: The query keys this owns. `view` picks the tab; the rest only mean
    #: anything on the calendar one.
    CALENDAR_KEYS = ("view", "cal", "cal_at", "cal_day")

    def calendar_available(self):
        # Where a bar sits is the date, so a hidden date field cannot have a
        # calendar -- the tab would show the value the column hides.
        hidden = getattr(self, "hidden_names", lambda: set())()
        return bool(self.calendar_start) and not (
            {self.calendar_start, self.calendar_end} & hidden)

    def calendar_active(self):
        return self.calendar_available() and self.request.GET.get("view") == "calendar"

    def calendar_field(self, name):
        return self.model._meta.get_field(name) if name else None

    def calendar_has_time(self):
        return isinstance(self.calendar_field(self.calendar_start), DateTimeField)

    def calendar_state(self):
        """Mode, the period it shows, and the picked day. Built once a request.

        A bad `cal_at` or `cal_day` on a hand-edited URL falls back to today and
        no pick rather than raising.
        """
        if hasattr(self, "_calendar_state"):
            return self._calendar_state
        get = self.request.GET
        mode = get.get("cal") if get.get("cal") in cal.MODES else "month"
        today = timezone.localdate()
        anchor = parse_date(get.get("cal_at", "")) or today
        span = cal.period(mode, anchor, getattr(self, "week_starts_on", 0))
        if mode == "day":
            picked = anchor
        else:
            picked = parse_date(get.get("cal_day", ""))
            if picked and not span["first"] <= picked <= span["last"]:
                picked = None
        self._calendar_state = {"mode": mode, "anchor": anchor, "today": today,
                                "picked": picked, **span}
        return self._calendar_state

    def calendar_q(self, first, last):
        """Records overlapping `first`..`last`.

        One that started before the period and is still running is in it --
        filtering on the start alone would drop a three-month project from
        every month but its first.
        """
        def lookup(name, op):
            suffix = "__date" if isinstance(self.calendar_field(name), DateTimeField) else ""
            return f"{name}{suffix}__{op}"

        start = self.calendar_start
        q = Q(**{lookup(start, "lte"): last})
        if not self.calendar_end:
            return q & Q(**{lookup(start, "gte"): first})
        end = self.calendar_end
        return q & (Q(**{lookup(end, "gte"): first})
                    | Q(**{f"{end}__isnull": True, lookup(start, "gte"): first}))

    def get_queryset(self):
        qs = super().get_queryset()
        if self.calendar_active():
            state = self.calendar_state()
            qs = qs.filter(self.calendar_q(state["first"], state["last"]))
        return qs

    def get_paginate_by(self, queryset):
        # The calendar shows the whole period. Paged, page two of a month would
        # be a second month grid with different bars on the same days.
        if self.calendar_active():
            return None
        return super().get_paginate_by(queryset)

    def calendar_entries(self, object_list):
        """Records reduced to what the layout reads, plus what a bar draws."""
        layout = self.get_card_layout()
        entries = []
        for obj in object_list:
            e = cal.entry(obj, getattr(obj, self.calendar_start),
                          getattr(obj, self.calendar_end) if self.calendar_end else None)
            if e is None:
                continue
            label = self.get_cell(obj, layout["title"]) if layout["title"] else obj
            label = "—" if label is None else str(label)
            e["label"] = label
            e["sub"] = self.get_cell(obj, layout["subtitle"]) if layout["subtitle"] else ""
            e["href"] = self.get_row_href(obj)
            # Same hash as a card's icon tile, so a record is one colour on both.
            e["tint"] = zlib.crc32(label.encode()) % 8
            e["when"] = cal.when_label(e)
            entries.append(e)
        return entries

    def calendar_href(self, **kwargs):
        return url_with(self.request, **kwargs)

    def build_month(self, state, entries):
        picked, today = state["picked"], state["today"]
        weeks = []
        first = state["first"]
        while first <= state["last"]:
            last = first + 6 * cal.DAY
            bars, hidden, _ = cal.lay_bars(entries, first, last, cal.MONTH_LANES)
            for b in bars:
                # Row 1 is the day number.
                b["gcol"], b["grow"] = b["col"], b["lane"] + 2
            days = []
            for i, day in enumerate(cal.days_between(first, last)):
                href = self.calendar_href(cal_day=day.isoformat())
                days.append({"date": day, "num": day.day, "col": i + 1,
                             "out": day.month != state["month"],
                             "today": day == today, "picked": day == picked,
                             "href": href, "more": hidden[i]})
            weeks.append({"days": days, "bars": bars})
            first += 7 * cal.DAY
        names = [d.strftime("%a") for d in cal.days_between(state["first"],
                                                             state["first"] + 6 * cal.DAY)]
        return {"weekdays": names, "weeks": weeks}

    def build_grid(self, state, entries):
        """Week or day: an all-day strip of bars over an hour grid.

        A model with dates only gets the strip alone, every lane drawn -- there
        are no hours to put anything on.
        """
        has_time = self.calendar_has_time()
        days = cal.days_between(state["first"], state["last"])
        picked, today = state["picked"], state["today"]
        untimed = [e for e in entries if not e["timed"]]
        bars, _, lanes = cal.lay_bars(untimed, days[0], days[-1])
        for b in bars:
            # Column 1 is the hour gutter.
            b["gcol"], b["grow"] = b["col"] + 1, b["lane"] + 1
        heads = [{"date": d, "col": i + 1, "wd": d.strftime("%a"), "num": d.day,
                  "today": d == today, "picked": d == picked,
                  "href": self.calendar_href(cal_day=d.isoformat())}
                 for i, d in enumerate(days)]
        grid = {"days": heads, "bars": bars, "lanes": lanes, "has_time": has_time}
        if not has_time:
            return grid
        cols, earliest = [], None
        now = timezone.localtime()
        for d in days:
            blocks = cal.lay_timed(entries, d)
            for b in blocks:
                h = b["entry"]["start"].hour
                earliest = h if earliest is None else min(earliest, h)
            cols.append({
                "date": d, "blocks": blocks,
                "now": cal.pct((now.hour * 60 + now.minute) / 1440 * 100) if d == today else None,
            })
        grid["cols"] = cols
        grid["hours"] = [f"{h:02d}:00" for h in range(24)]
        # Open on the working day, or earlier when something starts before it.
        grid["scroll_hour"] = 7 if earliest is None else max(0, min(7, earliest - 1))
        return grid

    def build_panel(self, state, entries):
        """The list beside the calendar: the picked day, else the whole period."""
        picked = state["picked"]
        if picked:
            shown = [e for e in entries if cal.covers(e, picked)]
            heading = cal.date_heading(picked, state["today"])
        else:
            shown = entries
            heading = state["label"]
        # All-day and multi-day first on each day, then the timed ones by clock.
        shown = sorted(shown, key=lambda e: (
            e["first"], e["timed"], e["start"].strftime("%H%M") if e["timed"] else ""))
        rows = self.get_rows([e["obj"] for e in shown])
        items = [{"entry": e, "row": r} for e, r in zip(shown, rows)]
        return {
            "heading": heading,
            "items": items,
            "picked": picked,
            "all_href": (self.calendar_href(cal_day=None)
                         if picked and state["mode"] != "day" else None),
            "day_href": (self.calendar_href(cal="day", cal_at=picked.isoformat(), cal_day=None)
                         if picked and state["mode"] != "day" else None),
        }

    def build_calendar(self, object_list):
        state = self.calendar_state()
        entries = self.calendar_entries(object_list)
        mode = state["mode"]
        focus = state["picked"] or state["anchor"]
        ctx = {
            "mode": mode,
            "label": state["label"],
            "prev_href": self.calendar_href(cal_at=state["prev"].isoformat(), cal_day=None),
            "next_href": self.calendar_href(cal_at=state["next"].isoformat(), cal_day=None),
            "today_href": self.calendar_href(cal_at=None, cal_day=None),
            "modes": [
                {"key": key, "label": key.capitalize(), "on": key == mode,
                 "href": self.calendar_href(
                     cal=key, cal_at=focus.isoformat(),
                     cal_day=(state["picked"].isoformat()
                              if state["picked"] and key != "day" else None))}
                for key in ("day", "week", "month")
            ],
            "panel": self.build_panel(state, entries),
        }
        if mode == "month":
            ctx["month"] = self.build_month(state, entries)
        else:
            ctx["grid"] = self.build_grid(state, entries)
        return ctx

    def get_calendar_tabs(self):
        on = self.calendar_active()
        return [
            {"label": "Table", "on": not on,
             "href": self.calendar_href(**{k: None for k in self.CALENDAR_KEYS})},
            {"label": "Calendar", "on": on, "href": self.calendar_href(view="calendar")},
        ]

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        if not self.calendar_available():
            return ctx
        ctx["calendar_tabs"] = self.get_calendar_tabs()
        if self.calendar_active():
            ctx["calendar"] = self.build_calendar(ctx["object_list"])
            # The filter bar is a GET form and submits only its own fields;
            # without these a search on the calendar lands back on the table.
            ctx["calendar_keep"] = [(k, self.request.GET[k]) for k in self.CALENDAR_KEYS
                                    if self.request.GET.get(k)]
        return ctx


class BloxActionRules:
    """Who may run an action, whether a record is in the state for it, and
    running it. Shared by the detail page's buttons (BloxActions) and the
    list's bulk actions (BloxBulk), so the two cannot disagree about a rule.
    """

    def object_action_permitted(self, spec, user):
        """Whether this user may run it at all. Checked again on POST.

        Not drawing the button hides nothing -- the form is three fields and
        anyone who can open the screen can replay the POST. The render-time
        call is cosmetic; this one is the check.
        """
        groups = spec.get("groups")
        if not groups or user.is_superuser:
            return True
        return bool(set(groups) & user_group_names(user))

    def object_action_applies(self, spec, obj):
        """Whether the record is still in the state the action is for.

        Read on POST as well as at render, which is what stops a double tap
        or a back-button resubmit from running it twice -- and, where the
        action notifies, from sending the same message again.
        """
        for field, expected in (spec.get("when") or {}).items():
            allowed = expected if isinstance(expected, (list, tuple, set)) else [expected]
            if getattr(obj, field) not in allowed:
                return False
        return True

    def run_object_action(self, spec, obj):
        fields = spec.get("set") or {}
        for field, value in fields.items():
            setattr(obj, field, value)
        if fields:
            obj.save(update_fields=list(fields))
        self.after_object_action(spec, obj)
        self.notify_object_action(spec, obj)

    def after_object_action(self, spec, obj):
        """The screen's hook for anything else the action should do."""

    def notify_object_action(self, spec, obj):
        """Send the spec's `notify`, if it has one.

        Duck-typed on `send(obj=, actor=)` rather than imported. Naming the
        app that supplies notifications would make every project installing
        the framework carry it too, so the spec brings its own object and
        bcore only calls it.

        `actor` is who pressed the button, passed so a notification can leave
        them out of its own audience.

        Swallowed and logged, like a form view's: the record is saved and the
        page is about to say so, and raising here would show a 500 for a
        change that actually went through.
        """
        notification = spec.get("notify")
        if notification is None:
            return
        from django.db import transaction

        # After the commit: a bulk row or an import inside a transaction that
        # is rolled back must not have notified anyone. Outside a transaction
        # this runs at once.
        actor = self.request.user
        transaction.on_commit(lambda: self.send_action_notification(spec, obj, notification, actor))

    def send_action_notification(self, spec, obj, notification, actor):
        try:
            notification.send(obj=obj, actor=actor)
        except Exception:
            logger.exception(
                "%s: notify failed for action %r on %s %s",
                type(self).__name__, spec["key"], type(obj).__name__, obj.pk,
            )


class BloxBulk(BloxActionRules):
    """Tick rows on a list and run one action on all of them.

        class IndentList(BloxListView):
            bulk_actions = [
                {"key": "approve", "label": "Approve", "style": "good",
                 "set": {"status": Indent.Status.APPROVED},
                 "when": {"status": Indent.Status.REQUESTED},
                 "groups": BACK_OFFICE, "notify": IndentApproved},
            ]
            bulk_delete = True

    The same spec as a detail page's `object_actions`, run by the same rules.
    Every ticked row is fetched again through this list's own get_queryset,
    so a pk posted by hand from outside the user's scope is not found, and
    `groups` and `when` are checked again for each row. Rows are saved one at
    a time, so field history and notifications fire for each -- a
    queryset.update() would skip both.

    What cannot be done is skipped and counted, the rest goes through, and
    the page says which: "Approve: 12 done, 3 skipped (already done)".
    """

    #: What the bar offers. Each entry is either
    #:   "approve"   the key of an action on this list's detail screen (the
    #:               routed BloxActions screen behind detail_url_name) -- run
    #:               by that screen for each row, so its access, scoping,
    #:               `when`, after_object_action and notify all apply exactly
    #:               as pressing the button on each record would; or
    #:   {...}       a list-only action, the shape of object_actions.
    #: Prefer the key wherever the detail page has the action: a copy here is
    #: one that would miss whatever the detail screen does after it.
    bulk_actions = ()

    #: Offer Delete on ticked rows. Opt-in: deleting many records at once is
    #: a different decision from deleting one. Each row is deleted by the
    #: list's own delete screen (`delete_url_name`) -- its access rule, its
    #: row scoping and its before_delete / after_delete -- exactly as the
    #: row's Delete button would. A list with no delete screen cannot have
    #: it: blox.E009.
    bulk_delete = False

    #: Most rows one action takes. Selection is one page at a time anyway;
    #: this is the guard against a hand-made POST naming the whole table.
    bulk_max = 500

    DELETE = "delete"

    def bulk_delete_screen(self):
        """The routed BloxDeleteView behind `delete_url_name`, or None."""
        from .nav import routes

        name = getattr(self, "delete_url_name", None)
        if not name:
            return None
        return next((cls for cls, names in routes().items()
                     if name in names and isinstance(cls, type)
                     and issubclass(cls, BloxDeleteView)), None)

    def bulk_delete_allowed(self):
        """Delete on the bar: switched on, the row's Delete admitted by
        action_groups, and the delete screen's own access rule passed."""
        if not self.bulk_delete or not self.action_permitted("delete"):
            return False
        screen = self.bulk_delete_screen()
        if screen is None:
            return False
        check = getattr(screen, "has_access", None)
        return check(screen(), self.request.user) if callable(check) else True

    def bulk_detail_screen(self):
        """The routed BloxActions detail screen behind `detail_url_name`."""
        from .nav import routes

        name = getattr(self, "detail_url_name", None)
        if not name:
            return None
        return next((cls for cls, names in routes().items()
                     if name in names and isinstance(cls, type)
                     and issubclass(cls, BloxActions)), None)

    def resolve_bulk(self, entry):
        """(spec, runner screen class or None), or (None, None) if unusable.

        A string is looked up on the detail screen and run by it; a dict is
        this list's own and run here.
        """
        if not isinstance(entry, str):
            return entry, None
        screen = self.bulk_detail_screen()
        if screen is None:
            return None, None
        spec = next((s for s in screen.object_actions if s["key"] == entry), None)
        return (spec, screen) if spec else (None, None)

    def bulk_runner(self, screen):
        """An instance to check rules on: the detail screen, or this list."""
        if screen is None:
            return self
        view = screen()
        view.setup(self.request)
        return view

    def bulk_entry_allowed(self, spec, screen):
        user = self.request.user
        if screen is not None:
            check = getattr(screen, "has_access", None)
            if callable(check) and not check(screen(), user):
                return False
        return self.bulk_runner(screen).object_action_permitted(spec, user)

    def get_bulk_actions(self):
        """The bar's buttons for this user."""
        out = []
        for entry in self.bulk_actions:
            spec, screen = self.resolve_bulk(entry)
            if spec is not None and self.bulk_entry_allowed(spec, screen):
                out.append({"key": spec["key"], "label": spec["label"],
                            "style": spec.get("style", ""), "confirm": ""})
        if self.bulk_delete_allowed():
            out.append({"key": self.DELETE, "label": "Delete", "style": "bad",
                        "confirm": "Delete the selected records? This cannot be undone."})
        return out

    def find_bulk_action(self, key):
        """(spec, runner screen class or None) for the posted key, or (None, None)."""
        if key == self.DELETE:
            return ({"key": self.DELETE, "label": "Delete"}, None) if self.bulk_delete_allowed() \
                else (None, None)
        for entry in self.bulk_actions:
            spec, screen = self.resolve_bulk(entry)
            if spec is not None and spec["key"] == key:
                return (spec, screen) if self.bulk_entry_allowed(spec, screen) else (None, None)
        return None, None

    def selected_pks(self, request):
        """The ticked pks that are valid for this model. A malformed one is
        dropped here: filtering an integer pk on "abc" raises when the
        queryset runs."""
        field = self.model._meta.pk
        out = set()
        for raw in request.POST.getlist("pk"):
            try:
                out.add(field.to_python(raw))
            except Exception:
                continue
        return out

    @blox_post("bulk")
    def post_bulk(self, request, *args, **kwargs):
        from collections import Counter

        from django.contrib import messages
        from django.db import transaction

        back = redirect(request.get_full_path())
        spec, runner_screen = self.find_bulk_action(request.POST.get("action"))
        if spec is None:
            raise PermissionDenied
        pks = self.selected_pks(request)
        if not pks:
            messages.info(request, "Nothing was selected.")
            return back
        if len(pks) > self.bulk_max:
            messages.error(request, f"{len(pks)} rows were selected; one action takes at most "
                                    f"{self.bulk_max}. Select fewer and try again.")
            return back

        # Through this list's own queryset: scope, role scope and the screen's
        # own narrowing all apply, so a pk the user cannot see is not found.
        rows = list(self.get_queryset().filter(pk__in=pks).order_by().distinct())
        done, skipped = 0, Counter()
        skipped["not found"] = len(pks) - len(rows)
        delete_screen = self.bulk_delete_screen() if spec["key"] == self.DELETE else None
        for obj in rows:
            if delete_screen is not None:
                # The delete screen does it, as its own button would: its
                # queryset (its scoping), then delete_record (its hooks).
                view = delete_screen()
                view.setup(request, pk=obj.pk)
                target = view.get_queryset().filter(pk=obj.pk).first()
                if target is None:
                    skipped["not found"] += 1
                    continue
                view.object = target
                try:
                    view.delete_record(target)
                    done += 1
                except ProtectedError:
                    skipped["still in use"] += 1
            elif runner_screen is not None:
                # The detail screen runs it, as its own button would: its
                # queryset finds the row, its rules decide, its hooks follow.
                view = runner_screen()
                view.setup(request, pk=obj.pk)
                target = view.get_queryset().filter(pk=obj.pk).first()
                if target is None:
                    skipped["not found"] += 1
                elif not view.object_action_applies(spec, target):
                    skipped["already done or not ready"] += 1
                else:
                    view.object = target
                    with transaction.atomic():
                        view.run_object_action(spec, target)
                    done += 1
            elif not self.object_action_applies(spec, obj):
                skipped["already done or not ready"] += 1
            else:
                with transaction.atomic():
                    self.run_object_action(spec, obj)
                done += 1
        reasons = ", ".join(f"{n} {why}" for why, n in skipped.items() if n)
        text = f"{spec['label']}: {done} done"
        if reasons:
            text += f", {sum(skipped.values())} skipped ({reasons})"
        (messages.success if done else messages.warning)(request, text + ".")
        return back

    def get_bulk(self):
        actions = self.get_bulk_actions()
        return {"actions": actions} if actions else None


class ImportRollback(Exception):
    """Raised inside the import's transaction so a failed row undoes them all."""


class BloxImport:
    """Import rows from CSV or Excel into this list: `?import=1`.

        class MaterialList(BloxListView):
            importable = True
            import_key = "material_name"    # optional: update rows that match

    Every row goes through the list's own create screen (the routed
    BloxCreateView behind `create_url_name`), or its edit screen
    (`update_url_name`) when `import_key` matches an existing record -- that
    screen's form validates it and that screen's form_valid saves it, with its
    hooks, history and notifications. Nothing is written for import alone.

    Upload, then a preview that names every row's fate: "will create", "will
    update", or the error. Import only runs with no errors, and runs all rows
    in one transaction: one failure undoes every row, so nothing is half done.
    """

    #: Off unless the list says so: an import writes many records at once.
    importable = False

    #: A unique field matching a file row to an existing record to update.
    #: None: every row is new. Where the create screen has `did_you_mean` it
    #: need not be unique: capitals are ignored, and a row that matches two
    #: records is an error in the preview.
    import_key = None

    import_param = "import"

    def import_max_rows(self):
        return getattr(settings, "BLOX_IMPORT_MAX_ROWS", 5_000)

    def import_max_bytes(self):
        return getattr(settings, "BLOX_IMPORT_MAX_BYTES", 5 * 1024 * 1024)

    def import_screen(self, kind):
        """The routed BloxCreateView ("create") or BloxUpdateView ("update")."""
        from .nav import routes

        name = getattr(self, "create_url_name" if kind == "create" else "update_url_name", None)
        base = BloxCreateView if kind == "create" else BloxUpdateView
        if not name:
            return None
        return next((cls for cls, names in routes().items()
                     if name in names and isinstance(cls, type) and issubclass(cls, base)), None)

    def import_allowed(self):
        """Switched on, admitted by action_groups["import"], and the create
        (and, with a key, edit) screen's own access rule passed."""
        if not self.importable or not self.action_permitted("import"):
            return False
        kinds = ["create"] + (["update"] if self.import_key else [])
        for kind in kinds:
            screen = self.import_screen(kind)
            if screen is None:
                return False
            check = getattr(screen, "has_access", None)
            if callable(check) and not check(screen(), self.request.user):
                return False
        return True

    def import_request(self, data=None):
        """This request, as the screen would see a form post of `data` --
        with no query string, so nothing on the list's URL fills a field."""
        import copy

        from django.http import QueryDict
        from django.utils.datastructures import MultiValueDict

        request = copy.copy(self.request)
        request.GET = QueryDict("")
        post = QueryDict("", mutable=True)
        for key, value in (data or {}).items():
            if isinstance(value, (list, tuple)):
                post.setlist(key, [str(v) for v in value])
            elif value is not None:
                post[key] = str(value) if not isinstance(value, bool) else ("true" if value else "false")
        # The stored values behind request.POST and request.FILES: both are
        # read from these once set, so the upload itself is not seen by the
        # screen and nothing is parsed from the original body again.
        request._post = post
        request._files = MultiValueDict()
        request.method = "POST" if data is not None else "GET"
        return request

    def import_view(self, kind, data=None, pk=None):
        view = self.import_screen(kind)()
        view.setup(self.import_request(data), **({"pk": pk} if pk is not None else {}))
        return view

    def import_prototype(self):
        """An unbound form from the create screen, for the columns and the
        related-field name maps: the fields this user would see there."""
        view = self.import_view("create")
        view.object = None
        return view.get_form()

    def import_columns(self, form):
        """The fields a file may fill: on the form, not locked, not a file."""
        columns = []
        for name, field in form.fields.items():
            if field.disabled or isinstance(field, forms.FileField):
                continue
            label = str(field.label or name)
            columns.append({"name": name, "label": label[:1].upper() + label[1:],
                            "required": field.required,
                            "is_key": name == self.import_key})
        columns.sort(key=lambda c: not c["is_key"])
        return columns

    def import_base_queryset(self):
        """The list's own rows for this user, with no filter from the URL:
        an update finds its record only among rows the user can see."""
        import copy

        from django.http import QueryDict

        request = copy.copy(self.request)
        request.GET = QueryDict("")
        view = type(self)()
        view.setup(request, **self.kwargs)
        return view.get_queryset()

    @staticmethod
    def form_errors(form, formsets=()):
        out = []
        for name, errors in form.errors.items():
            label = form.fields[name].label if name in form.fields else None
            for e in errors:
                out.append(f"{str(label).capitalize()}: {e}" if label else str(e))
        for entry in formsets:
            fs = entry["formset"]
            out += [str(e) for e in fs.non_form_errors()]
            for row in fs.errors:
                for name, errors in row.items():
                    out += [f"{entry['label']} {name}: {e}" for e in errors]
        return out

    def run_import(self, headers, rows, commit):
        """One result per row: {"line", "action", "errors", "label"}.

        commit=False only validates, through each screen's form. commit=True
        does the same and saves through the screen's form_valid, all in one
        transaction that any failure rolls back.
        """
        from django.db import transaction
        from django.forms.models import model_to_dict

        from . import importer

        proto = self.import_prototype()
        convert = importer.Converter(proto)
        columns = self.import_columns(proto)
        matched, unknown = importer.match_columns(headers, columns)
        labels = {c["name"]: c["label"] for c in columns}
        fatal = []
        key_index = None
        if self.import_key:
            key_index = next((i for i, n in matched.items() if n == self.import_key), None)
            if key_index is None:
                fatal.append(f"The file needs a {labels.get(self.import_key, self.import_key)} "
                             f"column: it is how a row finds the record it updates.")
        base = self.import_base_queryset() if self.import_key else None
        guard, names = self.import_names()
        same_key = f"{self.import_key}__iexact" if guard else self.import_key
        seen, results = {}, []

        def one_row(line, row):
            errors, values = [], {}
            for i, name in matched.items():
                try:
                    values[name] = convert.convert(name, row[i])
                except ValueError as exc:
                    errors.append(f"{labels[name]}: {exc}")
            target, key_value = None, ""
            if key_index is not None:
                key_value = row[key_index].strip()
                if key_value:
                    once = importer.norm(key_value) if guard else key_value
                    if once in seen:
                        errors.append(f"{labels[self.import_key]} '{key_value}' is also on line "
                                      f"{seen[once]}.")
                    seen[once] = line
                    found = list(base.filter(**{same_key: key_value})[:2])
                    if len(found) > 1:
                        errors.append(f"{labels[self.import_key]} '{key_value}' matches more than one "
                                      f"record; make the names unique or leave this row out.")
                    target = found[0] if found else None
            label = key_value or next((row[i] for i in sorted(matched) if row[i]), "")
            result = {"line": line, "label": label, "errors": errors, "warnings": [],
                      "action": "update" if target else "create"}
            if errors:
                return result
            kind = "update" if target else "create"
            data = {}
            if target is not None:
                # Start from the record as it is, so a column the file leaves
                # out keeps its value rather than being saved empty.
                data = {k: v for k, v in model_to_dict(target).items()
                        if k in proto.fields and v is not None}
                data = {k: ([getattr(x, "pk", x) for x in v] if isinstance(v, list) else v)
                        for k, v in data.items()}
            data.update(values)
            if guard and target is not None:
                # Matched whatever its capitals, so it keeps its own.
                data[self.import_key] = getattr(target, self.import_key)
            # A screen with optional inline rows gets an empty set of them: a
            # file row carries the record, not its children.
            for inline in getattr(self.import_screen(kind), "inlines", ()) or ():
                prefix = inline.__name__.lower()
                data.update({f"{prefix}-TOTAL_FORMS": 0, f"{prefix}-INITIAL_FORMS": 0,
                             f"{prefix}-MIN_NUM_FORMS": 0, f"{prefix}-MAX_NUM_FORMS": 1000})
            view = self.import_view(kind, data, pk=target.pk if target else None)
            try:
                view.object = view.get_object() if target else None
            except Http404:
                result["errors"] = ["That record is not one you can edit."]
                return result
            form = view.get_form()
            formsets = view.get_formsets() if hasattr(view, "get_formsets") else []
            valid = form.is_valid()
            if formsets and not view.formsets_valid(formsets):
                valid = False
            if valid and guard and target is None:
                self.check_import_name(guard, names, form.instance, result)
            if not valid:
                result["errors"] = self.form_errors(form, formsets)
            elif target is not None:
                # What it will change, so a column left empty in the file is
                # not a surprise afterwards.
                result["changes"] = [
                    f"{labels.get(name, name)}{'' if form.cleaned_data.get(name) not in (None, '') else ' (emptied)'}"
                    for name in form.changed_data]
            if commit and not result["errors"]:
                view.form_valid(form)
            return result

        if fatal:
            return {"fatal": fatal, "results": [], "unknown": unknown, "columns": columns}
        if not commit:
            results = [one_row(n, r) for n, r in enumerate(rows, start=2)]
        else:
            try:
                with transaction.atomic():
                    for n, r in enumerate(rows, start=2):
                        results.append(one_row(n, r))
                        if results[-1]["errors"]:
                            raise ImportRollback
            except ImportRollback:
                pass
            except Exception as exc:
                # A database refusal mid-import (a unique clash between two
                # rows of the file, say) undoes every row like any other.
                logger.exception("import failed on line %s", len(results) + 1)
                results.append({"line": len(results) + 2, "label": "", "action": "",
                                "errors": [f"The database refused this row: {exc}"]})
        return {"fatal": [], "results": results, "unknown": unknown, "columns": columns}

    def import_names(self):
        """The create screen's `did_you_mean` lookup, and the names it has now."""
        guard = getattr(self.import_screen("create"), "did_you_mean", None)
        if not guard or not guard.did_you_mean:
            return None, None
        from .spelling import Names

        guard, names = guard.for_user(self.request.user), Names()
        for obj in guard.get_queryset("", self.request.user):
            names.add(guard.get_label(obj))
        return guard, names

    @staticmethod
    def check_import_name(guard, names, obj, result):
        """The question the create screen would ask, put in the preview.

        A name that is there already is an error. A near one is only pointed
        out: seeing it and pressing Import is the answer "no, add it".
        """
        from .importer import norm

        text = guard.get_label(obj)
        # By label: a name the list has five times is one thing to say.
        for label, line in {label: line for label, line in reversed(names.like(text))}.items():
            where = "already in the list" if line is None else f"on line {line}"
            if norm(label) == norm(text):
                result["errors"].append(f"'{text}' is {where}.")
            elif len(result["warnings"]) < 3:
                result["warnings"].append(f"Did you mean '{label}'? It is {where}.")
        names.add(text, result["line"])

    def import_summary(self, outcome):
        results = outcome["results"]
        return {"create": sum(1 for r in results if r["action"] == "create" and not r["errors"]),
                "update": sum(1 for r in results if r["action"] == "update" and not r["errors"]),
                "check": sum(1 for r in results if r.get("warnings") and not r["errors"]),
                "errors": sum(1 for r in results if r["errors"]) + len(outcome["fatal"])}

    def render_import(self, **extra):
        from . import export

        if extra.get("outcome"):
            # The rows that need someone first, or they are lost in a long file.
            extra["outcome"]["results"].sort(
                key=lambda r: 0 if r["errors"] else 1 if r.get("warnings") else 2)
        proto = self.import_prototype()
        ctx = {"title": self.title or self.model._meta.verbose_name_plural,
               "columns": self.import_columns(proto), "import_key": self.import_key,
               "list_href": self.request.path, "post_field": self.post_field,
               "max_rows": self.import_max_rows(),
               "template_csv": url_with(self.request, **{self.import_param: "template-csv"}),
               "template_xlsx": url_with(self.request, **{self.import_param: "template-xlsx"})
               if export.xlsx_available() else None,
               **extra}
        return render(self.request, "blox/import.html", ctx)

    def import_template(self, kind):
        from django.http import HttpResponse
        from django.utils.text import slugify

        from . import export

        headers = [c["label"] for c in self.import_columns(self.import_prototype())]
        title = str(self.title or self.model._meta.verbose_name_plural)
        name = f"{slugify(title) or 'import'}-template"
        if kind == "xlsx" and export.xlsx_available():
            body = export.write_xlsx(headers, [], title)
            ctype = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        else:
            body, ctype, kind = export.write_csv(headers, []), "text/csv; charset=utf-8", "csv"
        response = HttpResponse(body, content_type=ctype)
        response["Content-Disposition"] = f'attachment; filename="{name}.{kind}"'
        return response

    def get(self, request, *args, **kwargs):
        mode = request.GET.get(self.import_param)
        if mode is not None:
            if not self.import_allowed():
                raise PermissionDenied
            if mode in ("template-csv", "template-xlsx"):
                return self.import_template(mode.split("-")[1])
            return self.render_import()
        return super().get(request, *args, **kwargs)

    SESSION_KEY = "blox_import"

    @blox_post("import_preview")
    def post_import_preview(self, request, *args, **kwargs):
        import secrets

        from . import importer

        if not self.import_allowed():
            raise PermissionDenied
        upload = request.FILES.get("file")
        if upload is None:
            return self.render_import(problem="Choose a file to import.")
        try:
            headers, rows = importer.read_rows(upload, self.import_max_rows(), self.import_max_bytes())
        except importer.ImportError_ as exc:
            return self.render_import(problem=str(exc))
        outcome = self.run_import(headers, rows, commit=False)
        token = secrets.token_urlsafe(12)
        # The rows wait in the session for the Import press. The file is not
        # kept; only its text, which is what the preview was made from.
        request.session[self.SESSION_KEY] = {"token": token, "path": request.path,
                                             "headers": headers, "rows": rows,
                                             "filename": upload.name}
        return self.render_import(outcome=outcome, summary=self.import_summary(outcome),
                                  token=token, filename=upload.name)

    @blox_post("import_run")
    def post_import_run(self, request, *args, **kwargs):
        from django.contrib import messages

        if not self.import_allowed():
            raise PermissionDenied
        saved = request.session.get(self.SESSION_KEY) or {}
        if not saved or saved.get("token") != request.POST.get("token") or saved.get("path") != request.path:
            return self.render_import(problem="That preview has expired. Upload the file again.")
        # Checked again, not trusted from the preview: a project renamed or a
        # record changed since then has to stop the import, not slip into it.
        outcome = self.run_import(saved["headers"], saved["rows"], commit=True)
        summary = self.import_summary(outcome)
        if summary["errors"]:
            return self.render_import(outcome=outcome, summary=summary, token=saved["token"],
                                      filename=saved["filename"], failed=True)
        request.session.pop(self.SESSION_KEY, None)
        messages.success(request, f"Imported {saved['filename']}: {summary['create']} created, "
                                  f"{summary['update']} updated.")
        return redirect(request.path)

    def get_import_link(self):
        return url_with(self.request, **{self.import_param: 1}) if self.import_allowed() else None


class BloxExport:
    """Download the list as CSV or Excel: `?export=csv` / `?export=xlsx`.

    Exactly the list on screen -- the same filters, search, sort, scoping and
    protected fields -- and every page of it, because it is built from the
    same get_queryset and the same visible_columns. A second query written
    for the export would be the one that forgot a rule.

    Who may export is `action_groups["export"]`. Unset, anyone who can open
    the list, who could page through every row anyway.
    """

    export_param = "export"

    #: The formats offered. "xlsx" is offered only when openpyxl is installed.
    export_formats = ("csv", "xlsx")

    def get_export_formats(self):
        from . import export

        return [f for f in self.export_formats
                if f == "csv" or (f == "xlsx" and export.xlsx_available())]

    def export_max_rows(self):
        return getattr(settings, "BLOX_EXPORT_MAX_ROWS", 50_000)

    def get(self, request, *args, **kwargs):
        kind = request.GET.get(self.export_param)
        if kind is not None:
            if kind in self.get_export_formats() and self.action_permitted("export"):
                return self.export_response(kind)
            # Not for this user, or not a format. Drawn as the list, every
            # sort and page link would carry ?export= and download on click.
            from django.http import HttpResponseRedirect

            query = url_without(request, self.export_param)
            return HttpResponseRedirect(request.path + (query if query != "?" else ""))
        return super().get(request, *args, **kwargs)

    def get_export_value(self, obj, name):
        """The value as data, not as the screen draws it: an amount stays a
        number so the sheet can sum it. A choice is its label and a related
        record its name, the same words the screen shows."""
        display = getattr(obj, f"get_{name}_display", None)
        if display is not None:
            return display()
        value = getattr(obj, name, None)
        if isinstance(value, models.Model):
            return str(value)
        return value

    def export_response(self, kind):
        from django.http import HttpResponse
        from django.utils.text import slugify

        from . import export

        qs = self.apply_sort(self.ensure_ordering(self.get_queryset()))
        limit = self.export_max_rows()
        count = qs.count()
        if count > limit:
            # Refused rather than cut off: a file that silently stops at
            # 50,000 rows is a total that is quietly wrong.
            return render(self.request, "blox/export_too_big.html", {
                "title": self.title or self.model._meta.verbose_name_plural,
                "count": count, "limit": limit, "back": url_without(self.request, self.export_param),
            }, status=400)
        columns = self.visible_columns()
        headers = [str(self.get_column_label(c)) for c in columns]
        headers = [h[:1].upper() + h[1:] for h in headers]
        rows = ([self.get_export_value(obj, c) for c in columns]
                for obj in qs.iterator(chunk_size=2000))
        title = str(self.title or self.model._meta.verbose_name_plural)
        name = f"{slugify(title) or 'export'}-{timezone.localdate().isoformat()}"
        if kind == "xlsx":
            body = export.write_xlsx(headers, rows, title)
            content_type = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        else:
            body = export.write_csv(headers, rows)
            content_type = "text/csv; charset=utf-8"
        response = HttpResponse(body, content_type=content_type)
        response["Content-Disposition"] = f'attachment; filename="{name}.{kind}"'
        return response

    def get_export_links(self):
        if not self.action_permitted("export"):
            return []
        labels = {"csv": "CSV", "xlsx": "Excel"}
        return [{"label": labels[f], "href": url_with(self.request, **{self.export_param: f})}
                for f in self.get_export_formats()]


class BloxPageSize:
    """Rows per page, chosen from a short list: `?per_page=50`.

    Only the listed sizes are accepted. Any number at all would let a
    hand-typed `?per_page=1000000` pull the whole table into one page.
    Composed into BloxListView after BloxCalendar, which turns paging off
    while the calendar shows -- before it, this would page the calendar.
    """

    #: The sizes on offer. The screen's own `paginate_by` is added if it is
    #: not among them, so the default is always a choice. Empty: no control.
    page_sizes = (25, 50, 100)

    #: Query-string key.
    page_size_param = "per_page"

    def get_page_sizes(self):
        sizes = set(self.page_sizes or ())
        if not sizes:
            return []
        if self.paginate_by:
            sizes.add(self.paginate_by)
        return sorted(sizes)

    def get_paginate_by(self, queryset):
        raw = self.request.GET.get(self.page_size_param, "")
        if raw.isdigit() and int(raw) in self.get_page_sizes():
            return int(raw)
        return super().get_paginate_by(queryset)

    def get_page_size_choices(self, paginator):
        """The menu, or None when there is nothing to choose.

        Shown whenever the rows outnumber the smallest size, not only when
        there is a second page: someone who picked 100 and sees every row on
        one page still needs the menu to go back to 25.
        """
        sizes = self.get_page_sizes()
        if not sizes or paginator is None or paginator.count <= sizes[0]:
            return None
        current = paginator.per_page
        keep = [(k, v) for k, values in self.request.GET.lists()
                if k not in (self.page_size_param, "page") for v in values]
        return {"param": self.page_size_param, "keep": keep,
                "options": [{"value": n, "on": n == current} for n in sizes]}


class BloxSort:
    """Sort a list by clicking a column header.

    `?sort=number` sorts by that column, `?sort=-number` the other way. A click
    goes ascending, descending, then back to the screen's own order. Composed
    into BloxListView, so every list gets it; `sortable` narrows or turns it off.

    Applied in get_context_data, after the screen's own get_queryset, so a
    column the screen annotates there can be sorted too. Ordering it earlier
    would name an annotation that does not exist yet.
    """

    #: Columns that sort. None means every column that is a field of the
    #: model; a list means only these (an annotation the screen adds may be
    #: named here); an empty tuple turns sorting off.
    sortable = None

    #: Query-string key.
    sort_param = "sort"

    def get_sortable(self):
        """Columns this user may sort by on this request.

        Only drawn columns, so a field `protect()` hides is never one: sorting
        by it would show its order. A property cannot be sorted in SQL at all,
        so it is never offered unless named, and then it is the screen's call.
        """
        columns = self.visible_columns()
        if self.sortable is not None:
            return [c for c in columns if c in self.sortable]
        out = []
        for name in columns:
            try:
                field = self.model._meta.get_field(name)
            except FieldDoesNotExist:
                continue
            if field.concrete and not field.many_to_many:
                out.append(name)
        return out

    def get_sort(self):
        """(column, descending) asked for in the URL, or None.

        A value that is not a sortable column is ignored, not an error: a
        hand-edited `?sort=password` must not reach order_by.
        """
        raw = self.request.GET.get(self.sort_param, "").strip()
        name = raw.lstrip("-")
        if not name or name not in self.get_sortable():
            return None
        return name, raw.startswith("-")

    def sort_expressions(self, name, descending):
        """Blanks last both ways, on every database.

        PostgreSQL puts NULL first when descending and SQLite last, so the
        same list would read differently per database. A blank text field is
        "" rather than NULL in Django, so it is sent last too -- otherwise
        every record with no name heads the list. A foreign key is ordered by
        name so the related model's own ordering applies; by `F` it would sort
        by id, which reads as no order at all.
        """
        try:
            field = self.model._meta.get_field(name)
        except FieldDoesNotExist:
            field = None
        if field is not None and field.is_relation:
            return [f"-{name}" if descending else name]
        out = []
        if isinstance(field, (models.CharField, models.TextField)):
            out.append(Case(When(**{name: ""}, then=Value(1)), default=Value(0),
                            output_field=models.IntegerField()))
        expression = F(name)
        out.append(expression.desc(nulls_last=True) if descending
                   else expression.asc(nulls_last=True))
        return out

    def apply_sort(self, qs):
        """The chosen column first, then the screen's ordering, then pk.

        The tail is what keeps paging stable: two rows with the same amount
        would otherwise swap places between pages. Order buckets are dropped
        while a column is chosen -- the person asked for this order instead.
        """
        chosen = self.get_sort()
        if chosen is None:
            return qs
        name, descending = chosen
        rest = [o for o in self.get_ordering_fields()
                if not (isinstance(o, str) and o.lstrip("-?") == name)]
        return qs.order_by(*self.sort_expressions(name, descending), *rest, "-pk")

    def get_sort_headers(self, columns):
        """One per column: its label, the link a click follows, and its state."""
        sortable = set(self.get_sortable())
        chosen = self.get_sort()
        out = []
        for name in columns:
            head = {"label": self.get_column_label(name), "href": None, "dir": None}
            if name in sortable:
                if chosen and chosen[0] == name:
                    head["dir"] = "desc" if chosen[1] else "asc"
                    # Descending is the last stop: the next click is the default.
                    nxt = None if chosen[1] else f"-{name}"
                else:
                    nxt = name
                head["href"] = url_with(self.request, **{self.sort_param: nxt})
            out.append(head)
        return out

    def get_sort_choices(self):
        """The phone's "Sort by" menu: there are no headers to click on a card."""
        chosen = self.get_sort()
        current = (f"-{chosen[0]}" if chosen[1] else chosen[0]) if chosen else ""
        options = [{"value": "", "label": "Default order", "on": not current}]
        for name in self.get_sortable():
            label = str(self.get_column_label(name))
            label = label[:1].upper() + label[1:]
            for value, arrow in ((name, "↑"), (f"-{name}", "↓")):
                options.append({"value": value, "label": f"{label} {arrow}",
                                "on": value == current})
        keep = [(k, v) for k, values in self.request.GET.lists()
                if k not in (self.sort_param, "page") for v in values]
        return {"param": self.sort_param, "options": options, "keep": keep}


class BloxListView(BloxPost, BloxRoleScope, BloxColumns, BloxRowActions, BloxLinks,
                   BloxCalendar, BloxPageSize, BloxSort, BloxExport, BloxBulk, BloxImport,
                   ListView):
    template_name = "blox/list.html"
    paginate_by = 25

    #: Route the "new" button opens. Named outright rather than worked out
    #: from `model`, so a list can lead to a create screen on any model at
    #: all -- the button is a link this screen chooses, not a fact about the
    #: model it lists. No name, no button.
    create_url_name = None

    #: URL kwargs of *this* screen to pass through when reversing
    #: `create_url_name`. A nested list needs them -- /inventory/12/movements/
    #: has a New button at /inventory/12/movements/new/, and reversing that
    #: route with no arguments raises NoReverseMatch and takes the list down.
    #: Empty is a no-argument reverse, which is what a flat list wants.
    create_url_kwargs = ()

    #: Wording for that button. Left alone it stays neutral, because the
    #: framework cannot name what is being created when the target need not
    #: be this screen's model.
    create_label = "New"

    #: The heading. None takes the model's plural name, which is right until a
    #: screen lists one model to answer a question about another -- an
    #: attendance board lists contractors and is not called "Contractors".
    title = None

    #: Card slots. `card_title` is the heading and `card_value` the line
    #: under it; both fall back to the column order when left None, so a
    #: screen that only sets `model` still gets a sensible card. Set them
    #: when that order reads wrong for a model.
    card_title = None
    card_value = None

    #: Which two columns lead the label/value rows under the head. Everything
    #: else follows in column order.
    card_slot_left = None
    card_slot_right = None

    #: A fixed icon for every card on this screen -- any short string, an
    #: emoji included. Left as None, each card shows initials taken from its
    #: own title, so rows stay distinguishable at a glance.
    card_icon = None

    #: How the rows are laid out:
    #:
    #:   "auto"   table on a wide screen, cards on a narrow one (default)
    #:   "table"  always the table, scrolling sideways when it must
    #:   "cards"  always cards, in a grid once there is room for columns
    #:
    #: Both layouts are always in the HTML and CSS picks between them, so this
    #: only changes which one is shown -- no screen loses its phone layout by
    #: choosing "table".
    list_style = "auto"

    LIST_STYLES = ("auto", "table", "cards")

    #: Rows grouped ahead of `ordering`, as {field: [stored values]}. Each
    #: value is its own bucket in the order given and everything else sorts
    #: last, so `{"status": [REQUESTED]}` is "waiting on somebody first".
    #:
    #: For a rule a list of values cannot state -- one spanning two fields, or
    #: one that reads today's date -- override get_order_buckets instead.
    order_buckets = {}

    def get_order_buckets(self):
        """The buckets, as an ordered list of Q. A row takes the first it fits.

        Resolved from `order_buckets` by default. Override it for a rule that
        is not a list of stored values:

            def get_order_buckets(self):
                today = timezone.localdate()
                return [Q(start_date__lte=today) & Q(end_date__isnull=True)]

        A method rather than another declaration, because that is what keeps a
        date honest. A Q written in a class body is built once at import, so
        `end_date__gte=today` would freeze on the day the process started and
        the list would sort by a date that quietly drifts further out the
        longer the server runs -- with every row still present, so nothing
        looks wrong.
        """
        # Grouping by a hidden field says which group each row's value is in.
        return buckets_from_values({k: v for k, v in self.order_buckets.items()
                                    if not self.is_hidden_path(k)})

    def apply_buckets(self, qs):
        """Annotate the bucket, if this screen declared any.

        Returns the queryset and the ordering to put in front of the screen's
        own -- empty when there are no buckets, so a screen that declares none
        is untouched.
        """
        case = bucket_case(self.get_order_buckets())
        if case is None:
            return qs, []
        return qs.annotate(**{BUCKET: case}), [BUCKET]

    def get_ordering_fields(self):
        """`ordering`, else the model's, as a list -- minus hidden fields.

        Sorting by a field the user cannot see still tells them its order:
        a list sorted by a hidden amount is a ranking of the amounts.
        """
        ordering = list(self.get_ordering() or self.model._meta.ordering or [])
        return [o for o in ordering
                if not (isinstance(o, str) and self.is_hidden_path(o.lstrip("-?")))]

    def ordering_was_trimmed(self):
        ordering = list(self.get_ordering() or self.model._meta.ordering or [])
        return len(ordering) != len(self.get_ordering_fields())

    def get_queryset(self):
        qs = super().get_queryset()
        qs, bucket = self.apply_buckets(qs)
        # Ordered here rather than left to ListView: the bucket has to lead,
        # and ListView only knows about `ordering`. Also when a hidden field
        # was dropped from it -- Meta.ordering would otherwise still apply.
        if bucket or self.ordering_was_trimmed():
            return qs.order_by(*bucket, *(self.get_ordering_fields() or ["-pk"]))
        return qs

    def get_list_style(self):
        """The declared style, or "auto" if it is not one this template knows.

        A typo falls back rather than rendering a list with both layouts
        hidden, which would look like a screen with no rows at all.
        """
        return self.list_style if self.list_style in self.LIST_STYLES else "auto"

    def get_card_layout(self):
        """Which column goes where on a card.

        The head carries two: a title and a second line under it. Every other
        column becomes a label/value row underneath, however many that is --
        the body is not capped, so a wide model produces a tall card rather
        than a card that drops columns silently.

        `card_slot_left` and `card_slot_right` lead that list. They no longer
        sit side by side in the head: two values on one line with no labels
        read as a caption, and only the screen author knew which was which.

        Title and second line are filled from the column order when unset, so
        a screen that only sets `model` still gets a sensible card.
        """
        columns = self.visible_columns()
        pk = self.model._meta.pk.name

        # A slot naming a hidden column is treated as unset: the card template
        # reads the value straight off the record, so it would print it.
        hidden = self.hidden_names()
        slot = lambda name: None if name in hidden else name

        title = slot(self.card_title) or next((c for c in columns if c != pk), None)
        subtitle = slot(self.card_value)
        if subtitle is None:
            subtitle = next((c for c in columns if c not in (title, pk)), None)

        lead = [c for c in (slot(self.card_slot_left), slot(self.card_slot_right)) if c]
        claimed = {title, subtitle, *lead}

        return {
            "title": title,
            "subtitle": subtitle,
            "rows": [
                {"name": c, "label": self.get_column_label(c)}
                for c in lead + [c for c in columns if c not in claimed]
            ],
        }

    def get_rows(self, object_list):
        """Rows as label/value pairs, plus each record's actions.

        Django templates cannot look up an attribute whose name is in a
        variable -- there is no `{{ obj[column] }}`.  So the view resolves the
        cells here and the template just loops.  Doing it in the template would
        mean naming the fields, which is the one thing this class cannot do.

        Each cell carries its column label as well as its value.  On a phone
        the table collapses to one card per row, and every cell has to print
        its own heading.
        """
        columns = self.visible_columns()
        labels = [self.get_column_label(c) for c in columns]
        return [
            {
                "obj": obj,
                "href": self.get_row_href(obj),
                "actions": self.get_row_actions(obj),
                "cells": [
                    {"label": label, "name": name,
                     "value": self.get_cell(obj, name),
                     "badge": self.get_badge(obj, name)}
                    for name, label in zip(columns, labels)
                ],
            }
            for obj in object_list
        ]

    def ensure_ordering(self, qs):
        """Put an ordering back if something dropped it.

        `annotate()` adds a GROUP BY, and Django then ignores Meta.ordering --
        the ORDER BY disappears from the SQL entirely, with no error. Two
        things follow. The list silently sorts differently from every other
        screen on the same model, and Django raises
        UnorderedObjectListWarning because paginating without an ORDER BY is
        only as stable as the query plan: the database is free to return rows
        in a different order for each LIMIT/OFFSET, which can repeat a row on
        one page and skip it on another. SQLite on a small table happens to be
        stable; that is luck, not a guarantee.

        Guarded here rather than in get_queryset because a screen annotates by
        overriding get_queryset and calling super() first -- its annotation
        lands after every mixin has run, so an earlier fix would not see it.

        A declared bucket makes the ordering explicit in get_queryset, and
        annotate() does not drop an explicit order_by -- so with buckets this
        normally returns at the guard above. It still puts the bucket back
        first for the case that does reach here, a screen that clears the
        ordering itself: restoring `ordering` alone would drop the buckets and
        keep the rest, which reads as a list ordered somehow, just not the way
        it was asked to be.
        """
        if qs.ordered:
            return qs
        bucket = [BUCKET] if BUCKET in qs.query.annotations else []
        ordering = bucket + self.get_ordering_fields()
        return qs.order_by(*ordering) if ordering else qs

    def get_context_data(self, **kwargs):
        if getattr(self, "object_list", None) is not None:
            self.object_list = self.apply_sort(self.ensure_ordering(self.object_list))
            kwargs.setdefault("object_list", self.object_list)
        ctx = super().get_context_data(**kwargs)
        columns = self.visible_columns()
        ctx["headers"] = [self.get_column_label(c) for c in columns]
        ctx["sort_headers"] = self.get_sort_headers(columns)
        ctx["sort"] = self.get_sort_choices() if self.get_sortable() else None
        ctx["page_size"] = self.get_page_size_choices(ctx.get("paginator"))
        ctx["list_keep"] = self.get_list_keep()
        ctx["export_links"] = self.get_export_links()
        ctx["bulk"] = self.get_bulk()
        ctx["import_link"] = self.get_import_link()
        # The calendar builds rows for the records its panel shows; the whole
        # period's would be every row's actions reversed for nothing.
        ctx["rows"] = [] if ctx.get("calendar") else self.get_rows(ctx["object_list"])
        ctx["title"] = self.title or self.model._meta.verbose_name_plural
        ctx["layout"] = self.get_card_layout()
        ctx["card_icon"] = self.card_icon
        ctx["list_style"] = self.get_list_style()
        ctx["has_actions"] = bool(self.ACTIONS and self.get_row_actions_available())
        ctx["create"] = self.get_create_link()
        ctx["links"] = self.get_links()
        # Cards resolve their own values, so the map has to reach the template.
        ctx["badges"] = self.badges
        return ctx

    #: Query values every form on the list must carry, set by a detail page
    #: drawing this list in a tab (`?tab=materials`). Without it a search in
    #: the tab would land back on the Details tab.
    embed_keep = ()

    def get_list_keep(self):
        """The sort and page size the filter bar must carry, once each was
        checked -- a GET form submits only its own fields."""
        keep = list(self.embed_keep)
        chosen = self.get_sort()
        if chosen:
            keep.append((self.sort_param, f"-{chosen[0]}" if chosen[1] else chosen[0]))
        raw = self.request.GET.get(self.page_size_param, "")
        if raw.isdigit() and int(raw) in self.get_page_sizes():
            keep.append((self.page_size_param, raw))
        return keep

    def get_create_params(self):
        """Values the New button should hand the create form.

        Empty here; BloxFilters fills it with whatever the list is filtered
        by. A screen can override it to seed anything else.
        """
        return {}

    def get_create_link(self):
        if not self.create_url_name:
            return None
        if not self.action_permitted("create"):
            # `action_groups["create"]`, same reason the other three are
            # gated: a button that 403s reads as broken, not as not-for-you.
            return None
        href = reverse(self.create_url_name,
                       kwargs={k: self.kwargs[k] for k in self.create_url_kwargs})
        params = self.get_create_params()
        if params:
            href = f"{href}?{urlencode(params)}"
        return {"href": href, "label": self.create_label}

    def get_row_actions_available(self):
        """Whether any action is configured, so the table can drop the column."""
        return bool(self.extra_row_actions) or any(
            getattr(self, attr, None) for _, _, attr in self.ACTIONS
        )


class BloxActions(BloxActionRules):
    """Buttons on a detail screen that change the record and land back on it.

        class IndentDetail(BloxActions, BloxDetailView):
            model = Indent
            object_actions = [
                {"key": "approve", "label": "Approve",
                 "set": {"status": "approved"},
                 "when": {"status": "requested"},
                 "groups": ["Admin", "Office"],
                 "notify": IndentApproved},
            ]

    Separate from BloxRowActions, which renders links: these POST. Each spec:

      key        required, identifies the action in the POST and in the URL-
                 free routing below
      label      required, the button text
      set        field -> value written to the record. Saved with
                 update_fields, so an action touches nothing it did not name
      when       field -> value (or list) the record must already match for
                 the button to show and the POST to act
      groups     group names, any one of which may run it. Omitted, anyone
                 who can open the screen may
      notify     anything with send(obj=..., actor=...) -- see below
      confirm    text for a confirm() before the POST
      icon       icon key for the drawn glyph
      style      "good", "bad" or unset, which only picks the colour

    The POST goes to the detail URL itself, so an action needs no route of
    its own and no entry in urls.py. The screen's own BloxAccess and
    BloxScope already guard that URL, so an action cannot become a way around
    them.
    """

    #: In render order.
    object_actions = ()

    def get_object_actions(self, obj):
        """What this user may run on this record right now."""
        return [
            {
                "key": spec["key"],
                "label": spec["label"],
                "icon": spec.get("icon", ""),
                "confirm": spec.get("confirm", ""),
                "style": spec.get("style", ""),
            }
            for spec in self.object_actions
            if self.object_action_permitted(spec, self.request.user)
            and self.object_action_applies(spec, obj)
        ]

    def find_object_action(self, key):
        for spec in self.object_actions:
            if spec["key"] == key:
                return spec
        return None

    @blox_post("actions")
    def post_object_action(self, request, *args, **kwargs):
        self.object = obj = self.get_object()
        spec = self.find_object_action(request.POST.get("action"))
        if spec is None or not self.object_action_permitted(spec, request.user):
            raise PermissionDenied
        if self.object_action_applies(spec, obj):
            self.run_object_action(spec, obj)
        # Redirect rather than render, so a refresh does not repost. A record
        # that had already moved on lands here too: that is a double tap or
        # somebody else getting there first, not an error to show a 403 for.
        return redirect(request.get_full_path())

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["object_actions"] = self.get_object_actions(self.object)
        return ctx


class BloxPanels:
    """Read-only tables under a detail record.

    The shape of the data is the app's, so this is a hook rather than a
    declaration: return [{"label", "headers", "rows"}].

    A panel that names a `page_param` is paged by bcore under that query key:

        return [{"label": "Stock movements", "page_param": "moves",
                 "headers": [...], "rows": queryset, "cells": self.movement_row}]

    The key is named by the panel rather than fixed, so two panels on one
    record each keep their own position -- one `?page=` shared between them
    would page both at once.
    """

    #: Rows per page for a panel that names a `page_param` and no `per_page`.
    panel_per_page = 20

    def get_panels(self, obj):
        return []

    def paginate_panel(self, panel):
        """One page of a panel's rows, plus the links either side of it.

        A panel with no `page_param` is returned untouched -- it keeps handing
        over every row it built, which is what every panel did before this.

        `cells` is what keeps it lazy. Given, `rows` stays a queryset and only
        the rows on this page are turned into display rows, so a panel over
        4,000 movements fetches 20 of them. Without it `rows` is an ordinary
        sequence and the whole of it was already in memory before this ran --
        fine for a short panel, and the reason `cells` exists for a long one.
        """
        param = panel.get("page_param")
        if not param:
            return panel
        cells = panel.get("cells")
        per_page = panel.get("per_page") or self.panel_per_page
        paginator = Paginator(panel["rows"], per_page)
        # get_page, not page(): a hand-edited ?moves=99 clamps to the last page
        # instead of raising EmptyPage and 500ing a detail screen that is
        # otherwise fine. Same call the list screens make.
        page = paginator.get_page(self.request.GET.get(param))
        panel = {**panel, "rows": [cells(row) for row in page] if cells else list(page)}
        if paginator.num_pages > 1:
            panel["page"] = {
                "number": page.number,
                "num_pages": paginator.num_pages,
                "total": paginator.count,
                # Built here and not in the template: the key is in a variable,
                # and `{% blox_qs %}` takes its keys as literal keyword
                # arguments, so a template cannot name this one.
                "prev_href": (url_at(self.request, param, page.previous_page_number())
                              if page.has_previous() else None),
                "next_href": (url_at(self.request, param, page.next_page_number())
                              if page.has_next() else None),
            }
        return panel


class BloxTabs:
    """Tabs on a detail page: Details, one per related list, History.

        class IndentDetail(BloxDetailView):
            tabs = [
                {"key": "materials", "label": "Materials",
                 "screen": MaterialLineList, "via": "indent", "count": True},
            ]

    A related tab is that list screen itself, narrowed to this record by
    `via` -- the field on its model that points here. So it keeps its own
    search, filters, sort, rows per page, export and access rules, and a rule
    added to the list later lands in the tab too. A second copy written for
    the tab would be the one that forgot it.

    Tabs are links (`?tab=materials`): only the open tab is queried, so a
    record with eight tabs costs the same as one with one, and a tab can be
    bookmarked and works with JavaScript off. With no `tabs` declared the
    page is exactly as before.
    """

    #: Related-list tabs, after Details and before History. Dicts of:
    #:   key           the ?tab= value; not "details" or "history"
    #:   label         the tab's text
    #:   screen        a BloxListView subclass, or its name ("IndentList") --
    #:                 looked up in this screen's module when first used, for
    #:                 a list defined further down the same file
    #:   via           lookup path on that screen's model to this record
    #:   count         True for a number on the tab -- one COUNT each
    #:   create_param  query key the tab's New button fills with this
    #:                 record's pk; defaults to `via`. The target create
    #:                 screen must list it in prefill_fields.
    #:   path_kwargs   {url kwarg: attribute on this record}, for a nested list
    #:                 -- one routed as /projects/<project>/indents/. The tab
    #:                 hands it what its URL would have, so its links, its New
    #:                 button and its own narrowing work as on that route, and
    #:                 a row opened from the tab stays in the record's chain.
    tabs = ()

    tab_param = "tab"
    DETAILS, HISTORY = "details", "history"

    @classmethod
    def tab_screen(cls, spec):
        """The spec's screen class. A name is resolved like Django resolves
        "app.Model" in a ForeignKey: lazily, so a detail screen can name a
        list defined below it."""
        from django.utils.module_loading import import_string

        screen = spec.get("screen")
        if isinstance(screen, str):
            path = screen if "." in screen else f"{cls.__module__}.{screen}"
            try:
                return import_string(path)
            except ImportError:
                return None
        return screen

    def tab_allowed(self, spec):
        """Whether this user may open the tab's list -- its own access rule.

        A tab the user would be refused is not drawn, the same rule as a nav
        entry or a row action.
        """
        screen = self.tab_screen(spec)
        check = getattr(screen, "has_access", None)
        return check(screen(), self.request.user) if callable(check) else True

    def get_tab_specs(self):
        return [t for t in self.tabs if self.tab_allowed(t)]

    def requested_tab(self):
        key = self.request.GET.get(self.tab_param, "")
        return next((t for t in self.get_tab_specs() if t["key"] == key), None)

    def embedded(self, spec, obj, request=None):
        """The tab's list screen, narrowed to `obj`, set up for `request`.

        The column and the filter for `via` are dropped: every row has the
        same value there, which is the record already at the top of the page.
        """
        screen, via = self.tab_screen(spec), spec["via"]
        create_param = spec.get("create_param", via)
        tab = (self.tab_param, spec["key"])

        def get_queryset(child):
            return super(Embedded, child).get_queryset().filter(**{via: obj})

        def get_columns(child):
            return [c for c in super(Embedded, child).get_columns() if c != via]

        def get_create_params(child):
            params = dict(super(Embedded, child).get_create_params())
            params[create_param] = obj.pk
            return params

        body = {"get_queryset": get_queryset, "get_columns": get_columns,
                "get_create_params": get_create_params, "embed_keep": (tab,),
                "__module__": screen.__module__}
        if getattr(screen, "filters", None):
            body["filters"] = tuple(f for f in screen.filters
                                    if f != via and not f.startswith(f"{via}__"))
        Embedded = type(screen.__name__, (screen,), body)
        child = Embedded()
        child.setup(request or self.request, **self.tab_path_kwargs(spec, obj))
        return child

    @staticmethod
    def tab_path_kwargs(spec, obj):
        return {key: getattr(obj, attr) for key, attr in (spec.get("path_kwargs") or {}).items()}

    def tab_count(self, spec, obj):
        """Rows in a tab that is not open: read with no query string, so the
        open tab's search does not narrow another tab's number."""
        import copy

        from django.http import QueryDict

        blank = copy.copy(self.request)
        blank.GET = QueryDict("")
        return self.embedded(spec, obj, blank).get_queryset().count()

    def get(self, request, *args, **kwargs):
        # An export from a tab's list: that list answers it, with the same
        # rows the tab shows.
        spec = self.requested_tab() if self.tabs else None
        if spec is not None and request.GET.get(
                getattr(self.tab_screen(spec), "export_param", "export")) is not None:
            self.object = self.get_object()
            return self.embedded(spec, self.object).get(request)
        return super().get(request, *args, **kwargs)

    @blox_post("bulk")
    def post_tab_bulk(self, request, *args, **kwargs):
        """A bulk action from a tab's list. The tab's list runs it, with its
        own rules and only the rows the tab shows."""
        spec = self.requested_tab()
        if spec is None:
            raise PermissionDenied
        self.object = self.get_object()
        return self.embedded(spec, self.object).post_bulk(request)

    def get_tabs(self, obj, active, has_history):
        base = self.request.path
        out = [{"key": self.DETAILS, "label": "Details", "href": base,
                "on": active == self.DETAILS, "count": None}]
        for spec in self.get_tab_specs():
            out.append({"key": spec["key"], "label": spec["label"],
                        "href": f"{base}?{urlencode({self.tab_param: spec['key']})}",
                        "on": active == spec["key"],
                        "count": self.tab_count(spec, obj) if spec.get("count") else None})
        if has_history:
            out.append({"key": self.HISTORY, "label": "History",
                        "href": f"{base}?{urlencode({self.tab_param: self.HISTORY})}",
                        "on": active == self.HISTORY, "count": None})
        return out


class BloxEditInPlace:
    """Edit the record on its own page: Edit turns the fields into a form.

        class IndentDetail(BloxDetailView):
            update_url_name = "indent_edit"
            edit_in_place = True

    The form is the edit screen's own -- the routed BloxUpdateView behind
    `update_url_name` -- and that screen saves it: its access rule, its
    queryset, protected and read-only fields, lookups, field choices,
    validate(), inline rows, save hooks and notifications. Only where the form
    is drawn and where a save lands differ. A second edit form written for
    the detail page would be the one that missed a rule.

    `?edit=1` on the Details tab; the record's Edit button links there. A
    save goes back to the record; an invalid one comes back to it with the
    errors and what was typed.
    """

    edit_in_place = False
    edit_param = "edit"

    def edit_screen(self):
        """The routed BloxUpdateView behind `update_url_name`, or None."""
        from .nav import routes

        name = getattr(self, "update_url_name", None)
        if not name:
            return None
        return next((cls for cls, names in routes().items()
                     if name in names and isinstance(cls, type)
                     and issubclass(cls, BloxUpdateView)), None)

    def edit_allowed(self):
        """Switched on, admitted by action_groups["edit"] like the Edit
        button, and the edit screen's own access rule passed."""
        if not self.edit_in_place or not self.action_permitted("edit"):
            return False
        screen = self.edit_screen()
        if screen is None:
            return False
        check = getattr(screen, "has_access", None)
        return check(screen(), self.request.user) if callable(check) else True

    def edit_href(self):
        return f"{self.request.path}?{urlencode({self.edit_param: 1})}"

    def wants_edit(self):
        source = self.request.POST if self.request.method == "POST" else self.request.GET
        if self.request.GET.get(self.edit_param) != "1" and source.get(self.edit_param) != "1":
            return False
        # Only on the Details tab, where the fields are.
        return not getattr(self, "tabs", None) or self.requested_tab() is None

    def editor(self, obj):
        """The edit screen, set up for this record, saving back to it."""
        screen, detail = self.edit_screen(), self

        def get_success_url(view):
            return detail.request.path

        def render_to_response(view, context, **kwargs):
            # An invalid save: the record's page again, with this form.
            return detail.render_editing(context)

        Embedded = type(screen.__name__, (screen,), {
            "get_success_url": get_success_url, "render_to_response": render_to_response,
            "__module__": screen.__module__})
        view = Embedded()
        view.setup(self.request, pk=obj.pk)
        return view

    def edit_html(self, context):
        from django.template.loader import render_to_string
        from django.utils.safestring import mark_safe

        context = dict(context)
        context.update({"form_action": self.edit_href(), "form_post_name": "edit",
                        "cancel_href": self.request.path, "embedded": True})
        return mark_safe(render_to_string("blox/_form_body.html", context, request=self.request))

    def render_editing(self, context):
        self._edit_context = context
        return self.render_to_response(self.get_context_data(object=self.object))

    def get_edit_context(self, obj):
        """The editor's context for this request, or None to show the fields.

        None too when the edit screen's own queryset does not hold the record
        -- its scoping can be narrower than this page's -- so the page shows
        the record rather than a 404 for pressing Edit.
        """
        if getattr(self, "_edit_context", None) is not None:
            return self._edit_context
        if not (self.wants_edit() and self.edit_allowed()):
            return None
        view = self.editor(obj)
        try:
            view.object = view.get_object()
        except Http404:
            return None
        return view.get_context_data()

    @blox_post("edit")
    def post_edit(self, request, *args, **kwargs):
        if not self.edit_allowed():
            raise PermissionDenied
        self.object = self.get_object()
        # The edit screen's own post: it fetches the record through its own
        # queryset, validates, saves, runs its hooks, and redirects.
        return self.editor(self.object).post(request, pk=self.object.pk)


class BloxCrumbs:
    """The path at the top of a page. See `bcore.crumbs`."""

    #: The foreign key that leads to this record's parent, e.g. "customer".
    #: None starts the path at the sidebar entry.
    crumb_parent = None

    #: The last step on an edit or delete screen that sets no subtitle.
    crumb_label = None

    def get_crumbs(self):
        """[{"label", "href"}, ...]. Return [] to draw none."""
        from .crumbs import trail

        return trail(self)

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        # The method, not its result: a popup or an embedded form draws no
        # path, so it should not query for one.
        ctx["blox_crumbs"] = self.get_crumbs
        return ctx


class BloxDetailView(BloxCrumbs, BloxPost, BloxRoleScope, BloxColumns, BloxRowActions, BloxPanels,
                     BloxTabs, BloxEditInPlace, DetailView):
    template_name = "blox/detail.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        obj = self.object
        ctx["fields"] = [
            {"label": self.get_column_label(c), "value": self.get_cell(obj, c),
             "badge": self.get_badge(obj, c)}
            for c in self.visible_columns()
        ]
        ctx["title"] = str(obj)
        ctx["subtitle"] = self.model._meta.verbose_name
        ctx["actions"] = [a for a in self.get_row_actions(obj) if a["key"] != "view"]
        if self.edit_allowed():
            for action in ctx["actions"]:
                if action["key"] == "edit":
                    action["href"] = self.edit_href()
        editing = self.get_edit_context(obj)
        if editing is not None:
            ctx["edit_html"] = self.edit_html(editing)
            ctx["editing"] = True
        changes = self.get_history_panel(obj)
        if not self.tabs:
            panels = list(self.get_panels(obj))
            if changes is not None:
                panels.append(changes)
            ctx["panels"] = [] if editing is not None else [self.paginate_panel(p) for p in panels]
            ctx["show_details"] = editing is None
            return ctx

        spec = self.requested_tab()
        key = self.request.GET.get(self.tab_param, "")
        active = (spec["key"] if spec else
                  self.HISTORY if key == self.HISTORY and changes is not None else self.DETAILS)
        ctx["tabs"] = self.get_tabs(obj, active, changes is not None)
        ctx["show_details"] = active == self.DETAILS and editing is None
        if active == self.DETAILS:
            ctx["panels"] = [] if editing is not None else [
                self.paginate_panel(p) for p in self.get_panels(obj)]
        elif active == self.HISTORY:
            ctx["panels"] = [self.paginate_panel(changes)]
        else:
            from django.template.loader import render_to_string
            from django.utils.safestring import mark_safe

            child = self.embedded(spec, obj)
            child.object_list = child.get_queryset()
            child_ctx = child.get_context_data()
            child_ctx["embedded"] = True
            ctx["panels"] = []
            ctx["tab_html"] = mark_safe(render_to_string(
                "blox/_list_body.html", child_ctx, request=self.request))
        return ctx

    def get_history_panel(self, obj):
        """The record's field history, if its model has tracked fields.

        A field this user cannot see is left out of the history too -- its
        old values are the very thing `protect()` hides. Return None from an
        override to drop the panel from one screen.
        """
        tracked = history.TRACKED.get(self.model)
        if not tracked:
            return None
        visible = sorted(f for f in tracked if self.can_see(f))
        rows = history.for_record(obj).filter(field__in=visible)
        labels = {f: str(self.model._meta.get_field(f).verbose_name) for f in visible}
        cache = {}

        def cells(h):
            who = h.actor.get_full_name() or h.actor.get_username() if h.actor else "System"
            return [
                timezone.localtime(h.at).strftime("%d %b %Y, %H:%M"), who,
                labels[h.field][:1].upper() + labels[h.field][1:],
                history.display(self.model, h.field, h.old, cache),
                history.display(self.model, h.field, h.new, cache),
            ]

        return {"label": "History", "headers": ["When", "Who", "Field", "From", "To"],
                "rows": rows, "cells": cells, "page_param": "history",
                "empty": "No changes recorded yet.", "style": "cards"}


class BloxRelated:
    """Links from a record to the screens listing what belongs to it.

        class ProjectDetail(BloxRelated, BloxDetailView):
            model = Project
            related = [
                {"label": "Indents", "url_name": "indent_list",
                 "param": "project", "create_url_name": "indent_new",
                 "count": "indents"},
            ]

    Each entry becomes a link to that list filtered to this record --
    `/indents/?project=12` -- so the target screen needs `param` among its
    `filters`, and its create screen needs it among `prefill_fields` for the
    New link to arrive filled in. Neither is assumed: a name that the target
    does not accept just produces a link that filters nothing, which is
    visible immediately rather than failing quietly later.

    `path_kwargs` is the other shape: `{url kwarg: attribute on this record}`,
    reversed into the path instead of the query string.

        {"label": "Purchase orders", "url_name": "indent_po_list",
         "create_url_name": "indent_po_new",
         "path_kwargs": {"project": "project_id", "indent": "pk"}}

    -> `/projects/25/indents/1833/purchase-orders/`. Two things `param` cannot
    do, and both are why this exists:

    - **More than one value.** `param` carries the pk and nothing else, so a
      create form settled by two of this record's fields had to re-read the
      record it was already linked from.
    - **A value with no filter control.** A path value is read by the target's
      own `get_queryset`, so it never goes near `BloxFilters` -- which is the
      only way to narrow on a plain text field, there being no text control to
      infer.

    Both links take the same kwargs: under this shape the list and the create
    form are both nested routes. A record whose attribute is None is skipped
    rather than reversed -- `reverse` would raise NoReverseMatch and take the
    whole detail page down over one absent link.

    `count` is optional and names a reverse accessor to size. It costs one
    query per entry, so it is opt-in rather than always on -- five related
    lists with counts is five extra queries on a page that otherwise runs two.
    """

    #: Dicts of label / url_name, plus either `param` or `path_kwargs`, plus
    #: optional create_url_name and count. Empty renders no related section.
    related = ()

    def related_path_kwargs(self, spec):
        """This record's values for a `path_kwargs` entry, or None.

        None when any of them is null: a purchase-order link off an indent with
        no project cannot be reversed, and raising NoReverseMatch here would
        blank the whole detail page rather than the one link that cannot be
        built.
        """
        values = {}
        for key, attr in spec["path_kwargs"].items():
            value = getattr(self.object, attr, None)
            if value is None:
                return None
            values[key] = value
        return values

    def get_related_links(self):
        links = []
        for spec in self.related:
            create = spec.get("create_url_name")
            accessor = spec.get("count")
            extra = spec.get("params") or {}
            if spec.get("path_kwargs"):
                values = self.related_path_kwargs(spec)
                if values is None:
                    continue
                href = reverse(spec["url_name"], kwargs=values)
                if extra:
                    href = f"{href}?{urlencode(extra)}"
                create_href = reverse(create, kwargs=values) if create else None
            else:
                param, pk = spec["param"], self.object.pk
                # `params` for the same reason a row action has them: a target
                # with a filter default needs that key passed blank, or the
                # link quietly means less than its label says.
                query = urlencode({param: pk, **extra})
                href = f"{reverse(spec['url_name'])}?{query}"
                create_href = f"{reverse(create)}?{param}={pk}" if create else None
            links.append({
                "label": spec["label"],
                "href": href,
                "create_href": create_href,
                "count": getattr(self.object, accessor).count() if accessor else None,
            })
        return links

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        if self.related:
            ctx["related"] = self.get_related_links()
        return ctx


class BloxSuccessUrl:
    """Where to go after a successful save or delete."""

    #: Route name to return to. Takes no arguments -- a list, normally.
    success_url_name = None

    #: Reverse that route with the saved record's pk instead. For a save that
    #: hands on to a second screen about the same record -- create a user,
    #: then set their password -- where a no-argument reverse cannot say which
    #: record it landed on.
    success_url_pk = False

    def get_success_url(self):
        """Back to wherever the screen says.

        Without this Django falls back to the object's get_absolute_url and
        raises if the model has none -- a save that works but errors on the
        redirect, which reads as the save having failed.
        """
        if self.success_url_name:
            if self.success_url_pk:
                return reverse(self.success_url_name, args=[self.object.pk])
            return reverse(self.success_url_name)
        return super().get_success_url()


class BloxFieldTuning:
    """Input hints and lookup/suggest widgets on a mapping of fields.

    Its own base because both a form screen and BloxInlines apply these,
    and BloxInlines is mixed into a DetailView too -- where there is no
    ModelForm and so no BloxFormMixin to inherit them from.
    """

    INPUT_TYPES = {
        forms.DateInput: ("date", "%Y-%m-%d", "%Y-%m-%d"),
        forms.DateTimeInput: ("datetime-local", "%Y-%m-%dT%H:%M", "%Y-%m-%dT%H:%M"),
        forms.TimeInput: ("time", "%H:%M", "%H:%M"),
    }

    def apply_input_hints(self, form):
        """Give one form's widgets the input type and keyboard that suit it."""
        self.tune_fields(form.fields)

    def tune_fields(self, fields):
        """Set the input hints on a mapping of name -> field.

        Takes fields rather than a form so it can be pointed at a form
        class's `base_fields`, which is the only place that reaches a
        formset's `empty_form` -- see `BloxInlines.build_formsets`.

        Numbers: `type="number"` alone is not enough -- iOS still opens the
        full keyboard with a number row, so entering an amount means hunting
        for the decimal point. `inputmode` selects the numeric pad.

        Dates and times: the native input types open the OS calendar and
        clock. They only work if the value is in the exact format the browser
        expects, so the widget format is pinned and the same format is added
        to what the field will accept back -- otherwise the picker renders
        empty and a valid submission is rejected.

        setdefault, not assignment: a screen that already set these meant it.
        """
        for field in fields.values():
            widget = field.widget

            # Many-to-many: chips with a search box instead of a Ctrl-click
            # list nobody knows how to use. Exact class, so a widget a screen
            # chose (checkboxes, say) is left alone.
            if type(widget) is forms.SelectMultiple:
                multi = BloxMultiSelectWidget(attrs=dict(widget.attrs))
                # The field owns the options; a new widget starts with none.
                multi.choices = field.choices
                field.widget = multi
                continue

            if isinstance(widget, forms.NumberInput):
                decimal = isinstance(field, (forms.DecimalField, forms.FloatField))
                widget.attrs.setdefault("inputmode", "decimal" if decimal else "numeric")
                continue

            for widget_class, (input_type, fmt, accepted) in self.INPUT_TYPES.items():
                # Exact class, not isinstance: DateInput, DateTimeInput and
                # TimeInput are siblings, and a subclass a screen supplied is
                # a deliberate choice this should not overwrite.
                if type(widget) is widget_class:
                    widget.input_type = input_type
                    widget.format = fmt
                    if accepted not in field.input_formats:
                        field.input_formats = [accepted, *field.input_formats]
                    break

    def apply_lookups(self, fields, lookups):
        """Swap in the lookup widget on the named fields.

        Takes a fields mapping for the same reason tune_fields does: it has to
        be pointed at a form class's `base_fields` for inline formsets, or
        `empty_form` never sees it and every added row gets a plain select
        while the rows already on the page get the dropdown.
        """
        for name, spec in (lookups or {}).items():
            field = fields.get(name)
            if field is None:
                continue
            lookup, create, edit = self.read_lookup(spec)
            lookup = lookup.for_user(self.request.user)
            if not lookup.allowed(self.request.user):
                # No dropdown that can only 403. A form field is then locked
                # by lock_unusable_lookups; see there.
                continue
            old = field.widget
            widget = BloxLookupWidget(
                lookup, attrs=dict(old.attrs),
                create_url=self.create_url(lookup, create),
                edit_url=self.edit_url(lookup, edit),
            )
            # The field owns the option list; a freshly built widget has none,
            # and without this the select renders empty and the current value
            # silently disappears on an edit page.
            widget.choices = field.choices
            field.widget = widget

    def apply_field_choices(self, fields):
        """Narrow a choice field to the values this screen allows.

        Assigning `choices` also sets the widget's, so the option disappears
        and the field stops accepting it in one step -- hiding it in the
        template alone would leave the value perfectly postable.
        """
        for name, allowed in (self.field_choices or {}).items():
            field = fields.get(name)
            if field is None or not hasattr(field, "choices"):
                continue
            keep = {str(value) for value in allowed}
            field.choices = [c for c in field.choices if str(c[0]) in keep]

    def apply_suggests(self, fields, suggests):
        """Swap in the suggest widget on the named text fields.

        Pointed at `base_fields` for inline formsets, like apply_lookups and
        for the same reason: `empty_form` builds a fresh form every time it is
        read, so a row added by JavaScript would get a plain box while the
        rows already on the page suggested.
        """
        for name, spec in (suggests or {}).items():
            field = fields.get(name)
            if field is None:
                continue
            lookup, fills, create, strict = self.read_suggest(spec)
            lookup = lookup.for_user(self.request.user)
            if not lookup.allowed(self.request.user):
                # The field is free text; it just gets no suggestions.
                continue
            # A fill naming an extra the user cannot see would copy nothing,
            # but quietly; drop it so the sibling field is simply left alone.
            if fills:
                fills = {f: k for f, k in fills.items() if k in (lookup.extra_fields or {})}
            field.widget = BloxSuggestWidget(
                lookup, fills=fills, attrs=dict(field.widget.attrs),
                create_url=self.create_url(lookup, create), strict=strict,
            )

    def check_strict(self, form, suggests):
        """Refuse text that is not in the catalogue, for `"strict": True`.

        Only text that was changed: a record saved before the rule keeps the
        name it has until someone edits it.
        """
        user = self.request.user
        for name, spec in (suggests or {}).items():
            lookup, _fills, create, strict = self.read_suggest(spec)
            text = form.cleaned_data.get(name)
            if not strict or not text or name not in form.changed_data:
                continue
            lookup = lookup.for_user(user)
            label = lookup.listed(text, user)
            if label is not None:
                # "cement" is saved the way the list spells it.
                form.cleaned_data[name] = label
                continue
            near = lookup.nearest(text, user)[:1] if lookup.allowed(user) else []
            meant = f" Did you mean \u201c{lookup.get_label(near[0])}\u201d?" if near else ""
            add = " or add it with +" if self.create_url(lookup, create) else ""
            form.add_error(name, f"\u201c{text}\u201d is not in the list.{meant} Choose from the list{add}.")

    def with_strict(self, form_class, suggests):
        """The form class with `check_strict` in its clean(), or as it was."""
        if not any(self.read_suggest(spec)[3] for spec in (suggests or {}).values()):
            return form_class
        screen = self

        def clean(form):
            cleaned = super(Strict, form).clean()
            screen.check_strict(form, suggests)
            return cleaned

        Strict = type(form_class.__name__, (form_class,), {"clean": clean,
                                                           "__module__": form_class.__module__})
        return Strict

    @staticmethod
    def read_suggest(spec):
        """Accepts a bare lookup or the dict form, so the common case is short."""
        if isinstance(spec, dict):
            return spec["lookup"], spec.get("fills"), spec.get("create"), spec.get("strict", False)
        return spec, None, None, False

    @staticmethod
    def read_lookup(spec):
        """Accepts a bare lookup or the dict form, same shape as `suggests`."""
        if isinstance(spec, dict):
            return spec["lookup"], spec.get("create"), spec.get("edit")
        return spec, None, None

    def create_url(self, lookup, create):
        """The "+" popup's URL for this field, or None to draw no "+".

        Three things have to agree before the button exists: the field asked
        for it (`create`), the lookup offers it (`create_fields`), and this
        user may use it (`create_groups`). A button drawn without the third
        opens a popup that 403s, which reads as broken rather than as
        not-for-you -- the same rule `action_groups` follows on a list.

        The URL is the lookup's own route, so no app writes a second screen or
        a second URLconf line to make a field extendable.
        """
        if not create:
            return None
        return lookup.create_url() if lookup.can_create(self.request.user) else None

    def edit_url(self, lookup, edit):
        """The pencil's URL for this field, or None to draw no pencil.

        Drawn when the field asked (`edit`), the lookup names its edit screen
        (`update_url_name`) and that screen admits this user. Whether this
        user may edit the chosen record is that screen's queryset, asked when
        the popup opens.
        """
        if not edit:
            return None
        return lookup.edit_url() if lookup.can_edit(self.request.user) else None


class BloxFormMixin(BloxFieldTuning, BloxRoleScope, BloxFieldAccess, BloxSuccessUrl):
    """A ModelForm built from the model when the screen doesn't supply one.

    Kept apart from BloxSuccessUrl because DeleteView needs the redirect but
    must NOT get this form class: since Django 4.0 a DeleteView is form-based,
    and handing it a ModelForm makes every POST fail validation and re-render
    the confirmation page -- a delete button that looks like it did nothing.
    """

    #: Editable field names. None means every editable field on the model.
    form_fields = None

    #: A form class to use instead of one built from the model. It is handed
    #: the record as `instance`, like the ModelForm it replaces, so a form
    #: that wants it under another name needs a two-line subclass rather than
    #: a hook here.
    form_class = None

    #: Other screens about this same record, drawn beside the submit button.
    #: Each: {"label", "url_name", optional "allow_groups"}. The route is
    #: reversed with the record's pk, so these are an edit screen's -- a
    #: create screen has no record yet and draws none.
    form_links = ()

    #: Fields that take the whole row instead of half of it. None means work
    #: it out: anything rendered as a textarea, since a two-line box in a
    #: half-width column is unusable.
    full_width_fields = None

    #: Group fields under headings. Each: {"label", "fields", optional "help",
    #: optional "collapsed"}. Fields not named in any section are drawn first,
    #: with no heading, so adding a section never hides a field:
    #:
    #:     form_sections = [{"label": "SEO", "fields": SEO_FIELDS, "collapsed": True}]
    #:
    #: A collapsed section opens by itself when one of its fields has an error.
    form_sections = ()

    #: Field name -> BloxLookup, turning that field's plain select into a
    #: type-to-search dropdown. A field with no entry keeps the plain select,
    #: so a missing declaration degrades instead of raising.
    lookups = {}

    #: Field name -> the values it may offer, narrowing the model's own
    #: choices for this screen. Enforced, not merely hidden: the field
    #: validates against what is left, so a hand-made POST naming a dropped
    #: value is rejected rather than saved.
    field_choices = {}

    #: Field name -> BloxLookup for a **text** field: the box suggests from
    #: the catalogue and still accepts anything typed. Use it where the list
    #: is a head start rather than the set of legal answers.
    #:
    #: A dict instead names fields to fill from the picked row:
    #:
    #:     suggests = {"name": {"lookup": MaterialLookup,
    #:                          "fills": {"unit": "unit"}}}
    #:
    #: `fills` is {form field: key in the row}, and the keys come from the
    #: lookup's `extra_fields`.
    suggests = {}

    #: Relation field -> the lookup path from that field's model back to the
    #: user, e.g. {"raised_by": "user"}. The field opens set to whoever is
    #: signed in. The path comes from the screen for the same reason
    #: `scope_path` does: only the app knows how its records relate to people.
    prefill_user = {}

    #: Relation field -> the path from that field's model to the user allowed
    #: to choose it, e.g. {"project": "site_engineers__user"}. The field can
    #: then only be set to a row this user reaches.
    #:
    #: This is a server-side rule, not a narrower list of options. BloxScope
    #: narrows what a screen *reads*; without this, nothing narrowed what it
    #: *writes*, and a ModelChoiceField validates against its queryset -- so a
    #: posted pk that was never rendered was still accepted. Measured: a site
    #: engineer created an indent on a project they have no access to, landing
    #: it in another engineer's data where they could not even see it
    #: afterwards.
    scope_relations = {}

    #: Group names exempt from `scope_relations`. Same meaning and usually the
    #: same value as BloxScope's, so a screen using both declares it twice --
    #: they are separate mixins and a form screen need not have the other.
    scope_exempt_groups = ()

    def apply_scope_relations(self, form):
        """Narrow each declared relation field to rows this user may choose.

        Applied to the form itself rather than to the rendered widget, because
        the widget is not what validates. Django checks a submitted pk against
        the field's queryset, so narrowing the queryset rejects a hand-posted
        id with "Select a valid choice" -- there is nothing for the front end
        to remove.

        A field that is not on this form is skipped rather than raising: which
        fields render depends on `form_fields`, and a screen that hides one
        should not start erroring because it is still named here.
        """
        if not self.scope_relations:
            return
        if scope_exempt(self.request.user, self.scope_exempt_groups):
            return
        for name, path in self.scope_relations.items():
            field = form.fields.get(name)
            if field is None or not hasattr(field, "queryset"):
                continue
            field.queryset = field.queryset.filter(
                **{path: self.request.user}
            ).distinct()

    #: Relation field -> {lookup path on that field's model: URL key holding
    #: the value}, narrowing what the field may be set to by something in the
    #: **URL** rather than by the signed-in user:
    #:
    #:     relation_filters = {"raised_by": {"projects": "project"}}
    #:
    #: On /projects/25/indents/new/ the raised_by field offers only the
    #: engineers on project 25. `scope_relations` is the same idea keyed on
    #: the user; this one is keyed on where you are.
    #:
    #: Narrows the field's **queryset**, so a hand-posted pk from another
    #: project comes back "Select a valid choice" -- the front end is not what
    #: enforces it. Where the field is a `lookups` dropdown, the values are
    #: also handed to the widget so the search endpoint narrows to match; see
    #: `BloxLookup.narrow_by`. Without that the box would still offer every
    #: row, and picking one would fail validation on save with nothing on the
    #: dropdown to say why.
    #:
    #: A key missing from the URL narrows nothing, so the same screen class
    #: serves a flat route and a nested one.
    relation_filters = {}

    def relation_filter_values(self, spec):
        """Resolve one entry's {path: url key} against this request's URL.

        Path first and query string second, exactly as `get_initial` reads
        `prefill_fields` -- deliberately the same rule, because the value that
        narrows the field is usually the value that fills its neighbour. Two
        different resolutions would let the form show project 25 while
        offering project 99's engineers, and nothing on the page would say so.

        Returns None when any key is absent: a partly-applied narrowing is a
        list that looks filtered and is not.
        """
        values = {}
        for path, key in spec.items():
            for source in (getattr(self, "kwargs", None) or {}, self.request.GET):
                if key in source:
                    values[path] = source[key]
            if path not in values:
                return None
        return values

    def apply_relation_filters(self, form):
        """Narrow declared relation fields by what the URL says.

        Runs after `apply_lookups`, because it also tunes the widget that
        method installed -- a dropdown left pointing at the unnarrowed
        endpoint offers rows the field will refuse.

        A field not on this form is skipped rather than raising, same as
        `apply_scope_relations`: which fields render depends on
        `form_fields`, and hiding one should not start erroring.
        """
        for name, spec in self.relation_filters.items():
            field = form.fields.get(name)
            if field is None or not hasattr(field, "queryset"):
                continue
            values = self.relation_filter_values(spec)
            if values is None:
                continue
            field.queryset = field.queryset.filter(**values).distinct()
            widget = getattr(field, "widget", None)
            if isinstance(widget, BloxLookupWidget):
                # {path: value} -> {url key: value}: the endpoint is told which
                # query key to read, and the lookup's own `narrow_by` decides
                # what path that key means on its model.
                widget.params = {key: values[path] for path, key in spec.items()}

    #: Field names rendered but not editable. Django's `disabled` ignores what
    #: was posted and keeps the field's `initial`, so a hand-edited DOM cannot
    #: write one -- the same guarantee `BloxInline.readonly` gives a child row.
    #:
    #: A **required** field left disabled with nothing in `initial` cannot be
    #: satisfied: the form fails validation on a box the user is not allowed
    #: to fill, with no way forward. Lock a required field only where the
    #: screen also supplies its value.
    readonly = ()

    def get_readonly_fields(self):
        """Which fields are locked on this request.

        A method as well as an attribute because the answer is often per user:
        a field auto-filled from whoever is signed in should be locked for
        them and still choosable by someone it could not be filled for.
        """
        return self.readonly

    def apply_field_access(self, form):
        """Drop hidden fields from the form and lock the view-only ones.

        Removed from `form.fields`, not just left undrawn: a field still on the
        form takes whatever is posted for it, so a hand-made POST would write a
        value the user is not allowed to see. Works on a `form_class` form too.
        """
        hidden, locked = self.hidden_names(), self.locked_names()
        if getattr(self, "object", None) is None:
            self.refuse_unsaveable(form, hidden, locked)
        for name in hidden:
            form.fields.pop(name, None)
        for name in locked:
            field = form.fields.get(name)
            if field is not None:
                field.disabled = True

    def refuse_unsaveable(self, form, hidden, locked):
        """403 a create form this user could never save.

        Hidden, a field the database needs (not null, no default) is saved
        empty and the save crashes. Locked with nothing filled in, a required
        field fails validation on a box the user cannot touch. Either way the
        form cannot be saved, so it is refused when opened rather than after
        the user has filled it in.
        """
        initial = form.initial
        for name in sorted(hidden | locked):
            if name not in form.fields:
                continue
            try:
                field = self.model._meta.get_field(name)
            except FieldDoesNotExist:
                continue
            # An M2M is saved after the row, so leaving it empty never crashes.
            if field.many_to_many or field.has_default() \
                    or getattr(field, "has_db_default", lambda: False)():
                continue
            if name in hidden:
                # Taken off the form, so not even a filled-in value is saved.
                stuck = not field.null
            else:
                stuck = not field.blank and initial.get(name) in (None, "")
            if stuck:
                raise PermissionDenied(
                    f"You cannot create a {self.model._meta.verbose_name}: it needs "
                    f"{field.verbose_name}, which you do not have access to."
                )

    def apply_readonly(self, form):
        for name in self.get_readonly_fields():
            field = form.fields.get(name)
            if field is not None:
                field.disabled = True

    #: To-many relations to prefetch on the object being edited. Explicit,
    #: never inferred: prefetch costs a query per relation whether or not
    #: anything reads it. On a form the thing that reads them is the inline
    #: rows, so this is where it pays.
    prefetch_related = ()

    #: Field names this screen accepts as starting values from the URL --
    #: /invoices/new/?customer=3 and /customers/3/invoices/new/ both open with
    #: that customer chosen. A list, never "whatever is in the URL": naming
    #: them keeps every prefillable field greppable, and means hiding a field
    #: later cannot leave a link quietly still setting it.
    #:
    #: Read on edit screens as well as create screens. A ModelForm merges
    #: `initial` over the instance, so a URL naming a relation shows that
    #: relation on the form whatever the record says, and saving writes it --
    #: `scope_relations` narrows what can be chosen but does not stop the
    #: record moving between rows the user may already reach. An update screen
    #: that must not be re-parented drops the field in `get_form_fields`
    #: instead.
    prefill_fields = ()

    def get_initial(self):
        """Starting values, plus anything the URL or the signed-in user supplies."""
        initial = super().get_initial()
        if self.prefill_fields:
            allowed = set(self.prefill_fields) & set(self.get_form_fields())
            for name in allowed:
                # Path first, query string second, so GET wins a clash: the
                # path says where you are and the query string is what was
                # asked for, and the more specific of the two should win.
                #
                # The same allowlist governs both. Reading kwargs without it
                # would let any route segment set any field it happened to
                # share a name with.
                for source in (getattr(self, "kwargs", None) or {}, self.request.GET):
                    if name in source:
                        initial[name] = source[name]
        return self.apply_user_prefill(initial)

    def apply_user_prefill(self, initial):
        """Fill declared fields with the row that belongs to the signed-in user.

        Runs after the URL prefill and never overwrites it, so a link that
        names the field still wins -- raising an indent on someone else's
        behalf stays possible.

        No row for this user means the field is simply left blank: the people
        who fill these forms are not always the ones the field points at, and
        refusing to render would take the screen away from everyone else.

        Create screens only. A ModelForm merges `initial` over the instance it
        was given, so on an edit screen this would rewrite the field to
        whoever opened the page -- an indent would change hands just by being
        looked at, and the form would show the new name as though it had
        always been there.
        """
        if not self.prefill_user or getattr(self, "object", None) is not None:
            return initial
        editable = set(self.get_form_fields())
        for name, path in self.prefill_user.items():
            if name in initial or name not in editable:
                continue
            try:
                related = self.model._meta.get_field(name).related_model
            except FieldDoesNotExist:
                continue
            if related is None:
                continue
            obj = related._default_manager.filter(**{path: self.request.user}).first()
            if obj is not None:
                initial[name] = obj.pk
        return initial

    def validate(self, form):
        """A rule this screen enforces, beyond what the fields already check.

        Runs inside the form's `clean()`, so errors land on the fields they
        belong to and the page comes back with the values still filled in.
        Attach them with `add_error`, or raise `ValidationError` for one that
        belongs to the record rather than to any single field:

            def validate(self, form):
                start = form.cleaned_data.get("start_date")
                end = form.cleaned_data.get("end_date")
                if start and end and end < start:
                    form.add_error("end_date", "Before the start date.")

        `form.cleaned_data` holds only the fields that passed their own
        checks, so read with `.get()` -- a rule spanning two fields cannot
        assume both arrived.

        **A rule about the data belongs on the model**, in `Model.clean()`.
        Django runs it during the form's own validation and bcore already
        surfaces it on the right field, so a rule written there holds for the
        admin, an importer and a management command too. This hook is for a
        rule that belongs to *this screen* -- something true of an indent
        raised from a project and not of every indent ever made.

        Empty by default: a screen that says nothing validates exactly as it
        did before.
        """

    def save_related(self, form):
        """Runs after the record is written, before after_save.

        Where anything saved alongside it goes -- inline rows, most obviously
        -- because it needs the parent to have a primary key first.
        """

    def before_save(self, form):
        """Runs after validation, before the record is written.

        The form is validated, so `form.instance` is the object about to be
        saved and can still be changed.
        """

    def after_save(self, obj, created):
        """Runs once the record is written and has a primary key.

        `created` is True on a create, False on an edit. Anything that needs
        the pk -- a related row, a notification -- belongs here, not in
        before_save where the pk does not exist yet.
        """

    def form_valid(self, form):
        # self.object is None on a create and the record on an edit, and
        # super() overwrites it, so the answer has to be taken first.
        created = self.object is None
        self.before_save(form)
        response = super().form_valid(form)
        self.save_related(form)
        self.after_save(self.object, created)
        return response

    def get_queryset(self):
        qs = super().get_queryset()
        return qs.prefetch_related(*self.prefetch_related) if self.prefetch_related else qs

    def get_form_fields(self):
        if self.form_fields is not None:
            return list(self.form_fields)
        # _meta.fields is concrete columns only, so many_to_many has to be
        # added by hand. Left out, an M2M is simply absent from the form and
        # nothing says so -- the screen saves happily, having never offered
        # the field. ModelForm.save() handles the writing once it is there.
        return [
            f.name
            for f in self.model._meta.fields
            if f.editable and not f.primary_key
        ] + [f.name for f in self.model._meta.many_to_many if f.editable]

    def get_form_class(self):
        """The screen's own form, else one built from the model.

        `form_class` is for the screens whose form is not a picture of the
        record -- setting a password, where the field is not a column and
        Django already ships the form that does it right.
        """
        form_class = self.form_class
        if form_class is None:
            form_class = modelform_factory(self.model, fields=self.get_form_fields())
        return self.with_validate(self.with_strict(form_class, self.suggests))

    def with_validate(self, form_class):
        """Wrap a form class so the screen's `validate` runs in its clean().

        A subclass rather than assigning onto the class handed in: a screen's
        `form_class` is usually shared -- `PurchaseOrderUpdate.suggests =
        PurchaseOrderCreate.suggests` is the house style -- and patching it
        would attach one screen's rule to every screen using that form.

        Inside `clean()` and not in `form_valid` so errors reach the fields
        they belong to. Added afterwards they would be on a form that has
        already reported itself valid, and the page would redraw claiming a
        save that did not happen.
        """
        screen = self

        class ValidatedForm(form_class):
            def clean(self):
                cleaned = super().clean()
                screen.validate(self)
                return cleaned

        # Keeps tracebacks and any name-based debugging readable; an
        # anonymous "ValidatedForm" in every stack is its own small tax.
        ValidatedForm.__name__ = form_class.__name__
        ValidatedForm.__qualname__ = form_class.__qualname__
        return ValidatedForm

    def get_form(self, form_class=None):
        form = super().get_form(form_class)
        self.apply_input_hints(form)
        self.apply_lookups(form.fields, self.lookups)
        self.apply_suggests(form.fields, self.suggests)
        self.apply_field_choices(form.fields)
        self.apply_scope_relations(form)
        # After the lookups: this one tunes the widget they installed.
        self.apply_relation_filters(form)
        # Last. Disabled has to survive whatever the others did to the field.
        self.apply_readonly(form)
        self.apply_field_access(form)
        self.lock_unusable_lookups(form)
        return form

    def lock_unusable_lookups(self, form):
        """A field whose lookup this user may not call is locked to its value.

        Left alone, the dropdown's search would 403 and the plain <select>
        under it would still list every row as an <option> -- so a lookup
        limited to the back office would hand an engineer every name in the
        page source anyway. Narrowed to the current value and disabled, the
        field shows what it is set to and nothing else, and a posted value is
        ignored.
        """
        user = self.request.user
        for name, spec in (self.lookups or {}).items():
            lookup = self.read_lookup(spec)[0]
            field = form.fields.get(name)
            if field is None or lookup.allowed(user) or not hasattr(field, "queryset"):
                continue
            current = form.initial.get(name)
            pk = getattr(current, "pk", current)
            field.queryset = (field.queryset.filter(pk=pk) if pk not in (None, "")
                              else field.queryset.none())
            field.widget.choices = field.choices
            field.disabled = True

    #: Widget class -> (input type, value format, extra input format).
    #: Django renders all three of these as type="text", which means no
    #: calendar and no clock on any device. The native types give the OS
    #: picker with no JavaScript.
    def get_form_links(self):
        """Other screens about this same record, drawn beside the submit.

        Skipped entirely on a create screen: there is no record yet, so the
        route has no pk to take and the link would be a NoReverseMatch on a
        page that is otherwise fine.
        """
        if getattr(self, "object", None) is None:
            return []
        out = []
        for spec in self.form_links:
            groups = spec.get("allow_groups")
            if groups and not self.form_link_permitted(groups):
                continue
            out.append({
                "label": spec["label"],
                "href": reverse(spec["url_name"], args=[self.object.pk]),
            })
        return out

    def form_link_permitted(self, groups):
        user = self.request.user
        if not user.is_authenticated:
            return False
        return user.is_superuser or bool(set(groups) & user_group_names(user))

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["form_links"] = self.get_form_links()
        return ctx

    def is_full_width(self, bound_field):
        if self.full_width_fields is not None:
            return bound_field.name in self.full_width_fields
        return isinstance(bound_field.field.widget, Textarea)

    def get_field_layout(self, form):
        """Fields paired with whether each spans the row.

        The template cannot ask a widget what it is without naming widget
        classes, so the decision is made here and arrives as a flag.
        """
        return [{"field": f, "wide": self.is_full_width(f)} for f in form]

    def get_form_sections(self, form):
        """The field layout split into the screen's `form_sections`.

        Returns None when the screen declares none, so the template draws the
        one plain grid it always has.
        """
        if not self.form_sections:
            return None
        rows = {row["field"].name: row for row in self.get_field_layout(form)}
        named, sections = set(), []
        for spec in self.form_sections:
            # A name the form does not have (dropped by get_form_fields, say)
            # is skipped rather than raised over.
            section_rows = [rows[name] for name in spec["fields"] if name in rows]
            named.update(spec["fields"])
            if section_rows:
                sections.append({
                    "label": spec["label"],
                    "help": spec.get("help", ""),
                    "collapsed": spec.get("collapsed", False)
                    and not any(r["field"].errors for r in section_rows),
                    "rows": section_rows,
                })
        rest = [row for name, row in rows.items() if name not in named]
        if rest:
            sections.insert(0, {"label": "", "help": "", "collapsed": False, "rows": rest})
        return sections


class BloxInline:
    """One set of child rows edited inside a parent's form.

    Declared as a class rather than a dict so a screen can override how its
    rows behave -- the same reason Django's admin uses InlineModelAdmin.
    """

    #: The child model. Required.
    model = None

    #: Which of the child's fields to edit. None means all editable ones
    #: except the link back to the parent, which the formset fills in itself.
    fields = None

    #: Name of the FK back to the parent. Only needed when the child has more
    #: than one FK to it, where Django cannot tell which one links the rows.
    fk_name = None

    #: Blank rows offered for new entries. With JavaScript on, one is enough
    #: -- the "add row" button makes more. This is what a browser without it
    #: falls back to, so it is not zero.
    extra = 1

    #: Ceiling on rows. None means no limit.
    max_num = None

    #: Floor on rows actually filled in, **enforced on save**. 0 means a
    #: parent may be saved with no children at all, which is the default
    #: because plenty of children are genuinely optional.
    #:
    #: Set it where the parent is meaningless without them: an indent with no
    #: materials is a request for nothing. Without it the form saves happily
    #: and the record reads as complete -- there is no error to see, which is
    #: the worst shape a missing rule can take.
    #:
    #: Counts rows that were filled in, not rows that were rendered: an empty
    #: `extra` row is not an entry, and a row ticked for deletion is on its
    #: way out. Django's own `min_num` counts rendered forms, so it would be
    #: satisfied by the blank row bcore always draws.
    min_num = 0

    #: Message when `min_num` is not met. None builds one from the label.
    min_num_message = None

    can_delete = True

    #: Whether the "Add row" button is drawn.
    can_add = True

    #: Heading above the rows. None uses the child model's plural name.
    label = None

    #: Fields rendered as text, not inputs. Django's `disabled` ignores what
    #: was posted, so a hand-edited DOM cannot write them.
    readonly = ()

    #: Name -> forms.Field for inputs the child model has no column for.
    #: ModelForm.save ignores them; the screen reads them from cleaned_data.
    extra_form_fields = {}

    #: Field name -> BloxLookup for this inline's own fields.
    lookups = {}

    #: Same, for a text field that suggests from a catalogue and still takes
    #: anything typed. See BloxFormMixin.suggests for the dict form.
    suggests = {}

    @classmethod
    def row_readonly(cls, instance):
        """Field names frozen on this row alone, on top of `readonly`."""
        return ()

    @classmethod
    def get_fields(cls):
        if cls.fields is not None:
            return list(cls.fields)
        return [
            f.name
            for f in cls.model._meta.fields
            if f.editable and not f.primary_key and f.name != cls.fk_name
        ]

    @classmethod
    def get_label(cls):
        return cls.label or cls.model._meta.verbose_name_plural

    @classmethod
    def formset_class(cls, parent_model, extra=None):
        kwargs = {}
        if cls.extra_form_fields:
            kwargs["form"] = type(
                f"{cls.__name__}Form", (forms.ModelForm,), dict(cls.extra_form_fields)
            )
        return inlineformset_factory(
            parent_model,
            cls.model,
            fields=cls.get_fields(),
            fk_name=cls.fk_name,
            extra=cls.extra if extra is None else extra,
            max_num=cls.max_num,
            can_delete=cls.can_delete,
            **kwargs,
        )

    @classmethod
    def freeze_rows(cls, formset):
        """Apply row_readonly to each built row."""
        for form in formset.forms:
            for name in cls.row_readonly(form.instance):
                field = form.fields.get(name)
                if field is not None:
                    field.disabled = True


class BloxInlines(BloxFieldTuning):
    """Opt-in: child rows edited on the page, whichever screen that is.

        class InvoiceCreate(BloxInlines, BloxCreateView):
            model = Invoice
            inlines = [LineInline, PaymentInline]

        class InvoiceDetail(BloxInlines, BloxDetailView):
            model = Invoice
            inlines = [ReceiptInline]

    The two save differently and the screen says nothing about which: on a
    form screen the rows go through `form_valid` with the parent, and on a
    screen with no parent form they submit on their own and land back on the
    same page. The rows carry the name the POST arrives under, so it is the
    page that decides, not an attribute.

    On a form screen, list it before the view class so its `form_valid` runs
    first -- the child rows have to be checked before the parent is written,
    or an invalid line saves the invoice anyway and the page comes back with
    errors on a record that already exists.
    """

    inlines = ()

    #: Button text under the rows where they submit on their own. A form
    #: screen has the parent form's own submit and ignores this.
    inlines_submit = "Save"

    def get_inline_initial(self, inline):
        """Starting values for an inline's blank rows, or None for none.

        A list of dicts, one per row to offer. Where a screen knows which rows
        the user is about to fill in -- every active labour type for this
        contractor, say -- offering them beaten is the difference between
        typing and picking.

        Ignored on POST: the management form decides how many rows came back,
        and seeding against that would fight it.
        """
        return None

    def build_formsets(self, data=None, files=None, instance=None):
        formsets = []
        for inline in self.inlines:
            # Only on GET. On POST the submitted management form is the
            # authority on row count.
            initial = None if data is not None else self.get_inline_initial(inline)
            # extra has to cover the seeded rows or Django renders fewer forms
            # than there are initial dicts and the surplus is dropped in
            # silence.
            extra = inline.extra + len(initial) if initial else None
            formset_class = inline.formset_class(self.model, extra=extra)
            formset_class.form = self.with_strict(formset_class.form, inline.suggests)
            # Tune the form class, not each built form. `empty_form` builds a
            # fresh form on every access and is never in `formset.forms`, so
            # per-form tuning skips the "Add row" template: every added row
            # comes back as type="text" with no calendar and no numeric pad,
            # while the rows already on the page have both. Nothing errors --
            # the row just quietly loses its picker.
            # Before `formset.forms`, which deepcopies base_fields; after it
            # the built forms keep the untuned copies.
            self.tune_fields(formset_class.form.base_fields)
            self.apply_lookups(formset_class.form.base_fields, inline.lookups)
            self.apply_suggests(formset_class.form.base_fields, inline.suggests)
            for name in inline.readonly:
                field = formset_class.form.base_fields.get(name)
                if field is not None:
                    field.disabled = True
            can_add = inline.can_add and self.apply_inline_access(inline, formset_class)
            formset = formset_class(
                data, files, instance=instance, prefix=inline.__name__.lower(),
                initial=initial,
            )
            if not can_add:
                # New rows would be saved without a field this user cannot
                # set. Existing rows stay editable; the formset refuses any
                # row past them, so a hand-made POST cannot add one either.
                formset.extra = 0
                formset.max_num = len(formset.get_queryset())
                formset.validate_max = True
            inline.freeze_rows(formset)
            formsets.append({"meta": inline, "label": inline.get_label(), "formset": formset,
                             "can_add": can_add})
        return formsets

    def apply_inline_access(self, inline, formset_class):
        """Protected fields on the child model, applied to every row.

        Taken off the form class like on a parent form, so a hand-made POST
        cannot write a hidden field on a child row. Returns False when a new
        row could not be saved by this user: a hidden field the database needs,
        or a locked required one -- either way a new row would crash or never
        validate.
        """
        user = getattr(self.request, "user", None)
        fields = formset_class.form.base_fields
        can_add = True
        for name in sorted(access.PROTECTED.get(inline.model, ())):
            if name not in fields:
                continue
            got = access.level(user, inline.model, name)
            if got == access.SHOWN:
                continue
            field = inline.model._meta.get_field(name)
            has_default = field.has_default() or getattr(field, "has_db_default", lambda: False)()
            if not field.many_to_many and not has_default and (
                not field.null if got == access.HIDDEN else not field.blank
            ):
                can_add = False
            if got == access.HIDDEN:
                del fields[name]
            else:
                fields[name].disabled = True
        return can_add

    def get_formsets(self):
        """Built once per request.

        On an invalid POST the same bound formsets have to come back, or the
        page re-renders empty rows and the user loses what they typed.
        """
        if not hasattr(self, "_formsets"):
            bound = self.request.method in ("POST", "PUT")
            self._formsets = self.build_formsets(
                self.request.POST if bound else None,
                self.request.FILES if bound else None,
                instance=self.object,
            )
        return self._formsets

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        formsets = self.get_formsets()
        ctx["inlines"] = formsets
        ctx["inlines_submit"] = self.inlines_submit
        # Without enctype the browser posts file inputs as a filename string
        # and request.FILES arrives empty -- the upload is simply not there,
        # and an optional field shows as unchanged rather than erroring.
        # Asked of the formsets rather than set by hand: a FileField added to
        # an inline model later is covered without anyone remembering this.
        ctx["inlines_multipart"] = any(e["formset"].is_multipart() for e in formsets)
        return ctx

    def filled_rows(self, entry):
        """How many rows this formset is actually submitting.

        Not `len(formset.forms)`: bcore always draws a blank `extra` row, so
        counting rendered forms would call an empty form one entry. And not
        `has_changed()` either -- on an edit screen an untouched existing row
        has changed nothing and is still very much a row.

        A form that validated has `cleaned_data`; a blank extra row's is `{}`.
        Rows ticked for deletion are on their way out and do not count.
        """
        kept = 0
        for form in entry["formset"].forms:
            data = getattr(form, "cleaned_data", None)
            if not data or data.get("DELETE"):
                continue
            kept += 1
        return kept

    def check_min_rows(self, entry):
        """Whether this formset meets its inline's `min_num`.

        Runs after `is_valid()`, which is what populates `cleaned_data`.
        The message is added to the formset's non-form errors, where
        `_inline.html` already renders it -- above the rows, which is where
        "add at least one" has to be read.
        """
        inline = entry["meta"]
        least = getattr(inline, "min_num", 0)
        if not least or self.filled_rows(entry) >= least:
            return True
        message = getattr(inline, "min_num_message", None) or (
            f"Add at least {least} {entry['label'].lower()}."
            if least > 1 else f"Add at least one row to {entry['label'].lower()}."
        )
        # Appending to the private list is how a non-form error is added after
        # the fact; the public non_form_errors() only reads it. Guarded because
        # it is only built once is_valid() has run.
        if entry["formset"]._non_form_errors is None:
            entry["formset"].full_clean()
        entry["formset"]._non_form_errors.append(message)
        return False

    def formsets_valid(self, formsets):
        """Django's own validation, plus each inline's `min_num`.

        One method because both save paths need the same answer -- the form
        path here and the standalone `post_inlines`. Listed as two `all()`
        calls rather than one so the min-num check runs on every formset and
        the page comes back naming all of them, not just the first.
        """
        valid = all(e["formset"].is_valid() for e in formsets)
        enough = all(self.check_min_rows(e) for e in formsets)
        return valid and enough

    def form_valid(self, form):
        formsets = self.get_formsets()
        for entry in formsets:
            entry["formset"].instance = form.instance
        if not self.formsets_valid(formsets):
            return self.form_invalid(form)
        return super().form_valid(form)

    def save_related(self, form):
        super().save_related(form)
        self.save_formsets(self.object, self.get_formsets())

    @blox_post("inlines")
    def post_inlines(self, request, *args, **kwargs):
        """Rows submitted on their own, from a screen with no parent form.

        For rows a reader of the record fills in as part of reading it -- how
        much of each ordered line turned up -- where sending them to a second
        screen loses the figures they are entering against.

        The POST goes to the screen's own URL, so this needs no route and the
        screen's BloxAccess and BloxScope already guard it.
        """
        self.object = self.get_object()
        formsets = self.get_formsets()
        if not self.formsets_valid(formsets):
            return self.render_to_response(self.get_context_data(object=self.object))
        self.save_formsets(self.object, formsets)
        self.after_inlines_save(self.object)
        # Back to the same page by its own path, which keeps the query string.
        return redirect(request.get_full_path())

    def save_formsets(self, obj, formsets):
        """Write the rows. Both paths come through here, so the hooks fire once.

        The cache drop at the end is the load-bearing part -- see
        drop_prefetched.
        """
        self.before_inlines_save(obj, formsets)
        for entry in formsets:
            entry["formset"].instance = obj
            entry["formset"].save()
        self.drop_prefetched(obj, formsets)

    def drop_prefetched(self, obj, formsets):
        """Forget the parent's cached copy of the rows just written.

        `prefetch_related` caches the children on the parent, and a formset
        writes rows without touching that cache. So a model method called from
        after_inlines_save or after_save walks `obj.lines.all()` and reads the
        quantities as they were when the page was drawn: recording a full
        delivery left the order on "delivery pending" for ever. The save is
        genuinely fine, which is why it reads as a broken status rule rather
        than a stale read.

        Keyed on the accessor the relation is prefetched under -- `lines` for
        `related_name="lines"` -- so only the relations these formsets wrote
        are dropped and a sibling prefetch survives.

        A `Prefetch(..., to_attr=...)` is a plain attribute rather than a cache
        entry and is not reachable from here; re-read it yourself if a hook
        needs it.
        """
        cache = getattr(obj, "_prefetched_objects_cache", None)
        if not cache:
            return
        for entry in formsets:
            fk = getattr(entry["formset"], "fk", None)
            if fk is not None:
                cache.pop(fk.remote_field.get_accessor_name(), None)

    def before_inlines_save(self, obj, formsets):
        """Hook for the stored row values, the last point that still sees them.

        Both paths call it: the standalone save and the form screen's
        save_related. The rows have validated and are about to be written, so
        a column the posted figure is measured against -- a running total, a
        previous status -- has to be read here or not at all.

        `formsets` is what `get_formsets()` returns: one dict per inline with
        `meta`, `label` and `formset`.
        """

    def after_inlines_save(self, obj):
        """Hook for whatever the saved rows imply -- a status recomputed.

        Only the standalone save calls it. On a form screen the parent is
        being written in the same request, so `after_save` is the hook.
        """


class BloxCreateView(BloxCrumbs, BloxPost, BloxFormMixin, CreateView):
    template_name = "blox/form.html"

    #: Page heading. None names the model.
    title = None

    #: The line under it. None names the model.
    subtitle = None

    #: Submit button text. None names the model.
    submit_label = None

    #: A BloxLookup on this model with `did_you_mean = True`. Set, the screen
    #: asks before it saves a record that looks like one already there, as the
    #: lookup's own "+" does.
    did_you_mean = None

    #: What it is asking about, while it is asking.
    similar = None

    def post(self, request, *args, **kwargs):
        # Here and not in form_valid, which an import calls for every row with
        # nobody there to answer.
        if self.did_you_mean and self.post_field not in request.POST:
            self.object = None
            form = self.get_form()
            if form.is_valid():
                lookup = self.did_you_mean.for_user(request.user)
                self.similar = lookup.lookalikes(form.instance, request.user,
                                                 anyway="blox-anyway" in request.POST)
                if self.similar:
                    return self.form_invalid(form)
        return super().post(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["similar"] = self.similar
        name = self.model._meta.verbose_name
        ctx["rows"] = self.get_field_layout(ctx["form"])
        ctx["sections"] = self.get_form_sections(ctx["form"])
        ctx["title"] = self.title or f"New {name}"
        ctx["subtitle"] = self.subtitle or self.model._meta.verbose_name_plural
        ctx["submit_label"] = self.submit_label or f"Create {name}"
        return ctx


class BloxUpdateView(BloxCrumbs, BloxPost, BloxFormMixin, UpdateView):
    template_name = "blox/form.html"
    crumb_label = "Edit"

    #: Page heading. None uses the record's own name.
    title = None

    #: The line under it. None says which model is being edited. Worth setting
    #: on a screen that edits one thing about a record rather than the record:
    #: "Edit user" over a password form describes the wrong page.
    subtitle = None

    #: Submit button text.
    submit_label = "Save changes"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["rows"] = self.get_field_layout(ctx["form"])
        ctx["sections"] = self.get_form_sections(ctx["form"])
        ctx["title"] = self.title or str(self.object)
        ctx["subtitle"] = self.subtitle or f"Edit {self.model._meta.verbose_name}"
        ctx["submit_label"] = self.submit_label
        return ctx


class BloxDeleteView(BloxCrumbs, BloxPost, BloxRoleScope, BloxSuccessUrl, DeleteView):
    template_name = "blox/confirm_delete.html"
    crumb_label = "Delete"

    def before_delete(self, obj):
        """Runs while the record still exists and still has its pk."""

    def after_delete(self, pk):
        """Runs once it is gone. Only the pk is left to identify it by."""

    def delete_record(self, obj):
        """The delete itself, with both hooks, in one transaction.

        The one way a record is deleted by bcore: this page's button and a
        list's bulk delete both call it, so a hook written here runs however
        the record went. In a transaction so a record that turns out to be
        protected also undoes whatever before_delete wrote.
        """
        from django.db import transaction

        pk = obj.pk
        with transaction.atomic():
            self.before_delete(obj)
            obj.delete()
        self.after_delete(pk)

    def form_valid(self, form):
        from django.http import HttpResponseRedirect

        # Before the delete: a success URL may read the record.
        success_url = self.get_success_url()
        try:
            self.delete_record(self.object)
        except ProtectedError as exc:
            # A FK with on_delete=PROTECT raises here, and Django does not
            # catch it: the Delete button returns a 500 rather than saying
            # what is still using the record. Re-render the confirmation with
            # the reason instead.
            return self.render_to_response(
                self.get_context_data(protected=self.describe_protected(exc))
            )
        return HttpResponseRedirect(success_url)

    def describe_protected(self, exc):
        """What is still referencing the record, in readable terms.

        The exception carries the offending objects, so the page can name them
        rather than saying "cannot delete" and leaving the user to guess which
        of a dozen relations is the problem.
        """
        blockers = list(getattr(exc, "protected_objects", []) or [])
        labels = [str(obj) for obj in blockers[:5]]
        model = (
            blockers[0]._meta.verbose_name_plural if blockers else "other records"
        )
        return {
            "model": model,
            "labels": labels,
            "extra": max(0, len(blockers) - len(labels)),
        }

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["title"] = str(self.object)
        ctx["subtitle"] = f"Delete {self.model._meta.verbose_name}"
        ctx["cancel_url"] = self.get_cancel_url()
        return ctx

    def get_cancel_url(self):
        """Where Cancel goes: wherever a delete would have landed.

        `get_success_url()` rather than `success_url_name`, because a nested
        screen overrides the method to keep its parent in the URL -- reading
        the attribute would send Cancel to a list that is not the one the user
        came from, or to nothing at all.

        The referer is only a fallback. It is absent whenever the browser
        declines to send one, and it is *this page* after a reload or after
        the ProtectedError re-render, which is what made Cancel reload the
        confirmation and read as a dead button.
        """
        try:
            return self.get_success_url()
        except (ImproperlyConfigured, NoReverseMatch, AttributeError):
            # No success URL declared. Nothing to fix here -- the screen is
            # already redirecting somewhere by luck after a real delete.
            pass
        referer = self.request.META.get("HTTP_REFERER")
        if referer and urlparse(referer).path != self.request.path:
            return referer
        return ".."

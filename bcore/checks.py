"""Startup warnings for screens that will render badly at scale.

An FK with no `BloxLookup` renders every row of the target table as an
`<option>`. On a small table that is correct and cheap. On a large one it is
thousands of tags in the HTML on every page load, and nothing in Django
complains -- the page works, it is just slow, and it gets slower as the data
grows rather than when the code is written.

So the warning carries a real row count instead of guessing: a rule that fired
on every undeclared FK would cry wolf on a three-row category table, which is
exactly the case a plain select is right for.

Silence one with SILENCED_SYSTEM_CHECKS = ["blox.W001"], or raise the bar with
BLOX_LOOKUP_WARN_AT.
"""

from django.conf import settings
from django.core.checks import Error, Warning, register
from django.db import DatabaseError
from django.db.models import ForeignKey, ManyToManyField
from django.urls import NoReverseMatch, reverse

from .filters import resolve_path
from .nav import get_nav, routes

#: Warn once the target table is bigger than this. Matches the default
#: BloxLookup.inline_limit, so the advice and the widget agree on "large".
DEFAULT_WARN_AT = 100


def warn_at():
    return getattr(settings, "BLOX_LOOKUP_WARN_AT", DEFAULT_WARN_AT)


def screen_classes():
    """Every routed view class, in URLconf order.

    The walk itself lives in nav.py, which needs the same map keyed by class
    to resolve a sidebar entry's URL. Two copies would drift, and the drift
    would read as a screen that warns here but cannot be linked there.
    """
    return list(routes())


def row_count(model):
    """Rows in `model`, or None if the database cannot answer.

    Returns None rather than raising on a database that is missing, empty or
    not yet migrated -- `manage.py check` runs before `migrate`, and a check
    that explodes there blocks the very command you use to set the project up.
    """
    try:
        return model._default_manager.count()
    except DatabaseError:
        return None
    except Exception:
        return None


def parent_link(parent_model, child_model, fk_name):
    """The child FK that points back at the parent, or None.

    Uses Django's own resolver, so this agrees with what
    inlineformset_factory actually removes rather than guessing by name.
    """
    try:
        from django.forms.models import _get_foreign_key

        return _get_foreign_key(parent_model, child_model, fk_name=fk_name)
    except Exception:
        for field in child_model._meta.fields:
            if isinstance(field, ForeignKey) and field.related_model is parent_model:
                return field
        return None


def fk_fields(model, names):
    """(name, field) for each named path that lands on a foreign key.

    The name is carried alongside the field because a filter may span
    relations -- "contractor__project" -- and both the lookups key and the
    warning text have to use the whole path, not the last segment. Keyed on
    field.name instead, a declared lookup would not be found and every
    spanning FK filter would warn even when it was already handled.
    """
    out = []
    for name in names or ():
        field, _ = resolve_path(model, name)
        # M2M counts: as a filter it renders the same select of every row, and
        # a BloxLookup drives it the same way. (On a *form* an M2M is a
        # multi-select that BloxLookup cannot drive yet, so form fields are
        # filtered to ForeignKey by their caller.)
        if isinstance(field, (ForeignKey, ManyToManyField)):
            out.append((name, field))
    return out


def check_field(where, model, field, lookups, limit, key=None):
    """One warning, or None if this FK is fine as a plain select.

    `key` is how the screen names the field -- a path for a spanning filter,
    otherwise the field's own name -- and is what `lookups` is keyed by.
    """
    key = key or field.name
    if key in (lookups or {}):
        return None
    count = row_count(field.related_model)
    if count is None or count <= limit:
        return None

    target = field.related_model.__name__
    return Warning(
        f"{where} renders every {target} as an <option> ({count} rows).",
        hint=(
            f"Declare a BloxLookup for '{key}' so it becomes a "
            f"type-to-search dropdown that fetches on demand:\n"
            f"    class {target}Lookup(BloxLookup):\n"
            f"        model = {target}\n"
            f"        search_fields = [...]\n"
            f"        url_name = '{target.lower()}_lookup'\n"
            f"then add  lookups = {{'{key}': {target}Lookup}}  to the screen "
            f"and route the endpoint in urls.py.\n"
            f"If a plain select is intended here, raise BLOX_LOOKUP_WARN_AT or "
            f"silence blox.W001."
        ),
        id="blox.W001",
    )


@register()
def check_lookup_coverage(app_configs, **kwargs):
    """Flag FK filters and FK form fields that will render a whole table."""
    limit = warn_at()
    issues = []

    for screen in screen_classes():
        model = getattr(screen, "model", None)
        if model is None:
            continue
        name = f"{screen.__module__}.{screen.__name__}"
        lookups = getattr(screen, "lookups", {})

        # Filter bar: an FK filter with no lookup is a select of every row.
        for key, field in fk_fields(model, getattr(screen, "filters", ())):
            issue = check_field(
                f"{name}.filters['{key}']", model, field, lookups, limit, key=key
            )
            if issue:
                issues.append(issue)

        # Form fields. form_fields=None means every editable field, so the
        # check has to resolve that the same way BloxFormMixin does or it
        # misses the default case entirely -- which is most screens.
        if hasattr(screen, "get_form_fields"):
            names = screen.form_fields
            if names is None:
                names = [
                    f.name for f in model._meta.fields if f.editable and not f.primary_key
                ]
            for key, field in fk_fields(model, names):
                if isinstance(field, ManyToManyField):
                    continue
                issue = check_field(
                    f"{name}.form ('{key}')", model, field, lookups, limit, key=key
                )
                if issue:
                    issues.append(issue)

        # Inline rows have their own model, fields and lookups.
        for inline in getattr(screen, "inlines", ()) or ():
            child = getattr(inline, "model", None)
            if child is None:
                continue
            try:
                names = inline.get_fields()
            except Exception:
                continue
            # The FK back to the parent is never a control: the formset fills
            # it in and inlineformset_factory strips it from the form. Warning
            # about it would fire on every inline that exists.
            parent_fk = parent_link(model, child, getattr(inline, "fk_name", None))
            for key, field in fk_fields(child, names):
                if parent_fk is not None and field.name == parent_fk.name:
                    continue
                issue = check_field(
                    f"{name} inline {inline.__name__} ('{key}')",
                    child,
                    field,
                    getattr(inline, "lookups", {}),
                    limit,
                    key=key,
                )
                if issue:
                    issues.append(issue)

    return issues


@register()
def check_nav(app_configs, **kwargs):
    """Flag sidebar entries that cannot be drawn.

    An entry with nowhere to point is skipped at render rather than drawn as a
    dead link, so without this it leaves no trace at all: the screen exists,
    the nav declares it, and the sidebar is simply one row shorter.
    """
    sidebar = get_nav()
    if sidebar is None:
        return []

    issues = []
    for item in sidebar.items:
        where = f"Nav entry {item.label!r}"

        if item.url:
            continue

        name = item.url_name
        if name is None:
            candidates = item.route_candidates()
            if not candidates:
                screen = getattr(item.screen, "__name__", item.screen)
                issues.append(
                    Error(
                        f"{where} names {screen}, which is not routed.",
                        hint="Add it to urls.py, or give the entry url= for a "
                             "plain link.",
                        id="blox.E001",
                    )
                )
                continue
            if len(candidates) > 1:
                issues.append(
                    Error(
                        f"{where} is routed {len(candidates)} times "
                        f"({', '.join(candidates)}); the sidebar links the "
                        f"first, which may not be the one you mean.",
                        hint=f"Set url_name='{candidates[0]}' on the entry to "
                             f"choose. Every route still lights it.",
                        id="blox.E001",
                    )
                )
            name = candidates[0]

        try:
            reverse(name)
        except NoReverseMatch:
            issues.append(
                Error(
                    f"{where} points at '{name}', which does not reverse.",
                    hint="Check the name against urls.py. A list route that "
                         "takes arguments cannot be a sidebar entry.",
                    id="blox.E001",
                )
            )

    return issues


def suggest_lookup(spec):
    """The lookup out of a `suggests` entry, which takes two shapes.

    `{"name": MaterialLookup}` and `{"name": {"lookup": MaterialLookup,
    "fills": {...}}}` are both legal, so reading one shape would skip half the
    declarations and check them without saying so.
    """
    if isinstance(spec, dict):
        return spec.get("lookup")
    return spec


def referenced_lookups():
    """Every BloxLookup a routed screen names, once each.

    Walked from the screens rather than from urls.py because `as_view()`
    returns a closure -- the URLconf holds a function with no way back to the
    class that made it.
    """
    from .views import BloxLookup

    found = {}
    holders = []
    for screen in screen_classes():
        holders.append(screen)
        holders.extend(getattr(screen, "inlines", ()) or ())

    for holder in holders:
        # suggest_lookup for both: `lookups` takes the dict shape too
        # ({"lookup": X, "create": True}), and reading only the bare shape
        # skipped those lookups without saying so.
        specs = [suggest_lookup(s) for s in (getattr(holder, "lookups", {}) or {}).values()]
        specs += [
            suggest_lookup(s) for s in (getattr(holder, "suggests", {}) or {}).values()
        ]
        for spec in specs:
            if isinstance(spec, type) and issubclass(spec, BloxLookup):
                found.setdefault(f"{spec.__module__}.{spec.__name__}", spec)
    return list(found.values())


@register()
def check_lookup_hooks(app_configs, **kwargs):
    """Flag a BloxLookup hook written with the instance signature.

    `BloxLookup.__init_subclass__` already refuses one written that way in a
    class body, so in the ordinary case this never fires. It is here for the
    hook assigned after the class exists -- `ProjectLookup.get_queryset =
    lambda self: ...` -- which __init_subclass__ has already run past, and it
    reports that as a line of check output rather than as a TypeError from a
    JSON endpoint nobody is watching.
    """
    from .views import BloxLookup

    issues = []
    for lookup in referenced_lookups():
        where = f"{lookup.__module__}.{lookup.__name__}"
        for name in BloxLookup.HOOKS:
            raw = lookup.__dict__.get(name)
            if raw is not None and not isinstance(raw, classmethod):
                issues.append(
                    Error(
                        f"{where}.{name} is not a classmethod.",
                        hint=(
                            f"BloxLookup is a declaration, not a view -- "
                            f"as_view() returns a function and there is no "
                            f"instance. Write it as:\n"
                            f"    @classmethod\n"
                            f"    def {name}(cls, ...):\n"
                            f"A `self` here raises TypeError on every call to "
                            f"the endpoint, and the widget reports that only "
                            f"by degrading to a plain <select>."
                        ),
                        id="blox.E002",
                    )
                )
    return issues



@register()
def check_lookup_popups(app_configs, **kwargs):
    """blox.E012: a relation in a "+" form with no lookup of its own.
    blox.E013: `update_url_name` that the popup pencil cannot open."""
    issues = []
    for lookup in referenced_lookups():
        where = f"{lookup.__module__}.{lookup.__name__}"
        for name in lookup.create_fields:
            try:
                field = lookup.model._meta.get_field(name)
            except Exception:
                continue
            if field.is_relation and name not in lookup.lookups:
                issues.append(Error(
                    f"{where}: create_fields has '{name}', a relation with no entry in lookups. "
                    f"The popup would list every {field.related_model.__name__} to anyone who "
                    f"opens it and accept any of them.",
                    hint=f"Add lookups = {{'{name}': <a BloxLookup for "
                         f"{field.related_model.__name__}>}} to {lookup.__name__}.",
                    id="blox.E012",
                ))
        if not lookup.update_url_name:
            continue
        if lookup.edit_screen() is None:
            issues.append(Error(
                f"{where}: update_url_name '{lookup.update_url_name}' is not the route of a "
                f"BloxUpdateView, so no pencil is drawn.",
                hint="Name the route of the record's edit screen.",
                id="blox.E013",
            ))
            continue
        model_fields = {f.name for f in lookup.model._meta.get_fields()}
        for param in sorted(lookup.edit_route_params() - {"pk"}):
            if param not in model_fields:
                issues.append(Error(
                    f"{where}: the route '{lookup.update_url_name}' needs '{param}', which "
                    f"{lookup.model.__name__} has no field for, so the popup cannot open it.",
                    hint=f"Name the URL value after the record's field, or use an edit "
                         f"route that needs only the pk.",
                    id="blox.E013",
                ))
    return issues


@register()
def check_spelling(app_configs, **kwargs):
    """blox.E014: `did_you_mean` without the package that finds near names."""
    from importlib.util import find_spec

    if find_spec("rapidfuzz"):
        return []
    lookups = {sub for lookup in referenced_lookups() for sub in (lookup, *lookup.lookups.values())}
    lookups |= {screen.did_you_mean for screen in screen_classes()
                if getattr(screen, "did_you_mean", None)}
    return [
        Error(
            f"{lookup.__module__}.{lookup.__name__} has did_you_mean = True, which needs rapidfuzz.",
            hint='pip install "django-blox[spelling]"',
            id="blox.E014",
        )
        for lookup in sorted(lookups, key=lambda each: each.__name__) if lookup.did_you_mean
    ]


def declared_at(view, attr):
    """`shop/screens.py:44` -- where `attr` is set in the screen's
    class body, else where the class starts. None if the source is not there."""
    import inspect
    import os

    for klass in view.__mro__:
        if attr not in vars(klass):
            continue
        try:
            lines, start = inspect.getsourcelines(klass)
            path = os.path.relpath(inspect.getsourcefile(klass))
        except (OSError, TypeError):
            return None
        for n, line in enumerate(lines):
            if line.strip().startswith(f"{attr} ") or line.strip().startswith(f"{attr}="):
                return f"{path}:{start + n}"
        return f"{path}:{start}"
    return None


@register()
def check_calendar_fields(app_configs, **kwargs):
    """`calendar_start` / `calendar_end` name a date or datetime field.

    Without this a typo is a 500 the first time someone opens the Calendar
    tab, not an error at startup.
    """
    from django.core.exceptions import FieldDoesNotExist
    from django.db.models import DateField

    issues = []
    for view in screen_classes():
        model = getattr(view, "model", None)
        if model is None or not getattr(view, "calendar_start", None):
            continue
        for attr in ("calendar_start", "calendar_end"):
            name = getattr(view, attr, None)
            if not name:
                continue
            try:
                field = model._meta.get_field(name)
            except FieldDoesNotExist:
                field = None
            # DateTimeField subclasses DateField, so this admits both.
            if isinstance(field, DateField):
                continue
            where = declared_at(view, attr)
            head = f"{view.__name__}" + (f" ({where})" if where else "")
            if field is None:
                problem = f"{model.__name__} has no field called '{name}'."
            else:
                problem = f"'{name}' is not a date or datetime field."
            issues.append(Error(
                f"{head}: {attr} = '{name}'. {problem}",
                hint=f"Use a date field on {model.__name__}, like {attr} = 'start_date'.",
                id="blox.E003",
            ))
    return issues



# -- declarations that fail silently ------------------------------------------
#
# A Blox screen is a class body, and an attribute Django does not read is just
# an unused attribute: the screen renders its default and nothing points at
# the line. Each check below is one of those, found at startup instead.

#: The screen kinds. A routed class subclassing one of these is a Blox screen.
def blox_screens():
    from . import views as v

    kinds = (v.BloxListView, v.BloxDetailView, v.BloxCreateView, v.BloxUpdateView,
             v.BloxDeleteView)
    return [s for s in screen_classes() if isinstance(s, type) and issubclass(s, kinds)]


def head(view, attr=None):
    where = declared_at(view, attr) if attr else declared_at(view, "model")
    return f"{view.__name__}" + (f" ({where})" if where else "")


@register()
def check_open_screens(app_configs, **kwargs):
    """blox.E004: no BloxAccess at all. blox.W003: open to everyone signed in.

    An empty `allow_groups` means groups are not consulted, not that nobody
    may enter -- so a screen that forgot the line is open, and looks exactly
    like one that is open on purpose. `open_to_all = True` says which it is.
    """
    from . import views as v

    issues = []
    for view in blox_screens():
        if not issubclass(view, v.BloxAccess):
            # An app's own access mixin, not built on BloxAccess, names its
            # check has_access, the same seam BloxNav reads.
            if callable(getattr(view, "has_access", None)):
                continue
            issues.append(Error(
                f"{head(view)}: has no BloxAccess, so anyone who can reach the "
                f"server can open it, signed in or not.",
                hint="Add BloxAccess to the bases with allow_groups, or with "
                     "open_to_all = True if every signed-in user may open it.",
                id="blox.E004",
            ))
            continue
        gated = view.allow_groups or view.permission_required or view.staff_only
        if gated and view.open_to_all:
            issues.append(Warning(
                f"{head(view, 'open_to_all')}: says open_to_all but also limits who may open it.",
                hint="Remove open_to_all, or remove the limit.",
                id="blox.W003",
            ))
        elif not gated and not view.open_to_all:
            who = "everyone, signed in or not" if not view.login_required else "every signed-in user"
            issues.append(Warning(
                f"{head(view)}: has no allow_groups, so {who} can open it.",
                hint="Add allow_groups = [...], or open_to_all = True if that is on purpose.",
                id="blox.W003",
            ))
    for lookup in referenced_lookups():
        if lookup.allow_groups or lookup.open_to_all:
            continue
        issues.append(Warning(
            f"{head(lookup, 'model')}: lookup has no allow_groups, so every signed-in "
            f"user can search it.",
            hint="Add allow_groups = [...] naming the groups whose forms use it, or "
                 "open_to_all = True if every signed-in user may.",
            id="blox.W003",
        ))
    return issues


#: The mixins that have to come before the view class, and what goes wrong
#: when one does not. Listed after it, Django's own method runs first and
#: the mixin's never runs at all.
ORDERED = {
    "BloxAccess": "View.dispatch runs first, so nobody's access is checked",
    "BloxScope": "the rows are fetched before it narrows them, so every row is visible",
    "BloxSearch": "the rows are fetched before it searches, so the box does nothing",
    "BloxFilters": "the rows are fetched before it filters, so the filters do nothing",
    "BloxInlines": "the parent saves before the rows are checked, so a bad row still saves the parent",
}


@register()
def check_mixin_order(app_configs, **kwargs):
    """blox.E005: a mixin listed after the view class, where it never runs."""
    from . import views as v

    kinds = (v.BloxListView, v.BloxDetailView, v.BloxCreateView, v.BloxUpdateView,
             v.BloxDeleteView)
    issues = []
    for view in blox_screens():
        mro = view.__mro__
        first_view = min(mro.index(k) for k in kinds if k in mro)
        for name, harm in ORDERED.items():
            mixin = getattr(v, name)
            if mixin in mro and mro.index(mixin) > first_view:
                issues.append(Error(
                    f"{head(view)}: {name} is listed after the view class, so {harm}.",
                    hint=f"Move {name} before {mro[first_view].__name__} in the class bases.",
                    id="blox.E005",
                ))
    return issues


def known_names():
    """Every attribute any bcore class defines, with the class it comes from."""
    from . import views as v

    found = {}
    for obj in vars(v).values():
        if isinstance(obj, type) and obj.__module__ == v.__name__:
            for klass in obj.__mro__:
                if klass.__module__ != v.__name__:
                    continue
                for name in vars(klass):
                    if not name.startswith("_"):
                        found.setdefault(name, klass.__name__)
    return found


#: Names from other frameworks that people reach for, and the Blox name.
OTHER_NAMES = {
    "list_display": "columns",
    "list_filter": "filters",
    "fields_order": "columns",
    "exclude": "form_fields",
    "list_per_page": "paginate_by",
    "ordering_fields": "ordering",
}


@register()
def check_unknown_attributes(app_configs, **kwargs):
    """blox.W004: a screen attribute nothing reads.

    Three cases, each a screen that renders its defaults with no traceback:
    a setting from a mixin the screen does not inherit (search_fields without
    BloxSearch), a near-miss of a real name (serach_fields), and a name from
    Django's admin (list_filter).
    """
    import difflib

    known = known_names()
    issues = []
    for view in blox_screens():
        here = set()
        for klass in view.__mro__[1:]:
            here.update(vars(klass))
        for name in vars(view):
            if name.startswith("_") or name.isupper() or name in here:
                continue
            if name in known:
                problem = (f"{name} does nothing here: it comes from {known[name]}, "
                           f"which {view.__name__} does not inherit.")
                hint = f"Add {known[name]} to the bases, before the view class."
            elif name in OTHER_NAMES:
                problem = f"{name} is not a Blox setting."
                hint = f"Blox calls it {OTHER_NAMES[name]}."
            else:
                close = difflib.get_close_matches(name, here | set(known), n=1, cutoff=0.85)
                if not close:
                    continue
                problem = f"{name} is not a Blox setting."
                hint = f"Did you mean {close[0]}?"
                if close[0] not in here:
                    hint += f" It also needs {known[close[0]]} in the bases."
            issues.append(Warning(f"{head(view, name)}: {problem}", hint=hint, id="blox.W004"))
    return issues


def url_names():
    """Every route name the URLconf can reverse, namespaced ones included."""
    from django.urls import get_resolver

    names = set()

    def walk(resolver, prefix):
        for key in resolver.reverse_dict.keys():
            if isinstance(key, str):
                names.add(prefix + key)
        for ns, (_, sub) in resolver.namespace_dict.items():
            walk(sub, f"{prefix}{ns}:")

    walk(get_resolver(), "")
    return names


def named_routes(view):
    """(where, url name) for every route a screen declares it will link to."""
    out = []
    for attr in ("create_url_name", "detail_url_name", "update_url_name",
                 "delete_url_name", "success_url_name"):
        name = getattr(view, attr, None)
        if name:
            out.append((attr, attr, name))
    for attr in ("links", "extra_row_actions", "form_links", "related"):
        for i, spec in enumerate(getattr(view, attr, None) or ()):
            if not isinstance(spec, dict):
                continue
            for key in ("url_name", "create_url_name"):
                if spec.get(key):
                    out.append((attr, f"{attr}[{i}]['{key}']", spec[key]))
    return out


@register()
def check_route_names(app_configs, **kwargs):
    """blox.E006: a link to a route that does not exist.

    Raises NoReverseMatch when the page renders, so the screen 500s for the
    first person who opens it, and nothing says so before then.
    """
    names = url_names()
    issues = []
    for view in blox_screens():
        for attr, where, name in named_routes(view):
            if name not in names:
                close = __import__("difflib").get_close_matches(name, names, n=1, cutoff=0.8)
                issues.append(Error(
                    f"{head(view, attr)}: {where} = '{name}', and there is no route called that.",
                    hint=(f"Did you mean '{close[0]}'?" if close
                          else "Add the route to urls.py, or fix the name."),
                    id="blox.E006",
                ))
    return issues


@register()
def check_silent_settings(app_configs, **kwargs):
    """blox.W005: a filter or prefill that does nothing. blox.E007: a search
    field that does not exist, which 500s the first time someone searches."""
    from django.core.exceptions import FieldDoesNotExist

    from .filters import control_kind

    issues = []
    for view in blox_screens():
        model = getattr(view, "model", None)
        if model is None:
            continue
        virtual = getattr(view, "virtual_filters", {}) or {}
        for name in getattr(view, "filters", ()) or ():
            if name in virtual:
                continue
            field, _ = resolve_path(model, name)
            if field is None:
                issues.append(Warning(
                    f"{head(view, 'filters')}: filters names '{name}', which {model.__name__} "
                    f"does not have. It is skipped.",
                    hint="Fix the name, or declare it in virtual_filters if the screen reads it itself.",
                    id="blox.W005",
                ))
            elif control_kind(field) is None:
                issues.append(Warning(
                    f"{head(view, 'filters')}: filters names '{name}', which has no filter "
                    f"control (only links, choices, yes/no, text, numbers, files and dates do). "
                    f"It is skipped.",
                    hint="Narrow the list in get_queryset, or give the field choices.",
                    id="blox.W005",
                ))
        for name in getattr(view, "prefill_fields", ()) or ():
            try:
                model._meta.get_field(name)
            except FieldDoesNotExist:
                issues.append(Warning(
                    f"{head(view, 'prefill_fields')}: prefill_fields names '{name}', which "
                    f"{model.__name__} does not have. It fills nothing.",
                    hint="Use a field name from the model.",
                    id="blox.W005",
                ))
        for path in getattr(view, "search_fields", ()) or ():
            field, _ = resolve_path(model, path)
            if field is None:
                issues.append(Error(
                    f"{head(view, 'search_fields')}: search_fields names '{path}', which "
                    f"{model.__name__} does not have. The first search would crash.",
                    hint="Use a field path from the model, like 'customer__name'.",
                    id="blox.E007",
                ))
    return issues


@register()
def check_history_middleware(app_configs, **kwargs):
    """blox.W006: fields are tracked but nothing tells history who is signed in.

    Every change would still be recorded, all of them as "System" -- a
    history that looks complete and cannot say who did anything.
    """
    from .history import TRACKED

    name = "bcore.history.HistoryMiddleware"
    if not TRACKED or name in getattr(settings, "MIDDLEWARE", ()):
        return []
    return [Warning(
        "Fields are tracked with track(), but HistoryMiddleware is not in MIDDLEWARE, "
        "so every change is recorded as made by \"System\".",
        hint=f"Add '{name}' to MIDDLEWARE, after AuthenticationMiddleware.",
        id="blox.W006",
    )]


#: Rows past which an unindexed sort or filter column is worth a warning.
#: Below it a full scan is too quick to notice.
DEFAULT_INDEX_WARN_AT = 10_000


def indexed_leads(model):
    """Fields an index starts with -- the ones ORDER BY or WHERE can use.

    An index on (project, date) serves `project` but not `date` alone, so
    only the first field of each counts.
    """
    meta = model._meta
    leads = set()
    for field in meta.concrete_fields:
        # A ForeignKey has db_index on by default; unique and pk are indexes.
        if field.primary_key or field.unique or field.db_index:
            leads.add(field.name)
    for index in meta.indexes:
        if index.fields:
            leads.add(index.fields[0].lstrip("-"))
    for constraint in meta.constraints:
        fields = getattr(constraint, "fields", ())
        if fields:
            leads.add(fields[0])
    for group in meta.unique_together:
        if group:
            leads.add(group[0])
    return leads


def sorted_or_filtered(view):
    """Field names a list orders, sorts or filters on, on its own model."""
    from django.core.exceptions import FieldDoesNotExist

    from .filters import control_kind

    model = view.model
    names = []
    for item in [*(getattr(view, "ordering", None) or ()), *(model._meta.ordering or ())]:
        if isinstance(item, str):
            names.append(item.lstrip("-?"))
    sortable = getattr(view, "sortable", None)
    if sortable is None:
        columns = getattr(view, "columns", None)
        sortable = columns if columns is not None else [
            f.name for f in model._meta.concrete_fields if not f.primary_key]
    names += list(sortable)
    for name in getattr(view, "filters", ()) or ():
        if "__" not in name:
            names.append(name)
    out = []
    for name in names:
        if "__" in name or name in out:
            continue
        try:
            field = model._meta.get_field(name)
        except FieldDoesNotExist:
            continue  # an annotation: not a column, nothing to index
        if field.concrete and not field.many_to_many:
            out.append(name)
    return out


@register()
def check_index_coverage(app_configs, **kwargs):
    """blox.W002: a big table sorted or filtered on a column with no index.

    Measured on SQLite: an unindexed ORDER BY cost 34 ms at 200k rows and
    358 ms at 2.2M, against 0.05 ms indexed. Nothing errors -- the list just
    gets slower as the table grows -- so the warning carries the real row
    count and stays quiet until the table is big enough to matter.
    """
    from . import views as v

    limit = getattr(settings, "BLOX_INDEX_WARN_AT", DEFAULT_INDEX_WARN_AT)
    issues, counted = [], {}
    for view in blox_screens():
        if not issubclass(view, v.BloxListView) or getattr(view, "model", None) is None:
            continue
        model = view.model
        if model not in counted:
            counted[model] = row_count(model)
        rows = counted[model]
        if rows is None or rows < limit:
            continue
        leads = indexed_leads(model)
        missing = [n for n in sorted_or_filtered(view) if n not in leads]
        if not missing:
            continue
        issues.append(Warning(
            f"{head(view)}: {model.__name__} has {rows:,} rows, and this list sorts or "
            f"filters on {', '.join(missing)} with no index. Each is a full table scan.",
            hint="Add db_index=True to those fields (or a Meta.indexes entry), or set "
                 "sortable = [...] to the columns that are indexed.",
            id="blox.W002",
        ))
    return issues


@register()
def check_tabs(app_configs, **kwargs):
    """blox.E008: a detail tab that cannot be drawn.

    Each of these raises when the tab is opened -- a FieldError, a
    NoReverseMatch -- so the record's page 500s for whoever clicks it first.
    """
    from django.core.exceptions import FieldDoesNotExist

    from . import views as v

    issues = []
    for view in blox_screens():
        tabs = getattr(view, "tabs", None)
        if not tabs or not issubclass(view, v.BloxDetailView):
            continue
        where = head(view, "tabs")
        seen = set()
        for i, spec in enumerate(tabs):
            problem = hint = None
            screen = v.BloxTabs.tab_screen.__func__(view, spec) if isinstance(spec, dict) else None
            key = spec.get("key") if isinstance(spec, dict) else None
            if not isinstance(spec, dict) or not key or not spec.get("label"):
                problem, hint = "needs a key and a label.", 'Like {"key": "lines", "label": "Lines", ...}.'
            elif key in (v.BloxTabs.DETAILS, v.BloxTabs.HISTORY) or key in seen:
                problem, hint = f"key '{key}' is taken.", "Use a key no other tab on this screen has."
            elif not (isinstance(screen, type) and issubclass(screen, v.BloxListView)):
                problem, hint = ("screen must be a BloxListView, or the name of one in this module.",
                                 "Name the list screen of the related records.")
            elif set(getattr(screen, "create_url_kwargs", ()) or ()) - set(spec.get("path_kwargs") or {}):
                missing = set(screen.create_url_kwargs) - set(spec.get("path_kwargs") or {})
                problem = (f"{screen.__name__} is a nested list; its links need "
                           f"{', '.join(sorted(missing))} from the URL.")
                hint = (f'Add "path_kwargs": {{"{sorted(missing)[0]}": "pk"}} -- the url kwarg and '
                        f"the attribute of this record that fills it.")
            elif any(attr != "pk" and not hasattr(view.model, attr)
                     for attr in (spec.get("path_kwargs") or {}).values()):
                problem = "path_kwargs names an attribute this model does not have."
                hint = f"Use attributes of {view.model.__name__}, like \"pk\"."
            else:
                field, _ = resolve_path(screen.model, spec.get("via") or "")
                target = getattr(field, "related_model", None)
                if field is None or target is None or not issubclass(view.model, target):
                    problem = (f"via = '{spec.get('via')}' is not a link from "
                               f"{screen.model.__name__} to {view.model.__name__}.")
                    hint = (f"Name the field on {screen.model.__name__} that points at "
                            f"{view.model.__name__}.")
            seen.add(key)
            if problem:
                issues.append(Error(f"{where}: tabs[{i}] {problem}", hint=hint, id="blox.E008"))
    return issues


@register()
def check_bulk_actions(app_configs, **kwargs):
    """blox.E009: a bulk action that would fail the first time it runs.

    A field named in `set` or `when` that the model does not have raises
    when the action runs -- after the user has ticked their rows.
    """
    from django.core.exceptions import FieldDoesNotExist

    from . import views as v

    issues = []
    for view in blox_screens():
        if getattr(view, "bulk_delete", False) and issubclass(view, v.BloxListView):
            name = getattr(view, "delete_url_name", None)
            screen = v.BloxBulk.bulk_delete_screen(view) if name else None
            problem = None
            if screen is None:
                problem = (f"bulk_delete is on, but delete_url_name ('{name}') is not a routed "
                           f"BloxDeleteView. Bulk delete runs that screen for each row, so its "
                           f"rules and hooks apply.")
            else:
                try:
                    reverse(name, kwargs={"pk": 1})
                except NoReverseMatch:
                    problem = (f"bulk_delete is on, but the route '{name}' needs more than a pk, "
                               f"which bulk delete cannot supply.")
            if problem:
                issues.append(Error(f"{head(view, 'bulk_delete')}: {problem}",
                                    hint="Point delete_url_name at the list's flat delete screen, "
                                         "or turn bulk_delete off.",
                                    id="blox.E009"))
        specs = getattr(view, "bulk_actions", None)
        if not specs or not issubclass(view, v.BloxListView):
            continue
        seen = set()
        for i, spec in enumerate(specs):
            problem = None
            if isinstance(spec, str):
                screen = v.BloxBulk.bulk_detail_screen(view)
                name = getattr(view, "detail_url_name", None)
                if screen is None:
                    problem = (f"is '{spec}', a detail action, but detail_url_name ('{name}') is "
                               f"not a routed screen with object_actions.")
                elif not any(s.get("key") == spec for s in screen.object_actions):
                    problem = f"is '{spec}', which {screen.__name__}.object_actions does not have."
                else:
                    try:
                        reverse(name, kwargs={"pk": 1})
                    except NoReverseMatch:
                        problem = f"is '{spec}', but the route '{name}' needs more than a pk."
                if spec in seen and not problem:
                    problem = f"names '{spec}' twice."
                seen.add(spec)
            elif not isinstance(spec, dict) or not spec.get("key") or not spec.get("label"):
                problem = "needs a key and a label."
            elif spec["key"] == v.BloxBulk.DELETE or spec["key"] in seen:
                problem = f"key '{spec['key']}' is taken (delete is bulk_delete = True)."
            else:
                for part in ("set", "when"):
                    for name in (spec.get(part) or {}):
                        try:
                            view.model._meta.get_field(name)
                        except FieldDoesNotExist:
                            problem = f"{part} names '{name}', which {view.model.__name__} does not have."
            if isinstance(spec, dict):
                seen.add(spec.get("key"))
            if problem:
                issues.append(Error(f"{head(view, 'bulk_actions')}: bulk_actions[{i}] {problem}",
                                    hint="The same shape as object_actions: key, label, set, when, groups.",
                                    id="blox.E009"))
    return issues


@register()
def check_edit_in_place(app_configs, **kwargs):
    """blox.E010: edit_in_place with no edit screen to do the editing.

    The page would draw an Edit button that opens nothing -- the form is the
    edit screen's, so without one there is no form.
    """
    from . import views as v

    issues = []
    for view in blox_screens():
        if not (getattr(view, "edit_in_place", False) and issubclass(view, v.BloxDetailView)):
            continue
        name = getattr(view, "update_url_name", None)
        screen = v.BloxEditInPlace.edit_screen(view) if name else None
        problem = None
        if screen is None:
            problem = (f"edit_in_place is on, but update_url_name ('{name}') is not a routed "
                       f"BloxUpdateView. The form shown is that screen's own.")
        else:
            try:
                reverse(name, kwargs={"pk": 1})
            except NoReverseMatch:
                problem = f"edit_in_place is on, but the route '{name}' needs more than a pk."
        if problem:
            issues.append(Error(f"{head(view, 'edit_in_place')}: {problem}",
                                hint="Point update_url_name at the record's flat edit screen, "
                                     "or turn edit_in_place off.",
                                id="blox.E010"))
    return issues


@register()
def check_import(app_configs, **kwargs):
    """blox.E011: an importable list whose rows have no screen to go through.

    Every row is saved by the list's own create (and, with import_key, edit)
    screen, so without one the Import page has nothing to save with -- and a
    screen that needs child rows cannot take a file row at all.
    """
    from django.core.exceptions import FieldDoesNotExist

    from . import views as v

    issues = []
    for view in blox_screens():
        if not (getattr(view, "importable", False) and issubclass(view, v.BloxListView)):
            continue
        where = head(view, "importable")
        problems = []
        kinds = [("create", "create_url_name", {})]
        if view.import_key:
            kinds.append(("update", "update_url_name", {"pk": 1}))
            try:
                field = view.model._meta.get_field(view.import_key)
            except FieldDoesNotExist:
                field = None
            # With did_you_mean a row that matches two records is refused in the
            # preview, so a name that is only usually unique will do.
            create = v.BloxImport.import_screen(view, "create")
            named = bool(getattr(create, "did_you_mean", None))
            if field is None or field.is_relation or not (field.unique or named):
                problems.append(f"import_key '{view.import_key}' must be a unique field of "
                                f"{view.model.__name__} -- it decides which record a row updates, "
                                f"so it cannot match two.")
        for kind, attr, kwargs_ in kinds:
            name = getattr(view, attr, None)
            screen = v.BloxImport.import_screen(view, kind)
            if screen is None:
                problems.append(f"importable is on, but {attr} ('{name}') is not a routed "
                                f"{'BloxCreateView' if kind == 'create' else 'BloxUpdateView'}; "
                                f"every row is saved through it.")
                continue
            try:
                reverse(name, kwargs=kwargs_ or None)
            except NoReverseMatch:
                problems.append(f"the route '{name}' needs URL values an import cannot supply.")
            for inline in getattr(screen, "inlines", ()) or ():
                if getattr(inline, "min_num", 0):
                    problems.append(f"{screen.__name__} needs at least {inline.min_num} "
                                    f"{inline.get_label()} row(s), which one file row cannot carry.")
        for problem in problems:
            issues.append(Error(f"{where}: {problem}",
                                hint="Fix the screen, or turn importable off for this list.",
                                id="blox.E011"))
    return issues

"""The path at the top of a page: Customers > Acme > Orders > 1042.

A screen names the field that leads to its parent:

    class OrderDetail(BloxDetailView):
        model = Order
        crumb_parent = "customer"

Everything else is declared already. The parent's detail screen gives its link
and its own parent, the parent's tabs say which tab this record is listed in,
and the sidebar gives the first entry. Edit and delete screens follow their
model's detail screen.
"""

from django.core.exceptions import ValidationError
from django.db.models import Model
from django.urls import NoReverseMatch, reverse
from django.utils.http import urlencode

from .nav import get_nav, routes


def crumb(label, href=None):
    return {"label": str(label), "href": href}


def detail_screens(model):
    from .views import BloxDetailView

    return [s for s in routes() if issubclass(s, BloxDetailView) and s.model is model]


def detail_screen(model, request, **kwargs):
    """The detail screen of `model` that this user may open, or None.

    A model can have two, one per role, and each user gets their own.
    `kwargs` are the record's, because has_access may read them.
    """
    for screen in detail_screens(model):
        if not hasattr(screen, "has_access"):
            return screen
        view = screen()
        view.setup(request, **kwargs)
        if view.has_access(request.user):
            return screen
    return None


def record_url(screen, obj):
    for name in routes().get(screen, ()):
        try:
            return reverse(name, args=[obj.pk])
        except NoReverseMatch:
            continue
    return None


def section(request, model):
    """The sidebar entry that lists `model`, or else the one lit on this page."""
    nav = get_nav()
    items = [i for i in nav.get_items(request) if i.is_visible(request)] if nav else []
    current = getattr(request.resolver_match, "url_name", None)
    item = (next((i for i in items if getattr(i.screen, "model", None) is model), None)
            or next((i for i in items if current in i.names()), None))
    return [crumb(item.label, item.href())] if item else []


def above(request, screen, model, value, seen=()):
    """The crumbs before a `model` record: its section, or its parent's own path.

    `value` is what the foreign key holds. `seen` stops a loop, such as two
    categories that are each other's parent.
    """
    name = screen.crumb_parent
    if name and value:
        field = model._meta.get_field(name)
        parent_model = field.related_model
        parent_screen = detail_screen(parent_model, request, pk=value)
        if parent_screen:
            view = parent_screen()
            view.setup(request, pk=value)
            # Through the parent screen's own queryset, so the path never
            # names a record this user cannot open.
            try:
                parent = view.get_queryset().filter(**{field.target_field.attname: value}).first()
            except (ValueError, TypeError, ValidationError):
                parent = None
            if parent and parent not in seen:
                url = record_url(parent_screen, parent)
                out = above(request, parent_screen, parent_model,
                            parent_of(parent_screen, parent), (*seen, parent))
                out.append(crumb(parent, url))
                for tab in view.get_tab_specs() if url else ():
                    if tab["via"] == name and getattr(view.tab_screen(tab), "model", None) is model:
                        out.append(crumb(tab["label"], f"{url}?{urlencode({view.tab_param: tab['key']})}"))
                        break
                return out
    return section(request, model)


def parent_of(screen, obj):
    name = screen.crumb_parent
    return getattr(obj, obj._meta.get_field(name).attname) if name else None


def trail(view):
    """The whole path for a detail, create, edit or delete screen."""
    from .views import BloxDetailView

    request, model, obj = view.request, view.model, getattr(view, "object", None)
    if obj is None:
        # No record yet, so no access to ask about: any screen can name the parent.
        screen = view if view.crumb_parent else next((s for s in detail_screens(model) if s.crumb_parent), view)
        value = view.get_initial().get(screen.crumb_parent)
        if isinstance(value, Model):
            value = getattr(value, model._meta.get_field(screen.crumb_parent).target_field.attname)
        return above(request, screen, model, value) + [crumb(view.title or f"New {model._meta.verbose_name}")]
    detail = type(view) if isinstance(view, BloxDetailView) else detail_screen(model, request, **view.kwargs)
    screen = view if view.crumb_parent or detail is None else detail
    out = above(request, screen, model, parent_of(screen, obj), (obj,))
    if isinstance(view, BloxDetailView):
        return out + [crumb(obj)]
    return out + [crumb(obj, detail and record_url(detail, obj)),
                  crumb(getattr(view, "subtitle", None) or view.crumb_label)]

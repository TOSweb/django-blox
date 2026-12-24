"""The sidebar, declared as a class.

    class AppNav(BloxNav):
        items = [
            Item(screens.ProjectList, "Projects", icon="folder", tint=0),
        ]

An entry names the screen it opens, not a URL string. That is the whole point:
the framework can then read that screen's own access rules, so the sidebar and
the 403 come from one declaration and a link nobody may open is never drawn. A
url-name entry could only be kept in step with the screen by hand, and drifts
silently -- a renamed route leaves an empty href and the link goes nowhere.

Labels and icons stay here rather than on the view classes. They are this app's
words for its own screens, and one file is what makes the running order legible;
spread over thirteen view classes it is invisible.

Everything an entry needs is derived. Each override below exists for a case the
derivation cannot reach, and is per entry:

    url_name=   the screen is routed more than once and only it can say which
    owns=       URLs that belong to this entry but hang off another screen
    groups=     narrow who sees the entry, beyond what the screen enforces
    visible=    callable(request) for anything the other three cannot express
    url=        a literal href, for an entry with no screen behind it at all
    group=      heading this entry sits under; entries sharing one are drawn
                together under it, in the order the first of them appears
"""

from django.conf import settings
from django.urls import NoReverseMatch, get_resolver, reverse
from django.utils.module_loading import import_string

#: Attributes a screen already uses to name its own sibling routes. Read here
#: so opening a record keeps its section lit without anyone restating the
#: relationship the screen has declared already.
SIBLING_ATTRS = (
    "create_url_name",
    "detail_url_name",
    "update_url_name",
    "delete_url_name",
)

_ROUTE_CACHE = {}


def routes():
    """{view class: [url name, ...]} for every routed screen, in URLconf order.

    Walked once per URLconf and cached. The sidebar asks on every request, and
    re-walking every pattern each time is exactly the per-page cost this design
    is meant not to have.

    Walking the URLs rather than __subclasses__ because a screen module that is
    never routed is not shipping to anyone, and importing the URLconf is what
    makes the classes exist in the first place.
    """
    resolver = get_resolver()
    found = _ROUTE_CACHE.get(resolver)
    if found is not None:
        return found

    found = {}

    def walk(patterns):
        for entry in patterns:
            sub = getattr(entry, "url_patterns", None)
            if sub is not None:
                walk(sub)
                continue
            view = getattr(getattr(entry, "callback", None), "view_class", None)
            if view is None:
                continue
            names = found.setdefault(view, [])
            if entry.name and entry.name not in names:
                names.append(entry.name)

    try:
        walk(resolver.url_patterns)
    except Exception:
        # A broken URLconf is its own error elsewhere; the sidebar should not
        # be the thing that reports it, and caching the empty result would
        # keep the nav dead for the rest of the process.
        return {}

    _ROUTE_CACHE[resolver] = found
    return found


def screen_names(screen):
    """Every url name that belongs to `screen` -- its routes and its siblings.

    A list screen names its own detail/edit/delete/create routes to draw the
    row buttons, so the section a record belongs to is already written down.
    """
    names = set(routes().get(screen, ()))
    for attr in SIBLING_ATTRS:
        name = getattr(screen, attr, None)
        if name:
            names.add(name)
    return names


class Item:
    """One sidebar entry.

    `screen` is a view class, or None for a plain link (pass `url`).
    """

    def __init__(
        self,
        screen,
        label,
        *,
        icon="dot",
        tint=None,
        url_name=None,
        url=None,
        owns=(),
        groups=None,
        visible=None,
        group=None,
    ):
        self.screen = screen
        self.label = label
        self.icon = icon
        self.tint = tint
        self.url_name = url_name
        self.url = url
        self.owns = tuple(owns)
        self.groups = groups
        self.visible = visible
        # Named `group` against `groups` above, which is the opposite thing --
        # who may see the entry. Kept because both read right at the call site
        # (group="Money", groups=["finance"]) and renaming either would break
        # every nav already written.
        self.group = group

    # -- where it points ---------------------------------------------------

    def route_candidates(self):
        """Url names this entry's screen is routed under, in URLconf order."""
        if self.screen is None:
            return []
        return list(routes().get(self.screen, ()))

    def resolved_url_name(self):
        """The url name to link, or None if there is nothing to link.

        A screen routed twice takes the first route rather than raising --
        blox.E001 names it at startup, which is a better place to hear about
        it than a 500 on every page.
        """
        if self.url_name:
            return self.url_name
        candidates = self.route_candidates()
        return candidates[0] if candidates else None

    def href(self):
        if self.url:
            return self.url
        name = self.resolved_url_name()
        if not name:
            return None
        try:
            return reverse(name)
        except NoReverseMatch:
            return None

    # -- what lights it ----------------------------------------------------

    def names(self):
        """Url names that mark this entry as the current section.

        `owns` takes view classes as well as strings: a section whose records
        live on a different screen names that screen once and picks up its
        routes and its siblings together, instead of listing five url names
        that have to be revisited every time one is added.
        """
        names = set()
        if self.screen is not None:
            names |= screen_names(self.screen)
        if self.url_name:
            names.add(self.url_name)
        for owned in self.owns:
            if isinstance(owned, str):
                names.add(owned)
            else:
                names |= screen_names(owned)
        return names

    # -- who sees it -------------------------------------------------------

    def is_visible(self, request):
        """Whether to draw this entry for this request.

        Falls through to the screen's own `has_access`, so the sidebar cannot
        disagree with what `dispatch` will do. Re-implementing the rule here
        would be a second copy that drifts from the one actually enforced,
        and the drift shows up as a link that 403s.
        """
        if self.visible is not None:
            return bool(self.visible(request))

        if self.groups is not None:
            # Imported here, not at module scope: checks.py pulls this module
            # in from AppConfig.ready, and views.py is the heavier import.
            from .views import user_group_names

            user = request.user
            if user.is_superuser:
                return True
            return bool(set(self.groups) & user_group_names(user))

        screen = self.screen
        if screen is None or not hasattr(screen, "has_access"):
            # Nothing declared, nothing to hide by. A screen with its own
            # hand-rolled check gets a `groups=` on its entry instead.
            return True

        # Instantiated with the request attached so a screen that overrides
        # has_access and reads self.request works here too, rather than
        # raising AttributeError on every page that draws the sidebar.
        view = screen()
        view.request = request
        view.args = ()
        view.kwargs = {}
        return view.has_access(request.user)


class BloxNav:
    """The sidebar for one application. Subclass it and fill in `items`."""

    #: Heading over the entries. None draws no heading.
    heading = "Screens"

    items = ()

    def get_items(self, request):
        """Candidate entries, before visibility is applied.

        Override to build the list per request -- entries that depend on the
        tenant, a feature flag, anything the class body cannot know.
        """
        return self.items

    def build(self, request):
        """What the template draws: label, href, icon, tint, active."""
        current = getattr(request.resolver_match, "url_name", None)
        out = []
        active_taken = False
        for item in self.get_items(request):
            if not item.is_visible(request):
                continue
            href = item.href()
            if href is None:
                # Nothing to point at. blox.E001 names it at startup; drawing
                # a dead link would be the quieter failure of the two.
                continue
            # First match wins, so overlapping entries cannot both light up
            # and leave two sections looking current.
            active = not active_taken and current is not None and current in item.names()
            active_taken = active_taken or active
            out.append(
                {
                    "label": item.label,
                    "href": href,
                    "icon": item.icon,
                    "tint": item.tint,
                    "active": active,
                    "group": item.group,
                }
            )
        return out


    def grouped(self, links):
        """`build()`'s output as [{"name": ..., "items": [...]}, ...].

        A view over the same list rather than a second build, so the two
        cannot disagree about what is visible. Order is first appearance of
        each name, so the sidebar reads in `items` order and an entry moved
        between groups moves on screen without anything else being restated.

        Entries with no `group` collect under name None, which draws no
        heading -- a nav that sets none renders exactly as it did before.
        """
        out = []
        index = {}
        for link in links:
            name = link.get("group")
            group = index.get(name)
            if group is None:
                group = index[name] = {"name": name, "items": []}
                out.append(group)
            group["items"].append(link)
        return out


_NAV_CACHE = {}


def get_nav():
    """The project's BloxNav instance, or None if it names none.

    Cached on the dotted path: the class is stateless per request, and
    importing it on every page load would be the cost this design avoids.
    """
    path = getattr(settings, "BLOX_NAV_CLASS", None)
    if not path:
        return None
    nav = _NAV_CACHE.get(path)
    if nav is None:
        nav = _NAV_CACHE[path] = import_string(path)()
    return nav

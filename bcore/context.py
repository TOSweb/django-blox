"""Context available to every Blox template."""

from django.conf import settings
from django.urls import NoReverseMatch, reverse

from .models import Theme
from .nav import get_nav

#: Where the collapsed/expanded sidebar is remembered. A cookie rather than
#: localStorage because the server has to know before it renders: the state
#: goes into the checkbox's `checked` attribute, so the first paint is already
#: right. Read from localStorage by JS, every navigation -- and every redirect
#: after a form save -- would paint an open sidebar and then snap it shut.
SIDEBAR_COOKIE = "blox_sidebar"

#: Light or dark, chosen in the top bar. A cookie rather than localStorage or
#: a user row for the same reason as the sidebar's: the server renders it into
#: <html data-theme=...> so the first paint is already right. Read by JS after
#: load, every navigation would paint the system's theme and then flip.
#:
#: Absent means "follow the operating system", which is what an untouched
#: install does -- storing a default would freeze whichever theme the first
#: visitor happened to be in.
THEME_COOKIE = "blox_theme"


def logout_url():
    """Where the sign-out button posts, or None if the project has no route.

    Resolved here rather than reversed in the template so a project without
    the route simply gets no button; a template-side {% url %} would raise on
    every page instead, which is a strange way for a missing logout to
    announce itself.
    """
    name = getattr(settings, "BLOX_LOGOUT_URL_NAME", "logout")
    if not name:
        return None
    try:
        return reverse(name)
    except NoReverseMatch:
        return None


def app_name():
    """What the top bar shows when no logo is uploaded.

    A setting rather than a hardcoded "Blox": the framework's name in a
    customer's top bar is the one piece of branding nobody notices is wrong
    until the customer does.
    """
    return getattr(settings, "BLOX_APP_NAME", "Blox")


def nav(request):
    """Sidebar entries, the app's name, and whether the sidebar is collapsed.

    The entries come from the project's BloxNav subclass, not from bcore,
    because the nav is a list of this project's screens -- naming them in the
    framework would tie it to one app.
    """
    sidebar = get_nav()
    links = sidebar.build(request) if sidebar else []
    return {
        "blox_nav": links,
        # Grouped view of the same list, not a second build -- base.html draws
        # this one. A nav where no Item sets `group` yields a single unnamed
        # group, so it renders exactly as the flat list did.
        "blox_nav_groups": sidebar.grouped(links) if sidebar else [],
        "blox_nav_heading": sidebar.heading if sidebar else None,
        "blox_logout_url": logout_url(),
        "blox_app_name": app_name(),
        "blox_sidebar_closed": request.COOKIES.get(SIDEBAR_COOKIE) == "closed",
        # Handed to the template so the name lives in one place; the script
        # that writes the cookie is in base.html and would otherwise repeat it.
        "blox_sidebar_cookie": SIDEBAR_COOKIE,
        # Only the two values are passed through. Anything else in the cookie
        # would land in an HTML attribute, and a cookie is user-supplied.
        "blox_theme_choice": theme_choice(request),
        "blox_theme_cookie": THEME_COOKIE,
    }


def theme_choice(request):
    """'light', 'dark', or None for whatever the operating system says."""
    value = request.COOKIES.get(THEME_COOKIE)
    return value if value in ("light", "dark") else None


def includes(request):
    """Templates other apps inject into every page's head, top bar and body.

    A named seam rather than each app editing base.html. Which templates go
    in the lists is the installing project's business, never bcore's: naming
    one here is how a framework starts carrying a list of its own dependants,
    and a project that installs none gets empty loops.

    Head templates render last inside <head>, after the stylesheet, so an
    include can override a token. Top bar templates render beside the light
    and dark button. Body templates render last before </body>,
    after {% block scripts %}, so an include can see elements the page added.
    """
    return {
        "blox_head_includes": list(getattr(settings, "BLOX_HEAD_INCLUDES", [])),
        "blox_topbar_includes": list(getattr(settings, "BLOX_TOPBAR_INCLUDES", [])),
        "blox_body_includes": list(getattr(settings, "BLOX_BODY_INCLUDES", [])),
    }


def theme(request):
    """Colours for the page.

    One query per request. If that ever shows up, cache it -- a theme changes
    when someone edits it in admin, which is close to never.
    """
    return {"blox_theme": Theme.current()}

"""Context the head and install-prompt includes read.

A context processor rather than an inclusion tag because the includes are
named in BLOX_HEAD_INCLUDES / BLOX_BODY_INCLUDES as bare template paths --
they render in the page's own context and can carry nothing of their own.

One Theme query per request when the colours are left to bcore, the same one
bcore.context.theme already makes. Set BPWA_THEME_COLOR to skip it, at the
cost of the address bar no longer following the theme edited in admin.
"""

from django.urls import NoReverseMatch, reverse

from . import capabilities, conf
from .models import Notification


def unread(user):
    """How many notifications this user has not seen yet."""
    if not user.is_authenticated:
        return 0
    return Notification.for_user(user).filter(read=False).count()


def pwa(request):
    # Fetched once and handed to everything that needs it. theme_color and the
    # icons both read the active Theme, and asking twice is a second query on
    # every page render for a row that cannot change between the two calls.
    theme = conf.blox_theme()

    icon = conf.largest_icon(theme)
    icon_url = conf.resolve_icon(icon)[0] if icon else None

    try:
        manifest_url = reverse("bpwa_manifest")
        sw_url = reverse("bpwa_sw")
        subscribe_url = reverse("bpwa_subscribe")
        unsubscribe_url = reverse("bpwa_unsubscribe")
        notifications_url = reverse("bpwa_notifications")
    except NoReverseMatch:
        # bpwa.urls is not mounted. Rendering nothing is the right failure:
        # a <link rel="manifest"> pointing at a 404 makes the browser log a
        # manifest error on every page. The check reports it as bpwa.E001.
        manifest_url = sw_url = subscribe_url = unsubscribe_url = None
        notifications_url = None

    return {
        "bpwa_name": conf.name(),
        "bpwa_short_name": conf.short_name(),
        "bpwa_manifest_url": manifest_url,
        "bpwa_sw_url": sw_url,
        "bpwa_scope": conf.scope(),
        "bpwa_theme_color": conf.theme_color(theme),
        "bpwa_theme_color_dark": conf.theme_color_dark(theme),
        "bpwa_icon_url": icon_url,
        "bpwa_install_prompt": conf.install_prompt(),
        "bpwa_subscribe_url": subscribe_url,
        "bpwa_unsubscribe_url": unsubscribe_url,
        # Absent when no VAPID key is configured. The subscribe card checks
        # it: Chrome refuses pushManager.subscribe() without one, so offering
        # the button would be offering a failure.
        "bpwa_vapid_key": conf.vapid_public_key(),
        "bpwa_push_prompt": conf.push_prompt(),
        "bpwa_notifications_url": notifications_url,
        # A callable, which a template calls when it reads it: only a page
        # that draws bpwa/bell.html pays for the count.
        "bpwa_unread": lambda: unread(request.user),
        # Read by bpwa/device.html on every page, so a caller that forgets to
        # check a switch still cannot reach the capability. Cached on the user
        # object, so this is one query per session rather than per page, and
        # none at all for anonymous.
        #
        # A plain list, rendered through `json_script`. Handing over a JSON
        # string instead puts it through autoescaping, and `&quot;` inside a
        # <script> is a syntax error that takes the whole file down -- on the
        # one page where a user has actually switched something off.
        "device_disabled": sorted(capabilities.disabled_keys(request.user)),
    }

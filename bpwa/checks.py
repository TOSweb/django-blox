"""Startup warnings for a PWA that will not install.

Every way this app can be half-wired is silent. An unmounted urls.py, a
missing icon, an include nobody added -- in each case every page still renders
correctly and the only symptom is that the browser never offers to install and
never registers a worker. There is no traceback and no console error to search
for, so the wiring is checked here instead.

Silence one with SILENCED_SYSTEM_CHECKS = ["bpwa.W001"].
"""

from pathlib import Path

from django.conf import settings
from django.core.checks import Error, Warning, register
from django.urls import NoReverseMatch, reverse

from . import conf

#: Values the manifest spec allows. A typo here is not rejected loudly -- the
#: browser falls back to "browser", so the app installs and then opens in a
#: tab with an address bar, looking like the install did nothing.
DISPLAY_MODES = {"fullscreen", "standalone", "minimal-ui", "browser"}

HEAD_INCLUDE = "bpwa/head.html"
BODY_INCLUDE = "bpwa/install.html"
DEVICE_INCLUDE = "bpwa/device.html"
CONTEXT_PROCESSOR = "bpwa.context.pwa"


def routes_mounted():
    try:
        reverse("bpwa_manifest")
        reverse("bpwa_sw")
        reverse("bpwa_offline")
    except NoReverseMatch:
        return False
    return True


def context_processors():
    found = []
    for engine in getattr(settings, "TEMPLATES", []):
        found += list(engine.get("OPTIONS", {}).get("context_processors", []))
    return found


@register()
def check_routes(app_configs, **kwargs):
    """bpwa.urls is mounted. bpwa.E001."""
    if routes_mounted():
        return []
    return [
        Error(
            "bpwa's routes are not mounted, so there is no manifest and no "
            "service worker to register. Add "
            "path('', include('bpwa.urls')) to the root URLconf.",
            id="bpwa.E001",
        )
    ]


@register()
def check_manifest(app_configs, **kwargs):
    """start_url sits inside scope and display is a real mode. bpwa.E002."""
    issues = []

    start, scope = conf.start_url(), conf.scope()
    if not start.startswith(scope):
        issues.append(
            Error(
                f"BPWA_START_URL {start!r} is outside BPWA_SCOPE {scope!r}. "
                "The browser rejects the whole manifest for this, so nothing "
                "installs and no other setting here takes effect.",
                id="bpwa.E002",
            )
        )

    display = conf.display()
    if display not in DISPLAY_MODES:
        issues.append(
            Error(
                f"BPWA_DISPLAY {display!r} is not a display mode. The browser "
                "falls back to 'browser', so the installed app opens in a tab "
                "with an address bar and the install looks like it did "
                f"nothing. One of: {', '.join(sorted(DISPLAY_MODES))}.",
                id="bpwa.E002",
            )
        )

    return issues


@register()
def check_icons(app_configs, **kwargs):
    """An icon big enough to install with, and every icon on disk. bpwa.W001/W002."""
    issues = []
    biggest = -1

    for icon in conf.icons():
        px = conf.icon_px(icon)
        biggest = max(biggest, px)
        if px < 0:
            issues.append(
                Warning(
                    f"BPWA_ICONS entry {icon.get('src')!r} has sizes="
                    f"{icon.get('sizes')!r}, which is not WxH. The browser "
                    "skips an icon it cannot size.",
                    id="bpwa.W002",
                )
            )
        url, disk = conf.resolve_icon(icon)
        if disk:
            continue
        if icon.get("src"):
            issues.append(
                Warning(
                    f"BPWA_ICONS names {icon['src']!r}, which no static files "
                    "finder can locate. The manifest will point at a 404. "
                    "Run 'manage.py bpwa_icons' to generate a set.",
                    id="bpwa.W002",
                )
            )
        elif not url:
            # An admin-uploaded icon whose file has gone: the row still names
            # it, so the manifest would list a URL with nothing behind it.
            # Says where to fix it, since this one is not in settings at all.
            issues.append(
                Warning(
                    "The app icon on the active Theme has no file behind it. "
                    "The manifest will point at a 404. Re-upload it in the "
                    "admin, under Theme > Branding, or clear it to fall back "
                    "to BPWA_ICONS.",
                    id="bpwa.W002",
                )
            )

    if biggest < conf.INSTALLABLE_AT:
        issues.append(
            Warning(
                f"No icon is at least {conf.INSTALLABLE_AT}x{conf.INSTALLABLE_AT}. "
                "Chrome will not offer installation without one, and it "
                "reports nothing when it declines -- the install prompt "
                "simply never fires. Run 'manage.py bpwa_icons'.",
                id="bpwa.W001",
            )
        )

    return issues


@register()
def check_served(app_configs, **kwargs):
    """The icons are reachable over HTTP once DEBUG is off. bpwa.W007.

    check_icons asks `finders.find()`, which answers from STATICFILES_DIRS and
    is true whether or not anything serves the file. With DEBUG=False Django
    serves no static files at all, so a deployment that never ran
    collectstatic -- or cannot, because STATIC_ROOT is unset -- has every icon
    404 while the checks pass. The browser then offers "Install page as an
    app", its shortcut fallback, and says nothing about why.
    """
    if settings.DEBUG:
        return []

    static_root = getattr(settings, "STATIC_ROOT", None)
    if not static_root:
        return [
            Warning(
                "DEBUG is False and STATIC_ROOT is unset, so collectstatic "
                "cannot run and Django serves no static files. Every icon in "
                "the manifest will 404 and no browser will offer to install "
                "the app. Set STATIC_ROOT, run 'manage.py bpwa_icons' then "
                "'manage.py collectstatic', and serve it from the web server.",
                id="bpwa.W007",
            )
        ]

    issues = []
    root = Path(static_root)
    for icon in conf.icons():
        src = icon.get("src")
        # An admin-uploaded icon is media, not static: it is served from
        # MEDIA_ROOT and collectstatic never touches it.
        if not src:
            continue
        if not (root / src).exists():
            issues.append(
                Warning(
                    f"{src!r} is not in STATIC_ROOT ({static_root}), so it "
                    "will 404 in production and the app will not install. "
                    "Run 'manage.py bpwa_icons' before 'manage.py "
                    "collectstatic' -- collectstatic copies what exists at "
                    "the time it runs.",
                    id="bpwa.W007",
                )
            )
    return issues


@register()
def check_precache(app_configs, **kwargs):
    """Every precached path resolves to a file. bpwa.W002."""
    issues = []
    for path in conf.extra_precache():
        _, disk = conf.resolve(path)
        if not disk:
            issues.append(
                Warning(
                    f"BPWA_PRECACHE names {path!r}, which no static files "
                    "finder can locate. It is dropped from the worker rather "
                    "than listed -- one 404 in cache.addAll rejects the whole "
                    "install and the site ends up with no worker at all.",
                    id="bpwa.W002",
                )
            )
    return issues


@register()
def check_wiring(app_configs, **kwargs):
    """The head, body and context hooks are connected. bpwa.W003/W004."""
    issues = []

    if CONTEXT_PROCESSOR not in context_processors():
        issues.append(
            Warning(
                f"{CONTEXT_PROCESSOR!r} is not in TEMPLATES OPTIONS "
                "context_processors. Without it bpwa/head.html renders with "
                "every variable empty: no manifest link, no theme colour and "
                "no worker registration, on a page that otherwise looks fine.",
                id="bpwa.W003",
            )
        )

    # The include settings are bcore's. A project using bpwa without bcore
    # pastes the includes into its own base.html, and warning about a setting
    # it has never heard of would be noise.
    if "bcore" in settings.INSTALLED_APPS:
        head = list(getattr(settings, "BLOX_HEAD_INCLUDES", []))
        if HEAD_INCLUDE not in head:
            issues.append(
                Warning(
                    f"{HEAD_INCLUDE!r} is not in BLOX_HEAD_INCLUDES, so no "
                    "page carries the manifest link or registers the worker. "
                    "The app is installed and inert.",
                    id="bpwa.W004",
                )
            )

        body = list(getattr(settings, "BLOX_BODY_INCLUDES", []))
        if conf.install_prompt() and BODY_INCLUDE not in body:
            issues.append(
                Warning(
                    f"BPWA_INSTALL_PROMPT is on but {BODY_INCLUDE!r} is not in "
                    "BLOX_BODY_INCLUDES, so nothing invites the user to "
                    "install. On iOS that is the only route there is: Safari "
                    "fires no install event, so without this card web push "
                    "can never be enabled.",
                    id="bpwa.W004",
                )
            )

        if DEVICE_INCLUDE not in body:
            issues.append(
                Warning(
                    f"{DEVICE_INCLUDE!r} is not in BLOX_BODY_INCLUDES, so "
                    "window.blox.device is never defined. The settings "
                    "screen's capability rows then have nothing to ask and "
                    "report that they could not load, and any code calling "
                    "blox.device throws.",
                    id="bpwa.W004",
                )
            )

    return issues


@register()
def check_capabilities(app_configs, **kwargs):
    """Every key in BPWA_CAPABILITIES is one bpwa knows. bpwa.W006.

    An unknown key is dropped from the list rather than raising, so without
    this the screen simply does not show a capability the project asked for
    and nothing says why.
    """
    from .capabilities import KEYS

    wanted = conf.capabilities()
    if wanted is None:
        return []
    if not isinstance(wanted, (list, tuple)):
        return [
            Warning(
                f"BPWA_CAPABILITIES is {type(wanted).__name__}, not a list of "
                "keys. Every capability is listed and the setting is ignored.",
                id="bpwa.W006",
            )
        ]
    unknown = [key for key in wanted if key not in KEYS]
    if not unknown:
        return []
    return [
        Warning(
            f"BPWA_CAPABILITIES names {', '.join(map(repr, unknown))}, which "
            f"bpwa does not know, so they are dropped from the settings "
            f"screen. Known keys: {', '.join(KEYS)}.",
            id="bpwa.W006",
        )
    ]


def screen_classes():
    """Every routed view class, or () where bcore is not installed.

    Reuses bcore's own URLconf walk rather than repeating it, so the checks
    here agree with blox.W001 about what counts as a screen.
    """
    try:
        from bcore.nav import routes
    except Exception:
        return ()
    try:
        return list(routes())
    except Exception:
        return ()


def link_resolves(link):
    """Whether a notification's link can be reversed.

    Tried with one argument and with none, because a detail route takes a pk
    and a list route does not, and the check has no object to ask.
    """
    if not link or link.startswith("/"):
        return True
    for args in ([1], []):
        try:
            reverse(link, args=args)
            return True
        except NoReverseMatch:
            continue
    return False


@register()
def check_push_backend(app_configs, **kwargs):
    """The configured backend can actually send. bpwa.E003."""
    from django.core.exceptions import ImproperlyConfigured

    from . import push

    alias = conf.push_alias()
    try:
        config = push.config_for(alias)
        backend = push.get_backend(alias)
    except ImproperlyConfigured as err:
        return [Error(str(err), id="bpwa.E003")]

    if not isinstance(backend, push.WebPushBackend):
        # The console backend needs no keys. It still reads the public one if
        # it is there, so the permission flow can be exercised locally.
        return []

    issues = []

    if not config.get("VAPID_PRIVATE_KEY"):
        issues.append(
            Error(
                f"BPWA_PUSH[{alias!r}] uses WebPushBackend with no "
                "VAPID_PRIVATE_KEY. Every send will fail. Generate a pair "
                "with 'manage.py bpwa_vapid'.",
                id="bpwa.E003",
            )
        )

    public = config.get("VAPID_PUBLIC_KEY")
    if not public:
        issues.append(
            Error(
                f"BPWA_PUSH[{alias!r}] has no VAPID_PUBLIC_KEY, so the browser "
                "cannot subscribe: Chrome refuses pushManager.subscribe() "
                "without an applicationServerKey. Nothing would ever be "
                "subscribed to send to.",
                id="bpwa.E003",
            )
        )
    elif not valid_public_key(public):
        issues.append(
            Error(
                f"BPWA_PUSH[{alias!r}]['VAPID_PUBLIC_KEY'] is not a 65-byte "
                "uncompressed P-256 point. subscribe() throws "
                "InvalidCharacterError in the browser, from inside the call, "
                "naming nothing. Regenerate with 'manage.py bpwa_vapid'.",
                id="bpwa.E003",
            )
        )

    sub = (config.get("VAPID_CLAIMS") or {}).get("sub", "")
    if not sub.startswith(("mailto:", "https://")):
        issues.append(
            Error(
                f"BPWA_PUSH[{alias!r}]['VAPID_CLAIMS']['sub'] is {sub!r}. Push "
                "services require a mailto: or https: URL and answer 401 "
                "otherwise -- with the reason only in the response body.",
                id="bpwa.E003",
            )
        )

    return issues


def valid_public_key(value):
    import base64

    try:
        padded = value + "=" * (-len(value) % 4)
        raw = base64.urlsafe_b64decode(padded)
    except Exception:
        return False
    return len(raw) == 65 and raw[0] == 0x04


@register()
def check_notifications(app_configs, **kwargs):
    """Every notify_* attribute will actually fire. bpwa.W005.

    All three failures here are silent. An unknown attribute on a Django CBV
    is just an unused attribute; a mixin in the wrong MRO position is never
    called; and a link that does not reverse only raises at send time, inside
    a view that has already saved.
    """
    from .notify import BloxNotification, BloxNotify

    issues = []
    attributes = ["notify_on_save", "notify_on_create", "notify_on_update"]

    for view in screen_classes():
        declared = [a for a in attributes if getattr(view, a, None) is not None]
        if not declared:
            continue

        name = f"{view.__module__}.{view.__name__}"
        mro = view.__mro__

        if BloxNotify not in mro:
            issues.append(
                Warning(
                    f"{name} sets {', '.join(declared)} but does not mix in "
                    "BloxNotify, so nothing reads it. An unknown class "
                    "attribute on a Django view is simply unused -- the "
                    "screen saves correctly and never notifies.",
                    id="bpwa.W005",
                )
            )
        else:
            # The ordering bug: `class X(BloxUpdateView, BloxNotify)`. The
            # view's own after_save wins the MRO and this mixin's is never
            # reached, on a screen that works perfectly otherwise.
            position = mro.index(BloxNotify)
            for earlier in mro[:position]:
                if earlier.__module__.startswith("bcore") and (
                    "after_save" in earlier.__dict__
                ):
                    issues.append(
                        Warning(
                            f"{name} lists BloxNotify after "
                            f"{earlier.__name__}, whose after_save wins the "
                            "MRO, so the notification never fires. Put "
                            "BloxNotify first in the bases.",
                            id="bpwa.W005",
                        )
                    )
                    break

        for attribute in declared:
            issues += notification_issues(
                getattr(view, attribute), f"{name}.{attribute}"
            )

    issues += action_notification_issues()
    return issues


def notification_issues(spec, where):
    """One notification declaration, wherever it was named. bpwa.W005."""
    from .notify import BloxNotification

    if not (isinstance(spec, type) and issubclass(spec, BloxNotification)):
        return [
            Warning(
                f"{where} is {spec!r}, not a BloxNotification subclass.",
                id="bpwa.W005",
            )
        ]

    issues = []
    if not link_resolves(spec.link):
        issues.append(
            Warning(
                f"{where} is {spec.__name__}, whose link {spec.link!r} does "
                "not reverse. Tapping the notification would raise "
                "NoReverseMatch inside the view that just saved.",
                id="bpwa.W005",
            )
        )
    if not spec.title:
        issues.append(
            Warning(
                f"{spec.__module__}.{spec.__name__} has no title, so the "
                "notification shows only the app name.",
                id="bpwa.W005",
            )
        )
    return issues


def action_notification_issues():
    """A `notify` on a bcore object_action. bpwa.W005.

    bcore takes that key duck-typed -- it does not import bpwa and cannot
    check it -- so a typo there is a button that works and never notifies,
    or one that raises inside a POST that already saved. Reaching the other
    way is allowed, and guarded, because bpwa is expected to run in projects
    that have never heard of Blox.
    """
    issues = []
    for view in screen_classes():
        for spec in getattr(view, "object_actions", ()) or ():
            notification = (spec or {}).get("notify")
            if notification is None:
                continue
            where = (
                f"{view.__module__}.{view.__name__}.object_actions"
                f"[{spec.get('key')!r}]['notify']"
            )
            issues += notification_issues(notification, where)
    return issues

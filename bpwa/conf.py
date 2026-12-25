"""Every BPWA_* setting, read in one place.

Read through here rather than with `getattr(settings, ...)` at each use. A
default that disagrees between two modules shows up as a manifest naming one
theme colour and a `<meta name="theme-color">` naming another -- the address
bar and the splash screen then differ, which reads as a browser bug rather
than as a typo.

Nothing here imports a domain app, and the one bcore import is optional: bpwa
is meant to drop into a project that has never heard of Blox.
"""

import hashlib

from django.conf import settings
from django.contrib.staticfiles import finders
from django.templatetags.static import static

#: Fallbacks used when no theme is reachable. Zinc, matching bcore's own
#: ColorField defaults so a Blox project looks the same before anyone has
#: saved a Theme row.
DEFAULT_THEME_COLOR = "#ffffff"
DEFAULT_THEME_COLOR_DARK = "#18181b"
DEFAULT_BACKGROUND_COLOR = "#fafafa"

#: Icons a project gets if it declares none. Written by `manage.py bpwa_icons`.
DEFAULT_ICONS = [
    {"src": "icons/icon-192.png", "sizes": "192x192", "purpose": "any"},
    {"src": "icons/icon-512.png", "sizes": "512x512", "purpose": "any"},
    {"src": "icons/icon-maskable-512.png", "sizes": "512x512", "purpose": "maskable"},
]

#: Smallest icon Chrome will accept before it offers installation. Below this
#: the install prompt simply never fires, with nothing logged.
INSTALLABLE_AT = 192


def _get(name, default):
    return getattr(settings, f"BPWA_{name}", default)


def blox_theme():
    """bcore's active Theme, or None.

    Optional on purpose. The import failing is a normal outcome in a project
    that installed bpwa without bcore, not an error; and `check` runs before
    `migrate`, so a missing table has to be survivable too.
    """
    try:
        from bcore.models import Theme
    except Exception:
        return None
    try:
        return Theme.current()
    except Exception:
        return None


def name():
    return _get("NAME", "Blox")


def short_name():
    # Home screens truncate past roughly 12 characters, so this is separate
    # from `name` rather than derived from it.
    return _get("SHORT_NAME", name()[:12])


def description():
    return _get("DESCRIPTION", "")


def start_url():
    return _get("START_URL", "/")


def scope():
    return _get("SCOPE", "/")


def display():
    return _get("DISPLAY", "standalone")


def orientation():
    return _get("ORIENTATION", None)


def categories():
    return list(_get("CATEGORIES", []))


def shortcuts():
    """Long-press menu entries: [{'name', 'url', 'icon'}].

    `url` is a path, not a route name -- a manifest is fetched by the browser
    with no Django in the loop, so there is nothing to reverse against.
    """
    return list(_get("SHORTCUTS", []))


def theme_color(theme=None):
    """The address bar colour. Matches base.html's top bar, `--surface`.

    `theme` is passed in by callers that have already fetched the row, so one
    page render costs one query rather than one per thing that reads it.
    """
    explicit = _get("THEME_COLOR", None)
    if explicit:
        return explicit
    theme = theme if theme is not None else blox_theme()
    return theme.light_surface if theme else DEFAULT_THEME_COLOR


def theme_color_dark(theme=None):
    """The address bar colour under a dark system theme.

    A separate tag rather than one colour for both: base.html swaps its whole
    palette at prefers-color-scheme, and a white address bar above a near
    black page is the one seam that gives away that this is a web page.
    """
    explicit = _get("THEME_COLOR_DARK", None)
    if explicit:
        return explicit
    theme = theme if theme is not None else blox_theme()
    return theme.dark_surface if theme else DEFAULT_THEME_COLOR_DARK


def background_color():
    """The splash screen, painted before the first byte of CSS arrives.

    The page background rather than the surface: this is what the user stares
    at during a cold start, and a white flash before a grey page is worse than
    no splash at all.
    """
    explicit = _get("BACKGROUND_COLOR", None)
    if explicit:
        return explicit
    theme = blox_theme()
    return theme.light_bg if theme else DEFAULT_BACKGROUND_COLOR


#: The generated fields on bcore's Theme, and what each one is for.
THEME_ICONS = (
    ("icon_192", "192x192", "any"),
    ("icon_512", "512x512", "any"),
    ("icon_maskable", "512x512", "maskable"),
)


def theme_icons(theme=None):
    """Icons uploaded in the admin, or [] if there are none.

    Entries carry `url` and `path` instead of a `src`, because these are media
    files: `{% static %}` would point at a path no finder has ever heard of,
    and the manifest would list three 404s.

    Optional in the same way the rest of the bcore bridge is -- a project that
    installed bpwa without bcore, or has not migrated yet, simply gets [].
    """
    theme = theme if theme is not None else blox_theme()
    if theme is None:
        return []

    found = []
    for field, sizes, purpose in THEME_ICONS:
        image = getattr(theme, field, None)
        if not image:
            continue
        try:
            disk = image.path
        except (NotImplementedError, ValueError):
            # A remote storage has no local path. The URL still works; only
            # the cache-version hash below loses its mtime, and it falls back
            # to the filename, which changes on every upload anyway.
            disk = None
        found.append({
            "src": None, "url": image.url, "path": disk,
            "sizes": sizes, "purpose": purpose,
        })
    return found


def icons(theme=None):
    """The app's icons, each {'src'|'url', 'sizes', 'purpose'}.

    An admin-uploaded set wins whole rather than per size: mixing an uploaded
    192 with a static 512 would put two different logos on one home screen,
    depending on which size a launcher asked for.

    For a static entry, `src` is a path relative to STATIC_URL, resolved with
    {% static %} rather than pasted, so a hashed staticfiles storage still
    points at a real file.
    """
    return theme_icons(theme) or list(_get("ICONS", DEFAULT_ICONS))


def resolve_icon(icon):
    """(url, disk path) for one icon entry, from either source."""
    if icon.get("src"):
        return resolve(icon["src"])
    return icon.get("url"), icon.get("path")


def largest_icon(theme=None):
    """The biggest declared icon, for `apple-touch-icon`.

    iOS ignores the manifest's icon list entirely, so without this tag it
    screenshots the page and uses that -- a blurry thumbnail where the app
    icon should be.
    """
    best, best_px = None, -1
    for icon in icons(theme):
        if icon.get("purpose") == "maskable":
            # Padded for Android's mask. On iOS, which does not crop, it reads
            # as a small logo adrift in a large square.
            continue
        px = icon_px(icon)
        if px > best_px:
            best, best_px = icon, px
    return best


def icon_px(icon):
    """The width in `sizes`, or -1 if it is unparseable.

    Only the first entry of a space-separated list is read; nothing in this
    app declares two sizes for one file.
    """
    try:
        return int(str(icon.get("sizes", "")).split()[0].split("x")[0])
    except (ValueError, IndexError):
        return -1


def precache():
    """Static paths the service worker stores at install time.

    Icons are added automatically. Everything a cold offline start needs and
    nothing more: each entry is downloaded on the user's connection the first
    time they open the app.

    Static paths only -- an admin-uploaded icon has none. Use
    `precache_entries()` for the full list; this stays as it is because a
    static path is what `resolve()` takes.
    """
    return [icon["src"] for icon in icons() if icon.get("src")] + extra_precache()


def precache_entries(theme=None):
    """(url, disk) for everything the worker stores, icons from either source.

    De-duplicated on the URL: an icon that a project also lists in
    BPWA_PRECACHE would otherwise be fetched twice at install, and
    `cache.addAll` on a duplicate is a wasted download on a phone connection.
    """
    entries, seen = [], set()
    for icon in icons(theme):
        entries.append(resolve_icon(icon))
    for path in extra_precache():
        entries.append(resolve(path))

    out = []
    for url, disk in entries:
        if url and url not in seen:
            seen.add(url)
            out.append((url, disk))
    return out


def extra_precache():
    """Just the project's own BPWA_PRECACHE, without the icons.

    Separate from `precache` so the checks do not report a missing icon twice,
    once as an icon and once as a precache entry -- two warnings for one file
    reads as two problems.
    """
    return list(_get("PRECACHE", []))


def offline_template():
    return _get("OFFLINE_TEMPLATE", "bpwa/offline.html")


def install_prompt():
    return _get("INSTALL_PROMPT", True)


def capabilities():
    """Which device capabilities the settings screen lists, or None for all.

    A list of keys from `bpwa.capabilities.CAPABILITIES`, in the order they
    should appear. Trimming it is the point: a row reading "not supported" on
    every phone in the company is noise, and the screen is meant to be read.
    An unknown key is `bpwa.W006` -- silently dropping it would look like the
    screen was ignoring a capability the project asked for.
    """
    return _get("CAPABILITIES", None)


def base_template():
    """What the preferences screen extends, so it wears the project's chrome.

    A seam rather than a hardcoded 'blox/base.html': bpwa is meant to drop
    into a project that has never heard of Blox, and a template that extends
    one it does not have raises TemplateDoesNotExist on a page that is
    otherwise fine. The default is bpwa's own bare base; a Blox project sets
    this to 'blox/base.html' and gets the sidebar and the theme.

    Whatever is named must define the `title`, `style` and `content` blocks,
    which is what bcore's base already does.
    """
    return _get("BASE_TEMPLATE", "bpwa/base.html")


def push_alias():
    """Which BPWA_PUSH route the browser subscribes against."""
    return _get("PUSH_ALIAS", "default")


def vapid_public_key():
    """The key the browser needs to subscribe, or None.

    Read from the push backend's own config rather than a separate setting:
    the public key and the private key that signs with it are a pair, and two
    settings is two places for them to stop matching. A mismatched pair fails
    at the push service with a 401, days after the edit.
    """
    from .push import config_for

    try:
        return config_for(push_alias()).get("VAPID_PUBLIC_KEY") or None
    except Exception:
        return None


def push_prompt():
    """Whether to show the 'turn on notifications' card."""
    return _get("PUSH_PROMPT", True)


def notification_days():
    """How long a notification stays on a user's page. 0 keeps it forever."""
    return _get("NOTIFICATION_DAYS", 30)


def notification_badge():
    """A small monochrome icon for the Android status bar, if declared.

    Android shrinks whatever it is given to a 24px silhouette; a full colour
    app icon comes out as a grey blob.
    """
    path = _get("NOTIFICATION_BADGE", None)
    return resolve(path)[0] if path else None


def static_url():
    """STATIC_URL as an absolute path, which is what the worker compares against.

    Django allows a relative STATIC_URL ('static/'), and this project has one.
    `url.pathname.startsWith('static/')` is false for every URL there is, so
    without the leading slash the worker caches nothing and says nothing.
    """
    url = str(settings.STATIC_URL or "/static/")
    return url if url.startswith(("/", "http")) else "/" + url


def resolve(path):
    """(url, disk path) for a static path, disk path None if it is missing.

    Two answers because the two callers need different ones: the worker
    template needs the URL to fetch, and the cache version needs the bytes on
    disk to hash.
    """
    return static(path), finders.find(path)


def version():
    """A cache name that changes when any precached file does.

    Content-addressed rather than a hand-bumped constant. A version somebody
    has to remember to raise is a version that stays put through a deploy, and
    then every installed client serves last month's CSS from its cache with no
    way to notice: the page renders, it is just wrong.

    Size and mtime rather than the file bytes -- this runs on every fetch of
    sw.js, and hashing the fonts would be several megabytes of read each time.
    """
    digest = hashlib.sha256()
    for url, disk in sorted(precache_entries(), key=lambda entry: entry[0]):
        digest.update(url.encode())
        if disk:
            try:
                import os

                stat = os.stat(disk)
                digest.update(f"{stat.st_size}:{stat.st_mtime_ns}".encode())
            except OSError:
                # Unreadable counts as "changed" next time it is readable,
                # which is the safe direction: a stale cache outlives a deploy,
                # a spurious new one costs one re-download.
                pass
    return digest.hexdigest()[:12]

"""Startup check that the vendored editor is actually on disk.

Without it a missing bundle is a 404 in the browser console and a plain
textarea on the page. That reads as a field nobody meant to make rich, so it
gets reported as "the editor is gone" long after whatever dropped the files.
"""

from django.core.checks import Error, register

#: The pieces HugeRTE cannot start without. The plugins and skins are fetched
#: on demand and fail loudly in the console, so they are not worth a check.
REQUIRED = [
    "brich/brich.js",
    "brich/hugerte/hugerte.min.js",
    "brich/hugerte/themes/silver/theme.min.js",
    "brich/hugerte/models/dom/model.min.js",
    "brich/hugerte/icons/default/icons.min.js",
    "brich/hugerte/skins/ui/oxide/skin.min.css",
    "brich/hugerte/skins/ui/oxide-dark/skin.min.css",
]


@register()
def bundle_present(app_configs, **kwargs):
    from django.contrib.staticfiles import finders

    missing = [path for path in REQUIRED if finders.find(path) is None]
    if not missing:
        return []
    return [Error(
        "brich cannot find its editor bundle: " + ", ".join(missing),
        hint="The files are vendored in brich/static/brich/. If this app was "
             "copied into the project, copy that directory too -- it is 1.9 MB "
             "and some tools skip it. Check 'brich' is in INSTALLED_APPS and "
             "that django.contrib.staticfiles is enabled.",
        id="brich.E001",
    )]

"""Push backends, resolved the way Django resolves email backends.

    BPWA_PUSH = {
        'default': {
            'BACKEND': 'bpwa.push.WebPushBackend',
            'VAPID_PUBLIC_KEY': '...',
            'VAPID_PRIVATE_KEY': '...',
            'VAPID_CLAIMS': {'sub': 'mailto:ops@example.com'},
        },
    }

A registry rather than one setting because a project eventually wants a second
route -- a test alias, or a separate key pair for a second app -- and adding
that later means changing every call site.

Unset, the console backend is used. A fresh clone then runs, subscribes and
shows its pushes in the runserver output with no keys configured anywhere.
"""

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.utils.module_loading import import_string

from .base import BaseBackend, PushError, PushFailed, SubscriptionGone
from .console import ConsoleBackend
from .webpush import WebPushBackend

__all__ = [
    "BaseBackend",
    "ConsoleBackend",
    "WebPushBackend",
    "PushError",
    "PushFailed",
    "SubscriptionGone",
    "get_backend",
    "config_for",
]

DEFAULT_ALIAS = "default"
DEFAULT_CONFIG = {DEFAULT_ALIAS: {"BACKEND": "bpwa.push.ConsoleBackend"}}


def config_for(alias=DEFAULT_ALIAS):
    routes = getattr(settings, "BPWA_PUSH", None) or DEFAULT_CONFIG
    try:
        return dict(routes[alias])
    except KeyError:
        raise ImproperlyConfigured(
            f"BPWA_PUSH has no {alias!r} entry. Declared: "
            f"{', '.join(sorted(routes)) or 'nothing'}."
        )


def get_backend(alias=DEFAULT_ALIAS, **overrides):
    """Build the backend for an alias.

    Built per call rather than cached. A backend holds a socket timeout and a
    key, nothing worth reusing, and a cached one would ignore
    override_settings -- which is how a test suite ends up sending real
    pushes.
    """
    config = config_for(alias)
    config.update(overrides)
    path = config.pop("BACKEND", "bpwa.push.ConsoleBackend")
    try:
        backend = import_string(path)
    except ImportError as err:
        raise ImproperlyConfigured(
            f"BPWA_PUSH[{alias!r}]['BACKEND'] names {path!r}, which cannot be "
            f"imported: {err}"
        ) from err
    return backend(**config)

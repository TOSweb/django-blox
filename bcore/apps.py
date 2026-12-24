from django.apps import AppConfig
from django.db.models.signals import post_migrate


class BcoreConfig(AppConfig):
    name = 'bcore'

    def ready(self):
        # Importing registers the system checks. Without this they never run
        # and the performance warning is dead code -- nothing errors to say so.
        from . import checks  # noqa: F401
        from .access import autodiscover, create_field_permissions

        # Every app's access.py, so a protected field is protected from the
        # first request and its permissions exist after the first migrate.
        autodiscover()
        post_migrate.connect(create_field_permissions, dispatch_uid="bcore.field_permissions")

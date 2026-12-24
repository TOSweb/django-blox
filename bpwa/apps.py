from django.apps import AppConfig


class BpwaConfig(AppConfig):
    name = 'bpwa'
    verbose_name = 'Progressive web app'
    # Django before 6.0 falls back to AutoField, and makemigrations would then
    # write a new migration for this app into site-packages.
    default_auto_field = 'django.db.models.BigAutoField'

    def ready(self):
        # Importing registers the system checks. Without this they never run,
        # and every failure this app can have is silent: no icon means Chrome
        # never offers to install, and an unwired include means the service
        # worker is never registered. Neither raises.
        from . import checks  # noqa: F401

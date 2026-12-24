from django.apps import AppConfig


class BrichConfig(AppConfig):
    name = 'brich'
    verbose_name = 'Rich text'

    def ready(self):
        # Registers brich.E001. Without it a missing static bundle is a 404 in
        # the console and a plain textarea on the page -- which looks like the
        # field was never meant to be rich, so nobody goes looking.
        from . import checks  # noqa: F401

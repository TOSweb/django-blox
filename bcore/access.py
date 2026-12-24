"""Field access: who may see or edit one field, by Django permission.

An app lists its protected fields once, in its own `access.py`:

    from bcore.access import protect
    from .models import Indent

    protect(Indent, ["amount", "status"])

Each protected field gets three permissions on its model, created after
`migrate` the way Django creates add/change/view:

    view_indent_amount     shown, read-only
    change_indent_amount   shown and editable
    deny_indent_amount     hidden, whatever else is given

Given to a user or to any of their groups. Deny wins; then change; then view;
with none of them the field is hidden. Fields not protected behave as before.

Declared per model rather than per screen: a permission belongs to the field,
and a screen that forgot to protect it would show it.
"""

from django.core.exceptions import FieldDoesNotExist, ImproperlyConfigured

#: How much of a field a user gets.
HIDDEN, READONLY, SHOWN = 0, 1, 2

ACTIONS = ("view", "change", "deny")

#: model -> set of protected field names. Filled by protect().
PROTECTED = {}


def protect(model, fields):
    """Protect `fields` on `model`. Raises at startup on a bad declaration."""
    where = f"protect({model.__name__}, ...)"
    # A bare string is iterated letter by letter -- "amount" would protect
    # fields called "a", "m", ... and leave amount open.
    if isinstance(fields, str) or not isinstance(fields, (list, tuple, set, frozenset)):
        raise ImproperlyConfigured(f"{where}: fields must be a list, like [\"amount\"].")
    for name in fields:
        try:
            field = model._meta.get_field(name)
        except FieldDoesNotExist:
            raise ImproperlyConfigured(
                f"{where}: {model.__name__} has no field called '{name}'."
            ) from None
        if field.primary_key or not field.concrete and not field.many_to_many:
            raise ImproperlyConfigured(
                f"{where}: '{name}' cannot be protected. Use a field stored on {model.__name__}."
            )
    PROTECTED.setdefault(model, set()).update(fields)


def codename(model, field, action):
    """`view_indent_amount`. Django's model codenames have no underscore after
    the action (`view_indent`), so these cannot collide with them."""
    return f"{action}_{model._meta.model_name}_{field}"


def perm(model, field, action):
    return f"{model._meta.app_label}.{codename(model, field, action)}"


def level(user, model, field):
    """HIDDEN, READONLY or SHOWN for `user` on `model.field`.

    `get_all_permissions` is the user's own plus their groups', loaded once
    and cached on the user by Django -- two queries per request however many
    fields are checked.
    """
    if field not in PROTECTED.get(model, ()):
        return SHOWN
    if user is None or not user.is_active:
        return HIDDEN
    if user.is_superuser:
        return SHOWN
    perms = user.get_all_permissions()
    if perm(model, field, "deny") in perms:
        return HIDDEN
    if perm(model, field, "change") in perms:
        return SHOWN
    if perm(model, field, "view") in perms:
        return READONLY
    return HIDDEN


def path_level(user, model, path):
    """The least a user gets along `customer__email`.

    Each step is checked on its own model, so a protected field on a related
    model cannot be searched or filtered through from another screen.
    """
    least = SHOWN
    for name in path.split("__"):
        if model is None:
            break
        least = min(least, level(user, model, name))
        try:
            field = model._meta.get_field(name)
        except FieldDoesNotExist:
            break
        model = field.related_model
    return least


def autodiscover():
    """Import every installed app's `access.py`, like admin.py."""
    from django.utils.module_loading import autodiscover_modules

    autodiscover_modules("access")


def create_field_permissions(app_config, using="default", **kwargs):
    """post_migrate: the three rows per protected field of this app's models.

    Runs per migrated app, like Django's own create_permissions. Existing rows
    are left alone, so running migrate again changes nothing. A field that is
    no longer protected keeps its rows -- deleting them would also delete who
    was given them.
    """
    from django.contrib.auth.models import Permission
    from django.contrib.contenttypes.models import ContentType

    for model, fields in PROTECTED.items():
        if model._meta.app_label != app_config.label:
            continue
        ct = ContentType.objects.db_manager(using).get_for_model(model)
        for name in sorted(fields):
            label = model._meta.get_field(name).verbose_name
            for action in ACTIONS:
                Permission.objects.using(using).get_or_create(
                    content_type=ct,
                    codename=codename(model, name, action),
                    defaults={"name": f"Can {action} {label} on {model._meta.verbose_name}"[:255]},
                )

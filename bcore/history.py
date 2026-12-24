"""Field history: who changed a field, when, from what, to what.

An app names the fields once, in its `access.py` beside `protect()`:

    from bcore.history import track
    track(Indent, ["status", "delivery_date", "raised_by"])

Every save of an Indent then writes one `BloxHistory` row per named field
whose value changed -- from a screen, the Django admin, the shell or a script.
Who made the change comes from the signed-in user of the current request
(`HistoryMiddleware`); outside a request it is blank, shown as "System".

The old value is remembered when the record is loaded (post_init), so
comparing costs no extra query. One insert per save that changed something,
none for a save that did not.

Not recorded, because Django sends no signal for them: `queryset.update()`,
`bulk_create`, `bulk_update`, and raw fixture loading. Creation is not
recorded either -- `created_by` and the date already say that -- and neither
is deletion; a deleted record's history stays.
"""

from contextvars import ContextVar

from django.core.exceptions import FieldDoesNotExist, ImproperlyConfigured
from django.db.models.signals import post_init, post_save
from django.utils import timezone

#: model -> set of tracked field names. Filled by track().
TRACKED = {}

#: The request being served, so a save deep inside a view knows who did it.
#: A ContextVar rather than a thread-local: it is correct under async views
#: as well as threads, and each request gets its own.
_request = ContextVar("blox_history_request", default=None)

SNAPSHOT = "_blox_history_was"


def track(model, fields):
    """Record changes to `fields` on `model`. Raises at startup on a mistake."""
    where = f"track({model.__name__}, ...)"
    if isinstance(fields, str) or not isinstance(fields, (list, tuple, set, frozenset)):
        raise ImproperlyConfigured(f"{where}: fields must be a list, like [\"status\"].")
    for name in fields:
        try:
            field = model._meta.get_field(name)
        except FieldDoesNotExist:
            raise ImproperlyConfigured(
                f"{where}: {model.__name__} has no field called '{name}'.") from None
        if field.many_to_many:
            # Saved after the row, through a separate signal; not handled yet.
            raise ImproperlyConfigured(
                f"{where}: '{name}' is a many-to-many field, which history cannot track yet.")
        if field.primary_key or not field.concrete:
            raise ImproperlyConfigured(
                f"{where}: '{name}' cannot be tracked. Use a field stored on {model.__name__}.")
    first = model not in TRACKED
    TRACKED.setdefault(model, set()).update(fields)
    if first:
        uid = f"blox_history.{model._meta.label}"
        post_init.connect(remember, sender=model, weak=False, dispatch_uid=uid)
        post_save.connect(record, sender=model, weak=False, dispatch_uid=uid)


def untrack(model):
    """Stop tracking `model` entirely. For tests; an app has no reason to."""
    TRACKED.pop(model, None)
    uid = f"blox_history.{model._meta.label}"
    post_init.disconnect(sender=model, dispatch_uid=uid)
    post_save.disconnect(sender=model, dispatch_uid=uid)


def stored(instance, name):
    """The field's value as text, as the database holds it. A foreign key is
    its id (`value_from_object` reads the column, so no query)."""
    field = instance._meta.get_field(name)
    value = field.value_from_object(instance)
    if value is None:
        return None
    if hasattr(value, "isoformat"):
        return value.isoformat()
    return str(value)


def snapshot(instance):
    # A deferred field (`.only()` / `.defer()`) is left out: reading it here
    # would run a query per record just to load it, and not knowing the old
    # value is better than making every list page slower.
    deferred = instance.get_deferred_fields()
    return {name: stored(instance, name)
            for name in TRACKED.get(type(instance), ()) if name not in deferred}


def remember(sender, instance, **kwargs):
    setattr(instance, SNAPSHOT, snapshot(instance))


def current_actor():
    request = _request.get()
    user = getattr(request, "user", None) if request is not None else None
    return user if user is not None and user.is_authenticated else None


def record(sender, instance, created, raw=False, update_fields=None, **kwargs):
    was = getattr(instance, SNAPSHOT, {})
    now = snapshot(instance)
    setattr(instance, SNAPSHOT, now)
    if created or raw:
        return
    names = set(now) & set(was)
    if update_fields is not None:
        # Only these were written; anything else on the instance is not in
        # the database, so it has not changed there.
        names &= set(update_fields)
    changed = sorted(n for n in names if was[n] != now[n])
    if not changed:
        return

    from django.contrib.contenttypes.models import ContentType

    from .models import BloxHistory

    ct = ContentType.objects.get_for_model(type(instance))
    actor, at = current_actor(), timezone.now()
    BloxHistory.objects.bulk_create([
        BloxHistory(content_type=ct, object_id=str(instance.pk), field=name,
                    old=was[name], new=now[name], actor=actor, at=at)
        for name in changed
    ])


class HistoryMiddleware:
    """Make the request's user available to the save signal.

    Goes after AuthenticationMiddleware. Without it every change is recorded
    as "System" -- blox.W006 says so at startup.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        token = _request.set(request)
        try:
            return self.get_response(request)
        finally:
            _request.reset(token)


def for_record(obj):
    """This record's history, newest first."""
    from django.contrib.contenttypes.models import ContentType

    from .models import BloxHistory

    return BloxHistory.objects.filter(
        content_type=ContentType.objects.get_for_model(type(obj)), object_id=str(obj.pk),
    ).select_related("actor")


def display(model, name, raw, cache):
    """A stored value as a person reads it: a choice's label, a related
    record's name, Yes/No. `cache` saves a query per repeated id on a page."""
    if raw is None or raw == "":
        return "—"
    field = model._meta.get_field(name)
    if field.choices:
        return str(dict(field.flatchoices).get(_coerce(field, raw), raw))
    if field.is_relation:
        key = (field.related_model, raw)
        if key not in cache:
            row = field.related_model._default_manager.filter(pk=raw).first()
            cache[key] = str(row) if row is not None else f"#{raw} (deleted)"
        return cache[key]
    if field.get_internal_type() == "BooleanField":
        return "Yes" if raw == "True" else "No"
    return raw


def _coerce(field, raw):
    try:
        return field.to_python(raw)
    except Exception:
        return raw


def prune(months, now=None):
    """Delete history older than `months`. Returns how many rows went."""
    from .models import BloxHistory

    now = now or timezone.now()
    year, month = divmod(now.month - 1 - months, 12)
    try:
        cutoff = now.replace(year=now.year + year, month=month + 1)
    except ValueError:
        # 31 March minus one month: no 31 February, so the 28th/29th.
        import calendar

        y, m = now.year + year, month + 1
        cutoff = now.replace(year=y, month=m, day=calendar.monthrange(y, m)[1])
    deleted, _ = BloxHistory.objects.filter(at__lt=cutoff).delete()
    return deleted

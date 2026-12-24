"""Filter controls for a list screen.

The date grammar is one query parameter per filter:

    ?issue_date=today            calendar day
    ?issue_date=week             Monday 00:00 -> now
    ?issue_date=month            the 1st -> now
    ?issue_date=2026-01-01..2026-03-31   explicit range, either side optional

One parameter rather than three means one pill, and removing that filter is
dropping one key.
"""

import datetime

from django.core.exceptions import FieldDoesNotExist
from django.db import models
from django.db.models.constants import LOOKUP_SEP
from django.utils import timezone

#: Preset key -> label, in the order the control lists them.
DATE_PRESETS = (
    ("today", "Today"),
    ("week", "This week"),
    ("month", "This month"),
)

RANGE_SEP = ".."


def url_without(request, *keys):
    """The current URL minus `keys`, and back to page one.

    A template cannot drop a key whose name is in a variable -- it would have
    to concatenate, which produces a broken query string the moment a second
    filter is active. So every "clear this one" link is built here.
    """
    params = request.GET.copy()
    for key in (*keys, "page"):
        params.pop(key, None)
    rest = params.urlencode()
    return f"?{rest}" if rest else "?"


def url_blanking(request, key, *drop):
    """The current URL with `key` set to empty, and `drop` removed.

    For a filter that has a default, dropping the key is not clearing it --
    the default reads an absent key as "not chosen yet" and applies itself
    again, so the pill's x would do nothing. An empty value is the difference
    between "not chosen" and "chosen to be nothing".
    """
    params = request.GET.copy()
    for k in (*drop, "page"):
        params.pop(k, None)
    params[key] = ""
    return f"?{params.urlencode()}"


def url_with(request, **kwargs):
    """The current URL with `kwargs` applied, back to page one.

    A value of None drops its key. Used for links that change one part of the
    query -- a day on the date strip, or the month it is showing -- while
    keeping every other filter in place.
    """
    params = request.GET.copy()
    for key, value in kwargs.items():
        if value is None:
            params.pop(key, None)
        else:
            params[key] = value
    params.pop("page", None)
    rest = params.urlencode()
    return f"?{rest}" if rest else "?"


def url_at(request, key, value):
    """The current URL with `key` set to `value`, every other key kept.

    Unlike `url_with`, nothing is dropped -- not even `page`. Two panels on one
    detail screen each carry their own page number, so paging one must leave
    the other where it was; and a panel whose `page_param` happens to be `page`
    would otherwise reset itself on every click.
    """
    params = request.GET.copy()
    params[key] = value
    return f"?{params.urlencode()}"


def parse_month(text):
    """The first of the month for a `YYYY-MM` string, or None."""
    try:
        year, _, month = str(text).partition("-")
        return datetime.date(int(year), int(month), 1)
    except (ValueError, TypeError):
        return None


def month_days(first):
    """Every date in the month `first` starts, and the neighbouring months."""
    if first.month == 12:
        nxt = first.replace(year=first.year + 1, month=1)
    else:
        nxt = first.replace(month=first.month + 1)
    prev = (first - datetime.timedelta(days=1)).replace(day=1)
    days = []
    day = first
    while day < nxt:
        days.append(day)
        day += datetime.timedelta(days=1)
    return days, prev, nxt


def parse_date(text):
    """A `YYYY-MM-DD` string, or None if it is not one."""
    try:
        return datetime.date.fromisoformat(text)
    except (ValueError, TypeError):
        return None


def date_range(value, week_starts_on=0, today=None):
    """(start, end) inclusive for a date filter value, or None if unusable.

    `today` comes from timezone.localdate() rather than date.today(): with
    USE_TZ on, date.today() reads the server's OS clock and can land a day out
    from the project timezone -- a bug that only appears near midnight and is
    never reproducible the next morning.

    Either end may be None, meaning open. An unparseable value returns None so
    the caller can ignore the filter rather than raise on a hand-edited URL.
    """
    if not value:
        return None
    today = today or timezone.localdate()

    if value == "today":
        return today, today
    if value == "week":
        # Monday by default. weekday() is 0 for Monday, so this walks back to
        # the most recent start-of-week, including today when it is one.
        return today - datetime.timedelta(days=(today.weekday() - week_starts_on) % 7), today
    if value == "month":
        return today.replace(day=1), today

    if RANGE_SEP in value:
        raw_start, _, raw_end = value.partition(RANGE_SEP)
        start, end = parse_date(raw_start), parse_date(raw_end)
        if start is None and end is None:
            return None
        if start and end and start > end:
            # Backwards range would match nothing and read as "no results"
            # rather than "you typed it the wrong way round".
            start, end = end, start
        return start, end

    return None


def date_label(value, week_starts_on=0, today=None):
    """What the pill says. Falls back to the raw range for a custom one."""
    for key, label in DATE_PRESETS:
        if value == key:
            return label
    bounds = date_range(value, week_starts_on, today)
    if not bounds:
        return None
    start, end = bounds
    if start and end:
        # One day is a day, not a range of length one. The date strip picks
        # single days, and "2026-09-08 to 2026-09-08" is how that read.
        if start == end:
            named = _relative_day(start, today)
            return named or start.strftime("%-d %b %Y")
        return f"{start} to {end}"
    return f"from {start}" if start else f"until {end}"


def _relative_day(day, today=None):
    """"Today"/"Yesterday"/"Tomorrow" for a date, else None."""
    today = today or timezone.localdate()
    delta = (day - today).days
    return {0: "Today", -1: "Yesterday", 1: "Tomorrow"}.get(delta)


def resolve_path(model, path):
    """(field, spans_to_many) for a `__` path, or (None, False) if unusable.

    A filter may name a field on a related model -- `contractor__project` on
    an attendance day -- so the path is walked one segment at a time. A
    segment that is not a field, or that tries to walk on from a plain column,
    returns None and the caller skips that filter instead of raising: a screen
    keeps working while a relation is being renamed.

    `spans_to_many` is True when any segment crosses a to-many, which is what
    tells the caller it needs distinct().
    """
    field = None
    multi = False
    for part in path.split(LOOKUP_SEP):
        if model is None:
            return None, False
        try:
            field = model._meta.get_field(part)
        except FieldDoesNotExist:
            return None, False
        if field.many_to_many or field.one_to_many:
            multi = True
        model = field.related_model
    return field, multi


def date_filter_kwargs(field, start, end, path=None):
    """ORM kwargs applying a date range to `field` at `path`.

    `path` defaults to the field's own name and differs from it only for a
    spanning filter, where the kwarg has to be the whole path or Django looks
    for the column on the wrong model.

    A DateTimeField needs `__date__gte`, not `__gte`: comparing a datetime
    column against a plain date treats it as midnight, so a record saved at
    23:30 on the last day of the range is silently excluded.
    """
    path = path or field.name
    suffix = "__date" if isinstance(field, models.DateTimeField) else ""
    kwargs = {}
    if start:
        kwargs[f"{path}{suffix}__gte"] = start
    if end:
        kwargs[f"{path}{suffix}__lte"] = end
    return kwargs


#: The two options of a yes/no filter.
YES_NO = [("1", "Yes"), ("0", "No")]


def control_kind(field):
    """Which control a model field gets. None means it cannot be filtered.

    ManyToManyField is treated as an FK: the control is the same select of
    related rows, and the only difference -- one row matching many -- is
    handled by the caller's distinct(). Left out, a screen naming an M2M in
    `filters` got no control and an untouched queryset, with nothing saying
    the filter had been ignored.
    """
    if isinstance(field, (models.ForeignKey, models.ManyToManyField)):
        return "fk"
    if getattr(field, "choices", None):
        return "choice"
    # Yes/no is a choice of two. Its values are "1" and "0", which
    # BooleanField.to_python reads as True and False, so filtering needs
    # nothing of its own.
    if isinstance(field, models.BooleanField):
        return "choice"
    # Free text: a "contains" box. After the choices test, so a CharField
    # with choices keeps its dropdown.
    if isinstance(field, (models.CharField, models.TextField)):
        return "text"
    if isinstance(field, (models.DateField, models.DateTimeField)):
        return "date"
    # A Min and a Max box. After the choices test, so a status stored as an
    # integer with choices keeps its dropdown.
    if isinstance(field, (models.IntegerField, models.DecimalField, models.FloatField)):
        return "number"
    # Has a file / No file. ImageField is a FileField, so it is covered too.
    if isinstance(field, models.FileField):
        return "file"
    return None


FILE_CHOICES = [("1", "Has a file"), ("0", "No file")]


def number_range(text):
    """`"10..50"` -> ("10", "50"). Either end may be empty: `"10.."` is "at least 10"."""
    low, sep, high = (text or "").partition(RANGE_SEP)
    if not sep:
        return low.strip(), ""
    return low.strip(), high.strip()

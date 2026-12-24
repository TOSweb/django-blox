"""Ordering by a rule rather than by a column.

`ordering` takes field names, so "ongoing projects first" or "requested
indents first" has nowhere to go: the order is a rule over the row, not a
value in it. This turns an ordered list of conditions into the one Case/When
that expresses it.

Kept out of views.py because a BloxLookup needs the same thing and is not a
view -- a project picker sorts by the same rule as the project list, and the
rule stated twice is the rule that drifts.
"""

from django.db.models import Case, IntegerField, Q, Value, When

#: The annotation the bucket lands in. One fixed name rather than one per
#: field: it is ordered on and never displayed, and a name derived from the
#: field could collide with a real column on some model.
BUCKET = "blox_bucket"


def bucket_case(buckets):
    """An integer per row: which condition it matched, or last if none did.

    `buckets` is an ordered list of Q. A row takes the position of the *first*
    one it matches, so overlapping conditions resolve by declaration order
    instead of multiplying rows.

    Returns None for no buckets, so callers can skip the annotation entirely
    rather than ordering on a column that is the same number all the way down.
    """
    buckets = list(buckets or ())
    if not buckets:
        return None
    return Case(
        *[When(condition, then=Value(i)) for i, condition in enumerate(buckets)],
        # Anything unmatched sorts after every named bucket. Left to default
        # to NULL it would sort first on PostgreSQL descending and last on
        # SQLite, so the same screen would read differently per database.
        default=Value(len(buckets)),
        output_field=IntegerField(),
    )


def buckets_from_values(mapping):
    """`{field: [values]}` to the Q list, in declaration order.

    The common case -- bucket a choice field by its stored values -- said as
    data. Keyed on the stored value rather than the label for the same reason
    `badges` is: a label is translatable, and a screen would otherwise be
    declaring English.
    """
    return [
        Q(**{field: value})
        for field, values in (mapping or {}).items()
        for value in values
    ]

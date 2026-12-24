"""Colouring a column whose value is a status.

One resolver, because a status renders through three paths -- the table, the
card and the detail page -- and a second copy would colour one of them
differently from the others.

Which colour means what is the screen's call, not bcore's: a status is domain
vocabulary, and a framework that decided "approved is green" would be carrying
one app's meaning for every other app to work around.
"""


def badge_class(badges, obj, name):
    """CSS classes for this record's value in this column, or "".

    Keyed on the stored value, not the display label -- a label is
    translatable, and a screen would otherwise be declaring English.
    """
    mapping = (badges or {}).get(name)
    if not mapping:
        return ""
    tint = mapping.get(getattr(obj, name, None))
    if tint is None:
        return ""
    # Not `if not tint` -- tint 0 is the first colour in the palette, and
    # falsy, so testing truthiness renders it as an uncoloured pill.
    return f"badge tint-{tint}"

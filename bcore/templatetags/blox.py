"""Filters that let a template read a column it cannot name.

`{{ obj.number }}` would put a field name in a shared template. These take the
column name as an argument instead, so it arrives from the layout at render
time and the template stays domain-blind.
"""

import re
import zlib
from decimal import Decimal

from django import template
from django.conf import settings
from django.http import QueryDict
from django.utils.html import format_html
from django.utils.safestring import mark_safe

from ..badges import badge_class
from ..icons import DEFAULT_ICON, ICONS
from ..numbers import format_number

register = template.Library()


@register.filter
def blox_num(value, places=None):
    """Separators for any number. Non-numbers pass through untouched."""
    if places is not None:
        try:
            places = int(places)
        except (TypeError, ValueError):
            places = None
    formatted = format_number(value, places)
    return value if formatted is None else formatted


@register.filter
def blox_money(value, places=2):
    """An amount with its separators and the currency symbol.

    The symbol is a setting, not a constant: bcore cannot know what an app
    charges in, and hardcoding one is the sort of thing that is only noticed
    by whoever is billed in the other currency.
    """
    formatted = format_number(value, int(places))
    if formatted is None:
        return value
    symbol = getattr(settings, "BLOX_CURRENCY", "")
    if not symbol:
        return formatted
    # The sign goes outside the symbol: -Rs4,530.50, not Rs-4,530.50.
    if formatted.startswith("-"):
        return f"-{symbol}{formatted[1:]}"
    return f"{symbol}{formatted}"


@register.simple_tag
def blox_icon(name):
    """One line icon, by name from `bcore.icons.ICONS`.

    An unknown name is rendered as the icon itself rather than dropped, so an
    entry can carry an emoji the way `card_icon` does -- and a typo shows up
    on screen as the word instead of vanishing, which is the difference
    between noticing it and not. Escaped on that path: settings is data, not
    a template.
    """
    body = ICONS.get(name or DEFAULT_ICON)
    if body is None:
        return format_html('<span class="ico ico-text">{}</span>', name)
    return mark_safe(
        '<svg class="ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" '
        'stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" '
        'aria-hidden="true">' + body + "</svg>"
    )


@register.simple_tag(takes_context=True)
def blox_qs(context, **kwargs):
    """The current query string with `kwargs` replaced, everything else kept.

        <a href="?{% blox_qs page=page_obj.next_page_number %}">Next</a>

    A hardcoded `?page=2` drops every other parameter, so paging past the
    first page of a search silently returns the unfiltered list -- no error,
    just the wrong rows. Pass a value of None or "" to remove a key, which is
    what a "clear search" link needs.
    """
    request = context.get("request")
    params = request.GET.copy() if request else QueryDict(mutable=True)
    for key, value in kwargs.items():
        if value in (None, ""):
            params.pop(key, None)
        else:
            params[key] = value
    return params.urlencode()


@register.filter
def blox_at(seq, index):
    """seq[index], which a template cannot index with a loop variable."""
    try:
        return seq[index]
    except (IndexError, KeyError, TypeError):
        return ""


@register.simple_tag
def blox_badge(badges, obj, name):
    """CSS classes for a status cell on a card.

    Cards resolve values in the template where the table resolves them in
    Python, so this is the card's way into bcore.badges -- the same function
    the table calls, not a second copy.
    """
    return badge_class(badges, obj, name)


@register.filter
def blox_value(obj, name):
    """The value of `name` on `obj`.

    Uses Django's `get_<field>_display` when the field has choices, so a card
    prints "Paid" rather than the stored "paid".
    """
    if not name:
        return ""
    display = getattr(obj, f"get_{name}_display", None)
    if display is not None:
        return display()
    value = getattr(obj, name, "")
    # Decimals only. An integer here is as likely to be an id or a year as a
    # quantity, and "1,781" is wrong for both; a DecimalField is always a
    # measured or priced amount.
    if isinstance(value, Decimal):
        formatted = format_number(value)
        if formatted is not None:
            return formatted
    return value


@register.filter
def blox_initials(value):
    """One or two letters to sit inside a card's icon."""
    parts = [p for p in re.split(r"[\s\-_/.]+", str(value)) if p]
    if not parts:
        return "?"
    # Prefer word initials, but only from parts that start with a letter --
    # otherwise a code like INV-1000 reads as "I1" instead of "IN".
    words = [p for p in parts if p[0].isalpha()]
    if not words:
        return parts[0][:2].upper()
    if len(words) == 1:
        return words[0][:2].upper()
    return (words[0][0] + words[1][0]).upper()


@register.filter
def blox_tint(value, count=8):
    """A stable tint index for a value.

    crc32 rather than hash(): Python salts hash() per process, so the same
    customer would change colour every time the server restarted.
    """
    return zlib.crc32(str(value).encode()) % count

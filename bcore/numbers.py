"""Number formatting shared by the templates and the views.

Its own module because both need it: card values go through the
`blox_value` filter, while table and detail cells are built in
`BloxColumns.get_cell` and never touch a filter. Formatting in only one of
them is how a wage read 3,500.00 on a card and 3500.00 in the table right
next to it.
"""

from decimal import Decimal, InvalidOperation

from django.conf import settings


def group_digits(digits, style):
    """Thousand separators for a string of digits.

    Two styles, because they are not cosmetic variants of each other: Indian
    grouping puts the first separator after three digits and every two after
    that, so 32555895 is 3,25,55,895 there and 32,555,895 elsewhere. Rendering
    a wage bill in the wrong one is not a typo -- it reads as a different
    number to the person checking it.
    """
    if style == "indian" and len(digits) > 3:
        head, tail = digits[:-3], digits[-3:]
        parts = []
        while len(head) > 2:
            parts.insert(0, head[-2:])
            head = head[:-2]
        if head:
            parts.insert(0, head)
        return ",".join(parts + [tail])
    return f"{int(digits):,}" if digits else digits


def format_number(value, places=None):
    """`value` with separators, or None if it is not a number.

    None rather than the input, so callers can tell "not a number" from
    "formatted" and leave text alone.
    """
    if value is None or isinstance(value, bool):
        return None
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        return None

    style = getattr(settings, "BLOX_NUMBER_GROUPING", "western")
    if places is None:
        exponent = number.as_tuple().exponent
        places = -exponent if isinstance(exponent, int) and exponent < 0 else 0
    quantized = number.quantize(Decimal(1).scaleb(-places)) if places else number.to_integral_value()

    sign = "-" if quantized < 0 else ""
    text = str(abs(quantized))
    whole, _, frac = text.partition(".")
    out = sign + group_digits(whole, style)
    return f"{out}.{frac}" if frac else out

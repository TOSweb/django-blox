"""Calendar layout for a list screen: which days a view covers, and where
each record sits on them.

Plain functions over dates, so the maths is testable without a model. The
view hands in records already reduced to entries (see `entry`); nothing here
reads a field name.
"""

import datetime

from django.utils import timezone

MODES = ("month", "week", "day")

DAY = datetime.timedelta(days=1)

#: Rows of bars a month cell shows before "+N more". More than three and a
#: busy week pushes the next week off the screen.
MONTH_LANES = 3

#: Shortest block drawn on the hour grid, in minutes. A record with no end, or
#: a five-minute one, is otherwise a hairline nobody can click.
MIN_MINUTES = 30


def week_start(day, week_starts_on=0):
    return day - DAY * ((day.weekday() - week_starts_on) % 7)


def week_label(first, last):
    if first.year != last.year:
        return f"{first:%-d %b %Y} – {last:%-d %b %Y}"
    if first.month != last.month:
        return f"{first:%-d %b} – {last:%-d %b %Y}"
    return f"{first:%-d} – {last:%-d %b %Y}"


def period(mode, anchor, week_starts_on=0):
    """The days `mode` shows around `anchor`.

    Returns {first, last, prev, next, label, month}. A month runs from the start
    of the week holding the 1st to the end of the week holding the last day,
    so the grid is whole weeks and the spill days are queried too -- a bar
    drawn into a spill day that has no records behind it would be a lie.
    """
    if mode == "day":
        return {"first": anchor, "last": anchor, "prev": anchor - DAY,
                "next": anchor + DAY, "label": f"{anchor:%A %-d %B %Y}",
                "month": None}
    if mode == "week":
        first = week_start(anchor, week_starts_on)
        last = first + 6 * DAY
        return {"first": first, "last": last, "prev": first - 7 * DAY,
                "next": first + 7 * DAY, "label": week_label(first, last),
                "month": None}
    one = anchor.replace(day=1)
    nxt = (one + 32 * DAY).replace(day=1)
    first = week_start(one, week_starts_on)
    last = week_start(nxt - DAY, week_starts_on) + 6 * DAY
    return {"first": first, "last": last, "prev": (one - DAY).replace(day=1),
            "next": nxt, "label": f"{one:%B %Y}", "month": one.month}


def days_between(first, last):
    return [first + DAY * i for i in range((last - first).days + 1)]


def _local(value):
    if isinstance(value, datetime.datetime) and timezone.is_aware(value):
        return timezone.localtime(value)
    return value


def _day(value):
    return value.date() if isinstance(value, datetime.datetime) else value


def entry(obj, start, end=None):
    """One record as the layout sees it, or None when it has no start.

    `first`/`last` are the days it covers, inclusive. `timed` means it goes on
    the hour grid: a datetime that starts and ends on one day. A datetime
    running across days is drawn as a bar with the date-only records instead,
    the way every calendar app does it -- a block three days tall is unreadable.
    """
    start = _local(start)
    end = _local(end)
    if start is None:
        return None
    first = _day(start)
    last = _day(end) if end is not None else first
    # 09:00 to midnight is still one day. Read as the next day it draws a
    # two-day bar for a meeting that ended at the stroke of twelve.
    if (isinstance(end, datetime.datetime) and end.time() == datetime.time(0)
            and last > first):
        last -= DAY
    if last < first:
        # An end before the start is a data error; draw the start rather than
        # a bar running backwards, or nothing at all.
        last, end = first, None
    timed = isinstance(start, datetime.datetime) and first == last
    return {"obj": obj, "start": start, "end": end, "first": first,
            "last": last, "timed": timed}


def covers(e, day):
    return e["first"] <= day <= e["last"]


def _by_start(e):
    # Longer bars first among those starting together, so they take the top
    # lanes and the short ones fill in under them.
    return (e["first"], -(e["last"] - e["first"]).days,
            e["start"] if e["timed"] else datetime.datetime.min.time())


def lay_bars(entries, first, last, lanes=None):
    """Bars across `first`..`last`, each given a lane (a row) that it does not
    share with an overlapping bar.

    Returns (bars, hidden, used): `hidden[i]` counts bars covering day i that
    did not fit in `lanes`, which is what "+N more" says; `used` is how many
    lanes are drawn. `lanes=None` draws them all.
    """
    width = (last - first).days + 1
    ends = []
    bars = []
    hidden = [0] * width
    for e in sorted(entries, key=_by_start):
        a, b = max(e["first"], first), min(e["last"], last)
        if a > b:
            continue
        for lane, end in enumerate(ends):
            if end < a:
                ends[lane] = b
                break
        else:
            lane = len(ends)
            ends.append(b)
        if lanes is not None and lane >= lanes:
            for i in range((a - first).days, (b - first).days + 1):
                hidden[i] += 1
            continue
        bars.append({
            "entry": e, "lane": lane,
            "col": (a - first).days + 1, "span": (b - a).days + 1,
            # The bar carries on past the edge of this row, so its corner is
            # squared off there rather than reading as the record's end.
            "cut_start": e["first"] < a, "cut_end": e["last"] > b,
        })
    used = len(ends) if lanes is None else min(len(ends), lanes)
    return bars, hidden, used


def _minutes(value):
    return value.hour * 60 + value.minute


def pct(value):
    """A CSS percentage, formatted here: a localised float in a template can
    come out as `12,5` and the browser drops the whole declaration."""
    return f"{value:.4f}"


def lay_timed(entries, day):
    """Blocks on one day's hour grid, side by side where they overlap.

    Each block gets top/height as a share of the day and left/width as a share
    of the column. Overlapping blocks are grouped and split the width between
    them; a block that overlaps nothing keeps the full width.
    """
    items = []
    for e in entries:
        if not (e["timed"] and e["first"] == day):
            continue
        top = _minutes(e["start"])
        end = e["end"]
        bottom = _minutes(end) if isinstance(end, datetime.datetime) else top
        # An end at midnight was folded onto this day by `entry`; it ends at 24:00.
        if isinstance(end, datetime.datetime) and _day(end) > day:
            bottom = 24 * 60
        bottom = min(max(bottom, top + MIN_MINUTES), 24 * 60)
        items.append({"entry": e, "a": top, "b": bottom})
    items.sort(key=lambda i: (i["a"], -i["b"]))

    blocks = []
    group, group_end = [], -1
    for item in items + [None]:
        if item is None or item["a"] >= group_end:
            # Close the group: every block in it shares one column count.
            if group:
                cols = []
                for g in group:
                    for c, end in enumerate(cols):
                        if end <= g["a"]:
                            cols[c] = g["b"]
                            g["col"] = c
                            break
                    else:
                        g["col"] = len(cols)
                        cols.append(g["b"])
                for g in group:
                    blocks.append({
                        "entry": g["entry"],
                        "top": pct(g["a"] / 1440 * 100),
                        "height": pct((g["b"] - g["a"]) / 1440 * 100),
                        "left": pct(g["col"] / len(cols) * 100),
                        "width": pct(100 / len(cols)),
                        # Too short for two lines: time and title share one,
                        # or the title is cut off below the block.
                        "short": g["b"] - g["a"] < 45,
                    })
            group, group_end = [], -1
            if item is None:
                break
        group.append(item)
        group_end = max(group_end, item["b"])
    return blocks


def when_label(e):
    """The time part a list row or a block shows: `09:30 – 11:00`, `All day`,
    or the date span of a bar."""
    start, end = e["start"], e["end"]
    if e["timed"]:
        if isinstance(end, datetime.datetime):
            return f"{start:%H:%M} – {end:%H:%M}"
        return f"{start:%H:%M}"
    if e["first"] == e["last"]:
        return f"{start:%H:%M}" if isinstance(start, datetime.datetime) else "All day"
    if isinstance(start, datetime.datetime) and isinstance(end, datetime.datetime):
        return f"{start:%-d %b %H:%M} – {end:%-d %b %H:%M}"
    if e["first"].year != e["last"].year:
        return f"{e['first']:%-d %b %Y} – {e['last']:%-d %b %Y}"
    return f"{e['first']:%-d %b} – {e['last']:%-d %b}"


def date_heading(day, today):
    """`Today · Mon 16 Nov`, or just the date away from today."""
    named = {0: "Today", -1: "Yesterday", 1: "Tomorrow"}.get((day - today).days)
    text = f"{day:%a %-d %b}" if day.year == today.year else f"{day:%a %-d %b %Y}"
    return f"{named} · {text}" if named else text

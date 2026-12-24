"""Writing a list's rows to CSV or Excel.

The rows come from the screen -- already filtered, searched, sorted, scoped
and stripped of protected fields -- so this module only turns values into a
file. It never chooses what is in it.
"""

import csv
import datetime
import io
from decimal import Decimal

from django.utils import timezone

#: A cell starting with one of these is read by Excel and LibreOffice as a
#: formula. A value someone typed into a form -- `=HYPERLINK("http://evil",
#: "Click")`, or a DDE command -- would run on the machine of whoever opens
#: the export. OWASP's fix: put an apostrophe in front, which both read as
#: "this is text".
FORMULA_START = ("=", "+", "-", "@", "\t", "\r")


def xlsx_available():
    try:
        import openpyxl  # noqa: F401
    except ImportError:
        return False
    return True


def safe_text(value):
    text = str(value)
    return "'" + text if text.startswith(FORMULA_START) else text


def plain(value):
    """A value as a spreadsheet should hold it.

    Numbers stay numbers and dates stay dates, so the file sums and sorts --
    which is why this does not reuse the screen's display formatting, where
    3500 is the text "3,500.00". Everything else becomes guarded text.
    """
    if value is None:
        return ""
    if isinstance(value, bool):
        return "Yes" if value else "No"
    if isinstance(value, (int, float, Decimal)):
        return value
    if isinstance(value, datetime.datetime):
        # openpyxl refuses an aware datetime, and a CSV reader cannot use the
        # offset either. Local time, as the screen shows it.
        return timezone.localtime(value).replace(tzinfo=None) if timezone.is_aware(value) else value
    if isinstance(value, (datetime.date, datetime.time)):
        return value
    return safe_text(value)


def write_csv(headers, rows):
    """UTF-8 with a byte-order mark: without it Excel reads the file as the
    local code page, and ₹ or a Kannada name comes out as mojibake."""
    out = io.StringIO()
    out.write("﻿")
    writer = csv.writer(out)
    writer.writerow([safe_text(h) for h in headers])
    for row in rows:
        writer.writerow([_csv_cell(plain(v)) for v in row])
    return out.getvalue().encode("utf-8")


def _csv_cell(value):
    if isinstance(value, datetime.datetime):
        return value.strftime("%Y-%m-%d %H:%M")
    if isinstance(value, (datetime.date, datetime.time)):
        return value.isoformat()
    return value


def write_xlsx(headers, rows, title):
    from openpyxl import Workbook
    from openpyxl.styles import Font
    from openpyxl.utils import get_column_letter

    book = Workbook(write_only=True)
    # Sheet names are capped at 31 characters and refuse : \\ / ? * [ ]
    name = "".join(c for c in str(title) if c not in ":\\/?*[]")[:31] or "Export"
    sheet = book.create_sheet(name)
    widths = [len(str(h)) for h in headers]
    body = []
    for row in rows:
        cells = [plain(v) for v in row]
        for i, cell in enumerate(cells):
            widths[i] = max(widths[i], min(len(str(cell)), 50))
        body.append(cells)
    for i, width in enumerate(widths, start=1):
        sheet.column_dimensions[get_column_letter(i)].width = width + 2
    sheet.freeze_panes = "A2"

    from openpyxl.cell import WriteOnlyCell

    bold = Font(bold=True)
    header = []
    for h in headers:
        cell = WriteOnlyCell(sheet, value=safe_text(h))
        cell.font = bold
        header.append(cell)
    sheet.append(header)
    for cells in body:
        out = []
        for value in cells:
            cell = WriteOnlyCell(sheet, value=value)
            if isinstance(value, datetime.datetime):
                cell.number_format = "dd mmm yyyy hh:mm"
            elif isinstance(value, datetime.date):
                cell.number_format = "dd mmm yyyy"
            # A guarded string is written as text, never as a formula.
            elif isinstance(value, str):
                cell.data_type = "s"
            out.append(cell)
        sheet.append(out)
    buffer = io.BytesIO()
    book.save(buffer)
    return buffer.getvalue()

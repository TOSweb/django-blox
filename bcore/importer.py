"""Reading an import file, and turning its cells into what a form expects.

Nothing here decides whether a row is acceptable -- the create or edit
screen's own form does that. This module reads the file, matches its columns
to that form's fields, and writes each cell the way a person would have typed
it into the form: a project's name becomes its id, "Yes" becomes a ticked box,
"Site visit" becomes the stored choice.
"""

import csv
import datetime
import io
from decimal import Decimal, InvalidOperation

from django import forms

from .export import FORMULA_START


class ImportError_(Exception):
    """A file that cannot be read at all. The message is shown as it is."""


def norm(text):
    return " ".join(str(text).split()).casefold()


def cell_text(value):
    """A cell as text, the same whether it came from CSV or Excel.

    Excel hands back dates and numbers; they are written as a person would
    type them, so one conversion handles both kinds of file -- and so the rows
    can be kept in the session, which holds only text.
    """
    if value is None:
        return ""
    if isinstance(value, datetime.datetime):
        if value.hour == value.minute == value.second == 0:
            return value.date().isoformat()
        return value.strftime("%Y-%m-%d %H:%M")
    if isinstance(value, (datetime.date, datetime.time)):
        return value.isoformat()
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    text = str(value).strip()
    # Our own export guards a cell that starts like a formula with an
    # apostrophe; reading it back takes the guard off again.
    if len(text) > 1 and text[0] == "'" and text[1] in FORMULA_START:
        text = text[1:]
    return text


def read_rows(upload, max_rows, max_bytes):
    """(headers, rows) from an uploaded CSV or .xlsx. Rows are lists of text.

    Blank rows are dropped. Past `max_rows` the file is refused rather than
    read in part -- a partial import is a total that is quietly wrong.
    """
    if upload.size > max_bytes:
        raise ImportError_(f"The file is {upload.size // 1024:,} KB; the limit is "
                           f"{max_bytes // 1024:,} KB. Split it and import each part.")
    name = (upload.name or "").lower()
    if name.endswith(".xlsx"):
        table = _read_xlsx(upload, max_rows)
    elif name.endswith(".csv"):
        table = _read_csv(upload, max_rows)
    else:
        raise ImportError_("Upload a .csv or .xlsx file.")
    table = [row for row in table if any(cell for cell in row)]
    if not table:
        raise ImportError_("The file is empty.")
    headers, rows = table[0], table[1:]
    if len(rows) > max_rows:
        raise ImportError_(f"The file has more than {max_rows:,} rows. Split it and "
                           f"import each part.")
    if not rows:
        raise ImportError_("The file has a heading row but no rows under it.")
    width = len(headers)
    return headers, [(row + [""] * width)[:width] for row in rows]


def _read_csv(upload, max_rows):
    raw = upload.read()
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ImportError_("The file is not UTF-8. In Excel, save it as "
                           "\"CSV UTF-8\", or upload the .xlsx itself.") from None
    out = []
    for row in csv.reader(io.StringIO(text)):
        out.append([cell_text(c) for c in row])
        if len(out) > max_rows + 1:
            break
    return out


def _read_xlsx(upload, max_rows):
    try:
        from openpyxl import load_workbook
    except ImportError:
        raise ImportError_("Excel files need openpyxl installed. Upload a CSV instead.") from None
    try:
        # read_only streams the sheet rather than building it in memory.
        book = load_workbook(upload, read_only=True, data_only=True)
    except Exception:
        raise ImportError_("The file could not be read as Excel (.xlsx).") from None
    sheet = book.worksheets[0]
    out = []
    for row in sheet.iter_rows(values_only=True):
        out.append([cell_text(c) for c in row])
        if len(out) > max_rows + 1:
            break
    book.close()
    return out


# -- matching columns to fields ---------------------------------------------

def match_columns(headers, columns):
    """{column index: field name} and the headings that matched nothing.

    A heading matches a field by its label or its name, ignoring case and
    spacing, so a file made from the template and one typed by hand both work.
    """
    by_key = {}
    for c in columns:
        by_key[norm(c["label"])] = c["name"]
        by_key[norm(c["name"])] = c["name"]
    matched, unknown, seen = {}, [], set()
    for i, heading in enumerate(headers):
        name = by_key.get(norm(heading))
        if name is None or name in seen:
            if heading.strip():
                unknown.append(heading)
            continue
        matched[i] = name
        seen.add(name)
    return matched, unknown


# -- turning a cell into form data ------------------------------------------

YES = {"yes", "y", "true", "1", "on", "ticked"}
NO = {"no", "n", "false", "0", "off", ""}


class Converter:
    """Cell text -> what the form's field reads from POST data.

    Name maps for related fields are built once per import from the field's
    own queryset -- the one the screen already narrowed for this user -- so a
    project the user may not pick is simply "not found", and a 5,000-row file
    costs one query per related field rather than one per row.
    """

    def __init__(self, form):
        self.fields = form.fields
        self._names = {}
        self._labels = {}

    def names(self, name):
        if name not in self._names:
            found = {}
            labels = self._labels[name] = []
            for obj in self.fields[name].queryset:
                found.setdefault(norm(obj), []).append(obj.pk)
                labels.append(str(obj))
            self._names[name] = found
        return self._names[name]

    def one(self, name, text):
        hits = self.names(name).get(norm(text), [])
        if not hits:
            raise ValueError(f"'{text}' was not found{self.meant(name, text)}")
        if len(hits) > 1:
            raise ValueError(f"'{text}' matches {len(hits)} records; make the names unique "
                             f"or edit those rows by hand")
        return hits[0]

    def meant(self, name, text):
        """". Did you mean ...?" for a field whose lookup has did_you_mean."""
        lookup = getattr(self.fields[name].widget, "lookup", None)
        if not getattr(lookup, "did_you_mean", False):
            return ""
        from .spelling import nearest

        labels = self._labels[name]
        near = nearest(text, labels, 1)
        return f". Did you mean '{labels[near[0]]}'?" if near else ""

    def convert(self, name, text):
        """The value to post, or raises ValueError with a plain message."""
        field = self.fields[name]
        text = text.strip()
        if isinstance(field, forms.ModelMultipleChoiceField):
            return [self.one(name, part) for part in text.split(";") if part.strip()]
        if isinstance(field, forms.ModelChoiceField):
            return self.one(name, text) if text else ""
        if isinstance(field, forms.ChoiceField):
            if not text:
                return ""
            for value, label in field.choices:
                if isinstance(label, (list, tuple)):
                    continue
                if norm(value) == norm(text) or norm(label) == norm(text):
                    return value
            options = ", ".join(str(label) for value, label in field.choices if value != "")
            raise ValueError(f"'{text}' is not one of: {options}")
        if isinstance(field, forms.NullBooleanField) and not text:
            return ""
        if isinstance(field, (forms.BooleanField, forms.NullBooleanField)):
            if norm(text) in YES:
                return "true"
            if norm(text) in NO:
                return "false"
            raise ValueError(f"'{text}' is not yes or no")
        if isinstance(field, forms.DateTimeField):
            if not text:
                return ""
            try:
                value = datetime.datetime.fromisoformat(text.replace("T", " "))
            except ValueError:
                raise ValueError(f"'{text}' is not a date and time; write it as "
                                 f"YYYY-MM-DD HH:MM") from None
            # The form's widget is datetime-local, which pins this format.
            return value.strftime("%Y-%m-%dT%H:%M")
        if isinstance(field, forms.DateField):
            if not text:
                return ""
            # Only ISO: 03/04/2026 is the 3rd of April here and the 4th of
            # March in the US, and guessing between them would import wrong
            # dates with nothing to say so.
            try:
                return datetime.date.fromisoformat(text[:10]).isoformat()
            except ValueError:
                raise ValueError(f"'{text}' is not a date; write it as YYYY-MM-DD") from None
        if isinstance(field, (forms.DecimalField, forms.FloatField, forms.IntegerField)):
            if not text:
                return ""
            cleaned = text.replace(",", "").replace(" ", "")
            try:
                Decimal(cleaned)
            except InvalidOperation:
                raise ValueError(f"'{text}' is not a number") from None
            return cleaned
        return text

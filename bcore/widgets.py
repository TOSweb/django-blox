"""Widgets that need more than a field to render themselves."""

import json

from django import forms
from django.urls import reverse
from django.utils.html import escape
from django.utils.http import urlencode
from django.utils.safestring import mark_safe


def create_button(create_url, field):
    """The "+" that opens a popup create screen beside a field.

    A real <a href>, not a bare button: middle-click and "open in new tab"
    behave, and with JavaScript off it is still a working link to the create
    screen rather than a control that does nothing.
    """
    if not create_url:
        return ""
    return (
        f'<a class="blox-create" href="{create_url}" target="_blank"'
        f' rel="noopener" data-blox-create="{field}"'
        ' title="Add a new one" aria-label="Add a new one">+</a>'
    )


def edit_button(edit_url, field, value):
    """The pencil that opens the chosen record's edit screen in a popup.

    Hidden while the field is empty; the script shows it once a row is
    picked and points it at that row.
    """
    if not edit_url:
        return ""
    # Escaped: on a form redrawn after an error the value is whatever was posted.
    href = escape(f"{edit_url}{value}" if value else edit_url)
    hidden = "" if value else " hidden"
    return (
        f'<a class="blox-create blox-edit" href="{href}" target="_blank"'
        f' rel="noopener" data-blox-edit="{field}" data-edit-base="{edit_url}"{hidden}'
        ' title="Edit this one" aria-label="Edit this one">&#9998;</a>'
    )


class BloxLookupWidget(forms.Select):
    """A <select> that JavaScript upgrades into a type-to-search dropdown.

    The select stays in the DOM and stays the thing that submits, so the form
    Django validates is an ordinary one -- swapping in a bare text input would
    mean resolving a name back to a pk on every save, which is ambiguous the
    moment two records share a name.

    Above `inline_limit` rows the widget stops rendering the whole table as
    <option> tags and sends only what is selected; the dropdown fetches the
    rest. Below it the full list is rendered as before, so a small lookup keeps
    working with JavaScript off.
    """

    def __init__(self, lookup, attrs=None, choices=(), params=None, create_url=None,
                 edit_url=None):
        self.lookup = lookup
        #: URL of a popup create screen, drawn as a "+" beside the control.
        self.create_url = create_url
        #: The popup edit URL without the pk, drawn as a pencil.
        self.edit_url = edit_url
        #: Query values appended to the search endpoint's URL, set by a
        #: screen's `relation_filters` so the dropdown searches the same rows
        #: the field will accept. Left unset the endpoint answers for the
        #: whole table, and a row the user picks is then refused on save with
        #: nothing on the dropdown to say why.
        self.params = dict(params or {})
        super().__init__(attrs, choices)

    def _target_count(self):
        """How many rows the field could offer, or None if it cannot tell."""
        queryset = getattr(self.choices, "queryset", None)
        return None if queryset is None else queryset.count()

    def is_over_limit(self):
        """Whether the target table is too big to render in full.

        Cached: this is a COUNT, and it is asked twice per render -- once by
        optgroups() to decide what to emit, once by render() to decide on the
        noscript note. A form with several lookups paid one wasted COUNT each.
        """
        if not hasattr(self, "_over_limit"):
            count = self._target_count()
            self._over_limit = count is not None and count > self.lookup.inline_limit
        return self._over_limit

    def optgroups(self, name, value, attrs=None):
        if not self.is_over_limit():
            return super().optgroups(name, value, attrs)

        # Only the blank choice and whatever is currently selected. Rendering
        # every row is the exact thing this widget exists to avoid -- a 5,000
        # row table is 5,000 <option> tags in the HTML on every page load.
        groups, index = [], 0
        groups.append((None, [self.create_option(name, "", "---------", False, index)], index))
        index += 1
        for raw in value:
            if raw in ("", None):
                continue
            obj = self.lookup.get_object(raw)
            if obj is None:
                continue
            option = self.create_option(name, raw, self.lookup.get_label(obj), True, index)
            groups.append((None, [option], index))
            index += 1
        return groups

    def build_attrs(self, base_attrs, extra_attrs=None):
        attrs = super().build_attrs(base_attrs, extra_attrs)
        url = reverse(self.lookup.url_name)
        if self.params:
            url = f"{url}?{urlencode(self.params)}"
        attrs["data-lookup-url"] = url
        attrs["data-lookup-placeholder"] = self.lookup.placeholder or "Type to search"
        attrs["data-lookup-min"] = self.lookup.min_term_length
        attrs["data-lookup-debounce"] = self.lookup.debounce_ms
        return attrs

    def render(self, name, value, attrs=None, renderer=None):
        current = value[0] if isinstance(value, (list, tuple)) and value else value
        html = (
            super().render(name, value, attrs, renderer)
            + create_button(None if (attrs or {}).get("disabled") else self.create_url, name)
            + edit_button(self.edit_url, name, "" if current in (None, "") else current)
        )
        if not self.is_over_limit():
            return mark_safe(html)
        # Say so rather than leaving a field that silently cannot be changed:
        # over the limit the select holds only the current value, so without
        # JavaScript there is nothing else to pick.
        return mark_safe(
            html
            + '<noscript><span class="lookup-noscript">'
            + "Searching needs JavaScript. Only the current value is listed."
            + "</span></noscript>"
        )


class BloxSuggestWidget(forms.TextInput):
    """A text box that searches a catalogue but still takes anything typed.

    The other half of BloxLookupWidget. That one is a <select> over a
    ForeignKey, where the value is a pk and free text is meaningless. This one
    is for a CharField whose value *is* the text: the catalogue is a
    convenience, not the set of legal answers.

    Reach for it where the list is a head start rather than a constraint: a
    bolt size is written, not chosen, so a material catalogue never holds
    every name people order. A lookup there would refuse the rest.

    `fills` copies other values from the picked row into sibling fields:
    {form field name: key in the row}. The keys come from the lookup's
    `extra_fields`, and nothing here learns what they mean.

    Both widgets drive the same dropdown -- `blox.dropdown` in base.html --
    so searching, paging, keyboard choice and placement cannot drift apart
    between them. They were two implementations for a while, and the second
    quietly lacked paging, the "more" note and opening on focus.
    """

    def __init__(self, lookup, fills=None, attrs=None, create_url=None, strict=False):
        self.lookup = lookup
        self.fills = fills or {}
        #: The form refuses text that is not in the catalogue, so the empty
        #: list must not say that anything typed is kept.
        self.strict = strict
        #: URL of a popup create screen, drawn as a "+" beside the box.
        self.create_url = create_url
        super().__init__(attrs)

    def render(self, name, value, attrs=None, renderer=None):
        return mark_safe(
            super().render(name, value, attrs, renderer)
            + create_button(None if (attrs or {}).get("disabled") else self.create_url, name)
        )

    def build_attrs(self, base_attrs, extra_attrs=None):
        attrs = super().build_attrs(base_attrs, extra_attrs)
        attrs["data-suggest-url"] = reverse(self.lookup.url_name)
        attrs["data-suggest-min"] = self.lookup.min_term_length
        attrs["data-suggest-debounce"] = self.lookup.debounce_ms
        # autocomplete=off, or the browser's own history dropdown covers the
        # suggestion list with the last five things typed into this field.
        attrs["autocomplete"] = "off"
        if self.fills:
            attrs["data-suggest-fills"] = json.dumps(self.fills)
        if self.strict:
            attrs["data-suggest-strict"] = "1"
        if self.lookup.placeholder:
            attrs.setdefault("placeholder", self.lookup.placeholder)
        return attrs


class BloxMultiSelectWidget(forms.SelectMultiple):
    """A <select multiple> that JavaScript turns into chips with a search box.

    Applied by `tune_fields` to every many-to-many field still on Django's
    plain SelectMultiple, so a screen declares nothing. The native select
    stays in the DOM and stays what submits -- the chips only drive it -- so
    with JavaScript off the field is the ordinary Ctrl-click list and still
    saves. Same shape as BloxLookupWidget, for the same reason.
    """

    def __init__(self, attrs=None, choices=()):
        attrs = dict(attrs or {})
        attrs["data-blox-multi"] = "1"
        super().__init__(attrs, choices)

"""A textarea that upgrades itself into a HugeRTE editor.

Self-contained on purpose. The widget emits its own `<script>` next to the
field rather than relying on `{{ form.media }}`, because the template rendering
the form may not print it -- bcore's `blox/form.html` does not -- and a widget
whose JavaScript silently never loads renders as an ordinary textarea with
nothing to say it failed.

The tag repeats once per field on the page. `brich.js` guards its own
re-execution, so the second and later copies do nothing; the browser fetches
the file once.
"""

import json

from django import forms
from django.conf import settings
from django.templatetags.static import static
from django.utils.html import format_html
from django.utils.safestring import mark_safe

#: Passed to hugerte.init(). A project overrides any of it with BRICH_CONFIG,
#: and a single field overrides that again with `config=`.
DEFAULT_CONFIG = {
    # The full editor: every menu, every vendored plugin. A trimmed default
    # reads as a broken build -- the File menu and the heading list are simply
    # absent, with nothing saying they were a choice.
    "menubar": "file edit view insert format tools table help",
    "plugins": [
        "accordion", "advlist", "anchor", "autolink", "autosave", "charmap",
        "code", "codesample", "directionality", "emoticons", "fullscreen",
        "help", "image", "importcss", "insertdatetime", "link", "lists",
        "media", "nonbreaking", "pagebreak", "preview", "quickbars", "save",
        "searchreplace", "table", "visualblocks", "visualchars", "wordcount",
    ],
    "toolbar": (
        "undo redo | blocks fontfamily fontsize | "
        "bold italic underline strikethrough | forecolor backcolor | "
        "alignleft aligncenter alignright alignjustify | "
        "bullist numlist outdent indent | "
        "link image media table codesample | "
        "charmap emoticons hr pagebreak insertdatetime | "
        "removeformat visualblocks visualchars code fullscreen preview help"
    ),
    # Sliding, or the toolbar above wraps to four rows on a laptop and eats
    # the editor. Overflow rolls into a "..." button instead.
    "toolbar_mode": "sliding",
    "branding": False,
    "promotion": False,
    "statusbar": True,
    "height": 460,
    "image_caption": True,
    "image_advtab": True,
    # Keep the markup close to what was typed. Without this a link to
    # /docs/overview/ is rewritten relative to wherever the editor thinks it
    # is, and the saved href stops matching the one that was pasted.
    "convert_urls": False,
    "relative_urls": False,
    "browser_spellcheck": True,
    # autosave keeps a local draft, so a lost tab does not lose the writing.
    "autosave_interval": "20s",
    "autosave_restore_when_empty": True,
    # `blocks`, `fontfamily`, `fontsize`, `contextmenu` and `block_formats`
    # are deliberately not set: HugeRTE's own defaults are the full lists, and
    # naming a subset here is what hid them in the first place.
}


def resolved_config(overrides=None):
    """DEFAULT_CONFIG, then BRICH_CONFIG, then this field's own overrides."""
    config = dict(DEFAULT_CONFIG)
    config.update(getattr(settings, "BRICH_CONFIG", {}) or {})
    config.update(overrides or {})
    return config


class RichTextWidget(forms.Textarea):
    """Textarea + HugeRTE.

    `unless` / `only` gate the editor on a **sibling field's** value, for a form
    where one control decides whether the text is prose or something the editor
    must not touch:

        RichTextWidget(unless={"kind": ["code"]})

    A row whose `kind` is `code` keeps a plain monospace textarea, and changing
    that select swaps the control without a reload. Written as a gate rather
    than two model fields because the value is one field's -- splitting it
    would mean a migration and two columns of which one is always empty.

    In a formset the sibling is resolved within the same row: the textarea's
    own name has its last segment swapped, so `blocks-2-body` looks for
    `blocks-2-kind` and never reaches into another row.
    """

    def __init__(self, attrs=None, *, config=None, unless=None, only=None):
        super().__init__(attrs)
        self.config = config or {}
        self.unless = unless
        self.only = only

    def _gate(self):
        for values, key in ((self.only, "only"), (self.unless, "unless")):
            if values:
                # {"kind": ["code"]} -- one field, the values it gates on.
                field, allowed = next(iter(values.items()))
                return {"field": field, key: list(allowed)}
        return None

    def build_attrs(self, base_attrs, extra_attrs=None):
        attrs = super().build_attrs(base_attrs, extra_attrs)
        attrs["data-brich"] = json.dumps(resolved_config(self.config))
        gate = self._gate()
        if gate:
            attrs["data-brich-gate"] = json.dumps(gate)
        return attrs

    def render(self, name, value, attrs=None, renderer=None):
        html = super().render(name, value, attrs, renderer)
        return mark_safe(html + format_html(
            '<script src="{}" defer></script>', static("brich/brich.js")))

# brich — a rich text field for Django

A `TextField` whose form control is a [HugeRTE](https://github.com/hugerte/hugerte)
editor. Self-hosted, no CDN, no build step, no runtime dependency beyond Django.

`brich` works in any Django project, with or without `bcore`.

## Install

1. `pip install django-blox`
2. Add it to `INSTALLED_APPS`:

   ```python
   INSTALLED_APPS = [
       ...
       'django.contrib.staticfiles',
       'brich',
   ]
   ```
3. `python manage.py check` — `brich.E001` fires if the editor's files are
   not findable.

No migrations of its own: `brich` has no models.

## Use

```python
from django.db import models
from brich.fields import RichTextField


class Article(models.Model):
    body = RichTextField()
```

The editor then follows the field onto every form that renders it — create,
update, inline formset row, the Django admin — with nothing to declare per
screen. That is why it is a model field rather than a widget you apply: a form
built by `inlineformset_factory` takes its widget from the model field, and
some form frameworks (bcore's `BloxInline` among them) give you no seam to
override one.

To use it as a widget instead:

```python
from brich.widgets import RichTextWidget

class ArticleForm(forms.ModelForm):
    class Meta:
        widgets = {"body": RichTextWidget()}
```

### Gating the editor on another field

For a form where one control decides whether the text is prose or something the
editor must not reformat — a code sample, a template, a CSV block:

```python
class Block(models.Model):
    kind = models.CharField(max_length=10, choices=[("prose", "Prose"), ("code", "Code")])
    body = RichTextField(unless={"kind": ["code"]})
```

A row whose `kind` is `code` keeps a plain textarea; changing the select swaps
the control with no reload. `only={"kind": ["prose"]}` is the inverse.

In a formset the sibling is resolved **within the same row**: `blocks-2-body`
looks for `blocks-2-kind`. If the named field is not there the editor attaches
anyway — a renamed field should cost the gate, not the editor.

## Configuration

Three layers, each overriding the last:

| Layer | Where |
|---|---|
| `brich.widgets.DEFAULT_CONFIG` | the app |
| `BRICH_CONFIG` | project settings |
| `config=` | one field |

```python
# settings.py
BRICH_CONFIG = {
    "height": 600,
    "toolbar": "undo redo | bold italic | bullist numlist | link",
}
```

Keys are [HugeRTE init options](https://hugerte.org/docs/hugerte/1/) verbatim.
`base_url`, `suffix`, `skin`, `content_css`, `target` and `setup` are set by
`brich.js` and anything you pass for them is overwritten — they depend on where
the static files landed and on the viewer's colour scheme.

Dark mode follows `prefers-color-scheme`, matching skin and content CSS
together.

## How the JavaScript loads

The widget prints its own `<script src="…/brich.js" defer>` next to the
textarea rather than relying on `{{ form.media }}`, because plenty of templates
never print it and the failure — an ordinary textarea, no error — reads as a
field nobody meant to make rich.

The tag therefore repeats once per field. `brich.js` guards its own
re-execution, and `hugerte.min.js` is injected once, lazily, after the page has
parsed.

`brich.js` watches the DOM with a `MutationObserver`, so rows added to a
formset after load get an editor too. A textarea whose name contains
`__prefix__` is skipped: that is the formset's template row, and upgrading it
would clone the editor's DOM into every row added afterwards.

If the editor fails to load, the plain textarea is left in place and the error
goes to the console. The field still submits — a broken editor costs
formatting, not the user's text.

## Security

The editor produces HTML, and **whatever renders that HTML decides whether it
is safe**. `brich` stores a string; it does not sanitise on the way in or
escape on the way out.

If you render the value with `|safe`, then anyone who can save the field can
run script on every reader's page — so restrict who can reach the form. If
untrusted users will write it, sanitise server-side on save (`nh3`, `bleach`)
or render it escaped.

## What is vendored

`brich/static/brich/hugerte/` — HugeRTE 1.0.14, MIT, minified builds only:
core, the silver theme, the DOM model, default icons, all plugins, and the
oxide / oxide-dark UI skins with their light and dark content CSS.

The upstream `license.txt` sits beside them and must stay there. To upgrade,
replace that directory with the `.min` files from a newer release — nothing in
this app pins the version.

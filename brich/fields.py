"""A TextField whose form control is the editor.

Declared on the model rather than applied on each screen, because a form built
by `inlineformset_factory` takes its widgets from the model field and bcore's
`BloxInline` has no seam for overriding one. Putting it here means the editor
follows the field onto every form that ever renders it -- the create screen,
the update screen, the inline row and the Django admin -- and no screen has to
remember.
"""

from django.db import models

from .widgets import RichTextWidget


class RichTextField(models.TextField):
    """`models.TextField` + the HugeRTE control.

        body = RichTextField(unless={"kind": ["code"]})

    `config`, `unless` and `only` are passed straight to `RichTextWidget`; see
    its docstring for what the gate does.
    """

    def __init__(self, *args, config=None, unless=None, only=None, **kwargs):
        self.config = config
        self.unless = unless
        self.only = only
        super().__init__(*args, **kwargs)

    def deconstruct(self):
        # Named in the migration, or makemigrations emits a fresh AlterField
        # every time one of them changes and the migration stops describing
        # the field it claims to.
        name, path, args, kwargs = super().deconstruct()
        for key in ("config", "unless", "only"):
            value = getattr(self, key)
            if value:
                kwargs[key] = value
        return name, path, args, kwargs

    def formfield(self, **kwargs):
        kwargs["widget"] = RichTextWidget(
            config=self.config, unless=self.unless, only=self.only)
        return super().formfield(**kwargs)

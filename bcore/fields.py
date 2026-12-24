"""Colour field and its admin control."""

from django import forms
from django.core.validators import RegexValidator
from django.db import models
from django.utils.html import format_html

hex_colour = RegexValidator(
    r"^#[0-9a-fA-F]{6}$",
    "Use a six-digit hex colour, like #2f6bff.",
)


class ColorInput(forms.TextInput):
    """A swatch and a hex box, kept in step with each other.

    Two inputs rather than one because they do different jobs: the swatch is
    for picking, the text box is for pasting a brand colour someone sent you.
    Only the text input carries the field name, so only it is submitted.
    """

    def render(self, name, value, attrs=None, renderer=None):
        value = value or "#000000"
        return format_html(
            '<span style="display:inline-flex;gap:.5rem;align-items:center">'
            '<input type="color" value="{v}" style="width:44px;height:30px;padding:0;'
            'border:1px solid #ccc;border-radius:6px;background:none;cursor:pointer"'
            ' oninput="this.nextElementSibling.value=this.value">'
            '<input type="text" name="{n}" value="{v}" size="9" maxlength="7"'
            ' style="font-family:ui-monospace,monospace;text-transform:lowercase"'
            ' oninput="if(/^#[0-9a-fA-F]{{6}}$/.test(this.value))'
            ' this.previousElementSibling.value=this.value">'
            "</span>",
            v=value,
            n=name,
        )


class ColorField(models.CharField):
    """A hex colour. Stored as text so it drops straight into CSS."""

    def __init__(self, *args, **kwargs):
        kwargs.setdefault("max_length", 7)
        super().__init__(*args, **kwargs)
        self.validators.append(hex_colour)

    def formfield(self, **kwargs):
        kwargs.setdefault("widget", ColorInput)
        return super().formfield(**kwargs)

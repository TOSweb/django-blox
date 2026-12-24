from django.contrib import admin

from .fields import ColorField, ColorInput
from .models import Theme


@admin.register(Theme)
class ThemeAdmin(admin.ModelAdmin):
    list_display = ("name", "is_active")
    list_editable = ("is_active",)
    # The admin swaps in its own widget for every CharField subclass, which
    # would replace the picker with a plain text box. An exact-class entry
    # here wins over that.
    formfield_overrides = {ColorField: {"widget": ColorInput}}
    fieldsets = (
        (None, {"fields": ("name", "is_active")}),
        ("Branding", {
            "fields": ("logo", "app_icon"),
            "description": (
                "The dashboard logo and the home screen icon. Saving an app "
                "icon regenerates the 192, 512 and maskable versions from it."
            ),
        }),
        ("Light", {"fields": (
            "light_bg", "light_surface", "light_border", "light_border_soft",
            "light_heading", "light_text", "light_label", "light_muted",
            "light_accent", "light_accent_strong", "light_accent_soft", "light_hover",
        )}),
        ("Dark", {"fields": (
            "dark_bg", "dark_surface", "dark_border", "dark_border_soft",
            "dark_heading", "dark_text", "dark_label", "dark_muted",
            "dark_accent", "dark_accent_strong", "dark_accent_soft", "dark_hover",
        )}),
    )

"""Framework tables, and the abstract bases app models inherit.

`Theme` is the one concrete table: the colours the dashboard renders with,
edited in the Django admin rather than by changing a stylesheet.

`BloxCreated`, `BloxAssigned` and `BloxOwned` are abstract -- no tables of
their own. They exist so an app model does not hand-write "who made this" and
"who is it for" on every model that needs them, and so bcore knows those field
names without being told: it declared them.
"""

from django.conf import settings
from django.db import models

from .fields import ColorField


def brand_upload_to(instance, filename):
    """Where uploaded branding lands under MEDIA_ROOT.

    A callable rather than a string so the path is one place, and so the
    generated icons sit beside the master they came from.
    """
    return f"blox/brand/{filename}"


class BloxCreated(models.Model):
    """Who made the row.

    Nullable because not every row comes from a screen: an import
    command creates them with no request behind it, and a non-null column would make the importer invent a user to satisfy it.
    """

    # PROTECT, so deleting a user cannot take their records with it.
    # Offboarding is `is_active = False`; a delete raises ProtectedError and
    # names the rows, which is the failure you want to hear about.
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        # %(app_label)s as well as %(class)s: two apps with a same-named model
        # would collide on the reverse accessor, and Django reports it as
        # fields.E304 against whichever app happens to load second.
        related_name="%(app_label)s_%(class)s_created",
        verbose_name="created by",
    )

    class Meta:
        abstract = True


class BloxAssigned(models.Model):
    """Who the row is for.

    Many-to-many, not a single FK: a row worked by two people is the ordinary
    case, and a single FK would force one of them to be dropped.
    """

    assigned_to = models.ManyToManyField(
        settings.AUTH_USER_MODEL,
        blank=True,
        # Same reason as created_by's.
        related_name="%(app_label)s_%(class)s_assigned",
        verbose_name="assigned to",
    )

    class Meta:
        abstract = True


class BloxOwned(BloxCreated, BloxAssigned):
    """Both, for the common case.

    Here rather than left to each app to combine, so every model that wants
    the pair spells it one way and a screen can rely on both fields being
    present from the single base name.
    """

    class Meta:
        abstract = True


#: Every colour the templates use, in the order the admin shows them.
#: Adding a token here means adding it to base.html too -- the pair is the
#: whole contract between the model and the stylesheet.
TOKENS = [
    "bg", "surface", "border", "border_soft",
    "heading", "text", "label", "muted",
    "accent", "accent_strong", "accent_soft", "hover",
]


class Theme(models.Model):
    name = models.CharField(max_length=50, unique=True)
    is_active = models.BooleanField(
        default=False,
        help_text="Only one theme is active. Ticking this unticks the others.",
    )

    # -- light -------------------------------------------------------------
    light_bg          = ColorField("page background",   default="#fafafa")
    light_surface     = ColorField("surface",           default="#ffffff")
    light_border      = ColorField("border",            default="#e4e4e7")
    light_border_soft = ColorField("divider",           default="#f4f4f5")
    light_heading     = ColorField("heading text",      default="#09090b")
    light_text        = ColorField("body text",         default="#18181b")
    light_label       = ColorField("label text",        default="#3f3f46")
    light_muted       = ColorField("muted text",        default="#71717a")
    light_accent      = ColorField("accent",            default="#4f46e5")
    light_accent_strong = ColorField("accent text",     default="#4338ca")
    light_accent_soft = ColorField("accent background", default="#eef2ff")
    light_hover       = ColorField("hover background",  default="#f4f4f5")

    # -- dark --------------------------------------------------------------
    dark_bg          = ColorField("page background",   default="#09090b")
    dark_surface     = ColorField("surface",           default="#18181b")
    dark_border      = ColorField("border",            default="#27272a")
    dark_border_soft = ColorField("divider",           default="#1f1f22")
    dark_heading     = ColorField("heading text",      default="#fafafa")
    dark_text        = ColorField("body text",         default="#e4e4e7")
    dark_label       = ColorField("label text",        default="#a1a1aa")
    dark_muted       = ColorField("muted text",        default="#8b8b93")
    dark_accent      = ColorField("accent",            default="#818cf8")
    dark_accent_strong = ColorField("accent text",     default="#a5b4fc")
    dark_accent_soft = ColorField("accent background", default="#1e1b4b")
    dark_hover       = ColorField("hover background",  default="#27272a")

    # -- branding ----------------------------------------------------------
    # Uploaded rather than shipped as static files because the people who
    # rebrand an installed app are its superusers, not whoever deploys it: a
    # logo in static/ can only be changed by someone who can push code.
    logo = models.ImageField(
        "dashboard logo",
        upload_to=brand_upload_to,
        blank=True,
        help_text=(
            "Shown in the top bar, rendered 28px tall. Wide wordmarks and "
            "square marks both work. Empty shows BLOX_APP_NAME as text."
        ),
    )
    app_icon = models.ImageField(
        "app icon",
        upload_to=brand_upload_to,
        blank=True,
        help_text=(
            "One square image, 512x512 or larger. The home screen icons are "
            "generated from it on save. Empty falls back to BPWA_ICONS."
        ),
    )

    # Generated from app_icon, never uploaded: editable=False keeps them out
    # of the admin form, where three more file inputs would read as three more
    # things to supply. The sizes are what a browser needs -- 192 is the one
    # Chrome refuses to offer installation below.
    icon_192 = models.ImageField(upload_to=brand_upload_to, blank=True, editable=False)
    icon_512 = models.ImageField(upload_to=brand_upload_to, blank=True, editable=False)
    icon_maskable = models.ImageField(upload_to=brand_upload_to, blank=True, editable=False)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # The icon the generated set was built from. Empty on a new instance,
        # so an upload passed to the constructor is seen as a change; the
        # value for a saved row is put back by from_db below.
        self._icon_source = ""

    @classmethod
    def from_db(cls, db, field_names, values):
        """Remember the stored app_icon, so save() can tell an upload apart.

        Recorded here rather than in __init__, which cannot tell a value
        loaded from the database from one handed to the constructor: reading
        it there made `Theme(app_icon=upload)` look unchanged, and the icons
        were never generated at all.

        Without the comparison the icons are rebuilt on every save, and since
        each rebuild writes a new filename, every installed client re-downloads
        the set because somebody nudged a colour.
        """
        instance = super().from_db(db, field_names, values)
        if "app_icon" in field_names:
            instance._icon_source = instance.app_icon.name if instance.app_icon else ""
        return instance

    def save(self, *args, **kwargs):
        """Rebuild the icon set when needed, and keep `is_active` to one row.

        The is_active sweep is here rather than in the admin so it holds for a
        shell edit or a fixture load too -- two active themes would make which
        one renders depend on ordering, which is the kind of bug nobody
        reproduces.
        """
        if (self.app_icon.name if self.app_icon else "") != self._icon_source:
            self.build_icons()

        super().save(*args, **kwargs)
        # Read back after the save, not before: an uploaded file is still
        # named "logo.png" until storage commits it to "blox/brand/logo.png",
        # and remembering the pre-save name would make the next save of any
        # field look like a fresh upload and rebuild the icons again.
        self._icon_source = self.app_icon.name if self.app_icon else ""

        if self.is_active:
            Theme.objects.exclude(pk=self.pk).filter(is_active=True).update(is_active=False)

    # -- icon generation ---------------------------------------------------

    def build_icons(self):
        """Fill icon_192/512/maskable from app_icon, or clear them with it.

        Assigned with `save=False`: this runs inside save(), and saving each
        field as it is written would be three extra UPDATEs and a recursion
        back through here.
        """
        for field in ("icon_192", "icon_512", "icon_maskable"):
            getattr(self, field).delete(save=False)

        if not self.app_icon:
            return

        from PIL import Image

        self.app_icon.open()
        source = Image.open(self.app_icon).convert("RGBA")

        for field, size in (("icon_192", 192), ("icon_512", 512)):
            self._write_icon(field, self._square(source, size))

        # Android crops a maskable icon to whatever shape the launcher uses,
        # and the only area guaranteed to survive is the middle 80%. Drawing
        # it full bleed is what gets a logo's edges shaved off; the padding is
        # not optional styling.
        self._write_icon("icon_maskable", self._masked(source, 512))

    def _write_icon(self, field, image):
        from io import BytesIO

        from django.core.files.base import ContentFile

        buffer = BytesIO()
        image.save(buffer, format="PNG", optimize=True)
        getattr(self, field).save(
            f"{field}.png", ContentFile(buffer.getvalue()), save=False
        )

    @staticmethod
    def _square(source, size):
        """`source` fitted into a transparent square of `size`.

        Fitted rather than stretched: a logo that is not quite square comes
        back distorted otherwise, and nothing about the home screen says why.
        """
        from PIL import Image

        fitted = source.copy()
        fitted.thumbnail((size, size), Image.LANCZOS)
        canvas = Image.new("RGBA", (size, size), (0, 0, 0, 0))
        canvas.paste(fitted, ((size - fitted.width) // 2, (size - fitted.height) // 2))
        return canvas

    def _masked(self, source, size):
        """The maskable variant: the logo at 80%, on an opaque background.

        Opaque because a transparent maskable icon is filled in by the
        launcher, and what it fills with is black on most of them -- a dark
        square behind a dark logo.
        """
        from PIL import Image

        inner = self._square(source, int(size * 0.8))
        canvas = Image.new("RGBA", (size, size), self._mask_background())
        canvas.paste(inner, ((size - inner.width) // 2, (size - inner.height) // 2), inner)
        return canvas

    def _mask_background(self):
        """The light surface colour, as RGBA.

        The theme's own, so the padding round the icon matches the app it
        opens rather than being a white square in a dark product.
        """
        value = (self.light_surface or "#ffffff").lstrip("#")
        if len(value) == 3:
            value = "".join(c * 2 for c in value)
        try:
            return tuple(int(value[i:i + 2], 16) for i in (0, 2, 4)) + (255,)
        except ValueError:
            return (255, 255, 255, 255)

    @classmethod
    def current(cls):
        """The active theme, or an unsaved one carrying the field defaults.

        Returning defaults rather than None means the dashboard still renders
        before anyone has created a theme.
        """
        return cls.objects.filter(is_active=True).first() or cls()


class BloxHistory(models.Model):
    """One field changed in one save: who, when, from what, to what.

    Written by bcore.history for the fields an app names with `track()`.
    Points at its record by content type and id rather than a foreign key, so
    one table serves every model and a deleted record keeps its history.

    Values are stored as text as they were in the database -- a foreign key as
    its id, a date as YYYY-MM-DD -- and turned into labels when shown, so a
    renamed choice label does not rewrite what the history says was stored.
    """

    content_type = models.ForeignKey("contenttypes.ContentType", on_delete=models.CASCADE)
    object_id = models.CharField(max_length=64)
    field = models.CharField(max_length=100)
    old = models.TextField(null=True, blank=True)
    new = models.TextField(null=True, blank=True)
    # PROTECT, the same as created_by: deleting a user must not erase who
    # made the changes. Offboarding is is_active = False. Null means a change
    # made outside a request -- the shell, a script, a migration.
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT,
        related_name="+",
    )
    at = models.DateTimeField(db_index=True)

    class Meta:
        ordering = ["-at", "-id"]
        indexes = [models.Index(fields=["content_type", "object_id", "-at"])]
        verbose_name = "history"
        verbose_name_plural = "history"

    def __str__(self):
        return f"{self.field}: {self.old} -> {self.new}"
